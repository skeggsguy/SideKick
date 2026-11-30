"""BK-057 probe server: the REAL gateway app (create_app over a scratch DB)
PLUS the REAL Orchestrator consuming the Gateway's own EventBus on an
ephemeral 127.0.0.1 port — never agentd's 8787. stopanywhere_server.py's
shape, with the background-run half of gateway/agentd.py's wiring added:

  * `on_run_event` tees every bg-run event to `BgLive.observe` then
    `broadcaster.publish` (agentd.py:285-288),
  * `gw.background_sessions` is the Orchestrator's OWN set, by reference
    (agentd.py:327), `gw.background_runs` its OWN stop-handle dict likewise
    (BK-057's stop path), and `gw.bg_live` is the same BgLive the tee feeds,
  * the orchestrator's factory goes through agentd's own
    `background_agent_factory` wrapper,
  * `orchestrator.run()` runs as a task beside uvicorn.

Nothing checks this mirror: ANY change to gateway/agentd.py's composition must land HERE in the same commit — a
step-2 fix measured 202 in unit tests while the stale mirror still 404'd the probe (BK-057 learnings).

Runs are fakes honouring the StreamedAgent hook contract (see
tests/test_chat_recovery.py): the chat agent is SlowAgent; the background
agent is SlowBgAgent — `run_turn` opens a runs row (RunStore.start,
agent.py::_open_run — the fake bypasses agent.run_turn, so the `cancelled`
row the probe checks must come from here), persists the user turn, calls
`on_model_call` (the deferred `run_start` rides the FIRST emit, BK-041 G2a),
pauses like the model, then streams a tick every TICK_S; on cancel the
partial is persisted (shielded) and CancelledError re-raised, agent.py's
_persist_partial_on_cancel shape; the runs row closes `cancelled`/`ok` in
the finally, agent.py::run_turn's status rule.

Step 4's `defer` scenario: a prompt containing "DEFER" makes the bg run
shape like a real tool turn — a short spoken lead, `on_tool_call`, a
BG_TOOL_S silent tool, the result, then `add_step` persisting tool_use +
result as ONE unit before the deferred Stop raises (agent.py's loop).
`request_stop()` copies agent.py::request_stop's rule verbatim: a tool
EXECUTING defers (flag set, returns False — no task.cancel(), no stranded
side effect without its history or audit row).

One trigger row exists at startup ("BK-057 probe"); the probe fires it with
the REAL fire-now route, POST /api/triggers/{id}/fire (control.py:221 — the
CronFired lands on the shared bus and the orchestrator runs it), PATCHing a
fresh label AND prompt per fire so the run's session title identifies it and
the scenario picks its run shape. PROBE_WEBUI=<dir> serves that web UI copy
instead of the tree's (red runs). Prints `PORT <n>` on stdout once listening;
bgstop.py spawns it via common.spawn_server."""
from __future__ import annotations

import asyncio
import itertools
import os
import shutil
import socket
import sys
from pathlib import Path

import uvicorn

from harness.core.approvals import ApprovalWaiter
from harness.core.events import EventBus
import harness.gateway.app as gateway_app
from harness.gateway.agentd import background_agent_factory
from harness.gateway.app import Gateway, create_app
from harness.gateway.broadcast import RunBroadcaster
from harness.gateway.live import BgLive
from harness.core.orchestrator import Orchestrator
from harness.core.types import ToolCall, ToolResult, Usage
from harness.store.approvals import ApprovalStore
from harness.store.db import Database
from harness.store.runs import RunStore
from harness.store.sessions import SessionStore
from harness.store.triggers import TriggerStore

TICK_S = 0.1
TICKS = 300  # chat runs: ~30 s, stopanywhere's figure
FAST_TICKS = 40  # ~4 s ("fast" in the user message)
BG_MODEL_S = 1.0  # bg run: the model-call pause before the first delta
BG_TICKS = 250  # then ~25 s of streaming — outlives the probe scenario
BG_TOOL_S = 8.0  # defer run: the long silent tool Stop must defer through
BG_TOOL_LEAD = 5  # spoken ticks before the tool_call
TRIGGER_LABEL = "BK-057 probe"
_ids = itertools.count(1)


