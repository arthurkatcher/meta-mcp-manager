"""Proactive OAuth token refresh loop (Phase 5)."""

from __future__ import annotations

import asyncio
import logging

from meta_manager.oauth.vault import TokenVault

logger = logging.getLogger(__name__)


async def proactive_refresh_loop(
    vault: TokenVault,
    *,
    interval_seconds: float = 300,
    within_seconds: float = 600,
) -> None:
    """Background task: refresh tokens expiring soon. Stub until OAuth flow ships."""
    while True:
        try:
            expiring = vault.list_expiring(within_seconds)
            if expiring:
                logger.info("tokens nearing expiry for servers: %s", expiring)
                # Phase 5: call token endpoint per server
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("token refresh loop error")
        await asyncio.sleep(interval_seconds)
