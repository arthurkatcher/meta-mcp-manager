# Meta MCP Manager — Architecture

## Purpose

Self-hosted control plane that connects many upstream MCP servers (stdio + HTTP) and exposes **one** Streamable HTTP MCP endpoint with a small meta-tool surface and BM25 retrieval.

## ADRs

### ADR-001: Retrieval-first meta-tools (not flatten)

Clients never receive hundreds of upstream tool schemas. They call `search_tools` / paginated `list_*` / `call_tool`.

### ADR-002: Config vs runtime state

- **mcp.json** (Cursor-compatible): server definitions  
- **SQLite** (`data/meta.db`): catalog, health  
- **Encrypted vault** (`oauth_tokens` + Fernet key): OAuth tokens (Phase 5)

### ADR-003: Warm stdio pool

stdio processes spawn once at connect and stay warm. Per-server asyncio lock serializes **connect + tools/call** for stdio (single JSON-RPC stream). HTTP upstreams allow limited concurrent calls after an exclusive reconnect. Transport failures reconnect once; tool `isError` does not.

### ADR-004: Pagination

`list_servers` and `list_tools` use opaque base64 cursors (`limit`, `cursor` → `items`, `next_cursor`, `total`).

## Components

See `src/meta_manager/`:

| Module | Role |
|--------|------|
| `config/` | mcp.json load + env interpolation |
| `runtime/` | stdio/http sessions + pool |
| `catalog/` | SQLite + BM25 |
| `edge/` | meta FastMCP + API key middleware |
| `oauth/` | token vault + login stubs |
| `audit/` | JSONL call log |

## Edge meta-tools

`search_tools`, `get_tool_schema`, `call_tool`, `list_servers`, `list_tools`, `stats`

## Deploy

Docker Compose → `http://127.0.0.1:8080/mcp` with `Authorization: Bearer $META_API_KEY`.  
Public access: ngrok/cloudflared tunnel.
