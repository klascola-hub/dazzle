"""Core data shapes and runtime state models for Dazzle."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

DataShape = Literal[
    "tabular",
    "time_series",
    "metric",
    "checklist",
    "markdown",
    "html",
]

SourceStatus = Literal["ok", "stale", "error", "pending"]


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(timezone.utc).isoformat()


class SourcePayload(BaseModel):
    """Standardized output returned by every data source (and transform)."""

    shape: DataShape
    data: Any
    meta: dict[str, Any] = Field(default_factory=dict)
    fetched_at: str = Field(default_factory=utc_now_iso)


class SourceState(BaseModel):
    """Cached state and freshness metadata for a configured data source."""

    source_id: str
    status: SourceStatus = "pending"
    payload: SourcePayload | None = None
    error: str | None = None
    last_updated: str | None = None
    last_attempt: str | None = None
    history_count: int = 0
