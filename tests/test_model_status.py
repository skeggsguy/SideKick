"""SlotWatcher: /slots classification during a chat turn's model waits.

Polls are driven by a queue-gated fake fetcher — the test hands over one
slot state per poll, so emitted sequences are exact with no timing races
(the interval only gates how fast a queued state is consumed)."""

from __future__ import annotations

import asyncio

from harness.gateway.model_status import MAX_FAILURES, SlotWatcher, _n_decoded
from test_gateway import client  # noqa: F401 — `client` is a pytest fixture


def slot(**overrides) -> dict:
    base = {
        "id": 0,
        "id_task": 1,
        "is_processing": True,
        "n_prompt_tokens": 1000,
        "n_prompt_tokens_processed": 0,
        "n_prompt_tokens_cache": 0,
        "next_token": [{"n_decoded": 0}],
    }
    base.update(overrides)
    return base


class ClockFetch:
    """Each fetch blocks until the test pushes the next slot state (or an
    exception to raise). An exhausted script just idles — no extra polls."""

    def __init__(self) -> None:
        self._next: asyncio.Queue = asyncio.Queue()

    async def __call__(self) -> list[dict]:
        item = await self._next.get()
        if isinstance(item, Exception):
            raise item
        return item if isinstance(item, list) else [item]

    async def poll(self, item) -> None:
        await self._next.put(item)


# > 4x the poll interval: guarantees each queued state is consumed.
STEP = 0.05
INTERVAL = 0.01


def _busy():
    return {"type": "status", "phase": "busy"}


def _reading(pct: int):
    return {"type": "status", "phase": "reading", "pct": pct}


async def test_other_clients_request_is_busy_emitted_once():
    fetch = ClockFetch()
    emitted: list[dict] = []
    w = SlotWatcher(fetch, emitted.append, interval=INTERVAL)
    task = asyncio.create_task(w.watch())

    other = slot(id_task=5, next_token=[{"n_decoded": 2}])
    await fetch.poll(other)
    await asyncio.sleep(STEP)  # first poll: baseline=5, not waiting → quiet

    w.mark_waiting()  # baseline = 5
    await fetch.poll(other)
    await asyncio.sleep(STEP)
    await fetch.poll(other)
    await asyncio.sleep(STEP)  # unchanged classification → suppressed

    task.cancel()
    assert emitted == [_busy()]


async def test_our_prefill_reads_as_pct_buckets():
    fetch = ClockFetch()
    emitted: list[dict] = []
    w = SlotWatcher(fetch, emitted.append, interval=INTERVAL)
    task = asyncio.create_task(w.watch())

    await fetch.poll(slot(id_task=1))
    await asyncio.sleep(STEP)  # baseline=1

    w.mark_waiting()
    await fetch.poll(slot(id_task=2, n_prompt_tokens_processed=400))
    await asyncio.sleep(STEP)
    await fetch.poll(slot(id_task=2, n_prompt_tokens_processed=420))
    await asyncio.sleep(STEP)  # 42% → still the 40 bucket → suppressed
    await fetch.poll(
        slot(id_task=2, n_prompt_tokens_processed=300, n_prompt_tokens_cache=300)
    )
    await asyncio.sleep(STEP)  # cache+processed = 60% → emitted

    w.mark_output()  # our first token arrived — deltas own the row
    await fetch.poll(slot(id_task=2, next_token=[{"n_decoded": 1}]))
    await asyncio.sleep(STEP)

    task.cancel()
    assert emitted == [_reading(40), _reading(60)]


async def test_mark_output_disarms_and_rearming_reannounces():
    fetch = ClockFetch()
    emitted: list[dict] = []
    w = SlotWatcher(fetch, emitted.append, interval=INTERVAL)
    task = asyncio.create_task(w.watch())

    other = slot(id_task=7, next_token=[{"n_decoded": 3}])
    await fetch.poll(other)
    await asyncio.sleep(STEP)

    w.mark_waiting()
    await fetch.poll(other)
    await asyncio.sleep(STEP)
    assert emitted == [_busy()]

    w.mark_output()  # our stream started; the watcher must go quiet
    await fetch.poll(other)
    await asyncio.sleep(STEP)
    assert emitted == [_busy()]

    # Second model call (tool loop): the same classification is re-announced,
    # because a new wait is a new row for the UI.
    w.mark_waiting()
    await fetch.poll(other)
    await asyncio.sleep(STEP)
    task.cancel()
    assert emitted == [_busy(), _busy()]


