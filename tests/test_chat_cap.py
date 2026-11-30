"""The global chat concurrency cap (HARNESS_MAX_CHATS, default 3).

The web UI can now run several chats at once; the server bounds how many
stream together so chats + the orchestrator's 2 background runs fit the
local server's 5 slots. A send past the cap is a clear 409 — never a silent
queue — and it is refused before any session is created or resumed.
"""

from __future__ import annotations

import asyncio
import random

import pytest

from harness.gateway.state import DEFAULT_MAX_CHATS, Gateway, max_chats_from_env
from test_gateway import (  # noqa: F401 — `client` is a pytest fixture
    FakeAgent,
    _minimal_gateway_kwargs,
    _park_chat_run,
    client,
)

CAP_COPY = "3 chats are already running — wait for one to finish or stop one."


async def _park(client, n: int, gate: asyncio.Event) -> list:
    """Park n live chats, then hand the factory back an UNGATED agent: a send
    the cap wrongly lets through completes (a 200 the test can fail on)
    instead of parking on the gate and hanging the buffered ASGI request."""
    runs = [await _park_chat_run(client, gate) for _ in range(n)]
    client.gw.agent_factory = lambda autonomy: FakeAgent()
    return runs


async def test_a_fourth_new_chat_409s_naming_the_cap(client):
    gate = asyncio.Event()
    runs = await _park(client, 3, gate)
    before = await client.gw.sessions.list()

    resp = await client.post("/api/chat", json={"text": "one more"})

    assert resp.status_code == 409
    assert resp.json()["detail"] == CAP_COPY
    # Refused BEFORE Session.create: no orphan "new chat" row.
    assert await client.gw.sessions.list() == before
    gate.set()
    await asyncio.gather(*(r.task for r in runs))


async def test_a_fourth_send_to_an_existing_idle_chat_409s_too(client):
    """The cap is global: resuming an idle chat is a 4th stream like any
    other, and it is refused before the session is resumed or written."""
    idle = await client.gw.sessions.create(channel="web", title="Idle")
    gate = asyncio.Event()
    runs = await _park(client, 3, gate)

    resp = await client.post("/api/chat", json={"text": "hi", "session_id": idle})

    assert resp.status_code == 409
    assert resp.json()["detail"] == CAP_COPY
    assert await client.gw.sessions.load_messages(idle) == []
    gate.set()
    await asyncio.gather(*(r.task for r in runs))


async def test_a_same_session_send_at_the_cap_keeps_its_own_message(client):
    """A resend on a chat that is itself running gets the per-session copy,
    not the cap copy — the cap is not why it was refused."""
    gate = asyncio.Event()
    runs = await _park(client, 3, gate)

    resp = await client.post(
        "/api/chat", json={"text": "again", "session_id": runs[0].session.id}
    )

    assert resp.status_code == 409
    assert resp.json()["detail"] == (
        "Sidekick is still finishing the last reply — try again in a moment."
    )
    gate.set()
    await asyncio.gather(*(r.task for r in runs))


async def test_a_finished_run_frees_a_place(client):
    gates = [asyncio.Event() for _ in range(3)]
    runs = [await _park_chat_run(client, g) for g in gates]
    assert client.gw.busy_reason(None) == CAP_COPY

    gates[1].set()
    await runs[1].task
    assert client.gw.busy_reason(None) is None
    client.gw.agent_factory = lambda autonomy: FakeAgent()
    resp = await client.post("/api/chat", json={"text": "now there is room"})
    assert resp.status_code == 200

    for g in gates:
        g.set()
    await asyncio.gather(*(r.task for r in runs))


async def test_a_stopped_run_frees_a_place(client):
    gate = asyncio.Event()
    runs = await _park(client, 3, gate)
    assert client.gw.busy_reason(None) == CAP_COPY

    resp = await client.post(f"/api/chat/{runs[2].session.id}/stop")
    assert resp.status_code == 202
    with pytest.raises(asyncio.CancelledError):
        await runs[2].task
    assert client.gw.busy_reason(None) is None

    gate.set()
    await asyncio.gather(*(r.task for r in runs[:2]))


async def test_sonnet_chats_count_toward_the_cap(client):
    """Decision 2026-11-23: a Sonnet turn never touches the local slots, but
    it still counts — the cap bounds RAM and tool load, not just slots."""
    from harness.gateway.routes.streaming import start_chat_run

    gate = asyncio.Event()
    runs = await _park(client, 2, gate)
    client.gw.sonnet_available = True
    client.gw.agent_factory = lambda autonomy, chat_model=None: FakeAgent(gate=gate)
    sonnet = await start_chat_run(client.gw, "hi", None, model="sonnet")
    assert client.gw.busy_reason(None) == CAP_COPY

    client.gw.agent_factory = lambda autonomy, chat_model=None: FakeAgent()
    resp = await client.post("/api/chat", json={"text": "fourth", "model": "sonnet"})
    assert resp.status_code == 409 and resp.json()["detail"] == CAP_COPY
    gate.set()
    await asyncio.gather(*(r.task for r in [*runs, sonnet]))


