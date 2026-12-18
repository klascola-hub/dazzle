"""FastAPI application, WebSocket live updates, and CLI entry point for Dazzle."""

from __future__ import annotations

import argparse
import asyncio
import logging
import socket
import threading
import time
import urllib.parse
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from types import FrameType
from typing import Any

import plotly
import uvicorn
import yaml
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette._utils import parse_host_header
from starlette.middleware.trustedhost import TrustedHostMiddleware

from dazzle import __version__
from dazzle.auth import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    AuthManager,
    render_login_html,
)
from dazzle.engine import DashboardEngine

STATIC_DIR = Path(__file__).parent / "static"
PLOTLY_JS_PATH = Path(plotly.__file__).parent / "package_data" / "plotly.min.js"

# Defense-in-depth Content-Security-Policy sent on all HTTP responses:
# - Forbids inline scripts, eval, and remote script hosts (script-src 'self').
# - Allows inline styles because Plotly SVG rendering, /login, and custom HTML
#   panels rely on style attributes / <style> blocks.
# - Allows http/https iframes for explicit visual.type: html iframe_url panels.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https:; "
    "font-src 'self' data:; "
    "connect-src 'self' ws: wss:; "
    "frame-src https: http:; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'self'"
)


class ActionRequest(BaseModel):
    """Request body for bidirectional source write-back actions (e.g., checklist edits)."""

    action: str
    payload: dict[str, Any] = {}


class AgentSessionCreateRequest(BaseModel):
    """Request body for launching or resuming a managed AI CLI session."""

    prompt: str
    provider: str | None = None
    cwd: str | None = None
    mode: str = "accept-edits"
    model: str | None = None
    title: str | None = None
    conversation_id: str | None = None


class AgentMessageRequest(BaseModel):
    """Request body for sending a follow-up instruction to an existing agent session."""

    prompt: str


class LoginRequest(BaseModel):
    """JSON login payload used by ``POST /api/auth/login`` in LAN hosting mode."""

    password: str


class EditorConfigUpdateRequest(BaseModel):
    """Partial structured configuration update sent by the browser Visual Editor."""

    server: dict[str, Any] | None = None
    sources: dict[str, Any] | None = None
    tabs: list[dict[str, Any]] | None = None


class RawYamlUpdateRequest(BaseModel):
    """Raw ``dashboard.yaml`` text submitted from the in-browser YAML editor."""

    raw_yaml: str


class TestSourceRequest(BaseModel):
    """Candidate source configuration submitted for live one-shot connection testing."""

    config: dict[str, Any]


_MUTATING_HTTP_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# Header required on mutating /api/* calls to block cross-site form/fetch CSRF requests.
CSRF_HEADER_NAME = "X-Dazzle"
CSRF_HEADER_VALUE = "1"


def _host_matches_allowed(host: str, allowed_hosts: list[str]) -> bool:
    """Return ``True`` if normalized *host* matches any entry in *allowed_hosts*."""
    candidate = host.lower()
    for pattern in allowed_hosts:
        pat = pattern.lower()
        if pat == "*" or candidate == pat:
            return True
        if pat.startswith("*.") and candidate.endswith(pat[1:]):
            return True
    return False


def _is_allowed_ws_origin(
    origin: str | None,
    host_header: str | None,
    allowed_hosts: list[str],
) -> bool:
    """Validate a WebSocket ``Origin`` header against allowed hosts and request ``Host``.

    Non-browser clients that omit ``Origin`` are allowed (subject to ``Host`` validation
    by ``TrustedHostMiddleware``). When ``Origin`` is present, its scheme must be
    ``http``/``https`` and its hostname must match ``allowed_hosts``; when ``*`` is
    configured, ``Origin`` must still match the request's ``Host`` header to prevent
    cross-origin WebSocket hijacking.
    """
    if not origin:
        return True
    parsed = urllib.parse.urlparse(origin)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    origin_host = parsed.hostname.lower()
    if ":" in origin_host and not (origin_host.startswith("[") and origin_host.endswith("]")):
        origin_host = f"[{origin_host}]"
    if not _host_matches_allowed(origin_host, allowed_hosts):
        return False
    # Even when allowed_hosts is wildcarded ('*'), block cross-origin WebSocket upgrades
    # by verifying the Origin hostname matches the HTTP Host header.
    if "*" in allowed_hosts:
        parsed_req_host = parse_host_header(host_header)
        if parsed_req_host is None or parsed_req_host.host.lower() != origin_host:
            return False
    return True