async def test_our_generation_decoding_emits_nothing():
    fetch = ClockFetch()
    emitted: list[dict] = []
    w = SlotWatcher(fetch, emitted.append, interval=INTERVAL)
    task = asyncio.create_task(w.watch())

    await fetch.poll(slot(id_task=1))
    await asyncio.sleep(STEP)  # baseline=1
    w.mark_waiting()
    # Ours (id_task > baseline) and tokens are flowing → the deltas own the row.
    await fetch.poll(slot(id_task=2, next_token=[{"n_decoded": 5}]))
    await asyncio.sleep(STEP)
    task.cancel()
    assert emitted == []


async def test_one_fetch_error_retries(capsys):
    # A slow /slots answer (server mid-batch) must not blank the turn's status.
    fetch = ClockFetch()
    emitted: list[dict] = []
    w = SlotWatcher(fetch, emitted.append, interval=INTERVAL)
    w.mark_waiting()

    task = asyncio.create_task(w.watch())
    await fetch.poll(RuntimeError("read timeout"))
    await asyncio.sleep(STEP)
    assert not task.done()
    assert "retrying" in capsys.readouterr().err

    await fetch.poll(slot(id_task=9, n_prompt_tokens_processed=500))
    await asyncio.sleep(STEP)
    task.cancel()
    assert emitted == [_reading(50)]


async def test_repeated_fetch_errors_stop_polling_quietly(capsys):
    fetch = ClockFetch()
    emitted: list[dict] = []
    w = SlotWatcher(fetch, emitted.append, interval=INTERVAL)
    w.mark_waiting()

    task = asyncio.create_task(w.watch())
    for _ in range(MAX_FAILURES):
        await fetch.poll(RuntimeError("connection refused"))
        await asyncio.sleep(STEP)

    # watch() RETURNS (never raises into the turn), stderr lines, no events.
    assert task.done() and not task.cancelled() and not task.exception()
    assert emitted == []
    assert "status polling off" in capsys.readouterr().err

    # Polling really stopped: pushing another state changes nothing.
    await fetch.poll(slot(id_task=9))
    await asyncio.sleep(STEP)
    assert emitted == []


def idle(i: int, id_task: int | None = None) -> dict:
    s = {"id": i, "is_processing": False}
    if id_task is not None:
        s["id_task"] = id_task
    return s


async def test_multi_slot_finds_our_prefill_on_a_later_slot():
    # The -np 5 server: slot 0 idle, ours prefilling on slot 1 (the bug: the
    # watcher read slot 0 only and the row sat on "Waiting for model…").
    fetch = ClockFetch()
    emitted: list[dict] = []
    w = SlotWatcher(fetch, emitted.append, interval=INTERVAL)
    task = asyncio.create_task(w.watch())

    await fetch.poll([idle(0, 0), idle(1, 724), idle(2)])
    await asyncio.sleep(STEP)  # baseline = 724 (max over slots)

    w.mark_waiting()
    other = slot(id=2, id_task=723, n_prompt_tokens_processed=900)
    ours = slot(id=1, id_task=725, n_prompt_tokens_processed=300)
    await fetch.poll([idle(0, 0), ours, other])
    await asyncio.sleep(STEP)
    task.cancel()
    assert emitted == [_reading(30)]