async def test_background_runs_do_not_count_toward_the_chat_cap(client):
    """The orchestrator caps its own runs (MAX_CONCURRENT_RUNS); a scheduled
    run owning other sessions must never block a new chat."""
    client.gw.background_sessions.update({"bg-a", "bg-b", "bg-c"})
    assert client.gw.busy_reason(None) is None
    resp = await client.post("/api/chat", json={"text": "hi"})
    assert resp.status_code == 200


async def test_the_cap_is_configurable_and_its_copy_names_it(client):
    client.gw.max_chats = 1
    gate = asyncio.Event()
    (run,) = await _park(client, 1, gate)

    resp = await client.post("/api/chat", json={"text": "second"})
    assert resp.status_code == 409
    assert resp.json()["detail"] == (
        "1 chat is already running — wait for it to finish or stop it."
    )
    gate.set()
    await run.task


class _Task:
    """Stands in for an asyncio.Task in active_chats: only done() is read."""

    def __init__(self, done: bool) -> None:
        self._done = done

    def done(self) -> bool:
        return self._done


def test_busy_reason_cap_invariant_over_generated_registries():
    """For any mix of live and finished-but-not-yet-reaped tasks and any cap,
    a new chat is refused iff the LIVE count has reached the cap; a send to a
    live session always gets the per-session copy, whatever the count."""
    rng = random.Random(20261123)
    for _ in range(500):
        cap = rng.randint(1, 6)
        gw = Gateway(**_minimal_gateway_kwargs(), max_chats=cap)
        for i in range(rng.randint(0, 9)):
            gw.active_chats[f"s{i}"] = _Task(done=rng.random() < 0.3)
        live = [sid for sid, t in gw.active_chats.items() if not t.done()]

        reason = gw.busy_reason(None)
        assert (reason is not None) == (len(live) >= cap), (cap, len(live))
        if reason is not None:
            assert reason.startswith(f"{cap} chat")
        assert gw.busy_reason("idle-session") == reason
        for sid in live:
            assert "still finishing" in gw.busy_reason(sid)


def test_gateway_defaults_to_the_documented_cap():
    assert DEFAULT_MAX_CHATS == 3
    assert Gateway(**_minimal_gateway_kwargs()).max_chats == 3


@pytest.mark.parametrize(
    ("raw", "expected"), [(None, 3), ("", 3), ("  ", 3), ("5", 5), (" 2 ", 2), ("1", 1)]
)
def test_max_chats_from_env(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv("HARNESS_MAX_CHATS", raising=False)
    else:
        monkeypatch.setenv("HARNESS_MAX_CHATS", raw)
    assert max_chats_from_env() == expected


@pytest.mark.parametrize("raw", ["0", "-1", "three", "2.5"])
def test_max_chats_from_env_rejects_a_bad_value_loudly(monkeypatch, raw):
    """A cap of 0 would refuse every chat; a typo must not silently become
    the default. agentd fails at startup, naming the variable."""
    monkeypatch.setenv("HARNESS_MAX_CHATS", raw)
    with pytest.raises(ValueError, match="HARNESS_MAX_CHATS"):
        max_chats_from_env()


async def test_simultaneous_sends_cannot_overshoot_the_cap(client):
    """Session.create awaits between the first busy_reason check and the
    registration: without the re-check, both sends below pass the check at
    cap 1 and both run."""
    from fastapi import HTTPException

    from harness.gateway.routes.streaming import start_chat_run

    gw = client.gw
    gw.max_chats = 1
    gate = asyncio.Event()
    gw.agent_factory = lambda autonomy: FakeAgent(gate=gate)
    real_create = gw.sessions.create

    async def slow_create(*a, **kw):
        await asyncio.sleep(0.05)
        return await real_create(*a, **kw)

    gw.sessions.create = slow_create
    results = await asyncio.gather(
        start_chat_run(gw, "a", None),
        start_chat_run(gw, "b", None),
        return_exceptions=True,
    )
    rejected = [r for r in results if isinstance(r, HTTPException)]
    started = [r for r in results if not isinstance(r, BaseException)]
    assert len(started) == 1 and len(rejected) == 1
    assert rejected[0].status_code == 409
    gate.set()
    await asyncio.gather(*(r.task for r in started))
