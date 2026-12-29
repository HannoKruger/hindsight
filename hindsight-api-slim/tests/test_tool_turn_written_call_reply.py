"""A tool turn answered with Qwen's written-out call is read as the reply.

Qwen4 on Strata answers a tool turn with ``<tool_call><function=...>`` text. In JSON mode Strata
rejects that reply with a 502, so every forced reflect step failed.
"""

import types
from unittest.mock import AsyncMock

import pytest
from pydantic import BaseModel

from hindsight_api.engine.llm_interface import LLM_TOOL_CHOICE_REQUIRED, LLMToolChoice
from hindsight_api.engine.llm_wrapper import LLMProvider
from hindsight_api.engine.providers.tools_via_schema import response_schema, schema_format, written_call_reply

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "recall",
            "description": "Search memories",
            "parameters": {
                "type": "object",
                "properties": {
                    "reason": {"type": "string"},
                    "query": {"type": "string"},
                    "max_tokens": {"type": "integer"},
                },
                "required": ["reason", "query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "done",
            "description": "Answer",
            "parameters": {
                "type": "object",
                "properties": {
                    "answer": {"type": "string"},
                    "memory_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["answer"],
            },
        },
    },
]
WRITTEN_SEARCH = """<tool_call>
<function=recall>
<parameter=reason>
First step
</parameter>
<parameter=query>
2026
</parameter>
<parameter=max_tokens>
512
</parameter>
</function>
</tool_call>"""
WRITTEN_ANSWER = """<tool_call>
<function=done>
<parameter=answer>
# Photos

They moved for **space**.
</parameter>
<parameter=memory_ids>
["a1", "b2"]
</parameter>
</function>
</tool_call>"""


class _Facts(BaseModel):
    facts: list[str]


async def _turn(reply: str, tool_choice: LLMToolChoice) -> tuple[types.SimpleNamespace, AsyncMock]:
    llm = LLMProvider(provider="openai", api_key="test", base_url="https://example.com/v1", model="qwen")
    message = types.SimpleNamespace(content=reply, tool_calls=None, refusal=None)
    create = AsyncMock(
        return_value=types.SimpleNamespace(
            choices=[types.SimpleNamespace(finish_reason="stop", message=message)],
            usage=types.SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            model="qwen",
        )
    )
    llm._provider_impl._client = types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create))
    )
    result = await llm.call_with_tools(
        messages=[{"role": "user", "content": "Why?"}],
        tools=TOOLS,
        tool_choice=tool_choice,
        max_retries=0,
        strict_schema=False,
    )
    return result, create


@pytest.mark.asyncio
async def test_written_search_is_read_with_its_declared_types() -> None:
    result, _ = await _turn(WRITTEN_SEARCH, LLMToolChoice.named("recall"))
    assert [(call.name, call.arguments) for call in result.tool_calls] == [
        ("recall", {"reason": "First step", "query": "2026", "max_tokens": 512})
    ]


@pytest.mark.asyncio
async def test_written_answer_keeps_its_lines_on_a_free_turn() -> None:
    result, _ = await _turn(WRITTEN_ANSWER, LLM_TOOL_CHOICE_REQUIRED)
    assert [(call.name, call.arguments) for call in result.tool_calls] == [
        ("done", {"answer": "# Photos\n\nThey moved for **space**.", "memory_ids": ["a1", "b2"]})
    ]


@pytest.mark.asyncio
async def test_soft_tool_turn_does_not_ask_the_engine_for_json_mode() -> None:
    _, create = await _turn(WRITTEN_SEARCH, LLMToolChoice.named("recall"))
    assert "response_format" not in create.await_args.kwargs


def test_only_a_tool_turn_that_opens_with_a_call_is_read() -> None:
    tool_turn = schema_format(response_schema(TOOLS, LLMToolChoice.named("recall")))
    assert written_call_reply(_Facts, WRITTEN_SEARCH) is None
    assert written_call_reply(tool_turn, '{"reason": "uses <function=recall></function>", "query": "x"}') is None
    assert written_call_reply(tool_turn, "") is None
