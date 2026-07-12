"""Shared fixtures for unit/integration/eval tests."""

from __future__ import annotations

import json
import socket
import sys
from pathlib import Path

import pytest
import pytest_asyncio

ROOT = Path(__file__).resolve().parents[1]
PYTHON = sys.executable


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def repo_root() -> Path:
    return ROOT


@pytest.fixture
def python_bin() -> str:
    return PYTHON


@pytest.fixture
def tmp_data(tmp_path: Path) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    return d


def write_mcp_json(path: Path, servers: dict) -> Path:
    path.write_text(json.dumps({"mcpServers": servers}, indent=2), encoding="utf-8")
    return path


@pytest.fixture
def stdio_math_config(python_bin: str, repo_root: Path) -> dict:
    return {
        "command": python_bin,
        "args": [str(repo_root / "fixtures/stdio_math/server.py")],
    }


@pytest.fixture
def stdio_echo_config(python_bin: str, repo_root: Path) -> dict:
    return {
        "command": python_bin,
        "args": [str(repo_root / "fixtures/stdio_echo/server.py")],
    }


@pytest.fixture
def stdio_many_config(python_bin: str, repo_root: Path) -> dict:
    return {
        "command": python_bin,
        "args": [str(repo_root / "fixtures/stdio_many_tools/server.py")],
    }


@pytest_asyncio.fixture
async def pool_math_echo(tmp_data, stdio_math_config, stdio_echo_config, stdio_many_config):
    from meta_manager.audit.logger import AuditLogger
    from meta_manager.catalog.indexer import ToolIndexer
    from meta_manager.catalog.store import CatalogStore
    from meta_manager.config.models import McpConfig
    from meta_manager.runtime.pool import SessionPool
    from meta_manager.storage.database import open_meta_database

    db = open_meta_database(tmp_data)
    store = CatalogStore(db.path, conn=db.conn)
    indexer = ToolIndexer()
    audit = AuditLogger(
        db.path,
        conn=db.conn,
        jsonl_path=tmp_data / "logs" / "audit.jsonl",
    )
    pool = SessionPool(store, indexer, audit, connect_concurrency=4)
    cfg = McpConfig.model_validate(
        {
            "mcpServers": {
                "math": stdio_math_config,
                "echo": stdio_echo_config,
                "many": stdio_many_config,
            }
        }
    )
    await pool.load_config(cfg)
    yield pool, store, indexer, audit
    await pool.close()
    store.close()
    audit.close()
    db.close()
