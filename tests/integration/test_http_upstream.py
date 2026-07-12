"""S4 S5 HTTP fixture tests — spawn subprocess servers for isolation."""

from __future__ import annotations

import asyncio
import socket
import sys
import time
from pathlib import Path

import pytest
import pytest_asyncio

ROOT = Path(__file__).resolve().parents[2]
PYTHON = sys.executable


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _wait_port(host: str, port: int, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.2):
                return
        except OSError:
            await asyncio.sleep(0.05)
    raise TimeoutError(f"port {port} not open")


@pytest_asyncio.fixture
async def http_time_server():
    port = free_port()
    proc = await asyncio.create_subprocess_exec(
        PYTHON,
        str(ROOT / "fixtures/http_time_server/server.py"),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        await _wait_port("127.0.0.1", port)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except TimeoutError:
            proc.kill()


@pytest_asyncio.fixture
async def http_key_server():
    port = free_port()
    proc = await asyncio.create_subprocess_exec(
        PYTHON,
        str(ROOT / "fixtures/http_time_server/server.py"),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--api-key",
        "test-key",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        await _wait_port("127.0.0.1", port)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except TimeoutError:
            proc.kill()


@pytest.mark.asyncio
async def test_s4_http_no_auth(http_time_server, tmp_path):
    from meta_manager.audit.logger import AuditLogger
    from meta_manager.catalog.indexer import ToolIndexer
    from meta_manager.catalog.store import CatalogStore
    from meta_manager.config.models import McpConfig
    from meta_manager.runtime.pool import SessionPool

    store = CatalogStore(tmp_path / "meta.db")
    indexer = ToolIndexer()
    audit = AuditLogger(tmp_path / "activity.db")
    pool = SessionPool(store, indexer, audit)
    cfg = McpConfig.model_validate(
        {"mcpServers": {"http-time": {"url": http_time_server}}}
    )
    await pool.load_config(cfg)
    assert store.get_server("http-time").status == "ready"
    hits = indexer.search("time", top_k=5)
    assert any("get_time" in h.tool_id for h in hits)
    result = await pool.call_tool("http-time/get_time", {})
    assert result["content"]
    await pool.close()
    store.close()


@pytest.mark.asyncio
async def test_s5_http_api_key(http_key_server, tmp_path):
    from meta_manager.audit.logger import AuditLogger
    from meta_manager.catalog.indexer import ToolIndexer
    from meta_manager.catalog.store import CatalogStore
    from meta_manager.config.models import McpConfig
    from meta_manager.runtime.pool import SessionPool

    store = CatalogStore(tmp_path / "meta.db")
    indexer = ToolIndexer()
    audit = AuditLogger(tmp_path / "activity.db")
    pool = SessionPool(store, indexer, audit)

    cfg_bad = McpConfig.model_validate(
        {
            "mcpServers": {
                "http-key": {
                    "url": http_key_server,
                    "headers": {"Authorization": "Bearer wrong"},
                }
            }
        }
    )
    await pool.load_config(cfg_bad)
    status = store.get_server("http-key").status
    assert status in ("error", "auth_required")

    cfg_ok = McpConfig.model_validate(
        {
            "mcpServers": {
                "http-key": {
                    "url": http_key_server,
                    "headers": {"Authorization": "Bearer test-key"},
                }
            }
        }
    )
    await pool.load_config(cfg_ok)
    assert store.get_server("http-key").status == "ready"
    r = await pool.call_tool("http-key/get_time", {})
    assert r["content"]
    await pool.close()
    store.close()
