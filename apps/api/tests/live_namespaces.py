"""Remove the namespaces a test made on a live SurrealDB server."""

import asyncio

from surrealdb import AsyncSurreal

from sibyl_core.backends.surreal.dedicated_client import is_retryable_transaction_conflict
from sibyl_core.pytest_stores import ask

_ATTEMPTS = 5


async def drop_namespace(url: str, namespace: str, *, username: str, password: str) -> None:
    """Remove ``namespace`` over a connection of its own.

    The server can still be committing work the test left behind, such as an
    index build or an event, and then refuses the removal with a conflict it
    says can be retried. Any other failure is raised at once.
    """
    client = AsyncSurreal(url)
    try:
        await client.signin({"username": username, "password": password})
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                await ask(client, f"REMOVE NAMESPACE IF EXISTS {namespace};")
                return
            except Exception as exc:
                if attempt == _ATTEMPTS or not is_retryable_transaction_conflict(exc):
                    raise
            await asyncio.sleep(0.1 * attempt)
    finally:
        await client.close()
