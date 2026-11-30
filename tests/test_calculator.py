"""Calculator tests: the pure evaluator (tools/_calc_eval.py, step 1) and
the tool wrapper + registration (tools/calculator.py, step 2).

Acceptance fixtures assert the EXACT contract strings; the rejection corpus
asserts every case returns a `calculator error:` string promptly.
"""

from __future__ import annotations

import random
import re
import time

import pytest

from conftest import gotcha
from harness.core.policy import ActionClass
from harness.tools._calc_eval import evaluate
from harness.tools.calculator import CalculatorTool

ERROR_PREFIX = "calculator error:"

# (expression, exact expected string). Formatting per the design contract:
# integers exact, floats rounded to 10 decimals with trailing zeros trimmed,
# booleans true/false.
ACCEPTANCE: list[tuple[str, str, str]] = [
    ("add", "1+1", "2"),
    ("precedence", "2+3*4", "14"),
    ("parens", "(2+3)*4", "20"),
    ("percent", "230*0.15", "34.5"),
    ("float_cleanup", "0.1+0.2", "0.3"),
    ("floordiv", "7//2", "3"),
    ("floordiv_neg", "-7//2", "-4"),  # floor semantics, Python's
    ("mod", "7%2", "1"),
    ("mod_neg", "7%-2", "-1"),  # sign follows the divisor, Python's
    ("pow_int", "2**10", "1024"),
    ("pow_neg_exp", "2 ** -1", "0.5"),
    ("pow_prec", "-3**2", "-9"),  # unary binds looser than **
    ("pi", "pi", "3.1415926536"),
    ("e", "e", "2.7182818285"),
    ("tau", "2*pi", "6.2831853072"),
    ("sqrt2", "sqrt(2)", "1.4142135624"),
    ("sqrt_sq", "sqrt(16)", "4"),  # float 4.0 trims to "4"
    ("mean", "mean([23.5, 19, 31.2])", "24.5666666667"),
    ("median_odd", "median([3, 1, 2])", "2"),
    ("median_even", "median([4, 1, 2, 3])", "2.5"),
    ("min_list", "min([5, 3, 8])", "3"),
    ("max_args", "max(2, 7, 4)", "7"),
    ("sum_list", "sum([1, 2, 3])", "6"),
    ("round_places", "round(3.14159, 2)", "3.14"),
    ("round_half_even", "round(2.5)", "2"),  # Python banker's rounding, pinned
    ("abs_neg", "abs(-5)", "5"),
    ("abs_float", "abs(-2.5)", "2.5"),
    ("div", "10/4", "2.5"),
    ("div_whole", "6/3", "2"),  # float result that trims whole
    ("cmp_lt", "1 < 2", "true"),
    ("cmp_le_false", "2 <= 1", "false"),
    ("cmp_eq", "3 == 3.0", "true"),
    ("cmp_ne", "1 != 2", "true"),
    ("cmp_chain", "1 < 2 < 3", "true"),
    ("cmp_ge_false", "10 >= 20", "false"),
    ("big_int", "1000000*1000000", "1000000000000"),
    ("int_exact_under_cap", "2**1000 * 2**1000", str(2**2000)),  # 2001 bits, exact
    ("mixed_ops", "1 + 2 * 3 - 4 // 2", "5"),
    ("nested_calls", "max(0, min(5, 10))", "5"),
    ("list_of_exprs", "mean([sqrt(4), 8])", "5"),
    ("third", "1/3", "0.3333333333"),
    ("quarter", "0.5 + 0.25", "0.75"),
    ("no_sci_notation", "1e21", "1000000000000000000000"),
    ("deep_parens_at_cap", "(" * 32 + "1+1" + ")" * 32, "2"),  # cap is ≤ 32
]

# Rejection corpus: every expression must come back as a `calculator error:`
# string, promptly. Ids name the attack/guard so a regression names itself.
def _nested_fstring(depth: int) -> str:
    """f"{f'{f"{ ... 1 ... }"}'}" — `depth` nested f-strings, quotes alternating."""
    quotes = ('"', "'")
    opens = "".join(f"f{quotes[i % 2]}{{" for i in range(depth))
    closes = "".join(f"}}{quotes[i % 2]}" for i in reversed(range(depth)))
    return opens + "1" + closes


