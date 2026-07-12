# Architecture review — Meta MCP Manager

**Date:** 2026-07-12  
**Mode:** read-only senior review (architecture, correctness, concurrency, operability, tests)  
**Scope:** `src/meta_manager` runtime/catalog/app/config, `tests/`, Docker deploy  
**Context:** self-hosted OSS single-operator hub (not multi-tenant SaaS wishlist)

---

## Summary

Meta MCP Manager is a coherent self-hosted control plane: Cursor-shaped `mcp.json` → warm stdio/HTTP upstream pool → SQLite catalog + BM25 search → single Streamable HTTP edge with a small meta-tool surface, dual OAuth (inbound AS + outbound client), and Docker packaging. The ADRs (retrieval-first tools, config vs runtime state, warm pool) match the implementation in spirit.

Correctness is mostly solid for the happy path. Several earlier high-severity issues appear fixed (non-reentrant deadlock via `_holding_lock`, `BaseException` handling for anyio groups, inbound pending OAuth in SQLite, call timeouts, connect vs call separation). Remaining risk clusters are:

1. **Concurrency on shared protocol sessions** — concurrent `tools/call` on the same stdio (and possibly streamable-HTTP) session after the connect lock is released.
2. **Config round-trip** — load interpolates `${env:VAR}`, then any `save()` rewrites expanded secrets and drops templates; Docker mounts `mcp.json` read-only while admin mutates config.
3. **Shared mutable index/store without coordination** — full BM25 rebuild on every connect/reconnect with no lock; SQLite single-connection used from many async tasks.
4. **Test gaps** — pool race/reconnect, config persist fidelity, Docker/admin write path, envFile, upstream `list_tools` pagination, rate limits.

Overall: **ship-quality MVP for local single-worker self-host**, with a short sprint of concurrency + config/deploy fixes before recommending public tunnels with admin tools enabled.

---

## Issues

### Issue 1 -- Severity: bug

- File: `src/meta_manager/runtime/pool.py:224-231` (also retry path `264-268`)
- Description: `call_tool` takes the per-server connect lock only long enough to `ensure_ready`, then releases it and allows up to 8 concurrent `session.call_tool` via `_call_sem`. Stdio MCP is a single JSON-RPC stream over one process stdin/stdout; concurrent calls can interleave reads/writes and corrupt the session (or confuse the SDK’s in-flight map). ADR-003 in `ARCHITECTURE.md` still says the lock “serializes calls.” Concurrent *cross-server* calls are fine; concurrent *same-server stdio* is not.
- Suggestion: Serialize tools/call per stdio session (`Semaphore(1)` or hold a call lock for the whole invoke). Optionally allow limited concurrency only for HTTP transports if the streamable client is proven safe. Update ADR-003 to match.
- Status: open

### Issue 2 -- Severity: bug

- File: `src/meta_manager/runtime/pool.py:225-231`, `153-166`, `123-147`
- Description: Use-after-close race: task A gets a ready `session`, drops the connect lock, then task B runs `upsert_and_connect` / `load_config` / reconnect and closes the old session while A is mid-`call_tool`. `load_config` does not take per-server locks at all, so reload/admin can tear down sessions under active calls.
- Suggestion: Reference-count sessions or hold a shared call lock for the invoke duration (reader-writer: exclusive connect, shared call). Make `load_config` / `remove_server` wait for inflight calls or cancel them cleanly. At minimum, take the server lock for the full call on stdio.
- Status: open

### Issue 3 -- Severity: bug

- File: `src/meta_manager/config/loader.py:36-52`, `src/meta_manager/config/persist.py:29-60`, `89-92`
- Description: `load_mcp_config` eagerly interpolates `${env:VAR}` into the in-memory model. `ConfigManager.save()` serializes that resolved model. Any `manage_servers` create/update/enable/delete rewrites `mcp.json` with **plaintext expanded secrets** and drops the original templates. Operators who relied on env-based headers (e.g. `Bearer ${env:GH_TOKEN}`) lose that on first admin mutation; secrets land on disk under `/data`.
- Suggestion: Keep raw JSON (or pre-interpolation tree) as source of truth; interpolate only when building runtime `ServerConfig` for the pool. On save, write the raw structure. Add a unit test: load with `${env:X}`, upsert unrelated server, file still contains `${env:X}`.
- Status: open

### Issue 4 -- Severity: bug

- File: `docker-compose.yml:14-15`, `src/meta_manager/config/persist.py:48-54`, `src/meta_manager/admin/service.py:214-216`
- Description: Compose mounts `./config/mcp.docker.json:/data/mcp.json:ro`. Admin `manage_servers` create/update/delete calls `ConfigManager.save()` → `os.replace` onto that path → **ERoFS / permission failure** at runtime even though the in-memory pool may have connected. Dynamic server management is broken under the default compose layout.
- Suggestion: Mount a writable copy (init container or entrypoint `cp` if missing), or document that compose demo is read-only catalog and disable admin writes when config path is not writable. Prefer writable `/data/mcp.json` seeded from the example.
- Status: open

