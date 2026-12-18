"""Google Workspace & Google Tasks connectors with lightweight shared OAuth 2.0 (PKCE) helper."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import httpx

from dazzle.config import SourceConfig, resolve_path
from dazzle.models import SourcePayload, utc_now_iso
from dazzle.sources.file import _coerce_value, _render_markdown_sections, render_markdown_html
from dazzle.sources.todo_md import (
    _DUE_RE,
    _merge_tags,
    parse_due_date_input,
    parse_retention_days,
    parse_tags_input,
    should_show_completed_task,
    strip_due_token,
    strip_tag_tokens,
)

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
TASKS_API_BASE = "https://tasks.googleapis.com/tasks/v1"
DOCS_API_BASE = "https://docs.googleapis.com/v1"
SHEETS_API_BASE = "https://sheets.googleapis.com/v4"
DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"

# Short CLI aliases mapped to least-privilege Google OAuth 2.0 scope URLs.
# Notably, `drive` requests `drive.metadata.readonly` (not `drive.readonly`) so
# listing/searching files does not grant read access to every Drive file's body.
GOOGLE_SCOPE_ALIASES: dict[str, str] = {
    "tasks": "https://www.googleapis.com/auth/tasks",
    "tasks_readonly": "https://www.googleapis.com/auth/tasks.readonly",
    "docs": "https://www.googleapis.com/auth/documents.readonly",
    "sheets": "https://www.googleapis.com/auth/spreadsheets.readonly",
    "drive": "https://www.googleapis.com/auth/drive.metadata.readonly",
}

# Least-privilege default: only request Google Tasks unless the user opts in to more scopes.
DEFAULT_GOOGLE_SCOPES: list[str] = [
    GOOGLE_SCOPE_ALIASES["tasks"],
]

_ALL_SCOPE_KEYS: tuple[str, ...] = ("tasks", "docs", "sheets", "drive")


def parse_google_scopes(raw: str | list[str] | None) -> list[str]:
    """Parse CLI scope aliases or full Google OAuth URLs into a deduplicated scope list.

    Accepts comma-separated short aliases (``tasks``, ``tasks_readonly``, ``docs``,
    ``sheets``, ``drive``, ``all``) as well as full ``https://`` scope URLs.
    Returns :data:`DEFAULT_GOOGLE_SCOPES` (``tasks`` only) when *raw* is ``None``
    or empty.

    Args:
        raw: Comma-separated string, list of scope tokens, or ``None``.

    Returns:
        Ordered, deduplicated list of Google OAuth scope URLs.

    Raises:
        ValueError: If an unknown alias or invalid scope token is supplied.
    """
    if raw is None:
        return list(DEFAULT_GOOGLE_SCOPES)
    tokens = raw.split(",") if isinstance(raw, str) else list(raw)
    cleaned = [str(tok).strip() for tok in tokens if str(tok).strip()]
    if not cleaned:
        return list(DEFAULT_GOOGLE_SCOPES)

    resolved: list[str] = []
    for tok in cleaned:
        lower = tok.lower()
        if lower == "all":
            for key in _ALL_SCOPE_KEYS:
                url = GOOGLE_SCOPE_ALIASES[key]
                if url not in resolved:
                    resolved.append(url)
        elif lower in GOOGLE_SCOPE_ALIASES:
            url = GOOGLE_SCOPE_ALIASES[lower]
            if url not in resolved:
                resolved.append(url)
        elif tok.startswith("https://"):
            if tok not in resolved:
                resolved.append(tok)
        else:
            valid = ", ".join((*GOOGLE_SCOPE_ALIASES.keys(), "all"))
            raise ValueError(
                f"Unknown Google scope '{tok}'. Valid aliases: {valid} (or a full https:// scope URL)."
            )
    return resolved

_TAG_RE = re.compile(r"(?:^|\s)#([A-Za-z0-9_-]+)")
_GOOGLE_ID_RE = re.compile(r"/d/([A-Za-z0-9_-]+)")
_DRIVE_FOLDER_RE = re.compile(r"/folders/([A-Za-z0-9_-]+)")
# Strict allowlist for Google Drive folder/file IDs embedded in Drive `q` expressions.
_VALID_GOOGLE_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")

# Serializes concurrent Google OAuth token refreshes across asyncio.to_thread workers
# so parallel source fetches cannot race or corrupt the token file on disk.
_TOKEN_REFRESH_LOCK = threading.Lock()


def extract_google_id(raw: str) -> str:
    """Accept either a bare Google file/doc/sheet ID or a full Google Workspace URL."""
    text = raw.strip()
    m = _GOOGLE_ID_RE.search(text)
    if m:
        return m.group(1)
    m2 = _DRIVE_FOLDER_RE.search(text)
    if m2:
        return m2.group(1)
    return text


def resolve_token_path(params: dict[str, Any], base_dir: Path) -> Path:
    """Resolve the local OAuth token JSON path from config, env, or default location.

    Args:
        params: Source YAML extra parameters (may include ``token_path``).
        base_dir: Directory containing ``dashboard.yaml``.

    Returns:
        Absolute path to the token file.
    """
    raw = params.get("token_path") or os.environ.get("DAZZLE_GOOGLE_TOKEN_PATH") or ".dazzle/google_token.json"
    return resolve_path(raw, base_dir)


def _save_token_data(token_path: Path, token_data: dict[str, Any]) -> None:
    """Atomically persist OAuth token data to disk with owner-only permissions on POSIX.

    Creates the parent directory with mode ``0o700`` (POSIX), writes to a sibling temp
    file opened directly with mode ``0o600`` so the token is never world-readable,
    and swaps it into place via :func:`os.replace`.

    Args:
        token_path: Destination JSON file path.
        token_data: Token payload including access/refresh tokens and expiry timestamp.
    """
    token_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            # Restrict token directory (e.g. .dazzle/) to owner-only access on POSIX.
            os.chmod(token_path.parent, 0o700)
        except OSError:
            pass

    serialized = json.dumps(token_data, indent=2)
    tmp_path = token_path.parent / f".{token_path.name}.{secrets.token_hex(8)}.tmp"
    # Open the temp file with O_CREAT|O_EXCL and mode 0o600 from creation time to avoid
    # any brief window where a freshly written token file inherits a looser umask.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        fd = os.open(str(tmp_path), flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
        os.replace(tmp_path, token_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def load_client_credentials(
    client_secret_path: str | Path | None = None,
    base_dir: Path | None = None,
) -> tuple[str, str]:
    """Load OAuth client_id and client_secret from a Google Desktop JSON file or environment vars."""
    if client_secret_path:
        p = resolve_path(client_secret_path, base_dir or Path.cwd())
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
        block = raw.get("installed") or raw.get("web") or raw
        cid = block.get("client_id")
        csec = block.get("client_secret", "")
        if cid:
            return str(cid), str(csec)
        raise ValueError(f"No client_id found in {p}")

    env_path = os.environ.get("GOOGLE_CLIENT_SECRET_FILE")
    if env_path:
        return load_client_credentials(env_path, base_dir)

    cid = os.environ.get("GOOGLE_CLIENT_ID")
    csec = os.environ.get("GOOGLE_CLIENT_SECRET", "")
    if cid:
        return cid, csec

    raise RuntimeError(
        "Google OAuth client credentials not configured. "
        "Pass --client-secret path/to/client_secret.json or set GOOGLE_CLIENT_ID & GOOGLE_CLIENT_SECRET."
    )


def run_google_oauth_setup(
    *,
    token_path: Path,
    client_secret_path: str | Path | None = None,
    scopes: list[str] | None = None,
    open_browser: bool = True,
    timeout_seconds: float = 180.0,
) -> dict[str, Any]:
    """
    Run an interactive Desktop OAuth 2.0 (PKCE + loopback) login flow and persist tokens locally.
    Works identically on Linux and Windows with zero extra dependencies.
    """
    client_id, client_secret = load_client_credentials(client_secret_path, token_path.parent)
    scope_list = scopes or DEFAULT_GOOGLE_SCOPES

    # Generate PKCE (Proof Key for Code Exchange) verifier and S256 challenge so
    # Desktop OAuth works securely even without a confidential client secret.
    code_verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    state_token = secrets.token_urlsafe(24)

    result_box: dict[str, str | None] = {"code": None, "error": None}

    class _CallbackHandler(BaseHTTPRequestHandler):
        """Temporary loopback HTTP handler capturing Google's OAuth redirect code."""

        def do_GET(self) -> None:  # noqa: N802
            """Handle OAuth callback on ``/callback``, ignoring stray paths or bad states."""
            parsed = urllib.parse.urlparse(self.path)
            # Ignore stray browser/scanner requests (e.g. /favicon.ico) without aborting setup.
            if parsed.path != "/callback":
                self.send_response(404)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"Not Found")
                return

            qs = urllib.parse.parse_qs(parsed.query)
            # Reject mismatched OAuth state with 400 without recording a fatal error so a
            # stray request cannot disrupt the user's legitimate callback before timeout.
            if qs.get("state", [None])[0] != state_token:
                self.send_response(400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"<h2>Invalid OAuth state</h2><p>Please complete authorization from the original browser tab.</p>")
                return

            if "error" in qs:
                result_box["error"] = qs["error"][0]
            elif "code" in qs:
                result_box["code"] = qs["code"][0]
            else:
                result_box["error"] = "No authorization code returned."

            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            if result_box["code"]:
                msg = "<h2>Dazzle Google authorization complete!</h2><p>You can close this tab and return to Dazzle.</p>"
            else:
                err_safe = html.escape(result_box["error"] or "Unknown error")
                msg = f"<h2>Authorization failed</h2><p>{err_safe}</p>"
            self.wfile.write(msg.encode("utf-8"))

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            """Suppress default stderr HTTP request logging during OAuth callback."""
            return None

    server = HTTPServer(("127.0.0.1", 0), _CallbackHandler)
    port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{port}/callback"

    auth_params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(scope_list),
        "access_type": "offline",
        "prompt": "consent",
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "state": state_token,
    }
    auth_url = f"{GOOGLE_AUTH_URL}?{urllib.parse.urlencode(auth_params)}"

    print("\n  Authorize Dazzle with Google:")
    print(f"  Scopes: {', '.join(scope_list)}")
    print(f"  {auth_url}\n")
    if open_browser:
        webbrowser.open(auth_url)

    # Loop handle_request() until a valid /callback with matching state arrives or the deadline expires.
    deadline = time.monotonic() + timeout_seconds
    try:
        while result_box["code"] is None and result_box["error"] is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            server.timeout = remaining
            server.handle_request()
    finally:
        server.server_close()

    if result_box["error"] or not result_box["code"]:
        raise RuntimeError(f"Google OAuth failed: {result_box['error'] or 'Timed out waiting for callback'}")

    form_data = {
        "client_id": client_id,
        "code": result_box["code"],
        "code_verifier": code_verifier,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    }
    if client_secret:
        form_data["client_secret"] = client_secret

    with httpx.Client(timeout=20.0) as client:
        resp = client.post(GOOGLE_TOKEN_URL, data=form_data)
        resp.raise_for_status()
        tokens = resp.json()

    expires_in = int(tokens.get("expires_in", 3600))
    stored = {
        "access_token": tokens["access_token"],
        "refresh_token": tokens.get("refresh_token"),
        "token_type": tokens.get("token_type", "Bearer"),
        "scope": tokens.get("scope", " ".join(scope_list)),
        "expires_at": int(time.time()) + expires_in,
        "client_id": client_id,
        "client_secret": client_secret,
    }
    _save_token_data(token_path, stored)
    return stored


