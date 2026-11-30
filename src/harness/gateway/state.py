"""The Gateway composition dataclass — everything the routes need.

Lives apart from app.py so the route modules can type-hint it without
importing the app (which imports them). Composed by agentd; tests import it
via app.py's re-export.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from .routes.chat_run import ChatRun

from ..core.agent import Agent
from ..core.approvals import ApprovalWaiter
from ..core.events import EventBus
from ..core.naming import SessionNamer
from ..core.orchestrator import BackgroundRun
from ..memory import MemoryStore
from ..store.approvals import ApprovalStore
from ..store.audit import AllowlistStore
from ..store.client_config import ClientConfigStore
from ..store.runs import RunStore
from ..store.sessions import SessionStore
from ..store.triggers import TriggerStore
from .broadcast import RunBroadcaster
from .live import BgLive
from .model_status import SlotClaims
from .preview import ApprovalPreviews
from .push import PushService
from .stt import WhisperTranscriber

#: Chats that may stream at once. inkling runs -np 4 (3 people slots + the
#: utility lane), so with the orchestrator's 2 background runs
#: (MAX_CONCURRENT_RUNS) live a chat can wait for a slot (the status row reads busy). Sonnet chats count too — the cap bounds RAM and tool load,
#: not just slots.
DEFAULT_MAX_CHATS = 3


def max_chats_from_env() -> int:
    """HARNESS_MAX_CHATS, else the default. A bad value fails agentd's startup
    naming the variable — a typo must not silently become the default, and
    0 would refuse every chat."""
    raw = os.environ.get("HARNESS_MAX_CHATS", "").strip()
    if not raw:
        return DEFAULT_MAX_CHATS
    try:
        value = int(raw)
    except ValueError as e:
        raise ValueError(f"HARNESS_MAX_CHATS must be a whole number, got {raw!r}") from e
    if value < 1:
        raise ValueError(f"HARNESS_MAX_CHATS must be at least 1, got {value}")
    return value


def _cap_copy(cap: int) -> str:
    if cap == 1:
        return "1 chat is already running — wait for it to finish or stop it."
    return f"{cap} chats are already running — wait for one to finish or stop one."


@dataclass
class Gateway:
    """Everything the routes need, composed by agentd."""

    sessions: SessionStore
    runs: RunStore
    approval_store: ApprovalStore
    waiter: ApprovalWaiter
    triggers: TriggerStore
    bus: EventBus
    push: PushService
    #: Builds the agent for one run. The daemon's factory also accepts a
    #: chat_model="sonnet" keyword (opt-in Sonnet chat turns); background
    #: callers (orchestrator, catalog snapshot) never pass it — those runs are
    #: always local.
    agent_factory: Callable[..., Agent]
    #: The chat area's level (effort.json → areas.chat; agentd passes it). A
    #: local web chat that names no effort runs at it, and /api/health hands it
    #: to the picker. Required: the local lane has no default level.
    chat_effort: str
    memory: MemoryStore | None = None
    #: Last-seen client timezone is written here by /api/client/timezone and read
    #: by the in-process timezone tools (None disables the endpoint's persist).
    client_config: ClientConfigStore | None = None
    #: Live event hub for background runs (None disables /api/events).
    broadcaster: RunBroadcaster | None = None
    #: Allowlist store — backs the Tools-Security screen's standing grants.
    allowlist: AllowlistStore | None = None
    #: Immutable tool catalog snapshotted at startup ([{name, description,
    #: classification, remote}]); classifications never change at runtime, so
    #: GET /api/tools serves this instead of building an Agent per request.
    tool_catalog: list[dict] | None = None
    #: Names user-initiated chats from their first message (None disables it).
    namer: SessionNamer | None = None
    #: The daemon's externally-reachable base URL (HARNESS_PUBLIC_URL, e.g. the
    #: tailnet `https://<host>.ts.net`). Required for the in-app OAuth redirect;
    #: when None, /api/oauth/{vendor}/start returns 503.
    public_url: str | None = None
    #: LIVE resolver registry for approval previews (gateway/preview.py) —
    #: dispatches adapted READ_ONLY MCP tools + the trigger store to fetch
    #: what a pending call's opaque ids refer to. None degrades every
    #: approval modal to raw args.
    previews: ApprovalPreviews | None = None
    #: In-process Whisper dictation; None (HARNESS_STT=off) 503s /api/transcribe.
    stt: WhisperTranscriber | None = None
    #: Live interactive chat runs by session id. Triple duty: the 409 guard
    #: against concurrent turns on one session, the strong reference that keeps
    #: a detached run's task alive, and the `active` flag on /api/sessions.
    active_chats: dict[str, asyncio.Task] = field(default_factory=dict)
    #: The ChatRun handle for each live chat (session id -> ChatRun), read by
    #: POST /api/chat/{id}/stop for the agent reference and the answer-complete
    #: flag. Kept beside active_chats rather than replacing its value type,
    #: which several call sites already read as a Task.
    chat_runs: dict[str, ChatRun] = field(default_factory=dict)
    #: Session ids a background (cron/watcher) run is writing right now —
    #: agentd passes the Orchestrator's OWN set, shared by reference. Those
    #: runs never enter active_chats, so busy_reason() reads this too. Stays
    #: off the `active` flag deliberately: resume logic branches on it and a
    #: background run has no event ring to join.
    background_sessions: set[str] = field(default_factory=set)
    #: Stop handles for live background runs (session id -> BackgroundRun) —
    #: agentd passes the Orchestrator's OWN dict, shared by reference like
    #: background_sessions above. POST /api/chat/{id}/stop reads it: a bg run
    #: registers in neither active_chats nor chat_runs, so this registry is
    #: the only way in (BK-057).
    background_runs: dict[str, BackgroundRun] = field(default_factory=dict)
    #: Start time + current phase of each live background run, fed by the
    #: orchestrator's run events (agentd tees them here) — /messages' bg_live.
    bg_live: BgLive = field(default_factory=BgLive)
    #: The local lane's llama.cpp base URL (HARNESS_LOCAL_URL) — always set
    #: (the harness is fully local). Enables the /slots SlotWatcher; Sonnet
    #: chat turns skip it (their tokens don't ride the local server).
    local_url: str | None = None
    #: Which /slots task is whose, shared by every chat turn's SlotWatcher and
    #: (agentd passes the same object) the orchestrator's bg-run watchers.
    slot_claims: SlotClaims = field(default_factory=SlotClaims)
    #: The opt-in Sonnet chat option is available (ANTHROPIC_API_KEY is set).
    #: Gates the web UI's Sonnet dropdown entry; a request for Sonnet without
    #: it is a 422. Nothing else consults the key.
    sonnet_available: bool = False
    #: HARNESS_USER_NAME, for the web UI greeting (None = greet without a name).
    user_name: str | None = None
    #: How many chat runs may be live at once (HARNESS_MAX_CHATS); the next
    #: send 409s with copy naming the cap — it never queues silently.
    max_chats: int = DEFAULT_MAX_CHATS

    def busy_reason(self, session_id: str | None) -> str | None:
        """The 409 copy when a new chat turn must not start on this session,
        else None. A second writer on a live session keeps its own
        Session._next_idx, so the two collide on messages.idx: a live chat
        turn (no cancel-on-disconnect, so a resend could overlap it) or a
        background run that owns the session (the 2026-10-25 cron death).
        Any NEW entry point that resumes/writes a session must check this.

        Then the global cap: a turn on any other session (or a new chat) is
        refused once max_chats chat runs are live. The per-session reasons
        come first — a resend on a running chat is refused for that, not the
        cap. Background runs never count; the orchestrator caps its own."""
        if session_id:
            live = self.active_chats.get(session_id)
            if live is not None and not live.done():
                return "Sidekick is still finishing the last reply — try again in a moment."
            if session_id in self.background_sessions:
                return (
                    "A scheduled run is still working in this chat — "
                    "try again when it finishes."
                )
        running = sum(1 for t in self.active_chats.values() if not t.done())
        if running >= self.max_chats:
            return _cap_copy(self.max_chats)
        return None
