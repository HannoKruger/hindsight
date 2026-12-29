"""The worker inside the API process keeps to HINDSIGHT_API_WORKER_MAX_RETRIES.

It used the poller default of 3, so three restarts failed a save for good.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from hindsight_api.api.http import create_app
from hindsight_api.config import clear_config_cache


@pytest.mark.asyncio
async def test_embedded_worker_uses_the_configured_retry_limit(monkeypatch):
    monkeypatch.setenv("HINDSIGHT_API_WORKER_ENABLED", "true")
    monkeypatch.setenv("HINDSIGHT_API_WORKER_MAX_RETRIES", "432")
    clear_config_cache()
    memory = MagicMock()
    memory._pool = None
    memory._backend.supports_worker_poller = True
    memory.tenant_extension = None
    memory.close = AsyncMock()

    with patch("hindsight_api.worker.WorkerPoller") as poller_class:
        poller_class.return_value.run = AsyncMock()
        poller_class.return_value.shutdown_graceful = AsyncMock()
        app = create_app(memory, initialize_memory=False)
        async with app.router.lifespan_context(app):
            pass
    clear_config_cache()

    assert poller_class.call_args.kwargs["max_retries"] == 432