### Issue 5 -- Severity: bug

- File: `src/meta_manager/runtime/stdio_session.py:58-73`, `http_session.py:143-159`, `pool.py:86`
- Description: Upstream `list_tools` ignores MCP pagination (`nextCursor` / cursor). Servers with large tool surfaces return only the first page; the catalog and BM25 index silently under-count. The edge meta-tool paginates *its* SQLite catalog correctly, but the *ingest* path does not.
- Suggestion: Loop `list_tools` until no cursor (SDK may expose this on the result). Cap max pages with a warning. Fixture with many tools already exists (`stdio_many_tools`) — assert catalog count matches fixture once pagination is fixed.
- Status: open

### Issue 6 -- Severity: bug

- File: `src/meta_manager/config/models.py:34`, `src/meta_manager/runtime/stdio_session.py:34-38`, `src/meta_manager/config/persist.py:73-74`
- Description: `envFile` is modeled and re-serialized but never loaded when spawning stdio. Cursor-compatible configs that rely on `envFile` for secrets will start upstreams without those vars (silent misconfiguration).
- Suggestion: Resolve `envFile` at connect time (dotenv-style parse into the `env` dict passed to `StdioServerParameters`), without writing resolved secrets back to disk.
- Status: open

### Issue 7 -- Severity: suggestion

- File: `src/meta_manager/catalog/indexer.py:34-45`, `src/meta_manager/runtime/pool.py:148-199`
- Description: Every connect/reconnect/remove rebuilds the entire BM25 corpus from SQLite with no lock. Concurrent `search_tools` during rebuild can observe torn `_tools` / `_bm25` pairs (IndexError or wrong scores). Rebuilds are O(all tools) per server event — fine for tens of servers, noisy under flapping reconnects.
- Suggestion: Rebuild under an `asyncio.Lock` (or swap atomically via local vars then assign). Prefer incremental update for one `server_id` when only that server changed.
- Status: open

### Issue 8 -- Severity: suggestion

- File: `src/meta_manager/catalog/store.py:33-37`, `dbutil.py:12-20`, `src/meta_manager/oauth/vault.py:43`
- Description: Shared `sqlite3` connections with `check_same_thread=False` and no application-level serialization. Async tasks interleave execute/commit on one connection. WAL + busy_timeout help across *processes*, not concurrent use of one connection from many coroutines. Also: multi-worker uvicorn would share files unsafely.
- Suggestion: Document single uvicorn worker (default `uvicorn.run` is fine). Serialize store access with an asyncio lock, or use `aiosqlite` / one connection per operation. Fail loudly if `WEB_CONCURRENCY`/`workers` > 1.
- Status: open

### Issue 9 -- Severity: suggestion

- File: `src/meta_manager/runtime/pool.py:251-284`
- Description: On *any* first-call failure (bad args, tool not found, 4xx application error), the pool reconnects the upstream and retries once. That amplifies load on healthy servers, resets warm state, and rebuilds BM25 for non-transport errors.
- Suggestion: Retry only on transport/session failures (timeout, closed stream, connection reset, cancelled session). Do not reconnect for `isError` tool results or validation errors.
- Status: open

### Issue 10 -- Severity: suggestion

- File: `src/meta_manager/oauth/flow.py:66`, `149-153`, `181-184`
- Description: Outbound OAuth PKCE `PendingAuth` is process-local memory. Restart during browser consent loses state (`Unknown or expired OAuth state`). Inbound pending was persisted; outbound was not.
- Suggestion: Persist pending outbound auth (state → payload + TTL) in `oauth.db` next to tokens, same pattern as `pending_authorize`.
- Status: open

### Issue 11 -- Severity: suggestion

- File: `src/meta_manager/oauth/vault.py:34-40`
- Description: Fernet key auto-created as `token.key` via `write_bytes` without forcing mode `0o600`. On a shared host, group/other readable key decrypts the entire token vault.
- Suggestion: `os.open(..., O_CREAT|O_WRONLY|O_EXCL, 0o600)` or `chmod 0o600` after write. Document `META_TOKEN_KEY` for explicit key management. Never log key material.
- Status: open

### Issue 12 -- Severity: suggestion

