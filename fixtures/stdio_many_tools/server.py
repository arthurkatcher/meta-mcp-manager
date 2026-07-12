#!/usr/bin/env python3
"""Fixture stdio MCP: many tools for catalog/search scale tests."""

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("fixture-many-tools")

def _num_words(n: int) -> str:
    return str(n)


def _register(idx: int) -> None:
    name = f"tool_{idx:03d}"
    desc = (
        f"Utility tool number {idx} ({name}). "
        f"Use when the user asks for tool number {idx} "
        f"or the phrase 'tool number {_num_words(idx)}'."
    )

    def tool_fn(payload: str = "") -> str:
        return f"{name}:ok:{payload}"

    tool_fn.__name__ = name
    tool_fn.__doc__ = desc
    mcp.tool(name=name, description=desc)(tool_fn)


# Large catalog for pagination edge tests (250 > 5× page size of 50)
for i in range(250):
    _register(i)


if __name__ == "__main__":
    mcp.run(transport="stdio")
