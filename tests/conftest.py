"""Shared test setup for every test package.

Runs before any `app` module is imported: unit tests never read a developer's `.env`, and never
open real network connections (spec section 1, rule 7).
"""

from __future__ import annotations

import os

os.environ["TRIAGE_ENV_FILE"] = ""
os.environ.setdefault("ENV", "test")

import asyncio
import sys
from collections.abc import Iterator
from typing import Any, cast

import pytest

if sys.platform == "win32":
    import selectors

    def pytest_asyncio_loop_factories(config: Any, item: Any) -> dict[str, Any]:
        """psycopg's async mode (LangGraph's checkpointer) cannot use Windows' default Proactor loop.

        Defined only on Windows: pytest-asyncio rejects a hook that returns nothing.
        """
        return {"selector": lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())}


@pytest.fixture(scope="session", autouse=True)
def _tokenizer() -> None:
    """Load tiktoken's encoding once before the network guard (downloaded on first use, then cached)."""
    from app.quill.rag.chunking import count_tokens

    count_tokens("warm up")


@pytest.fixture(autouse=True)
def _no_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Fail loudly if a unit test opens a real socket. Integration tests may (Testcontainers)."""
    if request.node.get_closest_marker("integration") or request.node.get_closest_marker("chaos"):
        yield
        return
    import socket

    real_connect = socket.socket.connect

    def guard(sock: socket.socket, address: object) -> None:
        # Loopback is allowed: asyncio on Windows connects an internal self-pipe socket pair.
        host: object = cast(tuple[object, ...], address)[0] if isinstance(address, tuple) else address
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise RuntimeError(f"unit tests must not open network connections (to {host!r})")
        real_connect(sock, address)  # type: ignore[arg-type]

    monkeypatch.setattr(socket.socket, "connect", guard)
    yield
