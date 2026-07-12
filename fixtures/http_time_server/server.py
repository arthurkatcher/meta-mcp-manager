#!/usr/bin/env python3
"""Fixture Streamable HTTP MCP: time + add, optional API key auth."""

from __future__ import annotations

import argparse
import os
from datetime import datetime, timezone

from mcp.server.fastmcp import FastMCP
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

mcp = FastMCP("fixture-http-time")


@mcp.tool()
def get_time() -> str:
    """Return the current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


@mcp.tool()
def add(a: float, b: float) -> float:
    """Add two numbers over HTTP transport."""
    return a + b


class ApiKeyMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, api_key: str | None):
        super().__init__(app)
        self.api_key = api_key

    async def dispatch(self, request: Request, call_next):
        if self.api_key:
            auth = request.headers.get("authorization", "")
            expected = f"Bearer {self.api_key}"
            if auth != expected:
                return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9100)
    parser.add_argument(
        "--api-key",
        default=os.environ.get("FIXTURE_HTTP_API_KEY"),
        help="If set, require Authorization: Bearer <key>",
    )
    args = parser.parse_args()

    # FastMCP streamable HTTP
    app = mcp.streamable_http_app()
    if args.api_key:
        app = ApiKeyMiddleware(app, args.api_key)

    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