def revoke_google_oauth_token(*, token_path: Path) -> dict[str, Any]:
    """Revoke the stored Google OAuth token with Google and delete the local token file.

    Attempts to revoke the ``refresh_token`` (or ``access_token`` if no refresh token
    is present) via Google's OAuth 2.0 revocation endpoint, and removes *token_path*
    from disk even if the remote token was already expired or revoked.

    Args:
        token_path: Path to the saved local Google OAuth token JSON file.

    Returns:
        Summary dict with ``existed``, ``revoked_remotely``, ``deleted_local``, and
        optional ``warning`` string.
    """
    if not token_path.exists():
        return {
            "existed": False,
            "revoked_remotely": False,
            "deleted_local": False,
            "warning": None,
        }

    token_to_revoke: str | None = None
    warning: str | None = None
    try:
        data = json.loads(token_path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            token_to_revoke = data.get("refresh_token") or data.get("access_token")
    except (OSError, json.JSONDecodeError) as exc:
        warning = f"Could not parse local token file before deletion: {exc}"

    revoked_remotely = False
    if token_to_revoke:
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.post(
                    GOOGLE_REVOKE_URL,
                    data={"token": str(token_to_revoke)},
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
            if resp.status_code == 200:
                revoked_remotely = True
            else:
                warning = f"Google revoke endpoint returned HTTP {resp.status_code} (token may already be revoked)."
        except httpx.HTTPError as exc:
            warning = f"Could not reach Google revoke endpoint ({exc}); deleting local token file anyway."

    token_path.unlink(missing_ok=True)
    return {
        "existed": True,
        "revoked_remotely": revoked_remotely,
        "deleted_local": True,
        "warning": warning,
    }


def get_google_access_token(params: dict[str, Any], base_dir: Path) -> str:
    """Return a valid Google OAuth access token, refreshing automatically when expired."""
    # Reject inline access_token keys in dashboard.yaml to avoid committing tokens to git
    # or exposing them via /api/config/editor; use DAZZLE_GOOGLE_ACCESS_TOKEN env var for CI/tests.
    if params.get("access_token"):
        raise ValueError(
            "Inline 'access_token' in dashboard.yaml is not supported for security reasons. "
            "Run `dazzle --google-auth` or set the DAZZLE_GOOGLE_ACCESS_TOKEN environment variable."
        )
    direct = os.environ.get("DAZZLE_GOOGLE_ACCESS_TOKEN")
    if direct:
        return str(direct)

    token_path = resolve_token_path(params, base_dir)
    if not token_path.exists():
        raise RuntimeError(
            f"Google OAuth token not found at {token_path}. "
            "Run `dazzle --google-auth --client-secret path/to/client_secret.json` to connect your account."
        )

    token_data = json.loads(token_path.read_text(encoding="utf-8-sig"))
    access_token = token_data.get("access_token")
    expires_at = float(token_data.get("expires_at", 0))

    if access_token and (expires_at == 0 or time.time() < expires_at - 60):
        return str(access_token)

    # Acquire a process-wide lock before refreshing and re-read from disk so concurrent
    # source fetches reuse a freshly written token instead of racing on refresh/write.
    with _TOKEN_REFRESH_LOCK:
        token_data = json.loads(token_path.read_text(encoding="utf-8-sig"))
        access_token = token_data.get("access_token")
        expires_at = float(token_data.get("expires_at", 0))
        if access_token and (expires_at == 0 or time.time() < expires_at - 60):
            return str(access_token)

        refresh_token = token_data.get("refresh_token")
        if not refresh_token:
            raise RuntimeError(
                f"Google access token in {token_path} expired and has no refresh_token. Re-run `dazzle --google-auth`."
            )

        client_id = token_data.get("client_id") or os.environ.get("GOOGLE_CLIENT_ID")
        client_secret = token_data.get("client_secret") or os.environ.get("GOOGLE_CLIENT_SECRET", "")
        if not client_id:
            raise RuntimeError("Missing client_id for Google token refresh. Re-run `dazzle --google-auth`.")

        refresh_body = {
            "client_id": client_id,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
        if client_secret:
            refresh_body["client_secret"] = client_secret

        with httpx.Client(timeout=15.0) as client:
            resp = client.post(GOOGLE_TOKEN_URL, data=refresh_body)
            resp.raise_for_status()
            refreshed = resp.json()

        token_data["access_token"] = refreshed["access_token"]
        token_data["expires_at"] = int(time.time()) + int(refreshed.get("expires_in", 3600))
        if refreshed.get("refresh_token"):
            token_data["refresh_token"] = refreshed["refresh_token"]
        _save_token_data(token_path, token_data)
        return str(token_data["access_token"])


def _google_headers(token: str) -> dict[str, str]:
    """Build standard Bearer-authenticated JSON request headers for Google APIs."""
    return {"Authorization": f"Bearer {token}", "Accept": "application/json"}


# --- Google Tasks (Bidirectional Checklist) ---------------------------------------


def _resolve_tasklist(
    client: httpx.Client,
    headers: dict[str, str],
    params: dict[str, Any],
) -> tuple[str, str]:
    """Return (tasklist_id, display_title), supporting either tasklist ID or human list name."""
    raw_list = str(params.get("tasklist") or "@default")
    list_name = params.get("tasklist_name")
    if not list_name:
        return raw_list, str(params.get("section") or ("Google Tasks" if raw_list == "@default" else raw_list))

    resp = client.get(f"{TASKS_API_BASE}/users/@me/lists", headers=headers)
    resp.raise_for_status()
    for item in resp.json().get("items", []):
        if str(item.get("title", "")).strip().lower() == str(list_name).strip().lower():
            return str(item["id"]), str(item["title"])
    raise ValueError(f"Google Tasks list '{list_name}' not found.")


def fetch_google_tasks(source_cfg: SourceConfig, base_dir: Path) -> SourcePayload:
    """Fetch personal tasks from Google Tasks into the shared interactive checklist shape.

    Applies ``completed_retention_days`` (default ``0`` = show completed tasks on
    the day they were completed, hide older ones) and ``hide_undated_completed``
    (default ``True``) so completed items automatically age off the list.

    Args:
        source_cfg: Validated YAML source config for ``google_tasks``.
        base_dir: Directory containing ``dashboard.yaml``.

    Returns:
        A ``checklist`` :class:`SourcePayload` with visible tasks and aging counts.
    """
    params = source_cfg.extra_params()
    token = get_google_access_token(params, base_dir)
    headers = _google_headers(token)
    show_completed = bool(params.get("show_completed", True))
    max_results = int(params.get("max_results", 100))
    retention_days = parse_retention_days(params, default=0)
    hide_undated = bool(params.get("hide_undated_completed", True))

    with httpx.Client(timeout=15.0) as client:
        tasklist_id, list_title = _resolve_tasklist(client, headers, params)
        resp = client.get(
            f"{TASKS_API_BASE}/lists/{urllib.parse.quote(tasklist_id, safe='')}/tasks",
            headers=headers,
            params={
                "showCompleted": str(show_completed).lower(),
                "showHidden": str(show_completed).lower(),
                "maxResults": max_results,
            },
        )
        resp.raise_for_status()
        raw_items = resp.json().get("items", [])

    items: list[dict[str, Any]] = []
    hidden_completed = 0
    for task in raw_items:
        title = str(task.get("title") or "").strip()
        if not title:
            continue
        due_raw = task.get("due")
        due_str = str(due_raw)[:10] if due_raw else None
        done = task.get("status") == "completed"
        completed_raw = task.get("completed")
        completed_str = str(completed_raw)[:10] if completed_raw else None

        if done:
            if not show_completed:
                hidden_completed += 1
                continue
            if not should_show_completed_task(
                str(completed_raw) if completed_raw else None,
                retention_days=retention_days,
                hide_undated=hide_undated,
            ):
                hidden_completed += 1
                continue

        # Strip redundant inline due and #tag tokens from display text while keeping raw titles in Google Tasks.
        display_title = strip_due_token(title) if due_str else title
        tags = _TAG_RE.findall(display_title)
        if tags:
            display_title = strip_tag_tokens(display_title)
        items.append(
            {
                "id": str(task["id"]),
                "text": display_title or title,
                "done": done,
                "section": list_title,
                "tags": tags,
                "due": due_str,
                "completed_at": completed_str if done else None,
                "notes": task.get("notes") or "",
            }
        )

    open_count = sum(1 for item in items if not item["done"])
    return SourcePayload(
        shape="checklist",
        data=items,
        meta={
            "editable": True,
            "provider": "google_tasks",
            "tasklist": tasklist_id,
            "list_title": list_title,
            "total": len(items),
            "open": open_count,
            "done": len(items) - open_count,
            "hidden_completed": hidden_completed,
            "completed_retention_days": retention_days,
        },
    )


def mutate_google_tasks(
    source_cfg: SourceConfig,
    action: str,
    payload: dict[str, Any],
    base_dir: Path,
) -> SourcePayload:
    """Apply interactive checklist add/toggle/edit/delete mutations directly to Google Tasks."""
    params = source_cfg.extra_params()
    token = get_google_access_token(params, base_dir)
    headers = {**_google_headers(token), "Content-Type": "application/json"}

    with httpx.Client(timeout=15.0) as client:
        tasklist_id, _ = _resolve_tasklist(client, headers, params)
        list_url = f"{TASKS_API_BASE}/lists/{urllib.parse.quote(tasklist_id, safe='')}/tasks"

        if action == "add":
            text = str(payload.get("text", "")).strip()
            if not text:
                raise ValueError("Task text cannot be empty.")
            due_match = _DUE_RE.search(text)
            clean_title = strip_due_token(text) if due_match else text
            # Keep the raw text only if stripping the due token would leave an empty title.
            body: dict[str, Any] = {"title": clean_title or text}
            if due_match:
                body["due"] = f"{due_match.group(1)}T00:00:00.000Z"
            if payload.get("notes"):
                body["notes"] = str(payload["notes"])
            resp = client.post(list_url, headers=headers, json=body)
            resp.raise_for_status()

        elif action == "toggle":
            task_id = str(payload.get("id") or "")
            if not task_id:
                raise ValueError("toggle requires task 'id'.")
            task_url = f"{list_url}/{urllib.parse.quote(task_id, safe='')}"
            if "done" in payload and payload["done"] is not None:
                mark_done = bool(payload["done"])
            else:
                cur = client.get(task_url, headers=headers)
                cur.raise_for_status()
                mark_done = cur.json().get("status") != "completed"
            patch_body: dict[str, Any] = {"status": "completed" if mark_done else "needsAction"}
            # Stamp an RFC 3339 completion timestamp when marking done so retention
            # filtering immediately recognizes the task as completed today.
            if mark_done:
                patch_body["completed"] = utc_now_iso()
            else:
                patch_body["completed"] = None
            resp = client.patch(task_url, headers=headers, json=patch_body)
            resp.raise_for_status()

        elif action == "edit":
            task_id = str(payload.get("id") or "")
            new_text = str(payload.get("text", "")).strip()
            if not task_id or not new_text:
                raise ValueError("edit requires task 'id' and non-empty 'text'.")
            task_url = f"{list_url}/{urllib.parse.quote(task_id, safe='')}"
            due_match = _DUE_RE.search(new_text)
            without_due = strip_due_token(new_text) if due_match else new_text
            inline_tags = _TAG_RE.findall(without_due)
            base_title = strip_tag_tokens(without_due) if inline_tags else without_due
            if not base_title:
                raise ValueError("Task text cannot be empty.")

            if "tags" in payload:
                final_tags = _merge_tags(parse_tags_input(payload.get("tags")), inline_tags)
            else:
                cur = client.get(task_url, headers=headers)
                cur.raise_for_status()
                existing_title = str(cur.json().get("title") or "")
                final_tags = _merge_tags(_TAG_RE.findall(existing_title), inline_tags)

            tag_suffix = " ".join(f"#{t}" for t in final_tags)
            patch_body: dict[str, Any] = {
                "title": f"{base_title} {tag_suffix}".strip() if tag_suffix else base_title
            }
            if "due" in payload:
                new_due = parse_due_date_input(payload.get("due"))
                patch_body["due"] = f"{new_due}T00:00:00.000Z" if new_due else None
            elif due_match:
                patch_body["due"] = f"{due_match.group(1)}T00:00:00.000Z"
            resp = client.patch(task_url, headers=headers, json=patch_body)
            resp.raise_for_status()

        elif action == "set_due":
            task_id = str(payload.get("id") or "")
            if not task_id:
                raise ValueError("set_due requires task 'id'.")
            new_due = parse_due_date_input(payload.get("due"))
            task_url = f"{list_url}/{urllib.parse.quote(task_id, safe='')}"
            patch_body = {"due": f"{new_due}T00:00:00.000Z" if new_due else None}
            resp = client.patch(task_url, headers=headers, json=patch_body)
            resp.raise_for_status()

        elif action == "set_tags":
            task_id = str(payload.get("id") or "")
            if not task_id:
                raise ValueError("set_tags requires task 'id'.")
            new_tags = parse_tags_input(payload.get("tags"))
            task_url = f"{list_url}/{urllib.parse.quote(task_id, safe='')}"
            cur = client.get(task_url, headers=headers)
            cur.raise_for_status()
            existing_title = str(cur.json().get("title") or "")
            base_title = strip_tag_tokens(existing_title) or existing_title.strip()
            tag_suffix = " ".join(f"#{t}" for t in new_tags)
            next_title = f"{base_title} {tag_suffix}".strip() if tag_suffix else base_title
            resp = client.patch(task_url, headers=headers, json={"title": next_title})
            resp.raise_for_status()

        elif action == "delete":
            task_id = str(payload.get("id") or "")
            if not task_id:
                raise ValueError("delete requires task 'id'.")
            task_url = f"{list_url}/{urllib.parse.quote(task_id, safe='')}"
            resp = client.delete(task_url, headers=headers)
            resp.raise_for_status()

        else:
            raise ValueError(f"Unsupported google_tasks action '{action}'.")

    return fetch_google_tasks(source_cfg, base_dir)


# --- Google Sheets ----------------------------------------------------------------


def fetch_google_sheet(source_cfg: SourceConfig, base_dir: Path) -> SourcePayload:
    """Read a Google Sheet range into tabular rows (ready for tables, KPIs, or Plotly charts)."""
    params = source_cfg.extra_params()
    raw_id = params.get("spreadsheet_id") or params.get("url") or params.get("id")
    if not raw_id:
        raise ValueError("google_sheet source requires 'spreadsheet_id' (or 'url').")
    spreadsheet_id = extract_google_id(str(raw_id))
    cell_range = str(params.get("range") or params.get("sheet") or "Sheet1")
    has_header = bool(params.get("has_header", True))

    token = get_google_access_token(params, base_dir)
    headers = _google_headers(token)

    encoded_range = urllib.parse.quote(cell_range, safe="")
    url = f"{SHEETS_API_BASE}/spreadsheets/{urllib.parse.quote(spreadsheet_id, safe='')}/values/{encoded_range}"

    with httpx.Client(timeout=15.0) as client:
        resp = client.get(url, headers=headers)
        resp.raise_for_status()
        values: list[list[Any]] = resp.json().get("values", [])

    if not values:
        return SourcePayload(
            shape="tabular",
            data=[],
            meta={"spreadsheet_id": spreadsheet_id, "range": cell_range, "rows": 0},
        )

    if has_header:
        col_names = [str(c).strip() or f"col_{i}" for i, c in enumerate(values[0])]
        data_rows = values[1:]
    else:
        max_len = max(len(r) for r in values)
        col_names = [f"col_{i}" for i in range(max_len)]
        data_rows = values

    rows: list[dict[str, Any]] = []
    for raw_row in data_rows:
        if not any(str(cell).strip() for cell in raw_row):
            continue
        padded = list(raw_row) + [""] * max(0, len(col_names) - len(raw_row))
        rows.append({col: _coerce_value(str(val)) for col, val in zip(col_names, padded)})

    return SourcePayload(
        shape="tabular",
        data=rows,
        meta={"spreadsheet_id": spreadsheet_id, "range": cell_range, "rows": len(rows)},
    )


# --- Google Docs ------------------------------------------------------------------


def _google_doc_to_markdown(doc_json: dict[str, Any]) -> str:
    """Convert Google Docs REST JSON body content into clean Markdown."""
    heading_map = {
        "HEADING_1": "# ",
        "HEADING_2": "## ",
        "HEADING_3": "### ",
        "HEADING_4": "#### ",
        "HEADING_5": "##### ",
        "HEADING_6": "###### ",
    }
    lines: list[str] = []
    content = (doc_json.get("body") or {}).get("content") or []

    for element in content:
        para = element.get("paragraph")
        if para:
            style = (para.get("paragraphStyle") or {}).get("namedStyleType", "NORMAL_TEXT")
            prefix = heading_map.get(style, "")
            if not prefix and para.get("bullet"):
                prefix = "- "
            parts: list[str] = []
            for pe in para.get("elements") or []:
                run = pe.get("textRun")
                if run and isinstance(run.get("content"), str):
                    # Escape &, <, > so Doc text is never interpreted as raw HTML by Python-Markdown.
                    parts.append(html.escape(run["content"], quote=False))
            text = "".join(parts).rstrip("\r\n")
            if text.strip():
                lines.append(f"{prefix}{text.strip()}")
            else:
                lines.append("")
            continue

        table = element.get("table")
        if table:
            table_rows: list[list[str]] = []
            for trow in table.get("tableRows") or []:
                cells: list[str] = []
                for cell in trow.get("tableCells") or []:
                    cell_parts: list[str] = []
                    for ce in cell.get("content") or []:
                        cp = ce.get("paragraph")
                        if cp:
                            for pe in cp.get("elements") or []:
                                run = pe.get("textRun")
                                if run and isinstance(run.get("content"), str):
                                    # Escape &, <, > in table cell text runs before Markdown rendering.
                                    cell_parts.append(html.escape(run["content"].strip(), quote=False))
                    cells.append(" ".join(p for p in cell_parts if p).replace("|", "\\|"))
                if cells:
                    table_rows.append(cells)
            if table_rows:
                lines.append("| " + " | ".join(table_rows[0]) + " |")
                lines.append("| " + " | ".join(["---"] * len(table_rows[0])) + " |")
                for r in table_rows[1:]:
                    padded = r + [""] * max(0, len(table_rows[0]) - len(r))
                    lines.append("| " + " | ".join(padded[: len(table_rows[0])]) + " |")
                lines.append("")

    return "\n".join(lines).strip()


def fetch_google_doc(source_cfg: SourceConfig, base_dir: Path) -> SourcePayload:
    """Read a Google Doc into a structured Markdown card (with collapsible ## sections)."""
    params = source_cfg.extra_params()
    raw_id = params.get("document_id") or params.get("url") or params.get("id")
    if not raw_id:
        raise ValueError("google_doc source requires 'document_id' (or 'url').")
    document_id = extract_google_id(str(raw_id))

    token = get_google_access_token(params, base_dir)
    headers = _google_headers(token)
    url = f"{DOCS_API_BASE}/documents/{urllib.parse.quote(document_id, safe='')}"

    with httpx.Client(timeout=15.0) as client:
        resp = client.get(url, headers=headers)
        resp.raise_for_status()
        doc_json = resp.json()

    title = str(doc_json.get("title") or f"Google Doc {document_id[:8]}")
    md_text = _google_doc_to_markdown(doc_json)
    full_html = render_markdown_html(md_text)

    doc = {
        "name": title,
        "file": f"https://docs.google.com/document/d/{document_id}/edit",
        "frontmatter": {"source": "Google Docs"},
        "markdown": md_text,
        "html": full_html,
        "sections": _render_markdown_sections(md_text),
    }
    return SourcePayload(
        shape="markdown",
        data={"documents": [doc]},
        meta={"document_id": document_id, "title": title, "count": 1},
    )


# --- Google Drive -----------------------------------------------------------------


def _friendly_mime(mime_type: str) -> str:
    """Convert a Google Drive MIME type into a concise human-readable label."""
    mapping = {
        "application/vnd.google-apps.document": "Google Doc",
        "application/vnd.google-apps.spreadsheet": "Google Sheet",
        "application/vnd.google-apps.presentation": "Google Slides",
        "application/vnd.google-apps.folder": "Folder",
        "application/pdf": "PDF",
    }
    return mapping.get(mime_type, mime_type.rsplit("/", 1)[-1])


def _escape_drive_query_literal(value: str) -> str:
    """Escape backslashes and single quotes for Google Drive API v3 ``q`` string literals."""
    return value.replace("\\", "\\\\").replace("'", "\\'")


def fetch_google_drive(source_cfg: SourceConfig, base_dir: Path) -> SourcePayload:
    """List or search files in Google Drive into a clean tabular view with clickable links."""
    params = source_cfg.extra_params()
    token = get_google_access_token(params, base_dir)
    headers = _google_headers(token)

    limit = int(params.get("limit", 25))
    order_by = str(params.get("order_by") or "modifiedTime desc")
    q_parts = ["trashed = false"]
    if params.get("folder_id"):
        fid = extract_google_id(str(params["folder_id"]))
        # Validate folder_id strictly before embedding in the Drive query expression.
        if not _VALID_GOOGLE_ID_RE.fullmatch(fid):
            raise ValueError(
                f"Invalid Google Drive folder_id '{fid}'. Expected letters, digits, hyphens, or underscores."
            )
        safe_fid = _escape_drive_query_literal(fid)
        q_parts.append(f"'{safe_fid}' in parents")
    if params.get("query"):
        # Intentional raw Drive API v3 query passthrough configured by the dashboard author.
        q_parts.append(f"({params['query']})")

    with httpx.Client(timeout=15.0) as client:
        resp = client.get(
            f"{DRIVE_API_BASE}/files",
            headers=headers,
            params={
                "q": " and ".join(q_parts),
                "pageSize": limit,
                "orderBy": order_by,
                "fields": "files(id,name,mimeType,modifiedTime,webViewLink,owners(displayName))",
            },
        )
        resp.raise_for_status()
        files = resp.json().get("files", [])

    rows: list[dict[str, Any]] = []
    for f in files:
        owners = f.get("owners") or []
        owner = owners[0].get("displayName", "") if owners and isinstance(owners[0], dict) else ""
        rows.append(
            {
                "name": f.get("name", ""),
                "type": _friendly_mime(str(f.get("mimeType", ""))),
                "modified": str(f.get("modifiedTime", ""))[:16].replace("T", " "),
                "owner": owner,
                "link": f.get("webViewLink", ""),
            }
        )

    return SourcePayload(
        shape="tabular",
        data=rows,
        meta={"count": len(rows), "query": " and ".join(q_parts)},
    )
