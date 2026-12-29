"""Cancelling an acquire twice must not leave its connection open on the server.

Consolidation does this whenever a provider refusal ends a job: the outer gather cancels
the recalls, and the inner one cancels them again while they close their connections.
"""

import asyncio

import asyncpg
import pytest

from hindsight_api.engine.db.postgresql import PostgreSQLBackend

APPLICATION_NAME = "hindsight-cancelled-close-test"


async def _slow_session_setup(connection):
    await connection.execute("SELECT pg_sleep(0.05)")


async def _acquire_once(backend):
    async with backend.acquire() as connection:
        await connection.fetch("SELECT 1")


async def _cancel_twice_during_setup(backend):
    tasks = [asyncio.create_task(_acquire_once(backend)) for _ in range(10)]
    await asyncio.sleep(0.08)
    for _ in range(2):
        for task in tasks:
            task.cancel()
        await asyncio.sleep(0.001)
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_server_holds_no_connection_the_pool_forgot(pg0_db_url):
    separator = "&" if "?" in pg0_db_url else "?"
    backend = PostgreSQLBackend()
    await backend.initialize(
        f"{pg0_db_url}{separator}application_name={APPLICATION_NAME}",
        min_size=1,
        max_size=20,
        init_callback=_slow_session_setup,
    )
    observer = await asyncpg.connect(pg0_db_url)
    try:
        for _ in range(5):
            await _cancel_twice_during_setup(backend)
        await asyncio.sleep(0.5)

        open_on_server = await observer.fetchval(
            "SELECT count(*) FROM pg_stat_activity WHERE application_name = $1", APPLICATION_NAME
        )
        assert open_on_server == backend.get_pool().get_size()
    finally:
        await observer.close()
        await backend.shutdown()
