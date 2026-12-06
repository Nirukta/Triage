"""Run the app with uvicorn on an event loop that every dependency supports.

On Windows, uvicorn picks the Proactor loop, which psycopg's async mode (LangGraph's Postgres
checkpointer) cannot use; this runner uses a selector loop there. On Linux (Render) it is the same
as `uvicorn app.main:app`.

Usage: `uv run python -m app.serve [--port 8000] [--host 127.0.0.1]`.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import selectors
import sys

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    args = parser.parse_args()
    config = uvicorn.Config(
        "app.main:app", host=args.host, port=args.port, proxy_headers=True, forwarded_allow_ips="*"
    )
    server = uvicorn.Server(config)
    if sys.platform == "win32":
        asyncio.run(
            server.serve(), loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())
        )
    else:
        asyncio.run(server.serve())


if __name__ == "__main__":
    main()
