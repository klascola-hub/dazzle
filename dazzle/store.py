"""Lightweight SQLite store for latest source cache and opt-in historical snapshots."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from dazzle.models import DataShape, SourcePayload, SourceState, utc_now_iso


class DashboardStore:
    """Thread-safe SQLite store for cached source payloads and time-series history."""

    def __init__(self, db_path: str | Path) -> None:
        """Open (or create) the SQLite database and initialize the cache/history tables."""
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        # check_same_thread=False is safe here because all DB access is serialized by self._lock.
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        """Enable WAL mode and create the ``source_cache`` and ``source_history`` tables."""
        with self._lock, self._conn:
            # WAL mode improves concurrent read/write responsiveness during background refreshes.
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS source_cache (
                    source_id TEXT PRIMARY KEY,
                    shape TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    meta_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT,
                    last_updated TEXT,
                    last_attempt TEXT
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS source_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    shape TEXT NOT NULL,
                    data_json TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_source_history_lookup
                ON source_history (source_id, recorded_at)
                """
            )

    def close(self) -> None:
        """Close the underlying SQLite connection safely under the store lock."""
        with self._lock:
            self._conn.close()

    def save_success(
        self,
        source_id: str,
        payload: SourcePayload,
        *,
        record_history: bool = False,
        history_limit: int = 500,
    ) -> SourceState:
        """Persist a fresh payload and optionally append a timestamped history snapshot."""
        now = payload.fetched_at or utc_now_iso()
        data_json = json.dumps(payload.data, default=str)
        meta_json = json.dumps(payload.meta, default=str)

        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO source_cache (
                    source_id, shape, data_json, meta_json, status, error, last_updated, last_attempt
                ) VALUES (?, ?, ?, ?, 'ok', NULL, ?, ?)
                ON CONFLICT(source_id) DO UPDATE SET
                    shape = excluded.shape,
                    data_json = excluded.data_json,
                    meta_json = excluded.meta_json,
                    status = 'ok',
                    error = NULL,
                    last_updated = excluded.last_updated,
                    last_attempt = excluded.last_attempt
                """,
                (source_id, payload.shape, data_json, meta_json, now, now),
            )

            if record_history:
                self._conn.execute(
                    """
                    INSERT INTO source_history (source_id, recorded_at, shape, data_json)
                    VALUES (?, ?, ?, ?)
                    """,
                    (source_id, now, payload.shape, data_json),
                )
                if history_limit > 0:
                    self._conn.execute(
                        """
                        DELETE FROM source_history
                        WHERE source_id = ?
                          AND id NOT IN (
                              SELECT id FROM source_history
                              WHERE source_id = ?
                              ORDER BY id DESC
                              LIMIT ?
                          )
                        """,
                        (source_id, source_id, history_limit),
                    )

            history_count = self._history_count_unlocked(source_id)

        return SourceState(
            source_id=source_id,
            status="ok",
            payload=payload,
            error=None,
            last_updated=now,
            last_attempt=now,
            history_count=history_count,
        )

    def save_error(self, source_id: str, error_message: str) -> SourceState:
        """Record a fetch failure while preserving the last good cached payload (offline fallback)."""
        now = utc_now_iso()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM source_cache WHERE source_id = ?",
                (source_id,),
            ).fetchone()

            if row is not None and row["last_updated"] is not None:
                self._conn.execute(
                    """
                    UPDATE source_cache
                    SET status = 'stale', error = ?, last_attempt = ?
                    WHERE source_id = ?
                    """,
                    (error_message, now, source_id),
                )
                updated = self._conn.execute(
                    "SELECT * FROM source_cache WHERE source_id = ?",
                    (source_id,),
                ).fetchone()
                return self._row_to_state(updated)

            self._conn.execute(
                """
                INSERT INTO source_cache (
                    source_id, shape, data_json, meta_json, status, error, last_updated, last_attempt
                ) VALUES (?, 'html', '""', '{}', 'error', ?, NULL, ?)
                ON CONFLICT(source_id) DO UPDATE SET
                    status = 'error',
                    error = excluded.error,
                    last_attempt = excluded.last_attempt
                """,
                (source_id, error_message, now),
            )
            return SourceState(
                source_id=source_id,
                status="error",
                payload=None,
                error=error_message,
                last_updated=None,
                last_attempt=now,
                history_count=self._history_count_unlocked(source_id),
            )

    def get_state(self, source_id: str) -> SourceState | None:
        """Return the latest cached :class:`SourceState` for *source_id*, or ``None``."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM source_cache WHERE source_id = ?",
                (source_id,),
            ).fetchone()
            return self._row_to_state(row) if row is not None else None

    def get_all_states(self) -> dict[str, SourceState]:
        """Return a mapping of every cached ``source_id`` to its latest :class:`SourceState`."""
        with self._lock:
            rows = self._conn.execute("SELECT * FROM source_cache").fetchall()
            return {row["source_id"]: self._row_to_state(row) for row in rows}

    def get_history(self, source_id: str, limit: int = 200) -> list[dict[str, Any]]:
        """Return historical snapshots flattened into chart-ready rows with `recorded_at`."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT recorded_at, shape, data_json
                FROM source_history
                WHERE source_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (source_id, limit),
            ).fetchall()

        points: list[dict[str, Any]] = []
        for row in reversed(rows):
            recorded_at = row["recorded_at"]
            data = json.loads(row["data_json"])
            if isinstance(data, dict):
                point = {"recorded_at": recorded_at, **data}
                points.append(point)
            elif isinstance(data, list) and data and isinstance(data[0], dict):
                # Record first row for single-row SQL queries (e.g., SELECT count(*) AS count ...)
                if len(data) == 1:
                    points.append({"recorded_at": recorded_at, **data[0]})
                else:
                    for item in data:
                        if isinstance(item, dict):
                            points.append({"recorded_at": recorded_at, **item})
            else:
                points.append({"recorded_at": recorded_at, "value": data})
        return points

    def _history_count_unlocked(self, source_id: str) -> int:
        """Count stored history rows for *source_id*; caller must already hold ``self._lock``."""
        row = self._conn.execute(
            "SELECT COUNT(*) AS cnt FROM source_history WHERE source_id = ?",
            (source_id,),
        ).fetchone()
        return int(row["cnt"]) if row else 0

    def _row_to_state(self, row: sqlite3.Row) -> SourceState:
        """Hydrate a ``source_cache`` SQLite row into a typed :class:`SourceState` model."""
        payload: SourcePayload | None = None
        if row["last_updated"] is not None:
            shape: DataShape = row["shape"]
            payload = SourcePayload(
                shape=shape,
                data=json.loads(row["data_json"]),
                meta=json.loads(row["meta_json"]),
                fetched_at=row["last_updated"],
            )
        return SourceState(
            source_id=row["source_id"],
            status=row["status"],
            payload=payload,
            error=row["error"],
            last_updated=row["last_updated"],
            last_attempt=row["last_attempt"],
            history_count=self._history_count_unlocked(row["source_id"]),
        )
