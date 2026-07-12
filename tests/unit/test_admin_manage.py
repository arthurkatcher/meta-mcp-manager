"""Unit tests for manage_servers / manage_auth (no real OAuth AS)."""

from __future__ import annotations

import pytest

from meta_manager.admin.service import AdminService
from meta_manager.audit.logger import AuditLogger
from meta_manager.catalog.indexer import ToolIndexer
from meta_manager.catalog.store import CatalogStore
from meta_manager.config.persist import ConfigManager
from meta_manager.oauth.flow import OAuthManager
from meta_manager.oauth.vault import TokenVault
from meta_manager.runtime.pool import SessionPool


@pytest.fixture
def admin_stack(tmp_path, python_bin, repo_root):
    cfg_path = tmp_path / "mcp.json"
    cfg_path.write_text('{"mcpServers": {}}', encoding="utf-8")
    data = tmp_path / "data"
    data.mkdir()
    store = CatalogStore(data / "meta.db")
    vault = TokenVault(data / "oauth.db")
    oauth = OAuthManager(vault, public_base_url="http://127.0.0.1:8080")
    pool = SessionPool(
        store, ToolIndexer(), AuditLogger(data / "activity.db")
    )
    cfg = ConfigManager(cfg_path)
    cfg.reload()
    svc = AdminService(cfg, pool, oauth)
    yield svc, pool, cfg, python_bin, repo_root
    # cleanup handled by tests


@pytest.mark.asyncio
async def test_manage_servers_create_stdio_list_delete(admin_stack):
    svc, pool, cfg, py, root = admin_stack
    r = await svc.manage_servers(
        "create",
        server_id="math",
        command=py,
        args=[str(root / "fixtures/stdio_math/server.py")],
    )
    assert r["ok"] is True
    assert r["runtime_status"] == "ready"
    assert r["tool_count"] >= 2

    listed = await svc.manage_servers("list")
    assert listed["total"] == 1
    assert listed["items"][0]["id"] == "math"

    got = await svc.manage_servers("get", server_id="math")
    assert got["ok"] and got["command"] == py

    deleted = await svc.manage_servers("delete", server_id="math")
    assert deleted["ok"]
    listed2 = await svc.manage_servers("list")
    assert listed2["total"] == 0
    await pool.close()


@pytest.mark.asyncio
async def test_manage_servers_create_http_remote(admin_stack):
    svc, pool, cfg, py, root = admin_stack
    r = await svc.manage_servers(
        "create",
        server_id="context7",
        url="https://mcp.context7.com/mcp",
    )
    assert r["ok"] is True
    # public context7 usually ready without auth
    assert r["runtime_status"] in ("ready", "auth_required", "error")
    if r["runtime_status"] == "ready":
        assert r["tool_count"] >= 1
    await pool.close()


@pytest.mark.asyncio
async def test_manage_auth_status_none(admin_stack):
    svc, pool, cfg, py, root = admin_stack
    await svc.manage_servers(
        "create",
        server_id="math",
        command=py,
        args=[str(root / "fixtures/stdio_math/server.py")],
    )
    st = await svc.manage_auth("status", server_id="math")
    assert st["ok"] is True
    assert st["status"] == "none"
    await pool.close()


@pytest.mark.asyncio
async def test_manage_servers_enable_disable(admin_stack):
    svc, pool, cfg, py, root = admin_stack
    await svc.manage_servers(
        "create",
        server_id="echo",
        command=py,
        args=[str(root / "fixtures/stdio_echo/server.py")],
    )
    d = await svc.manage_servers("disable", server_id="echo")
    assert d["ok"] and d["enabled"] is False
    e = await svc.manage_servers("enable", server_id="echo")
    assert e["ok"] and e["runtime_status"] == "ready"
    await pool.close()
