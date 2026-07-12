"""Config raw template fidelity: save must not expand ${env:}."""

from pathlib import Path

from meta_manager.config.models import ServerConfig
from meta_manager.config.persist import ConfigManager


def test_env_templates_survive_upsert(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "secret-value")
    p = tmp_path / "mcp.json"
    p.write_text(
        """
        {
          "mcpServers": {
            "remote": {
              "url": "http://127.0.0.1:9/mcp",
              "headers": {"Authorization": "Bearer ${env:GH_TOKEN}"}
            }
          }
        }
        """,
        encoding="utf-8",
    )
    mgr = ConfigManager(p)
    cfg = mgr.reload()
    assert "secret-value" in cfg.mcpServers["remote"].headers["Authorization"]
    assert "${env:GH_TOKEN}" in p.read_text(encoding="utf-8")

    # Upsert unrelated server must not expand templates on disk
    mgr.upsert_server(
        "local",
        ServerConfig(command="python", args=["x.py"]),
    )
    disk = p.read_text(encoding="utf-8")
    assert "${env:GH_TOKEN}" in disk
    assert "secret-value" not in disk

    # Update other fields on remote via raw merge path
    raw = mgr.get_raw("remote")
    assert raw is not None
    assert raw["headers"]["Authorization"] == "Bearer ${env:GH_TOKEN}"


def test_set_enabled_preserves_templates(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("T", "tok")
    p = tmp_path / "mcp.json"
    p.write_text(
        '{"mcpServers":{"s":{"url":"http://127.0.0.1:1","headers":{"A":"${env:T}"}}}}',
        encoding="utf-8",
    )
    mgr = ConfigManager(p)
    mgr.reload()
    mgr.set_enabled("s", False)
    disk = p.read_text(encoding="utf-8")
    assert "${env:T}" in disk
    assert '"enabled": false' in disk or '"enabled":false' in disk
