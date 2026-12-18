"""Background scheduler, file watcher, transform pipeline, and panel renderer."""

from __future__ import annotations

import asyncio
import html
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import yaml
from dotenv import load_dotenv
from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from dazzle import __version__
from dazzle.agent import AgentManager
from dazzle.charts import build_plotly_figure
from dazzle.config import (
    DashboardConfig,
    PanelConfig,
    SourceConfig,
    expand_env_vars,
    is_sensitive_env_var,
    load_config,
    resolve_path,
)
from dazzle.models import SourcePayload, SourceState
from dazzle.sources import SOURCE_FETCHERS, fetch_source, get_watched_paths, mutate_source
from dazzle.sources.script import coerce_to_payload, load_python_callable, split_python_spec
from dazzle.store import DashboardStore
from dazzle.yaml_editor import (
    EDITOR_SCHEMA,
    atomic_write_text,
    extract_source_fields,
    read_raw_yaml_file,
    update_dashboard_yaml,
    validate_raw_yaml,
)

logger = logging.getLogger("dazzle")


class _ChangeHandler(FileSystemEventHandler):
    """Debounced watchdog handler that forwards file changes onto the asyncio loop."""

    def __init__(self, loop: asyncio.AbstractEventLoop, callback: Callable[[Path], Awaitable[None]]) -> None:
        """Bind the watchdog handler to an asyncio event loop and async change callback."""
        self._loop = loop
        self._callback = callback
        self._last_seen: dict[str, float] = {}

    def _dispatch(self, raw_path: str | bytes) -> None:
        """Debounce rapid filesystem events (250ms per path) and schedule the async callback."""
        path = Path(raw_path.decode() if isinstance(raw_path, bytes) else raw_path).resolve()
        now = time.monotonic()
        # Normalize case so Windows editors emitting mixed-case paths still debounce properly.
        key = os.path.normcase(str(path))
        if now - self._last_seen.get(key, 0.0) < 0.25:
            return
        self._last_seen[key] = now
        if self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self._callback(path), self._loop)

    def on_modified(self, event: FileSystemEvent) -> None:
        """Forward non-directory file modification events to the debounced dispatcher."""
        if not event.is_directory:
            self._dispatch(event.src_path)

    def on_created(self, event: FileSystemEvent) -> None:
        """Forward newly created file events (e.g., atomic save temp-file swaps)."""
        if not event.is_directory:
            self._dispatch(event.src_path)

    def on_moved(self, event: FileSystemEvent) -> None:
        """Forward moved/renamed destination file events (used by atomic editors and OneDrive)."""
        if not event.is_directory and getattr(event, "dest_path", None):
            self._dispatch(event.dest_path)


