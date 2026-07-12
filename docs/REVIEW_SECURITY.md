# Security Review — Meta MCP Manager

**Date:** 2026-07-12  
**Scope:** Inbound OAuth, outbound OAuth, admin tools privilege, rate limiting, security headers, secrets, redirect URI validation, token binding  
**Mode:** Read-only source review (no code changes)  
**Target threat model:** Self-hosted OSS instance exposed to the public Internet (e.g. ngrok / VPS / Docker port publish)

---

## Summary

Meta MCP Manager is a single-operator control plane: one Streamable HTTP edge, dual OAuth (inbound Authorization Server for Claude/ChatGPT clients + outbound OAuth client for upstream MCP servers), and privileged `manage_*` meta-tools. For that model, several fundamentals are already in good shape:

**What is already good**

| Area | Evidence |
|------|----------|
| Inbound PKCE | `begin_authorize` requires `code_challenge`; only `S256` accepted (`inbound_as.py:151-160`). Exchange verifies SHA-256 challenge (`inbound_as.py:282-294`). |
| Redirect URI match | Registered URI must match authorize + token exchange exactly (`inbound_as.py:146-150`, `279-280`). |
| Outbound PKCE | S256 generated with `secrets.token_bytes` (`flow.py:30-34`, `129-161`). |
| Admin privilege gate | `manage_servers` / `manage_auth` call `require_admin(ctx)` (`mcp_server.py:194-198`, `232-236`). `meta:read`-only tokens denied in e2e (`tests/integration/test_admin_scopes.py`). |
| Scope elevation rule | Explicit: `meta:admin` implies all scopes; API keys get full admin (`auth_context.py:23-28`, `65-70`). |
| Consent XSS hygiene | `consent_html` escapes `client_name`, `pending_id`, scopes, errors (`brand/pages.py:256-313`). |
| Security headers | CSP (`script-src 'none'`), `X-Frame-Options: DENY`, `no-store` on `/oauth/*` (`security_headers.py`). |
| Rate limits (partial) | Sliding-window limits on DCR, token, authorize **GET** (`app.py:196-197`, `226-227`, `276-277`). |
| Outbound token vault | Fernet-encrypted blobs in SQLite (`vault.py:56-80`). |
| No raw tokens to LLM | `manage_auth` returns status / authorization_url only (`admin/service.py:110-157`, docstring in `mcp_server.py:227`). |
| Server id validation | Strict id regex before create/update (`admin/service.py:16`, `60-64`). |
| Static path traversal | Basename + allowlist (`app.py:155-159`). |
| Auth context fallback | Middleware ContextVar + re-resolve from FastMCP request Authorization header (`auth_context.py:86-106`) — addresses cross-task ContextVar loss. |

**Overall residual risk for public exposure:** **High if defaults are left unchanged.** The product is intentionally single-owner (password/API-key consent). Combined with open Dynamic Client Registration, default `meta:admin` scope, optional stdio process spawn, and weak default API keys, a misconfigured public instance is easy to fully compromise. Hardening defaults + consent phishing resistance should be prioritized before advertising Internet exposure.

Issue counts: **7 bug · 6 suggestion · 2 nit** (capped at highest-impact items).

---

## Issues

### Issue 1 -- Severity: bug

- File: `src/meta_manager/oauth/inbound_as.py:138`, `162`
- Description: When the authorize request omits `scope`, the server defaults to `"meta:read meta:admin"`. Filtered scopes then grant **full admin** (`manage_servers` create/delete, stdio RCE surface, outbound OAuth). Legitimate MCP clients that do not send a scope get the most privileged token possible. Combined with open DCR (Issue 3) and attacker-controlled `client_name` on the consent screen, a user can be phished into authorizing a malicious client with admin rights in one click + password entry.
- Suggestion: Default scope to `meta:read` only. Require an explicit, user-visible confirm for `meta:admin` (separate checkbox or second step). Prefer never issuing `meta:admin` via OAuth for third-party clients; reserve admin for `META_API_KEY` / local CLI.
- Status: open

### Issue 2 -- Severity: bug

