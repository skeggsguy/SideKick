"""Safe arithmetic evaluator for the calculator tool — pure core, no I/O.

A whitelist evaluator over ``ast.parse(expression, mode="eval")``: the tree is
walked and ONLY the node types below are evaluated; everything else becomes a
``calculator error: ...`` string. There is deliberately no path from input text
to executable code (decisions 2026-11-17: parse-tree arithmetic, never the
dynamic-execution builtins — the module also contains no textual reason for a
reviewer to wonder about: the forbidden names simply never appear).

Accepted grammar
    numeric literals · names ``pi``/``e`` · ``+ - * / // % **`` · unary ``+ -``
    · comparisons ``== != < <= > >=`` (chained) · list literals as call
    arguments only · calls to exactly abs, round, min, max, sum, mean, median,
    sqrt with positional arguments only.

Resource guards (a calculator must not be a DoS gadget)
    input ≤ 512 chars · nesting ≤ 32 levels (raw ``( [ {`` AND AST nodes) ·
    ``**`` exponent magnitude ≤ 1000 · integer results ≤ 4096 bits ·
    float results must be finite.

Output contract
    integers exact · floats rounded to 10 decimals, trailing zeros trimmed
    (``0.1+0.2`` → ``0.3``; a float that trims to whole reads as ``2``, not
    ``2.0``) · booleans ``true``/``false`` · scalar results only.
    ``evaluate()`` NEVER raises into the turn.
"""

from __future__ import annotations

import ast
import math
import operator
import statistics

_MAX_CHARS = 512
_MAX_NESTING = 32
_MAX_EXPONENT = 1000
_MAX_INT_BITS = 4096
_DECIMALS = 10

_ERROR_PREFIX = "calculator error:"

_NAMES = {"pi": math.pi, "e": math.e}

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}  # fmt: skip
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}  # fmt: skip
_CMP_OPS = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}  # fmt: skip
_FUNCS = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sum": sum,
    "mean": statistics.mean,
    "median": statistics.median,
    "sqrt": math.sqrt,
}  # fmt: skip


class _Guard(Exception):
    """Internal refusal signal. Raised only by the guards below and converted
    to an error string in evaluate(); never escapes the module."""


def evaluate(expression: str) -> str:
    """Return the formatted result of ``expression``, or a string beginning
    ``calculator error:``. Never raises."""
    if not isinstance(expression, str):
        return _error("expression must be text")
    if len(expression) > _MAX_CHARS:
        return _error(f"expression too long ({_MAX_CHARS} characters max)")
    text = expression.strip()
    if not text:
        return _error("empty expression")
    # Every bracket type must be scanned in the raw text BEFORE the parser —
    # parens/brackets leave NO trace in the AST (a 33-deep paren bomb parses to
    # the same one-node tree as `1`), and braces do worse: the Dict/Set/comp
    # nodes they build refuse in _eval_scalar, but only AFTER the parser has
    # recursed through the bomb (a nested f-string chain leaves an AST trace,
    # but again only after the parser has done the recursion). CPython does
    # cap bracket depth in its tokenizer itself, but at ~200 (measured
    # 3.12.14) — far above the 32 this grammar allows and reported as a
    # syntax error, not the depth contract. The scan is what enforces the
    # cap; the parser's recursion is what it protects.
    if _bracket_depth(text) > _MAX_NESTING:
        return _error(f"too deeply nested ({_MAX_NESTING} levels max)")
    try:
        tree = ast.parse(text, mode="eval")
    except Exception as exc:  # SyntaxError, null bytes, parser internals
        return _error(f"malformed expression: {_first_line(exc)}")
    if _tree_depth(tree) > _MAX_NESTING:
        return _error(f"too deeply nested ({_MAX_NESTING} levels max)")
    try:
        value = _eval_scalar(tree.body)
    except _Guard as exc:
        return _error(str(exc))
    except ZeroDivisionError:
        return _error("division by zero")
    except OverflowError:
        return _error("numeric overflow")  # e.g. 1e300**2 raises instead of inf
    except (TypeError, ValueError, statistics.StatisticsError) as exc:
        return _error(f"invalid operation: {exc}")
    except Exception as exc:  # last-resort net: the turn must never see a raise
        return _error(f"unexpected failure: {type(exc).__name__}")
    try:
        return _format(value)
    except _Guard as exc:
        return _error(str(exc))


# --- structure guards ---------------------------------------------------------

def _bracket_depth(text: str) -> int:
    """Max nesting of ( [ { in the raw text. Bracket types are not matched
    here — mismatches are the parser's job; this scan only caps depth, so an
    over-cap bomb is refused before the parser ever recurses into it.

    Closers never push the counter below zero: a stray closer must not buy
    headroom for a deeper bomb. Comments and string literals can carry
    closers the parser ignores, so without the clamp
    ``"#" + ")" * 169 + "\\n" + "(" * 169 + "1" + ")" * 169`` scans as depth 0
    and parses 169 levels deep — past the cap, invisible to the AST guard
    (parens leave no trace)."""
    depth = best = 0
    for ch in text:
        if ch in "([{":
            depth += 1
            best = max(best, depth)
        elif ch in ")]}":
            depth = max(0, depth - 1)
    return best


