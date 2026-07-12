# Security Policy

## Supported versions

| Version | Supported |
|---------|-----------|
| 0.1.x   | Yes       |

This project is a **self-hosted** MCP control plane. You are responsible for network exposure, reverse-proxy TLS, and secret strength.

## Reporting a vulnerability

Please **do not** open a public GitHub issue for security bugs.

1. Email the maintainer via the contact listed on the [GitHub profile](https://github.com/arthurkatcher) or open a **private** security advisory on this repository (GitHub → Security → Advisories).
2. Include: affected version/commit, reproduction steps, impact, and any suggested fix.
3. Allow a reasonable time for a fix before public disclosure (we aim to acknowledge within a few days).

## Hardening checklist (operators)

- Set a strong unique `META_API_KEY` (≥16 chars); prefer separate `META_OAUTH_PASSWORD`.
- Do not bind `0.0.0.0` without a strong key (the app refuses weak keys on public bind).
- Terminate TLS at a reverse proxy or tunnel; keep Meta on loopback when possible.
- For public OAuth clients: set `META_DCR_TOKEN` and/or `META_DCR_REDIRECT_ALLOWLIST`.
- Prefer `META_STRICT_STDIO=true` and `META_ALLOW_PRIVATE_URLS=false` when exposed.
- Treat `meta:admin` as full control of configured stdio commands (RCE surface).
- Back up `meta.db`, `token.key`, and `mcp.json` (`meta backup --out …`).

## Scope notes

- Outbound OAuth tokens are Fernet-encrypted at rest; inbound bearer secrets are stored as digests.
- Activity logs record argument **keys** only by default (not values).
- Rate limits are in-process sliding windows (per principal for tools, per IP for OAuth HTTP).