REJECTIONS: list[tuple[str, str]] = [
    # — code-execution attempts (the whitelist's reason to exist) —
    ("import_os", '__import__("os")'),
    ("open_call", 'open("x")'),
    ("dunder_attr", "().__class__"),
    ("attr_access", "(1).real"),
    ("attr_func_call", "math.sqrt(4)"),
    ("string_literal", '"hello"'),
    ("string_concat", "'a' + 'b'"),
    ("fstring", 'f"{1}"'),
    ("lambda_call", "(lambda x: x)(1)"),
    ("listcomp", "[x for x in [1, 2]]"),
    ("dictcomp", "{k: 1 for k in [1]}"),
    ("walrus", "(y := 2) + 1"),
    ("bool_and", "1 and 2"),
    ("not_op", "not 1"),
    ("ternary", "1 if 2 else 3"),
    ("bitand", "3 & 1"),
    ("bare_list", "[1, 2, 3]"),  # lists are call arguments only
    ("bool_literal", "True"),  # only numeric literals; comparisons yield bools
    ("none_literal", "None"),
    ("unknown_name", "x + 1"),
    ("unknown_func", "pow(2, 3)"),  # pow() is not on the whitelist; ** is
    ("keyword_arg", "round(3.14159, ndigits=2)"),  # positional args only
    ("star_arg", "max(*[1, 2])"),
    # — resource guards —
    ("pow_tower_9", "9**9**9"),
    ("pow_tower_10", "10**10**10"),
    ("exponent_over_cap", "2 ** 1001"),
    ("int_bit_cap", "2**1000 * 2**1000 * 2**1000 * 2**1000 * 2**1000"),
    ("complex_result", "(-8) ** 0.5"),  # would evaluate to complex
    ("paren_bomb", "(" * 33 + "1" + ")" * 33),  # over the 32-level raw-nesting cap
    ("bracket_bomb", "[" * 100 + "]" * 100),
    ("brace_bomb", "{" * 250 + "1" + "}" * 250),  # braces count in the scan too (fix A)
    ("fstring_chain", _nested_fstring(60)),  # 60-deep nested f-strings, 301 chars
    ("chain_unary_dangling", "-" * 400),  # malformed 400-deep parse: errors cleanly
    ("chain_unary_depth", "-" * 400 + "1"),  # valid 400-deep parse; AST guard refuses
    ("input_too_long", "1+1+" * 2500),  # 5000 chars > 512
    ("float_overflow_mul", "1e308 * 10"),  # inf, silently
    ("float_overflow_pow", "1e300 ** 2"),  # OverflowError, loudly
    ("float_literal_inf", "1e400"),  # parsed AS inf (float() folds it); no escape
    ("inf_literal_cmp", "1e400 == 1e400"),  # unchecked, this returns "true"
    ("inf_arg_finite_call", "min(1e400, 5)"),  # unchecked, this returns "5"
    # — arithmetic refusals —
    ("div_zero", "1 / 0"),
    ("float_div_zero", "1.0 / 0.0"),
    ("mod_zero", "5 % 0"),
    ("floordiv_zero", "5 // 0"),
    ("sqrt_negative", "sqrt(-1)"),
    ("mean_empty", "mean([])"),
    ("abs_arity", "abs(1, 2)"),
    ("min_no_args", "min()"),
    # — malformed input —
    ("syntax_error", "1 +"),
    ("unclosed_paren", "(1 + 2"),
    ("empty", ""),
    ("whitespace", "   "),
    ("null_byte", "\x00"),
]

# BK-037: a parametrized corpus that silently empties (or loses entries to an
# edit) stays GREEN while asserting nothing. Pin the selection counts at
# COLLECTION time — an edit that drops cases must break collection, not widen
# the hole. If you add or remove cases deliberately, update these numbers.
assert len(ACCEPTANCE) == 44, gotcha(
    "calc-fixture-count",
    f"ACCEPTANCE has {len(ACCEPTANCE)} cases, pinned at 44 — a filtered or "
    "shrunken fixture reads green while covering less (BK-037)",
)
assert len(REJECTIONS) == 53, gotcha(
    "calc-fixture-count",
    f"REJECTIONS has {len(REJECTIONS)} cases, pinned at 53 — the rejection "
    "corpus losing entries silently turns the security net off (BK-037)",
)


@pytest.mark.parametrize("case_id,expression,expected", ACCEPTANCE)
def test_acceptance_exact_string(case_id, expression, expected):
    result = evaluate(expression)
    assert result == expected, f"[{case_id}] {expression!r} -> {result!r}"


@pytest.mark.parametrize("case_id,expression", REJECTIONS)
def test_rejection_returns_error_string(case_id, expression):
    result = evaluate(expression)
    assert isinstance(result, str), gotcha(
        "calc-error-is-string",
        f"[{case_id}] evaluate() returned {type(result).__name__}, not a "
        "string — run() must never raise or leak objects into the turn",
    )
    assert result.startswith(ERROR_PREFIX), (
        f"[{case_id}] {expression!r} returned {result!r}, expected the "
        f"{ERROR_PREFIX!r} prefix"
    )


