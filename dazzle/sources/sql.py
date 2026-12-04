"""SQL database data source (SQLite, PostgreSQL, MySQL via SQLAlchemy)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

from dazzle.config import SourceConfig, resolve_path
from dazzle.models import SourcePayload


def _normalize_connection_url(connection: str, base_dir: Path) -> str:
    """Resolve relative sqlite:/// paths against the dashboard.yaml directory."""
    prefix = "sqlite:///"
    if connection.startswith(prefix) and not connection.startswith("sqlite:////") and connection != "sqlite:///:memory:":
        rel_part = connection[len(prefix) :]
        # Keep Windows drive-letter absolute paths like C:/... untouched
        if not (len(rel_part) >= 2 and rel_part[1] == ":"):
            resolved = resolve_path(rel_part, base_dir)
            return f"sqlite:///{resolved.as_posix()}"
    return connection


def fetch_sql(source_cfg: SourceConfig, base_dir: Path) -> SourcePayload:
    params = source_cfg.extra_params()
    connection = params.get("connection")
    query = params.get("query")
    if not connection or not query:
        raise ValueError("sql source requires both 'connection' and 'query' settings.")

    url = _normalize_connection_url(str(connection), base_dir)
    query_params: dict[str, Any] = params.get("params") or {}

    engine = create_engine(url, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            result = conn.execute(text(str(query)), query_params)
            columns = list(result.keys())
            rows = [dict(zip(columns, row)) for row in result.fetchall()]
    finally:
        engine.dispose()

    requested_shape = params.get("shape")
    if requested_shape == "metric":
        data = rows[0] if rows else {}
        return SourcePayload(shape="metric", data=data, meta={"rows": len(rows), "columns": columns})

    return SourcePayload(
        shape="tabular",
        data=rows,
        meta={"rows": len(rows), "columns": columns},
    )
