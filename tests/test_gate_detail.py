"""Gate detail: a gate-parked approval names its specifics end to end.

Reported 2026-11-09: a browser_delegate origin-change approval reached the
card as "read · browser_snapshot · No arguments." plus a generic "scoped to
one site" line — neither site named. Policy now hands the approver the gate's
specifics (gate_detail), the store persists them (migration 016), and
store/approval_copy.py turns them into the card's title, rows and
explanation; the push and CLI read the same copy.
"""

from __future__ import annotations

from harness.core.egress import EgressLedger
from harness.core.envelope import DelegationEnvelope
from harness.core.policy import (
    GATE_EGRESS_BUDGET,
    GATE_NEW_DESTINATION,
    GATE_ORIGIN_CHANGE,
    GATE_REF_RESOLVE,
    ActionClass,
    PolicyEngine,
    TurnContext,
)
from harness.gateway.agentd import make_on_pending
from harness.gateway.broadcast import RunBroadcaster
from harness.store.approval_copy import gate_summary, gate_view, why_gated
from harness.store.approvals import ApprovalStore
from harness.store.runs import RunStore


def _recorder(answer: str = "yes"):
    calls: list[tuple[str, str | None, dict | None]] = []

    async def approve(tool, args, classification, gate_kind=None, gate_detail=None):
        calls.append((tool, gate_kind, gate_detail))
        return answer

    approve.calls = calls
    return approve


def _envelope_engine(tab_host, *, budget=40, refs=frozenset(), element_host=None):
    env = DelegationEnvelope(
        origin="camperchamp.com.au", task="quote", budget=budget, refs=refs
    )
    policy = PolicyEngine(
        envelope=env,
        tab_host_fn=lambda: tab_host,
        element_host_fn=(lambda h: element_host) if element_host else None,
    )
    policy.approver = _recorder()
    return policy


# --- policy hands the approver the specifics ----------------------------------


async def test_tab_drift_detail_names_both_hosts():
    """The reported case: a click redirected the tab off-origin, and the next
    call (a no-arg snapshot) hit the boundary."""
    policy = _envelope_engine("book.camperchamp.com")
    await policy.check("browser_snapshot", {}, ActionClass.READ_ONLY)
    assert policy.approver.calls == [(
        "browser_snapshot",
        GATE_ORIGIN_CHANGE,
        {"origin": "camperchamp.com.au", "host": "book.camperchamp.com", "how": "moved"},
    )]


async def test_off_origin_navigate_detail_names_target():
    policy = _envelope_engine(None)
    await policy.check(
        "browser_navigate", {"url": "https://other.test/x"}, ActionClass.OUTWARD
    )
    assert policy.approver.calls[-1][2] == {
        "origin": "camperchamp.com.au", "host": "other.test", "how": "navigate",
    }


async def test_delegation_budget_detail_counts_actions():
    policy = _envelope_engine("camperchamp.com.au", budget=5)
    await policy.check(
        "browser_click", {"handle": "e1"}, ActionClass.OUTWARD,
        context=TurnContext(action_calls=5),
    )
    assert policy.approver.calls[-1][1:] == (
        GATE_EGRESS_BUDGET, {"used": 5, "limit": 5, "scope": "delegation"},
    )


async def test_ref_detail_names_frame_and_page():
    policy = _envelope_engine(
        "camperchamp.com.au", refs=frozenset({"email", "phone"}),
        element_host="pay.example",
    )
    await policy.check(
        "browser_type", {"handle": "e3", "text": "{phone} {email}"}, ActionClass.OUTWARD
    )
    assert policy.approver.calls[-1][1:] == (
        GATE_REF_RESOLVE,
        {"refs": "email, phone", "host": "pay.example", "page": "camperchamp.com.au"},
    )


async def test_egress_gates_pass_detail():
    policy = PolicyEngine(egress_budget=3)
    policy.approver = _recorder()
    ctx = TurnContext(ledger=EgressLedger())
    await policy.check(
        "web_fetch", {"url": "https://evil.test/x"}, ActionClass.READ_ONLY, context=ctx
    )
    assert policy.approver.calls[-1][1:] == (GATE_NEW_DESTINATION, {"host": "evil.test"})

    ctx.egress_calls = 3
    await policy.check("web_search", {"query": "q"}, ActionClass.READ_ONLY, context=ctx)
    # BK-058: "block" rides in the detail so the persisted row's copy can name
    # the grant — limit alone can't (80 is a 40+40 effective limit OR an
    # ungranted 80 budget, and the card must not guess which).
    assert policy.approver.calls[-1][1:] == (
        GATE_EGRESS_BUDGET, {"used": 3, "limit": 3, "scope": "turn", "block": 3},
    )


async def test_taint_gates_carry_no_detail():
    policy = PolicyEngine()
    policy.approver = _recorder()
    ctx = TurnContext(ledger=EgressLedger(), secret_read=True)
    await policy.check("web_search", {"query": "q"}, ActionClass.READ_ONLY, context=ctx)
    assert policy.approver.calls[-1][2] is None


