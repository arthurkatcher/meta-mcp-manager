# Connector packaging (open source)

This document describes what Meta MCP Manager exposes for remote MCP clients
(Claude, ChatGPT, Cursor, etc.) when self-hosted.

## Required public surface

| Path | Purpose |
|------|---------|
| `/mcp` | Streamable HTTP MCP endpoint |
| `/.well-known/oauth-protected-resource` | RFC 9728 PRM (+ `/mcp` variant) |
| `/.well-known/oauth-authorization-server` | RFC 8414 AS metadata |
| `/oauth/register` | Dynamic Client Registration |
| `/oauth/authorize` | Browser consent |
| `/oauth/token` | Token endpoint |
| `/static/logo.svg` | Connector logo |
| `/static/favicon.svg` | Favicon |
| `/docs` | Human docs |
| `/legal/terms` | Terms (self-host OSS template) |
| `/legal/privacy` | Privacy (self-host OSS template) |
| `/brand` | Brand pack page |
| `/health` | Liveness + stats |

## PRM fields shipped

- `resource`, `authorization_servers`, `scopes_supported`
- `resource_name`, `resource_documentation`
- `resource_tos_uri`, `resource_policy_uri`
- `logo_uri` → `{origin}/static/logo.svg`

## Auth models

1. **Inbound OAuth** (Claude/ChatGPT): DCR + PKCE + owner password consent  
2. **API key**: `Authorization: Bearer <META_API_KEY>` (local/dev)

Scopes: `meta:read` (tools), `meta:admin` (`manage_servers` / `manage_auth`).

## Security headers (HTML / OAuth)

- `Content-Security-Policy` (strict, no third-party scripts)
- `X-Frame-Options: DENY`
- `X-Content-Type-Options: nosniff`
- `Referrer-Policy: no-referrer`
- `Permissions-Policy` (geo/mic/camera off)
- OAuth responses: `Cache-Control: no-store`

## Operator checklist (production)

- [ ] Stable HTTPS domain (`META_PUBLIC_URL`)
- [ ] Strong `META_API_KEY` / `META_OAUTH_PASSWORD`
- [ ] Review/replace `/legal/*` copy for your jurisdiction
- [ ] Optional: replace `/static/logo.svg` with your mark
- [ ] Rate limiting / reverse proxy in front of public deploy
- [ ] Backup `META_DATA_DIR` (tokens, catalog, config)

## Not yet (honest gaps)

- Multi-user IdP (Auth0/Okta) as external AS
- Token revocation endpoint
- Marketplace submission assets beyond self-host branding
- HA multi-instance session store for pending authorizations
