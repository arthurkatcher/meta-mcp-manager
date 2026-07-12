"""SQLite activity store — unified meta-MCP invocation log for a future UI table."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from meta_manager.catalog.dbutil import connect_sqlite


@dataclass
class ActivityEvent:
    """One row = one call into the Meta edge tool surface."""

    event_id: str
    ts: float
    duration_ms: float
    meta_tool: str  # call_tool | search_tools | list_tools | manage_servers | ...
    actor_type: str = "anonymous"  # api_key | oauth | anonymous
    actor_subject: str = ""
    actor_client_id: str | None = None
    actor_client_name: str | None = None
    actor_label: str = "anonymous"
    ok: bool = True
    error: str | None = None
    error_code: str | None = None  # rate_limited | insufficient_scope | ...
    rate_limited: bool = False
    args_keys: list[str] = field(default_factory=list)
    target_tool_id: str | None = None  # upstream tool_id for call_tool
    target_server_id: str | None = None
    manage_action: str | None = None
    result_summary: str | None = None
    scopes: list[str] = field(default_factory=list)

    def to_row_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "ts": self.ts,
            "duration_ms": self.duration_ms,
            "meta_tool": self.meta_tool,
            "actor_type": self.actor_type,
            "actor_subject": self.actor_subject,
            "actor_client_id": self.actor_client_id,
            "actor_client_name": self.actor_client_name,
            "actor_label": self.actor_label,
            "ok": self.ok,
            "error": self.error,
            "error_code": self.error_code,
            "rate_limited": self.rate_limited,
            "args_keys": list(self.args_keys),
            "target_tool_id": self.target_tool_id,
            "target_server_id": self.target_server_id,
            "manage_action": self.manage_action,
            "result_summary": self.result_summary,
            "scopes": list(self.scopes),
        }


def new_event_id() -> str:
    return str(uuid.uuid4())


def actor_label(
    *,
    actor_type: str,
    subject: str = "",
    client_id: str | None = None,
    client_name: str | None = None,
) -> str:
    if actor_type == "api_key":
        return f"api_key · {subject or 'owner'}"
    if actor_type == "oauth":
        name = (client_name or "").strip() or None
        if name:
            return f"oauth · {name}"
        return f"oauth · {client_id or subject or 'unknown'}"
    return "anonymous"


class ActivityStore:
    """Primary durable store for activity events (UI-ready SQL table)."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        conn: Any | None = None,
    ):
        if conn is not None:
            self.db_path = Path(db_path) if db_path else Path(":memory:")
            self._conn = conn
            self._owns_conn = False
        else:
            if db_path is None:
                raise ValueError("ActivityStore requires db_path or conn")
            self.db_path = Path(db_path)
            self._conn = connect_sqlite(self.db_path)
            self._owns_conn = True
        self._init()

    def _init(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS activity (
                event_id TEXT PRIMARY KEY,
                ts REAL NOT NULL,
                duration_ms REAL,
                meta_tool TEXT NOT NULL,
                actor_type TEXT,
                actor_subject TEXT,
                actor_client_id TEXT,
                actor_client_name TEXT,
                actor_label TEXT,
                ok INTEGER NOT NULL DEFAULT 1,
                error TEXT,
                error_code TEXT,
                rate_limited INTEGER NOT NULL DEFAULT 0,
                args_keys_json TEXT,
                target_tool_id TEXT,
                target_server_id TEXT,
                manage_action TEXT,
                result_summary TEXT,
                scopes_json TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_activity_ts ON activity(ts DESC);
            CREATE INDEX IF NOT EXISTS idx_activity_meta ON activity(meta_tool);
            CREATE INDEX IF NOT EXISTS idx_activity_actor ON activity(actor_client_id);
            CREATE INDEX IF NOT EXISTS idx_activity_ok ON activity(ok);
            """
        )
        self._conn.commit()

    def insert(self, event: ActivityEvent) -> None:
        self._conn.execute(
            """
            INSERT INTO activity (
                event_id, ts, duration_ms, meta_tool,
                actor_type, actor_subject, actor_client_id, actor_client_name, actor_label,
                ok, error, error_code, rate_limited,
                args_keys_json, target_tool_id, target_server_id,
                manage_action, result_summary, scopes_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.event_id,
                event.ts,
                event.duration_ms,
                event.meta_tool,
                event.actor_type,
                event.actor_subject,
                event.actor_client_id,
                event.actor_client_name,
                event.actor_label,
                1 if event.ok else 0,
                (event.error or "")[:500] or None,
                event.error_code,
                1 if event.rate_limited else 0,
                json.dumps(list(event.args_keys)),
                event.target_tool_id,
                event.target_server_id,
                event.manage_action,
                (event.result_summary or "")[:500] or None,
                json.dumps(list(event.scopes)),
            ),
        )
        self._conn.commit()

    def get(self, event_id: str) -> ActivityEvent | None:
        row = self._conn.execute(
            "SELECT * FROM activity WHERE event_id = ?", (event_id,)
        ).fetchone()
        if not row:
            return None
        return self._row_to_event(row)

    def list_events(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        meta_tool: str | None = None,
        actor_client_id: str | None = None,
        ok: bool | None = None,
        since_ts: float | None = None,
    ) -> tuple[list[ActivityEvent], int]:
        """Return (page, total) newest-first — ready for Activity UI table."""
        where: list[str] = []
        params: list[Any] = []
        if meta_tool:
            where.append("meta_tool = ?")
            params.append(meta_tool)
        if actor_client_id:
            where.append("actor_client_id = ?")
            params.append(actor_client_id)
        if ok is not None:
            where.append("ok = ?")
            params.append(1 if ok else 0)
        if since_ts is not None:
            where.append("ts >= ?")
            params.append(since_ts)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        total = int(
            self._conn.execute(
                f"SELECT COUNT(*) FROM activity{clause}", params
            ).fetchone()[0]
        )
        rows = self._conn.execute(
            f"""
            SELECT * FROM activity{clause}
            ORDER BY ts DESC
            LIMIT ? OFFSET ?
            """,
            [*params, max(1, min(limit, 500)), max(0, offset)],
        ).fetchall()
        return [self._row_to_event(r) for r in rows], total

    @staticmethod
    def _row_to_event(row: Any) -> ActivityEvent:
        return ActivityEvent(
            event_id=row["event_id"],
            ts=float(row["ts"]),
            duration_ms=float(row["duration_ms"] or 0),
            meta_tool=row["meta_tool"],
            actor_type=row["actor_type"] or "anonymous",
            actor_subject=row["actor_subject"] or "",
            actor_client_id=row["actor_client_id"],
            actor_client_name=row["actor_client_name"],
            actor_label=row["actor_label"] or "anonymous",
            ok=bool(row["ok"]),
            error=row["error"],
            error_code=row["error_code"],
            rate_limited=bool(row["rate_limited"]),
            args_keys=json.loads(row["args_keys_json"] or "[]"),
            target_tool_id=row["target_tool_id"],
            target_server_id=row["target_server_id"],
            manage_action=row["manage_action"],
            result_summary=row["result_summary"],
            scopes=json.loads(row["scopes_json"] or "[]"),
        )

    def stats(self) -> dict[str, Any]:
        total = int(self._conn.execute("SELECT COUNT(*) FROM activity").fetchone()[0])
        failed = int(
            self._conn.execute("SELECT COUNT(*) FROM activity WHERE ok = 0").fetchone()[
                0
            ]
        )
        limited = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM activity WHERE rate_limited = 1"
            ).fetchone()[0]
        )
        return {"total": total, "failed": failed, "rate_limited": limited}

    def purge_older_than(self, days: float) -> int:
        """Delete activity rows older than ``days``. Returns rows deleted."""
        if days <= 0:
            return 0
        cutoff = time.time() - (days * 86400.0)
        cur = self._conn.execute("DELETE FROM activity WHERE ts < ?", (cutoff,))
        self._conn.commit()
        return int(cur.rowcount or 0)

    def close(self) -> None:
        if getattr(self, "_owns_conn", True):
            self._conn.close()
