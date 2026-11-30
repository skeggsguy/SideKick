"""Local-lane model status: poll llama.cpp's /slots during a chat turn.

The main model is a local llama.cpp server shared with other clients
(opencode among them). It may run one slot (-np 1) or several (the Inkling
server runs -np 4: 3 people slots + the utility lane), so a chat can queue behind other requests with zero bytes
on its own wire, or prefill in parallel on a slot of its own. GET /slots is
metadata-only (it does NOT touch the prompt cache; /metrics is not enabled on
this server — don't use it). While the turn is waiting for the model, this
finds OUR slot and emits coarse `status` events so the web UI can say *what*
the wait is:

  busy    — every slot is held by a request that is not ours
  reading — our own prefill, as a % (cache + processed / n_prompt)

Which slot is ours. /slots carries no request identity, only id_task, and the
server's task ids are global and increasing. Several of OUR watchers poll at
once (HARNESS_MAX_CHATS chats + the orchestrator's bg runs), so ownership is
decided by ONE process-wide SlotClaims, never per watcher. (Each watcher
picking its own slot is how three chats started 0.1 s apart all showed the
newest chat's progress, measured 2026-11-23.) On every snapshot the registry
matches the armed, unclaimed watchers, in ARM order (= send order), to the
newest k unclaimed prefilling tasks, lowest first, each above its watcher's
baseline. The baseline is the highest id in the last snapshot ANY watcher
received before the arm, so it is always a valid lower bound. A claim sticks
until the watcher re-arms (next model call = new task) or its turn ends.

Accepted mislabels (status row only):
 - a foreign request that started prefilling after the last /slots answer
   and is newer than ours, or older while not all of our armed requests are
   visible yet;
 - two of our requests armed in the same instant reaching the server in the
   opposite order.
A fresh baseline taken before the first call was rejected: when it would help
(a foreign prefill), /slots blocks until the batch boundary (~10 s, measured).

Known separate noise: this server grows n_prompt_tokens chunk by chunk
during prefill (2048 → 2246 → 2925 … of a 3.9k prompt), so `reading` can go
back from 100 to 75 within one call. That is not a wrong slot; it is left as is.
"""

from __future__ import annotations

import asyncio
import itertools
import sys
from typing import Awaitable, Callable

import httpx

Fetch = Callable[[], Awaitable[list[dict]]]
Emit = Callable[[dict], None]


def make_slots_fetch(local_url: str) -> Fetch:
    """The real fetcher: GET {local_url}/slots. Short timeout + trust_env=False
    (house style, cf. tools/browser_fetch.py) — an env proxy must never sit
    between us and the local server, and a wedged one must not hold the loop."""

    async def fetch() -> list[dict]:
        # /slots is answered between batches: a 2048-token prefill batch on a
        # big model can hold it for seconds — a short timeout misreads that.
        async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
            resp = await client.get(f"{local_url.rstrip('/')}/slots")
            resp.raise_for_status()  # e.g. 501 when slots are disabled
            data = resp.json()
        slots = data if isinstance(data, list) else [data]
        return people_slots([s for s in slots if isinstance(s, dict)])

    return fetch


def people_slots(slots: list[dict]) -> list[dict]:
    """The slots a chat can run on: the server's utility lane (`X-Lane:
    utility`, our own triage/titles/extraction) is a slot with a SMALLER
    window than the people slots (50k vs 200k on inkling) that no chat ever
    uses, so its prefills must never be claimed as a chat's, nor counted
    toward "every slot busy". /slots carries no lane label, so the window is
    the tell: drop every slot below the largest n_ctx. Equal windows (no
    utility lane) or unreadable ones keep every slot."""
    sizes = [n for s in slots if isinstance(n := s.get("n_ctx"), int)]
    if len(sizes) != len(slots) or not sizes:
        return slots
    widest = max(sizes)
    return [s for s in slots if s["n_ctx"] == widest]


def _n_decoded(slot: dict) -> int:
    """Decoded-token count of the in-flight generation, from the verified-live
    field path next_token[0].n_decoded (0 = still prefilling / unknown)."""
    try:
        return int((slot.get("next_token") or [{}])[0]["n_decoded"])
    except (KeyError, IndexError, TypeError, ValueError):
        return 0


def _task_id(slot: dict) -> int:
    """id_task as an int; slots never used yet carry none (-> -1)."""
    try:
        return int(slot.get("id_task"))
    except (TypeError, ValueError):
        return -1


#: Consecutive /slots failures before polling stops for the turn. One slow
#: answer (server mid-batch) must not blank the status row for the turn.
MAX_FAILURES = 3


