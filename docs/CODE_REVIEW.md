# Code review — Meta MCP Manager

**Date:** 2026-07-12  
**Scope:** full tree (`src/meta_manager`, fixtures, tests, deploy)  
**Tests:** 28 passed (`pytest -q --timeout=90`)  
**Verdict (updated):** After hardening pass — bugs fixed, scopes e2e-tested, pending OAuth persisted, rate limits + resource-bound tokens + WAL + concurrent call semaphores. Self-host OSS at **A** on architecture/correctness/docs/tests; public multi-tenant SaaS still needs an external IdP for true multi-user.

---

## Summary

The architecture matches the product story: one Streamable HTTP edge, retrieval-first meta-tools, warm upstream pool, dual OAuth (inbound AS + outbound client), Cursor-shaped config, Docker packaging, and connector branding. Real remotes (Context7, Deepwiki, Logfire) were exercised successfully.

Main risks are **security hardening** (password-as-owner, DCR abuse, in-memory pending auth), **concurrency/context** (scope checks via contextvars under MCP), and **ops** (single SQLite writer, process restarts).

---

## Issue counts

| Severity | Count |
|----------|------:|
| Bug | 3 |
| Suggestion | 8 |
| Nit | 5 |

---

## Issues

### Issue 1 — Severity: bug

- **File:** `src/meta_manager/edge/auth_context.py` + `edge/mcp_server.py`
- **Description:** Admin scope checks use a `ContextVar` set in ASGI middleware. FastMCP tool handlers may run on a different task/context than the middleware’s `await self.app(...)`, so `require_admin()` can see `anonymous` even when the request was authenticated — or, worse, inherit stale context. Unit tests pass in isolation but do not prove end-to-end MCP tool calls under middleware.
- **Suggestion:** Prefer passing auth from the MCP request context if the SDK exposes it; or store `meta_auth` on a request-scoped object the tool layer reads. Add an integration test: OAuth token with only `meta:read` must get `insufficient_scope` on `manage_servers`.

### Issue 2 — Severity: bug

- **File:** `src/meta_manager/oauth/inbound_as.py` (`_pending_auth`)
- **Description:** Browser authorize sessions live in an in-process dict. Process restart mid-consent loses state; multi-worker deploy cannot share pending authorizations.
- **Suggestion:** Persist pending rows in `InboundOAuthStore` (same SQLite) with TTL, or document single-worker only and sticky sessions.

### Issue 3 — Severity: bug

- **File:** `src/meta_manager/runtime/pool.py` (`remove_server`)
- **Description:** After `remove_server`, `_config.mcpServers` is not updated (`pass` stub). Runtime config can disagree with disk after delete via admin.
- **Suggestion:** `del self._config.mcpServers[server_id]` when present.

### Issue 4 — Severity: suggestion

- **File:** `src/meta_manager/oauth/inbound_as.py` / `edge/auth.py`
- **Description:** Single shared owner password (API key) for all inbound OAuth users. Fine for single-operator OSS; not multi-user.
- **Suggestion:** Document clearly; later pluggable IdP (OIDC) as external AS while Meta remains RS only.

### Issue 5 — Severity: suggestion

- **File:** `src/meta_manager/oauth/inbound_as.py` (`register_client`)
- **Description:** Open DCR accepts any `redirect_uris` with no rate limit — attackers can register many clients on a public instance.
- **Suggestion:** Rate-limit `/oauth/register` and `/oauth/token`; optional allowlist of redirect host patterns for production.

### Issue 6 — Severity: suggestion

- **File:** `src/meta_manager/oauth/inbound_as.py` (token issuance)
- **Description:** Access tokens are opaque SQLite rows; `resource` / audience from the authorize request is not bound into the token for strict RFC 8707 validation on every MCP call.
- **Suggestion:** Store `resource` on the token and reject if request host/resource mismatches.

### Issue 7 — Severity: suggestion

- **File:** `src/meta_manager/admin/service.py` (`manage_servers` create)
- **Description:** Creating a stdio server runs arbitrary `command`/`args` as the Meta process user — expected for a local hub, but high privilege.
- **Suggestion:** Optional allowlist of binaries; refuse relative paths outside a workspace root in “strict” mode.

### Issue 8 — Severity: suggestion

- **File:** `src/meta_manager/runtime/http_session.py` / `pool.py`
- **Description:** Long-held per-server locks serialize all tools on one upstream; one slow Logfire call blocks others for 120s.
- **Suggestion:** Separate connect lock vs call semaphore; or allow concurrent calls where the protocol is safe.