- File: `Dockerfile:1-28`, `docker-compose.yml:1-31`, `src/meta_manager/main.py:71-77`
- Description: Container runs as root; default `META_API_KEY=dev-key-change-me`; no `META_PUBLIC_URL` so OAuth redirect metadata resolves to `http://127.0.0.1:8080` inside/behind Docker — broken for real tunnels. HEALTHCHECK hits public `/health` (OK) but compose does not surface public URL guidance.
- Suggestion: Non-root USER; require explicit API key in compose override example; document `META_PUBLIC_URL` for ngrok/cloudflared; optional fail-closed if key is still the default and `META_HOST=0.0.0.0`.
- Status: open

### Issue 13 -- Severity: suggestion

- File: `src/meta_manager/app.py:116-129`, `src/meta_manager/edge/auth.py:14-22`
- Description: `/health` is unauthenticated and returns catalog stats (server/tool counts, auth_required counts) plus OAuth endpoints. Useful for ops; mild information leak on a public tunnel.
- Suggestion: Keep liveness minimal (`{"status":"ok"}`) on public; put detailed stats behind auth or a separate `/health/detail`.
- Status: open

### Issue 14 -- Severity: suggestion

- File: `src/meta_manager/edge/rate_limit.py:30-33`, `src/meta_manager/edge/auth.py`
- Description: Rate limits cover DCR/authorize/token only. `/mcp` (API key or stolen bearer) has no request rate limit. Fine for trusted LAN; painful if a misbehaving agent loops `call_tool` against paid upstreams.
- Suggestion: Optional per-token sliding window on `/mcp` (e.g. 120 req/min) configurable via env — cheap for self-host.
- Status: open

### Issue 15 -- Severity: suggestion

- File: `src/meta_manager/admin/service.py:326-345`, `src/meta_manager/config/models.py:98-99`
- Description: `strict_stdio` + allow prefixes exist but default off. With admin tools + API key, a client can spawn arbitrary commands as the Meta user — expected for a personal hub, dangerous if the edge is public.
- Suggestion: Default `strict_stdio=true` in Docker images; document clearly. Keep default-off for local CLI ergonomics.
- Status: open

### Issue 16 -- Severity: suggestion

- File: `src/meta_manager/runtime/pool.py:76-81`, `ARCHITECTURE.md:19-21`
- Description: Dead code / comment stub in `_connect_one` (“store original without injecting secrets… pass”). Effective OAuth headers are session-local via `model_copy`, which is good, but in-memory `_config` comments are stale; ADR-003 is outdated vs call-sem design.
- Suggestion: Delete the no-op block; refresh ARCHITECTURE.md ADR-003 and component table (OAuth is past “stubs”).
- Status: open

### Issue 17 -- Severity: nit

- File: `src/meta_manager/runtime/pool.py:216-218`, `src/meta_manager/edge/mcp_server.py:80-84`
- Description: `tool_id` is `server/tool` split on first `/`. Tool names with `/` would mis-parse. Uncommon in practice.
- Suggestion: Document the constraint; or use `server_id` + `name` as separate fields for `call_tool` (keep `tool_id` as display).
- Status: open

### Issue 18 -- Severity: nit

- File: `src/meta_manager/audit/logger.py:16-40`
- Description: Append-only JSONL with no rotation, no size cap, open/close per call. Fine for light use; long-running hubs will grow unbounded.
- Suggestion: Size-based rotate or daily rotate; optional drop when disk full rather than raising into the call path (currently errors would fail the `finally` after a successful call).
- Status: open

### Issue 19 -- Severity: nit

- File: `src/meta_manager/main.py:1`, `src/meta_manager/app.py:364-367`
- Description: Module docstring mentions `reload` CLI; `MetaApp.reload` exists but no `meta reload` command. Operators must restart or use `manage_servers(action=reload)`.
- Suggestion: Wire a thin CLI or document admin reload as the only path; fix the docstring.
- Status: open

### Issue 20 -- Severity: nit

- File: `src/meta_manager/catalog/indexer.py:70-75`
- Description: Zero-score filtering logic is slightly awkward (`if score <= 0 and tokens: if hits and hits[0].score > 0: continue`) then substring fallback. Works for the multiply demo; edge cases (all zero, partial positives) are under-tested.
- Suggestion: Expand unit tests for empty index, empty query, substring fallback, and no-match queries.
- Status: open

---

## What's solid