class SlowAgent:
    """Interactive chat shape — stopanywhere_server's contract copy (no tool
    turn; BK-057's scenario needs no silent tool, step 4's `defer` adds one
    here when it does)."""

    def __init__(self) -> None:
        self.on_text_delta = lambda t: None
        self.on_tool_call = lambda n, a: None
        self.on_tool_result = lambda n, c, e: None
        self.on_thinking_delta = lambda t: None
        self.on_thinking_done = lambda: None
        self.on_truncated = lambda: None
        self.on_run_start = None
        self.on_model_call = None
        self.on_answer_complete = None
        self.last_run: dict | None = None

    def request_stop(self) -> bool:
        return True

    async def run_turn(self, session, user_input, **kwargs):
        if self.on_run_start is not None:
            self.on_run_start(f"probe-run-{next(_ids)}")
        await session.add_user(user_input)
        ticks = FAST_TICKS if "fast" in str(user_input) else TICKS
        said: list[str] = []
        try:
            for i in range(ticks):
                chunk = f"w{i} "
                said.append(chunk)
                self.on_text_delta(chunk)
                await asyncio.sleep(TICK_S)
        except asyncio.CancelledError:
            await asyncio.shield(session.add_assistant("".join(said)))
            raise
        said.append("END.")
        self.on_text_delta("END.")
        if self.on_answer_complete is not None:
            self.on_answer_complete()
        text = "".join(said)
        await session.add_assistant(text)
        return text


class SlowBgAgent:
    """Background (cron/watch) shape. The orchestrator's `_wire_live` has
    already installed the streaming hooks; `on_model_call` is deliberately
    FIRST after the user turn persists so `run_start` publishes at the
    first emit (BK-041 G2a's ordering, the real Agent's too). The fake
    bypasses agent.py's run_turn, so the pieces the probe measures come
    from here: the runs row (start/finish with agent.py's status rule)
    and the defer-while-a-tool-executes Stop rule."""

    def __init__(self, run_store: RunStore | None = None) -> None:
        self.on_text_delta = lambda t: None
        self.on_tool_call = lambda n, a: None
        self.on_tool_start = lambda n: None
        self.on_tool_result = lambda n, c, e: None
        self.on_thinking_delta = lambda t: None
        self.on_thinking_done = lambda: None
        self.on_truncated = lambda: None
        self.on_model_call = None
        self.on_answer_complete = None
        self.run_store = run_store
        self._tool_executing = False  # agent.py's _tool_executing
        self._stop_requested = False  # agent.py's deferred-Stop flag

    def request_stop(self) -> bool:
        # agent.py::request_stop verbatim in rule: a tool EXECUTING must not
        # be cancelled (its side effect would lose history + audit row) —
        # set the flag the loop checks once add_step persists, return False.
        if self._tool_executing:
            self._stop_requested = True
            return False
        return True

    async def run_turn(self, session, user_input, **kwargs):
        run_id = None
        if self.run_store is not None:  # agent.py::_open_run
            run_id = await self.run_store.start(
                session.id, model="probe-fake",
                trigger=str(kwargs.get("trigger") or "cron"),
                channel=str(kwargs.get("channel") or "web"),
                playbook=kwargs.get("playbook"),
            )
        status = "ok"
        await session.add_user(user_input)
        if self.on_model_call is not None:
            self.on_model_call()  # emits model_wait — the deferred run_start
        said: list[str] = []
        try:
            await asyncio.sleep(BG_MODEL_S)
            if "DEFER" in str(user_input):
                await self._tool_turn(session, said)
            else:
                for i in range(BG_TICKS):
                    chunk = f"w{i} "
                    said.append(chunk)
                    self.on_text_delta(chunk)
                    await asyncio.sleep(TICK_S)
        except asyncio.CancelledError:
            status = "cancelled"  # agent.py: Stop never finishes the row `ok`
            if said:
                await asyncio.shield(session.add_assistant("".join(said)))
            raise
        except Exception:
            status = "error"
            raise
        finally:
            if self.run_store is not None and run_id is not None:
                await self.run_store.finish(run_id, status, Usage(), 0.0)
        said.append("END.")
        self.on_text_delta("END.")
        if self.on_answer_complete is not None:
            self.on_answer_complete()
        text = "".join(said)
        await session.add_assistant(text)
        return text

    async def _tool_turn(self, session, said: list[str]) -> None:
        """BK-057's defer shape: the tool executes silently for BG_TOOL_S —
        a Stop inside this window defers (request_stop False, no cancel) and
        the turn raises only once add_step has persisted tool_use + result,
        agent.py's loop rule."""
        for i in range(BG_TOOL_LEAD):
            said.append(f"w{i} ")
            self.on_text_delta(f"w{i} ")
            await asyncio.sleep(TICK_S)
        call = ToolCall(id="probe-tool-1", name="probe_stuck_tool",
                        arguments={"why": "BK-057 defer"})
        self._tool_executing = True  # BEFORE the emit: a page can only see
        try:                          # the tool_call phase once deferral is armed
            self.on_tool_call(call.name, call.arguments)
            await asyncio.sleep(BG_TOOL_S)
        finally:
            self._tool_executing = False
        self.on_tool_result(call.name, "done: ok", False)
        # ONE unit, like agent.py: assistant tool_use + its tool_result, so
        # the deferred raise below can never strand a half-persisted step.
        await session.add_step("".join(said), [call],
                               [ToolResult(tool_call_id=call.id, content="done: ok",
                                           is_error=False)])
        said.clear()  # persisted with the step — agent.py clears _partial_text here
        if self._stop_requested:
            raise asyncio.CancelledError("stopped by user")


