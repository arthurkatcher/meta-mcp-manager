"""SQLite catalog for servers and tools."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from meta_manager.catalog.dbutil import connect_sqlite

# sqlite3.Connection typed loosely for shared MetaDatabase conn


@dataclass
class ServerRow:
    id: str
    transport: str
    status: str
    tool_count: int
    last_error: str | None
    last_seen: float


@dataclass
class ToolRow:
    id: str
    server_id: str
    name: str
    description: str
    input_schema: dict[str, Any]


class CatalogStore:
    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        conn: Any | None = None,
    ):
        """``db_path`` for standalone use, or shared ``conn`` from MetaDatabase."""
        if conn is not None:
            self.db_path = Path(db_path) if db_path else Path(":memory:")
            self._conn = conn
            self._owns_conn = False
        else:
            if db_path is None:
                raise ValueError("CatalogStore requires db_path or conn")
            self.db_path = Path(db_path)
            self._conn = connect_sqlite(self.db_path)
            self._owns_conn = True
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS servers (
                id TEXT PRIMARY KEY,
                transport TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'unknown',
                tool_count INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                last_seen REAL
            );
            CREATE TABLE IF NOT EXISTS tools (
                id TEXT PRIMARY KEY,
                server_id TEXT NOT NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                input_schema_json TEXT NOT NULL DEFAULT '{}',
                FOREIGN KEY (server_id) REFERENCES servers(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_tools_server ON tools(server_id);
            """
        )
        self._conn.commit()

    def upsert_server(
        self,
        server_id: str,
        transport: str,
        status: str,
        tool_count: int = 0,
        last_error: str | None = None,
    ) -> None:
        now = time.time()
        self._conn.execute(
            """
            INSERT INTO servers (id, transport, status, tool_count, last_error, last_seen)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                transport=excluded.transport,
                status=excluded.status,
                tool_count=excluded.tool_count,
                last_error=excluded.last_error,
                last_seen=excluded.last_seen
            """,
            (server_id, transport, status, tool_count, last_error, now),
        )
        self._conn.commit()

    def replace_tools(self, server_id: str, tools: list[ToolRow]) -> None:
        self._conn.execute("DELETE FROM tools WHERE server_id = ?", (server_id,))
        for t in tools:
            self._conn.execute(
                """
                INSERT INTO tools (id, server_id, name, description, input_schema_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    t.id,
                    t.server_id,
                    t.name,
                    t.description or "",
                    json.dumps(t.input_schema or {}),
                ),
            )
        self._conn.execute(
            "UPDATE servers SET tool_count = ? WHERE id = ?",
            (len(tools), server_id),
        )
        self._conn.commit()

    def remove_server(self, server_id: str) -> None:
        self._conn.execute("DELETE FROM tools WHERE server_id = ?", (server_id,))
        self._conn.execute("DELETE FROM servers WHERE id = ?", (server_id,))
        self._conn.commit()

    def get_server(self, server_id: str) -> ServerRow | None:
        row = self._conn.execute(
            "SELECT * FROM servers WHERE id = ?", (server_id,)
        ).fetchone()
        if not row:
            return None
        return ServerRow(
            id=row["id"],
            transport=row["transport"],
            status=row["status"],
            tool_count=row["tool_count"],
            last_error=row["last_error"],
            last_seen=row["last_seen"] or 0.0,
        )

    def list_servers_page(
        self, *, offset: int, limit: int
    ) -> tuple[list[ServerRow], int]:
        total = self._conn.execute("SELECT COUNT(*) FROM servers").fetchone()[0]
        rows = self._conn.execute(
            """
            SELECT * FROM servers ORDER BY id LIMIT ? OFFSET ?
            """,
            (limit, offset),
        ).fetchall()
        items = [
            ServerRow(
                id=r["id"],
                transport=r["transport"],
                status=r["status"],
                tool_count=r["tool_count"],
                last_error=r["last_error"],
                last_seen=r["last_seen"] or 0.0,
            )
            for r in rows
        ]
        return items, int(total)

    def get_tool(self, tool_id: str) -> ToolRow | None:
        row = self._conn.execute(
            "SELECT * FROM tools WHERE id = ?", (tool_id,)
        ).fetchone()
        if not row:
            return None
        return ToolRow(
            id=row["id"],
            server_id=row["server_id"],
            name=row["name"],
            description=row["description"],
            input_schema=json.loads(row["input_schema_json"] or "{}"),
        )

    def list_tools_page(
        self,
        *,
        offset: int,
        limit: int,
        server_id: str | None = None,
    ) -> tuple[list[ToolRow], int]:
        if server_id:
            total = self._conn.execute(
                "SELECT COUNT(*) FROM tools WHERE server_id = ?", (server_id,)
            ).fetchone()[0]
            rows = self._conn.execute(
                """
                SELECT * FROM tools WHERE server_id = ?
                ORDER BY id LIMIT ? OFFSET ?
                """,
                (server_id, limit, offset),
            ).fetchall()
        else:
            total = self._conn.execute("SELECT COUNT(*) FROM tools").fetchone()[0]
            rows = self._conn.execute(
                "SELECT * FROM tools ORDER BY id LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        items = [
            ToolRow(
                id=r["id"],
                server_id=r["server_id"],
                name=r["name"],
                description=r["description"],
                input_schema=json.loads(r["input_schema_json"] or "{}"),
            )
            for r in rows
        ]
        return items, int(total)

    def all_tools(self) -> list[ToolRow]:
        rows = self._conn.execute("SELECT * FROM tools ORDER BY id").fetchall()
        return [
            ToolRow(
                id=r["id"],
                server_id=r["server_id"],
                name=r["name"],
                description=r["description"],
                input_schema=json.loads(r["input_schema_json"] or "{}"),
            )
            for r in rows
        ]

    def stats(self) -> dict[str, int]:
        servers = self._conn.execute("SELECT COUNT(*) FROM servers").fetchone()[0]
        tools = self._conn.execute("SELECT COUNT(*) FROM tools").fetchone()[0]
        healthy = self._conn.execute(
            "SELECT COUNT(*) FROM servers WHERE status = 'ready'"
        ).fetchone()[0]
        auth_required = self._conn.execute(
            "SELECT COUNT(*) FROM servers WHERE status = 'auth_required'"
        ).fetchone()[0]
        error = self._conn.execute(
            "SELECT COUNT(*) FROM servers WHERE status = 'error'"
        ).fetchone()[0]
        return {
            "servers": int(servers),
            "tools": int(tools),
            "healthy": int(healthy),
            "auth_required": int(auth_required),
            "error": int(error),
        }

    def close(self) -> None:
        if getattr(self, "_owns_conn", True):
            self._conn.close()
