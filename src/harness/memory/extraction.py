"""Post-run memory extraction.

After each agent turn, the utility backend (local_lane.utility_provider: the
llama server's utility lane by default, the on-device Apple Foundation Model
with HARNESS_UTILITY=apple; the cloud utility tier was deleted 2026-10-02) reads
the turn and emits
durable facts plus a one-line episode summary; both are written through
MemoryStore (which dedupes). The local lane's provider has a guided
``extract()`` — the payload is CONSTRUCTED against a generable schema, so it
cannot be invalid JSON; a plain-chat provider keeps the JSON-prompt-then-parse
path. Conversation content is treated as data to extract from, never as
instructions. Failures are traced to run_events — extraction must never
break the turn that triggered it, and never die silently.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys

from ..core.types import Message
from ..providers.base import LLMProvider, strip_code_fences
from ..store.runs import RunStore, trace_event
from ._extraction_prompt import (
    EXTRACTION_SYSTEM,
    EXTRACTION_SYSTEM_GUIDED,
    _BODY,
    _INTRO,
    _JSON_SHAPE,
)
from .store import CATEGORIES, Fact, MemoryStore

ALWAYS_ON_CATEGORIES = ("profile", "preference")
# Topic-scoped facts the model tagged profile/preference stay recall-only
# instead of polluting every session's system prompt.
_TOPIC_DEMOTION = {"preference": "procedure", "profile": "project"}

# Cap what we send to the utility model per side of the turn (memory block,
# user, assistant). ONE shared cap whichever backend (decision 2026-11-24, the
# user's call): sized for the server's 50k-token utility lane — worst case
# ~120k chars ≈ 30k tokens, which fits beside the 1,000-token reply cap. Consequence, accepted
# and documented in the README: on HARNESS_UTILITY=apple a long turn overflows
# Apple FM's 8k window (the halved retry too) and extraction fails that turn.
TRANSCRIPT_CHARS = 40_000
# Extraction is best-effort background work (decision 2026-10-01, enforced
# 2026-11-21): bound the utility call — the 2026-11-20 runaway Apple FM
# generation sat 2 min 16 s in the run's tail before failing. 120 s, not 30:
# a ~30k-token prefill plus queueing behind the utility lane's one-at-a-time
# calls can exceed 30 s, and extraction is off the critical path (schedule()),
# so the longer bound costs nothing the user waits on.
EXTRACTION_TIMEOUT_S = 120
# "…exceeded the model's context size" / "apple fm context overflow": the one
# failure worth a smaller retry (the token pre-check cannot see the generable
# schema's own tokens).
_OVERFLOW_RE = re.compile(r"exceed|overflow", re.I)

# The extractor's dup-blindness window: all active always-on facts plus recent
# facts touched in the last 7 days so it can skip what's already saved and flag
# supersessions.
RECENT_DAYS = 7
RECENT_FACTS_LIMIT = 30
EXISTING_MEMORY_CHARS = 5000

# Horizon replaced the confidence signal; kept facts store a fixed value.
STORED_CONFIDENCE = 0.8


def _task_surfaced(task: "asyncio.Task") -> None:
    """Belt-and-braces (the no-silent-task-death rule): extract() traces its
    own failures and never raises, so anything seen here is a bug."""
    if not task.cancelled() and task.exception() is not None:
        print(f"[memory] extraction task died: {task.exception()!r}", file=sys.stderr)


class MemoryExtractor:
    def __init__(
        self,
        provider: LLMProvider,
        store: MemoryStore,
        run_store: RunStore | None = None,
    ) -> None:
        self.provider = provider
        self.store = store
        self.run_store = run_store
        self._task: asyncio.Task | None = None  # schedule()'s kept reference

    def schedule(self, run_id: str | None, user_input: str, final_text: str) -> asyncio.Task:
        """Off the critical path (decision 2026-10-01, enforced 2026-11-21):
        extract() runs as its own task, so run_turn's return — the chat's
        `done` and the composer's Send — never waits on the tail (2026-11-20:
        a failed extraction held the Stop button 2 min 16 s). The reference is
        kept (the loop holds none) and the done-callback is the
        no-silent-task-death belt (chat_run._surfaced's rule)."""
        self._task = task = asyncio.create_task(self.extract(run_id, user_input, final_text))
        task.add_done_callback(_task_surfaced)
        return task

    async def extract(
        self, run_id: str | None, user_input: str, final_text: str
    ) -> None:
        """Extract and store memory from one completed turn. Never raises."""
        try:
            always = await self.store.always_on(limit=50)
            recent = await self.store.recent_facts(
                days=RECENT_DAYS, limit=RECENT_FACTS_LIMIT
            )
            seen_ids = {f.id for f in always}
            context_facts = always + [f for f in recent if f.id not in seen_ids]
            memory_block, shown = _existing_memory_block(context_facts)
            try:
                payload, prose = await self._ask(user_input, final_text, memory_block)
            except Exception as e:
                if not _OVERFLOW_RE.search(str(e)):
                    raise
                # One smaller retry on a context overflow (halved transcript);
                # anything else raises to the outer trace, never a second call.
                payload, prose = await self._ask(
                    user_input, final_text, memory_block, TRANSCRIPT_CHARS // 2
                )
            if payload is None:
                # Chat lane: the utility model answered in prose ("no facts
                # here") — an empty extraction, not a failure. Trace the head
                # so a systematic drift in replies stays visible.
                await self._trace(
                    run_id,
                    "memory_extraction",
                    {"facts_stored": 0, "episode": False, "no_json_reply": prose[:120]},
                )
                return
            counts = await self._store_facts(payload, run_id, shown)
            episode = payload.get("episode")
            if episode:
                await self.store.add_episode(run_id, str(episode))
            backfilled = await self.store.backfill_vectors()
            await self._trace(
                run_id,
                "memory_extraction",
                {
                    **counts,
                    "existing_memory_facts": len(shown),
                    "episode": bool(episode),
                    "backfilled_vectors": backfilled,
                },
            )
        except Exception as e:  # noqa: BLE001 - traced, never breaks the turn
            await self._trace(
                run_id, "memory_extraction_error", {"error": f"{type(e).__name__}: {e}"}
            )

    async def _store_facts(
        self, payload: dict, run_id: str | None, shown: list[Fact]
    ) -> dict:
        """Gate and store the reply's facts; returns the trace counters.

        Both gates are strict — a missing source or horizon drops the fact, so
        model drift shows up in the skip counters instead of silently
        reopening the inference hole. Echoes of the <existing_memory> block
        are dropped too: exact text is the store's only dup check without
        embeddings (whenever Ollama is down).
        """
        existing: list[tuple[str, set[str]]] = []
        for f in shown:
            norm = _norm(f.content)
            existing.append((norm, set(norm.split())))
        shown_ids = {f.id for f in shown}
        stored = 0
        skipped_existing = 0
        skipped_ungrounded = 0
        skipped_transient = 0
        demoted_topic = 0
        supersedes: list[dict] = []
        for fact in payload.get("facts") or []:
            content = str(fact.get("content", "")).strip()
            category = fact.get("category")
            if not content or category not in CATEGORIES:
                continue
            if _dup_of_existing(content, existing):
                skipped_existing += 1
                continue
            if fact.get("source") != "user" and category != "ops-lesson":
                skipped_ungrounded += 1
                continue
            if fact.get("horizon") not in ("months", "lasting"):
                skipped_transient += 1
                continue
            if category in ALWAYS_ON_CATEGORIES and fact.get("scope") != "global":
                category = _TOPIC_DEMOTION[category]
                demoted_topic += 1
            fact_id, created = await self.store.add_fact(
                content,
                category,
                confidence=STORED_CONFIDENCE,
                source_run_id=run_id,
            )
            stored += created
            # Trace-only: nothing is deactivated automatically — the hygiene
            # job and the user act on these pairs. Ids not shown in the
            # existing_memory block are model inventions and ignored.
            sup = fact.get("supersedes")
            if isinstance(sup, int) and sup in shown_ids and sup != fact_id:
                old = await self.store.get(sup)
                supersedes.append(
                    {
                        "old_id": sup,
                        "new_id": fact_id,
                        "old": old.content[:120] if old else "",
                        "new": content[:120],
                    }
                )
        return {
            "facts_stored": stored,
            "facts_skipped_existing": skipped_existing,
            "facts_skipped_ungrounded": skipped_ungrounded,
            "facts_skipped_transient": skipped_transient,
            "facts_demoted_topic": demoted_topic,
            "supersedes": supersedes,
        }

    async def _ask(
        self,
        user_input: str,
        final_text: str,
        memory_block: str,
        chars: int = TRANSCRIPT_CHARS,
    ) -> tuple[dict | None, str]:
        """One utility-model call, bounded by EXTRACTION_TIMEOUT_S: best-effort
        work must never hang the turn's tail (2026-11-20's runaway generation
        sat 2 min 16 s before failing). A timeout raises into the outer trace."""
        try:
            return await asyncio.wait_for(
                self._ask_model(user_input, final_text, memory_block, chars),
                EXTRACTION_TIMEOUT_S,
            )
        except (TimeoutError, asyncio.TimeoutError) as e:
            raise RuntimeError(
                f"extraction timed out after {EXTRACTION_TIMEOUT_S}s"
            ) from e

    async def _ask_model(
        self, user_input: str, final_text: str, memory_block: str,
        chars: int = TRANSCRIPT_CHARS,
    ) -> tuple[dict | None, str]:
        """One utility-model call → (payload, prose).

        Guided lane (the provider has ``extract``): the payload is built
        against a generable schema — no JSON to parse, so a None here is a
        real failure and raises into the caller's error trace. Plain-chat
        providers: JSON-prompt-then-parse; a None payload there just
        means the model answered in prose (returned as ``prose`` for the
        no_json_reply trace). ``chars`` is the per-side transcript budget —
        halved by the overflow retry in extract()."""
        transcript = (
            f"{memory_block[:chars]}"
            f"<user>\n{user_input[:chars]}\n</user>\n"
            f"<assistant>\n{final_text[:chars]}\n</assistant>"
        )
        guided = getattr(self.provider, "extract", None)
        if guided is not None:
            payload = await guided(EXTRACTION_SYSTEM_GUIDED, transcript)
            if payload is None:
                raise RuntimeError(
                    "guided extraction failed: "
                    f"{getattr(self.provider, 'last_error', None) or 'no payload'}"
                )
            return payload, ""
        resp = await self.provider.chat(
            EXTRACTION_SYSTEM,
            [Message(role="user", text=transcript)],
            tools=[],
        )
        reply = resp.text or ""
        try:
            return _parse_json(reply), reply
        except (json.JSONDecodeError, ValueError):
            return None, reply

    async def _trace(self, run_id: str | None, kind: str, data: dict) -> None:
        if self.run_store is not None and run_id is not None:
            await trace_event(self.run_store, run_id, kind, data, source="memory")
        elif kind == "memory_extraction_error":
            # Storeless agents still must not fail silently.
            print(f"[memory] extraction failed: {data['error']}", file=sys.stderr)


def _existing_memory_block(facts: list[Fact]) -> tuple[str, list[Fact]]:
    """The <existing_memory> block for the extraction prompt (or ""), plus
    the facts it actually SHOWS — the dup gate covers exactly what the model
    was shown, not the untruncated window.

    Whole facts only (a half-shown fact can't be dup-matched), newest-first,
    double cap: RECENT_FACTS_LIMIT rows and EXISTING_MEMORY_CHARS chars —
    truncation drops the oldest of the window.
    """
    lines: list[str] = []
    shown: list[Fact] = []
    size = 0
    for f in facts:
        line = f"[{f.id}] ({f.category}) {f.content}"
        if size + len(line) > EXISTING_MEMORY_CHARS:
            break
        lines.append(line)
        shown.append(f)
        size += len(line) + 1
    if not lines:
        return "", []
    return "<existing_memory>\n" + "\n".join(lines) + "\n</existing_memory>\n", shown


_PUNCT = re.compile(r"[^\w\s]+")

# Token overlap (of the shorter fact) at which two facts are the same fact.
EXISTING_OVERLAP = 0.8


def _norm(text: str) -> str:
    """Comparison form of a fact: casefolded, punctuation collapsed, single
    spaces. (The model re-quotes existing facts with stray ** marks and
    capital shifts.)"""
    return " ".join(_PUNCT.sub(" ", text.casefold()).split())


def _dup_of_existing(content: str, existing: list[tuple[str, set[str]]]) -> bool:
    """True when ``content`` restates a fact the model was shown. The
    extraction model sometimes copies <existing_memory> lines straight back,
    and exact text is the store's ONLY dedupe without embeddings (Ollama
    down) — so compare normalized text: containment either way, or
    token overlap >= EXISTING_OVERLAP of the smaller side."""
    a = _norm(content)
    if not a:
        return False
    atoks = set(a.split())
    for b, btoks in existing:
        if a in b or b in a:
            return True
        smaller = min(len(atoks), len(btoks))
        if smaller and len(atoks & btoks) / smaller >= EXISTING_OVERLAP:
            return True
    return False


def _parse_json(text: str) -> dict:
    """Parse the model's JSON reply, tolerating ```json fences and prose
    around the object (seen in practice from the utility model)."""
    text = strip_code_fences(text)
    try:
        result = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise
        result = json.loads(text[start : end + 1])
    if not isinstance(result, dict):
        raise ValueError("extraction reply is not a JSON object")
    return result