class SlotClaims:
    """Which processing id_task belongs to which of our SlotWatchers. ONE per
    llama server per process: agentd puts it on Gateway.slot_claims and hands
    the same object to the orchestrator's watcher factory. A watcher joins
    while its watch() loop runs. A watcher whose task was cancelled before it
    ever ran never joins, so it can never take another chat's task."""

    def __init__(self) -> None:
        #: Highest id_task in the latest snapshot (not a running max: a
        #: restarted llama server starts its ids again from 0).
        self.last_seen: int | None = None
        self._live: set[SlotWatcher] = set()
        self._owner: dict[int, SlotWatcher] = {}
        self._arms = itertools.count()

    def arm(self) -> tuple[int, int | None]:
        """(arm order, baseline) for a watcher entering a model wait."""
        return next(self._arms), self.last_seen

    def owner_of(self, task_id: int) -> SlotWatcher | None:
        return self._owner.get(task_id)

    def join(self, w: SlotWatcher) -> None:
        self._live.add(w)

    def leave(self, w: SlotWatcher) -> None:
        self._live.discard(w)
        self.release(w)

    def release(self, w: SlotWatcher) -> None:
        if w._claim is not None and self._owner.get(w._claim) is w:
            del self._owner[w._claim]
        w._claim = None

    def _server_restarted(self) -> None:
        """Ids went backwards, so the llama server restarted and its ids start
        over: every claim and baseline is from the old numbering. Drop them, or a
        stale claim blocks (and mislabels) the new task that reuses its id."""
        self._owner.clear()
        for w in self._live:
            w._claim = None
            w._baseline = None

    def observe(self, slots: list[dict]) -> None:
        seen = [_task_id(s) for s in slots]
        if seen and max(seen) >= 0:
            if self.last_seen is not None and max(seen) < self.last_seen:
                self._server_restarted()
            self.last_seen = max(seen)
        pending = sorted(
            (w for w in self._live if w._waiting and w._claim is None),
            key=lambda w: w._arm,
        )
        if not pending:
            return
        # A request we are still waiting on cannot be decoding yet (its first
        # token reaches us within ms, and that disarms us). Leaving decoding
        # tasks out also keeps a foreign generation from being claimed.
        free = sorted(
            t for s in slots
            if s.get("is_processing") and _n_decoded(s) == 0
            and (t := _task_id(s)) >= 0 and t not in self._owner
        )[-len(pending):]
        for w in pending:
            pick = next((t for t in free if w._baseline is None or t > w._baseline), None)
            if pick is not None:
                free.remove(pick)
                self._owner[pick] = w
                w._claim = pick


class SlotWatcher:
    """Polls the slot list every `interval` for the life of one chat turn.
    mark_waiting() (on_model_call hook) arms the classifier: it gets an arm
    order and baseline from `claims`, and SlotClaims.observe later hands it
    its task. mark_output() (first delta/tool_call) disarms it. The claim is
    kept, because the task is still ours while it decodes. `status` events go
    through `emit`, and only when the classification changes (pct bucketed
    to 5). watch() never raises: each fetch failure prints one stderr line,
    and MAX_FAILURES in a row stop polling for this turn. Without `claims` the
    watcher gets a private registry (tests, one-off use)."""

    def __init__(
        self, fetch: Fetch, emit: Emit, interval: float = 2.0,
        claims: SlotClaims | None = None,
    ) -> None:
        self._fetch = fetch
        self._emit = emit
        self._interval = interval
        self._claims = claims if claims is not None else SlotClaims()
        self._waiting = False
        self._arm = 0
        self._baseline: int | None = None
        self._claim: int | None = None
        self._last_key: tuple | None = None
        self._disabled = False
        self._failures = 0

    def mark_waiting(self) -> None:
        # A new model call is a new task: the previous one has finished.
        self._claims.release(self)
        self._arm, self._baseline = self._claims.arm()
        self._waiting = True
        # A new model call re-announces its own progress even if it matches
        # what the previous call last emitted.
        self._last_key = None

    def mark_output(self) -> None:
        self._waiting = False

    async def watch(self) -> None:
        self._claims.join(self)
        try:
            await self._poll_loop()
        finally:
            self._claims.leave(self)  # turn over (done, stop, polling off)

    async def _poll_loop(self) -> None:
        while not self._disabled:
            await asyncio.sleep(self._interval)
            try:
                slots = await self._fetch()
            except Exception as e:
                self._failures += 1
                self._disabled = self._failures >= MAX_FAILURES
                print(
                    f"[model_status] llama /slots poll failed "
                    f"({self._failures}/{MAX_FAILURES}"
                    f"{' — status polling off for this turn' if self._disabled else ', retrying'}"
                    f"): {e!r}",
                    file=sys.stderr,
                )
                continue
            self._failures = 0
            self._claims.observe(slots)
            if not self._waiting:
                continue
            status = self._classify(slots)
            if status is None:
                continue
            key = (status["phase"], status.get("pct"))
            if key != self._last_key:
                self._last_key = key
                self._emit(status)

    def _maybe_ours(self, slot: dict) -> bool:
        """Unclaimed and newer than our baseline: it could be our request
        (e.g. one already decoding), so it never counts toward `busy`."""
        t = _task_id(slot)
        return self._claims.owner_of(t) is None and (
            self._baseline is None or t > self._baseline
        )

    def _classify(self, slots: list[dict]) -> dict | None:
        active = [s for s in slots if s.get("is_processing")]
        if not active:
            return None
        slot = next(
            (s for s in active if self._claim is not None and _task_id(s) == self._claim),
            None,
        )
        if slot is None:
            # Not dispatched yet: queued only if no slot is free and none of
            # the held ones might be ours. Otherwise it is about to start.
            if (
                self._claim is None
                and len(active) == len(slots)
                and not any(self._maybe_ours(s) for s in active)
            ):
                return {"type": "status", "phase": "busy"}
            return None
        if _n_decoded(slot) > 0:
            return None  # our generation already streams — deltas own the row
        n_prompt = slot.get("n_prompt_tokens") or 0
        if n_prompt <= 0:
            return None
        done = (slot.get("n_prompt_tokens_cache") or 0) + (
            slot.get("n_prompt_tokens_processed") or 0
        )
        pct = min(100, round(100 * done / n_prompt))
        return {"type": "status", "phase": "reading", "pct": round(pct / 5) * 5}
