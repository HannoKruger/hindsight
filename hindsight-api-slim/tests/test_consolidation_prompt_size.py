"""The consolidation prompt carries existing observations without bytes the model does not use.

Every consolidation call re-sends the related observations and their source facts, and that
payload is almost all of consolidation's input cost. Each source fact used to repeat its retain
context (the same long sentence for every fact of a document) and the list was pretty-printed.
Measured on 34 real prompts, dropping both cut input by about a quarter with the same decisions.
"""

import json

from hindsight_api.engine.consolidation.consolidator import _observations_prompt_text
from hindsight_api.engine.response_models import MemoryFact

_REPEATED_CONTEXT = "conversation between the user and the coding agent, repeated on every fact"


def _observation_with_two_sources() -> tuple[list[MemoryFact], dict[str, MemoryFact]]:
    sources = {
        source_id: MemoryFact(
            id=source_id,
            text=f"Source fact {source_id}",
            fact_type="world",
            context=_REPEATED_CONTEXT,
            occurred_start="2026-12-01T10:00:00+00:00",
        )
        for source_id in ("first", "second")
    }
    observation = MemoryFact(
        id="observation",
        text="The service runs on titan.",
        fact_type="observation",
        source_fact_ids=list(sources),
    )
    return [observation], sources


def test_source_facts_are_sent_without_their_retain_context():
    observations, sources = _observation_with_two_sources()

    prompt_text = _observations_prompt_text(observations, sources)

    assert _REPEATED_CONTEXT not in prompt_text
    sent = json.loads(prompt_text)
    assert [memory["text"] for memory in sent[0]["source_memories"]] == ["Source fact first", "Source fact second"]
    assert sent[0]["source_memories"][0]["occurred_start"] == "2026-12-01T10:00:00+00:00"


def test_observations_are_sent_without_pretty_printing():
    observations, sources = _observation_with_two_sources()

    prompt_text = _observations_prompt_text(observations, sources)

    assert "\n" not in prompt_text
    assert ", " not in prompt_text.replace("The service runs on titan.", "")


def test_no_observations_are_sent_as_an_empty_list():
    assert _observations_prompt_text([], {}) == "[]"
