from pathlib import Path

import pytest

from meta_manager.config.loader import interpolate_env, load_mcp_config
from meta_manager.config.models import McpConfig, TransportType


def test_interpolate_env():
    assert interpolate_env("Bearer ${env:TOKEN}", {"TOKEN": "abc"}) == "Bearer abc"
    assert interpolate_env("${env:MISSING}", {}) == ""


def test_load_stdio_and_http(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "secret")
    p = tmp_path / "mcp.json"
    p.write_text(
        """
        {
          "mcpServers": {
            "local": {
              "command": "python",
              "args": ["s.py"],
              "env": {"X": "${env:GH_TOKEN}"}
            },
            "remote": {
              "url": "http://127.0.0.1:9/mcp",
              "headers": {"Authorization": "Bearer ${env:GH_TOKEN}"}
            }
          }
        }
        """,
        encoding="utf-8",
    )
    cfg = load_mcp_config(p)
    assert cfg.mcpServers["local"].transport == TransportType.STDIO
    assert cfg.mcpServers["local"].env["X"] == "secret"
    assert cfg.mcpServers["remote"].transport == TransportType.HTTP
    assert "secret" in cfg.mcpServers["remote"].headers["Authorization"]


def test_reject_empty_server():
    with pytest.raises(Exception):
        McpConfig.model_validate({"mcpServers": {"bad": {}}})
