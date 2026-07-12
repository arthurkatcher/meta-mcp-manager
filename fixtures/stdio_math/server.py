#!/usr/bin/env python3
"""Fixture stdio MCP: deterministic math tools."""

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("fixture-math")


@mcp.tool()
def add(a: float, b: float) -> float:
    """Add two numbers (integers or floats) and return their sum."""
    return a + b


@mcp.tool()
def multiply(a: float, b: float) -> float:
    """Multiply two numbers and return the product."""
    return a * b


if __name__ == "__main__":
    mcp.run(transport="stdio")
