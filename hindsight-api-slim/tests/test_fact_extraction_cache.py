"""A deferred retain must not pay again for the chunks it already extracted.

A retain commits all of its chunks or none. Before the chunk cache, a spending-limit
deferral on one chunk discarded every chunk that had succeeded, and the retry paid for
all of them again. On a bank stuck behind a LiteLLM budget window that repeated every
hour and was about 90% of retain spend.
"""

import dataclasses
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from hindsight_api.engine.llm_interface import ProviderRateLimitResetError
from hindsight_api.engine.llm_wrapper import LLMProvider
from hindsight_api.engine.response_models import TokenUsage
from hindsight_api.engine.retain.extraction_cache import ChunkExtractionCache, chunk_extraction_cache
from hindsight_api.engine.retain.fact_extraction import (
    _extract_facts_from_chunk,
    chunk_text,
    extract_facts_from_text,
)

_SCHEMA = MagicMock(name="response_schema")
_EVENT_DATE = datetime(2026, 12, 1, tzinfo=timezone.utc)
_SENTENCES = [
    "Alpha decided to keep the cheap model for extraction.",
    "Beta moved the page refresh to a manual trigger.",
    "Gamma set a hard monthly cap on the memory key.",
]


@pytest.fixture(autouse=True)
def _bound_bank():
    from hindsight_api.engine.memory_engine import _current_bank_id

    token = _current_bank_id.set("test-bank")
    yield
    _current_bank_id.reset(token)


@pytest.fixture(autouse=True)
def _patch_prompt_builder():
    with patch(
        "hindsight_api.engine.retain.fact_extraction._build_extraction_prompt_and_schema",
        return_value=("system prompt", _SCHEMA),
    ):
        yield


def _config(**overrides):
    from hindsight_api.config import _get_raw_config

    defaults = dict(
        retain_llm_max_retries=0,
        llm_max_retries=0,
        retain_llm_initial_backoff=None,
        llm_initial_backoff=0.0,
        retain_llm_max_backoff=None,
        llm_max_backoff=0.0,
        retain_max_completion_tokens=8192,
        retain_extraction_mode="concise",
        retain_extract_causal_links=False,
        retain_mission=None,
        llm_temperature_retain=0.1,
        llm_strict_schema_retain=False,
        retain_chunk_size=60,
    )
    return dataclasses.replace(_get_raw_config(), **{**defaults, **overrides})


def _fact_response(user_message: str) -> dict:
    sentence = next(s for s in _SENTENCES if s.split()[0] in user_message)
    return {"facts": [{"what": sentence, "fact_type": "world", "fact_kind": "conversation"}]}


def _llm(*, refuse_on_first_call_for: str | None = None) -> MagicMock:
    """A provider that answers every chunk, optionally refusing one chunk once."""
    llm = MagicMock(spec=LLMProvider)
    llm.provider = "mock"
    refused: set[str] = set()

    async def call(**kwargs):
        user_message = kwargs["messages"][1]["content"]
        if (
            refuse_on_first_call_for is not None
            and refuse_on_first_call_for in user_message
            and refuse_on_first_call_for not in refused
        ):
            refused.add(refuse_on_first_call_for)
            raise ProviderRateLimitResetError(
                retry_at=datetime.now(timezone.utc) + timedelta(hours=1),
                message="Spending limit reached: budget_exceeded",
            )
        return _fact_response(user_message), TokenUsage(input_tokens=100, output_tokens=10, total_tokens=110)

    llm.call = AsyncMock(side_effect=call)
    return llm


async def _extract_chunk(llm, config, *, chunk: str = _SENTENCES[0], chunk_index: int = 0, total_chunks: int = 1):
    return await _extract_facts_from_chunk(
        chunk=chunk,
        chunk_index=chunk_index,
        total_chunks=total_chunks,
        event_date=_EVENT_DATE,
        context="session",
        llm_config=llm,
        config=config,
        agent_name="agent",
    )