async def main() -> None:
    # Fixed scratch dir, wiped at start (SIGTERM skips exit hooks — see
    # stopanywhere_server's note). Separate from db-bk034: sibling probe
    # runs may run concurrently.
    tmp = Path(__file__).resolve().parents[3] / "scratch" / "smoothness_fixture" / "db-bk057"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    db = await Database.open(tmp / "probe.db")
    sessions = SessionStore(db)
    triggers = TriggerStore(db)
    run_store = RunStore(db)  # shared: the Gateway's GET /api/runs and the
    # bg fake's own start/finish (the fake bypasses agent.run_turn, so the
    # runs row BK-057 step 4 checks — `cancelled`, never a BK-014 orphan —
    # is written here exactly as agent.py would write it)
    waiter = ApprovalWaiter(ApprovalStore(db))
    bus = EventBus()  # THE bus: the fire-now route publishes here, the orchestrator consumes
    broadcaster = RunBroadcaster()
    bg_live = BgLive()

    # agentd.py:285-288 verbatim: every bg-run event tees BgLive then the
    # broadcaster — /messages' bg_live and /api/events see the same stream.
    def on_run_event(ev: dict) -> None:
        bg_live.observe(ev)
        broadcaster.publish(ev)

    orchestrator = Orchestrator(
        bus,
        sessions,
        background_agent_factory(lambda autonomy, **kw: SlowBgAgent(run_store)),  # agentd.py:295's wrapper
        waiter,
        efforts={"chat": "high", "cron": "max", "watch": "medium"},
        on_run_event=on_run_event,
        # slot_watcher stays None: no local model server behind a probe
        # (agentd passes None off the local lane too).
    )

    gw = Gateway(
        chat_effort="high",
        sessions=sessions,
        runs=run_store,
        approval_store=ApprovalStore(db),
        waiter=waiter,
        triggers=triggers,
        bus=bus,
        push=None,
        agent_factory=lambda autonomy, **kw: SlowAgent(),
        broadcaster=broadcaster,
        # agentd.py:327: the chat 409 reads the Orchestrator's OWN set, shared
        # by reference; bg_live is the tee's other half. background_runs is
        # the Orchestrator's OWN stop-handle dict, shared the same way —
        # POST /api/chat/{id}/stop stops a bg run through it (BK-057).
        background_sessions=orchestrator.background_sessions,
        background_runs=orchestrator.background_runs,
        bg_live=bg_live,
    )
    await triggers.add(
        kind="cron",
        spec="0 9 * * *",  # never fires during a probe; fire-now drives it
        playbook="Probe job: stream slowly so the BK-057 probe can open the "
                 "run's chat mid-run.",
        channel="web",
        autonomy="supervised",
        label=TRIGGER_LABEL,
    )
    if os.environ.get("PROBE_WEBUI"):
        gateway_app.WEBUI_DIR = Path(os.environ["PROBE_WEBUI"])
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    assert port != 8787
    print(f"PORT {port}", flush=True)
    asyncio.get_running_loop().create_task(orchestrator.run())
    server = uvicorn.Server(uvicorn.Config(create_app(gw), log_level="warning"))
    await server.serve(sockets=[sock])


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