- File: `src/meta_manager/app.py:244-271`, `src/meta_manager/oauth/inbound_as.py:218`, `src/meta_manager/edge/rate_limit.py:31-33`
- Description: `AUTHORIZE_LIMITER` is applied only to **GET** `/oauth/authorize`. **POST** `/oauth/authorize` (password submission) is unlimited. An attacker who obtains a valid `pending_id` (or starts many authorize GETs under the 30/min budget) can brute-force `META_OAUTH_PASSWORD` / `META_API_KEY` offline-style against the live endpoint with no lockout. Password comparison is also non-constant-time (`password != expected`).
- Suggestion: Rate-limit authorize POST per IP **and** per `pending_id` (e.g. 5 failures / 15 min then drop pending). Use `hmac.compare_digest` for password (and API key / client_secret) checks. After N failures, purge pending session.
- Status: open

### Issue 3 -- Severity: bug

- File: `src/meta_manager/oauth/inbound_as.py:83-128`, `src/meta_manager/main.py:71-72`, `docker-compose.yml:7-9`
- Description: Dynamic Client Registration is open (any caller can mint clients). Redirect URI policy allows any `https://` host plus custom schemes `cursor://` and `claude://` (`inbound_as.py:88-98`). There is no registration secret, no operator allowlist, and no binding of clients to known product redirect hosts. Docker/CLI defaults include API key `dev-key-change-me` while compose binds `0.0.0.0:8080`. A public instance left on defaults is fully open to anyone who knows/guesses the default key **or** who phishes the consent password (Issues 1–2).
- Suggestion: Fail startup if `api_key` is missing/default when `host` is not loopback. Document “set `META_API_KEY` + `META_OAUTH_PASSWORD` before public expose.” Optionally gate DCR behind a registration token or restrict redirect hosts via env allowlist (`META_REDIRECT_URI_ALLOWLIST`).
- Status: open

### Issue 4 -- Severity: bug

- File: `src/meta_manager/admin/service.py:326-345`, `src/meta_manager/config/models.py:98`, `src/meta_manager/config/loader.py:74-75`, `src/meta_manager/runtime/stdio_session.py:30-38`
- Description: `strict_stdio` defaults to **false**. Any principal with `meta:admin` (API key or OAuth admin token) can `manage_servers(action=create, command=..., args=...)` and Meta will spawn that process as the service user. On a public host this is remote code execution with the Meta process privileges. Allowlist prefixes exist but are empty/off by default.
- Suggestion: Default `META_STRICT_STDIO=true` when not on localhost, or always-on for Docker images. Require absolute paths under `META_STDIO_ALLOW_PREFIXES`. Consider disabling stdio create entirely when `META_HOST=0.0.0.0` unless explicitly opted in.
- Status: open

### Issue 5 -- Severity: bug

- File: `src/meta_manager/oauth/inbound_store.py:179-195`
- Description: Auth-code consumption is check-then-update without an atomic predicate:

  ```python
  row = SELECT * FROM auth_codes WHERE code = ?
  if used or expired: return None
  UPDATE auth_codes SET used = 1 WHERE code = ?
  ```

  Concurrent token requests with the same `code` can both pass the `used` check before either commit (SQLite serializes writers, but the read is not a locked exclusive transaction with `BEGIN IMMEDIATE` + conditional update). Classic authorization-code double-spend risk under parallel clients or retries.
- Suggestion: Single statement, e.g. `UPDATE auth_codes SET used=1 WHERE code=? AND used=0 AND expires_at>?` and require `rowcount == 1` before issuing tokens. Prefer storing only a hash of the code at rest.
- Status: open

### Issue 6 -- Severity: bug

- File: `src/meta_manager/app.py:289-347`
- Description: Outbound OAuth callback error path interpolates untrusted query parameters into HTML without escaping:

  ```python
  body=f"<h1>OAuth error</h1><p>{err}: {desc}</p>"
  ```

  and exception messages similarly. CSP on `/oauth/*` sets `script-src 'none'`, which reduces impact, but HTML injection / attribute breakout and misleading content remain possible. Success path embeds `server_id` which is constrained by id regex (lower risk).
- Suggestion: Pass all dynamic strings through `html.escape` (same pattern as `consent_html`). Prefer a dedicated error template that never embeds raw exception text from upstream.
- Status: open

### Issue 7 -- Severity: bug

- File: `src/meta_manager/oauth/flow.py:255-369`, `src/meta_manager/admin/service.py:207-216`
- Description: Outbound OAuth discovery uses `httpx.AsyncClient(..., follow_redirects=True)` against attacker-influenced URLs: `manage_servers` can register any `url`, then `manage_auth(login)` fetches `.well-known` and may follow redirects / fetch `resource_metadata` URLs from `WWW-Authenticate` without host allowlisting. That is server-side request forgery (SSRF) to link-local, cloud metadata, and internal networks from the Meta host. HTTP upstreams themselves are also SSRF-capable for tool traffic.
- Suggestion: Block private/link-local/metadata IP ranges for outbound HTTP + discovery (optional `META_ALLOW_PRIVATE_UPSTREAMS` for lab use). Do not follow redirects across hosts, or re-validate final URL against the same policy. Cap redirect count.
- Status: open

