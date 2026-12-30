"""A server that restarts, or a network that drops, costs a query and not the client.

Runs against a live server, through a small relay whose connections the test cuts.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import AsyncIterator
from urllib.parse import urlsplit

import pytest
from surrealdb.errors import ConnectionUnavailableError

from sibyl_core.backends.surreal import SurrealContentClient
from sibyl_core.backends.surreal.connection import SurrealConnectError

pytestmark = pytest.mark.skipif(
    os.environ.get("SIBYL_LIVE_SURREAL_TESTS") != "1",
    reason="live SurrealDB server required (SIBYL_LIVE_SURREAL_TESTS=1)",
)

SLOW_READ = "SELECT * FROM (SLEEP 1s);"
SLOW_WRITE = "SLEEP 1s; CREATE lost_socket;"


class Relay:
    """Passes bytes to the server and back, until it is told to cut."""

    def __init__(self) -> None:
        server = urlsplit(os.environ.get("SIBYL_SURREAL_URL", "ws://127.0.0.1:8000/rpc"))
        self.target = (server.hostname or "127.0.0.1", server.port or 8000)
        self.writers: list[asyncio.StreamWriter] = []
        self.opened = 0
        self.port = 0

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._join, "127.0.0.1", self.port)
        self.port = self.server.sockets[0].getsockname()[1]

    async def _join(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.opened += 1
        back, forth = await asyncio.open_connection(*self.target)
        self.writers += [writer, forth]
        await asyncio.gather(self._pass(reader, forth), self._pass(back, writer))

    async def _pass(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError):
            while data := await reader.read(65536):
                writer.write(data)
        writer.close()

    def cut(self) -> None:
        for writer in self.writers:
            writer.transport.abort()
        self.writers.clear()

    async def stop(self) -> None:
        self.server.close()
        self.cut()


@pytest.fixture
async def relay() -> AsyncIterator[Relay]:
    relay = Relay()
    await relay.start()
    yield relay
    await relay.stop()


@pytest.fixture
async def client(relay: Relay) -> AsyncIterator[SurrealContentClient]:
    client = SurrealContentClient(
        url=f"ws://127.0.0.1:{relay.port}/rpc",
        username=os.environ.get("SIBYL_SURREAL_USERNAME", "root"),
        password=os.environ.get("SIBYL_SURREAL_PASSWORD", "root"),
        pool_size=1,
    )
    await client.execute_query("DEFINE TABLE IF NOT EXISTS lost_socket SCHEMALESS;")
    yield client
    await client.execute_query("REMOVE TABLE IF EXISTS lost_socket;")
    await client.close()


async def test_a_read_that_loses_its_socket_runs_again(
    client: SurrealContentClient, relay: Relay
) -> None:
    reading = asyncio.create_task(client.execute_query(SLOW_READ))
    await asyncio.sleep(0.2)
    relay.cut()

    await reading
    assert relay.opened == 2


async def test_a_write_that_loses_its_socket_fails_alone(
    client: SurrealContentClient, relay: Relay
) -> None:
    writing = asyncio.create_task(client.execute_query(SLOW_WRITE))
    await asyncio.sleep(0.2)
    relay.cut()

    # Nobody knows whether the server got to it, so it doesn't run again by itself.
    with pytest.raises(ConnectionUnavailableError):
        await writing
    assert await client.execute_query("CREATE lost_socket:next RETURN VALUE 1;") == [1]


async def test_a_socket_that_was_lost_while_idle_is_replaced(
    client: SurrealContentClient, relay: Relay
) -> None:
    relay.cut()
    await asyncio.sleep(0.1)

    assert await client.execute_query("RETURN 1;") == 1


async def test_a_server_that_is_away_is_named_at_once(
    client: SurrealContentClient, relay: Relay
) -> None:
    await relay.stop()
    await asyncio.sleep(0.1)

    for _ in range(2):
        with pytest.raises(SurrealConnectError, match="ConnectionUnavailableError"):
            await asyncio.wait_for(client.execute_query("RETURN 1;"), 5)
    await relay.start()
    assert await client.execute_query("RETURN 1;") == 1


async def test_a_live_query_ends_with_its_socket(
    client: SurrealContentClient, relay: Relay
) -> None:
    async def listen() -> None:
        async with client.live_table("lost_socket") as notifications:
            listening.set()
            async for _ in notifications:
                pass

    listening = asyncio.Event()
    task = asyncio.create_task(listen())
    await asyncio.wait_for(listening.wait(), 5)
    relay.cut()

    # Whoever listens starts over then, and must not wait for news that can't come.
    with pytest.raises(ConnectionUnavailableError):
        await asyncio.wait_for(task, 5)
