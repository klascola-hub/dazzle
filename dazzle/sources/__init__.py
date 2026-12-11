"""Registry dispatching source configs to their connector functions."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from dazzle.config import SourceConfig, resolve_path
from dazzle.models import SourcePayload
from dazzle.sources.file import fetch_file, fetch_markdown_file
from dazzle.sources.google import (
    fetch_google_doc,
    fetch_google_drive,
    fetch_google_sheet,
    fetch_google_tasks,
    mutate_google_tasks,
)
from dazzle.sources.http import fetch_http_json, fetch_rss
from dazzle.sources.script import fetch_python_plugin, fetch_shell, split_python_spec
from dazzle.sources.sql import fetch_sql
from dazzle.sources.todo_md import fetch_todo_markdown, mutate_todo_markdown

SOURCE_FETCHERS: dict[str, Callable[[SourceConfig, Path], SourcePayload]] = {
    "todo_markdown": fetch_todo_markdown,
    "markdown_file": fetch_markdown_file,
    "file": fetch_file,
    "sql": fetch_sql,
    "http": fetch_http_json,
    "http_json": fetch_http_json,
    "rss": fetch_rss,
    "shell": fetch_shell,
    "script": fetch_shell,
    "python": fetch_python_plugin,
    "google_tasks": fetch_google_tasks,
    "google_sheet": fetch_google_sheet,
    "google_doc": fetch_google_doc,
    "google_drive": fetch_google_drive,
}

SOURCE_MUTATORS: dict[str, Callable[[SourceConfig, str, dict[str, Any], Path], SourcePayload]] = {
    "todo_markdown": mutate_todo_markdown,
    "google_tasks": mutate_google_tasks,
}


def fetch_source(source_cfg: SourceConfig, base_dir: Path) -> SourcePayload:
    """Dispatch a source config to its registered connector and return its payload.

    Args:
        source_cfg: Validated YAML source definition.
        base_dir: Directory containing ``dashboard.yaml`` for resolving relative paths.

    Returns:
        Standardized :class:`SourcePayload` returned by the connector.

    Raises:
        ValueError: If ``source_cfg.type`` is not registered in ``SOURCE_FETCHERS``.
    """
    fetcher = SOURCE_FETCHERS.get(source_cfg.type)
    if fetcher is None:
        raise ValueError(
            f"Unknown source type '{source_cfg.type}'. Supported types: {', '.join(sorted(SOURCE_FETCHERS))}"
        )
    return fetcher(source_cfg, base_dir)


def mutate_source(
    source_cfg: SourceConfig,
    action: str,
    payload: dict[str, Any],
    base_dir: Path,
) -> SourcePayload:
    """Apply an interactive write-back mutation to a writable data source.

    Args:
        source_cfg: Validated YAML source definition.
        action: Action name (e.g., ``add``, ``toggle``, ``edit``, ``delete``).
        payload: Action arguments sent by the UI or REST API.
        base_dir: Directory containing ``dashboard.yaml``.

    Returns:
        Refreshed :class:`SourcePayload` reflecting the persisted mutation.

    Raises:
        ValueError: If the source type does not support interactive edits.
    """
    mutator = SOURCE_MUTATORS.get(source_cfg.type)
    if mutator is None:
        raise ValueError(f"Source type '{source_cfg.type}' does not support interactive edits.")
    return mutator(source_cfg, action, payload, base_dir)


def get_watched_paths(source_cfg: SourceConfig, base_dir: Path) -> list[Path]:
    """Return local file/directory paths that should trigger hot-refresh when modified."""
    if not source_cfg.watch:
        return []
    params = source_cfg.extra_params()
    paths: list[Path] = []
    if params.get("path"):
        paths.append(resolve_path(params["path"], base_dir))
    if source_cfg.type == "python" and (params.get("module") or params.get("callable")):
        spec = str(params.get("module") or params.get("callable"))
        parts = split_python_spec(spec)
        if parts is not None:
            paths.append(resolve_path(parts[0], base_dir))
    return paths