async def test_multi_slot_without_baseline_takes_newest_task():
    # First model call of a turn: mark_waiting before any poll.
    fetch = ClockFetch()
    emitted: list[dict] = []
    w = SlotWatcher(fetch, emitted.append, interval=INTERVAL)
    w.mark_waiting()
    task = asyncio.create_task(w.watch())

    older = slot(id=0, id_task=10, n_prompt_tokens_processed=900)
    newest = slot(id=3, id_task=12, n_prompt_tokens_processed=200)
    await fetch.poll([older, idle(1), idle(2), newest])
    await asyncio.sleep(STEP)
    task.cancel()
    assert emitted == [_reading(20)]


async def test_multi_slot_busy_only_when_every_slot_is_taken():
    fetch = ClockFetch()
    emitted: list[dict] = []
    w = SlotWatcher(fetch, emitted.append, interval=INTERVAL)
    task = asyncio.create_task(w.watch())

    a = slot(id=0, id_task=5, next_token=[{"n_decoded": 2}])
    await fetch.poll([a, idle(1, 4)])
    await asyncio.sleep(STEP)  # baseline = 5

    w.mark_waiting()
    await fetch.poll([a, idle(1, 4)])
    await asyncio.sleep(STEP)  # a free slot → ours is about to start, quiet
    assert emitted == []

    w.mark_waiting()  # baseline = 5 still; now both slots are someone else's
    await fetch.poll([a, slot(id=1, id_task=5, next_token=[{"n_decoded": 1}])])
    await asyncio.sleep(STEP)
    task.cancel()
    assert emitted == [_busy()]


async def test_idle_slot_emits_nothing():
    fetch = ClockFetch()
    emitted: list[dict] = []
    w = SlotWatcher(fetch, emitted.append, interval=INTERVAL)
    task = asyncio.create_task(w.watch())

    w.mark_waiting()
    await fetch.poll(slot(is_processing=False))
    await asyncio.sleep(STEP)
    task.cancel()
    assert emitted == []


def test_n_decoded_defensive_parsing():
    assert _n_decoded({}) == 0
    assert _n_decoded({"next_token": []}) == 0
    assert _n_decoded({"next_token": [{"n_decoded": 3}]}) == 3
    assert _n_decoded({"next_token": [{"n_decoded": "x"}]}) == 0
    assert _n_decoded({"next_token": {"n_decoded": 2}}) == 0  # not a list


# --- Several watchers at once: the shared claim registry (SlotClaims) --------
#
# With HARNESS_MAX_CHATS=3 plus the orchestrator's bg runs, several watchers
# poll the same llama server. Measured on the real -np 5 server (2026-11-23):
# chats sent 0.1 s apart, A's task visible alone at the first poll, B's and
# C's (647/648) appearing one batch later — and every watcher emitted the
# SAME label (all followed the newest task). The fixtures below replay that
# shape. Each watcher has its own fetch; the test hands the same /slots
# snapshot to each in a chosen order (poll order is not send order: the three
# fetches all wait on the same batch boundary).


async def _run_watchers(claims, snapshots, order):
    """Arm A, B, C (in that order, before any poll — the first model call of
    a turn), then serve each snapshot to the watchers in `order`. Returns
    each watcher's emitted events."""
    tags = "ABC"
    fetches = {t: ClockFetch() for t in tags}
    emitted: dict[str, list] = {t: [] for t in tags}
    watchers = {
        t: SlotWatcher(fetches[t], emitted[t].append, interval=INTERVAL, claims=claims)
        for t in tags
    }
    tasks = [asyncio.create_task(watchers[t].watch()) for t in tags]
    await asyncio.sleep(STEP)  # every watch() is live and idling on its fetch
    for t in tags:
        watchers[t].mark_waiting()
    for snap in snapshots:
        for t in order:
            await fetches[t].poll(snap)
            await asyncio.sleep(STEP)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    return emitted, watchers


def _staggered_start():
    """The measured shape: A's task alone first, then all three prefilling
    with distinct progress (A 60%, B 30%, C 10%) on slots 0/2/3."""
    first = [slot(id=0, id_task=645, n_prompt_tokens_processed=500), idle(1), idle(2), idle(3), idle(4)]
    second = [
        slot(id=0, id_task=645, n_prompt_tokens_processed=600),
        idle(1),
        slot(id=2, id_task=647, n_prompt_tokens_processed=300),
        slot(id=3, id_task=648, n_prompt_tokens_processed=100),
        idle(4),
    ]
    return [first, second]


