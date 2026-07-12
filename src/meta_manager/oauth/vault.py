"""Encrypted OAuth token vault (SQLite). Phase 5 foundation."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet

from meta_manager.catalog.dbutil import connect_sqlite


class TokenVault:
    def __init__(
        self,
        db_path: str | Path | None = None,
        key: bytes | None = None,
        *,
        conn: Any | None = None,
        key_dir: str | Path | None = None,
    ):
        """``db_path`` standalone, or shared ``conn`` from MetaDatabase.

        Fernet key lives in ``key_dir/token.key`` (defaults to db parent / data dir).
        """
        if conn is not None:
            self.db_path = Path(db_path) if db_path else Path(":memory:")
            self._conn = conn
            self._owns_conn = False
        else:
            if db_path is None:
                raise ValueError("TokenVault requires db_path or conn")
            self.db_path = Path(db_path)
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = connect_sqlite(self.db_path)
            self._owns_conn = True

        key_root = Path(key_dir) if key_dir else self.db_path.parent
        key_root.mkdir(parents=True, exist_ok=True)

        if key is None:
            key_env = os.environ.get("META_TOKEN_KEY")
            if key_env:
                try:
                    self._fernet = Fernet(
                        key_env.encode() if isinstance(key_env, str) else key_env
                    )
                except Exception:
                    key_file = key_root / "token.key"
                    if key_file.exists():
                        self._fernet = Fernet(key_file.read_bytes())
                    else:
                        k = Fernet.generate_key()
                        self._write_key_file(key_file, k)
                        self._fernet = Fernet(k)
            else:
                key_file = key_root / "token.key"
                if key_file.exists():
                    self._fernet = Fernet(key_file.read_bytes())
                else:
                    k = Fernet.generate_key()
                    self._write_key_file(key_file, k)
                    self._fernet = Fernet(k)
        else:
            self._fernet = Fernet(key)
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS oauth_tokens (
                server_id TEXT PRIMARY KEY,
                blob BLOB NOT NULL,
                expires_at REAL,
                updated_at REAL
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS oauth_pending (
                state TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                expires_at REAL NOT NULL
            )
            """
        )
        self._conn.commit()

    @staticmethod
    def _write_key_file(path: Path, key: bytes) -> None:
        path.write_bytes(key)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def save(self, server_id: str, token_data: dict[str, Any]) -> None:
        raw = json.dumps(token_data).encode()
        blob = self._fernet.encrypt(raw)
        expires_at = token_data.get("expires_at")
        self._conn.execute(
            """
            INSERT INTO oauth_tokens (server_id, blob, expires_at, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(server_id) DO UPDATE SET
                blob=excluded.blob,
                expires_at=excluded.expires_at,
                updated_at=excluded.updated_at
            """,
            (server_id, blob, expires_at, time.time()),
        )
        self._conn.commit()

    def load(self, server_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT blob FROM oauth_tokens WHERE server_id = ?", (server_id,)
        ).fetchone()
        if not row:
            return None
        data = self._fernet.decrypt(row[0])
        return json.loads(data)

    def delete(self, server_id: str) -> None:
        self._conn.execute("DELETE FROM oauth_tokens WHERE server_id = ?", (server_id,))
        self._conn.commit()

    def list_expiring(self, within_seconds: float = 600) -> list[str]:
        cutoff = time.time() + within_seconds
        rows = self._conn.execute(
            "SELECT server_id FROM oauth_tokens WHERE expires_at IS NOT NULL AND expires_at < ?",
            (cutoff,),
        ).fetchall()
        return [r[0] for r in rows]

    # --- outbound OAuth pending (survives restart) ---
    def save_pending(self, state: str, payload: dict[str, Any], ttl: float = 900) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO oauth_pending (state, payload_json, expires_at)
            VALUES (?, ?, ?)
            """,
            (state, json.dumps(payload), time.time() + ttl),
        )
        self._conn.commit()

    def pop_pending(self, state: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM oauth_pending WHERE state = ?", (state,)
        ).fetchone()
        if not row:
            return None
        self._conn.execute("DELETE FROM oauth_pending WHERE state = ?", (state,))
        self._conn.commit()
        if float(row["expires_at"]) < time.time():
            return None
        return json.loads(row["payload_json"])

    def delete_pending_for_server(self, server_id: str) -> None:
        rows = self._conn.execute(
            "SELECT state, payload_json FROM oauth_pending"
        ).fetchall()
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except Exception:
                continue
            if payload.get("server_id") == server_id:
                self._conn.execute(
                    "DELETE FROM oauth_pending WHERE state = ?", (row["state"],)
                )
        self._conn.commit()

    def get_pending_for_server(self, server_id: str) -> dict[str, Any] | None:
        now = time.time()
        rows = self._conn.execute(
            "SELECT state, payload_json, expires_at FROM oauth_pending WHERE expires_at >= ?",
            (now,),
        ).fetchall()
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except Exception:
                continue
            if payload.get("server_id") == server_id:
                return payload
        return None

    def close(self) -> None:
        if getattr(self, "_owns_conn", True):
            self._conn.close()
