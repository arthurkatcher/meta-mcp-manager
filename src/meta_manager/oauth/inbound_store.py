"""SQLite store for inbound OAuth: clients, codes, tokens, pending authorize.

Bearer secrets (access/refresh/auth codes/client_secret) are stored as
``sha256:<hex>`` digests — plaintext is returned only at issuance.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from meta_manager.catalog.dbutil import connect_sqlite

_HASH_PREFIX = "sha256:"


def _new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_secret(value: str) -> str:
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    return f"{_HASH_PREFIX}{digest}"


def verify_secret(stored: str | None, provided: str | None) -> bool:
    """Constant-time check; supports hashed and legacy plaintext rows."""
    if not stored:
        return not provided
    if provided is None:
        return False
    if stored.startswith(_HASH_PREFIX):
        return hmac.compare_digest(stored, hash_secret(provided))
    # Legacy plaintext (pre-hash migration)
    return hmac.compare_digest(stored, provided)


@dataclass
class OAuthClient:
    client_id: str
    client_secret: str | None  # stored form (hashed) — not for display
    redirect_uris: list[str]
    client_name: str
    token_endpoint_auth_method: str
    grant_types: list[str]
    response_types: list[str]
    created_at: float


@dataclass
class AccessToken:
    token: str  # hash id (internal)
    client_id: str
    scopes: list[str]
    expires_at: float
    subject: str
    resource: str | None = None


class InboundOAuthStore:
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
                raise ValueError("InboundOAuthStore requires db_path or conn")
            self.db_path = Path(db_path)
            self._conn = connect_sqlite(self.db_path)
            self._owns_conn = True
        self._init()

    def _init(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS oauth_clients (
                client_id TEXT PRIMARY KEY,
                client_secret TEXT,
                redirect_uris_json TEXT NOT NULL,
                client_name TEXT,
                token_endpoint_auth_method TEXT,
                grant_types_json TEXT,
                response_types_json TEXT,
                created_at REAL
            );
            CREATE TABLE IF NOT EXISTS auth_codes (
                code TEXT PRIMARY KEY,
                client_id TEXT NOT NULL,
                redirect_uri TEXT NOT NULL,
                scopes_json TEXT,
                code_challenge TEXT,
                code_challenge_method TEXT,
                resource TEXT,
                subject TEXT,
                expires_at REAL NOT NULL,
                used INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS access_tokens (
                token TEXT PRIMARY KEY,
                client_id TEXT NOT NULL,
                scopes_json TEXT,
                subject TEXT,
                resource TEXT,
                expires_at REAL NOT NULL,
                created_at REAL
            );
            CREATE TABLE IF NOT EXISTS refresh_tokens (
                token TEXT PRIMARY KEY,
                client_id TEXT NOT NULL,
                scopes_json TEXT,
                subject TEXT,
                resource TEXT,
                expires_at REAL NOT NULL,
                created_at REAL
            );
            CREATE TABLE IF NOT EXISTS pending_authorize (
                pending_id TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                expires_at REAL NOT NULL
            );
            """
        )
        for table in ("access_tokens", "refresh_tokens"):
            cols = {
                r[1]
                for r in self._conn.execute(f"PRAGMA table_info({table})").fetchall()
            }
            if "resource" not in cols:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN resource TEXT")
        self._conn.commit()

    def save_client(self, client: OAuthClient) -> None:
        secret = client.client_secret
        if secret and not secret.startswith(_HASH_PREFIX):
            secret = hash_secret(secret)
        self._conn.execute(
            """
            INSERT OR REPLACE INTO oauth_clients
            (client_id, client_secret, redirect_uris_json, client_name,
             token_endpoint_auth_method, grant_types_json, response_types_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                client.client_id,
                secret,
                json.dumps(client.redirect_uris),
                client.client_name,
                client.token_endpoint_auth_method,
                json.dumps(client.grant_types),
                json.dumps(client.response_types),
                client.created_at,
            ),
        )
        self._conn.commit()

    def get_client(self, client_id: str) -> OAuthClient | None:
        row = self._conn.execute(
            "SELECT * FROM oauth_clients WHERE client_id = ?", (client_id,)
        ).fetchone()
        if not row:
            return None
        return OAuthClient(
            client_id=row["client_id"],
            client_secret=row["client_secret"],
            redirect_uris=json.loads(row["redirect_uris_json"] or "[]"),
            client_name=row["client_name"] or "",
            token_endpoint_auth_method=row["token_endpoint_auth_method"] or "none",
            grant_types=json.loads(row["grant_types_json"] or "[]"),
            response_types=json.loads(row["response_types_json"] or "[]"),
            created_at=row["created_at"] or 0,
        )

    def check_client_secret(self, client_id: str, provided: str | None) -> bool:
        client = self.get_client(client_id)
        if not client:
            return False
        if not client.client_secret:
            return True  # public client
        return verify_secret(client.client_secret, provided)

    def save_auth_code(
        self,
        *,
        code: str,
        client_id: str,
        redirect_uri: str,
        scopes: list[str],
        code_challenge: str | None,
        code_challenge_method: str | None,
        resource: str | None,
        subject: str,
        ttl_seconds: float = 300,
    ) -> None:
        code_key = hash_secret(code)
        self._conn.execute(
            """
            INSERT INTO auth_codes
            (code, client_id, redirect_uri, scopes_json, code_challenge,
             code_challenge_method, resource, subject, expires_at, used)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                code_key,
                client_id,
                redirect_uri,
                json.dumps(scopes),
                code_challenge,
                code_challenge_method,
                resource,
                subject,
                time.time() + ttl_seconds,
            ),
        )
        self._conn.commit()

    def consume_auth_code(self, code: str) -> dict[str, Any] | None:
        """Atomically mark code used; concurrent second consume returns None."""
        now = time.time()
        for key in (hash_secret(code), code):  # hashed first, legacy plain second
            cur = self._conn.execute(
                """
                UPDATE auth_codes SET used = 1
                WHERE code = ? AND used = 0 AND expires_at >= ?
                """,
                (key, now),
            )
            if cur.rowcount == 1:
                row = self._conn.execute(
                    "SELECT * FROM auth_codes WHERE code = ?", (key,)
                ).fetchone()
                self._conn.commit()
                if not row:
                    return None
                return {
                    "client_id": row["client_id"],
                    "redirect_uri": row["redirect_uri"],
                    "scopes": json.loads(row["scopes_json"] or "[]"),
                    "code_challenge": row["code_challenge"],
                    "code_challenge_method": row["code_challenge_method"],
                    "resource": row["resource"],
                    "subject": row["subject"],
                }
        self._conn.commit()
        return None

    def issue_tokens(
        self,
        *,
        client_id: str,
        scopes: list[str],
        subject: str,
        resource: str | None = None,
        access_ttl: float = 86400 * 7,  # 7 days
        refresh_ttl: float = 86400 * 30,
    ) -> dict[str, Any]:
        access = _new_token(32)
        refresh = _new_token(32)
        now = time.time()
        self._conn.execute(
            """
            INSERT INTO access_tokens
            (token, client_id, scopes_json, subject, resource, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                hash_secret(access),
                client_id,
                json.dumps(scopes),
                subject,
                resource,
                now + access_ttl,
                now,
            ),
        )
        self._conn.execute(
            """
            INSERT INTO refresh_tokens
            (token, client_id, scopes_json, subject, resource, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                hash_secret(refresh),
                client_id,
                json.dumps(scopes),
                subject,
                resource,
                now + refresh_ttl,
                now,
            ),
        )
        self._conn.commit()
        return {
            "access_token": access,
            "refresh_token": refresh,
            "token_type": "Bearer",
            "expires_in": int(access_ttl),
            "scope": " ".join(scopes),
        }

    def validate_access_token(
        self, token: str, *, expected_resource: str | None = None
    ) -> AccessToken | None:
        row = None
        for key in (hash_secret(token), token):
            row = self._conn.execute(
                "SELECT * FROM access_tokens WHERE token = ?", (key,)
            ).fetchone()
            if row:
                break
        if not row or float(row["expires_at"]) < time.time():
            return None
        resource = row["resource"] if "resource" in row.keys() else None
        if (
            expected_resource
            and resource
            and resource.rstrip("/") != expected_resource.rstrip("/")
        ):
            return None
        return AccessToken(
            token=row["token"],
            client_id=row["client_id"],
            scopes=json.loads(row["scopes_json"] or "[]"),
            expires_at=float(row["expires_at"]),
            subject=row["subject"] or "owner",
            resource=resource,
        )

    def consume_refresh_token(self, token: str) -> dict[str, Any] | None:
        row = None
        used_key = None
        for key in (hash_secret(token), token):
            row = self._conn.execute(
                "SELECT * FROM refresh_tokens WHERE token = ?", (key,)
            ).fetchone()
            if row:
                used_key = key
                break
        if not row or float(row["expires_at"]) < time.time():
            return None
        self._conn.execute(
            "DELETE FROM refresh_tokens WHERE token = ?", (used_key,)
        )
        self._conn.commit()
        return {
            "client_id": row["client_id"],
            "scopes": json.loads(row["scopes_json"] or "[]"),
            "subject": row["subject"] or "owner",
            "resource": row["resource"] if "resource" in row.keys() else None,
        }

    def save_pending(self, pending_id: str, payload: dict[str, Any], ttl: float = 600) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO pending_authorize (pending_id, payload_json, expires_at)
            VALUES (?, ?, ?)
            """,
            (pending_id, json.dumps(payload), time.time() + ttl),
        )
        self._conn.commit()

    def pop_pending(self, pending_id: str) -> dict[str, Any] | None:
        """Atomically load+delete pending (only one concurrent caller wins)."""
        row = self._conn.execute(
            "SELECT * FROM pending_authorize WHERE pending_id = ? AND expires_at >= ?",
            (pending_id, time.time()),
        ).fetchone()
        if not row:
            return None
        cur = self._conn.execute(
            "DELETE FROM pending_authorize WHERE pending_id = ? AND expires_at >= ?",
            (pending_id, time.time()),
        )
        self._conn.commit()
        if cur.rowcount != 1:
            return None
        return json.loads(row["payload_json"])

    def get_pending(self, pending_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM pending_authorize WHERE pending_id = ?", (pending_id,)
        ).fetchone()
        if not row or float(row["expires_at"]) < time.time():
            return None
        return json.loads(row["payload_json"])

    def put_pending_back(self, pending_id: str, payload: dict[str, Any], ttl: float = 600) -> None:
        self.save_pending(pending_id, payload, ttl=ttl)

    def save_completed_redirect(self, pending_id: str, redirect: str, ttl: float = 120) -> None:
        """Remember success/deny redirect so double-submit can replay 302."""
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS completed_authorize (
                pending_id TEXT PRIMARY KEY,
                redirect TEXT NOT NULL,
                expires_at REAL NOT NULL
            )
            """
        )
        self._conn.execute(
            """
            INSERT OR REPLACE INTO completed_authorize (pending_id, redirect, expires_at)
            VALUES (?, ?, ?)
            """,
            (pending_id, redirect, time.time() + ttl),
        )
        self._conn.commit()

    def get_completed_redirect(self, pending_id: str) -> str | None:
        try:
            row = self._conn.execute(
                "SELECT redirect, expires_at FROM completed_authorize WHERE pending_id = ?",
                (pending_id,),
            ).fetchone()
        except Exception:
            return None
        if not row or float(row["expires_at"]) < time.time():
            return None
        return str(row["redirect"])

    def purge_expired(self) -> None:
        now = time.time()
        self._conn.execute("DELETE FROM pending_authorize WHERE expires_at < ?", (now,))
        self._conn.execute(
            "DELETE FROM auth_codes WHERE expires_at < ? OR used = 1", (now,)
        )
        self._conn.execute("DELETE FROM access_tokens WHERE expires_at < ?", (now,))
        self._conn.execute("DELETE FROM refresh_tokens WHERE expires_at < ?", (now,))
        self._conn.commit()

    def close(self) -> None:
        if getattr(self, "_owns_conn", True):
            self._conn.close()