### Issue 8 -- Severity: suggestion

- File: `src/meta_manager/oauth/inbound_store.py:50-89`, `197-249`, `src/meta_manager/oauth/vault.py`
- Description: **Outbound** tokens are Fernet-encrypted (`TokenVault`). **Inbound** access tokens, refresh tokens, auth codes, and client secrets are stored as **plaintext primary keys / columns** in `inbound_oauth.db`. Disk theft, backup leak, or container volume exposure yields immediately usable bearer tokens (30-day refresh lifetime) and confidential client secrets. Also, vault key file `token.key` is written with default umask and no `chmod 0o600` (`vault.py:30-40`). Invalid `META_TOKEN_KEY` silently falls back to file key rather than failing closed (`vault.py:23-32`).
- Suggestion: Store only SHA-256 hashes of bearer tokens/codes (lookup by hash). Encrypt client_secret at rest. Create `token.key` with `0o600`. If `META_TOKEN_KEY` is set but invalid, raise at startup.
- Status: open

### Issue 9 -- Severity: suggestion

- File: `src/meta_manager/oauth/inbound_as.py:326-337`, `src/meta_manager/oauth/inbound_store.py:251-261`
- Description: Resource (audience) binding is implemented but weakened by a legacy fallback: if validation with `expected_resource` fails, the code retries with `expected_resource=None` and only then checks mismatch when `at.resource` is set. Tokens issued with `resource=NULL` (legacy or unexpected rows) are accepted against any resource expectation. Authorize also accepts an arbitrary `resource` query parameter from the client (`inbound_as.py:139`) and stores it on the token without requiring it equal `self.resource` — a client can mint tokens bound to a wrong audience string (or rely on empty resource) and still pass edge validation via the fallback path depending on stored value.
- Suggestion: Reject authorize if `resource` is present and not equal to the configured MCP resource (RFC 8707). Remove the unscoped legacy accept path after migration, or only accept NULL resource during a versioned grace period. Always require non-null resource on new issues.
- Status: open

### Issue 10 -- Severity: suggestion

- File: `src/meta_manager/oauth/inbound_store.py:271-284`, `304-324`
- Description: Refresh tokens are single-use (deleted on consume) and new pair issued — good rotation. There is **no refresh-token reuse detection**: if a stolen old refresh token is presented after rotation, the server returns `invalid_grant` but does **not** revoke the family of tokens. An attacker who races refresh can keep a parallel session. Access tokens remain valid until TTL even after refresh.
- Suggestion: Track `family_id` / rotation counter; on reuse of a consumed refresh token, revoke all tokens for that client/subject family. Optionally bind refresh to `client_id` + hash at rest.
- Status: open

### Issue 11 -- Severity: suggestion

- File: `src/meta_manager/edge/rate_limit.py:10-37`, `src/meta_manager/app.py:193-280`
- Description: In-process sliding windows are appropriate for single-worker self-host, but: (1) per-key deques grow unbounded in the dict (one entry per unique IP forever until process restart); (2) multi-worker / multi-replica deployments do not share limiters; (3) authorize POST / consent password path is not covered (Issue 2); (4) keys use `request.client.host` which is trivial to spoof or collapse behind reverse proxies unless `ProxyHeaders` / trusted hop config is set.
- Suggestion: Cap map size / evict idle keys. Document “single worker” or put limits at reverse proxy. Honor `X-Forwarded-For` only from trusted proxies. Add password-attempt limiter.
- Status: open

### Issue 12 -- Severity: suggestion

- File: `src/meta_manager/edge/mcp_server.py:60-100`, `src/meta_manager/edge/auth_context.py:23-28`
- Description: `meta:read` can still `call_tool` against every upstream tool (including destructive third-party actions). Naming implies read-only catalog access; actual power is “invoke anything connected.” For a personal hub this matches the product, but operators exposing Meta to multiple OAuth clients should know `meta:read` is not a least-privilege boundary for upstream side effects.
- Suggestion: Document clearly. Longer term: optional per-server / per-tool ACLs, or a true `meta:invoke` scope separate from catalog search.
- Status: open

