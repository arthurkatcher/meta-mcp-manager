"""CLI: meta serve | reload | auth."""

from __future__ import annotations

import logging
import os
import sys

import click
import uvicorn

from meta_manager import __version__
from meta_manager.config.loader import load_settings_from_env


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )


@click.group()
@click.version_option(__version__, prog_name="meta")
def cli() -> None:
    """Meta MCP Manager — one endpoint for many MCP servers."""


@cli.command("serve")
@click.option("--host", default=None, help="Bind host (default META_HOST or 127.0.0.1)")
@click.option("--port", default=None, type=int, help="Bind port (default META_PORT or 8080)")
@click.option("--config", "config_path", default=None, help="Path to mcp.json")
@click.option("--data-dir", default=None, help="Data directory for SQLite/logs")
@click.option("--api-key", default=None, help="Inbound API key (or META_API_KEY)")
@click.option(
    "--no-require-api-key",
    is_flag=True,
    help="Allow unauthenticated access (dev only)",
)
@click.option(
    "--public-url",
    default=None,
    help="Public base URL for OAuth redirects (e.g. https://xxx.ngrok-free.dev)",
)
def serve(
    host: str | None,
    port: int | None,
    config_path: str | None,
    data_dir: str | None,
    api_key: str | None,
    no_require_api_key: bool,
    public_url: str | None,
) -> None:
    """Start the Meta MCP Manager HTTP server."""
    settings = load_settings_from_env()
    if host:
        settings.host = host
    if port is not None:
        settings.port = port
    if config_path:
        settings.config_path = config_path
    if data_dir:
        settings.data_dir = data_dir
    if api_key:
        settings.api_key = api_key
    if no_require_api_key:
        settings.require_api_key = False
    if public_url:
        settings.public_base_url = public_url
    if settings.require_api_key and not settings.api_key:
        settings.api_key = os.environ.get("META_API_KEY", "dev-key-change-me")
        click.echo(
            f"Warning: using API key from env/default. Set META_API_KEY. "
            f"(key starts with {settings.api_key[:4]}...)",
            err=True,
        )

    _weak_keys = {
        "dev-key-change-me",
        "dev-key-hardcore",
        "changeme",
        "secret",
        "test",
        "please-set-a-strong-unique-api-key",
    }
    public_bind = settings.host in ("0.0.0.0", "::", "[::]")
    if public_bind and settings.require_api_key:
        if not settings.api_key or settings.api_key in _weak_keys or len(settings.api_key) < 16:
            raise click.ClickException(
                "Refusing public bind (0.0.0.0) with weak/missing META_API_KEY. "
                "Set a strong unique META_API_KEY (≥16 chars) or bind to 127.0.0.1."
            )
        if not settings.strict_stdio:
            settings.strict_stdio = True
            click.echo(
                "Note: META_STRICT_STDIO enabled automatically on public bind.",
                err=True,
            )

    # SQLite is single-writer — refuse multi-worker process models
    for env_name in ("WEB_CONCURRENCY", "UVICORN_WORKERS", "META_WORKERS"):
        raw = os.environ.get(env_name)
        if raw and raw.isdigit() and int(raw) > 1:
            raise click.ClickException(
                f"Refusing to start: {env_name}={raw}. "
                "Meta uses a single SQLite product DB — run one worker only."
            )

    _setup_logging(settings.log_level)

    # Lazy import so --help is fast
    from meta_manager.app import MetaApp

    meta = MetaApp(settings)
    app = meta.build_starlette()

    base = settings.resolved_public_base_url()
    click.echo(f"Starting Meta MCP Manager on {base}/mcp")
    click.echo(f"OAuth callback: {base}/oauth/callback")
    click.echo(f"Database: {meta.db.path}")
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="info", workers=1)


