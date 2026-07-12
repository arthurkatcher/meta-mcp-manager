"""Unified durable storage (single SQLite product database)."""

from meta_manager.storage.database import MetaDatabase, open_meta_database

__all__ = ["MetaDatabase", "open_meta_database"]
