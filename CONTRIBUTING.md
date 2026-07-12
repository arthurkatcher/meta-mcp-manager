# Contributing

Thanks for helping improve Meta MCP Manager.

## Development setup

```bash
git clone https://github.com/arthurkatcher/meta-mcp-manager.git
cd meta-mcp-manager

python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate

pip install -e ".[dev]"
cp config/mcp.example.json mcp.json

export META_API_KEY="$(openssl rand -hex 16)"
meta serve --config mcp.json --host 127.0.0.1 --port 8080 --data-dir ./data
```

## Tests

```bash
pytest -q --timeout=90
ruff check src tests
```

Integration tests use fixtures under `fixtures/` (stdio math/echo/many-tools, HTTP time server). Prefer those over live remote MCPs in CI.

## Pull requests

1. Open an issue for large changes when possible.
2. Keep PRs focused; match existing style (ruff line length 100, Python 3.11+).
3. Add or update tests for behavior changes.
4. Do not commit secrets, real `mcp.json` with tokens, `data/`, or `token.key`.
5. Update `CHANGELOG.md` under **Unreleased** for user-visible changes.

## Code of conduct

Be respectful. Harassment or abuse is not welcome. See [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

## Security

Report vulnerabilities privately — see [SECURITY.md](SECURITY.md).
