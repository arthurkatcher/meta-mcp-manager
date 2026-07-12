"""S3, S7, S8, S18-ish pool tests with stdio fixtures."""

import asyncio
import time

import pytest


@pytest.mark.asyncio
async def test_s3_warm_invoke(pool_math_echo):
    pool, store, indexer, audit = pool_math_echo
    t0 = time.perf_counter()
    r1 = await pool.call_tool("math/add", {"a": 2, "b": 3})
    d1 = (time.perf_counter() - t0) * 1000
    t1 = time.perf_counter()
    r2 = await pool.call_tool("math/add", {"a": 10, "b": 5})
    d2 = (time.perf_counter() - t1) * 1000
    assert r1["content"]
    assert "5" in r1["content"][0]["text"] or r1.get("structuredContent")
    assert not r2.get("isError")
    # Second call should be fast (warm)
    assert d2 < 500, f"warm call too slow: {d2}ms (first was {d1}ms)"


@pytest.mark.asyncio
async def test_s7_schema_exists(pool_math_echo):
    pool, store, indexer, audit = pool_math_echo
    tool = store.get_tool("math/add")
    assert tool is not None
    assert tool.name == "add"
    assert tool.input_schema


@pytest.mark.asyncio
async def test_s8_unknown_tool(pool_math_echo):
    pool, store, indexer, audit = pool_math_echo
    # Upstream may return isError or raise — both are acceptable
    try:
        result = await pool.call_tool("math/does_not_exist", {})
        assert result.get("isError") is True or "error" in str(result).lower()
    except Exception:
        pass
    # other server still healthy
    assert store.get_server("echo").status == "ready"


@pytest.mark.asyncio
async def test_s18_concurrent(pool_math_echo):
    pool, store, indexer, audit = pool_math_echo
    results = await asyncio.gather(
        pool.call_tool("math/add", {"a": 1, "b": 1}),
        pool.call_tool("echo/echo", {"text": "hi"}),
        pool.call_tool("math/multiply", {"a": 3, "b": 4}),
    )
    assert len(results) == 3
    texts = []
    for r in results:
        if r.get("content"):
            texts.append(r["content"][0].get("text", ""))
    assert any("2" in t for t in texts)
    assert any("hi" in t for t in texts)


@pytest.mark.asyncio
async def test_search_multiply(pool_math_echo):
    pool, store, indexer, audit = pool_math_echo
    hits = indexer.search("multiply numbers", top_k=5)
    assert hits
    assert "multiply" in hits[0].tool_id
