"""Activity SQLite store — unified meta-tool log + actor labels."""

from __future__ import annotations

import pytest

from meta_manager.audit.activity import actor_label
from meta_manager.audit.logger import AuditLogger
from meta_manager.catalog.indexer import ToolIndexer
from meta_manager.catalog.store import CatalogStore
from meta_manager.config.models import AppSettings
from meta_manager.edge.auth_context import AuthContext, set_auth_context
from meta_manager.edge.mcp_server import create_meta_mcp
from meta_manager.edge.rate_limit import CALL_TOOL_LIMITER, CATALOG_LIMITER
from meta_manager.runtime.pool import SessionPool


def test_actor_label_oauth_client_name():
    assert actor_label(
        actor_type="oauth",
        client_id="meta_x",
        client_name="Claude",
    ) == "oauth · Claude"
    assert actor_label(
        actor_type="oauth",
        client_id="meta_x",
        client_name=None,
    ) == "oauth · meta_x"
    assert actor_label(actor_type="api_key", subject="owner") == "api_key · owner"


def test_activity_sqlite_roundtrip(tmp_path):
    clients = {"c1": "ChatGPT"}

    def lookup(cid: str):
        return clients.get(cid)

    log = AuditLogger(tmp_path / "activity.db", client_name_lookup=lookup)
    ev = log.log_meta(
        meta_tool="call_tool",
        duration_ms=12.5,
        ok=True,
        actor_type="oauth",
        actor_subject="owner",
        actor_client_id="c1",
        args_keys=["a", "b"],
        target_tool_id="math/add",
        result_summary="ok",
    )
    assert ev.actor_label == "oauth · ChatGPT"
    assert ev.actor_client_name == "ChatGPT"
    got = log.get(ev.event_id)
    assert got is not None
    assert got.meta_tool == "call_tool"
    assert got.target_server_id == "math"
    assert got.args_keys == ["a", "b"]
    page, total = log.list_events(limit=10)
    assert total == 1
    assert page[0].event_id == ev.event_id
    st = log.stats()
    assert st["total"] == 1
    assert st["failed"] == 0
    log.close()


def test_jsonl_mirror(tmp_path):
    jsonl = tmp_path / "audit.jsonl"
    log = AuditLogger(tmp_path / "a.db", jsonl_path=jsonl)
    log.log_meta(
        meta_tool="search_tools",
        duration_ms=1.0,
        ok=True,
        actor_type="api_key",
        actor_subject="owner",
        args_keys=["query"],
    )
    assert jsonl.exists()
    line = jsonl.read_text(encoding="utf-8").strip()
    assert "search_tools" in line
    assert "api_key" in line
    assert "owner" in line
    data = __import__("json").loads(line)
    assert data["actor_label"] == "api_key · owner"
    log.close()


@pytest.mark.asyncio
async def test_meta_tools_write_activity(tmp_path):
    store = CatalogStore(tmp_path / "m.db")
    audit = AuditLogger(tmp_path / "activity.db")
    pool = SessionPool(store, ToolIndexer(), audit)
    settings = AppSettings(rate_catalog=10_000, rate_call_tool=10_000)
    mcp = create_meta_mcp(
        pool, store, ToolIndexer(), settings, audit=audit
    )
    tools = {t.name: t.fn for t in mcp._tool_manager.list_tools()}
    set_auth_context(
        AuthContext(
            type="oauth",
            subject="owner",
            client_id="cli_claude",
            scopes=["meta:read"],
        )
    )
    audit.set_client_name_lookup(lambda cid: "Claude" if cid == "cli_claude" else None)
    CATALOG_LIMITER.reset()
    CALL_TOOL_LIMITER.reset()

    tools["stats"]()
    tools["search_tools"](query="nothing", top_k=3)

    events, total = audit.list_events(limit=20)
    assert total >= 2
    tools_seen = {e.meta_tool for e in events}
    assert "stats" in tools_seen
    assert "search_tools" in tools_seen
    for e in events:
        if e.meta_tool in ("stats", "search_tools"):
            assert e.actor_type == "oauth"
            assert e.actor_client_id == "cli_claude"
            assert e.actor_label == "oauth · Claude"

    set_auth_context(None)
    audit.close()
    store.close()
