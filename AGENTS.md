# AGENTS.md — Meta MCP Manager

Instructions for coding agents working in this repository.

## Project

**Meta MCP Manager** (`meta-manager`) is a self-hosted control plane that federates many upstream MCP servers (stdio + Streamable HTTP) behind **one** retrieval-first MCP endpoint.

Clients (Cursor, Claude, ChatGPT, Grok, …) connect once and use a small fixed meta-tool surface instead of hundreds of upstream schemas:

```
search_tools → get_tool_schema → call_tool
list_servers · list_tools · stats
manage_servers · manage_auth   (admin)
```

- **Package:** `src/meta_manager/`, CLI entrypoint `meta`
- **Version:** `0.1.0` (MIT) — public OSS: https://github.com/arthurkatcher/meta-mcp-manager
- **Runtime:** Python 3.11+, single-process SQLite, warm upstream pool
- **Audience:** single-operator / small-team self-host today; multi-tenant SaaS is roadmap, not current scope

## Orchestrator

**Grok (xAI)** is the primary orchestrator for this codebase in Arthur’s workspace:

- Owns end-to-end implementation, hardening, tests, Docker/OSS packaging, and local runbooks.
- Prefers small, reviewable changes that match existing ADRs over greenfield rewrites.
- When multi-step work is needed, may spawn specialized subagents (explore / plan / review) but remains accountable for the final result and for not breaking the security model.
- Does not treat “demo defaults” as production: public bind, weak keys, open DCR, and plaintext secrets are defects to fix or document, not features to expand.

Other agents (Claude Code, Cursor, CI bots) should follow this file and defer to the same ADRs.

## Architecture (do not invent a second design)

| Layer | Path | Role |
|-------|------|------|
| Config | `config/` | Cursor-compatible `mcp.json`; keep `${env:VAR}` templates on disk; interpolate at runtime only |
| Runtime | `runtime/` | Warm pool; stdio serialize (ADR-003); HTTP concurrent after exclusive reconnect; SSRF; `envFile` |
| Catalog | `catalog/` | SQLite `servers` / `tools` + BM25 index |
| Edge | `edge/` | FastMCP meta-tools, auth context, rate limits, security headers / CSP |
| OAuth | `oauth/` | Outbound vault (Fernet) + inbound AS (PKCE, DCR, hashed tokens) |
| Audit | `audit/` | Meta-tool activity → SQLite `activity` (+ optional JSONL mirror) |
| Storage | `storage/` | One product DB: `{META_DATA_DIR}/meta.db` (schema versioned) |
| Admin | `admin/` | `manage_servers` / `manage_auth` service layer |
| Brand | `brand/` | Consent / landing pages, logos |
| CLI | `main.py` | `meta serve`, `meta backup`, … |

**ADR reminders (full text in `ARCHITECTURE.md`):**

1. **Retrieval-first** — never flatten all upstream tools into the client tool list.
2. **Config vs runtime** — `mcp.json` = how to connect; SQLite = catalog/health/activity/tokens.
3. **Warm stdio** — spawn once; serialize connect+call; reconnect on transport failure only.
4. **Pagination** — opaque cursors on `list_*` (and activity when exposed).

Data layout:

```text
mcp.json              → connect definitions (templates OK)
meta.db               → servers, tools, activity, oauth_* (one file)
token.key             → Fernet key for outbound tokens (mode 0600)
logs/audit.jsonl      → optional activity mirror
```

## Security non-negotiables

- Default OAuth consent scopes: **`meta:read` + `meta:invoke`** (not admin).
- Public bind (`0.0.0.0`) must refuse weak / placeholder API keys; prefer `strict_stdio`.
- Inbound access/refresh/auth codes: **hashed at rest** (`sha256:`); outbound tokens: **Fernet vault**.
- Activity log: **arg keys only** by default — never log secret-bearing argument values.
- SSRF: block link-local / metadata; private URLs only if `META_ALLOW_PRIVATE_URLS` allows.
- Rate limits today: **in-process sliding window** (tools by principal, OAuth by IP). Do not pretend multi-replica Redis exists until implemented.
- Single worker only (`WEB_CONCURRENCY` / uvicorn workers must stay 1) — SQLite product DB.
- DCR can be locked down (`META_DCR_ENABLED`, `META_DCR_TOKEN`, redirect allowlist).

When adding features, ask: *Could a `meta:admin` caller or open DCR make this worse on a public host?*

## Development commands

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest -q
ruff check src tests
meta serve --config config/mcp.example.json --host 127.0.0.1 --port 8080 --api-key "$META_API_KEY"
```

- Prefer **targeted** tests for the area you touch; full `pytest` before release/push.
- Do not commit `.venv/`, `data/`, `token.key`, real `mcp.json` secrets, or API keys.
- Live local demos often use `/tmp/mcp.admin.json` and `/tmp/meta-admin-data` — do not assume those are in-repo.

## Code conventions

- Python 3.11+, type-friendly, small modules aligned with the table above.
- Prefer extending existing packages over new top-level frameworks.
- JSONL/SQLite activity: one row = **one meta-tool invocation**; upstream work is a detail of `call_tool`.
- Config persistence must preserve env templates; never write resolved secrets back to `mcp.json`.
- CSP / OAuth: `form-action` must allow HTTPS client redirects (Claude/ChatGPT callbacks) or consent “succeeds” server-side and appears stuck in the browser.
- Keep public docs honest: self-host MVP, not multi-tenant SaaS-complete.

## Out of scope (unless the user explicitly expands)

- Multi-tenant SaaS isolation, Redis rate limits, HA multi-worker
- Full Activity UI (DB is ready; product UI is not required for backend work)
- Flattening upstream tools into the client tool list
- Logging full argument/result bodies by default

## Related docs

| Doc | Use |
|-----|-----|
| `README.md` | User-facing install, OAuth, Docker |
| `ARCHITECTURE.md` | ADRs + component map |
| `SECURITY.md` | Vulnerability reporting |
| `CONTRIBUTING.md` | PR / dev expectations |
| `CHANGELOG.md` | Released behavior |
| `docs/` | Deeper design / review notes |

## Agent checklist before finishing a task

1. Changes match ADRs and security non-negotiables.
2. Tests added or updated for behavior changes; `pytest` green.
3. No secrets or local data dirs staged for commit.
4. README/CHANGELOG only if user-facing behavior or release notes need it.
5. If restarting a local Meta for demos, confirm `/health` shows expected fields (`activity`, `database`, `schema_version`) so the process is not a stale binary.
