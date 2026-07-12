#!/usr/bin/env python3
"""Fixture stdio MCP: echo and controlled failure."""

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("fixture-echo")


@mcp.tool()
def echo(text: str) -> str:
    """Echo a message back to the caller unchanged."""
    return text


@mcp.tool()
def fail_if(reason: str) -> str:
    """Always fail with the given reason (for error-path tests)."""
    raise RuntimeError(reason)


if __name__ == "__main__":
    mcp.run(transport="stdio")
