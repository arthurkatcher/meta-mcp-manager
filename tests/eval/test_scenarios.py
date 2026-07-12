"""Scenario evaluations — one Meta server per combined e2e test (avoids churn)."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import time
from pathlib import Path

import pytest
import pytest_asyncio
import uvicorn


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write_mcp_json(path: Path, servers: dict) -> Path:
    path.write_text(json.dumps({"mcpServers": servers}, indent=2), encoding="utf-8")
    return path


def _tool_payload(res) -> dict:
    if getattr(res, "structuredContent", None):
        sc = res.structuredContent
        if isinstance(sc, dict) and "result" in sc and isinstance(sc["result"], dict):
            return sc["result"]
        return sc if isinstance(sc, dict) else {"value": sc}
    if res.content:
        text = res.content[0].text
        try:
            data = json.loads(text)
            if isinstance(data, dict) and "result" in data and isinstance(data["result"], dict):
                return data["result"]
            return data if isinstance(data, dict) else {"text": text}
        except Exception:
            return {"text": text}
    return {}


@pytest_asyncio.fixture
async def meta_server(tmp_path: Path):
    """Run full MetaApp on a free port."""
    from meta_manager.app import MetaApp
    from meta_manager.config.models import AppSettings

    repo = Path(__file__).resolve().parents[2]
    py = sys.executable
    port = free_port()
    data = tmp_path / "data"
    data.mkdir()
    cfg_path = tmp_path / "mcp.json"
    write_mcp_json(
        cfg_path,
        {
            "math": {
                "command": py,
                "args": [str(repo / "fixtures/stdio_math/server.py")],
            },
            "echo": {
                "command": py,
                "args": [str(repo / "fixtures/stdio_echo/server.py")],
            },
            "many": {
                "command": py,
                "args": [str(repo / "fixtures/stdio_many_tools/server.py")],
            },
        },
    )
    settings = AppSettings(
        host="127.0.0.1",
        port=port,
        api_key="test-meta-key",
        data_dir=str(data),
        config_path=str(cfg_path),
        require_api_key=True,
    )
    meta = MetaApp(settings)
    app = meta.build_starlette()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())

    import httpx

    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            async with httpx.AsyncClient() as client:
                r = await client.get(f"http://127.0.0.1:{port}/health")
                if r.status_code == 200 and r.json().get("tools", 0) >= 50:
                    break
        except Exception:
            await asyncio.sleep(0.1)
    else:
        server.should_exit = True
        try:
            await asyncio.wait_for(task, timeout=5)
        except Exception:
            task.cancel()
        raise TimeoutError("meta server failed to start")

    yield {
        "base": f"http://127.0.0.1:{port}",
        "mcp_url": f"http://127.0.0.1:{port}/mcp",
        "api_key": "test-meta-key",
        "data": data,
        "meta": meta,
    }

    server.should_exit = True
    try:
        await asyncio.wait_for(task, timeout=15)
    except Exception:
        task.cancel()
        try:
            await task
        except Exception:
            pass


@pytest.mark.eval
@pytest.mark.asyncio
async def test_eval_suite_http_edge(meta_server):
    """S1, S2, S3, S6, S7, S11, S11b, S11c, S14, S15 in one session."""
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    # S1 health
    async with httpx.AsyncClient() as client:
        r = await client.get(f"{meta_server['base']}/health")
    assert r.status_code == 200
    assert r.json()["tools"] >= 50

    # S14 unauthenticated MCP fails
    with pytest.raises(Exception):
        async with streamablehttp_client(meta_server["mcp_url"]) as (read, write, *_):
            async with ClientSession(read, write) as session:
                await session.initialize()
                await session.list_tools()

    async with streamablehttp_client(
        meta_server["mcp_url"],
        headers={"Authorization": f"Bearer {meta_server['api_key']}"},
    ) as (read, write, *_):
        async with ClientSession(read, write) as session:
            await session.initialize()

            # S11 meta surface only
            tools = await session.list_tools()
            names = [t.name for t in tools.tools]
            assert "search_tools" in names
            assert "list_tools" in names
            assert "list_servers" in names
            assert len(names) <= 8
            assert "add" not in names

            # S2 list_servers
            res = await session.call_tool("list_servers", {"limit": 10})
            payload = _tool_payload(res)
            assert payload.get("total", 0) >= 3

            # S11b pagination
            seen: list[str] = []
            cursor = None
            for _ in range(20):
                args: dict = {"limit": 1}
                if cursor:
                    args["cursor"] = cursor
                page = _tool_payload(await session.call_tool("list_servers", args))
                for it in page.get("items", []):
                    seen.append(it["id"])
                cursor = page.get("next_cursor")
                if not cursor:
                    break
            assert len(seen) >= 3
            assert len(seen) == len(set(seen))

            # S11c list_tools paginated
            page = _tool_payload(
                await session.call_tool("list_tools", {"limit": 10, "server": "many"})
            )
            assert page.get("total") == 250
            assert len(page.get("items", [])) == 10

            # S6 search
            search = _tool_payload(
                await session.call_tool(
                    "search_tools", {"query": "multiply numbers", "top_k": 5}
                )
            )
            assert search.get("results"), search
            assert any("multiply" in str(x) for x in search["results"])

            # S7 schema
            schema = _tool_payload(
                await session.call_tool("get_tool_schema", {"tool_id": "math/add"})
            )
            assert schema.get("name") == "add" or "add" in str(schema)

            # S3 call
            out = _tool_payload(
                await session.call_tool(
                    "call_tool",
                    {"tool_id": "math/add", "arguments": {"a": 2, "b": 40}},
                )
            )
            assert "42" in str(out) or out.get("ok") is True

    # S15 activity in unified meta.db
    from meta_manager.audit.logger import AuditLogger

    meta_db = meta_server["data"] / "meta.db"
    assert meta_db.exists()
    alog = AuditLogger(meta_db)
    events, total = alog.list_events(limit=50)
    assert total >= 1
    call_events = [e for e in events if e.meta_tool == "call_tool"]
    assert call_events, f"expected call_tool activity rows, got {[e.meta_tool for e in events]}"
    last_call = call_events[0]
    assert last_call.target_tool_id == "math/add" or (
        last_call.target_server_id == "math"
    )
    assert last_call.duration_ms >= 0
    alog.close()
    jsonl = meta_server["data"] / "logs" / "audit.jsonl"
    if jsonl.exists():
        lines = jsonl.read_text(encoding="utf-8").strip().splitlines()
        assert lines
        entry = json.loads(lines[-1])
        assert "meta_tool" in entry
        assert "duration_ms" in entry


@pytest.mark.eval
@pytest.mark.asyncio
async def test_s17_import_cursor_shape(tmp_path, stdio_math_config, stdio_echo_config):
    from meta_manager.audit.logger import AuditLogger
    from meta_manager.catalog.indexer import ToolIndexer
    from meta_manager.catalog.store import CatalogStore
    from meta_manager.config.loader import load_mcp_config
    from meta_manager.runtime.pool import SessionPool

    p = tmp_path / "mcp.json"
    write_mcp_json(
        p,
        {
            "math": stdio_math_config,
            "echo": stdio_echo_config,
            "remote-placeholder": {
                "url": "http://127.0.0.1:1/mcp",
                "headers": {"Authorization": "Bearer x"},
            },
        },
    )
    cfg = load_mcp_config(p)
    store = CatalogStore(tmp_path / "meta.db")
    pool = SessionPool(store, ToolIndexer(), AuditLogger(tmp_path / "activity.db"))
    await pool.load_config(cfg)
    assert store.get_server("math").status == "ready"
    assert store.get_server("echo").status == "ready"
    await pool.close()