@pytest.mark.asyncio
async def test_repeated_chunk_reuses_the_paid_extraction():
    llm = _llm()
    config = _config()

    first_facts, first_usage = await _extract_chunk(llm, config)
    second_facts, second_usage = await _extract_chunk(llm, config)

    assert llm.call.call_count == 1
    assert [fact.fact for fact in second_facts] == [fact.fact for fact in first_facts]
    assert first_usage.input_tokens == 100
    assert second_usage.input_tokens == 0


@pytest.mark.asyncio
async def test_renumbered_chunk_still_reuses_the_extraction():
    llm = _llm()
    config = _config()

    await _extract_chunk(llm, config, chunk_index=0, total_chunks=3)
    await _extract_chunk(llm, config, chunk_index=4, total_chunks=9)

    assert llm.call.call_count == 1


@pytest.mark.asyncio
async def test_a_different_mission_is_extracted_again():
    llm = _llm()

    await _extract_chunk(llm, _config(retain_mission="Keep decisions only."))
    await _extract_chunk(llm, _config(retain_mission="Keep everything."))

    assert llm.call.call_count == 2


@pytest.mark.asyncio
async def test_another_bank_never_receives_a_cached_extraction():
    from hindsight_api.engine.memory_engine import _current_bank_id

    llm = _llm()
    config = _config()

    first_bank = _current_bank_id.set("bank-a")
    try:
        await _extract_chunk(llm, config)
    finally:
        _current_bank_id.reset(first_bank)
    second_bank = _current_bank_id.set("bank-b")
    try:
        await _extract_chunk(llm, config)
    finally:
        _current_bank_id.reset(second_bank)

    assert llm.call.call_count == 2


@pytest.mark.asyncio
async def test_without_a_bound_bank_nothing_is_cached():
    from hindsight_api.engine.memory_engine import _current_bank_id

    llm = _llm()
    config = _config()

    unbound = _current_bank_id.set(None)
    try:
        await _extract_chunk(llm, config)
        await _extract_chunk(llm, config)
    finally:
        _current_bank_id.reset(unbound)

    assert llm.call.call_count == 2
    assert len(chunk_extraction_cache) == 0


@pytest.mark.asyncio
async def test_a_different_extraction_mode_is_extracted_again():
    llm = _llm()

    await _extract_chunk(llm, _config(retain_extraction_mode="concise"))
    await _extract_chunk(llm, _config(retain_extraction_mode="verbose"))

    assert llm.call.call_count == 2


@pytest.mark.asyncio
async def test_a_refused_chunk_is_not_cached():
    llm = _llm(refuse_on_first_call_for="Alpha")
    config = _config()

    with pytest.raises(ProviderRateLimitResetError):
        await _extract_chunk(llm, config)
    facts, _ = await _extract_chunk(llm, config)

    assert llm.call.call_count == 2
    assert len(facts) == 1


@pytest.mark.asyncio
async def test_deferred_retain_pays_only_for_the_chunk_that_was_refused():
    text = " ".join(_SENTENCES)
    config = _config()
    assert len(chunk_text(text, max_chars=config.retain_chunk_size)) == 3
    llm = _llm(refuse_on_first_call_for="Beta")

    with pytest.raises(ProviderRateLimitResetError):
        await extract_facts_from_text(text, _EVENT_DATE, llm, "agent", config, context="session")
    calls_before_retry = llm.call.call_count
    facts, _, _ = await extract_facts_from_text(text, _EVENT_DATE, llm, "agent", config, context="session")

    assert calls_before_retry == 3
    assert llm.call.call_count - calls_before_retry == 1
    assert len(facts) == 3


def test_cache_evicts_the_least_recently_used_chunk():
    cache = ChunkExtractionCache(max_entries=2)
    fact = MagicMock()
    fact.model_copy.return_value = fact

    cache.put("a", [fact])
    cache.put("b", [fact])
    cache.get("a")
    cache.put("c", [fact])

    assert cache.get("b") is None
    assert cache.get("a") is not None
    assert cache.get("c") is not None


def test_shared_cache_starts_empty_for_each_test():
    assert len(chunk_extraction_cache) == 0
