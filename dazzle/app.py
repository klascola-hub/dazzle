"""FastAPI application, WebSocket live updates, and CLI entry point for Dazzle."""

from __future__ import annotations

import argparse
import asyncio
import logging
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import plotly
import uvicorn
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from dazzle.engine import DashboardEngine

STATIC_DIR = Path(__file__).parent / "static"
PLOTLY_JS_PATH = Path(plotly.__file__).parent / "package_data" / "plotly.min.js"


class ActionRequest(BaseModel):
    action: str
    payload: dict[str, Any] = {}


def create_app(config_path: str | Path = "dashboard.yaml") -> FastAPI:
    """Create the FastAPI app wired to a DashboardEngine for the given config file."""
    engine = DashboardEngine(config_path)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await engine.start()
        try:
            yield
        finally:
            await engine.stop()

    app = FastAPI(title="Dazzle Dashboard", lifespan=lifespan)
    app.state.engine = engine
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/vendor/plotly.min.js", include_in_schema=False)
    async def vendor_plotly() -> FileResponse:
        if not PLOTLY_JS_PATH.exists():
            raise HTTPException(status_code=404, detail="Bundled plotly.min.js not found")
        return FileResponse(
            PLOTLY_JS_PATH,
            media_type="application/javascript",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/api/dashboard")
    async def get_dashboard() -> dict[str, Any]:
        return engine.build_dashboard_snapshot()

    @app.get("/api/sources")
    async def list_sources() -> dict[str, Any]:
        states = engine.store.get_all_states()
        return {
            sid: (states[sid].model_dump() if sid in states else {"source_id": sid, "status": "pending"})
            for sid in engine.config.sources
        }

    @app.get("/api/sources/{source_id}")
    async def get_source(source_id: str) -> dict[str, Any]:
        if source_id not in engine.config.sources:
            raise HTTPException(status_code=404, detail=f"Unknown source '{source_id}'")
        state = engine.store.get_state(source_id)
        if state is None:
            return {"source_id": source_id, "status": "pending"}
        return state.model_dump()

    @app.post("/api/sources/{source_id}/refresh")
    async def refresh_one(source_id: str) -> dict[str, Any]:
        if source_id not in engine.config.sources:
            raise HTTPException(status_code=404, detail=f"Unknown source '{source_id}'")
        state = await engine.refresh_source(source_id)
        return state.model_dump()

    @app.post("/api/refresh")
    async def refresh_all() -> dict[str, str]:
        await engine.refresh_all()
        return {"status": "ok"}

    @app.post("/api/sources/{source_id}/actions")
    async def run_action(source_id: str, req: ActionRequest) -> dict[str, Any]:
        if source_id not in engine.config.sources:
            raise HTTPException(status_code=404, detail=f"Unknown source '{source_id}'")
        try:
            state = await engine.apply_source_action(source_id, req.action, req.payload)
            return state.model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.websocket("/ws")
    async def websocket_updates(ws: WebSocket) -> None:
        await ws.accept()
        queue = engine.subscribe()
        try:
            await ws.send_json({"type": "connected"})
            while True:
                event = await queue.get()
                if event is None:
                    await ws.close()
                    break
                await ws.send_json(event)
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        finally:
            engine.unsubscribe(queue)

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Dazzle personal dashboard.")
    parser.add_argument(
        "-c",
        "--config",
        default="dashboard.yaml",
        help="Path to dashboard.yaml (default: dashboard.yaml)",
    )
    parser.add_argument("--host", default=None, help="Override server host")
    parser.add_argument("--port", type=int, default=None, help="Override server port")
    parser.add_argument("--open", action="store_true", help="Open dashboard in your browser")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

    config_path = Path(args.config).expanduser().resolve()
    if not config_path.exists():
        raise SystemExit(f"Config file not found: {config_path}")

    app = create_app(config_path)
    server_cfg = app.state.engine.config.server
    host = args.host or server_cfg.effective_host
    port = args.port or server_cfg.port

    display_host = "127.0.0.1" if host == "0.0.0.0" else host
    url = f"http://{display_host}:{port}"
    print(f"\n  Dazzle running at {url}")
    print(f"  Config: {config_path}\n")

    if args.open:
        webbrowser.open(url)

    uvicorn.run(
        app,
        host=host,
        port=port,
        log_level="warning",
        timeout_graceful_shutdown=1,
    )


if __name__ == "__main__":
    main()