# --- the copy names them ------------------------------------------------------

MOVED = {"origin": "camperchamp.com.au", "host": "book.camperchamp.com", "how": "moved"}


def test_origin_change_view_and_copy_name_the_sites():
    title, fields = gate_view(GATE_ORIGIN_CHANGE, MOVED)
    assert title == "Browser task moved to another site"
    assert fields == {"approved for": "camperchamp.com.au", "now on": "book.camperchamp.com"}
    why = why_gated("READ_ONLY", "supervised", "browser_snapshot", GATE_ORIGIN_CHANGE, MOVED)
    assert "limited to camperchamp.com.au" in why
    assert "book.camperchamp.com" in why
    assert "until it finishes" in why
    assert gate_summary(title, fields) == (
        "Browser task moved to another site — approved for camperchamp.com.au; "
        "now on book.camperchamp.com"
    )


def test_navigate_origin_change_says_wants_to_open():
    nav = {**MOVED, "how": "navigate", "host": "other.test"}
    title, fields = gate_view(GATE_ORIGIN_CHANGE, nav)
    assert title == "Browser task wants to open another site"
    assert fields["wants to open"] == "other.test"
    assert "wants to open other.test" in why_gated(
        "OUTWARD", "supervised", "browser_navigate", GATE_ORIGIN_CHANGE, nav
    )


def test_missing_detail_degrades_to_generic_copy():
    """Rows from before migration 016 keep the old wording and no title."""
    for kind in (GATE_ORIGIN_CHANGE, GATE_REF_RESOLVE, GATE_EGRESS_BUDGET, GATE_NEW_DESTINATION):
        assert gate_view(kind, None) == (None, None)
    assert "scoped to one site" in why_gated(
        "READ_ONLY", "supervised", "browser_snapshot", GATE_ORIGIN_CHANGE
    )
    assert gate_summary(None, None) is None


def test_delegation_budget_copy_wins_over_outward_copy():
    """The envelope budget parks OUTWARD clicks: the reason is the budget, not
    'this leaves your accounts'."""
    d = {"used": 45, "limit": 45, "scope": "delegation"}
    why = why_gated("OUTWARD", "supervised", "browser_click", GATE_EGRESS_BUDGET, d)
    assert "all 45 page actions" in why
    assert "leaves your accounts" not in why
    assert gate_view(GATE_EGRESS_BUDGET, d) == (
        "Browser task used its action budget", {"actions used": "45 of 45"}
    )


# --- BK-058: turn-scope budget copy names the block grant ----------------------
#
# Approving a turn-scope budget call grants the next `block` calls (BK-058), so
# every turn-scope surface must say what an approval BUYS and where the gate
# re-prompts. Delegation-scope copy above is deliberately untouched: that
# budget never widens, and a delegation card promising "grants the next 40"
# would be a lie.


def test_turn_budget_card_names_the_grant_at_the_first_boundary():
    first = {"used": 40, "limit": 40, "scope": "turn", "block": 40}
    title, fields = gate_view(GATE_EGRESS_BUDGET, first)
    assert title == "Outbound request limit reached"
    assert fields["outbound calls"] == "40 of 40 this turn"
    assert fields["if approved"] == (
        "grants the next 40 outbound calls — asks again at 80"
    )
    why = why_gated("READ_ONLY", "supervised", "web_search", GATE_EGRESS_BUDGET, first)
    assert "grants the next 40 outbound calls" in why
    assert "asks again at 80" in why
    assert "never the rest of the turn" in why
    # The push line (gate_summary) carries the grant too.
    assert "asks again at 80" in gate_summary(title, fields)


def test_granted_limit_reads_against_the_effective_limit():
    """A row parked after a grant: used/limit sit on the EFFECTIVE limit
    (80 = 40 budget + 40 granted), so the copy must not restate 80 as the
    run's budget — it names the block and the next re-prompt point, 120."""
    granted = {"used": 80, "limit": 80, "scope": "turn", "block": 40}
    title, fields = gate_view(GATE_EGRESS_BUDGET, granted)
    assert fields["outbound calls"] == "80 of 80 this turn"
    assert fields["if approved"] == (
        "grants the next 40 outbound calls — asks again at 120"
    )
    why = why_gated("READ_ONLY", "supervised", "web_search", GATE_EGRESS_BUDGET, granted)
    assert "grants the next 40 outbound calls" in why
    assert "asks again at 120" in why
    assert "limit of 80" not in why  # 80 is not the run's budget


def test_kill_switch_copy_promises_no_block():
    """HARNESS_EGRESS_BUDGET=0 ⇒ block of 0: approving runs one call and
    every call after it prompts. The copy must not promise a block of 0."""
    d = {"used": 2, "limit": 2, "scope": "turn", "block": 0}
    _, fields = gate_view(GATE_EGRESS_BUDGET, d)
    assert fields["if approved"] == "runs this call only — asks again on the next"
    why = why_gated("READ_ONLY", "interactive", "web_fetch", GATE_EGRESS_BUDGET, d)
    assert "every further request needs your OK" in why
    assert "grants the next" not in why


