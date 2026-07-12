"""Activity audit: SQLite primary table + optional JSONL mirror.

Primary unit: one meta-MCP tool invocation (search_tools, call_tool, manage_*, …).
Upstream MCP work is nested under meta ``call_tool`` — not a separate product table.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Callable

from meta_manager.audit.activity import (
    ActivityEvent,
    ActivityStore,
    actor_label,
    new_event_id,
)

logger = logging.getLogger(__name__)

ClientNameLookup = Callable[[str], str | None]


class AuditLogger:
    """Facade used by edge + app. Durable store is SQLite ``activity`` table."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        conn: Any | None = None,
        jsonl_path: str | Path | None = None,
        client_name_lookup: ClientNameLookup | None = None,
    ):
        self.store = ActivityStore(db_path, conn=conn)
        self.jsonl_path = Path(jsonl_path) if jsonl_path else None
        if self.jsonl_path:
            self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        self._client_name_lookup = client_name_lookup

    def set_client_name_lookup(self, fn: ClientNameLookup | None) -> None:
        self._client_name_lookup = fn

    def resolve_client_name(self, client_id: str | None) -> str | None:
        if not client_id or not self._client_name_lookup:
            return None
        try:
            return self._client_name_lookup(client_id)
        except Exception:
            logger.debug("client_name lookup failed", exc_info=True)
            return None

    def log_meta(
        self,
        *,
        meta_tool: str,
        duration_ms: float,
        ok: bool,
        actor_type: str = "anonymous",
        actor_subject: str = "",
        actor_client_id: str | None = None,
        actor_client_name: str | None = None,
        scopes: list[str] | None = None,
        args_keys: list[str] | None = None,
        error: str | None = None,
        error_code: str | None = None,
        rate_limited: bool = False,
        target_tool_id: str | None = None,
        target_server_id: str | None = None,
        manage_action: str | None = None,
        result_summary: str | None = None,
        event_id: str | None = None,
        ts: float | None = None,
    ) -> ActivityEvent:
        """Record one meta-MCP tool call (primary product activity row)."""
        if actor_client_name is None and actor_client_id:
            actor_client_name = self.resolve_client_name(actor_client_id)
        label = actor_label(
            actor_type=actor_type,
            subject=actor_subject,
            client_id=actor_client_id,
            client_name=actor_client_name,
        )
        # Infer server from tool_id when not provided
        if target_tool_id and not target_server_id and "/" in target_tool_id:
            target_server_id = target_tool_id.split("/", 1)[0]

        event = ActivityEvent(
            event_id=event_id or new_event_id(),
            ts=ts if ts is not None else time.time(),
            duration_ms=round(duration_ms, 2),
            meta_tool=meta_tool,
            actor_type=actor_type,
            actor_subject=actor_subject or "",
            actor_client_id=actor_client_id,
            actor_client_name=actor_client_name,
            actor_label=label,
            ok=ok,
            error=(error[:500] if error else None),
            error_code=error_code,
            rate_limited=rate_limited,
            args_keys=list(args_keys or []),
            target_tool_id=target_tool_id,
            target_server_id=target_server_id,
            manage_action=manage_action,
            result_summary=result_summary,
            scopes=list(scopes or []),
        )
        try:
            self.store.insert(event)
        except Exception:
            logger.exception("failed to write activity event to SQLite")
        if self.jsonl_path:
            try:
                with self.jsonl_path.open("a", encoding="utf-8") as f:
                    f.write(
                        json.dumps(
                            event.to_row_dict(), default=str, ensure_ascii=False
                        )
                        + "\n"
                    )
            except Exception:
                logger.debug("jsonl mirror write failed", exc_info=True)
        return event

    def log_call(
        self,
        *,
        server_id: str,
        tool_name: str,
        tool_id: str,
        duration_ms: float,
        ok: bool,
        error: str | None = None,
        args_keys: list[str] | None = None,
    ) -> None:
        """Deprecated pool path — no-op.

        Upstream invokes are recorded as meta ``call_tool`` at the edge so the
        Activity table stays unified (one row per client-visible meta tool).
        """
        return None

    def list_events(self, **kwargs: Any) -> tuple[list[ActivityEvent], int]:
        return self.store.list_events(**kwargs)

    def get(self, event_id: str) -> ActivityEvent | None:
        return self.store.get(event_id)

    def stats(self) -> dict[str, Any]:
        return self.store.stats()

    def purge_older_than(self, days: float) -> int:
        return self.store.purge_older_than(days)

    def close(self) -> None:
        self.store.close()
