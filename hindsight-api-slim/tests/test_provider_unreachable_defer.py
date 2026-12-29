"""A model host that is switched off or restarting makes work wait instead of failing.

HannesPC restarting for a minute used to exhaust the client's retries, after which
consolidation stamped ``consolidation_failed_at`` on facts that were never looked at.
"""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from openai import APIConnectionError, APIStatusError, APITimeoutError

from hindsight_api.engine.llm_interface import ProviderRateLimitResetError
from hindsight_api.engine.providers.openai_compatible_llm import UNREACHABLE_RETRY_DELAY, OpenAICompatibleLLM

REQUEST = httpx.Request("POST", "https://example.com/v1/chat/completions")


def _status_error(status_code: int, message: str) -> APIStatusError:
    body = {"error": {"message": message, "type": None, "param": None, "code": str(status_code)}}
    response = MagicMock()
    response.status_code = status_code
    response.text = json.dumps(body)
    response.headers = {}
    return APIStatusError(f"Error code: {status_code} - {body}", response=response, body=body)


UNREACHABLE = {
    "direct": APIConnectionError(request=REQUEST),
    "through-litellm": _status_error(
        500, "litellm.InternalServerError: InternalServerError: OpenAIException - Connection error."
    ),
}
ANSWERED_OR_SLOW = {
    "timeout": APITimeoutError(request=REQUEST),
    "broken-json": _status_error(502, "litellm.BadGatewayError: OpenAIException - model did not return valid JSON"),
    "server-error": _status_error(500, "litellm.InternalServerError: OpenAIException - out of memory"),
}


async def _call(error: Exception, method: str) -> None:
    llm = OpenAICompatibleLLM(provider="openai", model="qwen", api_key="test", base_url="https://example.com/v1")
    create = AsyncMock(side_effect=error)
    llm._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    arguments = {"messages": [{"role": "user", "content": "x"}], "scope": "consolidation", "max_retries": 2}
    if method == "call_with_tools":
        arguments["tools"] = [{"type": "function", "function": {"name": "done", "parameters": {"type": "object"}}}]
    with patch("hindsight_api.engine.providers.openai_compatible_llm.asyncio.sleep", new_callable=AsyncMock):
        try:
            await getattr(llm, method)(**arguments)
        finally:
            assert create.await_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["call", "call_with_tools"])
@pytest.mark.parametrize("error", UNREACHABLE.values(), ids=UNREACHABLE.keys())
async def test_unreachable_host_defers_after_the_retries(error, method):
    before = datetime.now(UTC)
    with pytest.raises(ProviderRateLimitResetError, match="Provider unreachable") as raised:
        await _call(error, method)
    assert timedelta(0) <= raised.value.retry_at - before - UNREACHABLE_RETRY_DELAY < timedelta(seconds=30)


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["call", "call_with_tools"])
@pytest.mark.parametrize("error", ANSWERED_OR_SLOW.values(), ids=ANSWERED_OR_SLOW.keys())
async def test_errors_the_request_may_have_caused_still_fail(error, method):
    with pytest.raises(type(error)):
        await _call(error, method)