async def test_three_simultaneous_chats_each_read_their_own_slot():
    from harness.gateway.model_status import SlotClaims

    emitted, _ = await _run_watchers(SlotClaims(), _staggered_start(), order="ABC")
    assert emitted == {
        "A": [_reading(50), _reading(60)],
        "B": [_reading(30)],
        "C": [_reading(10)],
    }


async def test_claims_follow_send_order_not_poll_order():
    # C's /slots answer lands first: matching is by arm order, so C still
    # does not take A's task (the first one visible).
    from harness.gateway.model_status import SlotClaims

    emitted, _ = await _run_watchers(SlotClaims(), _staggered_start(), order="CBA")
    assert emitted == {
        "A": [_reading(50), _reading(60)],
        "B": [_reading(30)],
        "C": [_reading(10)],
    }


async def test_a_stale_shared_baseline_skips_an_older_foreign_prefill():
    # An idle harness: the last poll was long ago (last_seen 600). opencode's
    # request 610 started prefilling since; ours are newer, and newest-k wins.
    # (With only SOME of ours visible yet, the foreign task can be taken. That
    # mislabel is accepted, see the module docstring.)
    from harness.gateway.model_status import SlotClaims

    claims = SlotClaims()
    claims.last_seen = 600
    foreign = slot(id=4, id_task=610, n_prompt_tokens_processed=900)
    snap = [foreign if s.get("id") == 4 else s for s in _staggered_start()[1]]
    emitted, _ = await _run_watchers(claims, [snap], order="BCA")
    assert emitted == {"A": [_reading(60)], "B": [_reading(30)], "C": [_reading(10)]}


async def test_another_watchers_claim_is_never_shown_as_busy_or_ours():
    # All slots held: two by our other chats (claimed), the rest by older
    # foreign work. The unmatched watcher's request is queued → busy, and it
    # must not borrow a sibling's prefill progress.
    from harness.gateway.model_status import SlotClaims

    claims = SlotClaims()
    claims.last_seen = 700
    fa, fb, fc = ClockFetch(), ClockFetch(), ClockFetch()
    ea, eb, ec = [], [], []
    a = SlotWatcher(fa, ea.append, interval=INTERVAL, claims=claims)
    b = SlotWatcher(fb, eb.append, interval=INTERVAL, claims=claims)
    c = SlotWatcher(fc, ec.append, interval=INTERVAL, claims=claims)
    tasks = [asyncio.create_task(w.watch()) for w in (a, b, c)]
    await asyncio.sleep(STEP)
    a.mark_waiting(), b.mark_waiting(), c.mark_waiting()
    full = [
        slot(id=0, id_task=701, n_prompt_tokens_processed=400),
        slot(id=1, id_task=702, n_prompt_tokens_processed=200),
        slot(id=2, id_task=650, next_token=[{"n_decoded": 9}]),
    ]
    for f in (fa, fb, fc):
        await f.poll(full)
        await asyncio.sleep(STEP)
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    assert (ea, eb, ec) == ([_reading(40)], [_reading(20)], [_busy()])


