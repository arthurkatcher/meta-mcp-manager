"""One SQLite product DB for catalog, activity, and OAuth state.

Still multiple *tables* (normalized) — one *file* for ops, backup, and UI.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

from meta_manager.catalog.dbutil import connect_sqlite

logger = logging.getLogger(__name__)

# Bump when adding incompatible schema changes
SCHEMA_VERSION = 2

LEGACY_DB_NAMES = (
    "activity.db",
    "oauth.db",
    "inbound_oauth.db",
)


class MetaDatabase:
    """Shared connection to ``{data_dir}/meta.db``."""

    def __init__(self, path: str | Path, conn: sqlite3.Connection | None = None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = conn or connect_sqlite(self.path)
        self._owns_conn = conn is None
        self._ensure_version()

    def _ensure_version(self) -> None:
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS meta_schema (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        row = self.conn.execute(
            "SELECT value FROM meta_schema WHERE key = 'version'"
        ).fetchone()
        if row is None:
            self.conn.execute(
                "INSERT INTO meta_schema (key, value) VALUES ('version', ?)",
                (str(SCHEMA_VERSION),),
            )
        else:
            # future: run migrations when int(row[0]) < SCHEMA_VERSION
            pass
        self.conn.commit()

    @property
    def version(self) -> int:
        row = self.conn.execute(
            "SELECT value FROM meta_schema WHERE key = 'version'"
        ).fetchone()
        try:
            return int(row[0]) if row else 0
        except (TypeError, ValueError):
            return 0

    def close(self) -> None:
        if self._owns_conn:
            self.conn.close()


def open_meta_database(data_dir: str | Path) -> MetaDatabase:
    """Open unified DB and one-time migrate split legacy files if present."""
    data = Path(data_dir)
    data.mkdir(parents=True, exist_ok=True)
    path = data / "meta.db"
    migrate_legacy_into(path, data)
    return MetaDatabase(path)


def migrate_legacy_into(meta_path: Path, data_dir: Path) -> None:
    """Copy tables from activity.db / oauth.db / inbound_oauth.db into meta.db once."""
    legacy = [data_dir / name for name in LEGACY_DB_NAMES if (data_dir / name).exists()]
    if not legacy:
        return
    # Only migrate if meta is new or missing domain tables
    conn = connect_sqlite(meta_path)
    try:
        existing = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        # Always try copy-missing-rows from legacy; safe with INSERT OR IGNORE
        for leg in legacy:
            _merge_db(conn, leg)
            bak = leg.with_suffix(leg.suffix + ".migrated")
            try:
                if not bak.exists():
                    leg.rename(bak)
                    logger.info("Migrated %s → %s (renamed source to %s)", leg.name, meta_path.name, bak.name)
            except OSError:
                logger.warning("Could not rename legacy DB %s after merge", leg)
        # Ensure version row
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS meta_schema (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta_schema (key, value) VALUES ('version', ?)",
            (str(SCHEMA_VERSION),),
        )
        conn.commit()
        _ = existing  # reserved for future conditional logic
    finally:
        conn.close()


def _merge_db(dest: sqlite3.Connection, src_path: Path) -> None:
    """ATTACH source and copy all user tables into dest (OR IGNORE)."""
    alias = "legacy_src"
    dest.execute(f"ATTACH DATABASE ? AS {alias}", (str(src_path),))
    try:
        tables = dest.execute(
            f"SELECT name FROM {alias}.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        for (name,) in tables:
            if name == "meta_schema":
                continue
            # Create table in dest if missing (copy schema)
            create_sql = dest.execute(
                f"SELECT sql FROM {alias}.sqlite_master WHERE type='table' AND name=?",
                (name,),
            ).fetchone()
            if not create_sql or not create_sql[0]:
                continue
            dest_tables = {
                r[0]
                for r in dest.execute(
                    "SELECT name FROM main.sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if name not in dest_tables:
                # rewrite CREATE to main
                sql = create_sql[0]
                dest.execute(sql)
            try:
                dest.execute(
                    f"INSERT OR IGNORE INTO main.{name} SELECT * FROM {alias}.{name}"
                )
            except sqlite3.Error as e:
                logger.warning("merge table %s from %s: %s", name, src_path.name, e)
        dest.commit()
    finally:
        try:
            dest.execute(f"DETACH DATABASE {alias}")
        except sqlite3.Error:
            pass
