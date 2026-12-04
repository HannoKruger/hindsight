"""Keeps paid chunk extractions so a deferred retain does not pay for them again.

A retain commits all of its chunks or none of them. When one chunk hits a spending
limit, the retain is deferred and every chunk that already succeeded is discarded, so
the next attempt pays for those chunks a second time. On a live bank stuck behind a
LiteLLM budget window this repeated forever: on 2026-12-03 about 90% of retain spend
was extraction that a later deferral threw away.

The cache lives in the worker process. A restart empties it, which costs at most one
more extraction per chunk.
"""

import hashlib
import json
from collections import OrderedDict
from datetime import datetime
from typing import Any

DEFAULT_MAX_CACHED_CHUNKS = 4096


def _schema_fingerprint(response_schema: Any) -> str:
    model_json_schema = getattr(response_schema, "model_json_schema", None)
    if callable(model_json_schema):
        try:
            return json.dumps(model_json_schema(), sort_keys=True, default=str)
        except Exception:
            pass
    return repr(response_schema)


def chunk_extraction_key(
    *,
    schema: str | None,
    bank_id: str | None,
    llm_config: Any,
    system_prompt: str,
    response_schema: Any,
    chunk: str,
    event_date: datetime | None,
    context: str,
    metadata: dict[str, str] | None,
    agent_name: str | None,
    mission_preamble: str,
    temperature: float | None,
    strict_schema: bool | None,
    max_completion_tokens: int | None,
    parsing_settings: dict[str, Any],
) -> str:
    """Identify one extraction by everything that decides what the model is asked.

    The chunk's position ("Chunk: 3/10") is left out on purpose. A deferred retain
    is often re-claimed with a different set of folded peers, which renumbers its
    chunks without changing their text, and the position does not change which facts
    a chunk holds.

    The tenant schema and bank are part of the key so one bank never receives
    another's extraction, and response timing cannot reveal what another bank saved.
    """
    identity = {
        "schema": schema,
        "bank_id": bank_id,
        "provider": getattr(llm_config, "provider", None),
        "model": getattr(llm_config, "model", None),
        "base_url": getattr(llm_config, "base_url", None),
        "system_prompt": system_prompt,
        "response_schema": _schema_fingerprint(response_schema),
        "chunk": chunk,
        "event_date": event_date.isoformat() if isinstance(event_date, datetime) else event_date,
        "context": context,
        "metadata": metadata,
        "agent_name": agent_name,
        "mission_preamble": mission_preamble,
        "temperature": temperature,
        "strict_schema": strict_schema,
        "max_completion_tokens": max_completion_tokens,
        "parsing_settings": parsing_settings,
    }
    encoded = json.dumps(identity, sort_keys=True, default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


class ChunkExtractionCache:
    """Least-recently-used store of extracted facts per chunk."""

    def __init__(self, max_entries: int = DEFAULT_MAX_CACHED_CHUNKS) -> None:
        self._max_entries = max_entries
        self._entries: OrderedDict[str, list[Any]] = OrderedDict()

    def get(self, key: str) -> list[Any] | None:
        facts = self._entries.get(key)
        if facts is None:
            return None
        self._entries.move_to_end(key)
        return [fact.model_copy(deep=True) for fact in facts]

    def put(self, key: str, facts: list[Any]) -> None:
        self._entries[key] = [fact.model_copy(deep=True) for fact in facts]
        self._entries.move_to_end(key)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

    def clear(self) -> None:
        self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)


chunk_extraction_cache = ChunkExtractionCache()
