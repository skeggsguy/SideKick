"""Multi-chat probe server: the REAL gateway app (create_app, default HARNESS cap = 3) over a scratch
DB with a slow fake agent, on an ephemeral 127.0.0.1 port — never agentd's 8787. Hand-mirror of
agentd's wiring, like stopanywhere_server.py (change both together). `uv run python` only.
Prints `PORT <n>`. A message containing `n=<N>` streams N words at one per TICK_S (default 600 =
60 s), the cancel path persists the partial like the real Agent. PROBE_WEBUI=<dir> serves another UI."""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import socket
import sys
from pathlib import Path

import uvicorn

import harness.gateway.app as gateway_app
import harness.gateway.routes.chat_run as chat_run
from harness.core.approvals import ApprovalWaiter
from harness.core.events import EventBus
from harness.gateway.app import Gateway, create_app
from harness.gateway.broadcast import RunBroadcaster
from harness.store.approvals import ApprovalStore
from harness.store.db import Database
from harness.store.runs import RunStore
from harness.store.sessions import SessionStore
from harness.store.triggers import TriggerStore
from stopanywhere_server import SlowAgent

TICK_S = 0.1


class NAgent(SlowAgent):
    async def run_turn(self, session, user_input, **kwargs):
        m = re.search(r"n=(\d+)", str(user_input))
        ticks = int(m.group(1)) if m else 600
        tag = (re.search(r"tag=(\w+)", str(user_input)) or [None, "x"])[1]
        if self.on_run_start is not None:
            self.on_run_start(f"probe-run-{tag}")
        await session.add_user(user_input)
        said: list[str] = []
        try:
            for i in range(ticks):
                chunk = f"{tag}{i} "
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
        await session.add_assistant("".join(said))
        return "".join(said)


async def main() -> None:
    tmp = Path(__file__).resolve().parents[3] / "scratch" / "smoothness_fixture" / "db-multichat"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    db = await Database.open(tmp / "probe.db")
    gw = Gateway(
        chat_effort="high",
        sessions=SessionStore(db), runs=RunStore(db), approval_store=ApprovalStore(db),
        waiter=ApprovalWaiter(ApprovalStore(db)), triggers=TriggerStore(db), bus=EventBus(), push=None,
        agent_factory=lambda autonomy, **kw: NAgent(), broadcaster=RunBroadcaster(),
    )
    chat_run.CHAT_HEARTBEAT_S = 1.0
    if os.environ.get("PROBE_WEBUI"):
        gateway_app.WEBUI_DIR = Path(os.environ["PROBE_WEBUI"])
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    assert port != 8787
    print(f"PORT {port}", flush=True)
    await uvicorn.Server(uvicorn.Config(create_app(gw), log_level="warning")).serve(sockets=[sock])


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
