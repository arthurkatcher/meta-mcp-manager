"""Warm stdio MCP session — one long-lived process per server."""

from __future__ import annotations

import logging
from contextlib import AsyncExitStack
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from meta_manager.config.models import ServerConfig
from meta_manager.runtime.envfile import merge_stdio_env

logger = logging.getLogger(__name__)

_MAX_LIST_PAGES = 50


class StdioSession:
    def __init__(self, server_id: str, config: ServerConfig):
        self.server_id = server_id
        self.config = config
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None
        self.status = "disconnected"
        self.last_error: str | None = None

    @property
    def session(self) -> ClientSession | None:
        return self._session

    async def connect(self) -> None:
        await self.close()
        assert self.config.command
        base_dir = self.config.cwd or None
        try:
            env = merge_stdio_env(
                self.config.env or None,
                self.config.envFile,
                base_dir=base_dir,
            )
        except FileNotFoundError as e:
            self.status = "error"
            self.last_error = str(e)
            raise
        params = StdioServerParameters(
            command=self.config.command,
            args=list(self.config.args or []),
            env=env,
            cwd=self.config.cwd,
        )
        stack = AsyncExitStack()
        try:
            read, write = await stack.enter_async_context(stdio_client(params))
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            self._stack = stack
            self._session = session
            self.status = "ready"
            self.last_error = None
            logger.info("stdio server %s ready", self.server_id)
        except Exception as e:
            await stack.aclose()
            self.status = "error"
            self.last_error = str(e)
            self._stack = None
            self._session = None
            logger.exception("stdio server %s failed: %s", self.server_id, e)
            raise

    async def list_tools(self) -> list[dict[str, Any]]:
        if not self._session:
            raise RuntimeError(f"Server {self.server_id} not connected")
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        for page in range(_MAX_LIST_PAGES):
            result = await self._session.list_tools(cursor=cursor)
            for t in result.tools:
                tools.append(
                    {
                        "name": t.name,
                        "description": t.description or "",
                        "inputSchema": t.inputSchema
                        if hasattr(t, "inputSchema")
                        else getattr(t, "input_schema", {}),
                    }
                )
            cursor = getattr(result, "nextCursor", None) or getattr(
                result, "next_cursor", None
            )
            if not cursor:
                break
        else:
            logger.warning(
                "stdio %s list_tools hit max pages (%s); catalog may be incomplete",
                self.server_id,
                _MAX_LIST_PAGES,
            )
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        if not self._session:
            raise RuntimeError(f"Server {self.server_id} not connected")
        return await self._session.call_tool(name, arguments)

    async def close(self) -> None:
        if self._stack is not None:
            try:
                await self._stack.aclose()
            except BaseException:
                logger.debug("error closing stdio %s", self.server_id, exc_info=True)
        self._stack = None
        self._session = None
        if self.status != "error":
            self.status = "disconnected"