async def test_rearm_and_turn_end_release_claims_for_later_watchers():
    from harness.gateway.model_status import SlotClaims

    claims = SlotClaims()
    claims.last_seen = 10
    fa, ea = ClockFetch(), []
    a = SlotWatcher(fa, ea.append, interval=INTERVAL, claims=claims)
    ta = asyncio.create_task(a.watch())
    await asyncio.sleep(STEP)
    a.mark_waiting()
    await fa.poll([slot(id=0, id_task=11, n_prompt_tokens_processed=500)])
    await asyncio.sleep(STEP)
    assert ea == [_reading(50)] and claims.owner_of(11) is a

    a.mark_output()  # our tokens flow: the claim is kept (it is still OUR task)
    assert claims.owner_of(11) is a

    a.mark_waiting()  # tool loop: next model call → the old claim is released
    assert claims.owner_of(11) is None
    await fa.poll([idle(0, 11), slot(id=1, id_task=13, n_prompt_tokens_processed=200)])
    await asyncio.sleep(STEP)
    assert ea == [_reading(50), _reading(20)] and claims.owner_of(13) is a

    ta.cancel()  # turn end (stop or done): every claim of A's goes
    await asyncio.gather(ta, return_exceptions=True)
    assert claims.owner_of(13) is None

    # A later turn (baseline below 13, say a fresh registry view) can now
    # claim the freed id instead of being blocked by a dead watcher.
    claims.last_seen = 12
    fd, ed = ClockFetch(), []
    d = SlotWatcher(fd, ed.append, interval=INTERVAL, claims=claims)
    td = asyncio.create_task(d.watch())
    await asyncio.sleep(STEP)
    d.mark_waiting()
    await fd.poll([slot(id=1, id_task=13, n_prompt_tokens_processed=700)])
    await asyncio.sleep(STEP)
    td.cancel()
    await asyncio.gather(td, return_exceptions=True)
    assert ed == [_reading(70)]


async def test_a_watcher_cancelled_before_it_ever_polled_holds_nothing():
    # chat_run arms (mark_waiting) before its watch task has run; a turn that
    # dies right then must not leave a phantom pending watcher that steals
    # the next chat's task.
    from harness.gateway.model_status import SlotClaims

    claims = SlotClaims()
    ghost = SlotWatcher(ClockFetch(), lambda e: None, interval=INTERVAL, claims=claims)
    gtask = asyncio.create_task(ghost.watch())
    ghost.mark_waiting()
    gtask.cancel()  # before it ever ran
    await asyncio.gather(gtask, return_exceptions=True)

    f, out = ClockFetch(), []
    w = SlotWatcher(f, out.append, interval=INTERVAL, claims=claims)
    t = asyncio.create_task(w.watch())
    await asyncio.sleep(STEP)
    w.mark_waiting()
    await f.poll([slot(id=0, id_task=5, n_prompt_tokens_processed=300)])
    await asyncio.sleep(STEP)
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)
    assert out == [_reading(30)]


def test_claim_invariants_over_generated_sequences():
    """Random arm/output/leave/observe sequences against the real registry:
    no id_task is ever held by two watchers, a claim is always above its
    watcher's baseline, and a claim is only ever made on a prefilling task."""
    import random

    from harness.gateway.model_status import SlotClaims

    for seed in range(300):
        rng = random.Random(seed)
        claims = SlotClaims()
        ws = [SlotWatcher(None, lambda e: None, claims=claims) for _ in range(4)]
        joined: set = set()
        next_id = 10
        for _ in range(60):
            op = rng.random()
            w = rng.choice(ws)
            if op < 0.2:
                if w not in joined:
                    claims.join(w)
                    joined.add(w)
                w.mark_waiting()
            elif op < 0.3:
                w.mark_output()
            elif op < 0.37 and w in joined:
                claims.leave(w)
                joined.discard(w)
            else:
                next_id += rng.randint(0, 3)
                ids = rng.sample(range(next_id - 8, next_id + 1), 5)  # unique, like the server
                snap = [
                    slot(
                        id=i,
                        id_task=ids[i],
                        is_processing=rng.random() < 0.7,
                        next_token=[{"n_decoded": rng.choice([0, 0, 4])}],
                    )
                    for i in range(5)
                ]
                before = {id(x): x._claim for x in ws}
                claims.observe(snap)
                held = [x._claim for x in ws if x._claim is not None]
                assert len(held) == len(set(held)), f"seed {seed}: shared claim"
                for x in ws:
                    if x._claim is None:
                        continue
                    assert x in joined, f"seed {seed}: claim on a departed watcher"
                    assert claims.owner_of(x._claim) is x
                    if before[id(x)] != x._claim:  # newly made this observe
                        assert x._baseline is None or x._claim > x._baseline
                        s = next(s for s in snap if s["id_task"] == x._claim)
                        assert s["is_processing"] and _n_decoded(s) == 0


