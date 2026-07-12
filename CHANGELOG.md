# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0] — 2026-07-12

### Added

- Self-hosted Meta MCP Manager: warm stdio + HTTP upstream pool
- Retrieval-first meta-tools: `search_tools`, `get_tool_schema`, `call_tool`, paginated `list_*`, `stats`
- Admin plane: `manage_servers`, `manage_auth` with OAuth scopes (`meta:read`, `meta:invoke`, `meta:admin`)
- Outbound OAuth (PKCE) with Fernet token vault; inbound OAuth AS/PRM/DCR for Claude/ChatGPT-style clients
- Unified product SQLite (`meta.db`): catalog, activity log, OAuth state
- Activity audit: per meta-tool call, actor labels, arg keys only
- Hardening: SSRF policy, rate limits, hashed inbound secrets, atomic auth codes, strict stdio on public bind
- Docker image + Compose; connector branding (logo, docs, legal, CSP)
- Default OAuth consent: `meta:read` + `meta:invoke` (admin must be requested)
- Access tokens default TTL: 7 days; refresh tokens 30 days
- `meta backup` CLI for `meta.db` + `token.key` + `mcp.json`

### Security

- Public bind refuses weak API keys
- CSP `form-action` allows HTTPS redirects to OAuth clients after consent
- Inbound client secrets / tokens stored as digests

[Unreleased]: https://github.com/arthurkatcher/meta-mcp-manager/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/arthurkatcher/meta-mcp-manager/releases/tag/v0.1.0
