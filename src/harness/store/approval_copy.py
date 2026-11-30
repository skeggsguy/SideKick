"""Approval-surface copy: why a call parked, and what the gate is about.

Pure functions over a row's persisted fields (classification, tool,
gate_kind, gate_detail) plus the run's effective autonomy — split from
store/approvals.py so the store stays about storage. The card, the push and
the CLI prompt all read from here, so the wording can't drift between them.

gate_detail is the gate's own specifics, written by core/policy.py and
core/policy_envelope.py (keys per gate_kind):
  origin_change   {"origin", "host", "how": "moved" | "navigate"}
  ref_resolve     {"refs", "host", "page"?}
  egress_budget   {"used", "limit", "scope": "turn" | "delegation",
                   "block"? (turn scope, BK-058: calls an approval grants;
                   rows saved before the block grant lack it — they must not
                   be promised one)}
  new_destination {"host"}
Hosts come from page URLs (page-influenced): surfaces render them as text
only, and none of this ever reaches the model. Every helper degrades to the
generic copy when the detail is missing (rows from before migration 016).
"""

from __future__ import annotations

from ..core.policy import (
    ALWAYS_ASK_TOOLS,
    GATE_EGRESS_BUDGET,
    GATE_INTERNAL_PROBE,
    GATE_NEW_DESTINATION,
    GATE_ORIGIN_CHANGE,
    GATE_REF_RESOLVE,
    GATE_SECRET_READ,
)


def gate_view(
    gate_kind: str | None, detail: dict | None
) -> tuple[str | None, dict[str, str] | None]:
    """(title, fields) for a gate-parked approval: a plain-English title that
    replaces the bare tool name on the card, and labeled rows naming what the
    gate is about. (None, None) when there is nothing specific to say."""
    d = detail or {}
    if gate_kind == GATE_ORIGIN_CHANGE and d.get("host"):
        if d.get("how") == "navigate":
            return "Browser task wants to open another site", {
                "approved for": str(d.get("origin", "?")),
                "wants to open": str(d["host"]),
            }
        return "Browser task moved to another site", {
            "approved for": str(d.get("origin", "?")),
            "now on": str(d["host"]),
        }
    if gate_kind == GATE_REF_RESOLVE and d.get("host"):
        fields = {"saved details": str(d.get("refs", "?")), "on": str(d["host"])}
        if d.get("page"):
            fields["inside page"] = str(d["page"])
        return "Fill your saved details on a new site", fields
    if gate_kind == GATE_EGRESS_BUDGET and "used" in d:
        if d.get("scope") == "delegation":
            return "Browser task used its action budget", {
                "actions used": f"{d['used']} of {d.get('limit', '?')}",
            }
        fields = {"outbound calls": f"{d['used']} of {d.get('limit', '?')} this turn"}
        grant = _grant_line(d)
        if grant:
            fields["if approved"] = grant
        return "Outbound request limit reached", fields
    if gate_kind == GATE_NEW_DESTINATION and d.get("host"):
        return "First visit to a new site", {"site": str(d["host"])}
    return None, None


def gate_summary(title: str | None, fields: dict[str, str] | None) -> str | None:
    """One lock-screen line from gate_view's output, or None without a title:
    'Browser task moved to another site — approved for a.com; now on b.com'."""
    if not title:
        return None
    rows = "; ".join(f"{k} {v}" for k, v in (fields or {}).items())
    return f"{title} — {rows}" if rows else title


def _asks_again_at(d: dict) -> int | None:
    """Where a turn-scope budget gate re-prompts after an approval: the
    EFFECTIVE limit plus one block (BK-058). None unless the row carries both
    numbers."""
    block, limit = d.get("block"), d.get("limit")
    if isinstance(block, int) and isinstance(limit, int):
        return limit + block
    return None


def _grant_line(d: dict) -> str | None:
    """The turn-scope budget card's "if approved" row: what the approval buys
    (BK-058 block grant). Rows written before the grant existed carry no
    "block" key and get None — promising a block to an engine that never
    granted one would be a lie — and the kill switch (budget 0 ⇒ block 0)
    promises only the single call it in fact runs."""
    block = d.get("block")
    if not isinstance(block, int):
        return None
    if block <= 0:
        return "runs this call only — asks again on the next"
    asks = _asks_again_at(d)
    line = f"grants the next {block} outbound calls"
    if asks is not None:
        line += f" — asks again at {asks}"
    return line


def _origin_change_copy(d: dict) -> str:
    origin, host = d.get("origin"), d.get("host")
    if not (origin and host):
        return (
            "The browser task you approved was scoped to one site; the page is "
            "now on a different one, so continuing needs your OK."
        )
    if d.get("how") == "navigate":
        return (
            f"The browser task you approved was limited to {origin}. It now "
            f"wants to open {host}. Approving lets it go there and keep "
            "working until the task finishes."
        )
    return (
        f"The browser task you approved was limited to {origin}. A link or "
        f"redirect took the page to {host}. Approving lets the task keep "
        f"working on {host} until it finishes."
    )