# --- Wiring: one registry for chats and background runs ----------------------


def test_bg_run_watchers_share_the_registry_they_are_given():
    from harness.gateway.agentd import _slot_watcher
    from harness.gateway.model_status import SlotClaims

    claims = SlotClaims()
    factory = _slot_watcher("http://127.0.0.1:9", claims)
    a, b = factory(lambda e: None), factory(lambda e: None)
    assert a._claims is claims and b._claims is claims
    assert _slot_watcher(None, claims) is None  # no local lane, no watcher


async def test_chat_turns_watch_with_the_gateways_registry(client, monkeypatch):
    """A local-lane chat turn builds its SlotWatcher on gw.slot_claims, the same
    object agentd hands the orchestrator, so chats and bg runs never claim the
    same slot."""
    from harness.gateway.routes import chat_run
    from harness.gateway.routes.streaming import start_chat_run

    built: list = []

    class Recorder(SlotWatcher):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            built.append(self)

    monkeypatch.setattr(chat_run, "SlotWatcher", Recorder)
    client.gw.local_url = "http://127.0.0.1:9"
    runs = [await start_chat_run(client.gw, "hi", None) for _ in range(2)]
    await asyncio.gather(*(r.task for r in runs))
    assert len(built) == 2
    assert all(w._claims is client.gw.slot_claims for w in built)


def test_a_server_restart_drops_claims_and_baselines():
    from harness.gateway.model_status import SlotClaims

    claims = SlotClaims()
    a = SlotWatcher(None, lambda e: None, claims=claims)
    b = SlotWatcher(None, lambda e: None, claims=claims)
    claims.join(a)
    claims.join(b)
    claims.last_seen = 57
    a.mark_waiting()
    claims.observe([slot(id_task=58)])
    assert a._claim == 58
    a.mark_output()
    b.mark_waiting()  # armed with baseline 58
    # llama-server restarted: ids start over, 3 is below every old baseline.
    claims.observe([slot(id_task=3)])
    assert claims.owner_of(58) is None and claims.last_seen == 3
    assert (a._claim, b._claim) == (None, 3)  # b claims the NEW task 3


# -- the utility lane is not a people slot ---------------------------------------


def test_people_slots_drop_the_narrower_utility_lane():
    """inkling at -np 4 --utility-lane 50000: slot 3 is our own triage/titles/
    extraction lane (50k window), never a chat's. Its prefill must not be
    claimed as a chat's, nor count toward "every slot busy"."""
    from harness.gateway.model_status import people_slots

    slots = [{"id": i, "n_ctx": 200_000} for i in range(3)] + [{"id": 3, "n_ctx": 50_000}]
    assert [s["id"] for s in people_slots(slots)] == [0, 1, 2]


def test_people_slots_keep_everything_without_a_utility_lane():
    from harness.gateway.model_status import people_slots

    equal = [{"id": i, "n_ctx": 200_000} for i in range(3)]
    assert people_slots(equal) == equal
    # A slot with no readable window: no basis to tell lanes apart.
    partial = [{"id": 0, "n_ctx": 200_000}, {"id": 1}]
    assert people_slots(partial) == partial
    assert people_slots([]) == []


async def test_fetch_hands_the_watcher_people_slots_only(monkeypatch):
    """The filter sits in the real fetcher, so every SlotWatcher and the
    shared SlotClaims registry only ever see people slots."""
    import httpx

    from harness.gateway import model_status

    payload = [
        {"id": 0, "n_ctx": 200_000, "is_processing": False, "id_task": 5},
        {"id": 3, "n_ctx": 50_000, "is_processing": True, "id_task": 9},
    ]
    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(lambda r: httpx.Response(200, json=payload))
        return real_client(*args, **kwargs)

    monkeypatch.setattr(model_status.httpx, "AsyncClient", fake_client)
    got = await model_status.make_slots_fetch("http://127.0.0.1:8080")()
    assert [s["id"] for s in got] == [0]
