"""calculator: exact arithmetic, always reachable, never gated.

A thin Tool wrapper over the safe evaluator in ``_calc_eval`` (decisions
2026-11-17: parse-tree arithmetic, never the dynamic-execution builtins).
Pure local computation — nothing leaves the host, so the tool is READ_ONLY
(auto-runs in every autonomy mode, and the approval-context requirement in
gateway/preview.py does not apply) and earns no EGRESS_TOOLS entry.
Deliberately kept OUT of ``GROUP_TOOLS`` (always-on): a grouped calculator
costs two extra model round trips per sum, cancelling its edge over the
heavy ``sandbox_run`` path.
"""

from __future__ import annotations

from typing import Any

from ..core.policy import ActionClass
from ._calc_eval import evaluate
from .base import Tool


class CalculatorTool(Tool):
    name = "calculator"
    description = (
        "Compute an arithmetic expression exactly. Use for any non-trivial "
        "math instead of mental math or sandbox_run. Supports + - * / // % "
        "**, parentheses, pi, e, comparisons, and abs, round, min, max, "
        "sqrt, sum, mean, median. Lists go inside calls: mean([3, 7, 7]). "
        "Sum long lists with sum([...]), not a + chain — 32+ terms is "
        "refused as too deeply nested. round() rounds halves to even. "
        "Returns the value, or text starting 'calculator error:' — fix "
        "the expression and retry."
    )
    input_schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "expression": {
                "type": "string",
                "description": "The expression to compute, e.g. 230*0.15 or sum([1,2,3]).",
            },
        },
        "required": ["expression"],
    }
    classification = ActionClass.READ_ONLY
    #: Pure computation — no network, so no connectivity pre-flight and no
    #: egress gate (docs/adding-a-tool.md: remote is True iff it reaches net).
    remote = False

    async def run(self, args: dict[str, Any]) -> str:
        # Called DIRECTLY on the event loop (the step-1 fix round's call,
        # wizard's option i): evaluate() is CPU-only and sub-millisecond
        # (1.15 ms for the whole hostile corpus), and tools/base.py:42
        # reserves asyncio.to_thread for blocking I/O. It never raises —
        # every failure arrives as a `calculator error:` string, so pass it
        # through without re-wrapping.
        return evaluate(args.get("expression"))
