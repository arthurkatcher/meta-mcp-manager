"""One product SQLite file: catalog + activity + oauth tables."""

import time
from pathlib import Path

from meta_manager.audit.logger import AuditLogger
from meta_manager.catalog.store import CatalogStore, ToolRow
from meta_manager.oauth.inbound_store import InboundOAuthStore, OAuthClient
from meta_manager.oauth.vault import TokenVault
from meta_manager.storage.database import SCHEMA_VERSION, open_meta_database


def test_unified_db_shares_one_file(tmp_path: Path):
    db = open_meta_database(tmp_path)
    assert db.path == tmp_path / "meta.db"
    assert db.version == SCHEMA_VERSION

    catalog = CatalogStore(db.path, conn=db.conn)
    catalog.upsert_server("math", "stdio", "ready", tool_count=1)
    catalog.replace_tools(
        "math",
        [
            ToolRow(
                id="math/add",
                server_id="math",
                name="add",
                description="add nums",
                input_schema={"type": "object"},
            )
        ],
    )

    audit = AuditLogger(db.path, conn=db.conn)
    audit.log_meta(
        meta_tool="call_tool",
        duration_ms=5.0,
        ok=True,
        actor_type="api_key",
        actor_subject="owner",
        target_tool_id="math/add",
        args_keys=["a"],
    )

    vault = TokenVault(db.path, conn=db.conn, key_dir=tmp_path)
    vault.save("remote", {"access_token": "tok", "expires_at": time.time() + 60})

    inbound = InboundOAuthStore(db.path, conn=db.conn)
    inbound.save_client(
        OAuthClient(
            client_id="c1",
            client_secret=None,
            redirect_uris=["http://127.0.0.1/cb"],
            client_name="Claude",
            token_endpoint_auth_method="none",
            grant_types=["authorization_code"],
            response_types=["code"],
            created_at=time.time(),
        )
    )

    # All visible via one connection
    tables = {
        r[0]
        for r in db.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    for t in (
        "servers",
        "tools",
        "activity",
        "oauth_tokens",
        "oauth_clients",
        "meta_schema",
    ):
        assert t in tables, tables

    assert catalog.get_tool("math/add") is not None
    events, total = audit.list_events()
    assert total == 1
    assert vault.load("remote")["access_token"] == "tok"
    assert inbound.get_client("c1").client_name == "Claude"

    catalog.close()
    audit.close()
    vault.close()
    inbound.close()
    db.close()


def test_migrate_legacy_files(tmp_path: Path):
    # Seed legacy activity.db
    old = AuditLogger(tmp_path / "activity.db")
    old.log_meta(
        meta_tool="stats",
        duration_ms=1.0,
        ok=True,
        actor_type="api_key",
        actor_subject="owner",
    )
    old.close()

    db = open_meta_database(tmp_path)
    audit = AuditLogger(db.path, conn=db.conn)
    events, total = audit.list_events()
    assert total >= 1
    assert any(e.meta_tool == "stats" for e in events)
    # legacy renamed
    assert (tmp_path / "activity.db.migrated").exists() or not (tmp_path / "activity.db").exists()
    audit.close()
    db.close()