### Issue 13 -- Severity: suggestion

- File: `src/meta_manager/app.py:374-381`
- Description: DNS rebinding protection on the MCP SDK transport is explicitly disabled (`enable_dns_rebinding_protection = False`). Combined with Host-header-sensitive deployments and public tunnels, this increases exposure if Meta is reachable on unexpected Host values. Often needed for reverse-proxy/ngrok setups, but it is a conscious security tradeoff.
- Suggestion: Make this configurable (`META_DNS_REBINDING_PROTECTION`) defaulting to on when binding loopback, off only when `META_PUBLIC_URL` is set. Validate `Host` against public base URL when protection is off.
- Status: open

### Issue 14 -- Severity: nit

- File: `src/meta_manager/oauth/flow.py:66`, `181-186`
- Description: Outbound pending PKCE state lives only in process memory (`self._pending`). Restart mid-login fails safely (state unknown) — good security property — but there is no TTL sweep of abandoned pending entries beyond expiry check at callback. Low risk of memory growth if login is spammed via admin API (admin-gated).
- Suggestion: Persist pending with TTL like inbound, or periodically prune entries older than 900s. Already expires at callback (`> 900`).
- Status: open

### Issue 15 -- Severity: nit

- File: `src/meta_manager/edge/auth.py:84`, `src/meta_manager/oauth/inbound_as.py:271-272`, `312-313`
- Description: API key and client_secret comparisons use `!=` / `==` rather than constant-time compares. Same class as password check (Issue 2). Practical exploit difficulty is moderate over network noise but easy to fix.
- Suggestion: `hmac.compare_digest` for all secret equality checks; ensure both sides are same-length normalized strings.
- Status: open

---

## Focus-area notes (evidence)

### 1. Inbound OAuth (`inbound_as.py`, `inbound_store.py`, `edge/auth.py`, `auth_context.py`)

- Full code flow: DCR → authorize (PKCE) → password consent → code → token → Bearer on `/mcp`.
- Public routes correctly exempted under `/oauth/`, `/.well-known/`, etc. (`auth.py:14-22`).
- Pending authorize sessions **are** SQLite-backed with TTL (`inbound_store.py:286-320`) — improves on earlier in-memory design.
- Single shared owner password (or API key fallback) is by design for OSS single-tenant; not multi-user IAM.

### 2. Outbound OAuth (`flow.py`, `vault.py`)

- RFC 9728-style discovery + AS metadata + DCR to upstream when no static client id.
- Tokens encrypted at rest; refresh path stores rotated refresh tokens when provided.
- Callback endpoint is unauthenticated (necessary for browser redirect) but bound by unguessable `state` + PKCE verifier held server-side.

### 3. Admin tools privilege

- Gate is real and integration-tested for `meta:read` denial.
- Residual risk is mostly **what admin can do** once obtained (stdio spawn, arbitrary HTTP upstreams), not missing checks on the tools themselves.

### 4. Rate limiting

- Present for register / token / authorize GET; missing for authorize POST password and general `/mcp` abuse.
- Process-local only.

### 5. Security headers

- Solid baseline for HTML consent/docs; CSP is strict. Not a substitute for server-side auth fixes.

### 6. Secrets / redirect URIs / token binding

- Redirect URI allowlist is scheme-based, not host-based (see Issue 3).
- Resource binding exists but legacy fallback softens it (Issue 9).
- Split brain: outbound vault encrypted, inbound tokens plaintext (Issue 8).

---

## Recommended priority for public self-host

1. **P0:** Strong unique `META_API_KEY` + `META_OAUTH_PASSWORD`; never ship `dev-key-change-me` on `0.0.0.0`.
2. **P0:** Default OAuth scope to `meta:read`; rate-limit + lockout on consent password POST.
3. **P0:** Enable `strict_stdio` / allowlist when Internet-facing.
4. **P1:** Atomic auth-code consume; hash tokens at rest; SSRF egress policy.
5. **P1:** Escape OAuth callback HTML; constant-time secret compares.
6. **P2:** Refresh reuse detection; Host/DNS-rebinding config; document `meta:read` invoke power.

---

## Out of scope / not reviewed in depth

- Upstream MCP server trust (tools can still do anything the upstream allows once invoked).
- Supply-chain / dependency CVEs.
- Full multi-worker HA deployment story.
- TLS termination (assumed at reverse proxy / tunnel).