- **Clear product architecture**: retrieval-first meta-tools (`search_tools` → `get_tool_schema` → `call_tool`) avoid dumping hundreds of upstream schemas to the client — the right shape for agent UX.
- **Warm pool**: stdio processes and HTTP sessions stay up; connect concurrency bounded (`connect_concurrency`); 120s call timeout; close with timeout on shutdown.
- **Auth failure path**: HTTP preflight + `is_auth_failure` walks ExceptionGroups; surfaces `auth_required` and steers agents to `manage_auth(login)`.
- **Config model compatibility**: Cursor/Claude-ish `mcpServers` with transport inference, bare map heuristic, `${env:VAR}` at load time.
- **Atomic config write**: `mkstemp` + `os.replace` is the right pattern (when the filesystem is writable).
- **Catalog**: SQLite schema is simple; WAL/busy_timeout/foreign_keys set; paginated list APIs with opaque cursors on the edge.
- **BM25 + substring fallback**: practical for small catalogs without an external search service.
- **Edge security surface**: pure ASGI auth middleware (streaming-safe), security headers/CSP on HTML, OAuth rate limits, admin scope checks with ContextVar + header re-resolve.
- **Inbound OAuth**: DCR + PKCE + consent, pending authorize persisted (restart-safe), resource-aware tokens, integration tests for read-vs-admin scopes.
- **Outbound OAuth**: PKCE, discovery, vault encryption, proactive refresh in `ensure_fresh_token`, tokens never returned to the model via manage_auth status.
- **App wiring**: `MetaApp` composition root is readable; lifespan ties startup connect + graceful pool close; brand/docs/health routes complete enough for connector stores.
- **Tests that matter**: stdio warm invoke + multi-server concurrent calls; HTTP fixture upstreams; admin create/list/delete; pagination; inbound OAuth + pending persist; eval edge scenarios.
- **Docker basics**: slim image, volume for data, healthcheck, fixtures packaged for demo stdio servers.

---

## Top 5 improvements for next sprint

1. **Serialize per-server invokes for stdio (and fix session teardown races)**  
   Hold a call lock for the full `tools/call` on stdio; coordinate `load_config`/`remove_server` with inflight calls. This is the highest correctness risk under real agent parallelism.

2. **Fix config source-of-truth vs interpolation**  
   Persist raw `mcp.json` templates; interpolate only at runtime. Unblocks safe admin edits and stops secret materialization on disk.

3. **Make Docker compose admin-safe**  
   Writable seeded `mcp.json`, non-root user, documented `META_PUBLIC_URL` + non-default API key, `strict_stdio` default in the image.

4. **Harden catalog ingest + index**  
   Paginate upstream `list_tools`; lock or atomic-swap BM25 rebuild; only reconnect/retry on transport failures.

5. **Close the test gaps that lock the above**  
   - Same-server concurrent `call_tool` (stdio) must not corrupt session  
   - Config round-trip preserves `${env:…}` after upsert  
   - Upstream tool count with multi-page list  
   - Admin save failure when config path is read-only (clear error)  
   - Outbound OAuth pending survives process restart  
   - Pool does not reconnect on application-level tool errors  

---

## Test coverage gaps (detail)

| Area | Present | Missing |
|------|---------|---------|
| Pool stdio warm / multi-server concurrent | yes | same-server concurrent, mid-call reconnect, selective retry |
| HTTP upstream connect + key header | yes | SSE path, 401 → auth_required → login reconnect e2e |
| Catalog pagination / stats | yes | BM25 rebuild during search; empty/substring edge cases |
| Config load + env interpolate | yes | persist round-trip; envFile; concurrent admin writes |
| Admin manage_servers | yes | write failure on RO filesystem; strict_stdio allowlist |
| Inbound OAuth + scopes e2e | yes | rate-limit 429; token resource mismatch |
| Outbound OAuth | PKCE unit only | discovery fixtures; pending persist; refresh + header inject |
| Edge middleware | scopes via real HTTP | unauthenticated /mcp 401 shape; health detail leakage |
| Docker / deploy | none automated | compose up smoke; config writable |

---

## Component map (as reviewed)

| Path | Role | Notes |
|------|------|-------|
| `runtime/pool.py` | Warm session pool, invoke, reconnect | Core concurrency design needs tightening |
| `runtime/stdio_session.py` | Long-lived stdio MCP client | Clean connect/close; no concurrent call safety |
| `runtime/http_session.py` | Streamable HTTP + SSE, preflight 401 | Solid auth_required detection |
| `catalog/store.py` | SQLite servers/tools | Sync API; needs external serialization |
| `catalog/indexer.py` | BM25 | Full rebuild; no lock |
| `catalog/dbutil.py` | WAL helpers | Good defaults for single process |
| `config/models.py` | Pydantic mcp.json + AppSettings | Complete enough |
| `config/loader.py` | Load + interpolate | Interpolate-at-load is the persist bug root |
| `config/persist.py` | Atomic save / mutate | Good I/O; wrong data fidelity |
| `app.py` | Composition + HTTP routes + lifespan | Clean wiring |
| `main.py` | Click CLI serve/auth | No reload command |
| `Dockerfile` / `docker-compose.yml` | Deploy | Demo-oriented; RO config + root user |

---

*End of review. No source files were modified except this document.*
