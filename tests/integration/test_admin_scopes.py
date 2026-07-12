"""E2E: meta:read token cannot manage_servers; api key / admin can."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import secrets
import socket
import time
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest_asyncio.fixture
async def meta_http(tmp_path: Path, python_bin: str, repo_root: Path):
    from meta_manager.app import MetaApp
    from meta_manager.config.models import AppSettings

    port = free_port()
    data = tmp_path / "data"
    data.mkdir()
    cfg = tmp_path / "mcp.json"
    cfg.write_text(
        '{"mcpServers":{"math":{"command":%r,"args":[%r]}}}'
        % (python_bin, str(repo_root / "fixtures/stdio_math/server.py")),
        encoding="utf-8",
    )
    # Fix JSON quoting - write properly
    import json

    cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "math": {
                        "command": python_bin,
                        "args": [str(repo_root / "fixtures/stdio_math/server.py")],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    settings = AppSettings(
        host="127.0.0.1",
        port=port,
        api_key="admin-key-xyz",
        oauth_password="admin-key-xyz",
        data_dir=str(data),
        config_path=str(cfg),
        public_base_url=f"http://127.0.0.1:{port}",
        require_api_key=True,
        oauth_enabled=True,
    )
    app = MetaApp(settings).build_starlette()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            r = await httpx.AsyncClient().get(f"http://127.0.0.1:{port}/health")
            if r.status_code == 200:
                break
        except Exception:
            await asyncio.sleep(0.1)
    else:
        server.should_exit = True
        await task
        raise TimeoutError("meta not up")
    yield f"http://127.0.0.1:{port}", "admin-key-xyz"
    server.should_exit = True
    try:
        await asyncio.wait_for(task, timeout=10)
    except Exception:
        task.cancel()


async def _mint_read_only_token(base: str) -> str:
    # DCR
    async with httpx.AsyncClient() as client:
        reg = await client.post(
            f"{base}/oauth/register",
            json={
                "client_name": "scope-test",
                "redirect_uris": ["http://127.0.0.1:9/cb"],
                "token_endpoint_auth_method": "none",
            },
        )
        assert reg.status_code == 201
        cid = reg.json()["client_id"]
        verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
        chal = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        r = await client.get(
            f"{base}/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": "http://127.0.0.1:9/cb",
                "state": "s",
                "code_challenge": chal,
                "code_challenge_method": "S256",
                "scope": "meta:read",  # no admin
                "resource": f"{base}/mcp",
            },
        )
        import re

        m = re.search(r'name="pending_id" value="([^"]+)"', r.text)
        assert m
        pid = m.group(1)
        r = await client.post(
            f"{base}/oauth/authorize",
            data={
                "pending_id": pid,
                "password": "admin-key-xyz",
                "decision": "approve",
            },
            follow_redirects=False,
        )
        assert r.status_code == 302
        from urllib.parse import parse_qs, urlparse

        code = parse_qs(urlparse(r.headers["location"]).query)["code"][0]
        tok = await client.post(
            f"{base}/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": "http://127.0.0.1:9/cb",
                "client_id": cid,
                "code_verifier": verifier,
            },
        )
        assert tok.status_code == 200
        return tok.json()["access_token"]


@pytest.mark.asyncio
async def test_read_scope_cannot_manage(meta_http):
    base, api_key = meta_http
    token = await _mint_read_only_token(base)

    async with streamablehttp_client(
        f"{base}/mcp", headers={"Authorization": f"Bearer {token}"}
    ) as (r, w, *_):
        async with ClientSession(r, w) as session:
            await session.initialize()
            res = await session.call_tool(
                "manage_servers", {"action": "list"}
            )
            text = res.content[0].text if res.content else str(res.structuredContent)
            assert "insufficient_scope" in text or "meta:admin" in text


@pytest.mark.asyncio
async def test_api_key_can_manage(meta_http):
    base, api_key = meta_http
    async with streamablehttp_client(
        f"{base}/mcp", headers={"Authorization": f"Bearer {api_key}"}
    ) as (r, w, *_):
        async with ClientSession(r, w) as session:
            await session.initialize()
            res = await session.call_tool("manage_servers", {"action": "list"})
            text = res.content[0].text if res.content else str(res.structuredContent)
            assert "insufficient_scope" not in text
            assert '"ok": true' in text or '"ok":true' in text or "math" in text
