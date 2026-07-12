"""Test-drive: 250-tool pagination edge + five other key hardening features."""

from __future__ import annotations

import pytest

from meta_manager.config.models import AppSettings
from meta_manager.edge.auth_context import AuthContext, set_auth_context
from meta_manager.edge.mcp_server import create_meta_mcp
from meta_manager.edge.rate_limit import CALL_TOOL_LIMITER, CATALOG_LIMITER
from meta_manager.oauth.inbound_as import InboundAuthServer
from meta_manager.oauth.inbound_store import InboundOAuthStore
from meta_manager.runtime.ssrf import SsrfError, validate_outbound_url


@pytest.mark.asyncio
async def test_drive_list_tools_cursor_walk_250(pool_math_echo):
    """Edge case: walk full 250-tool catalog via limit=50 + next_cursor tokens."""
    pool, store, indexer, audit = pool_math_echo
    settings = AppSettings(
        rate_catalog=10_000,  # don't trip rate limit during walk
        rate_call_tool=10_000,
        rate_manage=10_000,
    )
    mcp = create_meta_mcp(pool, store, indexer, settings)
    # Resolve list_tools tool fn from FastMCP registry
    list_tools = None
    for t in mcp._tool_manager.list_tools():
        if t.name == "list_tools":
            list_tools = t.fn
            break
    assert list_tools is not None

    set_auth_context(
        AuthContext(type="api_key", subject="owner", scopes=["meta:read", "meta:admin"])
    )
    CATALOG_LIMITER.reset()

    seen: list[str] = []
    cursor = None
    pages = 0
    total = None
    while pages < 20:
        page = list_tools(limit=50, cursor=cursor, server="many")
        if page.get("error") == "rate_limited":
            pytest.fail(f"rate limited during walk: {page}")
        assert page["total"] == 250
        total = page["total"]
        ids = [it["tool_id"] for it in page["items"]]
        assert len(ids) <= 50
        assert len(ids) == len(set(ids)), "duplicate ids within page"
        seen.extend(ids)
        pages += 1
        cursor = page.get("next_cursor")
        if not cursor:
            break

    assert pages == 5, f"expected exactly 5 pages of 50, got {pages}"
    assert len(seen) == 250
    assert len(seen) == len(set(seen)), "duplicate tool_ids across pages"
    assert total == 250
    # first and last pages
    assert "many/tool_000" in seen
    assert "many/tool_249" in seen
    set_auth_context(None)


@pytest.mark.asyncio
async def test_drive_search_and_call_at_scale(pool_math_echo):
    """Key feature 1+2: BM25 finds high-index tool; call_tool invokes it."""
    pool, store, indexer, audit = pool_math_echo
    settings = AppSettings(rate_catalog=10_000, rate_call_tool=10_000)
    mcp = create_meta_mcp(pool, store, indexer, settings)
    tools = {t.name: t.fn for t in mcp._tool_manager.list_tools()}
    set_auth_context(
        AuthContext(type="api_key", subject="owner", scopes=["meta:read", "meta:admin"])
    )
    CATALOG_LIMITER.reset()
    CALL_TOOL_LIMITER.reset()

    search = tools["search_tools"](query="tool number 249", top_k=5)
    assert search.get("results"), search
    ids = [r["tool_id"] for r in search["results"]]
    assert any("249" in i for i in ids), ids

    out = await tools["call_tool"](
        tool_id="many/tool_249", arguments={"payload": "edge"}
    )
    assert out.get("ok") is True, out
    blob = str(out.get("result"))
    assert "tool_249" in blob or "ok" in blob.lower()
    set_auth_context(None)


@pytest.mark.asyncio
async def test_drive_call_tool_rate_limit_default(tmp_path):
    """Key feature 3: call_tool is rate-limited per principal by default."""
    from meta_manager.audit.logger import AuditLogger
    from meta_manager.catalog.indexer import ToolIndexer
    from meta_manager.catalog.store import CatalogStore
    from meta_manager.runtime.pool import SessionPool

    store = CatalogStore(tmp_path / "m.db")
    audit = AuditLogger(tmp_path / "activity.db")
    pool = SessionPool(store, ToolIndexer(), audit)
    settings = AppSettings(
        rate_call_tool=3, rate_window_seconds=60.0, rate_catalog=1000
    )
    mcp = create_meta_mcp(pool, store, ToolIndexer(), settings, audit=audit)
    call = {t.name: t.fn for t in mcp._tool_manager.list_tools()}["call_tool"]
    set_auth_context(
        AuthContext(
            type="oauth", subject="u", client_id="c1", scopes=["meta:read"]
        )
    )
    CALL_TOOL_LIMITER.reset()
    outs = []
    for _ in range(5):
        outs.append(await call(tool_id="nope/x", arguments={}))
    limited = [o for o in outs if o.get("error") == "rate_limited"]
    allowed = [o for o in outs if o.get("error") != "rate_limited"]
    assert len(allowed) == 3, outs
    assert len(limited) == 2, outs
    set_auth_context(None)
    store.close()


def test_drive_oauth_default_scope_read_and_invoke(tmp_path):
    """Key feature 4: omitted OAuth scope → meta:read + meta:invoke (not admin)."""
    settings = AppSettings(
        api_key="test-api-key-16chars",
        oauth_password="test-api-key-16chars",
        public_base_url="http://127.0.0.1:8080",
    )
    store = InboundOAuthStore(tmp_path / "in.db")
    asrv = InboundAuthServer(store, settings)
    reg = asrv.register_client(
        {
            "client_name": "c",
            "redirect_uris": ["http://127.0.0.1:9/cb"],
            "token_endpoint_auth_method": "none",
        }
    )
    import base64
    import hashlib
    import secrets

    v = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    ch = (
        base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    begin = asrv.begin_authorize(
        {
            "response_type": "code",
            "client_id": reg["client_id"],
            "redirect_uri": "http://127.0.0.1:9/cb",
            "state": "s",
            "code_challenge": ch,
            "code_challenge_method": "S256",
        }
    )
    assert begin["scopes"] == ["meta:read", "meta:invoke"]
    assert "meta:admin" not in begin["scopes"]
    store.close()


def test_drive_config_templates_and_ssrf(tmp_path, monkeypatch):
    """Key feature 5: env templates survive save; SSRF blocks metadata."""
    from meta_manager.config.models import ServerConfig
    from meta_manager.config.persist import ConfigManager

    monkeypatch.setenv("SECRET_T", "super-secret-token")
    p = tmp_path / "mcp.json"
    p.write_text(
        """
        {"mcpServers": {
          "remote": {
            "url": "http://127.0.0.1:9/mcp",
            "headers": {"Authorization": "Bearer ${env:SECRET_T}"}
          }
        }}
        """,
        encoding="utf-8",
    )
    mgr = ConfigManager(p)
    cfg = mgr.reload()
    assert "super-secret-token" in cfg.mcpServers["remote"].headers["Authorization"]
    mgr.upsert_server("other", ServerConfig(command="python", args=["x.py"]))
    disk = p.read_text(encoding="utf-8")
    assert "${env:SECRET_T}" in disk
    assert "super-secret-token" not in disk

    with pytest.raises(SsrfError):
        validate_outbound_url("http://169.254.169.254/latest", allow_private=True)
    with pytest.raises(SsrfError):
        validate_outbound_url("http://10.1.2.3/mcp", allow_private=False)
