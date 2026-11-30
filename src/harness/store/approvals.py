"""Deferred approvals: the durable half of headless approval gating.

A supervised run that hits a gated action writes a pending row here and
pauses; the web UI lists pending rows and resolves them. The in-memory
wait/wake lives in core/approvals.py — this store is only the record.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass

from .approval_copy import gate_view, why_gated
from .db import Database, utcnow

__all__ = ["Approval", "ApprovalStore", "derive_source", "why_gated"]


@dataclass
class Approval:
    id: str
    run_id: str | None
    tool: str
    args: dict
    status: str  # pending | approved | denied | expired
    created_at: str
    resolved_at: str | None
    classification: str | None = None  # NULL for pre-migration rows
    #: The owning run's session (joined from `runs`, NULL when run_id is NULL or
    #: predates a run). Lets the web chat surface the approval inline for the
    #: conversation on screen.
    session_id: str | None = None
    #: Utility-model forecast P(user approves), written fire-and-forget while
    #: the row waits (core/prediction.py). NULL = not captured.
    predicted_p: float | None = None
    #: Which egress gate parked a READ_ONLY call (policy GATE_* constant:
    #: secret_read | internal_probe | egress_budget | new_destination).
    #: NULL for classification-gated rows and pre-migration rows.
    gate_kind: str | None = None
    #: The gate's specifics as written by policy (hosts, counts — key shapes
    #: in store/approval_copy.py). NULL wherever gate_kind is, and on taints.
    gate_detail: dict | None = None
    #: Derived at read time from runs.trigger (+ the cron trigger row when it
    #: still exists) — never persisted. chat | scheduled | watch | delegate |
    #: unknown, plus the human label and the "why did this park" explanation
    #: the approval UI shows.
    source_kind: str | None = None
    source_label: str | None = None
    why_gated: str | None = None
    #: Derived from gate_kind + gate_detail (approval_copy.gate_view) — never
    #: persisted: a plain-English card title and the rows naming the gate's
    #: specifics. None when the gate has nothing specific to say.
    gate_title: str | None = None
    gate_fields: dict | None = None


def derive_source(
    run_trigger: str | None,
    trigger_label: str | None,
    trigger_autonomy: str | None,
) -> tuple[str, str, str]:
    """(source_kind, source_label, effective_autonomy) from a run's trigger.

    Pure so the copy is unit-testable. Watch runs are always SUPERVISED and
    never match the triggers join (their trigger is 'watch:<name>', not a
    trigger-row id), so their autonomy/label are static here. Cron autonomy
    MUST come from the joined triggers.autonomy — a cron trigger can be
    autonomous, and mislabeling it changes the why_gated copy.
    """
    if run_trigger is None:
        return "unknown", "Origin unknown (run record missing)", "supervised"
    if run_trigger == "user":
        return "chat", "You asked for this in chat", "interactive"
    if run_trigger.startswith("cron:"):
        label = f"Scheduled run — {trigger_label}" if trigger_label else "Scheduled run"
        return "scheduled", label, trigger_autonomy or "supervised"
    if run_trigger.startswith("watch:"):
        watcher = run_trigger.removeprefix("watch:")
        if watcher == "gmail":
            label = (
                "Triggered by an incoming email — content Sidekick read "
                "may have influenced this request"
            )
        else:
            label = f"Triggered by a background watcher ({watcher})"
        return "watch", label, "supervised"
    if run_trigger.startswith("delegate:"):
        # Defensive only: RESTRICTED sub-runs deny gated calls outright and
        # can never park an approval.
        return "delegate", "Sub-task of another run", "restricted"
    if run_trigger.startswith("browser:"):
        # A browser subagent runs SUPERVISED under a delegation envelope the
        # human approved at spawn; its boundary prompts (origin change, first
        # ref use, budget) park approvals like any supervised run.
        return (
            "browser",
            "Browser task delegated by a run you approved",
            "supervised",
        )
    return "unknown", f"Run trigger: {run_trigger}", "supervised"


def _load_detail(raw: str | None) -> dict | None:
    """gate_detail column → dict. Policy writes it, so a non-object value
    means a hand-edited or corrupt row: degrade to the generic copy."""
    if not raw:
        return None
    value = json.loads(raw)
    return value if isinstance(value, dict) else None


def _row_to_approval(row) -> Approval:
    keys = row.keys()
    a = Approval(
        id=row["id"],
        run_id=row["run_id"],
        tool=row["tool"],
        args=json.loads(row["args_json"]),
        status=row["status"],
        created_at=row["created_at"],
        resolved_at=row["resolved_at"],
        classification=row["classification"] if "classification" in keys else None,
        session_id=row["session_id"] if "session_id" in keys else None,
        predicted_p=row["predicted_p"] if "predicted_p" in keys else None,
        gate_kind=row["gate_kind"] if "gate_kind" in keys else None,
        gate_detail=_load_detail(row["gate_detail"]) if "gate_detail" in keys else None,
    )
    a.gate_title, a.gate_fields = gate_view(a.gate_kind, a.gate_detail)
    # Source/why are derived only when the query joined runs(+triggers);
    # a bare SELECT * row leaves them None.
    if "run_trigger" in keys:
        kind, label, autonomy = derive_source(
            row["run_trigger"],
            row["trigger_label"] if "trigger_label" in keys else None,
            row["trigger_autonomy"] if "trigger_autonomy" in keys else None,
        )
        a.source_kind = kind
        a.source_label = label
        a.why_gated = why_gated(
            a.classification, autonomy, a.tool, a.gate_kind, a.gate_detail
        )
    return a


class ApprovalStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def create(
        self,
        run_id: str | None,
        tool: str,
        args: dict,
        classification: str | None = None,
        gate_kind: str | None = None,
        gate_detail: dict | None = None,
    ) -> str:
        approval_id = uuid.uuid4().hex[:12]
        await self.db.conn.execute(
            "INSERT INTO approvals "
            "(id, run_id, tool, args_json, status, created_at, classification, "
            "gate_kind, gate_detail) "
            "VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?)",
            (
                approval_id,
                run_id,
                tool,
                json.dumps(args, default=str),
                utcnow(),
                classification,
                gate_kind,
                json.dumps(gate_detail) if gate_detail else None,
            ),
        )
        await self.db.conn.commit()
        return approval_id

    async def resolve(self, approval_id: str, status: str) -> bool:
        """Resolve a pending approval; returns False if it wasn't pending
        (already resolved or expired) so callers can't double-decide."""
        cur = await self.db.conn.execute(
            "UPDATE approvals SET status = ?, resolved_at = ? "
            "WHERE id = ? AND status = 'pending'",
            (status, utcnow(), approval_id),
        )
        await self.db.conn.commit()
        return cur.rowcount > 0

    async def set_prediction(self, approval_id: str, p: float) -> None:
        """Record the utility model's P(approve) forecast. Fire-and-forget
        caller (core/prediction.py) — never on the gate's critical path."""
        await self.db.conn.execute(
            "UPDATE approvals SET predicted_p = ? WHERE id = ?",
            (min(max(p, 0.0), 1.0), approval_id),
        )
        await self.db.conn.commit()

    async def tool_stats(self, tool: str) -> tuple[int, int]:
        """(approved, denied) lifetime counts for a tool — predictor input."""
        cur = await self.db.conn.execute(
            "SELECT status, COUNT(*) AS n FROM approvals "
            "WHERE tool = ? AND status IN ('approved', 'denied') GROUP BY status",
            (tool,),
        )
        d = {r["status"]: r["n"] for r in await cur.fetchall()}
        return d.get("approved", 0), d.get("denied", 0)

    async def calibration_rows(self, days: int = 90) -> list[dict]:
        """Resolved approvals with a prediction, for the calibration report."""
        cur = await self.db.conn.execute(
            "SELECT tool, classification, status, predicted_p FROM approvals "
            "WHERE status IN ('approved', 'denied') AND predicted_p IS NOT NULL "
            "AND resolved_at >= datetime('now', ?) ORDER BY resolved_at",
            (f"-{int(days)} days",),
        )
        return [dict(r) for r in await cur.fetchall()]

    # Shared enrichment joins: LEFT JOIN runs for session_id + trigger (the
    # approval's origin), and the cron trigger row (when it still exists) for
    # its label/autonomy. Watch/delegate/user triggers never match the
    # triggers join — derive_source handles them statically. Single-sourced so
    # get/pending/history can't drift on the join condition.
    _JOINS = (
        "FROM approvals a "
        "LEFT JOIN runs r ON r.id = a.run_id "
        "LEFT JOIN triggers t ON r.trigger = 'cron:' || t.id "
    )
    _ENRICH_COLS = (
        "a.*, r.session_id, r.trigger AS run_trigger, "
        "t.label AS trigger_label, t.autonomy AS trigger_autonomy"
    )
    _SELECT = f"SELECT {_ENRICH_COLS} {_JOINS}"

    async def get(self, approval_id: str) -> Approval | None:
        cur = await self.db.conn.execute(
            self._SELECT + "WHERE a.id = ?", (approval_id,)
        )
        row = await cur.fetchone()
        return _row_to_approval(row) if row else None

    async def pending(self) -> list[Approval]:
        cur = await self.db.conn.execute(
            self._SELECT + "WHERE a.status = 'pending' ORDER BY a.created_at"
        )
        return [_row_to_approval(r) for r in await cur.fetchall()]

    async def history(self, limit: int = 50) -> list[dict]:
        """Resolved approvals (approved/denied/expired), newest first, enriched
        with the owning session and the tool's eventual outcome from the audit
        log. Resolved rows are retained (never deleted), so this needs no
        migration. Returns dicts (not Approval) to carry the joined outcome."""
        # The outcome is best-effort: audit_log has no FK to a specific approval,
        # so we only attach it when EXACTLY ONE executed (approved/auto) audit row
        # matches (run_id, tool) — `HAVING COUNT(*) = 1` returns NULL otherwise
        # rather than guessing the wrong call's result. Denied/expired approvals
        # never ran, so their outcome is suppressed in Python below.
        cur = await self.db.conn.execute(
            f"SELECT {self._ENRICH_COLS}, "
            "  (SELECT al.is_error FROM audit_log al "
            "     WHERE al.run_id = a.run_id AND al.tool = a.tool "
            "       AND al.decision IN ('approved', 'auto') "
            "     GROUP BY al.run_id, al.tool HAVING COUNT(*) = 1) AS outcome_is_error, "
            "  (SELECT al.result_digest FROM audit_log al "
            "     WHERE al.run_id = a.run_id AND al.tool = a.tool "
            "       AND al.decision IN ('approved', 'auto') "
            "     GROUP BY al.run_id, al.tool HAVING COUNT(*) = 1) AS outcome_digest "
            f"{self._JOINS}"
            "WHERE a.status != 'pending' ORDER BY a.resolved_at DESC LIMIT ?",
            (limit,),
        )
        rows = await cur.fetchall()
        out: list[dict] = []
        for r in rows:
            a = _row_to_approval(r)
            # Outcome only makes sense for an approved action that actually ran.
            err = r["outcome_is_error"]
            is_error = (
                None if (a.status != "approved" or err is None) else bool(err)
            )
            d = {
                "id": a.id,
                "run_id": a.run_id,
                "tool": a.tool,
                "args": a.args,
                "status": a.status,
                "created_at": a.created_at,
                "resolved_at": a.resolved_at,
                "classification": a.classification,
                "session_id": a.session_id,
                "gate_kind": a.gate_kind,
                # Hand-rolled dict (not asdict) — the derived fields must be
                # listed explicitly or history silently drops them.
                "source_kind": a.source_kind,
                "source_label": a.source_label,
                "why_gated": a.why_gated,
                "gate_detail": a.gate_detail,
                "gate_title": a.gate_title,
                "gate_fields": a.gate_fields,
                "outcome_is_error": is_error,
                "outcome_digest": r["outcome_digest"] if is_error is not None else None,
            }
            out.append(d)
        return out
