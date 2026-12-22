"""The deploy busy probe answers in time when the owner host does not.

``release.yml`` stops waiting after 10 seconds and reads no answer as "idle",
so a slow answer lets a deploy kill a live import.
"""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import httpx2
import pytest

from src.interface.api.app import create_app

pytestmark = pytest.mark.slow

# AuthenticationOk, then ReadyForQuery (idle).
_LOGIN_ACCEPTED = b"R\x00\x00\x00\x08\x00\x00\x00\x00" + b"Z\x00\x00\x00\x05I"


@asynccontextmanager
async def _silent_postgres(greeting: bytes) -> AsyncGenerator[int]:
    """Accept connections, send ``greeting``, and never say anything more."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        writer.write(greeting)
        try:
            while await reader.read(1024):
                pass
        except ConnectionError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()


@pytest.mark.parametrize(
    "greeting",
    [
        pytest.param(b"", id="silent-from-the-start"),
        pytest.param(_LOGIN_ACCEPTED, id="silent-after-login"),
    ],
)
async def test_a_silent_owner_host_reads_as_busy_before_the_gate_gives_up(
    greeting: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = httpx2.ASGITransport(app=create_app())
    async with (
        _silent_postgres(greeting) as port,
        httpx2.AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        monkeypatch.setenv(
            "MIGRATION_DATABASE_URL",
            f"postgresql://owner:pw@127.0.0.1:{port}/mixd"
            "?sslmode=disable&gssencmode=disable",
        )
        async with asyncio.timeout(8):
            response = await client.get("/api/v1/health?busy=true")

    assert response.status_code == 200
    body = response.json()
    assert body["busy"] is True
    assert body["busy_probe_error"] == "TimeoutError"
    assert "running_operation_runs" not in body