def _tree_depth(root: ast.AST) -> int:
    """Max node depth, iteratively (the tree may be at the cap, not past it)."""
    depth = 0
    stack: list[tuple[ast.AST, int]] = [(root, 1)]
    while stack:
        node, d = stack.pop()
        depth = max(depth, d)
        for child in ast.iter_child_nodes(node):
            stack.append((child, d + 1))
    return depth


# --- whitelist evaluation ------------------------------------------------------

def _eval_scalar(node: ast.expr):
    """Evaluate one node in scalar context. List literals are NOT allowed here
    (call arguments go through _eval_arg)."""
    if isinstance(node, ast.Constant):
        value = node.value
        # bool is an int subclass; literal True/False/None/strings/bytes/
        # complex are Constant nodes and are refused — only real numbers pass.
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise _Guard(f"unsupported element: {type(value).__name__}")
        # Literals ride the SAME check as computed values, no shortcut: the
        # parser folds 1e400 to Constant(inf) silently (float() semantics),
        # and an unchecked `return value` is the one path that hands inf to
        # comparisons (1e400 == 1e400 -> true) and to calls that end finite
        # (min(1e400, 5) -> 5) — both demand an error per the contract.
        # Also enforces the 4096-bit cap on int literals: unreachable at 512
        # input chars (~2048 bits max), kept so no future raise of the cap
        # reopens the hole.
        return _checked(value)
    if isinstance(node, ast.Name):
        try:
            return _NAMES[node.id]
        except KeyError:
            raise _Guard(f"unknown name: {node.id!r}") from None
    if isinstance(node, ast.BinOp):
        left = _eval_scalar(node.left)
        right = _eval_scalar(node.right)
        if isinstance(node.op, ast.Pow):
            # Check the exponent BEFORE computing: 9**9**9 is instant to refuse
            # and ruinous to evaluate.
            if abs(right) > _MAX_EXPONENT:
                raise _Guard(f"exponent too large (limit {_MAX_EXPONENT})")
            return _checked(operator.pow(left, right))
        fn = _BIN_OPS.get(type(node.op))
        if fn is None:
            raise _Guard(f"unsupported operator: {type(node.op).__name__}")
        return _checked(fn(left, right))
    if isinstance(node, ast.UnaryOp):
        fn = _UNARY_OPS.get(type(node.op))
        if fn is None:
            raise _Guard(f"unsupported operator: {type(node.op).__name__}")
        return _checked(fn(_eval_scalar(node.operand)))
    if isinstance(node, ast.Compare):
        left = _eval_scalar(node.left)
        for op, comparator in zip(node.ops, node.comparators):
            fn = _CMP_OPS.get(type(op))
            if fn is None:
                raise _Guard(f"unsupported operator: {type(op).__name__}")
            right = _eval_scalar(comparator)
            if not fn(left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise _Guard("only bare function calls are allowed")
        fn = _FUNCS.get(node.func.id)
        if fn is None:
            raise _Guard(f"unknown function: {node.func.id!r}")
        if node.keywords:
            raise _Guard("keyword arguments are not allowed")
        args = []
        for arg in node.args:
            if isinstance(arg, ast.Starred):
                raise _Guard("starred arguments are not allowed")
            args.append(_eval_arg(arg))
        return _checked(fn(*args))
    # Attribute, Lambda, List/Dict/Set/Tuple, comprehensions, BoolOp, walrus,
    # strings, f-strings... the whitelist's job is refusing them, loudly.
    raise _Guard(f"unsupported element: {type(node).__name__}")


def _eval_arg(node: ast.expr):
    """Call-argument context: scalars plus a flat list literal of scalars."""
    if isinstance(node, ast.List):
        return [_eval_scalar(elt) for elt in node.elts]
    return _eval_scalar(node)


def _checked(value):
    """Resource-check one arithmetic result and pass scalars through."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        if value.bit_length() > _MAX_INT_BITS:
            raise _Guard(f"result too large (limit {_MAX_INT_BITS} bits)")
        return value
    if isinstance(value, float):
        # multiplication gives inf silently; pow raises (caught in evaluate)
        if not math.isfinite(value):
            raise _Guard("numeric overflow")
        return value
    # complex sneaks in only via e.g. (-8)**0.5 — there is no scalar home for it
    raise _Guard(f"unsupported result: {type(value).__name__}")


# --- output formatting ----------------------------------------------------------

def _format(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise _Guard("numeric overflow")
        rounded = round(value, _DECIMALS)
        if rounded == 0:
            return "0"  # also normalizes -0.0
        return f"{rounded:.10f}".rstrip("0").rstrip(".")
    raise _Guard(f"expression must produce a number, got {type(value).__name__}")


def _error(message: str) -> str:
    return f"{_ERROR_PREFIX} {message}"


def _first_line(exc: BaseException) -> str:
    return str(exc).splitlines()[0][:120] if str(exc) else type(exc).__name__
