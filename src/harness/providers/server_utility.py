"""The llama server's utility lane: the default backend for the four utility
jobs (Gmail triage, approval prediction, chat titles, memory extraction).

A thin client for the local server on HARNESS_LOCAL_URL: POST
/v1/chat/completions with the `X-Lane: utility` header, which the server routes
to its dedicated utility slot (50k tokens per request — prompt + thinking +
answer; over that the server answers HTTP 400 "exceed context size"). Thinking
is ON at the `utility` area's level (effort.json, default low), passed already
mapped to the served model's template vocabulary — the same
`chat_template_kwargs` the main lane sends. Every call shares one reply cap
(MAX_TOKENS) that thinking and answer both spend: a think that runs past it
leaves no answer, which surfaces as a None with last_error set, never a hang.
(The thinking-off route — a zero `thinking_budget_tokens` plus a
`reasoning_budget_message`, since inkling ignores `enable_thinking: false` — was
shipped first, then traded for the model's normal path: live probe 2026-11-24,
triage 1.8 s off vs 5.1 s at low, both correct.) Output is constrained by a
JSON schema, and the instruction rides first as the system message so it
stays a cacheable prefix; the variable text — untrusted data — goes last, in
the user role only. No `id_slot` (the header
picks the slot) and no `n > 1`. The lane serves one call at a time and queues
the rest, so the read timeout is long (120 s).

Same contract as OllamaProvider/AppleFMProvider (LocalUtility in
ollama_provider.py): a None result means "unavailable or unusable" with
last_error set, never an exception across this boundary. No fallback: when the
lane is down the utilities are down (decision 2026-11-24) and each caller
degrades on its own terms.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

UTILITY_LANE_HEADER = {"X-Lane": "utility"}

# The lane queues (one call at a time): a long read bound, a short connect one
# so a server that is not there fails fast.
TIMEOUT_S = 120.0
CONNECT_TIMEOUT_S = 2.0

# One reply cap for every job: thinking + answer together (module doc).
MAX_TOKENS = 1000

# How much of the server's error body last_error keeps (enough for the
# "exceed context size" text extraction's overflow retry matches on).
_ERROR_BODY_CHARS = 300

_extraction_schema: dict | None = None


def extraction_schema() -> dict:
    """The memory-extraction JSON schema, mirroring apple_fm's
    _extraction_generable() field for field, built ONCE from
    memory.store.CATEGORIES so the category enum can never drift from the
    store's tuple (imported lazily, as apple_fm does)."""
    global _extraction_schema
    if _extraction_schema is None:
        from ..memory.store import CATEGORIES

        fact = {
            "type": "object",
            "properties": {
                "content": {"type": "string"},
                "category": {"type": "string", "enum": list(CATEGORIES)},
                "source": {"type": "string", "enum": ["user", "observed"]},
                "horizon": {"type": "string", "enum": ["days", "months", "lasting"]},
                "scope": {"type": "string", "enum": ["global", "topic"]},
                "supersedes": {"type": ["integer", "null"]},
            },
            "required": [
                "content",
                "category",
                "source",
                "horizon",
                "scope",
                "supersedes",
            ],
        }
        _extraction_schema = {
            "type": "object",
            "properties": {
                "facts": {"type": "array", "items": fact},
                "episode": {"type": ["string", "null"]},
            },
            "required": ["facts", "episode"],
        }
    return _extraction_schema


class ServerUtility:
    """Utility jobs on the llama server's utility lane. None results mean
    'unavailable or unusable' (last_error explains) — never an exception."""

    name = "server_utility"

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        reasoning_effort: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        #: The template-level effort (effort.json areas.utility, mapped by
        #: local_lane.utility_provider) — never a harness level.
        self.reasoning_effort = reasoning_effort
        self._transport = transport
        self.last_error: str | None = None

    async def _chat_json(
        self,
        instruction: str,
        text: str,
        schema: dict,
        schema_name: str,
    ) -> Any | None:
        """One schema-constrained call on the utility lane, JSON-parsed.
        Returns the parsed value, or None with last_error set. On a non-2xx
        last_error carries the status and the server's own error text."""
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": instruction},
                {"role": "user", "content": text},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "schema": schema},
            },
            "chat_template_kwargs": {
                "enable_thinking": True,
                "reasoning_effort": self.reasoning_effort,
            },
            "temperature": 0,
            "max_tokens": MAX_TOKENS,
        }
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(TIMEOUT_S, connect=CONNECT_TIMEOUT_S),
                transport=self._transport,
            ) as client:
                resp = await client.post(
                    f"{self.base_url}/v1/chat/completions",
                    json=body,
                    headers=UTILITY_LANE_HEADER,
                )
            if resp.status_code >= 400:
                self.last_error = (
                    f"HTTP {resp.status_code}: {resp.text[:_ERROR_BODY_CHARS]}"
                )
                return None
            content = resp.json()["choices"][0]["message"]["content"]
            data = json.loads(content)
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as e:
            self.last_error = f"{type(e).__name__}: {e}"
            return None
        self.last_error = None
        return data

    async def classify(
        self, text: str, labels: list[str], instruction: str
    ) -> str | None:
        """One label from `labels` (enum-constrained), or None."""
        schema = {
            "type": "object",
            "properties": {"label": {"type": "string", "enum": labels}},
            "required": ["label"],
        }
        data = await self._chat_json(
            instruction, text, schema, "classification"
        )
        if data is None:
            return None
        label = data.get("label") if isinstance(data, dict) else None
        if label not in labels:
            self.last_error = f"model returned unknown label {label!r}"
            return None
        return label

    async def title(
        self, text: str, instruction: str, max_chars: int = 60
    ) -> str | None:
        """A clean one-line title for `text`, or None."""
        schema = {
            "type": "object",
            "properties": {"title": {"type": "string"}},
            "required": ["title"],
        }
        data = await self._chat_json(
            instruction, text, schema, "chat_title"
        )
        if data is None:
            return None
        raw = data.get("title") if isinstance(data, dict) else None
        # Collapse whitespace/newlines and bound length — the schema only
        # guarantees a string, not a single clean line.
        title = " ".join(raw.split())[:max_chars].strip() if isinstance(raw, str) else ""
        if not title:
            self.last_error = f"model returned unusable title {raw!r}"
            return None
        return title

    async def extract(self, instruction: str, text: str) -> dict | None:
        """Schema-constrained memory extraction (MemoryExtractor's guided
        lane): the same {"facts": [...], "episode": str|None} shape
        AppleFMProvider.extract returns, or None with last_error set. The
        extractor's store gates still check every field."""
        data = await self._chat_json(
            instruction, text, extraction_schema(), "memory_extraction"
        )
        if data is None:
            return None
        if not isinstance(data, dict):
            self.last_error = f"model returned a non-object extraction {data!r:.120}"
            return None
        facts = []
        for f in data.get("facts") or []:
            if not isinstance(f, dict):
                continue
            supersedes = f.get("supersedes")
            facts.append(
                {
                    "content": str(f.get("content") or "").strip(),
                    "category": f.get("category"),
                    "source": f.get("source"),
                    "horizon": f.get("horizon"),
                    "scope": f.get("scope"),
                    "supersedes": (
                        supersedes
                        if isinstance(supersedes, int) and not isinstance(supersedes, bool)
                        else None
                    ),
                }
            )
        episode = data.get("episode")
        episode = episode.strip() if isinstance(episode, str) else ""
        return {"facts": facts, "episode": episode or None}