@pytest.mark.parametrize("value", [None, 3, b"1+1", ["1+1"]])
def test_non_text_input_is_refused(value):
    """evaluate()'s type check: callers are expected to pass text, but the
    never-raise contract holds even if one doesn't."""
    result = evaluate(value)
    assert isinstance(result, str) and result.startswith(ERROR_PREFIX + " "), repr(result)


def test_error_strings_carry_the_contract_prefix():
    """The prefix contract is `calculator error: ` — a message that drifts to
    e.g. 'Error:' breaks every caller that classifies tool output."""
    for expression in ('__import__("os")', "1/0", "1 +", "x"):
        result = evaluate(expression)
        assert result.startswith(ERROR_PREFIX + " "), repr(result)


def test_rejection_corpus_finishes_fast():
    """Proof nothing hangs: the WHOLE corpus — pow towers, bombs, 5000-char
    input — must finish in under 2 s wall (the plan's bound). Each guard fires
    BEFORE the expensive computation it prevents, so real time is ~ms."""
    started = time.perf_counter()
    for case_id, expression in REJECTIONS:
        result = evaluate(expression)
        assert isinstance(result, str) and result.startswith(ERROR_PREFIX), case_id
    elapsed = time.perf_counter() - started
    assert elapsed < 2.0, gotcha(
        "calc-corpus-time",
        f"rejection corpus took {elapsed:.3f} s (limit 2 s) — a guard is "
        "computing before refusing (exponent/bit/depth checks must precede "
        "the operation)",
    )


def test_brace_depth_refused_by_the_prescan_guard():
    """Wizard fix A: braces count in the raw-nesting scan, so brace bombs die
    BEFORE the parser recurses. Pins the guard's own message, not just the
    prefix: with the scan reverted these inputs are STILL refused eventually
    (the tokenizer caps bracket depth itself, ~200 on 3.12.14; the f-string
    chain trips the post-parse AST guard) — a prefix-only assert would read
    green with the fix undone. The message says where the refusal happened."""
    expected = "calculator error: too deeply nested (32 levels max)"
    for expr in ("{" * 250 + "1" + "}" * 250, _nested_fstring(60)):
        result = evaluate(expr)
        assert result == expected, f"{expr[:14]!r}... -> {result!r}"


def test_comment_cannot_hide_a_paren_bomb():
    """The pre-parse scan must count opener depth in FULL: closers stop at
    zero. Before that clamp, a `)` run inside a COMMENT (invisible to the
    parser) drove the counter negative, so `#)))…\\n(((…1…)))` scanned as depth
    0 and a 169-deep paren bomb evaluated to "1" — past the 32-level contract,
    with no AST trace for the post-parse guard to catch. 510 chars, under the
    input cap, so the whole budget is reachable."""
    bomb = "#" + ")" * 169 + "\n" + "(" * 169 + "1" + ")" * 169
    assert len(bomb) <= 512
    assert evaluate(bomb) == "calculator error: too deeply nested (32 levels max)"


def test_deep_unary_chains_error_promptly():
    """Wizard fix D: bracket-FREE chains are invisible to the raw scan, so a
    400-minus chain rides the parser itself (~400 pegen frames — safe on the
    512 KB worker-thread stack, settled by probe 2026-11-17, and well under
    the tokenizer's own bracket cap because there are no brackets). The
    dangling form must come back as an error STRING from the parser, not
    raise; the valid one must be refused by the AST depth guard before
    evaluation walks it. Mutating either guard reds this test."""
    for expr in ("-" * 400, "-" * 400 + "1"):
        started = time.perf_counter()
        result = evaluate(expr)
        elapsed = time.perf_counter() - started
        assert isinstance(result, str) and result.startswith(ERROR_PREFIX), (
            f"{expr[:14]!r}... -> {result!r}"
        )
        assert elapsed < 0.5, gotcha(
            "calc-corpus-time",
            f"a 400-deep unary chain took {elapsed:.3f} s (limit 0.5 s) — the "
            "depth guard must refuse before evaluation walks the chain",
        )


_FUZZ_TOKENS = [
    "1", "2", "0", "1e308", "pi", "e", "x", "(", ")", "[", "]", "{", "}",
    "+", "-", "*", "**", "/", "//", "%", ",", ":", ".", "->", "=", "==", "!=",
    "<", ">", "<=", ">=", "&", "|", "^", "~", "@", ">>", ":=",
    "sqrt", "mean", "median", "min", "max", "sum", "abs", "round",
    "lambda", "for", "in", "if", "else", "not", "and", "or", "True", "None",
    '"s"', "*", "9**9",
]

_RESULT_RE = re.compile(r"-?(0|[1-9]\d*)(\.\d*[1-9])?")


