#!/usr/bin/env python3
"""Hardcore evals against real remote MCPs via Meta (or direct pool).

Usage:
  META_URL=http://127.0.0.1:8080/mcp META_API_KEY=dev-key \\
    python scripts/hardcore_eval_real.py

  # optional public tunnel:
  META_URL=https://xxxx.ngrok-free.app/mcp META_API_KEY=dev-key \\
    python scripts/hardcore_eval_real.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from dataclasses import asdict, dataclass
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


@dataclass
class Result:
    id: str
    ok: bool
    ms: float
    detail: str = ""


def _payload(res) -> dict[str, Any]:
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


async def call(session: ClientSession, name: str, args: dict | None = None) -> dict:
    res = await session.call_tool(name, args or {})
    return _payload(res)


async def run() -> int:
    base = os.environ.get("META_URL", "http://127.0.0.1:8080/mcp")
    key = os.environ.get("META_API_KEY", "dev-key-change-me")
    headers = {"Authorization": f"Bearer {key}"}
    results: list[Result] = []

    print(f"Connecting to Meta at {base}")
    t0 = time.perf_counter()
    async with streamablehttp_client(base, headers=headers) as (read, write, *_):
        async with ClientSession(read, write) as session:
            await session.initialize()
            connect_ms = (time.perf_counter() - t0) * 1000
            results.append(Result("R0_connect", True, connect_ms, "initialize ok"))

            # R1: meta surface only
            t = time.perf_counter()
            tools = await session.list_tools()
            names = [x.name for x in tools.tools]
            ok = (
                "search_tools" in names
                and "call_tool" in names
                and "resolve-library-id" not in names
                and len(names) <= 8
            )
            results.append(
                Result(
                    "R1_meta_surface",
                    ok,
                    (time.perf_counter() - t) * 1000,
                    f"tools={names}",
                )
            )

            # R2: list_servers includes real remotes
            t = time.perf_counter()
            servers = await call(session, "list_servers", {"limit": 50})
            ids = [i["id"] for i in servers.get("items", [])]
            statuses = {i["id"]: i.get("status") for i in servers.get("items", [])}
            ok = "context7" in ids and "deepwiki" in ids
            results.append(
                Result(
                    "R2_real_servers_registered",
                    ok,
                    (time.perf_counter() - t) * 1000,
                    f"ids={ids} statuses={statuses}",
                )
            )

            # R3: context7 ready
            ok = statuses.get("context7") == "ready"
            results.append(
                Result(
                    "R3_context7_ready",
                    ok,
                    0,
                    f"status={statuses.get('context7')}",
                )
            )

            # R4: deepwiki ready
            ok = statuses.get("deepwiki") == "ready"
            results.append(
                Result(
                    "R4_deepwiki_ready",
                    ok,
                    0,
                    f"status={statuses.get('deepwiki')}",
                )
            )

            # R5: search finds context7 tools
            t = time.perf_counter()
            search = await call(
                session, "search_tools", {"query": "resolve library documentation id", "top_k": 10}
            )
            hits = search.get("results") or []
            ok = any("context7" in str(h) and "resolve" in str(h) for h in hits)
            results.append(
                Result(
                    "R5_search_context7",
                    ok,
                    (time.perf_counter() - t) * 1000,
                    f"top={[h.get('tool_id') for h in hits[:5]]}",
                )
            )

            # R6: search finds deepwiki
            t = time.perf_counter()
            search = await call(
                session, "search_tools", {"query": "github repository wiki structure", "top_k": 10}
            )
            hits = search.get("results") or []
            ok = any("deepwiki" in str(h) for h in hits)
            results.append(
                Result(
                    "R6_search_deepwiki",
                    ok,
                    (time.perf_counter() - t) * 1000,
                    f"top={[h.get('tool_id') for h in hits[:5]]}",
                )
            )

            # R7: get schema for hyphenated remote tool id
            t = time.perf_counter()
            schema = await call(
                session, "get_tool_schema", {"tool_id": "context7/resolve-library-id"}
            )
            ok = "error" not in schema or schema.get("name")
            # name may be resolve-library-id
            ok = schema.get("name") == "resolve-library-id" or "resolve" in str(schema)
            results.append(
                Result(
                    "R7_schema_hyphen_tool",
                    ok,
                    (time.perf_counter() - t) * 1000,
                    f"name={schema.get('name')} keys={list(schema.keys())}",
                )
            )

            # R8: real call context7 resolve-library-id
            t = time.perf_counter()
            out = await call(
                session,
                "call_tool",
                {
                    "tool_id": "context7/resolve-library-id",
                    "arguments": {
                        "libraryName": "react",
                        "query": "react hooks useState",
                    },
                },
            )
            text = str(out)
            ok = out.get("ok") is True or "react" in text.lower() or "library" in text.lower()
            # if ok field present from meta wrapper
            if isinstance(out.get("result"), dict):
                ok = out.get("ok") is not False and (
                    "react" in str(out["result"]).lower() or not out.get("error")
                )
            results.append(
                Result(
                    "R8_context7_resolve_react",
                    ok,
                    (time.perf_counter() - t) * 1000,
                    text[:300],
                )
            )

            # R9: real call deepwiki structure for public repo
            t = time.perf_counter()
            out = await call(
                session,
                "call_tool",
                {
                    "tool_id": "deepwiki/read_wiki_structure",
                    "arguments": {"repoName": "upstash/context7"},
                },
            )
            text = str(out)
            ok = out.get("ok") is not False and len(text) > 20
            results.append(
                Result(
                    "R9_deepwiki_structure",
                    ok,
                    (time.perf_counter() - t) * 1000,
                    text[:300],
                )
            )

            # R10: concurrent remote + local
            t = time.perf_counter()

            async def one(tid: str, args: dict):
                return await call(session, "call_tool", {"tool_id": tid, "arguments": args})

            outs = await asyncio.gather(
                one("math/add", {"a": 7, "b": 8}),
                one("echo/echo", {"text": "hardcore"}),
                one(
                    "context7/resolve-library-id",
                    {"libraryName": "fastapi", "query": "fastapi dependency injection"},
                ),
                return_exceptions=True,
            )
            ok = not any(isinstance(x, Exception) for x in outs)
            # math should contain 15
            ok = ok and "15" in str(outs[0])
            ok = ok and "hardcore" in str(outs[1])
            results.append(
                Result(
                    "R10_concurrent_mixed",
                    ok,
                    (time.perf_counter() - t) * 1000,
                    f"types={[type(x).__name__ for x in outs]}",
                )
            )

            # R11: pagination over mixed catalog
            t = time.perf_counter()
            page = await call(session, "list_tools", {"limit": 5})
            total = page.get("total", 0)
            ok = total >= 50 + 2  # many-tools + remotes
            results.append(
                Result(
                    "R11_catalog_scale",
                    ok,
                    (time.perf_counter() - t) * 1000,
                    f"total={total}",
                )
            )

            # R12: bad remote tool doesn't kill pool
            t = time.perf_counter()
            bad = await call(
                session,
                "call_tool",
                {"tool_id": "context7/not-a-real-tool", "arguments": {}},
            )
            stats = await call(session, "stats", {})
            ok = stats.get("healthy", 0) >= 3
            results.append(
                Result(
                    "R12_error_isolation",
                    ok,
                    (time.perf_counter() - t) * 1000,
                    f"bad={str(bad)[:120]} healthy={stats.get('healthy')}",
                )
            )

            # R13: search latency under load
            t = time.perf_counter()
            for q in [
                "react documentation",
                "multiply numbers",
                "wiki github",
                "echo message",
                "tool number forty two",
            ]:
                await call(session, "search_tools", {"query": q, "top_k": 5})
            ms = (time.perf_counter() - t) * 1000
            results.append(
                Result("R13_search_burst", ms < 2000, ms, f"5 searches in {ms:.0f}ms")
            )

    # report
    print("\n=== HARDCORE REAL MCP EVAL ===")
    passed = 0
    for r in results:
        flag = "PASS" if r.ok else "FAIL"
        if r.ok:
            passed += 1
        print(f"[{flag}] {r.id:28} {r.ms:8.1f}ms  {r.detail[:120]}")
    print(f"\n{passed}/{len(results)} passed")
    report = {
        "meta_url": base,
        "passed": passed,
        "total": len(results),
        "results": [asdict(r) for r in results],
    }
    out_path = os.environ.get("EVAL_REPORT", "hardcore-eval-report.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    print(f"wrote {out_path}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