@cli.command("auth")
@click.argument("action", type=click.Choice(["login", "status", "logout", "refresh"]))
@click.argument("server_id", required=False)
@click.option("--config", "config_path", default=None)
@click.option("--data-dir", default=None)
@click.option("--public-url", default=None)
def auth_cmd(
    action: str,
    server_id: str | None,
    config_path: str | None,
    data_dir: str | None,
    public_url: str | None,
) -> None:
    """OAuth helpers via AdminService (same as manage_auth meta-tool)."""
    import asyncio
    import json
    from pathlib import Path

    from meta_manager.admin.service import AdminService
    from meta_manager.audit.logger import AuditLogger
    from meta_manager.catalog.indexer import ToolIndexer
    from meta_manager.catalog.store import CatalogStore
    from meta_manager.config.persist import ConfigManager
    from meta_manager.oauth.flow import OAuthManager
    from meta_manager.oauth.vault import TokenVault
    from meta_manager.runtime.pool import SessionPool

    settings = load_settings_from_env()
    if config_path:
        settings.config_path = config_path
    if data_dir:
        settings.data_dir = data_dir
    if public_url:
        settings.public_base_url = public_url

    data = Path(settings.data_dir)
    data.mkdir(parents=True, exist_ok=True)
    cfg_mgr = ConfigManager(settings.config_path)
    cfg_mgr.reload()
    from meta_manager.storage.database import open_meta_database

    db = open_meta_database(data)
    store = CatalogStore(db.path, conn=db.conn)
    vault = TokenVault(db.path, conn=db.conn, key_dir=data)
    oauth = OAuthManager(vault, public_base_url=settings.resolved_public_base_url())

    async def _auth_hdr(sid: str):
        return await oauth.ensure_fresh_token(sid)

    pool = SessionPool(
        store,
        ToolIndexer(),
        AuditLogger(
            db.path,
            conn=db.conn,
            jsonl_path=data / "logs" / "audit.jsonl",
        ),
        auth_header_provider=_auth_hdr,
    )
    admin = AdminService(cfg_mgr, pool, oauth)

    if action != "status" and not server_id:
        raise click.UsageError("server_id required")

    async def run():
        await pool.load_config(cfg_mgr.config)
        try:
            return await admin.manage_auth(action, server_id=server_id or "")
        finally:
            await pool.close()
            store.close()

    result = asyncio.run(run())
    click.echo(json.dumps(result, indent=2))
    if not result.get("ok", True) and action != "status":
        sys.exit(2)


@cli.command("backup")
@click.option("--data-dir", default=None, help="Data directory (default META_DATA_DIR)")
@click.option(
    "--out",
    "out_dir",
    required=True,
    type=click.Path(),
    help="Destination directory for backup copy",
)
@click.option("--config", "config_path", default=None, help="mcp.json to include")
def backup_cmd(data_dir: str | None, out_dir: str, config_path: str | None) -> None:
    """Copy meta.db, token.key, and mcp.json to a backup directory."""
    import shutil
    from datetime import datetime, timezone
    from pathlib import Path

    settings = load_settings_from_env()
    if data_dir:
        settings.data_dir = data_dir
    if config_path:
        settings.config_path = config_path

    src = Path(settings.data_dir)
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    bundle = dest / f"meta-backup-{stamp}"
    bundle.mkdir(parents=True, exist_ok=True)

    copied: list[str] = []
    for name in ("meta.db", "meta.db-wal", "meta.db-shm", "token.key"):
        p = src / name
        if p.exists():
            shutil.copy2(p, bundle / name)
            copied.append(name)
    cfg = Path(settings.config_path)
    if cfg.exists():
        shutil.copy2(cfg, bundle / "mcp.json")
        copied.append("mcp.json")

    if not copied:
        raise click.ClickException(f"Nothing to back up under {src}")
    click.echo(f"Backup written to {bundle}")
    click.echo("Files: " + ", ".join(copied))


def main() -> None:
    cli()


if __name__ == "__main__":
    main()