def test_evaluate_never_raises_on_garbage():
    """Seeded structural fuzz (deterministic): whatever token salad comes out,
    evaluate() returns a string that is either the error prefix or a
    contract-shaped result (plain decimal, no scientific notation, no
    trailing zeros) — never an exception, never a float repr leak."""
    rng = random.Random(20261117)
    for _ in range(300):
        expr = " ".join(rng.choice(_FUZZ_TOKENS) for _ in range(rng.randint(1, 40)))
        out = evaluate(expr)
        assert isinstance(out, str), repr(out)
        ok = (
            out.startswith(ERROR_PREFIX)
            or out in ("true", "false")
            or _RESULT_RE.fullmatch(out)
        )
        assert ok, f"off-contract output {out!r} for expression {expr!r}"


# ---------------------------------------------------------------------------
# Tool level (step 2): the wrapper, its registration, the run() contract.
# ---------------------------------------------------------------------------


def _composition_registry():
    """The real composition catalog, CLI shape (no stores, no extra tools) —
    the same _register_tools the daemon's build_agent goes through."""
    from harness.composition import _register_tools
    from harness.core.registry import ToolRegistry

    registry = ToolRegistry()
    _register_tools(
        registry,
        client_config=None,
        triggers=None,
        run_store=None,
        approvals=None,
        memory=None,
        extra_tools=None,
    )
    return registry


def test_calculator_registered_read_only_and_local():
    """Registry level: registered unconditionally (no store or key gates it),
    and the two flags the plan pins — READ_ONLY (auto-runs in every autonomy
    mode; if this ever changes, test_invariants' approval-context test must
    fire, because calculator declares nothing in gateway/preview.py) and
    remote False (nothing leaves the host, so no EGRESS_TOOLS entry)."""
    tool = _composition_registry().get("calculator")
    assert tool is not None, gotcha(
        "calc-registered",
        "calculator missing from the composition catalog — a chat run has "
        "no math tool and falls back to mental arithmetic or sandbox_run",
    )
    assert tool.classification is ActionClass.READ_ONLY
    assert tool.remote is False


async def test_run_good_expression_end_to_end():
    """Through the real Tool.run(), not evaluate() directly: the args dict a
    tool call carries in, the formatted string out."""
    result = await CalculatorTool().run({"expression": "2+3*4"})
    assert result == "14"


async def test_run_error_expression_no_raise_pass_through():
    """The error contract end-to-end: a failing expression returns the
    evaluator's OWN string — run() neither re-wraps it nor raises into the
    turn. Exact match pins the pass-through, not just the prefix."""
    result = await CalculatorTool().run({"expression": "1/0"})
    assert result == "calculator error: division by zero"


@pytest.mark.parametrize("args", [{}, {"expression": 42}, {"expression": ["1+1"]}])
async def test_run_bad_args_is_an_error_string_not_a_crash(args):
    """Native tool calls reach run() with whatever the model emitted — no
    schema validator stands in front of it — so missing and wrong-typed args
    must still come back as an error string, never a TypeError."""
    result = await CalculatorTool().run(args)
    assert isinstance(result, str) and result.startswith(ERROR_PREFIX + " ")


def test_description_carries_the_steers():
    """Tool guidance lives in the description, never prompt.py (decision
    2026-10-18), and three steers are load-bearing: sandbox_run is the heavy
    path this replaces; a flat + chain of 32+ terms is refused as 'too
    deeply nested' (one AST level per term) — a model can only act on that
    if the description names sum([...]); and the error prefix is how the
    model knows to retry with a fixed expression."""
    d = CalculatorTool.description
    for needle in ("sandbox_run", "sum([", "too deeply nested", ERROR_PREFIX):
        assert needle in d, f"description lost the steer {needle!r}"


def test_description_chain_limit_claim_is_accurate():
    """The description tells the model to use sum([...]) because "32+ terms
    is refused as too deeply nested". Pin the boundary it promises: the
    depth guard counts the Expression root, so 31 terms evaluate and 32
    refuse. A guard change that shifts this by one leaves the model a
    description that lies about why its + chain failed."""
    assert evaluate("+".join(["1"] * 31)) == "31"
    assert evaluate("+".join(["1"] * 32)) == (
        "calculator error: too deeply nested (32 levels max)"
    )


def test_input_schema_is_one_required_string():
    """The model-facing call contract the plan pins: one required string
    `expression`. A drift to optional, non-string, or a renamed property
    still passes every run() test (they hand-build the args dict) while
    making the tool uncallable by a schema-following client."""
    schema = CalculatorTool.input_schema
    assert schema["type"] == "object"
    assert schema["required"] == ["expression"]
    prop = schema["properties"]["expression"]
    assert prop["type"] == "string"
    assert prop["description"], "the model gets no hint what to put here"