def _ref_resolve_copy(d: dict) -> str:
    if d.get("host"):
        where = d["host"]
        if d.get("page"):
            where += f" (a form embedded in {d['page']})"
        return (
            f"Sidekick wants to fill your saved {d.get('refs', 'details')} on "
            f"{where} for the first time. The value is inserted mechanically "
            "and never shown to the model."
        )
    return (
        "Sidekick wants to fill one of your saved contact details "
        "(email/phone) on this site for the first time. The value is "
        "inserted mechanically and never shown to the model."
    )


def _read_only_copy(gate_kind: str | None, d: dict) -> str:
    """Why a READ_ONLY call parked: only an egress gate can do that."""
    if gate_kind == GATE_SECRET_READ:
        return (
            "Sidekick read a secret-shaped file earlier this turn, so "
            "outbound web requests are paused for your OK "
            "(anti-exfiltration guard)."
        )
    if gate_kind == GATE_INTERNAL_PROBE:
        return (
            "Sidekick tried to reach a private/internal network address "
            "earlier this turn, so outbound web requests are paused for "
            "your OK (anti-exfiltration guard)."
        )
    if gate_kind == GATE_NEW_DESTINATION:
        site = d.get("host") or "This site"
        return (
            f"{site} wasn't named by you and wasn't surfaced by a "
            "search this session, so the first visit needs your OK "
            "(anti-exfiltration guard)."
        )
    # Pre-migration rows have no gate_kind — say only what is known.
    return "An outbound-request guard paused this call for your OK."


def _budget_copy(d: dict) -> str:
    if d.get("scope") == "delegation":
        return (
            f"The browser task you approved has used all {d.get('limit', 'its')} "
            "page actions it was given. Each further page load, click or "
            "typed entry needs your OK."
        )
    block = d.get("block")
    if isinstance(block, int) and block > 0:
        asks = _asks_again_at(d)
        again = f" and asks again at {asks}" if asks is not None else ""
        return (
            f"This run hit the per-turn limit on outbound web calls "
            f"({d.get('used', '?')} made so far). Approving grants the next "
            f"{block} outbound calls without asking{again} — one approval "
            "buys a block, never the rest of the turn (a volume guard — "
            "long research runs can legitimately hit it)."
        )
    if block == 0:
        # Kill switch (HARNESS_EGRESS_BUDGET=0): the block is 0, so every
        # call past the limit keeps prompting.
        return (
            "This run hit the per-turn limit on outbound web calls, so "
            "approving runs this call and every further request needs your "
            "OK (block grants are switched off — a volume guard)."
        )
    # Rows written before the block grant: that engine did prompt on every
    # call, so the old wording stays true for them.
    return (
        "This run hit the per-turn limit on outbound web calls, so "
        "each further request needs your OK (a volume guard — long "
        "research runs can legitimately hit it)."
    )


def why_gated(
    classification: str | None,
    autonomy: str,
    tool: str | None = None,
    gate_kind: str | None = None,
    gate_detail: dict | None = None,
) -> str:
    """Human explanation of why this call parked an approval instead of
    auto-running. A READ_ONLY approval row can only come from an egress gate
    (the sole approver path for READ_ONLY in core/policy.py — everything else
    read-only auto-runs); WHICH gate is the persisted gate_kind, and
    gate_detail names its specifics. The rest follows from tool +
    classification + the run's effective autonomy."""
    d = gate_detail or {}
    if tool in ALWAYS_ASK_TOOLS:
        return (
            "Schedule changes always ask — Sidekick is editing its own future "
            "jobs (and their permissions), so you review every one. They're "
            "never blocked outright, so a job can propose rescheduling itself."
        )
    # Delegation-envelope boundaries arrive on OUTWARD (click/type) and
    # READ_ONLY (snapshot) rows alike, so the gate_kind checks come BEFORE the
    # classification copy — the boundary is why the call parked, not the class.
    # The envelope's budget gate parks OUTWARD clicks too, hence its slot here.
    if gate_kind == GATE_ORIGIN_CHANGE:
        return _origin_change_copy(d)
    if gate_kind == GATE_REF_RESOLVE:
        return _ref_resolve_copy(d)
    if gate_kind == GATE_EGRESS_BUDGET:
        return _budget_copy(d)
    if classification == "READ_ONLY":
        return _read_only_copy(gate_kind, d)
    if classification == "OUTWARD":
        return (
            "This leaves your accounts and can't be undone by Sidekick. Sends "
            "always need your OK and can never be made automatic."
        )
    if classification == "DESTRUCTIVE":
        return "This permanently removes something. It always asks, and never runs unattended."
    if classification == "MUTATING_LOCAL":
        if autonomy == "interactive":
            return "This changes something in your account and isn't on your always-allow list."
        if autonomy == "autonomous":
            return (
                "This tool isn't on your always-allow list, so even this "
                "autonomous job pauses it for your review."
            )
        return (
            "Unattended runs pause every change for your review — even "
            "'always allowed' tools — because whatever triggered the run "
            "(an email, a schedule) could be attacker-influenced."
        )
    return ""  # NULL / unknown classification (pre-migration rows): omit the line
