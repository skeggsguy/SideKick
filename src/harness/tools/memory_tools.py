"""Memory tools: the agent reads and writes its own long-term memory.

remember/forget mutate the local memory store (MUTATING_LOCAL — one "always"
approval makes them frictionless); recall is read-only. Automatic extraction
also runs after every turn, so remember is for facts the user explicitly asks
to keep or that matter mid-conversation.
"""

from __future__ import annotations

from typing import Any

from ..core.policy import ActionClass
from ..memory.retrieval import (
    ALWAYS_ON_CHAR_BUDGET,
    ALWAYS_ON_MAX_FACTS,
    select_always_on,
)
from ..memory.store import CATEGORIES, MemoryStore
from .base import Tool

_ALWAYS_ON_CATS = ("profile", "preference")


class RememberTool(Tool):
    name = "remember"
    description = (
        "Save a durable fact about the user to long-term memory (it will be "
        "recalled in future sessions). Write it third-person, self-contained, "
        "and concise (1–2 short sentences, ideally under ~220 chars — never a "
        "multi-paragraph dump), e.g. 'Tom prefers briefings before 7:30am.' "
        "Use profile/preference ONLY for global identity or assistant-behavior "
        "rules that apply to every chat; topic-specific rules go in procedure "
        "or project."
    )
    input_schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "content": {"type": "string", "description": "The fact to remember."},
            "category": {
                "type": "string",
                "enum": list(CATEGORIES),
                "description": "What kind of fact this is.",
            },
            "core": {
                "type": "boolean",
                "description": (
                    "Optional: set true ONLY for verified core profile/preference "
                    "facts that belong in every session's system prompt "
                    "(confidence 1.0, protected from eviction)."
                ),
            },
        },
        "required": ["content", "category"],
    }
    classification = ActionClass.MUTATING_LOCAL

    def __init__(self, store: MemoryStore) -> None:
        self.store = store

    async def run(self, args: dict[str, Any]) -> str:
        category = args["category"]
        confidence = 1.0 if (args.get("core") and category in _ALWAYS_ON_CATS) else 0.8
        fact_id, created = await self.store.add_fact(
            args["content"], category, confidence=confidence
        )
        if created:
            return f"Remembered (fact {fact_id})."
        return f"Already known — refreshed existing fact {fact_id}."


class RecallTool(Tool):
    name = "recall"
    description = (
        "Search long-term memory: facts about the user, their contacts, projects "
        "and preferences, and ops lessons (how a past task was best done — which "
        "site or tool worked, what failed). Call it before drafting to a person, "
        "before a multi-step task you've likely done before, and for broad "
        "questions about the user — the auto-injected <memory> block is only a "
        "small slice, so search several angles. Omit query to list ALL facts "
        "(100 per page via offset)."
    )
    input_schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "What to look for; omit to list everything.",
            },
            "offset": {"type": "integer", "minimum": 0},
        },
        "required": [],
    }
    classification = ActionClass.READ_ONLY

    # Cap for the no-query listing — keeps the tool_result bounded.
    LIST_ALL_CAP = 100

    def __init__(self, store: MemoryStore) -> None:
        self.store = store

    async def run(self, args: dict[str, Any]) -> str:
        query = args.get("query", "").strip()
        footer = ""
        if query:
            facts = await self.store.search(query, mark_recalled=True)
        else:
            # Listing everything is browsing, not recall — never stamps
            # last_recalled_at, or the weekly hygiene sweep would erase the
            # never-recalled signal it exists to read.
            offset = max(0, int(args.get("offset", 0)))
            all_facts = await self.store.list_facts()
            total = len(all_facts)
            facts = all_facts[offset : offset + self.LIST_ALL_CAP]
            if total and not facts:
                return f"No facts at offset {offset} — only {total} active facts."
            end = offset + len(facts)
            notes: list[str] = []
            if offset == 0:
                kept, overflow = await select_always_on(self.store)
                if overflow > 0:
                    used = sum(len(f.content) for f in kept)
                    notes.append(
                        f"WARNING: always-on profile/preference overflow — "
                        f"{len(kept)} facts fit ({used}/{ALWAYS_ON_CHAR_BUDGET} chars, "
                        f"cap {ALWAYS_ON_MAX_FACTS} facts), {overflow} fact(s) are "
                        "SILENTLY dropped from <user_profile>"
                    )
            if end < total:
                notes.append(
                    f"showing {offset + 1}–{end} of {total} active facts — "
                    f"call recall again with offset={end} to continue"
                )
            if notes:
                footer = "\n" + "\n".join(notes)
        if not facts:
            return "No matching facts in memory."
        return "\n".join(
            f"[{f.id}] ({f.category}, conf {f.confidence:.2f}, saved "
            f"{f.updated_at[:10]}, last recalled "
            f"{f.last_recalled_at[:10] if f.last_recalled_at else 'never'}) "
            f"{f.content}"
            for f in facts
        ) + footer


class ForgetTool(Tool):
    name = "forget"
    description = (
        "Deactivate one or more facts in long-term memory by id (from recall). "
        "Use when the user corrects something, asks you to forget it, or when "
        "pruning during a memory review. Pass ALL ids to remove in a single "
        "call so they're approved together as one batch."
    )
    input_schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "fact_ids": {
                "type": "array",
                "items": {"type": "integer"},
                "minItems": 1,
                "description": "Ids of the facts to forget (from recall).",
            },
        },
        "required": ["fact_ids"],
    }
    classification = ActionClass.MUTATING_LOCAL

    def __init__(self, store: MemoryStore) -> None:
        self.store = store

    async def run(self, args: dict[str, Any]) -> str:
        ids = [int(i) for i in args["fact_ids"]]
        forgotten, missing = await self.store.forget_many(ids)
        if not forgotten:
            return f"Error: no active facts among ids {missing}."
        parts = [f"Forgot {len(forgotten)} fact(s): {forgotten}."]
        if missing:
            parts.append(f"{len(missing)} already inactive/unknown: {missing}.")
        return " ".join(parts)


def memory_tools(store: MemoryStore) -> list[Tool]:
    return [RememberTool(store), RecallTool(store), ForgetTool(store)]