def test_rows_without_block_key_degrade_without_a_promise():
    """A row written before the grant existed (no "block" key) must not
    promise a block the engine behind it never granted."""
    d = {"used": 40, "limit": 40, "scope": "turn"}
    _, fields = gate_view(GATE_EGRESS_BUDGET, d)
    assert "if approved" not in fields
    assert fields["outbound calls"] == "40 of 40 this turn"
    why = why_gated("READ_ONLY", "interactive", "web_fetch", GATE_EGRESS_BUDGET, d)
    assert "per-turn limit" in why
    assert "each further request needs your OK" in why
    assert "grants the next" not in why


async def test_grant_copy_reaches_the_card_rows_and_push(db):
    """The persisted row's gate_fields/why_gated carry the grant — the card,
    the lock-screen push and the CLI prompt all read these derived fields."""
    store = ApprovalStore(db)
    aid = await store.create(
        None, "web_search", {"query": "q"}, "READ_ONLY",
        gate_kind=GATE_EGRESS_BUDGET,
        gate_detail={"used": 40, "limit": 40, "scope": "turn", "block": 40},
    )
    a = {x.id: x for x in await store.pending()}[aid]
    assert a.gate_fields["if approved"] == (
        "grants the next 40 outbound calls — asks again at 80"
    )
    assert "grants the next 40 outbound calls" in a.why_gated
    push = _FakePush()
    await make_on_pending(push, store, RunBroadcaster())(
        aid, "web_search", {"query": "q"}, ActionClass.READ_ONLY
    )
    assert "asks again at 80" in push.sent[0]


def test_ref_and_destination_copy_name_the_site():
    ref = {"refs": "email", "host": "pay.example", "page": "shop.example"}
    assert "your saved email on pay.example (a form embedded in shop.example)" in why_gated(
        "OUTWARD", "supervised", "browser_type", GATE_REF_RESOLVE, ref
    )
    assert gate_view(GATE_REF_RESOLVE, ref)[1] == {
        "saved details": "email", "on": "pay.example", "inside page": "shop.example",
    }
    assert why_gated(
        "READ_ONLY", "interactive", "web_fetch", GATE_NEW_DESTINATION, {"host": "evil.test"}
    ).startswith("evil.test wasn't named by you")


# --- persisted and served -----------------------------------------------------


async def test_store_round_trips_detail_into_title_fields_and_why(db):
    run = await RunStore(db).start(None, "test-model", trigger="browser:parent")
    store = ApprovalStore(db)
    aid = await store.create(
        run, "browser_snapshot", {}, "READ_ONLY",
        gate_kind=GATE_ORIGIN_CHANGE, gate_detail=MOVED,
    )
    plain = await store.create(run, "edit_file", {"path": "x"}, "MUTATING_LOCAL")

    pending = {a.id: a for a in await store.pending()}
    a = pending[aid]
    assert a.gate_detail == MOVED
    assert a.gate_title == "Browser task moved to another site"
    assert a.gate_fields["now on"] == "book.camperchamp.com"
    assert "book.camperchamp.com" in a.why_gated
    assert pending[plain].gate_detail is None and pending[plain].gate_title is None

    await store.resolve(aid, "approved")
    hist = {h["id"]: h for h in await store.history()}
    assert hist[aid]["gate_title"] == "Browser task moved to another site"
    assert hist[aid]["gate_fields"] == {
        "approved for": "camperchamp.com.au", "now on": "book.camperchamp.com",
    }
    assert "book.camperchamp.com" in hist[aid]["why_gated"]


async def test_non_object_detail_degrades_to_generic(db):
    store = ApprovalStore(db)
    aid = await store.create(
        None, "browser_snapshot", {}, "READ_ONLY", gate_kind=GATE_ORIGIN_CHANGE
    )
    await db.conn.execute(
        "UPDATE approvals SET gate_detail = ? WHERE id = ?", ('["x"]', aid)
    )
    got = await store.get(aid)
    assert got.gate_detail is None and got.gate_title is None


class _FakePush:
    def __init__(self):
        self.sent = []

    async def notify_all(self, title, body, url="/"):
        self.sent.append(body)


async def test_push_body_names_the_gate_not_the_tool(db):
    store = ApprovalStore(db)
    aid = await store.create(
        None, "browser_snapshot", {}, "READ_ONLY",
        gate_kind=GATE_ORIGIN_CHANGE, gate_detail=MOVED,
    )
    push = _FakePush()
    await make_on_pending(push, store, RunBroadcaster())(
        aid, "browser_snapshot", {}, ActionClass.READ_ONLY
    )
    assert push.sent == [
        "Browser task moved to another site — approved for camperchamp.com.au; "
        "now on book.camperchamp.com"
    ]