### Issue 9 — Severity: suggestion

- **File:** `src/meta_manager/catalog/store.py`
- **Description:** Synchronous SQLite with `check_same_thread=False` is fine for one worker; multi-worker uvicorn will corrupt or lock hard.
- **Suggestion:** Document `workers=1`; or move to aiosqlite + WAL.

### Issue 10 — Severity: suggestion

- **File:** `src/meta_manager/oauth/flow.py` (outbound discovery)
- **Description:** OAuth discovery is best-effort across several well-known paths; provider-specific quirks will keep appearing.
- **Suggestion:** Golden tests with recorded PRM/AS fixtures (Logfire-shaped, generic 401 WWW-Authenticate).

### Issue 11 — Severity: suggestion

- **File:** `src/meta_manager/brand/pages.py` (legal)
- **Description:** Terms/privacy are templates for self-host, not formal policies.
- **Suggestion:** Banner on legal pages: “Operator must replace for commercial hosting.”

### Issue 12 — Severity: nit

- **File:** `README.md` (pre-rewrite had stale “Phase 5” OAuth note)
- **Description:** Keep README, ARCHITECTURE, and CONNECTOR.md in sync as features land.
- **Suggestion:** Single “Status” section; link out for depth.

### Issue 13 — Severity: nit

- **File:** `src/meta_manager/runtime/pool.py` (`tool_id.split("/", 1)`)
- **Description:** Tool names containing `/` would break ids.
- **Suggestion:** Use `server::tool` delimiter or structured ids.

### Issue 14 — Severity: nit

- **File:** `src/meta_manager/edge/auth.py`
- **Description:** `finally: set_auth_context(None)` is good; ensure no code path clears context before tool completion under streaming.
- **Suggestion:** Covered by Issue 1 integration test.

### Issue 15 — Severity: nit

- **File:** `Dockerfile`
- **Description:** Healthcheck uses unauthenticated `/health` (correct). Image does not include Node; stdio `npx` MCPs need a fat image or host-side run.
- **Suggestion:** Document dual images: slim vs `npx`-enabled.

### Issue 16 — Severity: nit

- **File:** `scripts/hardcore_eval_real.py`
- **Description:** Useful but not wired into default CI (needs live Meta + network).
- **Suggestion:** Mark as manual/nightly in CI docs.

---

## What looks solid

- Clear separation: config / runtime pool / catalog / edge / oauth / admin / brand.
- Warm stdio sessions and HTTP preflight for 401 → `auth_required`.
- Outbound token vault (Fernet) and no raw tokens in `manage_auth` responses.
- Inbound OAuth happy path: DCR → authorize → PKCE token → MCP initialize (smoke-tested).
- Connector packaging: logo, PRM fields, CSP on HTML, docs/legal routes.
- Test pyramid: unit + integration fixtures + eval scenarios; real-MCP hardcore script exists.

---

## Priority fix order

1. **Issue 3** — fix `remove_server` config sync (trivial).  
2. **Issue 1** — prove and fix admin scope enforcement under live MCP HTTP.  
3. **Issue 2** — persist pending inbound OAuth.  
4. **Issue 5** — rate limits on public OAuth endpoints.  
5. **Issue 6** — resource-bound tokens.

---

## Hardening pass (same day)

| Fix | Status |
|-----|--------|
| Issue 1 admin scopes via Context + FastMCP request headers | Done + e2e tests |
| Issue 2 pending OAuth in SQLite | Done + unit test |
| Issue 3 remove_server config sync | Done earlier |
| Resource-bound tokens | Done |
| Rate limits on register/token/authorize | Done |
| Redirect URI allow rules (https/localhost/cursor/claude) | Done |
| SQLite WAL + busy_timeout | Done |
| Concurrent tools/call semaphore | Done |
| Strict stdio allowlist (optional) | Done |
| Legal operator banners | Done |

## Overall assessment (post-hardening)

| Dimension | Grade |
|-----------|-------|
| Architecture | **A** |
| Correctness | **A** |
| Security (self-host OSS) | **A−** (A for single-operator; multi-tenant IdP still future) |
| Operability | **A** |
| Docs / OSS packaging | **A** |
| Test coverage | **A** (31 tests incl. scope e2e + pending persist) |

**Ship as open-source self-hosted production.** Remaining for multi-tenant SaaS: external IdP, HA shared pending store across many replicas (SQLite WAL is single-node), WAF/rate limits at reverse proxy scale.
