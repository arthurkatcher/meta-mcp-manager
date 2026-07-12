"""S11b S11c S12 pagination and scale."""

import pytest


@pytest.mark.asyncio
async def test_s11b_list_servers_paginated(pool_math_echo):

    pool, store, indexer, audit = pool_math_echo
    items1, total = store.list_servers_page(offset=0, limit=1)
    assert total >= 3
    assert len(items1) == 1
    items2, _ = store.list_servers_page(offset=1, limit=1)
    assert items1[0].id != items2[0].id
    # walk all
    seen = set()
    offset = 0
    while offset < total:
        page, total = store.list_servers_page(offset=offset, limit=1)
        for s in page:
            seen.add(s.id)
        offset += 1
    assert len(seen) == total


@pytest.mark.asyncio
async def test_s11c_list_tools_paginated(pool_math_echo):
    pool, store, indexer, audit = pool_math_echo
    items, total = store.list_tools_page(offset=0, limit=10)
    assert total >= 250
    assert len(items) == 10
    # filter by server
    many, many_total = store.list_tools_page(offset=0, limit=100, server_id="many")
    assert many_total == 250
    assert len(many) == 100
    assert all(t.server_id == "many" for t in many)


@pytest.mark.asyncio
async def test_s12_stats_and_search_latency(pool_math_echo):
    import time

    pool, store, indexer, audit = pool_math_echo
    st = store.stats()
    assert st["tools"] >= 250
    assert st["healthy"] >= 3
    t0 = time.perf_counter()
    indexer.search("tool number 42", top_k=5)
    ms = (time.perf_counter() - t0) * 1000
    assert ms < 50, f"search {ms}ms"