def create_app(
    config_path: str | Path = "dashboard.yaml",
    *,
    cli_host: str | None = None,
) -> FastAPI:
    """Create the FastAPI app wired to a DashboardEngine for the given config file."""
    engine = DashboardEngine(config_path)
    auth = AuthManager(engine.store.db_path.parent)

    def _active_password() -> str | None:
        """Return the effective LAN hosting password, or ``None`` when localhost-only."""
        if not engine.config.server.network_access:
            return None
        return auth.resolve_password(engine.config.server.password)

    if engine.config.server.network_access and not _active_password():
        raise ValueError(
            "server.network_access is true, but no password is set. "
            "Set DAZZLE_PASSWORD in your .env file (or server.password in dashboard.yaml)."
        )

    allowed_hosts = engine.config.server.effective_allowed_hosts(
        extra_hosts=[cli_host] if cli_host else None
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        """Start background schedulers/watchers on startup and shut them down cleanly on exit."""
        await engine.start()
        try:
            yield
        finally:
            await engine.stop()

    app = FastAPI(title="Dazzle Dashboard", version=__version__, lifespan=lifespan)
    app.state.engine = engine
    app.state.auth = auth
    app.state.allowed_hosts = allowed_hosts

    # Middleware registration order in Starlette is inner-to-outer (last registered runs first):
    #   1. TrustedHostMiddleware (outermost) — rejects invalid Host headers immediately (400)
    #   2. security_headers_middleware — attaches CSP & nosniff to every response
    #   3. auth_middleware — enforces session cookie auth when network_access: true (401/303)
    #   4. csrf_header_middleware (innermost) — requires X-Dazzle: 1 on mutating /api/* routes (403)

    @app.middleware("http")
    async def csrf_header_middleware(request: Request, call_next):
        """Require the ``X-Dazzle: 1`` custom header on mutating ``/api/*`` requests.

        Browsers prevent cross-origin sites from sending custom headers without CORS
        approval, adding an extra CSRF guard alongside Host validation and SameSite cookies.
        ``/api/auth/login`` is exempted so external JSON login clients still work.
        """
        path = request.url.path
        if (
            request.method in _MUTATING_HTTP_METHODS
            and path.startswith("/api/")
            and path != "/api/auth/login"
        ):
            if request.headers.get(CSRF_HEADER_NAME) != CSRF_HEADER_VALUE:
                return JSONResponse(
                    status_code=403,
                    content={"detail": f"Missing required {CSRF_HEADER_NAME}: {CSRF_HEADER_VALUE} header"},
                )
        return await call_next(request)

    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        """Enforce signed session-cookie auth on all routes when ``network_access: true``."""
        if not engine.config.server.network_access:
            return await call_next(request)

        path = request.url.path
        if path in {"/login", "/api/auth/login", "/api/auth/logout", "/api/auth/status"} or path.startswith(
            "/static/"
        ):
            return await call_next(request)

        expected_pw = _active_password()
        if not expected_pw:
            return JSONResponse(
                status_code=503,
                content={
                    "detail": "network_access is enabled without DAZZLE_PASSWORD set in .env."
                },
            )

        token = request.cookies.get(SESSION_COOKIE_NAME)
        if auth.verify_session_token(token, expected_pw):
            return await call_next(request)

        if path.startswith("/api/"):
            return JSONResponse(status_code=401, content={"detail": "Authentication required"})
        return RedirectResponse(url="/login", status_code=303)

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        """Attach Content-Security-Policy and nosniff headers to every HTTP response."""
        response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        return response

    # Registered last so TrustedHostMiddleware is outermost for HTTP and WebSocket requests.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/login", include_in_schema=False)
    async def login_page(request: Request):
        """Serve the HTML password prompt (or redirect home if already authenticated)."""
        if not engine.config.server.network_access:
            return RedirectResponse(url="/", status_code=303)
        expected_pw = _active_password()
        if expected_pw and auth.verify_session_token(
            request.cookies.get(SESSION_COOKIE_NAME), expected_pw
        ):
            return RedirectResponse(url="/", status_code=303)
        return HTMLResponse(
            render_login_html(
                title=engine.config.server.title,
                theme=engine.config.server.theme,
            )
        )

    @app.post("/login", include_in_schema=False)
    async def login_form_submit(request: Request):
        """Validate HTML login form submissions and set an HttpOnly session cookie."""
        if not engine.config.server.network_access:
            return RedirectResponse(url="/", status_code=303)
        expected_pw = _active_password()
        if not expected_pw:
            return HTMLResponse(
                render_login_html(
                    title=engine.config.server.title,
                    error="DAZZLE_PASSWORD is not configured in .env.",
                    theme=engine.config.server.theme,
                ),
                status_code=503,
            )
        raw_body = (await request.body()).decode("utf-8", errors="replace")
        form_data = urllib.parse.parse_qs(raw_body)
        candidate = (form_data.get("password") or [""])[0]
        if not auth.verify_password(candidate, expected_pw):
            return HTMLResponse(
                render_login_html(
                    title=engine.config.server.title,
                    error="Incorrect password. Try again.",
                    theme=engine.config.server.theme,
                ),
                status_code=401,
            )
        resp = RedirectResponse(url="/", status_code=303)
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=auth.create_session_token(expected_pw),
            max_age=SESSION_TTL_SECONDS,
            httponly=True,
            samesite="lax",
        )
        return resp

    @app.get("/api/auth/status")
    async def auth_status(request: Request) -> dict[str, Any]:
        """Report whether LAN authentication is enabled and whether the caller is signed in."""
        if not engine.config.server.network_access:
            return {"auth_enabled": False, "authenticated": True}
        expected_pw = _active_password()
        authed = bool(
            expected_pw
            and auth.verify_session_token(request.cookies.get(SESSION_COOKIE_NAME), expected_pw)
        )
        return {"auth_enabled": True, "authenticated": authed}

    @app.post("/api/auth/login")
    async def api_login(req: LoginRequest) -> JSONResponse:
        """Authenticate via JSON password payload and issue an HttpOnly session cookie."""
        if not engine.config.server.network_access:
            return JSONResponse({"status": "ok", "auth_enabled": False})
        expected_pw = _active_password()
        if not expected_pw:
            raise HTTPException(status_code=503, detail="DAZZLE_PASSWORD is not configured.")
        if not auth.verify_password(req.password, expected_pw):
            raise HTTPException(status_code=401, detail="Invalid password")
        resp = JSONResponse({"status": "ok", "auth_enabled": True})
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=auth.create_session_token(expected_pw),
            max_age=SESSION_TTL_SECONDS,
            httponly=True,
            samesite="lax",
        )
        return resp

    @app.post("/api/auth/logout")
    async def api_logout() -> JSONResponse:
        """Clear the session cookie to lock the dashboard."""
        resp = JSONResponse({"status": "logged_out"})
        resp.delete_cookie(SESSION_COOKIE_NAME)
        return resp

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        """Serve the single-page dashboard HTML shell."""
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/vendor/plotly.min.js", include_in_schema=False)
    async def vendor_plotly() -> FileResponse:
        """Serve Plotly's locally bundled ``plotly.min.js`` so charts work fully offline."""
        if not PLOTLY_JS_PATH.exists():
            raise HTTPException(status_code=404, detail="Bundled plotly.min.js not found")
        return FileResponse(
            PLOTLY_JS_PATH,
            media_type="application/javascript",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/api/dashboard")
    async def get_dashboard() -> dict[str, Any]:
        """Return the complete rendered snapshot of all tabs and panels."""
        return engine.build_dashboard_snapshot()

    @app.get("/api/sources")
    async def list_sources() -> dict[str, Any]:
        """Return the latest cached state and metadata for every configured source."""
        states = engine.store.get_all_states()
        return {
            sid: (states[sid].model_dump() if sid in states else {"source_id": sid, "status": "pending"})
            for sid in engine.config.sources
        }

    @app.get("/api/sources/{source_id}")
    async def get_source(source_id: str) -> dict[str, Any]:
        """Return the latest cached state for a single configured source."""
        if source_id not in engine.config.sources:
            raise HTTPException(status_code=404, detail=f"Unknown source '{source_id}'")
        state = engine.store.get_state(source_id)
        if state is None:
            return {"source_id": source_id, "status": "pending"}
        return state.model_dump()

    @app.post("/api/sources/{source_id}/refresh")
    async def refresh_one(source_id: str) -> dict[str, Any]:
        """Force an immediate refresh of a single data source."""
        if source_id not in engine.config.sources:
            raise HTTPException(status_code=404, detail=f"Unknown source '{source_id}'")
        state = await engine.refresh_source(source_id)
        return state.model_dump()

    @app.post("/api/refresh")
    async def refresh_all() -> dict[str, str]:
        """Force an immediate refresh of all configured data sources."""
        await engine.refresh_all()
        return {"status": "ok"}

    # --- Hybrid Visual Editor Config API -------------------------------------------

    @app.get("/api/config/editor")
    async def get_editor_config() -> dict[str, Any]:
        """Return unexpanded ``dashboard.yaml`` sections, raw text, and source field hints."""
        return engine.get_editor_payload()

    @app.put("/api/config/editor")
    async def update_editor_config(req: EditorConfigUpdateRequest) -> dict[str, Any]:
        """Validate, round-trip serialize, save, and hot-reload structured config edits."""
        try:
            return await engine.save_editor_config(
                server=req.server,
                sources=req.sources,
                tabs=req.tabs,
            )
        except (ValueError, yaml.YAMLError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.put("/api/config/raw")
    async def update_raw_yaml(req: RawYamlUpdateRequest) -> dict[str, Any]:
        """Validate and save raw ``dashboard.yaml`` edits from the in-browser YAML editor."""
        try:
            return await engine.save_raw_yaml(req.raw_yaml)
        except (ValueError, yaml.YAMLError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/config/test-source")
    async def test_source_config(req: TestSourceRequest) -> dict[str, Any]:
        """Validate a candidate source definition and execute a one-shot preview fetch."""
        try:
            return await engine.test_source_config(req.config)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sources/{source_id}/actions")
    async def run_action(source_id: str, req: ActionRequest) -> dict[str, Any]:
        """Apply an interactive write-back action (such as toggling a To-Do item)."""
        if source_id not in engine.config.sources:
            raise HTTPException(status_code=404, detail=f"Unknown source '{source_id}'")
        try:
            state = await engine.apply_source_action(source_id, req.action, req.payload)
            return state.model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # --- AI Agent Panel API (`agy` & `codex`) --------------------------------------

    @app.get("/api/agent/status")
    async def agent_status(include_external: bool = True) -> dict[str, Any]:
        """Return installed CLI providers, managed sessions, and local terminal sessions."""
        return await engine.agent_manager.get_status(include_external=include_external)

    @app.get("/api/agent/usage")
    async def agent_usage(refresh: bool = False) -> dict[str, Any]:
        """Return cached account-level quota usage from ``agy usage --json``."""
        return await engine.agent_manager.get_quota_usage(force_refresh=refresh)

    @app.get("/api/agent/sessions/{session_id}")
    async def get_agent_session(session_id: str) -> dict[str, Any]:
        """Return full metadata and event stream for one managed agent session."""
        session = engine.agent_manager.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail=f"Unknown agent session '{session_id}'")
        return session.to_detail()

    @app.get("/api/agent/external/{session_id}")
    async def get_external_agent_session(session_id: str, max_events: int = 200) -> dict[str, Any]:
        """Return parsed conversation history and progress detail for a local terminal session."""
        detail = await engine.agent_manager.get_external_session_detail(session_id, max_events=max_events)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Unknown external agent session '{session_id}'")
        return detail

    @app.post("/api/agent/sessions")
    async def create_agent_session(req: AgentSessionCreateRequest) -> dict[str, Any]:
        """Launch a new managed CLI agent session or resume an external conversation."""
        try:
            session = await engine.agent_manager.start_session(
                prompt=req.prompt,
                provider=req.provider,
                cwd=req.cwd,
                mode=req.mode,
                model=req.model,
                title=req.title,
                conversation_id=req.conversation_id,
            )
            return session.to_detail()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.post("/api/agent/sessions/{session_id}/message")
    async def send_agent_message(session_id: str, req: AgentMessageRequest) -> dict[str, Any]:
        """Send a follow-up prompt or approval turn to an idle managed agent session."""
        try:
            session = await engine.agent_manager.send_message(session_id, req.prompt)
            return session.to_detail()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/agent/sessions/{session_id}/stop")
    async def stop_agent_session(session_id: str) -> dict[str, Any]:
        """Terminate a currently running managed agent session."""
        stopped = await engine.agent_manager.stop_session(session_id)
        if not stopped:
            raise HTTPException(status_code=404, detail=f"Unknown agent session '{session_id}'")
        return {"status": "stopped"}

    @app.delete("/api/agent/sessions/{session_id}")
    async def delete_agent_session(session_id: str) -> dict[str, Any]:
        """Close and remove a managed agent session from the active session list."""
        deleted = engine.agent_manager.delete_session(session_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Unknown agent session '{session_id}'")
        await engine.broadcast({"type": "agent_sessions_updated"})
        return {"status": "deleted"}

    @app.websocket("/ws")
    async def websocket_updates(ws: WebSocket) -> None:
        """Stream live source refresh, config reload, and agent events to browser clients."""
        if not _is_allowed_ws_origin(
            ws.headers.get("origin"),
            ws.headers.get("host"),
            allowed_hosts,
        ):
            await ws.close(code=4403)
            return
        if engine.config.server.network_access:
            expected_pw = _active_password()
            token = ws.cookies.get(SESSION_COOKIE_NAME)
            if not expected_pw or not auth.verify_session_token(token, expected_pw):
                await ws.close(code=4401)
                return
        if engine.is_shutting_down:
            await ws.close(code=1001)
            return
        await ws.accept()
        queue = engine.subscribe()
        try:
            await ws.send_json({"type": "connected"})
            while True:
                event = await queue.get()
                if event is None:
                    try:
                        # Close with 1001 ("Going Away") so clients recognize a clean server shutdown.
                        await ws.close(code=1001)
                    except (WebSocketDisconnect, RuntimeError):
                        pass
                    break
                await ws.send_json(event)
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        finally:
            engine.unsubscribe(queue)

    return app


def _open_browser_when_ready(host: str, port: int, url: str) -> None:
    """Wait until the local HTTP port accepts connections, then open the browser."""
    def _worker() -> None:
        """Poll the bound TCP port for up to 8 seconds before opening the browser URL."""
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            try:
                with socket.create_connection((host, port), timeout=0.25):
                    webbrowser.open(url)
                    return
            except OSError:
                time.sleep(0.15)
        webbrowser.open(url)

    threading.Thread(target=_worker, name="dazzle-open-browser", daemon=True).start()


class _DazzleServer(uvicorn.Server):
    """Uvicorn server subclass that closes live WebSockets immediately on exit signals."""

    def __init__(self, config: uvicorn.Config, engine: DashboardEngine) -> None:
        """Bind Uvicorn configuration to Dazzle's engine for clean WebSocket shutdown."""
        super().__init__(config)
        self._engine = engine

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        """Signal open WebSocket loops to close on SIGINT/SIGTERM before Uvicorn waits on them."""
        # Uvicorn waits for active connections before calling FastAPI lifespan shutdown,
        # so waking WebSocket queues here avoids a timeout error when browser tabs are open.
        self._engine.close_subscribers()
        super().handle_exit(sig, frame)


def main() -> None:
    """CLI entry point for launching Dazzle or running one-time Google OAuth setup."""
    parser = argparse.ArgumentParser(description="Run the Dazzle personal dashboard.")
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "-c",
        "--config",
        default="dashboard.yaml",
        help="Path to dashboard.yaml (default: dashboard.yaml)",
    )
    parser.add_argument("--host", default=None, help="Override server host")
    parser.add_argument("--port", type=int, default=None, help="Override server port")
    parser.add_argument("--open", action="store_true", help="Open dashboard in your browser")
    parser.add_argument(
        "--google-auth",
        action="store_true",
        help="Run interactive Google Workspace OAuth setup and exit",
    )
    parser.add_argument(
        "--google-revoke",
        action="store_true",
        help="Revoke the saved Google OAuth token with Google and delete the local token file",
    )
    parser.add_argument(
        "--client-secret",
        default=None,
        help="Path to Google Desktop OAuth client_secret.json (for --google-auth)",
    )
    parser.add_argument(
        "--token-path",
        default=None,
        help="Output path for Google OAuth token JSON (default: .dazzle/google_token.json)",
    )
    parser.add_argument(
        "--google-scopes",
        default=None,
        help=(
            "Comma-separated Google OAuth scopes for --google-auth "
            "(default: tasks; options: tasks, tasks_readonly, docs, sheets, drive, all, or full URLs)"
        ),
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

    config_path = Path(args.config).expanduser().resolve()

    if args.google_auth:
        from dotenv import load_dotenv

        from dazzle.config import resolve_path
        from dazzle.sources.google import parse_google_scopes, run_google_oauth_setup

        base_dir = config_path.parent if config_path.exists() else Path.cwd()
        env_file = base_dir / ".env"
        if env_file.exists():
            load_dotenv(env_file, override=False)
        try:
            scopes = parse_google_scopes(args.google_scopes)
        except ValueError as exc:
            raise SystemExit(f"Error: {exc}") from exc
        token_target = resolve_path(args.token_path or ".dazzle/google_token.json", base_dir)
        run_google_oauth_setup(
            token_path=token_target,
            client_secret_path=args.client_secret,
            scopes=scopes,
            open_browser=True,
        )
        print(f"  Saved Google OAuth token to {token_target}\n")
        return

    if args.google_revoke:
        from dazzle.config import resolve_path
        from dazzle.sources.google import revoke_google_oauth_token

        base_dir = config_path.parent if config_path.exists() else Path.cwd()
        token_target = resolve_path(args.token_path or ".dazzle/google_token.json", base_dir)
        result = revoke_google_oauth_token(token_path=token_target)
        if not result["existed"]:
            print(f"\n  No Google OAuth token found at {token_target}\n")
            return
        if result["revoked_remotely"]:
            print(f"\n  Revoked Google OAuth token with Google and deleted {token_target}\n")
        else:
            print(f"\n  Deleted local Google OAuth token at {token_target}")
            if result["warning"]:
                print(f"  Note: {result['warning']}\n")
        return

    if not config_path.exists():
        raise SystemExit(f"Config file not found: {config_path}")

    app = create_app(config_path, cli_host=args.host)
    server_cfg = app.state.engine.config.server
    host = args.host or server_cfg.effective_host
    port = args.port or server_cfg.port

    display_host = "127.0.0.1" if host == "0.0.0.0" else host
    url = f"http://{display_host}:{port}"
    print(f"\n  Dazzle v{__version__} running at {url}")
    if server_cfg.network_access:
        print(f"  Home-network hosting ENABLED (bound to {host}, password auth active)")
    print(f"  Config: {config_path}\n")

    if args.open:
        _open_browser_when_ready(display_host, port, url)

    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="warning",
        timeout_graceful_shutdown=1,
    )
    server = _DazzleServer(config, app.state.engine)
    try:
        server.run()
    except KeyboardInterrupt:
        # Match uvicorn.run(): suppress the re-raised SIGINT traceback after graceful shutdown.
        pass


if __name__ == "__main__":
    main()
