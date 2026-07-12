# Hardcore code review — Meta MCP Manager MVP

**Date:** 2026-07-12  
**Scope:** local uncommitted tree (`src/meta_manager`, fixtures, tests, scripts)  
**Mode:** production-readiness / security / correctness

## Verdict

**Ship as MVP for single-user self-host.** Architecture matches the plan (meta-tools + BM25 + warm pool + SQLite). Real remote MCPs (Context7, Deepwiki) work end-to-end under Meta. Not production multi-tenant yet.

| Area | Grade |
|------|-------|
| Architecture | B+ |
| Correctness | B |
| Security | C+ |
| Operability | C |
| Tests | B |

---

## Findings

### Critical / High

#### H1. Deadlock risk: `ensure_ready` re-locks while holding server lock
**Where:** `runtime/pool.py` `call_tool` → `ensure_ready`

`call_tool` does `async with self._lock(server_id)` then `await self.ensure_ready(server_id)`, which **also** takes the same lock. asyncio.Lock is **not** re-entrant → hard deadlock on reconnect path.

**Fix:** pass `already_locked=True` into `ensure_ready`, or only lock inside `ensure_ready` / only around `call_tool` after ready.

#### H2. Public tunnel + long-lived static API key
**Where:** edge auth, default `dev-key-*`

When exposed via ngrok, a static bearer key in client configs is the only gate. No rate limit, no IP allowlist, no key rotation, no audit of auth failures.

**Fix (next):** optional OAuth on edge; short-lived tokens; fail closed if `META_API_KEY` unset in non-dev; rate limit `/mcp`.

#### H3. `Exception` swallow in reconnect can hide `ExceptionGroup`
**Where:** `pool.call_tool` outer `except Exception`

Upstream HTTP 401/network failures often surface as `ExceptionGroup` / `BaseExceptionGroup` (seen in tests). Outer catch may miss them; inner retry path inconsistent.

**Fix:** catch `BaseException` (excluding cancel/exit) same as `_connect_one`.

---

### Medium

#### M1. Tool IDs break if tool name contains `/`
**Where:** `tool_id.split("/", 1)`

Works for `context7/resolve-library-id` (hyphen OK). Fails if a server returns names with `/`.

**Fix:** use a delimiter unlikely in names (`::`) or JSON `{server, name}`.

#### M2. SQLite is not concurrent-safe under multi-worker
**Where:** `catalog/store.py` single connection `check_same_thread=False`

Fine for one uvicorn worker. Multiple workers/processes will corrupt or lock.

**Fix:** document single-worker; or switch to aiosqlite + WAL + one connection per request.

#### M3. No timeouts on upstream `tools/call`
**Where:** stdio/http sessions

Context7 resolve took ~10s in eval (OK). A hung remote can block the per-server lock and queue all tools for that server indefinitely.

**Fix:** `asyncio.wait_for(..., timeout=60)` on `call_tool` / `list_tools`.

#### M4. Config reload CLI is missing
**Where:** `main.py` has no `reload` command; only in-process `MetaApp.reload`

Plan mentioned SIGHUP/reload; not wired.

#### M5. DNS rebinding protection disabled globally
**Where:** `app.py` `enable_dns_rebinding_protection = False`

Needed for Docker/ngrok, but weakens host validation.

**Fix:** allowlist hosts from env (`META_ALLOWED_HOSTS`) instead of full disable.

#### M6. Secrets in user `mcp.json` may be interpolated into process env/logs
**Where:** config loader

`${env:}` is good. Headers with raw tokens in json files risk git commit (user's Cursor config already has keys).

**Fix:** docs + `meta doctor` that redacts; refuse to print full headers.

#### M7. OAuth Phase 5 incomplete
Vault + Fernet exist; no real PKCE/login. Fine for MVP if documented.

---

### Low

#### L1. BM25 only; weak for synonymous queries at 1k+ tools
Acceptable for MVP; hybrid embeddings later.

#### L2. `stateless_http` + `json_response` may diverge from some clients expecting SSE session streams
Works with official Python client; verify Cursor/ChatGPT over tunnel.

#### L3. Audit logs args keys only — good; no retention rotation
#### L4. Hatch package layout / Docker healthcheck uses bare `python` — ensure PATH in image
#### L5. Fixture `http_time_server` uses BaseHTTPMiddleware for API key (streaming footgun) — only for fixtures OK

---

## What the hardcore evals proved

Against live Meta with **Context7 + Deepwiki + stdio fixtures**:

- 5 servers / 59 tools warm and healthy  
- Meta surface is only 6 tools (no flatten)  
- Search ranks `context7/resolve-library-id` and deepwiki tools correctly  
- Hyphenated tool ids work  
- Real `context7/resolve-library-id` for `react` returns library list  
- Real `deepwiki/read_wiki_structure` for `upstash/context7` returns pages  
- Concurrent math + echo + context7  
- Bad tool on remote does not drop healthy count  
- Search burst 5 queries ~30ms  

---

## Priority fix list before “real users”

1. Fix **H1 re-entrant lock** (one-line architectural fix)  
2. Upstream call **timeouts** (M3)  
3. Fail closed without API key in production mode (H2)  
4. Ngrok/Cursor smoke on tunnel with official clients (L2)  
5. Config **reload** endpoint/CLI (M4)  

---

## Summary

Solid MVP foundation; real remote MCPs work. Biggest correctness bug is **non-reentrant lock + ensure_ready**. Biggest security gap is **public exposure model**. Fix H1 before marketing; treat ngrok demos as temporary with a strong random `META_API_KEY`.