class DashboardEngine:
    """Coordinates config hot-reload, background polling, file watching, and panel rendering."""

    def __init__(self, config_path: str | Path) -> None:
        """Load the initial ``dashboard.yaml``, open SQLite storage, and create the agent manager."""
        self.config_path = Path(config_path).expanduser().resolve()
        self.config, self.base_dir = load_config(self.config_path)
        db_file = resolve_path(self.config.server.db_path, self.base_dir)
        self.store = DashboardStore(db_file)
        self.config_error: str | None = None

        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: list[asyncio.Task[Any]] = []
        self._observer: Observer | None = None
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._source_locks: dict[str, asyncio.Lock] = {}
        self._config_lock = asyncio.Lock()
        self._suppress_config_reload_until: float = 0.0
        self._started = False
        self._watched_sources: dict[Path, set[str]] = {}
        self._watched_plugin_files: set[Path] = set()
        self._shutting_down = False
        self.agent_manager = AgentManager(self.base_dir, self.broadcast)

    @property
    def is_shutting_down(self) -> bool:
        """Return ``True`` once shutdown has been signaled to WebSocket subscribers."""
        return self._shutting_down

    # --- Lifecycle -----------------------------------------------------------------

    async def start(self) -> None:
        """Start background source polling tasks and the watchdog filesystem observer."""
        self._shutting_down = False
        self._started = True
        self._loop = asyncio.get_running_loop()
        self._start_schedulers()
        self._start_watcher()

    def close_subscribers(self) -> None:
        """Signal all active WebSocket subscriber loops to close cleanly on shutdown.

        Safe to call from OS signal handlers (such as ``SIGINT`` / ``SIGTERM``)
        because it schedules queue notifications via ``call_soon_threadsafe``.
        """
        self._shutting_down = True

        def _signal_all() -> None:
            for queue in list(self._subscribers):
                # Evict queued events if a slow client filled the buffer so None is never dropped.
                while queue.full():
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                try:
                    # Sentinel None signals open WebSocket loops to terminate cleanly on shutdown.
                    queue.put_nowait(None)  # type: ignore[arg-type]
                except asyncio.QueueFull:
                    pass

        if self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(_signal_all)
        else:
            _signal_all()

    async def stop(self) -> None:
        """Gracefully close WebSocket subscribers, agent subprocesses, schedulers, and SQLite."""
        self._started = False
        self.close_subscribers()
        await self.agent_manager.stop_all()
        await self._stop_schedulers()
        self._stop_watcher()
        self.store.close()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        """Register a new WebSocket client event queue and return it."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=64)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        """Remove a disconnected WebSocket client queue from the broadcast set."""
        self._subscribers.discard(queue)

    async def broadcast(self, event: dict[str, Any]) -> None:
        """Push a JSON event to all connected WebSocket clients, dropping oldest if backlogged."""
        for queue in list(self._subscribers):
            if queue.full():
                try:
                    # Drop the oldest queued event so slow clients never stall live broadcasts.
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass

    # --- Scheduling & File Watching ------------------------------------------------

    def _start_schedulers(self, skip_initial_refresh: set[str] | None = None) -> None:
        """Spawn one background refresh task per configured data source."""
        skip = skip_initial_refresh or set()
        for source_id, source_cfg in self.config.sources.items():
            self._source_locks.setdefault(source_id, asyncio.Lock())
            task = asyncio.create_task(
                self._source_loop(
                    source_id,
                    source_cfg,
                    initial_refresh=source_id not in skip,
                ),
                name=f"dazzle-source-{source_id}",
            )
            self._tasks.append(task)

    async def _stop_schedulers(self) -> None:
        """Cancel and await all active source polling tasks."""
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    async def _source_loop(
        self,
        source_id: str,
        source_cfg: SourceConfig,
        *,
        initial_refresh: bool = True,
    ) -> None:
        """Fetch *source_id* on startup (unless skipped) and repeat on its configured interval."""
        if initial_refresh:
            await self.refresh_source(source_id)
        interval = source_cfg.interval_seconds
        if not interval:
            return
        while True:
            await asyncio.sleep(interval)
            await self.refresh_source(source_id)

    def _start_watcher(self) -> None:
        """Watch ``dashboard.yaml``, watched source files/folders, and referenced Python plugins."""
        if self._loop is None:
            return
        self._watched_sources.clear()
        self._watched_plugin_files.clear()

        watch_dirs: set[Path] = {self.config_path.parent}

        for source_id, source_cfg in self.config.sources.items():
            for target in get_watched_paths(source_cfg, self.base_dir):
                self._watched_sources.setdefault(target, set()).add(source_id)
                watch_dirs.add(target if target.is_dir() else target.parent)
            if source_cfg.transform:
                parts = split_python_spec(source_cfg.transform)
                if parts is not None:
                    p = resolve_path(parts[0], self.base_dir)
                    self._watched_plugin_files.add(p)
                    watch_dirs.add(p.parent)

        for tab in self.config.tabs:
            for panel in tab.panels:
                if panel.transform:
                    parts = split_python_spec(panel.transform)
                    if parts is not None:
                        p = resolve_path(parts[0], self.base_dir)
                        self._watched_plugin_files.add(p)
                        watch_dirs.add(p.parent)
                if panel.visual.python_chart:
                    parts = split_python_spec(panel.visual.python_chart)
                    if parts is not None:
                        p = resolve_path(parts[0], self.base_dir)
                        self._watched_plugin_files.add(p)
                        watch_dirs.add(p.parent)

        handler = _ChangeHandler(self._loop, self._handle_file_change)
        observer = Observer()
        for directory in watch_dirs:
            if directory.exists() and directory.is_dir():
                observer.schedule(handler, str(directory), recursive=False)
        observer.daemon = True
        observer.start()
        self._observer = observer

    def _stop_watcher(self) -> None:
        """Stop and join the watchdog filesystem observer thread if running."""
        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout=2)
            self._observer = None

    async def _handle_file_change(self, changed_path: Path) -> None:
        """Route a changed file path to config reload, plugin refresh, or source refresh."""
        if changed_path == self.config_path:
            # Skip redundant reload right after an in-browser save already reloaded synchronously.
            if time.monotonic() < self._suppress_config_reload_until:
                return
            await self.reload_config()
            return

        if changed_path in self._watched_plugin_files:
            await self.broadcast({"type": "dashboard_reloaded"})
            return

        matched_sources: set[str] = set()
        for target, source_ids in self._watched_sources.items():
            if changed_path == target or (target.is_dir() and changed_path.parent == target):
                matched_sources.update(source_ids)

        for source_id in matched_sources:
            await self.refresh_source(source_id)

    async def reload_config(self) -> bool:
        """Hot-reload dashboard.yaml; keep previous valid config running if YAML has an error."""
        async with self._config_lock:
            return await self._reload_config_locked()

    async def _reload_config_locked(self) -> bool:
        """Reload ``dashboard.yaml`` while holding ``_config_lock`` and skip unchanged cached sources."""
        last_exc: Exception | None = None
        new_config = None
        new_base = None
        for attempt in range(3):
            try:
                new_config, new_base = load_config(self.config_path)
                last_exc = None
                break
            except PermissionError as exc:
                last_exc = exc
                await asyncio.sleep(0.15 * (attempt + 1))
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                break

        if last_exc is not None or new_config is None or new_base is None:
            self.config_error = str(last_exc)
            logger.warning("Config reload failed: %s", last_exc)
            await self.broadcast({"type": "config_error", "error": self.config_error})
            return False

        old_sources = self.config.sources
        skip_initial_refresh: set[str] = set()
        for source_id, new_src in new_config.sources.items():
            old_src = old_sources.get(source_id)
            if (
                old_src is not None
                and old_src.model_dump() == new_src.model_dump()
                and self.store.get_state(source_id) is not None
            ):
                skip_initial_refresh.add(source_id)

        for stale_id in set(self._source_locks) - set(new_config.sources):
            self._source_locks.pop(stale_id, None)

        self.config_error = None
        await self._stop_schedulers()
        self._stop_watcher()
        self.config = new_config
        self.base_dir = new_base
        self.agent_manager.base_dir = new_base
        if self._started:
            self._start_schedulers(skip_initial_refresh=skip_initial_refresh)
            self._start_watcher()
        await self.broadcast({"type": "dashboard_reloaded"})
        return True

    # --- Visual Editor Config Management -------------------------------------------

    def get_editor_payload(self) -> dict[str, Any]:
        """Return unexpanded ``dashboard.yaml`` sections, raw text, and discovered source fields."""
        raw_yaml, _has_bom, _eol = read_raw_yaml_file(self.config_path)
        parsed = yaml.safe_load(raw_yaml) or {}
        if not isinstance(parsed, dict):
            parsed = {}

        states = self.store.get_all_states()
        raw_sources = parsed.get("sources") if isinstance(parsed.get("sources"), dict) else {}
        source_fields = {
            sid: extract_source_fields(states.get(sid), self.config.sources.get(sid))
            for sid in raw_sources
        }

        return {
            "config_path": str(self.config_path),
            "server": parsed.get("server") if isinstance(parsed.get("server"), dict) else {},
            "sources": raw_sources,
            "tabs": parsed.get("tabs") if isinstance(parsed.get("tabs"), list) else [],
            "raw_yaml": raw_yaml,
            "source_fields": source_fields,
            "schema": EDITOR_SCHEMA,
        }

    async def save_editor_config(
        self,
        *,
        server: dict[str, Any] | None = None,
        sources: dict[str, Any] | None = None,
        tabs: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Patch, validate, atomically write, and reload ``dashboard.yaml`` from structured edits."""
        async with self._config_lock:
            raw_yaml, has_bom, eol = read_raw_yaml_file(self.config_path)
            updated_yaml = update_dashboard_yaml(
                raw_yaml,
                server=server,
                sources=sources,
                tabs=tabs,
            )
            validate_raw_yaml(updated_yaml, self.base_dir)
            self._suppress_config_reload_until = time.monotonic() + 1.0
            atomic_write_text(self.config_path, updated_yaml, has_bom=has_bom, eol=eol)
            await self._reload_config_locked()
            return {
                "status": "ok",
                "raw_yaml": updated_yaml,
                "snapshot": self.build_dashboard_snapshot(),
            }

    async def save_raw_yaml(self, raw_yaml: str) -> dict[str, Any]:
        """Validate and atomically save raw ``dashboard.yaml`` text, preserving BOM/EOL."""
        async with self._config_lock:
            _existing, has_bom, eol = read_raw_yaml_file(self.config_path)
            normalized = raw_yaml.replace("\r\n", "\n").replace("\r", "\n")
            if normalized and not normalized.endswith("\n"):
                normalized += "\n"
            validate_raw_yaml(normalized, self.base_dir)
            self._suppress_config_reload_until = time.monotonic() + 1.0
            atomic_write_text(self.config_path, normalized, has_bom=has_bom, eol=eol)
            await self._reload_config_locked()
            return {
                "status": "ok",
                "raw_yaml": normalized,
                "snapshot": self.build_dashboard_snapshot(),
            }

    async def test_source_config(self, raw_source: dict[str, Any]) -> dict[str, Any]:
        """Validate a candidate source config and run a one-shot test fetch with preview."""
        env_file = self.base_dir / ".env"
        if env_file.exists():
            load_dotenv(env_file, override=False)

        # Block sensitive Google/auth env vars from expansion in untrusted preview requests.
        expanded = expand_env_vars(
            dict(raw_source or {}),
            blocked_var_predicate=is_sensitive_env_var,
        )
        source_cfg = SourceConfig.model_validate(expanded)
        if source_cfg.type not in SOURCE_FETCHERS:
            supported = ", ".join(sorted(SOURCE_FETCHERS))
            raise ValueError(f"Unknown source type '{source_cfg.type}'. Supported types: {supported}.")
        _ = source_cfg.interval_seconds
        _ = source_cfg.stale_after_seconds

        try:
            payload = await asyncio.to_thread(fetch_source, source_cfg, self.base_dir)
            if source_cfg.transform:
                payload = await asyncio.to_thread(self._apply_transform, payload, source_cfg.transform)
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "error": str(exc)}

        fields: list[str] = []
        row_count: int | None = None
        preview: Any = payload.data

        if isinstance(payload.data, list):
            row_count = len(payload.data)
            for row in payload.data[:25]:
                if isinstance(row, dict):
                    for key in row.keys():
                        if str(key) not in fields:
                            fields.append(str(key))
            preview = payload.data[:5]
        elif isinstance(payload.data, dict):
            fields = [str(k) for k in payload.data.keys()]
        elif isinstance(payload.data, str) and len(payload.data) > 800:
            preview = payload.data[:800] + "\n..."

        if source_cfg.record_history and "recorded_at" not in fields:
            fields.append("recorded_at")

        return {
            "status": "ok",
            "shape": payload.shape,
            "fields": fields,
            "row_count": row_count,
            "preview": preview,
        }

    # --- Source Execution & Mutations ----------------------------------------------

    def _apply_transform(self, payload: SourcePayload, transform_spec: str | None) -> SourcePayload:
        """Run an optional Python transform plugin against *payload* and re-wrap the result."""
        if not transform_spec:
            return payload
        fn = load_python_callable(transform_spec, self.base_dir)
        transformed = fn(payload.data, payload.meta)
        return coerce_to_payload(transformed, payload.meta)

    async def refresh_source(self, source_id: str) -> SourceState:
        """Fetch *source_id* on a worker thread, retry transient file locks, and cache result."""
        source_cfg = self.config.sources.get(source_id)
        if source_cfg is None:
            raise KeyError(f"Unknown source '{source_id}'")

        lock = self._source_locks.setdefault(source_id, asyncio.Lock())
        async with lock:
            try:
                payload = None
                # Retry briefly on PermissionError to survive transient OneDrive/Excel locks on Windows.
                for attempt in range(3):
                    try:
                        payload = await asyncio.to_thread(fetch_source, source_cfg, self.base_dir)
                        break
                    except PermissionError:
                        if attempt == 2:
                            raise
                        await asyncio.sleep(0.15 * (attempt + 1))
                assert payload is not None
                if source_cfg.transform:
                    payload = await asyncio.to_thread(
                        self._apply_transform, payload, source_cfg.transform
                    )
                state = self.store.save_success(
                    source_id,
                    payload,
                    record_history=source_cfg.record_history,
                    history_limit=source_cfg.history_limit,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("Source '%s' failed: %s", source_id, exc)
                state = self.store.save_error(source_id, str(exc))

        await self.broadcast({"type": "source_updated", "source_id": source_id})
        return state

    async def refresh_all(self) -> None:
        """Concurrently refresh every configured data source."""
        await asyncio.gather(*(self.refresh_source(sid) for sid in self.config.sources))

    async def apply_source_action(
        self,
        source_id: str,
        action: str,
        action_payload: dict[str, Any],
    ) -> SourceState:
        """Execute a serialized write-back action on *source_id* and broadcast the updated state."""
        source_cfg = self.config.sources.get(source_id)
        if source_cfg is None:
            raise KeyError(f"Unknown source '{source_id}'")

        lock = self._source_locks.setdefault(source_id, asyncio.Lock())
        async with lock:
            updated_payload = await asyncio.to_thread(
                mutate_source, source_cfg, action, action_payload, self.base_dir
            )
            state = self.store.save_success(
                source_id,
                updated_payload,
                record_history=source_cfg.record_history,
                history_limit=source_cfg.history_limit,
            )

        await self.broadcast({"type": "source_updated", "source_id": source_id})
        return state

    # --- Panel Rendering -----------------------------------------------------------

    def _compute_freshness_status(self, source_id: str, state: SourceState | None) -> str:
        """Determine whether a source is ``ok``, ``stale``, ``error``, or ``pending``."""
        if state is None:
            return "pending"
        if state.status in {"error", "stale", "pending"}:
            return state.status
        source_cfg = self.config.sources.get(source_id)
        stale_after = source_cfg.stale_after_seconds if source_cfg else None
        if stale_after and state.last_updated:
            try:
                updated_dt = datetime.fromisoformat(state.last_updated)
                age = (datetime.now(timezone.utc) - updated_dt).total_seconds()
                if age > stale_after:
                    return "stale"
            except ValueError:
                pass
        return "ok"

    def _extract_numeric_value(self, data: Any, field: str | None) -> Any:
        """Pull a single scalar value from a metric dict or the latest row of a tabular list."""
        if isinstance(data, dict):
            if field and field in data:
                return data[field]
            for val in data.values():
                if isinstance(val, (int, float)):
                    return val
            return next(iter(data.values()), None)
        if isinstance(data, list) and data:
            last = data[-1]
            if isinstance(last, dict):
                return self._extract_numeric_value(last, field)
            return last
        return data

    def render_panel(self, panel: PanelConfig) -> dict[str, Any]:
        """Build the complete JSON view model for one dashboard panel."""
        visual = panel.visual
        base_panel: dict[str, Any] = {
            "id": panel.id,
            "title": panel.title,
            "source": panel.source,
            "col_span": panel.col_span,
            "row_span": panel.row_span,
            "visual_type": visual.type,
            "visual": visual.model_dump(),
            "status": "ok",
            "alert_level": "normal",
            "error": None,
            "last_updated": None,
            "data": None,
            "figure": None,
            "kpi": None,
        }

        # Static HTML / iframe / agent / agent_monitor panel without a data source
        if not panel.source:
            if visual.type == "html":
                base_panel["data"] = {
                    "html": visual.html or "",
                    "iframe_url": visual.iframe_url,
                }
            elif visual.type in {"agent", "agent_monitor"}:
                default_cwd = (
                    str(resolve_path(visual.default_cwd, self.base_dir))
                    if visual.default_cwd
                    else str(self.base_dir)
                )
                base_panel["data"] = {
                    "available": self.agent_manager.is_available,
                    "binary": self.agent_manager.binary_path,
                    "providers": self.agent_manager.providers_info(),
                    "default_provider": visual.default_provider,
                    "default_cwd": default_cwd,
                    "default_mode": visual.default_mode,
                    "default_model": visual.default_model,
                    "show_external_sessions": visual.show_external_sessions,
                    "read_only": visual.read_only or visual.type == "agent_monitor",
                    "max_sessions": visual.max_sessions,
                    "agent_tab": visual.agent_tab,
                }
            return base_panel

        state = self.store.get_state(panel.source)
        base_panel["status"] = self._compute_freshness_status(panel.source, state)
        base_panel["error"] = state.error if state else None
        base_panel["last_updated"] = state.last_updated if state else None

        if state is None or state.payload is None:
            return base_panel

        payload = state.payload
        if panel.transform:
            try:
                payload = self._apply_transform(payload, panel.transform)
            except Exception as exc:  # noqa: BLE001
                base_panel["status"] = "error"
                base_panel["error"] = f"Transform error: {exc}"
                return base_panel

        source_cfg = self.config.sources.get(panel.source)
        use_history = (
            visual.use_history
            or visual.x == "recorded_at"
            or (
                visual.type == "chart"
                and source_cfg is not None
                and source_cfg.record_history
                and not isinstance(payload.data, list)
            )
            or (
                visual.type == "chart"
                and source_cfg is not None
                and source_cfg.record_history
                and isinstance(payload.data, list)
                and len(payload.data) == 1
            )
        )

        if visual.type == "chart":
            chart_data = (
                self.store.get_history(panel.source)
                if use_history
                else payload.data
            )
            try:
                base_panel["figure"] = build_plotly_figure(
                    chart_data,
                    visual,
                    self.base_dir,
                    theme=self.config.server.theme,
                )
            except Exception as exc:  # noqa: BLE001
                base_panel["status"] = "error"
                base_panel["error"] = f"Chart error: {exc}"
            if visual.thresholds:
                y_field = visual.y[0] if isinstance(visual.y, list) and visual.y else visual.y
                latest_val = self._extract_numeric_value(chart_data, y_field)
                base_panel["alert_level"] = visual.thresholds.evaluate(latest_val)

        elif visual.type == "kpi":
            value = self._extract_numeric_value(payload.data, visual.value_field)
            delta = None
            sparkline_points: list[float] = []
            if source_cfg and source_cfg.record_history:
                history = self.store.get_history(panel.source, limit=30)
                numeric_series: list[float] = []
                for pt in history:
                    val = self._extract_numeric_value(pt, visual.value_field)
                    try:
                        numeric_series.append(float(val))
                    except (TypeError, ValueError):
                        pass
                sparkline_points = numeric_series
                if len(numeric_series) >= 2:
                    delta = round(numeric_series[-1] - numeric_series[-2], 4)
            elif isinstance(payload.data, dict) and "delta" in payload.data:
                delta = payload.data.get("delta")

            alert_level = visual.thresholds.evaluate(value) if visual.thresholds else "normal"
            base_panel["alert_level"] = alert_level
            base_panel["kpi"] = {
                "value": value,
                "label": visual.label or panel.title,
                "prefix": visual.prefix,
                "suffix": visual.suffix,
                "decimals": visual.decimals,
                "delta": delta,
                "sparkline": sparkline_points,
                "meta": payload.meta,
            }

        elif visual.type == "table":
            rows = payload.data if isinstance(payload.data, list) else [payload.data]
            rows = [r if isinstance(r, dict) else {"value": r} for r in rows][: visual.max_rows]
            columns = visual.columns or (list(rows[0].keys()) if rows else [])
            base_panel["data"] = {"columns": columns, "rows": rows}

        elif visual.type == "checklist":
            base_panel["data"] = {
                "items": payload.data if isinstance(payload.data, list) else [],
                "meta": payload.meta,
            }

        elif visual.type == "markdown_card":
            if isinstance(payload.data, dict) and "documents" in payload.data:
                docs = payload.data["documents"]
            else:
                escaped_pre = f"<pre>{html.escape(str(payload.data))}</pre>"
                docs = [
                    {
                        "name": panel.title,
                        "frontmatter": {},
                        "markdown": str(payload.data),
                        "html": escaped_pre,
                        "sections": [{"title": None, "html": escaped_pre}],
                    }
                ]
            base_panel["data"] = {"documents": docs, "collapsible": visual.collapsible}

        elif visual.type == "html":
            base_panel["data"] = {
                "html": payload.data if isinstance(payload.data, str) else str(payload.data),
                "iframe_url": visual.iframe_url,
            }

        return base_panel

    def build_dashboard_snapshot(self) -> dict[str, Any]:
        """Return the complete rendered state of all tabs and panels for the UI."""
        tabs = []
        for tab in self.config.tabs:
            tabs.append(
                {
                    "name": tab.name,
                    "grid": tab.grid.model_dump(),
                    "panels": [self.render_panel(panel) for panel in tab.panels],
                }
            )
        return {
            "title": self.config.server.title,
            "version": __version__,
            "theme": self.config.server.theme,
            "config_path": str(self.config_path),
            "config_error": self.config_error,
            "auth_enabled": bool(self.config.server.network_access),
            "tabs": tabs,
        }
