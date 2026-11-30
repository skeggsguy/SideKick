r"""Static absence/presence pins for load-bearing conventions.

This file pins invariants that can only be enforced via source scanning or
build-time checks — runtime behavior can't prove absence of logic. A scan-only
pin signals that a violation is detected by grep/regex, not by a test's
assertion, and the scan's brittleness is explicitly accepted for the gotcha's
specific risk.

Everything provable behaviorally is pinned behaviorally in other test files.

Pin-writing trap (all source pins here): the idiom that reads a function,
`re.search(r"export function f\(.*?\n\}", code, re.S)`, is non-greedy to the
first COLUMN-0 `}` — an inner block (or multi-line string line) closed at
column 0 inside the pinned function truncates the view, leaving the pin green
while it watches less than it claims. Keep pinned bodies indented.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import gotcha


_repo_root = Path(__file__).resolve().parent.parent


def test_gcal_has_no_timezone_logic():
    """Timezone conversion lives in the agent (convert_time tool), never the MCP
    subprocess. The MCP server gcal.py must NOT import zoneinfo/pytz/etc or call
    astimezone/utcoffset — it returns raw RFC3339 with the server's offset.

    Pinned in tests/test_conventions.py."""
    gcal_path = _repo_root / "mcp_servers/google_workspace/gcal.py"
    text = gcal_path.read_text()
    forbidden = ("zoneinfo", "pytz", "astimezone", "utcoffset")
    found = [word for word in forbidden if word in text]
    assert not found, gotcha(
        "gcal-no-tz-logic",
        f"gcal.py must not import/use {found}; the agent localizes via convert_time"
    )


def test_migrations_never_create_virtual_tables():
    """vec0 VIRTUAL tables are created at runtime by MemoryStore.setup(),
    never declared in migration .sql files — the migration connection has no
    sqlite-vec loaded and will 400 if it encounters CREATE VIRTUAL TABLE.

    Pinned in tests/test_conventions.py."""
    migration_dir = _repo_root / "src/harness/store/migrations"
    for sql_file in sorted(migration_dir.glob("*.sql")):
        text = sql_file.read_text()
        # Check for CREATE VIRTUAL TABLE (case-insensitive).
        match = re.search(r"create\s+virtual\s+table", text, re.IGNORECASE)
        assert not match, gotcha(
            "migrations-no-virtual-tables",
            f"{sql_file.name} contains CREATE VIRTUAL TABLE — vec0 tables must be "
            "runtime-created by MemoryStore.setup() (the migration connection has no "
            "sqlite-vec); and vec0 rejects INSERT OR REPLACE — DELETE first"
        )


def test_migrations_apply_without_sqlite_vec():
    """The migrations table applies via Database.open(), which attaches
    sqlite-vec on demand. If a migration tries to CREATE VIRTUAL TABLE before
    the extension is loaded, Database.open would crash. This test proves the
    migrations can open without it (by using the same fixture as every other
    db-using test).

    Pinned in tests/test_conventions.py."""
    from harness.store.db import Database
    import tempfile

    # The db fixture already does this — opening a tmp DB and applying
    # migrations. This is a named, diagnosable version of what happens
    # implicitly in every db test.
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = Path(tmp_dir) / "test.db"
        # If this raises, a migration tried to use sqlite-vec before it was attached.
        # The error would be something like: "no such module: vec0".
        try:
            import asyncio
            asyncio.run(Database.open(db_path))
        except Exception as e:
            pytest.fail(
                f"Database.open() failed (check migrations for CREATE VIRTUAL TABLE): {e}"
            )


def test_gitignore_keeps_token_pattern():
    """The pattern *token*.json in .gitignore keeps OAuth tokens from being
    committed accidentally. Removing it would make .json token files committable.

    Pinned in tests/test_conventions.py."""
    gitignore_path = _repo_root / ".gitignore"
    text = gitignore_path.read_text()
    assert "*token*.json" in text, gotcha(
        "gitignore-token-pattern",
        "removing the *token*.json pattern makes OAuth token files committable"
    )


def test_smoke_fixture_present():
    """The smoke test (scripts/smoke_test.py) reads scratch/hello.txt for its
    passphrase fixture. Don't "clean up" scratch/.

    Pinned in tests/test_conventions.py."""
    hello_path = _repo_root / "scratch/hello.txt"
    assert hello_path.exists(), gotcha(
        "smoke-test-fixture",
        "scratch/hello.txt is the fixture for scripts/smoke_test.py — don't "
        "\"clean up\" scratch/"
    )
    text = hello_path.read_text()
    assert "passphrase" in text, gotcha(
        "smoke-test-fixture",
        "scratch/hello.txt must contain 'passphrase' for the smoke test fixture"
    )


_PUBLISH_CHECK = _repo_root / "scripts/publish_check.sh"

# One canary per leak class publish_check.sh claims to catch. The public repo is
# a snapshot of this one, and publishing is the only irreversible step in the
# whole workflow — a verifier that has quietly stopped matching would report
# "clean" and mean nothing. Each string below must be reported by its pattern id.
#
# Only the GENERIC patterns appear here. The owner-identifying ones live in
# scripts/publish_check.local (denylisted from the snapshot) precisely so they
# are not written down in a published file — and that includes this one. The
# mechanism that loads them is covered by
# test_publish_check_loads_owner_patterns_from_the_local_file instead.
_LEAK_CANARIES = {
    "lan-address": "the router answered on 192.168.1.1",
    "wsl-address": "the Windows host is 172.28.128.1",
    "anthropic-key": "ANTHROPIC_API_KEY=sk-ant-api03-AbCdEfGh",
    "google-key": "GOOGLE_MAPS_API_KEY=AIzaSyABCDEFGHIJ",
    "private-key": "-----BEGIN EC PRIVATE KEY-----",
    "tailnet-host": "serve proxy https://desktop-abc123.tail0z9x8.ts.net",
}


def _run_check(tree: Path, script: Path = _PUBLISH_CHECK) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(script), str(tree)], capture_output=True, text=True, timeout=120
    )


@pytest.fixture
def clean_tree(tmp_path):
    """A minimal output tree that publish_check.sh must pass."""
    tree = tmp_path / "out"
    (tree / ".git").mkdir(parents=True)
    (tree / "README.md").write_text(
        "# Sidekick\n\nSet HARNESS_PUBLIC_URL=https://<host>.<tailnet>.ts.net\n"
    )
    return tree


def test_publish_check_passes_a_clean_tree(clean_tree):
    """The verifier must not cry wolf: documented placeholders are not leaks.

    Pinned in tests/test_conventions.py."""
    result = _run_check(clean_tree)
    assert result.returncode == 0, (
        f"publish_check.sh failed a clean tree:\n{result.stdout}\n{result.stderr}"
    )


@pytest.mark.parametrize("pattern_id,canary", sorted(_LEAK_CANARIES.items()))
def test_publish_check_catches_every_leak_class(clean_tree, pattern_id, canary):
    """Each leak class publish_check.sh advertises is actually detected.

    Pinned in tests/test_conventions.py."""
    (clean_tree / "docs").mkdir()
    (clean_tree / "docs" / "note.md").write_text(f"context line\n{canary}\n")

    result = _run_check(clean_tree)
    assert result.returncode == 1, gotcha(
        "publish-check-coverage",
        f"publish_check.sh returned {result.returncode} for a planted "
        f"{pattern_id} leak ({canary!r}); expected 1:\n{result.stdout}{result.stderr}",
    )
    assert pattern_id in result.stdout, gotcha(
        "publish-check-coverage",
        f"a planted {pattern_id} leak was not attributed to that pattern:\n{result.stdout}",
    )
    assert "docs/note.md:2" in result.stdout, gotcha(
        "publish-check-coverage",
        f"publish_check.sh must report file:line for {pattern_id}:\n{result.stdout}",
    )


def test_publish_check_flags_machine_label_before_placeholder_tailnet(clean_tree):
    """Every label of a `*.ts.net` hostname is checked, not just the last one.

    A Tailscale FQDN is `<machine>.<tailnet>.ts.net` and the machine label is
    usually the identifying part (it defaults to the hostname). A real machine
    name in front of a placeholder tailnet label must still be a hit.

    Pinned in tests/test_conventions.py."""
    (clean_tree / "docs").mkdir()
    (clean_tree / "docs" / "note.md").write_text(
        "serve proxy https://laptop-xyz9.your-tailnet.ts.net\n"
    )
    result = _run_check(clean_tree)
    assert result.returncode == 1 and "tailnet-host" in result.stdout, gotcha(
        "publish-check-coverage",
        "a non-placeholder machine label hiding in front of a placeholder "
        f"tailnet label was not flagged:\n{result.stdout}{result.stderr}",
    )


@pytest.mark.parametrize(
    "name", ["harness.db", "vapid_private.pem", "google_token.json", "server.key"]
)
def test_publish_check_catches_credential_filenames(clean_tree, name):
    """scratch/ is a live write root that accumulates keys and databases; the
    verifier must not depend on .gitignore having caught them.

    Pinned in tests/test_conventions.py."""
    (clean_tree / name).write_bytes(b"")
    result = _run_check(clean_tree)
    assert result.returncode == 1, gotcha(
        "publish-check-coverage",
        f"publish_check.sh shipped {name}:\n{result.stdout}{result.stderr}",
    )
    assert name in result.stdout


def test_publish_check_aborts_rather_than_passing_on_a_broken_pattern(
    clean_tree, tmp_path
):
    """A pattern that no longer compiles must ABORT, never report "clean".

    A silently-neutered regex is worse than no check at all: it produces a green
    verdict on a tree nobody scanned. The script's grep wrapper returns 2 on a
    grep error and every caller propagates it.

    Pinned in tests/test_conventions.py."""
    broken = tmp_path / "broken_check.sh"
    text = _PUBLISH_CHECK.read_text()
    original = r"172\\.(28|30)\\.[0-9]"
    assert original in text, "the wsl-address pattern moved; update this test"
    broken.write_text(text.replace(original, r"172\\.(28|30\\.[0-9]"))  # unbalanced (

    result = _run_check(clean_tree, script=broken)
    assert result.returncode == 2, gotcha(
        "publish-check-coverage",
        "publish_check.sh must exit 2 when a pattern fails to compile, not "
        f"report a verdict (got {result.returncode}):\n{result.stdout}{result.stderr}",
    )


def test_publish_check_loads_owner_patterns_from_the_local_file(clean_tree, tmp_path):
    """Owner-identifying patterns come from scripts/publish_check.local.

    They are kept out of the published script on purpose: a verifier that spells
    out "the owner's surname is X and their mail provider is Y" publishes the
    association it exists to protect. This tests the loading mechanism with a
    synthetic pattern — the real ones are just data down the same path.

    Pinned in tests/test_conventions.py."""
    # The script derives repo_root from its own location, so mirror the layout.
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    script = scripts_dir / "check.sh"
    script.write_text(_PUBLISH_CHECK.read_text())
    (scripts_dir / "publish_check.local").write_text(
        "CONTENT_PATTERNS+=( $'house-codename\\tvermilion-badger\\ta private codename' )\n"
    )
    (clean_tree / "notes.md").write_text("filed under vermilion-badger\n")

    result = _run_check(clean_tree, script=script)
    assert "loaded scripts/publish_check.local" in result.stdout, gotcha(
        "publish-check-coverage",
        f"publish_check.sh did not source its local pattern file:\n{result.stdout}",
    )
    assert result.returncode == 1 and "house-codename" in result.stdout, gotcha(
        "publish-check-coverage",
        f"a pattern from publish_check.local was not enforced:\n{result.stdout}",
    )


def test_publish_check_local_is_never_published():
    """The owner-pattern file must be denylisted from the snapshot, and the
    published script must not name the owner itself.

    Pinned in tests/test_conventions.py."""
    publisher = (_repo_root / "scripts/publish_public.sh").read_text()
    assert "publish_check\\.local" in publisher, gotcha(
        "publish-check-coverage",
        "scripts/publish_check.local is not denylisted in publish_public.sh — "
        "publishing it would give away the owner association the check protects",
    )
    # The published script carries only generic patterns.
    script = _PUBLISH_CHECK.read_text()
    for pattern_id in ("owner-name", "owner-email"):
        assert f"$'{pattern_id}" not in script, gotcha(
            "publish-check-coverage",
            f"{pattern_id} is defined in the published publish_check.sh; it belongs "
            "in scripts/publish_check.local",
        )


def test_publish_check_skips_only_the_gitignored_snapshot_config(clean_tree):
    """The snapshot's PRESERVE'd Claude Code config is exempt — but only the
    parts .gitignore actually keeps out of the public repo.

    settings.local.json and party.json are denylisted from the manifest AND
    gitignored in the snapshot, so no `git add` can publish them; they collect
    absolute home paths from ordinary use (an approved `Bash(...)` permission
    embeds one) and would otherwise fail every publish. settings.json is NOT
    gitignored there, so it really can be committed and must stay scanned —
    that half is what stops this exemption from quietly widening.

    Pinned in tests/test_conventions.py."""
    canary = _LEAK_CANARIES["lan-address"]
    cfg = clean_tree / ".claude"
    cfg.mkdir()

    (cfg / "settings.local.json").write_text(f'{{"note": "{canary}"}}\n')
    (cfg / "party.json").write_text(f'{{"note": "{canary}"}}\n')
    result = _run_check(clean_tree)
    assert result.returncode == 0, gotcha(
        "publish-check-coverage",
        "publish_check.sh flagged the snapshot's own gitignored config, which "
        f"no publish can carry into the public repo:\n{result.stdout}",
    )

    (cfg / "settings.json").write_text(f'{{"note": "{canary}"}}\n')
    result = _run_check(clean_tree)
    assert result.returncode == 1 and "settings.json" in result.stdout, gotcha(
        "publish-check-coverage",
        ".claude/settings.json is committable in the snapshot, so a leak in it "
        f"must still be reported:\n{result.stdout}",
    )


def test_publish_check_is_executable_and_reachable_from_publish_public():
    """publish_public.sh must actually run the verifier — the mirror step is
    only safe because a hit fails the publish.

    Pinned in tests/test_conventions.py."""
    assert _PUBLISH_CHECK.exists(), "scripts/publish_check.sh is the release gate"
    publisher = _repo_root / "scripts/publish_public.sh"
    assert publisher.exists()
    assert "publish_check.sh" in publisher.read_text(), gotcha(
        "publish-check-coverage",
        "publish_public.sh no longer invokes publish_check.sh on the output tree",
    )
    assert shutil.which("bash"), "these checks need bash"


def test_no_builtins_hash_calls():
    r"""Deterministic test vectors and idempotency keys must use hashlib, not
    builtins.hash() — the latter is salted per-process.

    Pinned in tests/test_conventions.py."""
    # Scan only production code (src/ + mcp_servers/), not tests.
    dirs_to_scan = [
        _repo_root / "src",
        _repo_root / "mcp_servers",
    ]

    violations = []
    for scan_dir in dirs_to_scan:
        if not scan_dir.exists():
            continue
        for py_file in scan_dir.rglob("*.py"):
            text = py_file.read_text()
            for line_num, line in enumerate(text.split("\n"), start=1):
                # Skip def __hash__ definitions (allowed).
                if "def __hash__" in line:
                    continue

                # Skip comment-only lines.
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue

                # Only check the code part (before any trailing comment).
                code_part = line.split("#")[0]

                # Skip if the line is only whitespace after comment removal.
                if not code_part.strip():
                    continue

                # Match bare hash( or builtins.hash( in code.
                if re.search(r"(?<![\w.])hash\(", code_part):
                    violations.append(f"{py_file.relative_to(_repo_root)}:{line_num}")
                elif re.search(r"builtins\.hash\(", code_part):
                    violations.append(f"{py_file.relative_to(_repo_root)}:{line_num}")

    assert not violations, gotcha(
        "no-builtins-hash",
        f"found hash() calls (use hashlib instead — builtins.hash is salted per "
        f"process, so derived ids/vectors change every run):\n" + "\n".join(violations)
    )


def test_fact_categories_synced_across_surfaces():
    """CATEGORIES (memory/store.py) is the source of truth for fact
    categories, but two web UI surfaces hardcode the list (settings.js
    edit-form select, index.html add-fact options) and the extraction prompt
    must define every category or the extractor model will never use it.

    Pinned in tests/test_conventions.py."""
    from harness.memory.extraction import EXTRACTION_SYSTEM
    from harness.memory.store import CATEGORIES

    js = (_repo_root / "src/harness/gateway/webui/settings.js").read_text()
    match = re.search(r"FACT_CATEGORIES = \[(.*?)\];", js, re.S)
    assert match, "FACT_CATEGORIES array not found in settings.js"
    js_cats = tuple(re.findall(r'"([^"]+)"', match.group(1)))
    assert js_cats == CATEGORIES, gotcha(
        "fact-categories-sync",
        f"settings.js FACT_CATEGORIES {js_cats} != store.CATEGORIES {CATEGORIES} "
        "— categories live in FOUR places (store.CATEGORIES, settings.js, "
        "index.html options, EXTRACTION_SYSTEM); only profile/preference are always-on",
    )

    html = (_repo_root / "src/harness/gateway/webui/index.html").read_text()
    select = re.search(
        r'<select id="memory-add-category">(.*?)</select>', html, re.S
    )
    assert select, "#memory-add-category select not found in index.html"
    html_cats = tuple(re.findall(r'<option value="([^"]+)">', select.group(1)))
    assert html_cats == CATEGORIES, gotcha(
        "fact-categories-sync",
        f"index.html options {html_cats} != store.CATEGORIES {CATEGORIES}",
    )

    undefined = [c for c in CATEGORIES if f"- {c}:" not in EXTRACTION_SYSTEM]
    assert not undefined, gotcha(
        "fact-categories-sync",
        f"EXTRACTION_SYSTEM has no definition line for {undefined}",
    )


# One cohesive stateful class (the CDP tab: transport + targets + dialogs +
# capture) — splitting it further would serve the number, not the code.
_LOC_EXEMPT = {"src/harness/tools/_browser_session.py"}


def test_python_files_under_loc_cap():
    """CLAUDE.md: files over ~400 lines are a smell. The cap is pinned at 420
    (comment headroom over the guideline); growth past it means a split, or a
    deliberate exemption below with a reason.

    Pinned in tests/test_conventions.py."""
    cap = 420
    offenders = []
    for scan_dir in (_repo_root / "src", _repo_root / "mcp_servers"):
        for py in scan_dir.rglob("*.py"):
            rel = str(py.relative_to(_repo_root))
            if rel in _LOC_EXEMPT:
                continue
            n = len(py.read_text().splitlines())
            if n > cap:
                offenders.append(f"{rel}: {n}")
    assert not offenders, gotcha(
        "loc-cap",
        "files over the 420-line cap (split, or exempt with a reason):\n"
        + "\n".join(sorted(offenders)),
    )


def test_webui_files_under_loc_cap():
    """The same cap guards the web UI — its JS/CSS grew into a 905-line app.js
    and a 601-line style.css precisely because nothing checked. Vendored
    minified libs are not ours to split.

    Pinned in tests/test_conventions.py."""
    cap = 420
    webui = _repo_root / "src/harness/gateway/webui"
    offenders = []
    for f in sorted(webui.glob("*.js")) + sorted(webui.glob("*.css")):
        if f.name.endswith(".min.js"):
            continue
        n = len(f.read_text().splitlines())
        if n > cap:
            offenders.append(f"src/harness/gateway/webui/{f.name}: {n}")
    assert not offenders, gotcha(
        "loc-cap",
        "web UI files over the 420-line cap (split per webui-change skill):\n"
        + "\n".join(offenders),
    )


def test_webui_modules_import_sibling_exports_they_call():
    """ES modules are strict, so calling another module's export without
    importing it throws ReferenceError AT THE CALL SITE — no hint at load time.
    The v2 split shipped exactly that: app.js called `updateRenameBtn()` on the
    chat stream's `session` frame, which killed every turn's POST read loop and
    silently moved all chat rendering to /api/events (and made Stop wipe the
    answer, since pendingChat was then set on every turn).

    Pinned in tests/test_conventions.py."""
    webui = _repo_root / "src/harness/gateway/webui"
    files = {p.name: p.read_text() for p in sorted(webui.glob("*.js"))}

    def names_after_kw(text: str, kw: str) -> set[str]:
        out = set(re.findall(rf"^export\s+(?:async\s+)?{kw}\s+(\w+)", text, re.M))
        return out

    exports = {}
    for name, text in files.items():
        found = names_after_kw(text, "function") | names_after_kw(text, "const")
        found |= names_after_kw(text, "let") | names_after_kw(text, "class")
        for group in re.findall(r"^export\s*\{([^}]*)\}", text, re.M):
            found |= {p.split(" as ")[-1].strip() for p in group.split(",") if p.strip()}
        exports[name] = found

    offenders = {}
    for name, text in files.items():
        # Prose is full of `foo()` mentions ("must call unpin() first").
        code = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
        code = re.sub(r"(?m)^\s*//.*$", " ", code)
        imported: set[str] = set()
        for group in re.findall(r"import\s*\{([^}]*)\}", text, re.S):
            imported |= {p.split(" as ")[-1].strip() for p in group.split(",") if p.strip()}
        defined = set(re.findall(r"^\s*(?:export\s+)?(?:async\s+)?function\s+(\w+)", code, re.M))
        defined |= set(re.findall(r"(?:^|[\s;{(])(?:const|let|var|class)\s+(\w+)", code))
        alien = set().union(*[e for n, e in exports.items() if n != name] or [set()])
        called = set(re.findall(r"(?<![.\w$])([A-Za-z_$][\w$]*)\s*\(", code))
        bad = sorted(called & (alien - imported - defined - exports[name]))
        if bad:
            offenders[name] = bad
    assert not offenders, gotcha(
        "webui-sibling-import",
        "web UI modules calling an export they never imported (ReferenceError "
        f"at runtime): {offenders}"
    )


def test_no_import_cycle_between_thinking_and_transcript():
    """BK-019 criterion 5: the thinking.js ↔ transcript.js ES-module cycle —
    and its sibling legs (thinking↔pills, pills→transcript, which made
    {thinking, pills, transcript} ONE strongly-connected tangle) — broke
    STRUCTURALLY: transcript.js is the only module importing all three and
    it INJECTS the neighbor-closers (wireThinking/wirePills in its module
    body — the replay.js injected-painter precedent). Nothing moved between
    modules, so there is no re-export to shadow; the injected bindings carry
    the real exports' names, so re-adding an import is a duplicate-
    declaration SyntaxError, never a silent second copy (the extract-and-
    re-export gotcha). What remains is wiring, and this pin holds it:

    (1) the webui import graph, DERIVED from every module's real static
        imports AND re-exports (`export … from` is a real evaluation edge —
        and the plan's named banned workaround), is acyclic. Comments are
        stripped — prose must not mint edges. Graph-derived, not a string
        match on two file names: a rename walks past a string match, not
        past this;
    (2) no back edge survives inside the segment triangle — thinking.js and
        pills.js import NEITHER each other NOR transcript.js (transcript →
        leaves stays: it is the painter, the direction the criterion keeps);
    (3) the wiring exists and passes the RIGHT closers: transcript.js calls
        wireThinking with finalizeAgentBubble + breakPillRow and wirePills
        with endThinking + finalizeAgentBubble, and each leaf exports its
        wire fn. Unbound bindings throw TypeError AT THE CALL (the
        webui-sibling-import shape) — the probe's page-error list catches
        that live; this conjunct catches it offline;
    (4) no leaf DEFINES a closer as a function — the extract-and-re-export
        gotcha's leftover-def variant, which would run instead of the
        injected one and stay green until the two copies diverged.

    Pinned in tests/test_conventions.py."""
    webui = _repo_root / "src/harness/gateway/webui"
    files = {
        p.name: p.read_text()
        for p in sorted(webui.glob("*.js"))
        if not p.name.endswith(".min.js")
    }

    def code_of(name: str) -> str:
        text = re.sub(r"/\*.*?\*/", " ", files[name], flags=re.S)
        return re.sub(r"(?m)^\s*//.*$", " ", text)

    # All product imports are static sibling imports; a dynamic import()
    # would escape the graph and silently stale this pin — fail loudly.
    IMPORT_RE = re.compile(
        r"""^\s*import\s+(?:[\w*{},\s]+\s+from\s+)?["'](\./[\w.\-]+\.js)["']""",
        re.M,
    )
    # `export … from` is a re-export edge: it evaluates the target exactly like
    # an import, so the plan's banned "re-export indirection that leaves the
    # cycle alive at runtime" would otherwise be invisible to this pin.
    REEXPORT_RE = re.compile(
        r"""^\s*export\s+(?:\*(?:\s+as\s+\w+)?|\{[^}]*\})\s+from\s+["'](\./[\w.\-]+\.js)["']""",
        re.M,
    )
    graph: dict[str, set[str]] = {}
    for name in files:
        code = code_of(name)
        assert not re.search(r"\bimport\s*\(", code), gotcha(
            "webui-import-cycle",
            f"{name} gained a dynamic import() — the static graph this pin "
            "derives cannot see it; extend the pin before shipping lazy "
            "imports, or a cycle hides there",
        )
        graph[name] = {dep[2:] for dep in
                       IMPORT_RE.findall(code) + REEXPORT_RE.findall(code)}

    # A scanner that finds no edges is broken, not clean: the painter must
    # still import both segment modules (the one-way direction the criterion
    # keeps). Without this, a rename/parse change turns the whole pin into a
    # vacuous green over an edgeless graph.
    assert {"thinking.js", "pills.js"} <= graph.get("transcript.js", set()), gotcha(
        "webui-import-cycle",
        "the derived graph shows transcript.js importing neither segment "
        "module — the scanner found no edges (renamed files or an import "
        "shape it cannot parse); a pin that scans nothing must not read green",
    )

    # (1) DFS for ANY cycle (WHITE/GRAY/BLACK, sorted for a stable report).
    color = {name: 0 for name in graph}  # 0 unvisited, 1 on-stack, 2 done
    cycle: list[str] | None = None
    for start in sorted(graph):
        if color[start]:
            continue
        color[start] = 1
        stack: list[tuple[str, object]] = [(start, iter(sorted(graph[start])))]
        path = [start]
        while stack and cycle is None:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                color[node] = 2
                stack.pop()
                path.pop()
            elif color[nxt] == 1:
                cycle = path[path.index(nxt):] + [nxt]
            elif not color[nxt]:
                color[nxt] = 1
                path.append(nxt)
                stack.append((nxt, iter(sorted(graph[nxt]))))
        assert cycle is None, gotcha(
            "webui-import-cycle",
            "the webui import graph has a cycle: "
            + " -> ".join(cycle)
            + " — BK-019 broke thinking.js ↔ transcript.js by injecting the "
            "neighbor-closers in transcript.js's module body; a re-export "
            "indirection does NOT count (the cycle stays live at runtime). "
            "Inject, or move the calling branch, or say why the graph owes "
            "a cycle at all",
        )

    # (2) The segment triangle is one-way from transcript.js; the criterion
    # pair shares ZERO edges, and neither leaf reaches back at all.
    back = sorted(
        f"{s} -> {d}"
        for s, d in (
            ("thinking.js", "transcript.js"),
            ("pills.js", "transcript.js"),
            ("thinking.js", "pills.js"),
            ("pills.js", "thinking.js"),
        )
        if d in graph[s]
    )
    assert not back, gotcha(
        "webui-import-cycle",
        f"segment-triangle back edge(s) {back} — the leaves close their "
        "neighbors through the injected bindings; importing is how the "
        "tangle was born",
    )

    # (2b) Wiring happens in transcript.js's module body, so a module that
    # imports a leaf WITHOUT importing transcript evaluates it in a realm
    # where the closers are still null — the sibling-import failure shape,
    # moved to wiring time. Today transcript is the only importer; more are
    # fine only if they also evaluate the wiring module.
    for leaf in ("thinking.js", "pills.js"):
        for importer in sorted({n for n, deps in graph.items() if leaf in deps}
                               - {"transcript.js"}):
            assert "transcript.js" in graph[importer], gotcha(
                "webui-import-cycle",
                f"{importer} imports {leaf} but never evaluates transcript.js "
                "— the injected closers are still null in that realm, so the "
                "first segment/pill call would throw TypeError (import "
                "transcript.js for its wiring, or move the wiring out of a "
                "module body)",
            )

    # (3) The wiring exists and names the right closers (object literals).
    tr = code_of("transcript.js")
    for call, names in (
        ("wireThinking", ("finalizeAgentBubble", "breakPillRow")),
        ("wirePills", ("endThinking", "finalizeAgentBubble")),
    ):
        assert re.search(
            rf"{call}\s*\(\s*\{{[^}}]*\b{names[0]}\b[^}}]*\b{names[1]}\b", tr
        ), gotcha(
            "webui-import-cycle",
            f"transcript.js no longer calls {call}({{ {names[0]}, "
            f"{names[1]} }}) — the injected bindings stay null and the "
            "thinking strip / pill row throws TypeError at its FIRST call "
            "at runtime (offline half; the probe's page-error list is the "
            "live half)",
        )
    for leaf, wire in (("thinking.js", "wireThinking"), ("pills.js", "wirePills")):
        assert re.search(
            rf"^export function {wire}\b", files[leaf], re.M
        ), gotcha(
            "webui-import-cycle",
            f"{leaf} lost its {wire} export — transcript.js's wiring call "
            "would then be the un-imported sibling call (throws at the call)",
        )
    # (4) No leaf may DEFINE an injected closer locally — the shadow variant.
    for leaf, names in (
        ("thinking.js", ("finalizeAgentBubble", "breakPillRow")),
        ("pills.js", ("endThinking", "finalizeAgentBubble")),
    ):
        for fn in names:
            assert not re.search(
                rf"^\s*(?:export\s+)?(?:async\s+)?function\s+{fn}\b",
                code_of(leaf),
                re.M,
            ), gotcha(
                "extract-and-re-export",
                f"{leaf} defines its own function {fn} — it shadows the "
                "injected binding and the suite stays green until the two "
                "copies diverge (planted and reproduced 2026-10-22)",
            )


def test_follow_any_press_in_the_log_unpins_immediately():
    """Chat scroll unpins the instant the reader presses the log — a finger
    (touchstart, 2026-10-13) or a mouse/pen (pointerdown, BK-029). The user
    reaffirmed this on 2026-10-31 ("any tapping of screen to stop the
    following ... user control") over a tap-vs-scroll hold + slop: a bare
    tap mid-stream MUST stop following. The touch history behind it: the
    earlier fixes unpinned on touchmove (drag threshold, then 0px still needs
    the browser to emit a move event, and iOS has a deadzone before that
    fires) — during fast streaming the spring kept yanking content while the
    thumb was still resting, so the user had to start dragging to break free.
    Source pin; the browser half is tests/fixtures/scroll_follow
    (touch-tap-unpins, mouse-click-unpins).

    Pinned in tests/test_conventions.py."""
    js = (_repo_root / "src/harness/gateway/webui/follow.js").read_text()
    assert "DRAG_UNPIN" not in js and "TOUCH_SLOP" not in js, gotcha(
        "follow-touch-unpin-no-threshold",
        "follow.js defines a touch threshold (DRAG_UNPIN/TOUCH_SLOP) — any "
        "press must unpin immediately, a tap included (user, 2026-10-31)")
    # Prose mentions handlers too; scan code only.
    code = re.sub(r"/\*.*?\*/", " ", js, flags=re.S)
    code = re.sub(r"(?m)//.*$", " ", code)

    def listener(event):
        m = re.search(
            rf'addEventListener\(\s*"{event}"\s*,\s*\(\s*e\s*\)\s*=>\s*\{{(.*?)\n\}}',
            code, re.S)
        assert m, gotcha(
            "follow-touch-unpin-on-touch",
            f"{event} listener not found in follow.js — the unpin-on-press "
            "handler must stay (touchstart also feeds the iOS :active state)")
        return m.group(1)

    start = listener("touchstart")
    assert "unpin()" in start and "touchY0 =" in start, gotcha(
        "follow-touch-unpin-on-touch",
        "the touchstart handler must unpin() (and set touchY0, maybeRepin's "
        "finger guard) — a bare tap mid-stream stops following")
    down = listener("pointerdown")
    assert "unpin()" in down, gotcha(
        "follow-touch-unpin-on-touch",
        "the pointerdown handler no longer calls unpin() — a mouse/pen click "
        "in the log must stop following like a tap does")
    assert '"mouse"' not in down and '"pen"' not in down, gotcha(
        "follow-touch-unpin-on-touch",
        "pointerdown must exclude only touch pointers (touchstart owns them) — "
        "gating on one pointer type drops mouse or pen")
    # A touchmove unpin would re-introduce the drag-the-spring fight, and a
    # hold in frame()/follow() is the rejected tap-vs-scroll design.
    assert not re.search(r'addEventListener\(\s*"touchmove"', code), gotcha(
        "follow-touch-unpin-on-touch",
        "follow.js re-added a touchmove unpin — the drag-to-unpin approach is "
        "what trapped the user at the bottom")
    # The press-unpin reveals "↓ Latest" UNDER the finger, and a tap's click is
    # hit-tested at the lift: an ungated pill click re-pins that same tap.
    jump = re.search(r'jumpBtn\.addEventListener\(\s*"click"\s*,\s*\(\s*e\s*\)\s*=>\s*\{(.*?)\n\}', code, re.S)
    assert jump and re.search(r"pressOffPill\s*&&\s*e\.detail\s*!==\s*0", jump.group(1)), gotcha(
        "follow-pill-ghost-click",
        "the #chat-jump click must act only on a press that started on the pill "
        "(pressOffPill false) or with no press at all (keyboard / VoiceOver) — else a tap on the newest line "
        "unpins, the pill appears under the finger, and the tap's own click re-pins "
        "(scroll_follow press-under-pill-stays-unpinned, red on both engines)")


def test_transcript_has_no_vertical_inner_scroller():
    """BK-031 (plan decision D3): the transcript has ONE vertical scroller,
    #chat-log. The thinking body (40vh) and the tool drawer (50vh) used to be
    inner scroll boxes with overscroll-behavior: contain — on iOS they trapped
    swipes, and a wheel over an open drawer scrolled THAT box to its end and
    never chained to the log (measured 86-711 px short of the bottom). Long
    bodies now flow at full height, clipped to a preview by showall.js with a
    "Show all" button. Allowlist, not a denylist: a new `overflow(-y): auto`
    anywhere in the transcript stylesheets (chat.css, and copybar.css since
    BK-056 styles transcript code blocks) must be argued into the list.
    Horizontal-only scrollers (wide code blocks, tables) stay allowed. The
    ?recoverdebug capture <pre> (events.js, inline 40vh) is the one deliberate
    exception: debug-only, pinned by test_recover_debug_capture_reads_on_the_phone.

    Pinned in tests/test_conventions.py."""
    webui = _repo_root / "src/harness/gateway/webui"
    # A scroll box can arrive in a NEW stylesheet as easily as in chat.css —
    # every sheet that styles transcript content belongs in this scan.
    sheets = {
        "chat.css": (webui / "chat.css").read_text(),
        "copybar.css": (webui / "copybar.css").read_text(),
    }
    vertical_ok = {"#chat-log", ".modal-fields", "#chat-input"}  # the log; the modal; the composer
    horizontal_ok = {".md pre", ".md-table-wrap"}
    offenders = []
    for sheet, raw in sheets.items():
        css = re.sub(r"/\*.*?\*/", " ", raw, flags=re.S)
        for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
            sel = " ".join(sel.split())
            for prop, val in re.findall(r"(overflow(?:-[xy])?)\s*:\s*([^;]+)", body):
                if not re.search(r"\b(auto|scroll)\b", val):
                    continue
                allowed = vertical_ok if prop != "overflow-x" else vertical_ok | horizontal_ok
                if sel not in allowed:
                    offenders.append(f"{sheet}: {sel} {{ {prop}: {val.strip()} }}")
    assert not offenders, gotcha(
        "transcript-one-scroller",
        "chat.css/copybar.css grew a scroll box inside the transcript — on iOS it traps "
        "the swipe and a wheel over it never reaches #chat-log; clip it with showall.js "
        f"(makeClip) instead: {offenders}",
    )
    css = re.sub(r"/\*.*?\*/", " ", sheets["chat.css"], flags=re.S)
    clip = re.search(r"\.clip \{([^}]*)\}", css)
    assert clip and re.search(r"overflow:\s*clip", clip.group(1)), gotcha(
        "transcript-one-scroller",
        "`.clip` must be overflow: clip — `hidden` is still a scroll container "
        "(focus/find-in-page can scroll a preview out of place), `auto` is the trap itself",
    )
    for name, box in (("thinking.js", "text"), ("pills.js", "body")):
        js = (webui / name).read_text()
        assert re.search(rf"\.append\({box}, makeClip\({box}\)\)", js), gotcha(
            "transcript-one-scroller",
            f"{name} no longer clips its long body with makeClip — with the scroll box "
            "gone, a long body would just run on with no preview",
        )


def test_chat_log_has_no_rubber_band():
    """BK-040: #chat-log is `overscroll-behavior: none`, not `contain`. contain
    stops chaining but KEEPS the element's own rubber-band, and on the iPad a
    trackpad push past the bottom bounced against follow.js's pinned scrollTop
    writes — a visible jitter. The user's rule: at the end it just stops.

    Pinned in tests/test_conventions.py."""
    css = re.sub(r"/\*.*?\*/", " ", (_repo_root / "src/harness/gateway/webui/chat.css").read_text(), flags=re.S)
    log = re.search(r"(?:^|\})\s*#chat-log\s*\{([^}]*)\}", css)
    assert log and re.search(r"overscroll-behavior:\s*none\b", log.group(1)), gotcha(
        "chat-log-no-rubber-band",
        "#chat-log must keep `overscroll-behavior: none` — contain/auto bring back the "
        "bottom bounce that fights the pinned follow writes (jitter on a trackpad push)",
    )


def test_markdown_tables_scroll_via_wrapper_not_display_block():
    """`.md table { display: block }` took tables out of the browser's table
    layout: columns collapsed to min-content, cells stopped aligning, borders
    broke — the iPad-scroll intent now rides the .md-table-wrap div renderMd
    adds AFTER DOMPurify (wrapping pre-sanitize would splice strings over
    untrusted HTML). Source pin — the CSS regression, a wrap step moved before
    sanitize, a regex that matches no table, and a replacer that drops the
    markup it matched must each fail this (2026-10-16).

    Pinned in tests/test_conventions.py."""
    css = (_repo_root / "src/harness/gateway/webui/chat.css").read_text()
    table_rule = re.search(r"\.md table \{([^}]*)\}", css)
    assert table_rule, gotcha(
        "md-table-scroll-wrap", ".md table rule missing from chat.css"
    )
    body = table_rule.group(1)
    assert "display: block" not in body and "overflow-x" not in body, gotcha(
        "md-table-scroll-wrap",
        ".md table re-acquired display:block/overflow-x — that is the bug; "
        "scrolling belongs on the .md-table-wrap div",
    )
    wrap_rule = re.search(r"\.md-table-wrap \{([^}]*)\}", css)
    assert wrap_rule and "overflow-x: auto" in wrap_rule.group(1) and (
        "max-width: 100%" in wrap_rule.group(1)
    ), gotcha(
        "md-table-scroll-wrap",
        ".md-table-wrap rule missing its overflow-x/max-width — wide tables "
        "lost the in-bubble horizontal scroll",
    )
    js = (_repo_root / "src/harness/gateway/webui/dom.js").read_text()
    code = re.sub(r"/\*.*?\*/", " ", js, flags=re.S)
    code = re.sub(r"(?m)^\s*//.*$", " ", code)
    fn = re.search(r"export function renderMd\(.*?\n\}", code, re.S)
    assert fn, gotcha("md-table-scroll-wrap", "renderMd missing from dom.js")
    assert "DOMPurify.sanitize" in fn.group(0), gotcha(
        "md-table-scroll-wrap", "renderMd no longer sanitizes with DOMPurify"
    )
    assert "md-table-wrap" in fn.group(0), gotcha(
        "md-table-scroll-wrap",
        "renderMd no longer wraps tables — the CSS class would go unused "
        "and wide tables stop scrolling",
    )
    assert fn.group(0).index("DOMPurify.sanitize") < fn.group(0).index(
        "md-table-wrap"
    ), gotcha(
        "md-table-scroll-wrap",
        "the table wrap must be applied to DOMPurify's output — moving it "
        "before sanitize splices markup into untrusted HTML",
    )
    # The regex itself carries the fix; a wrap that matches nothing (or drops
    # the markup it matched) leaves the class unused and the table unscrolled.
    wrap = re.search(r"html\.replace\(\s*(/\S*/g)\s*,", fn.group(0))
    assert wrap, gotcha(
        "md-table-scroll-wrap",
        "renderMd's table wrap is no longer a single global regex over "
        "sanitized html — that one line is what adds .md-table-wrap",
    )
    pattern = wrap.group(1)
    tail = "<\\/table>/g"  # the source literal escapes the closing slash
    assert pattern.startswith("/<table") and pattern.endswith(tail), gotcha(
        "md-table-scroll-wrap",
        f"the wrap regex no longer spans <table …> through </table>: {pattern}",
    )
    assert "[^>]*" in pattern, gotcha(
        "md-table-scroll-wrap",
        "the wrap only matches a bare <table> — raw-HTML tables that carry "
        "attributes (border/style/class) then lose the in-bubble scroll",
    )
    assert "\\s\\S" in pattern, gotcha(
        "md-table-scroll-wrap",
        "the wrap regex can no longer cross newlines — marked's own tables are "
        "multi-line, so nothing would ever be wrapped",
    )
    assert "${m}" in fn.group(0), gotcha(
        "md-table-scroll-wrap",
        "the wrap replacer no longer re-emits the matched table markup — the "
        "wrapper must wrap the table, never replace it",
    )


def test_rendermd_wraps_code_blocks_with_copy_after_sanitize():
    """BK-056 criterion 1 (source half): renderMd splices a Copy button inside a
    .md-code-wrap over every <pre> — AFTER DOMPurify (splicing before sanitize
    wraps static markup over untrusted HTML, the exact failure the table pin
    guards on the table side) and AFTER the table wrap. The order is load-bearing:
    the table pin reads the FIRST html.replace in this function, so a code splice
    placed first re-targets THAT pin onto the <pre> regex and it reds with a
    misleading message (both pins red — measured, 2026-11-20). The button literal
    is static and carries type="button"; .md-copy is the anchor Step 3's delegated
    handler selects on, so a renamed class or a dropped ${m} (which would delete
    the matched code) must fail here, not in a browser. (2026-11-20)

    Pinned in tests/test_conventions.py."""
    js = (_repo_root / "src/harness/gateway/webui/dom.js").read_text()
    code = re.sub(r"/\*.*?\*/", " ", js, flags=re.S)
    code = re.sub(r"(?m)^\s*//.*$", " ", code)
    fn = re.search(r"export function renderMd\(.*?\n\}", code, re.S)
    assert fn, gotcha("md-copy-splice", "renderMd missing from dom.js")
    body = fn.group(0)
    # Same "/…/g replace" inventory the table pin reads: index 0 is the regex
    # THAT pin sees, so it must stay the table wrap; index 1 is this splice.
    patterns = re.findall(r"html\.replace\(\s*(/\S*/g)\s*,", body)
    assert len(patterns) >= 2, gotcha(
        "md-copy-splice",
        "renderMd no longer has two global-regex wraps — the Copy splice over "
        "<pre> is gone (fenced blocks lost their Copy button) or stopped being "
        "a single global html.replace over sanitized html",
    )
    assert patterns[0].startswith("/<table"), gotcha(
        "md-copy-splice",
        "the code-block splice moved BEFORE the table wrap — the table pin "
        "reads the FIRST html.replace in renderMd as the .md-table-wrap line, "
        "so it now reads the <pre> regex and goes red too; the table replace "
        "must stay first",
    )
    splice = patterns[1]
    tail = "<\\/pre>/g"  # the source literal escapes the closing slash
    assert splice.startswith("/<pre") and splice.endswith(tail), gotcha(
        "md-copy-splice",
        f"the splice regex no longer spans <pre …> through </pre>: {splice}",
    )
    assert "[^>]*" in splice, gotcha(
        "md-copy-splice",
        "the splice only matches a bare <pre> — raw-HTML pres that carry "
        "attributes (class/style) then never get the Copy button",
    )
    assert "\\s\\S" in splice, gotcha(
        "md-copy-splice",
        "the splice regex can no longer cross newlines — code blocks are "
        "multi-line, so nothing would ever be wrapped",
    )
    assert "DOMPurify.sanitize" in body, gotcha(
        "md-copy-splice", "renderMd no longer sanitizes with DOMPurify"
    )
    assert body.index("DOMPurify.sanitize") < body.index(splice), gotcha(
        "md-copy-splice",
        "the code splice no longer runs over DOMPurify's output — wrapping "
        "pre-sanitize HTML splices static markup into untrusted content",
    )
    # The splice has to REACH the return value. A bare `html.replace(...)`
    # statement (dropped assignment/return) leaves the regex, the literal and
    # the ordering all intact while no button ever renders — every check above
    # stays green (plant-and-remove, 2026-11-20).
    assert re.search(
        r"(?:return\s+html|html\s*=\s*html)\.replace\(\s*" + re.escape(splice), body
    ), gotcha(
        "md-copy-splice",
        "the Copy splice's result is discarded — html.replace(...) must be the "
        "returned expression (or assigned back to html before the return), else "
        "the button markup is computed and never rendered",
    )
    after = body[body.index(splice):]
    assert (
        '<div class="md-code-wrap"><button type="button" class="md-copy" '
        'aria-label="Copy code"><span class="md-copy-chip">${_COPY_ICON}'
        "</span></button>${m}</div>"
    ) in after, gotcha(
        "md-copy-splice",
        'the splice replacer no longer wraps the block (${m}) in a .md-code-wrap '
        'carrying the static icon button <button type="button" class="md-copy" '
        'aria-label="Copy code"><span class="md-copy-chip">${_COPY_ICON}</span>'
        "</button> — dropping ${m} deletes the code it matched; the button's "
        "type/class stop a form-submit and let Step 3's delegated handler find "
        "it; aria-label names the icon-only button for VoiceOver",
    )
    # The glyph is the button's whole visible meaning and is defined OUTSIDE
    # renderMd (_COPY_ICON): it must stay the copy mark — a .md-copy-i svg,
    # aria-hidden, carrying the two square outlines — or the icon-only button
    # renders blank and loses its only affordance with every pin above green.
    icon = re.search(
        r"const _COPY_ICON\s*=\s*(.*?)\nexport function renderMd", code, re.S
    )
    assert (
        icon
        and 'class="md-copy-i"' in icon.group(1)
        and 'aria-hidden="true"' in icon.group(1)
        and "<rect" in icon.group(1)
        and "<path" in icon.group(1)
    ), gotcha(
        "md-copy-splice",
        "_COPY_ICON (dom.js) no longer defines the copy glyph — a "
        '<svg class="md-copy-i"> with aria-hidden="true" and the two square '
        "outlines (<rect>/<path>) — the icon-only button would render empty",
    )


def test_copy_chip_reserves_a_gutter_so_no_code_glyph_sits_under_it():
    """BK-056 criterion 1, the half the splice pin cannot see: the Copy chip is
    an OVERLAY at the block's top-right (position: absolute, a sibling of the
    <pre>), so what the code must keep clear of is the chip's own width.

    Measured 2026-11-20 at 390px in WebKit AND Chromium (Playwright probe on a
    painted bubble, scratch workdir): without a reserved gutter the chip covered
    the tail of the longest line — 13px of the sample line's last glyphs — and
    because that line FIT the pre (scrollWidth == clientWidth, maxScroll 0)
    there was no scroll that could recover it; on an overflowing line max
    scroll still left ~61px under the chip. The fix keeps the design (same
    overlay, same sibling, no JS, no scroll container) and reserves chip + 8px
    INSIDE the <pre> — the scroll box — so the content edge stops left of the
    chip in BOTH ack states.

    2026-11-21, the icon redesign (the user: the 80x44 text chip was
    "awkwardly large … half the size ish, a copy icon … a square outline"):
    the chip is now a 32px icon square and the 44px iOS tap target moved onto
    the transparent button box around it. What this pin must hold together:
    --md-copy-w is the CHIP's size (identical in both ack states — the ack
    swaps the glyph, never the box), the gutter still derives from it (+ 8px
    = the chip's 4px inset + 4px breathing, the inset now the chip's margin
    against the corner-hugging box), and the tap target never shrinks below
    44px just because the visible chip did.

    Pinned in tests/test_conventions.py."""
    css = (_repo_root / "src/harness/gateway/webui/copybar.css").read_text()
    rules = _css_rules(css)
    bodies = {" ".join(sels): body for sels, body in rules}

    m = re.search(r"--md-copy-w\s*:\s*(\d+)px", bodies.get(".md-code-wrap", ""))
    assert m and 24 <= int(m.group(1)) <= 40, gotcha(
        "md-copy-gutter",
        "copybar.css --md-copy-w must be the icon chip's px size (24–40): the "
        "chip and the code's reserved gutter are both sized from it — above 40 "
        "it drifts back toward the bulky 80px text chip and eats code width, "
        f"below 24 the glyph crowds the chip (got {m.group(1) if m else 'no var'})",
    )

    pre_rule = [b for sels, b in rules if any(s.endswith("> pre") for s in sels)]
    assert pre_rule, gotcha(
        "md-copy-gutter",
        "copybar.css lost the `… > pre { padding-right: … }` rule: the overlay "
        "chip then covers the tail of wide code lines, and a line that FITS "
        "the pre cannot be scrolled out from under it at all (measured "
        "2026-11-20: maxScroll 0, 13px of glyphs unreachable)",
    )
    pad = re.search(
        r"padding-right\s*:\s*calc\(\s*var\(--md-copy-w\)\s*\+\s*(\d+)px\s*\)",
        pre_rule[0],
    )
    assert pad, gotcha(
        "md-copy-gutter",
        "the code <pre>'s reserved gutter no longer derives from --md-copy-w "
        "(chip + 8px = 4px inset + 4px breathing) — a hardcoded value "
        "drifts from the chip's width and the hidden-tail overlap returns "
        "silently",
    )
    assert int(pad.group(1)) >= 8, gotcha(
        "md-copy-gutter",
        "the reserved gutter dropped below the chip's 4px right inset + 4px "
        "breathing — the chip overlays the code's last glyphs again",
    )

    chip = bodies.get(".md-copy .md-copy-chip", "")
    assert re.search(r"width\s*:\s*var\(--md-copy-w\)", chip) and re.search(
        r"height\s*:\s*var\(--md-copy-w\)", chip
    ), gotcha(
        "md-copy-gutter",
        "the .md-copy-chip box no longer sizes BOTH axes from --md-copy-w: the "
        "rest and ack states must be the same square, or the wider state grows "
        "past the gutter and covers the line end while it stands",
    )
    assert re.search(r"margin\s*:\s*4px\s+4px\s+0\s+0", chip) or re.search(
        r"margin-right\s*:\s*4px", chip
    ), gotcha(
        "md-copy-gutter",
        "the chip lost its 4px top/right inset (margin: 4px 4px 0 0 against the "
        "corner-hugging button box) — the gutter calculation (chip + 4px inset "
        "+ 4px breathing) is stated for that inset; a re-inset chip needs the "
        "reserve recomputed and re-measured",
    )

    btn = bodies.get(".md-copy", "")
    assert (
        re.search(r"position\s*:\s*absolute", btn)
        and re.search(r"top\s*:\s*0", btn)
        and re.search(r"right\s*:\s*0", btn)
    ), gotcha(
        "md-copy-gutter",
        "the button box left position:absolute / top:0 / right:0 — it hugs the "
        "wrap corner so the 44px tap slop lands over the code (already the "
        "chip's), never on content outside the wrap (the old ::after "
        "hit-expander reason); the inset math above is stated for this anchor",
    )
    assert re.search(r"(?:min-)?width\s*:\s*44px", btn) and re.search(
        r"(?:min-)?height\s*:\s*44px", btn
    ), gotcha(
        "md-copy-tap-target",
        "the .md-copy tap target dropped below 44px on the BOX itself — iOS "
        "wants 44pt (Apple HIG). The visible chip is small by design; the "
        "target must not shrink with it, and a ::after hit-expander is "
        "forbidden (it would steal taps from content outside the wrap)",
    )


def _css_rules(css: str) -> list[tuple[list[str], str]]:
    """(selector list, body) for every innermost rule — @media wrappers fall
    away because their body holds braces. Comments are stripped first."""
    css = re.sub(r"/\*.*?\*/", " ", css, flags=re.S)
    return [
        ([s.strip() for s in sel.split(",")], body)
        for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
    ]


def _split_media(css: str) -> tuple[str, list[tuple[str, str]]]:
    """(rules outside any @media, [(condition, block body), …]) — `_css_rules` keeps
    the rules but throws the condition away, and for BK-015 the `max-width: 600px`
    gate is the reason desktop and iPad are untouched."""
    css = re.sub(r"/\*.*?\*/", " ", css, flags=re.S)
    outside: list[str] = []
    blocks: list[tuple[str, str]] = []
    i = 0
    for m in re.finditer(r"@media\s+([^{]+?)\s*\{", css):
        depth, j = 1, m.end()
        while j < len(css) and depth:
            depth += (css[j] == "{") - (css[j] == "}")
            j += 1
        outside.append(css[i : m.start()])
        blocks.append((" ".join(m.group(1).split()), css[m.end() : j - 1]))
        i = j
    outside.append(css[i:])
    return "".join(outside), blocks


def test_mobile_md_table_cells_size_on_words_not_glyphs():
    """BK-015 (2026-11-01): `.msg { word-break: break-word }` inherits into `td`/`th`,
    and that alias is a break opportunity for INTRINSIC sizing — a cell's min-content is
    ONE glyph (measured 9.3px). Auto table layout therefore shrank short columns to one
    character per line on the phone (the board table's "Pri" stacked P/r/i; COLLAPSE 12
    at 390px WebKit, 6 on chromium) and `.md-table-wrap`'s scroll never engaged because
    the table shrank to FIT instead of overflowing. The phone block sizes cells on WORDS
    (`word-break: normal` + `overflow-wrap: break-word`) over a 3em column floor, and
    long code spans/URLs break with `overflow-wrap: anywhere`: `break-word` inherited
    from the cell is not enough, since unlike `anywhere` it leaves min-content alone, so
    the token demands its unbroken width and pushes the column out of the bubble.
    Both halves measured in scratch/bk015 (report-fixed.json). The rules must live
    INSIDE `@media (max-width: 600px)` — desktop and iPad keep the sizing they shipped
    with (criterion 4; the iPad's narrowest is 744px).

    Pinned in tests/test_conventions.py."""
    css = (_repo_root / "src/harness/gateway/webui/chat.css").read_text()
    outside, blocks = _split_media(css)
    phone = " ".join(b for cond, b in blocks if re.search(r"max-width:\s*600px", cond))
    assert phone, gotcha(
        "md-table-word-sizing",
        "chat.css lost its @media (max-width: 600px) block — the phone table sizing has "
        "nowhere to live, and living outside the gate it would resize iPad/desktop too",
    )
    rules = _css_rules(phone)
    trap = (
        "the phone lost its word-level cell sizing: `.msg`'s `word-break: break-word` "
        "inherits into td/th and is a break opportunity for intrinsic sizing, so a cell's "
        "min-content is ONE glyph and auto table layout shreds short columns into one "
        "glyph per line (\"Pri\" stacked P/r/i at 390px) while .md-table-wrap's scroll "
        "never engages — the table shrinks to fit instead of overflowing (BK-015)"
    )

    def declared(target: str, prop: str) -> list[str]:
        return [
            m.group(1).strip()
            for sels, body in rules
            if target in sels
            for m in [re.search(rf"{prop}\s*:\s*([^;]+)", body)]
            if m
        ]

    for target in (".md th", ".md td"):
        assert declared(target, "word-break") == ["normal"], gotcha(
            "md-table-word-sizing",
            f"{target} does not set `word-break: normal` in the phone block "
            f"(found {declared(target, 'word-break') or 'nothing'}) — " + trap,
        )
        assert declared(target, "overflow-wrap"), gotcha(
            "md-table-word-sizing",
            f"{target} has no `overflow-wrap` in the phone block — with word-break off, "
            "a token wider than the column would overflow it instead of breaking: " + trap,
        )

    def em(value: str) -> float | None:
        m = re.fullmatch(r"([\d.]+)em", value)
        return float(m.group(1)) if m else None

    floors = [em(v) for t in (".md th", ".md td") for v in declared(t, "min-width")]
    fixed_shape = any(
        ".md-table-wrap table" in sels and re.search(r"table-layout\s*:\s*fixed", body)
        for sels, body in rules
    )
    assert fixed_shape or (
        len(floors) == 2 and all(f and f >= 2 for f in floors)
    ), gotcha(
        "md-table-word-sizing",
        "the phone cells lost their column floor (`min-width` >= 2em on th and td, or the "
        "`table-layout: fixed` shape): word-level sizing alone still leaves a column of "
        "nothing but long code spans a ONE-glyph min-content (starved 90px wrap: 35 line "
        "boxes for a 35-char token with the floor off, ~2 glyphs per line with 3em), and "
        "the floor is also what lifts the short columns off their bare word-min — " + trap,
    )

    anywhere = {
        s for sels, body in rules if re.search(r"overflow-wrap\s*:\s*anywhere", body) for s in sels
    }
    for target in (".md th code", ".md td code", ".md th a", ".md td a"):
        assert target in anywhere, gotcha(
            "md-table-word-sizing",
            f"`{target}` lost `overflow-wrap: anywhere` — the cell's inherited "
            "`break-word` breaks the token but leaves min-content at its unbroken width, "
            "so the column grows to the token and pushes the table out of the bubble "
            "instead of wrapping it (scratch/bk015 report-fixed.json: "
            "noCodeAnywhere / noAnchorAnywhere rows)",
        )

    # The gate is half the fix: the same sizing unconditioned re-sizes every table on
    # the iPad and desktop, which shipped fine (criterion 4).
    assert not any(
        (".md th" in sels or ".md td" in sels)
        and re.search(r"word-break|min-width|overflow-wrap", body)
        for sels, body in _css_rules(outside)
    ), gotcha(
        "md-table-word-sizing",
        "the phone cell sizing moved OUT of the @media (max-width: 600px) gate — "
        "desktop and iPad tables would change sizing with it (criterion 4)",
    )


def test_transcript_tappables_have_no_tap_highlight_and_a_pressed_state():
    """BK-026 (smoothness step 1): WebKit paints a dark rgba(0,0,0,.4) square
    over a tapped pill or thinking header — the "flash" on iPad/iPhone. Every
    tappable in the transcript turns the default highlight off AND carries an
    :active pressed state, or the tap loses its feedback entirely. :active
    only fires on iOS because follow.js has a touchstart listener on #chat-log.
    The browser half is the smoothness probe's tap_highlight sweep (computed
    style on WebKit); this is the offline source pin.

    Pinned in tests/test_conventions.py."""
    webui = _repo_root / "src/harness/gateway/webui"
    rules = [r for f in sorted(webui.glob("*.css")) for r in _css_rules(f.read_text())]
    for target in (".pill", ".think-head", ".md a", ".md summary", ".attach-open"):
        assert any(
            target in sels
            and re.search(r"-webkit-tap-highlight-color:\s*transparent", body)
            for sels, body in rules
        ), gotcha(
            "tap-highlight",
            f"{target} lost `-webkit-tap-highlight-color: transparent` — WebKit "
            "flashes a dark square over it on every tap",
        )
        assert any(
            any(s.startswith(target + ":active") for s in sels) and body.strip()
            for sels, body in rules
        ), gotcha(
            "tap-highlight",
            f"{target} has no :active pressed state — with the highlight off, "
            "a tap on it gives no feedback at all",
        )


def test_session_picker_new_chat_top_insert_and_atomic_swap():
    """Step 2 of the UI glitch sweep (2026-10-16). Two silent dropdown
    regressions: (a) handleChatEvent appendChild()ed a brand-new session at the
    BOTTOM, so it visibly jumped to index 1 when loadSessions() rebuilt the
    sorted list; (b) loadSessions() cleared with `sel.innerHTML = ""` before
    repopulating, so an open picker flashed blank. Both are browser-only JS with
    no JS test tier — source pins, like follow.js and the table wrap.

    Pinned in tests/test_conventions.py."""
    app = (_repo_root / "src/harness/gateway/webui/app.js").read_text()
    sessions = (_repo_root / "src/harness/gateway/webui/sessions.js").read_text()

    def code_only(text: str) -> str:
        c = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
        return re.sub(r"(?m)^\s*//.*$", " ", c)

    appc = code_only(app)
    sc = code_only(sessions)
    # (a) the fresh session lands at index 1 — before the current first session.
    # BK-019 Step 4: the insert moved into sessions.js's showNewChatOption —
    # the `pickerOpenNew` effect body both transports' fx maps bind (one
    # implementation, two bindings; design §9 permits re-pointing the pin).
    # app.js carrying its own copy again would be the drift this guards.
    opt = re.search(r"export function showNewChatOption\([^)]*\).*?\n\}", sc, re.S)
    assert opt, gotcha(
        "session-picker-top-insert",
        "showNewChatOption is gone from sessions.js — the pickerOpenNew fx "
        "binding has no single implementation for both transports to share",
    )
    assert re.search(
        r"\.insertBefore\(\s*o\s*,\s*sel\.children\[1\]\s*\|\|\s*null\s*\)", opt.group(0)
    ), gotcha(
        "session-picker-top-insert",
        "showNewChatOption no longer inserts a new session right after "
        "'+ New chat' (index 1, via sel.children[1]) — appending at the bottom "
        "makes it jump when loadSessions() rebuilds the sorted list",
    )
    # And the app.js session branch must not bottom-append the option again —
    # it routes through runstate's T02, whose pickerOpenNew effect reaches the
    # implementation above.
    assert 'ev.type === "session"' in appc and "sessionAnnounce" in appc, gotcha(
        "session-picker-top-insert",
        "app.js no longer routes the `session` frame through sessionAnnounce "
        "— the transport grew its own picker code again",
    )
    branch = appc[
        appc.index('ev.type === "session"') : appc.index('ev.type === "turn_complete"')
    ]
    assert "appendChild" not in branch, gotcha(
        "session-picker-top-insert",
        "the session branch appendChild()s the new option — that is the "
        "bottom-insert bug the fix replaced",
    )

    # (b) loadSessions() builds off-DOM and swaps in one call (no blank frame).
    # pwa-accurate-resume Step 2: the signature gained an OPTIONAL preloaded
    # list (boot-restore renders the list it already fetched) — deliberately
    # widened here in the same commit; the substance pinned below (atomic
    # swap, off-DOM build, array return) is untouched.
    fn = re.search(r"export async function loadSessions\([^)]*\).*?\n\}", sc, re.S)
    assert fn, gotcha(
        "session-picker-atomic-swap", "loadSessions missing from sessions.js"
    )
    body = fn.group(0)
    assert "innerHTML" not in body, gotcha(
        "session-picker-atomic-swap",
        "loadSessions still clears the dropdown with innerHTML — an open "
        "picker flashes blank mid-rebuild",
    )
    assert "createDocumentFragment" in body and "replaceChildren" in body, gotcha(
        "session-picker-atomic-swap",
        "loadSessions no longer builds off-DOM and swaps with replaceChildren — "
        "the atomic rebuild (no blank flash) is gone",
    )
    assert "return sessions" in body, gotcha(
        "session-picker-atomic-swap",
        "loadSessions stopped returning the sessions array — its callers read "
        "the `active` flags off it",
    )


def test_settings_subtab_is_a_scroll_containment_context():
    """Step 3 of the UI glitch sweep (2026-10-16), corrected same day on-device.

    `.subtab` needs `min-height: 0` AND a non-visible overflow: only then does
    `.cards`'s `flex: 1; overflow-y: auto` resolve against the pane's remaining
    space instead of its own content height.

    Containment alone is NOT the whole bug. iOS WebKit composites every
    touch-scrollable box as its own layer, and nested same-axis scrollers
    translate against each other mid-gesture: cards "swing" off their place on a
    phone swipe and snap back at rest. Headless Chromium cannot see this, which
    is why the first fix (adding `overflow-y: auto` to `.subtab`) measured green
    and still swung on a phone — it had stacked a THIRD nested scroller. The
    invariant that actually holds the device behaviour is ONE vertical touch
    scroller per pane:
      - `.subtab` stays `auto` (panes with no list, e.g. contacts, scroll);
      - `.subtab:has(> .cards)` drops to `hidden` — containment without a
        touch layer, so `.cards` is the only scroller;
      - `#tab-settings` must NOT be a scroller (as `auto` it was the outer layer);
      - the Schedules accordion, taller than a phone pane when open, caps and
        scrolls itself (a SIBLING of `.cards`, never an ancestor).

    Browser-only CSS with no JS tier — a source pin, like the table wrap and
    the session picker.

    Pinned in tests/test_conventions.py."""
    base = (_repo_root / "src/harness/gateway/webui/base.css").read_text()
    rule = re.search(r"\.subtab \{([^}]*)\}", base)
    assert rule, gotcha(
        "settings-pane-scroll-containment", ".subtab rule missing from base.css"
    )
    body = rule.group(1)
    assert "min-height: 0" in body, gotcha(
        "settings-pane-scroll-containment",
        "`.subtab` lost `min-height: 0` — a flex column keeps its auto minimum "
        "(content height) and the pane grows past the viewport again",
    )
    over = re.search(r"overflow(?:-y)?:\s*([a-z]+)", body)
    assert over and over.group(1) != "visible", gotcha(
        "settings-pane-scroll-containment",
        "`.subtab` no longer establishes a containment context (overflow "
        "visible or absent) — `.cards`'s flex:1 falls back to content height, "
        "the pane runs past the viewport and the cards detach off-screen: the "
        "2026-10-16 memory-cards bug",
    )
    panels = (_repo_root / "src/harness/gateway/webui/panels.css").read_text()
    cards = re.search(r"\.cards \{([^}]*)\}", panels)
    assert cards, gotcha(
        "settings-pane-scroll-containment", ".cards rule missing from panels.css"
    )
    cards_body = cards.group(1)
    assert "flex: 1" in cards_body and "overflow-y: auto" in cards_body, gotcha(
        "settings-pane-scroll-containment",
        ".cards lost flex:1/overflow-y:auto — it is the in-pane scroller for "
        "memory, schedules, runs and tools; without it the pane (not the cards) "
        "becomes the thing that scrolls and the fix has nothing to constrain",
    )
    # One-touch-scroller rule: list panes delegate to `.cards`, so the pane
    # itself never opens a second touch layer to parallax against it.
    delegate = re.search(r"\.subtab:has\(> \.cards\) \{([^}]*)\}", base)
    assert delegate, gotcha(
        "settings-pane-scroll-containment",
        "`.subtab:has(> .cards)` delegation rule missing — `.subtab` scrolls AND "
        "`.cards` scrolls: two nested same-axis touch layers, and iOS parallaxes "
        "the cards against the pane mid-swipe (the phone-only 'swing')",
    )
    d_over = re.search(r"overflow(?:-y)?:\s*([a-z]+)", delegate.group(1))
    assert d_over and d_over.group(1) in ("hidden", "clip"), gotcha(
        "settings-pane-scroll-containment",
        "`.subtab:has(> .cards)` must be hidden/clip — `auto` keeps a second "
        "touch scroller nested around `.cards` (iOS swing), `visible` loses the "
        "flex containment and the cards detach off-screen again",
    )
    # `#tab-settings` was the outermost of the three stacked scrollers.
    outer = re.search(r"#tab-settings \{([^}]*)\}", base)
    assert not (outer and "auto" in outer.group(1)), gotcha(
        "settings-pane-scroll-containment",
        "`#tab-settings` is a scroll container again — a third same-axis scroller "
        "wrapping every pane; iOS composites it separately and the panes parallax",
    )
    # The open Schedules/Memory accordion stays reachable without a pane scroller.
    acc = re.search(r"\.schedule-acc \{([^}]*)\}", panels)
    assert acc and "overflow-y: auto" in acc.group(1) and "max-height" in acc.group(1), gotcha(
        "settings-pane-scroll-containment",
        "`.schedule-acc` lost its self-scroll cap — with the pane no longer "
        "scrolling, an open create/edit form taller than a phone pane puts Save "
        "out of reach with nothing to scroll",
    )


def test_card_titles_cannot_widen_a_cards_pane():
    """Memory facts are free text — extraction writes long URLs and long
    hyphenated identifiers. `.card .title` is a FLEX container, so the fact text
    is an anonymous flex item with `min-width: auto`: it cannot shrink below
    min-content, and min-content of an unbreakable token is the WHOLE token. One
    such fact made the card 535px wide in a 393px phone pane, and `.cards` —
    whose `overflow-x` computes to `auto` from its `overflow-y: auto` — became a
    sideways scroller, so a diagonal swipe slid the cards off screen (the
    2026-10-16 "cards swing/detach" report; the cards were literally off the
    right edge). Triggers/Connections share the layout and never showed it,
    which is how it was pinned to content rather than layout.

    Two halves, both needed: `.title` breaks long tokens (like `.meta` already
    did), and `.cards` is a VERTICAL-only scroller so any future overflow
    degrades to clipped, never to swipe-the-cards-away.

    Browser-only CSS with no JS tier — a source pin.

    Pinned in tests/test_conventions.py."""
    panels = (_repo_root / "src/harness/gateway/webui/panels.css").read_text()
    title = re.search(r"\.card \.title \{([^}]*)\}", panels)
    assert title, gotcha(
        "cards-pane-no-horizontal-scroll", ".card .title rule missing from panels.css"
    )
    assert ("word-break" in title.group(1) or "overflow-wrap" in title.group(1)), gotcha(
        "cards-pane-no-horizontal-scroll",
        "`.card .title` lost its token breaking — an unbreakable fact (URL, long "
        "identifier) sets the card's min-content past the pane and the list "
        "becomes a sideways scroller: the memory-cards swing",
    )
    cards = re.search(r"\.cards \{([^}]*)\}", panels)
    assert cards, gotcha("cards-pane-no-horizontal-scroll", ".cards rule missing")
    ox = re.search(r"overflow-x:\s*([a-z]+)", cards.group(1))
    assert ox and ox.group(1) in ("hidden", "clip"), gotcha(
        "cards-pane-no-horizontal-scroll",
        "`.cards` is a two-axis scroller again (overflow-x computes to auto from "
        "overflow-y) — wide content becomes a sideways swipe instead of clipping",
    )


def test_tool_rows_cannot_starve_their_description_on_phones():
    """BK-016 (2026-11-02): at 390px the Schedule card's always-ask row rendered its
    186-word description ONE WORD PER LINE — a 14px-wide glyph column, 192 line boxes,
    9.14× a full-width control of the same text (scratch/bk016/baseline.json) — while
    the state label sat alone in the card's empty right half. `.tool-meta` was
    `flex: 1`, which IS `flex-basis: 0%`: the description track owned only the
    leftover, and the longest state label ("Always asks — schedule self-edits are
    always reviewed") is a `flex: 0 1 auto` sibling whose max-content basis is 310px —
    332 − 310 − 8(gap) = 14px of leftover (scratch/bk016/diagnosis.md). The fix
    (shape A, .claude/decisions.md): a real non-zero flex-basis on
    `.tool-row .tool-meta` PLUS `flex-wrap: wrap` on `.tool-row` inside a
    `@media (max-width: 600px)` gate.

    The two halves are ONE mechanism: under `flex-wrap: wrap`, line packing compares
    each item's HYPOTHETICAL main size, so a real non-zero basis converts the leftover
    track into a BUDGETED one — meta's basis + gap + the label's 310px can't share a
    332px line, and the label is forced onto its OWN line with no rule on the label
    side. And the basis is geometry-inert only where the row has room for basis +
    sibling bases + gap (content ≥ 558px, viewport ≥ 616px) — NOT merely where
    leftover is positive: in the 601–615px band the basis shares flex-shrink and the
    longest label can take a second line (panels.css comment carries the trap). No
    device width lives there; the gate mirrors BK-015's and widening it is BK-043's
    call — amend this pin in that change, not silently.

    Pinned structurally, not numerically (the clinic's step-2 read): any non-zero
    flex-basis wins (240px shipped; a tuning pass may retune it), and the wrap is
    gated at max-width ≤ 600px — a wider or absent gate re-decides the desktop
    geometry that measured 0-diff identical at 1280/744 (criterion 4). The basis half
    reads the CASCADE at 390px, not "any matching rule": among the flex-basis /
    flex-shorthand declarations on rules that TARGET the track — any selector ENDING
    `.tool-meta`; the class is built only inside `.tool-row` (settings.js
    renderToolRow + the Orphaned-grants row) — and that APPLY at 390px (un-gated, or
    a gate whose min/max-width admit 390; an unreadable width counts as applying),
    the winner is the most-specific, then last-in-source-order declaration, and it
    must be budgeted; any track rule above the base spec (0,2,0) must budget itself,
    because the pin cannot prove some even-more-specific rule saves every row a
    starve reaches. The first cut's "any rule budgets" read kept two silent greens
    the cleric proved (fix round 1): a later `.tool-row .tool-meta { flex: 1 }`
    re-starves by cascade ORDER and `#tools-list .tool-row .tool-meta { flex: 1 }`
    by SPECIFICITY — both RED now (battery E1/E4/E4b/E4c). Tuning the honest way
    stays GREEN: the budget moved inside a phone gate (E6), a starved basis parked
    behind a min-width the phone never hits (E5), a bare `.tool-meta` rule the base
    rule out-specifies (E7), and a comma-OR desktop query that excludes 390 in every
    branch (E10). Specificity is regex-scored — `:is(`/`:not(`/`:where(`/`:has(`
    count as most-specific rather than be under-read — and an `!important`
    declaration is lifted to most-specific too, because ignoring it (as the first cut
    did) lets a low-spec `!important` starve out-rank the budget unseen (E9; webui
    ships none — grep). The wrap half stays EXACT-selector (`.tool-row` alone) by
    the hand-back's direction: its contract is the ≤600px ceiling where false
    positives on the file's other real `flex-wrap: wrap` rules were the recorded
    risk, and a mis-specificated wrap rule would change desktop geometry (BK-043's
    ground), not starve the phone track.

    Honest per BK-020: 15 RED runs — the true pre-fix bytes (P0) plus fourteen
    structural mutations (M1–M8, E1, E4, E4b, E4c, E8, E9, each one logical change)
    — and GREEN on the shipped file plus four tuning allowances (E5–E7, E10); every
    case restores byte-exact and re-runs GREEN. The transcript is
    scratch/bk016/redproofs.txt.

    Pinned in tests/test_conventions.py."""
    panels = (_repo_root / "src/harness/gateway/webui/panels.css").read_text()
    outside, blocks = _split_media(panels)
    BASE_SPEC = (0, 2, 0)  # the shipped rule's specificity: `.tool-row .tool-meta`

    def spec(sel: str) -> tuple[int, int, int]:
        """(id, class, type) specificity, regex-scored. Functional pseudo-classes
        (`:is(`/`:not(`/`:where(`/`:has(`) score their ARGUMENTS, which a regex can't
        follow in — treated as most-specific, so an exotic selector gets asked to
        budget the track (over-read) rather than under-read into a silent green."""
        if any(p in sel for p in (":is(", ":not(", ":where(", ":has(")):
            return (9, 9, 9)
        ids = len(re.findall(r"#[\w-]+", sel))
        cls = len(re.findall(r"\.[\w-]+|\[[^\]]*\]|:(?!:)[\w-]+", sel))
        typ = len(re.findall(r"(?:^|[\s>+~])[a-z][\w-]*(?![\w-])", sel, re.I))
        return (ids, cls, typ)

    def targets_track(sel: str) -> bool:
        """A selector hits the description track when it ENDS on `.tool-meta`: the
        class is built only inside `.tool-row` (settings.js renderToolRow and the
        Orphaned-grants row), so even `#tools-list .tool-meta` or a bare `.tool-meta`
        lands on the real rows — a "contains `.tool-row`" match would miss both."""
        return sel.endswith(".tool-meta")

    def applies_at_phone(cond: str) -> bool:
        """Does an @media condition admit a 390px viewport? em/rem convert at the
        initial 16px, and a comma is an OR — one admitting branch is enough, so a
        `@media (max-width: 600px), (min-width: 900px)` starve can't hide behind its
        excluding sibling. A width the regex can't read (calc(), range syntax,
        `(hover: none)`) admits 390 — a rule behind it COULD be what starves the
        phone, so it must budget the track; only a width that provably EXCLUDES 390
        in EVERY branch exempts a rule (this is the tuning allowance a min-width gate
        buys)."""

        def branch(part: str) -> bool:
            def px(m: re.Match) -> float:
                return float(m.group(1)) * (16.0 if m.group(2) != "px" else 1.0)

            mn = re.search(r"min-width:\s*(\d+(?:\.\d+)?)(px|em|rem)", part)
            mx = re.search(r"max-width:\s*(\d+(?:\.\d+)?)(px|em|rem)", part)
            return (px(mn) if mn else 0.0) <= 390 <= (px(mx) if mx else float("inf"))

        # Split on TOP-LEVEL commas only (a comma inside :is()/calc() stays put).
        parts: list[str] = []
        depth = start = 0
        for i, ch in enumerate(cond):
            depth += (ch == "(") - (ch == ")")
            if ch == "," and depth == 0:
                parts.append(cond[start:i])
                start = i + 1
        parts.append(cond[start:])
        return any(branch(p) for p in parts)

    def budgeted(value: str) -> bool:
        v = value.lower()
        # Content-sized and initial-valued keywords all reopen the 310px contest:
        # flex-basis's initial value is `auto`, and `initial`/`unset`/`inherit` resolve
        # to it — reading any of them as a budget would keep the pin green while the
        # track starved (BK-020's silent-green class).
        if v in (
            "auto",
            "content",
            "none",
            "min-content",
            "max-content",
            "fit-content",
            "initial",
            "inherit",
            "unset",
            "revert",
            "revert-layer",
        ):
            return False
        if v.startswith("var("):
            return False  # unprovable statically: never let it read as a budget
        calc = re.fullmatch(r"calc\((.*)\)", v)
        if calc:  # calc(0px) is still zero; any non-zero term is a real budget
            return re.search(r"[1-9]", calc.group(1)) is not None
        return re.fullmatch(r"0(\.0+)?(px|em|rem|ch|pt|%)?", v) is None

    # The CASCADE read at 390px, not "any matching rule" (fix round 1, hand-back 1):
    # among the flex-basis / flex-shorthand declarations on rules that target the
    # track AND apply at 390px, the winner is the most specific, then the last in
    # source order — a later `flex: 1` re-starves by cascade order exactly like the
    # pre-fix file did, so "some rule budgets it" is not enough. `_css_rules(panels)`
    # on the WHOLE file yields innermost rules in source order with the @media
    # prelude dropped (verified against the shipped file); whether a rule sits behind
    # a phone-width gate comes from `_split_media`'s blocks matched by rule text —
    # identical text resolves identically wherever it sits, so key membership is
    # sound, and a rule appearing ONLY behind a 390-excluding gate is the exempted
    # desktop tuning. webui ships no `!important` (grep); one appearing is read as
    # most-specific rather than ignored, so it cannot out-rank the budget unseen.
    def key(rule: tuple[list[str], str]) -> tuple[tuple[str, ...], str]:
        sels, body = rule
        return (tuple(sels), body)

    phone_keys = {key(r) for r in _css_rules(outside)} | {
        key(r)
        for cond, body in blocks
        if applies_at_phone(cond)
        for r in _css_rules(body)
    }

    decls: list[tuple[tuple[int, int, int], int, list[str], str]] = []
    for order, rule in enumerate(_css_rules(panels)):
        sels, body = rule
        hits = [s for s in sels if targets_track(s)]
        if not hits or key(rule) not in phone_keys:
            continue  # not the track at 390px — e.g. a starve parked in a min-width gate
        found = list(re.finditer(r"(?<![-\w])(flex-basis|flex)\s*:\s*([^;{}]+)", body))
        if not found:
            continue  # the cascade is per-property: a rule without one can't win THIS one
        # `!important` starts its own cascade origin: it beats every normal
        # declaration regardless of specificity, and inside that origin specificity
        # then order decide exactly as below. Within a block the last IMPORTANT
        # declaration beats a later normal one, so pick it and lift its spec to
        # most-specific — otherwise a low-specificity `!important` starve would lose
        # to the shipped budget in this read while winning in the browser (E9).
        important = [m for m in found if re.search(r"!\s*important\s*$", m.group(2), re.I)]
        pick = important[-1] if important else found[-1]
        prop = pick.group(1)
        value = re.sub(r"!\s*important\s*$", "", pick.group(2).strip(), flags=re.I)
        if prop == "flex-basis":
            basis = value.split()[0]
        else:
            # flex shorthand: the non-numeric token is the basis; none = 0%. `flex: 1`
            # IS `flex-basis: 0%` — the starved shape must never read as budgeted.
            basis = next((t for t in value.split() if not re.fullmatch(r"[\d.]+", t)), "0%")
        decls.append(
            ((9, 9, 9) if important else max(spec(s) for s in hits), order, hits, basis)
        )

    def shown(d: tuple) -> str:
        return f"`{', '.join(d[2])}` → basis `{d[3]}` spec {d[0]}"

    winner = max(decls, key=lambda d: (d[0], d[1])) if decls else None
    assert winner is not None and budgeted(winner[3]), gotcha(
        "tools-row-starved-description",
        "`.tool-row .tool-meta` no longer budgets its track"
        + (
            f" — the declaration that wins the cascade at 390px is {shown(winner)}"
            if winner
            else " — no rule applying at 390px declares flex-basis on the track, and "
            "the initial `auto` is content-sized"
        )
        + f" (track declarations applying at 390px, source order: "
        f"{[shown(d) for d in decls] or 'none'}). `flex: 1` IS `flex-basis: 0%` — the "
        "description then owns only the leftover after the state label's max-content "
        "hypothetical size, and the longest label (310px in a 332px card content box) "
        "eats it whole: at 390px the description wrapped one word per line into a "
        "14px × 3339px glyph column, 192 line boxes, 9.14× the full-width control "
        "(BK-016, scratch/bk016/baseline.json). `0` and `auto` are just as inert as "
        "`flex: 1` — including one re-declared AFTER the budgeted rule by a same- or "
        "more-specific selector, which is how a later 'cleanup' silently re-opens BK-016.",
    )

    # Fail-closed companion (hand-back 2): a track rule above the base spec wins over
    # the shipped rule wherever the file puts it, and the pin cannot prove that some
    # even-more-specific budget covers EVERY row the starve reaches — so any such rule
    # must budget the track itself.
    over = [d for d in decls if d[0] > BASE_SPEC and not budgeted(d[3])]
    assert not over, gotcha(
        "tools-row-starved-description",
        f"rules MORE specific than `.tool-row .tool-meta` starve the track: "
        f"{[shown(d) for d in over]} — spec above {BASE_SPEC} beats the base rule "
        "wherever source order puts it: `#tools-list .tool-row .tool-meta { flex: 1 }` "
        "lands on the real rows (settings.js renders them into `#tools-list`) and "
        "re-opens BK-016 exactly as it shipped. Any track-targeting rule above "
        "(0,2,0) must declare a budgeted basis itself.",
    )

    def row_wrap_values(rules: list[tuple[list[str], str]]) -> list[str]:
        return [
            m.group(1).split()[0]
            for sels, body in rules
            if ".tool-row" in sels
            for m in [re.search(r"flex-wrap\s*:\s*([^;{}]+)", body)]
            if m
        ]

    def phone_gate(cond: str) -> bool:
        m = re.search(r"max-width:\s*(\d+(?:\.\d+)?)(px|em|rem)", cond)
        return bool(m) and float(m.group(1)) <= (600 if m.group(2) == "px" else 37.5)

    # (b1) the wrap lives inside a ≤600px gate — the half that gives each track its own
    # line once the basis made the hypothetical sizes real.
    gated = [(cond, v) for cond, body in blocks for v in row_wrap_values(_css_rules(body))]
    in_phone = [v for cond, v in gated if phone_gate(cond)]
    assert "wrap" in in_phone, gotcha(
        "tools-row-starved-description",
        f"`.tool-row` has no `flex-wrap: wrap` inside a max-width ≤ 600px query "
        f"(values found in such gates: {in_phone or 'none'}; the file's @media "
        f"conditions: {[c for c, _ in blocks] or 'none'}). The basis half only pays off "
        "WITH the wrap: under wrap, line packing compares hypothetical sizes (meta's "
        "basis + gap + the label's 310px), so the label takes its own line instead of "
        "starving the description. Do not 'fix' wider viewports by widening this gate "
        "or dropping it: basis inertness needs room for basis + sibling bases + gap "
        "(content ≥ 558px, viewport ≥ 616px), NOT merely positive leftover — 601–615px "
        "is where that trap bites, and BK-043 owns the tablet widths.",
    )
    # (b2) and NO wrap anywhere else — un-gated OR inside a wider gate: desktop and iPad
    # rows ship unwrapped and measured 0-diff identical inside the gate (1280 and 744,
    # both engines). A second, wider gate is how the ceiling gets widened one block at
    # a time, so it is the same failure as no gate at all.
    stray = [
        f"{cond} → {v}"
        for cond, v in gated
        if not phone_gate(cond) and v in ("wrap", "wrap-reverse")
    ] + [
        f"un-gated → {v}"
        for v in row_wrap_values(_css_rules(outside))
        if v in ("wrap", "wrap-reverse")
    ]
    assert not stray, gotcha(
        "tools-row-starved-description",
        f"`.tool-row` wraps outside a max-width ≤ 600px query ({stray}) — desktop/iPad "
        "rows shipped unwrapped and measured identical pre/post only because the gate "
        "holds (criterion 4); a wider (or un-gated) wrap re-decides the tablet band for "
        "them and pre-empts BK-043. If BK-043 moves this gate, amend this pin in the "
        "same change.",
    )


def test_transcript_replay_buffers_live_events():
    """Opening a still-RUNNING session replays stored messages while live
    events keep arriving: unbuffered, they paint above the not-yet-fetched
    history and their tool_results finish the replay's pills (scheduled-run
    sessions rendered as missing/garbled tool calls, 2026-10-16). So
    dispatchStream must BUFFER events while renderSession replays, and the
    release must belong to the NEWEST renderSession — an older call releasing
    the flag while the newest replay is mid-fetch reopens the same race. The
    replay side passes its pill explicitly, never through the shared global.

    Amended 2026-10-17 (thinking-block-vanish): the flush is now conditional —
    after a NORMAL render the buffer flushes as before; after a RECOVERY render
    it is DISCARDED: those events are the just-completed turn rerouted
    mid-fetch, already contained in the authoritative replay — flushing them
    repaints the stale tail over it.

    Amended 2026-10-18 (pwa-accurate-resume Step 7): the flag-and-shadow pair
    (_replaying + _pendingEvents) is ONE state — `_buffer`, null when no
    replay owns the DOM — and recovery is a PARAMETER
    (renderSession(id, recovering)), nothing ambient to arm.

    Browser-only JS with no JS tier — a source pin, like follow.js.

    Pinned in tests/test_conventions.py."""
    js = (_repo_root / "src/harness/gateway/webui/transcript.js").read_text()

    assert re.search(
        r"export function dispatchStream\(ev\) \{\s*"
        r"(?://[^\n]*\n\s*)*"
        r"if \(_buffer\) \{[^}]*_buffer\.push\(ev\)[^}]*return;",
        js,
    ), gotcha(
        "replay-event-queue",
        "dispatchStream no longer buffers events while a replay is in flight — "
        "events arriving during renderSession's fetch paint above the replayed "
        "history and race its pill state",
    )

    body = js[js.index("export async function renderSession"):]
    assert "_buffer = []" in body and body.index("_buffer = []") < body.index(
        "await api("
    ), gotcha(
        "replay-event-queue",
        "renderSession must open the buffer BEFORE awaiting the message fetch — "
        "the events worth buffering arrive during that window",
    )
    assert re.search(
        r"if \(seq === renderSeq\) \{(?:\s|//)*const queued = _buffer;"
        r"(?:\s|//)*_buffer = null;",
        body,
    ), gotcha(
        "replay-event-queue",
        "the buffer release is no longer owned by the newest renderSession (a "
        "seq === renderSeq check) — a superseded call releasing it unlocks the "
        "screen mid-replay of the newest one",
    )
    assert re.search(
        r"_buffer = null;.{0,300}?if \(recovering\) \{\s*"
        r"(?://[^\n]*\n\s*)*"
        r"tlog\(\"renderSession:flush\", \{ seq, queued: queued\.length, discarded: true \}\);\s*"
        r"\} else \{\s*"
        r"(?://[^\n]*\n\s*)*"
        r"tlog\(\"renderSession:flush\", \{ seq, queued: queued\.length \}\);\s*"
        r"(?://[^\n]*\n\s*)*"
        # Amended 2026-10-18 (pwa-accurate-resume Step 6): flushed events land
        # on the REBUILT DOM, so the run's seq marks (replay.js) must cover
        # them — the sink gate marks a slot that resetTranscript then clears,
        # and unmarked flushes would be re-painted by the next /live resync.
        # But an event the /messages live join already painted (it reached the
        # sink during the fetch AND sat in the join's tail) must be SKIPPED,
        # or the reopen double-paints it (cleric, Step 6) — flushBuffered owns
        # that rule (replay.js).
        r"flushBuffered\(id, queued, dispatchStream\);\s*\}",
        body,
        re.S,
    ), gotcha(
        "replay-event-queue",
        "buffered events must FLUSH (in arrival order, onto the replayed tail, "
        "skipping anything the /messages live join already painted, and "
        "marking the rest for the seq dedupe) after a NORMAL render but be "
        "DISCARDED (cleared, never dispatched) after a RECOVERY render — "
        "dropping the flush loses events; dropping the discard repaints the "
        "completed turn's stale tail over the fresh replay; flushing the "
        "join's own tail double-paints it (2026-10-17 thinking-block-vanish, "
        "Step 6 reopen-dedupe)"
    )

    pills = (_repo_root / "src/harness/gateway/webui/pills.js").read_text()
    assert re.search(
        r"function finishToolPill\(isError, text, chars, pill\)",
        pills,
        # pills.js (BK-017 LOC split) — the signature pin follows the function
    ), gotcha(
        "replay-event-queue",
        "finishToolPill lost its explicit pill parameter — replayed results "
        "again resolve through the shared pendingPill global"
    )
    assert js.count(", null, pill);") == 2, gotcha(
        "replay-event-queue",
        "both replay paths (content_blocks + legacy rows) must pass the pill "
        "they just created to finishToolPill explicitly (startToolPill's "
        f"return, since the pills.js split); found {js.count(', null, pill);')}"
    )
    # ...and the pill passed must BE that call's pill: startToolPill's return.
    # Delete the `return pill` and `const pill = startToolPill(...)` is
    # undefined, finishToolPill falls back to the shared pendingPill, and the
    # count above stays green — the old silent wrong-pill behaviour, restored
    # by a one-word edit (2026-10-29 review).
    assert js.count("const pill = startToolPill(") == 2, gotcha(
        "replay-event-queue",
        "a replay path no longer binds its OWN pill from startToolPill's "
        f"return; found {js.count('const pill = startToolPill(')} binding(s)"
    )
    assert re.search(r"pendingPill = pill;\s*\n\s*return pill;", pills), gotcha(
        "replay-event-queue",
        "startToolPill must RETURN the pill it created (replay passes this "
        "return explicitly) — without it finishToolPill resolves through the "
        "shared pendingPill again and a live event can repoint which pill a "
        "replayed result finishes"
    )


def test_pill_drawer_opens_only_on_the_users_tap():
    """Step 3b (frontend-smoothness, 2026-10-31): a tool pill's drawer opens and
    closes ONLY when the user taps it. finishToolPill used to force-open every
    failed pill, and it runs on every session replay too — so each re-render
    (chat switch, resume heal, observe heal) re-opened failed pills the user
    had closed, and a later failure in the row stole the drawer the user had
    open. The behaviour is proven in a real WebKit by
    scratch/smoothness_probe/pills.py; this pin keeps the one-caller shape.

    Browser-only JS with a DOM at import (no jsunit tier) — a source pin.

    Pinned in tests/test_conventions.py."""
    pills = (_repo_root / "src/harness/gateway/webui/pills.js").read_text()
    calls = re.findall(r"(?<!function )\btogglePill\(([^)]*)\)", pills)
    assert calls == ["row, pill"], gotcha(
        "pill-tap-only-toggle",
        "togglePill must have exactly ONE caller, the pill's click handler, "
        f"with no force argument; found calls {calls} — any programmatic open "
        "re-runs on every session replay and re-opens drawers the user closed",
    )
    assert re.search(
        r'addEventListener\("click", \(\) => togglePill\(row, pill\)\)', pills
    ), gotcha(
        "pill-tap-only-toggle",
        "the pill's click handler no longer calls togglePill(row, pill) — the "
        "user's tap must stay the one way a drawer opens or closes",
    )
    # Three writes: ensurePillRow's init, togglePill's close and open. A
    # fourth is a drawer opened (or closed) outside the user's tap.
    writes = re.findall(r"_openPill = ", pills)
    assert len(writes) == 3, gotcha(
        "pill-tap-only-toggle",
        f"row._openPill is written {len(writes)} times in pills.js (expected 3: "
        "ensurePillRow's init + togglePill's close/open) — something else "
        "opens or closes a drawer outside the user's tap",
    )


def test_recovery_renders_arm_and_consume_the_discard_flag():
    """The stale-buffer discard (thinking-block-vanish, 2026-10-17) rewritten
    for the Step-7 collapse. The old shape — a module-level `_recovering` armed
    immediately before each of three refetch sites — is what let the bug class
    RETURN: the flag was consumed synchronously at renderSession entry to stop
    a superseded recovery render leaking it into the next NORMAL render (whose
    live events would then be discarded as stale and LOST), and that
    arm/consume discipline existed only because the state was ambient. A
    parameter cannot leak: every recovery render states its purpose AT THE
    CALL (renderSession(id, recovering)), so this pin now guards the collapse
    itself —

    (1) the ambient flag is gone for good: no `_recovering`, no
        `setRecovering` anywhere in the webui (their leak class is impossible
        by construction only while nothing ambient exists);
    (2) ONE resync entry point owns every recovery decision: BK-019 Step 4
        moved it from events.js into runstate.js (BK-034: split verbatim
        into resync.js at the line cap) — resyncVerdict (T27) is the
        only verdict tree, called by runDoneHeal, visibleResume and
        watchdogTick (the old resyncRun name is gone, and events.js asks
        /live zero times itself — a second decision tree is what drifted
        before);
    (3) every heal states the discard at the call: BOTH routers' fx maps
        bind the rerenderHeal/rerenderCold tokens to renderSession WITH the
        discard args (the third argument is BK-017's preserveRead, likewise
        stated at the call);
    (4) the one state is ONE write each way, and both writes live in
        runstate.js alone (arm: socketDied; clear: abandonRun) — the
        transports write neither (the full write-ownership pin is
        test_runstate_is_the_only_writer_of_the_lifecycle_fields).

    BK-020 step 4: the TRANSITION half of (3) retired — the jsunit tier
    executes it on the real modules and its checks are the pins now:

      runstate.test.js "run_done heal (T17, P3): the event IS the verdict —
          /live is NEVER asked (run_done can't be served by it)" (run_done
          hands the entry point the server's OWN terminal word — the `true`
          argument — and the terminal branch carries the rerenderHeal effect
          before the verdict returns)
      runstate.test.js "cold-join (T27, P4 identity): a batch the slot
          cannot vouch for repairs via the ONE fetch — never a gap fill"
          (the rerenderCold push under the screen-and-not-replaying guard,
          carrying the batch's own terminal verdict as the discard
          argument; its mid-replay arm) + "cold-join (T27, P4 identity): an
          off-screen cold join repairs the STATE and renders NOTHING — the
          screen half of the guard" (the screen arm).

    The probe exercises the run_done heal end-to-end; the visibilitychange and
    watchdog call sites and the no-ambient-flag shape are source-only.

    Pinned in tests/test_conventions.py (wiring) + the named tier checks
    (behaviour)."""
    root = _repo_root / "src/harness/gateway/webui"
    events = (root / "events.js").read_text()
    app = (root / "app.js").read_text()
    runstate = (root / "runstate.js").read_text()
    # BK-034 split runstate.js at its line cap: the verdict half (T27 and its
    # askers T17/T20/T21) moved verbatim to resync.js. The tree pins below
    # read THAT file; runstate.js keeps the field writes (abandonRun's clear,
    # socketDied's arm) and must hold no copy of the tree.
    resync = (root / "resync.js").read_text()
    state = (root / "state.js").read_text()

    # (1) The ambient discard flag stays dead. Its arm/consume dance was the
    # leak; the parameter replaced it 2026-10-18 (Step 7). The claim is
    # "nowhere in the webui", so the scan reads EVERY webui JS file: an
    # ambient flag reintroduced in replay.js or thinking.js is the same leak
    # class, wherever it sits.
    ambient = {f.name: f.read_text() for f in sorted(root.rglob("*.js"))}
    hits = sorted(
        name
        for name, text in ambient.items()
        if "_recovering" in text or "setRecovering" in text
    )
    assert not hits, gotcha(
        "replay-event-queue",
        "the ambient recovery flag is back (_recovering / setRecovering) in "
        f"{', '.join(hits)} — three arm sites around one consumed module "
        "boolean is the exact shape the stale-tail class returned through; "
        "recovery is the renderSession `recovering` PARAMETER now (this is a "
        "SUBSTRING ban: a doc comment naming the retired flag trips it too — "
        "reword the comment)",
    )
    # (2) One entry point, three callers — and it no longer lives in events.js.
    # BK-019 Step 4: the verdict TREE is runstate's resyncVerdict (T27);
    # resyncRun must stay dead (a second tree beside T27 is the drift class
    # both collapses exist to kill). BK-034 moved it to resync.js: it appears
    # there only as the definition plus the runDoneHeal / visibleResume /
    # watchdogTick / observeTick (BK-034's observe watch: the observed run
    # asks the SAME tree) call sites, and NOWHERE else in the webui.
    assert "resyncRun" not in events and "resyncRun" not in app, gotcha(
        "replay-event-queue",
        "the old resyncRun entry point is back in a transport — Step 4 moved "
        "the ONE tree out of events.js (BK-034: it is resync.js's "
        "resyncVerdict now, T27); a copy beside it can drift",
    )
    def _code(text: str) -> str:  # prose names the entry point everywhere
        text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
        return re.sub(r"//[^\n]*", " ", text)

    callers = {f.name: _code(f.read_text()).count("resyncVerdict(")
               for f in sorted(root.glob("*.js")) if f.name != "resync.js"}
    callers = {k: v for k, v in callers.items() if v}
    assert resync.count("resyncVerdict(") == 5 and not callers, gotcha(
        "replay-event-queue",
        "resync.js must hold exactly the resyncVerdict definition plus its "
        "four call sites (runDoneHeal, visibleResume, watchdogTick, and "
        "BK-034's observeTick) and no other webui module may call it — found "
        f"{resync.count('resyncVerdict(')} in resync.js, elsewhere {callers}; "
        "a second heal path outside the entry point is a second decision "
        "tree that can drift",
    )
    # The /live question is asked ONCE, inside the entry point; the transports
    # hand the fetch in as a dep (RUN_DEPS) and never call it themselves.
    assert events.count("fetchLive(") == 0 and app.count("fetchLive(") == 0, gotcha(
        "replay-event-queue",
        "a transport calling fetchLive directly is a second verdict path — "
        "the /live ask belongs to resyncVerdict alone (injected via deps)",
    )
    assert resync.count("deps.fetchLive(") == 1 and "deps.fetchLive(" not in runstate, gotcha(
        "replay-event-queue",
        "the resync entry point must ask /live exactly once per verdict — a "
        "second deps.fetchLive call is a second ask beside the one tree",
    )
    # (3) Heals state the discard at the call, not through an armed flag.
    # Step 4: the transition pushes the rerender EFFECT and the routers' fx
    # maps bind the token to renderSession WITH the discard args. BK-020
    # step 4 retired the PUSH half into the tier — the run_done `true` arg
    # and the rerenderHeal-before-return sit in the T17 heal check, the
    # guarded rerenderCold push in the two T27 cold-join checks (all named
    # in the docstring; red-proven N1-N4, scratch/bk020/redproofs.txt). The
    # BINDING half stays: the fx maps live in app.js/events.js, DOM-at-
    # import — the tier structurally cannot see them.
    for transport in (events, app):  # both fx maps state the discard at the binding
        assert re.search(
            r"rerenderHeal:\s*\(id\) =>\s*renderSession\(id, true, true\)", transport
        ) and re.search(
            r"rerenderCold:\s*\(id, terminal\) =>\s*renderSession\(id, terminal, true\)",
            transport,
        ), gotcha(
            "replay-event-queue",
            "an fx map no longer binds rerenderHeal/rerenderCold to "
            "renderSession with the discard (+preserveRead) arguments — the "
            "heal/join render must CARRY the discard, stated at the call",
        )
    # (4) The one state, one write each way (arm in socketDied, clear in
    # abandonRun) — and after Step 4 BOTH live in runstate.js alone. The
    # exhaustive no-stray-writes claim is the dedicated pin below; this is the
    # Step-7 shape's successor: one owner, not scattered sites.
    # multi-chat-stop: ui.resync is a MAP keyed by session (two dropped streams
    # recover independently) — the arm is an ENTRY write, the clear an entry
    # delete, and the map itself is never reassigned outside state.js.
    assert runstate.count("delete ui.resync[") == 1, gotcha(
        "replay-event-queue",
        "abandonRun is THE owner of ui.resync's clear — scattered clears are "
        "how pendingChat/catchingUp drifted apart",
    )
    assert len(re.findall(r"ui\.resync\[[^\]]+\] = \{", runstate)) == 1, gotcha(
        "replay-event-queue",
        "socketDied (T15) is THE arming site of ui.resync — a second arm is a "
        "second recovery-state producer",
    )
    assert "ui.resync =" not in runstate, gotcha(
        "replay-event-queue",
        "ui.resync is reassigned whole — a single-slot write would overwrite "
        "another chat's recovery (multi-chat-stop: entries only)",
    )
    assert "ui.resync =" not in events and "ui.resync =" not in app, gotcha(
        "replay-event-queue",
        "a transport writes ui.resync again — the transports route through "
        "transitions now; the field has exactly one writer module (runstate.js)",
    )
    assert "catchingUp" not in state and "pendingChat" not in state, gotcha(
        "replay-event-queue",
        "the TWO-flag state is back in state.js — resync = {id, seen} is the "
        "one recovery state (Step 7 collapse)",
    )


def test_resume_branches_on_live_not_the_capped_sessions_page():
    """pwa-accurate-resume Step 6: the two "the run finished while I was away"
    verdicts (visibilitychange + the detach watchdog) must ask the RUN — GET
    /api/chat/{sid}/live's `active` predicate (gateway/live.py) — never the
    CAPPED 50-row /api/sessions page. A row's `active` is registry membership
    (stale through the done→_reap tick) and an off-page live run reads as
    ABSENT on that page; either lie armed a mid-call PERSISTED-store render
    that wipes the on-screen partial head (probe_live's partial-head-
    survives; decisions 2026-10-17 amended).

    BK-020 step 4: the verdict TREE retired — the jsunit tier executes
    resync.js on the real modules and its checks are the pins now:

      runstate.test.js "T27 (P1+P2): the branch is `active` ITSELF — an
          inactive answer that carries a seq is still terminal, never live"
          (the branch keys on `active` itself, never on seq presence)
      runstate.test.js "verdict tree (T27, P1+P4): offline / missing /
          stale are side-effect-free" + "watchdog (T21, P2 §10.4): a tick
          RETURNS the verdict and holds NO timer state" (the ONE tree
          answers offline / missing / terminal; folding ANY verdict into
          another reddens their eqs)
      runstate.test.js "resume (T20→T27 gap-fill, P1): the ring tail paints
          into the EXISTING DOM, watermarked from the response's own seq"
          (the gap-fill paint suppressed mid-replay by the injected
          isReplaying dep — this pin's last assert reduced to the
          events.js supply half it cannot see)

    What stays below is the transport wiring the tier structurally cannot
    see (events.js is DOM-at-import): the capped page stays dead, fetchLive
    is INJECTED and never called, and the isReplaying predicate is supplied.

    Pinned in tests/test_conventions.py (wiring) + the named tier checks
    (behaviour); the resume path end-to-end by probe_live."""
    root = _repo_root / "src/harness/gateway/webui"
    events = (root / "events.js").read_text()
    # The two SUPPLY pins below read RUN_DEPS's literal, comments stripped: a
    # dep named in an import line OR in a comment inside the bag is not a
    # bound key. The bare-substring form stayed green with the dep deleted
    # from the bag (O1, step 5) and, without the strip, a `/* fetchLive, */`
    # left in its place fools a raw regex just as silently.
    _bag_block = re.search(r"const RUN_DEPS = \{(.*?)\};", events, re.S)
    bag = re.sub(r"/\*.*?\*/|//[^\n]*", " ", _bag_block.group(1)) if _bag_block else ""
    assert "sessions.find(" not in events, gotcha(
        "resume-live-predicate",
        "events.js consults the /api/sessions page for run liveness again — "
        "that page is capped at the 50 most recent rows (live DB ~950 "
        "sessions), so an off-page LIVE run reads as finished and the armed "
        "heal re-renders from the store mid-call",
    )
    # Step 7: both verdict sites run through ONE entry point, which asks /live
    # once, through fetchLive (replay.js: /live at OUR watermark), and
    # branches on the response's `active`, not on a row. BK-019 Step 4: the
    # entry point is resync.js's resyncVerdict (T27) — the transport hands
    # the fetch in via RUN_DEPS and never calls it. BK-020 step 4: the ASK,
    # the `active` branch and the verdict tree inside resync.js are the
    # tier's (docstring list); what the tier cannot see is that the
    # transport supplies the dep and keeps its hands off the call. Step 5:
    # the supply half anchors on the BAG — the name in RUN_DEPS, not merely
    # an import (the bare-substring form stayed green with the dep deleted
    # from the bag; same class as the isReplaying fix below).
    assert re.search(r"\bfetchLive\b", bag) \
            and events.count("fetchLive(") == 0, gotcha(
        "resume-live-predicate",
        "events.js must SUPPLY fetchLive in RUN_DEPS and never call it — the "
        "ask is the entry point's; a transport-side call is a second tree",
    )
    # A gap-filled batch must not paint over an in-flight replay. The GUARD's
    # behaviour (mid-replay suppresses the paint effect) is the gap-fill
    # check named in the docstring — red-proven N7; BK-020 step 4 retired
    # the resync.js string-match conjunct of this pin. What stays is the
    # supply half: events.js must hand the transition the REAL predicate —
    # the name in RUN_DEPS, not merely an import (the bare-substring form
    # stayed green with the dep deleted from the bag; the bag read above is
    # comment-stripped for the same reason).
    assert re.search(r"\bisReplaying\b", bag), gotcha(
        "resume-live-predicate",
        "events.js must SUPPLY the isReplaying dep — the transition's "
        "gap-fill guard reads it from the bag; without the real predicate a "
        "/live batch paints above a renderSession replay and races the "
        "atomic swap",
    )


def test_run_identity_rule_batches_cold_join_and_terminal_runs_are_ignored():
    """pwa-accurate-resume Step 6 identity rule (cleric's handed-back, three
    faces, one rule): a slot vouches for exactly ONE run, and BATCH resync may
    only paint what the slot vouches for.

    BK-020 step 3: the BEHAVIOURAL half of this pin retired — the jsunit tier
    executes these rules on the real modules, and its checks are the pins now:

      replay.test.js   "watermark: run-scoped — a new run's seq restarts, the
          old run's numbers reset" (a slot reset marks the displaced run
          terminal) · "terminal: a terminal run's events never touch the slot
          (the late-title guard)" (markPainted's choke-point refusal) ·
          "cold-join: an EMPTY batch whose seq is below my watermark cannot
          be my run" (the monotonicity witness) · "watermark: raiseWatermark
          takes server seqs only — monotone, no slot creation" ·
          "cold-join: a PROVISIONAL (empty-tail join) slot vouches for
          nothing" + "terminal: a join payload from a run that ended DURING
          the fetch still attributes" + "watermark: the /messages live join
          waters at the response seq, NEVER at since" (face 3: provisional
          slot, named-tail head marking) · "fetch: /live 404 answers the
          missing sentinel — a network null is the retry" (face 4).
      runstate.test.js "run_done bookkeeping (T18/T19, P3): watched closes
          the screen; other runs only stamp + reload" (run_done stamps its
          run terminal) · "cold-join (T27, P4 identity): a batch the slot
          cannot vouch for repairs via the ONE fetch — never a gap fill" (the
          entry point routes ANY non-null joinReason to the one-fetch join,
          stamps the displaced run terminal, pushes rerenderCold carrying the
          batch's terminal verdict) · "cold-join (T27, P4 identity): an EMPTY
          batch below my watermark cold-joins THROUGH the entry point — the
          seq argument is load-bearing" · "verdict tree (T27, P1+P4): offline
          / missing / stale are side-effect-free" (the "missing" verdict
          translation).

    What stays below is only the wiring the tier structurally cannot see (it
    imports modules singly; events.js is DOM-at-import): the ONE
    identity-verdict call site, the watchdog tick asking that same entry
    point, the events.js fx binding that lands the cold join's render, and
    the timer's missing-retry/stop shape.

    Pinned in tests/test_conventions.py (wiring) + the named tier checks
    (behaviour); faces (1)/(2) end-to-end by probe_live's second-device-run /
    late-old-run-title scenarios."""
    root = _repo_root / "src/harness/gateway/webui"
    events = (root / "events.js").read_text()
    runstate = (root / "runstate.js").read_text()
    # BK-034: the verdict half (T27 + its askers) moved verbatim to resync.js.
    resync = (root / "resync.js").read_text()
    # The ONE batch-resync path: Step 7 collapsed the two resync sites into
    # resyncRun; BK-019 Step 4 moved the entry point into resync.js's
    # resyncVerdict (T27) — EVERY trigger (resume, watchdog tick, run_done)
    # decides there. This pin guards that a second batch path cannot grow
    # back beside it; the routing behaviour itself is runstate.test.js's
    # "cold-join (T27, P4 identity): a batch the slot cannot vouch for
    # repairs via the ONE fetch — never a gap fill".
    assert resync.count("joinReason(") == 1 and runstate.count("joinReason(") == 0 \
            and events.count("joinReason(") == 0, gotcha(
        "resume-seq-dedupe",
        "resync.js must hold exactly ONE identity-verdict site — "
        "resyncVerdict — and the transport none (it injects the arithmetic as "
        "a dep). A second joinReason call means a second batch-resync decision "
        "tree grew back beside the entry point: the drift the Step-7 collapse "
        "exists to prevent",
    )
    # multi-chat-stop: the watchdog's TIMER moved to watch.js (events.js's
    # cap) and runs PER dropped stream — events.js still hands it the bags.
    watch = (root / "watch.js").read_text()
    tick = watch[watch.index("export function watchDetached"):]
    assert re.search(r"watchDetached\(id, RUN_DEPS, RUN_FX\)", events) \
            and re.search(r"await watchdogTick\(id, deps\)", tick), gotcha(
        "resume-seq-dedupe",
        "the watchdog tick must ask the SAME entry point (runstate's "
        "watchdogTick → resyncVerdict) — its reroute may never have armed, "
        "and a run-mismatched batch must cold-join on that trigger exactly as "
        "it does on the resume",
    )
    # The cold join's render reaches the DOM only through the routers' fx
    # binding, and events.js is DOM-at-import — outside the tier. The
    # BEHAVIOUR this binding lands (marking the displaced run terminal +
    # pushing rerenderCold with the batch's own terminal verdict as the
    # discard argument — Step 7: a parameter stated at the call, never an
    # armed flag; a terminal batch's rerouted tail races the fetch) is pinned
    # by runstate.test.js :: "cold-join (T27, P4 identity): a batch the slot
    # cannot vouch for repairs via the ONE fetch — never a gap fill"
    # (displacement stamp + the rerenderCold effect). BK-020 step 3 retired
    # the resync.js string-match half of this pin.
    assert re.search(
        r"rerenderCold:\s*\(id, terminal\) =>\s*renderSession\(id, terminal, true\)",
        events,
    ), gotcha(
        "resume-seq-dedupe",
        "events.js must bind rerenderCold to renderSession(id, terminal, true) "
        "— the cold join's only route to the screen, carrying the batch's "
        "terminal verdict as the discard argument stated at the call",
    )
    # (4)'s TIMER half stays here (events.js interval body — DOM). The
    # sentinel and its verdict translation are pinned by the tier:
    # replay.test.js "fetch: /live 404 answers the missing sentinel — a
    # network null is the retry" + runstate.test.js "verdict tree (T27,
    # P1+P4): offline / missing / stale are side-effect-free".
    wd = watch[watch.index("detachTimers.set(id, setInterval"):]
    assert re.search(
        r"tries < \d+ && \(verdict === \"live\" \|\| verdict === \"missing\"\)"
        r"[\s\S]{0,1200}?else if \(verdict === \"missing\"\) \{[\s\S]{0,160}?"
        r"clearDetach\(id\)",
        wd,
    ) and wd.count("clearDetach(id)") == 3, gotcha(
        "resume-live-predicate",
        "the watchdog must retry the /detach POST while the missing-route "
        "sentinel might still be version skew, then STOP on it (run_done stays "
        "the healer) — a permanent probe loop against a server that will "
        "never answer is the worst of the three skew behaviours",
    )


def test_composer_gates_read_the_screens_claims_through_labelhealing():
    """multi-chat-stop: the Send/Stop button is RESTATED only when a claim on
    the screen changes, so app.js's two gates (click, submit) must (1) decide
    by composerMode() — never the stale global dataset.mode that let chat A's
    Stop block chat B's send — and (2) call labelHeals first, the safety net
    for a missed restate. The jsunit tier wires its own subject, so only a
    source pin sees the boot call sites."""
    app = (_repo_root / "src/harness/gateway/webui/app.js").read_text()
    code = re.sub(r"(?m)^\s*//.*$|/\*[\s\S]*?\*/", " ", app)
    assert code.count("labelHeals(e, composerMode())") == 2, gotcha(
        "composer-screen-scoped",
        "both the Send click and the form submit must heal a label that "
        "disagrees with composerMode() before deciding",
    )
    gates = code[code.index("sendBtn.addEventListener"):code.index("const choice = chatChoice()")]
    assert "dataset.mode" not in gates, gotcha(
        "composer-screen-scoped",
        "a gate reads the global button mode again — one chat's Stop would "
        "block (or be pressed from) another chat's screen",
    )


def test_runstate_is_the_only_writer_of_the_lifecycle_fields():
    """BK-019 Step 4's write-ownership pin (design §9): the four lifecycle
    fields (ui.resync / ui.liveTurn / ui.liveSeq / ui.liveDone) get EVERY
    write inside runstate.js — the whole drift class this refactor kills was
    two sites each believing it owned the state (pendingChat/catchingUp, the
    two resync entry points, the scattered liveTurn writes). The ban covers
    direct assignment, slot-entry creation (`ui.liveSeq[id] = …`), `delete`
    of an entry, and NESTED field writes (ui.liveTurn.detached, ui.resync.seen
    — the latch arm and the seen flip are transitions, T03/T16).

    Scope: src/harness/gateway/webui/*.js (runstate.js excepted). jsunit
    fixtures that arm the fields directly are the TEST SEAM, not violations —
    they live outside this directory on purpose. Slot CONTENT arithmetic
    (s.runId = …, s.water = …, s.painted.splice) stays in replay.js: it
    mutates objects obtained from runstate's slotFor, never through `ui.`,
    and the ban above reads only the `ui.`-anchored form, which is exactly
    the key/entry/field ownership boundary (D6).

    Pinned in tests/test_conventions.py."""
    root = _repo_root / "src/harness/gateway/webui"
    # BK-027 adds ui.bgLive (the background-run in-flight marks, T28/T29) —
    # map-shaped like liveSeq/liveDone, so it rides their entry rules too.
    # BK-034 adds ui.observed (the third Stop source, T30/T31/T06 arm, the
    # terminals clear) — object-shaped like resync, so it rides those rules.
    # multi-chat-stop: ui.resync became a session-keyed MAP (entry rules, like
    # bgLive) and ui.liveTurn the ARRAY ui.liveTurns — its in-place mutators
    # are writes too, and so is a router writing its stream's turn object
    # (ctx.turn: the latch and the session frame are transitions, T03/T02).
    fields = r"(resync|liveTurns|liveSeq|liveDone|bgLive|observed)"
    bans = [
        (rf"ui\.{fields}\s*=(?!=)", "direct assignment"),
        (rf"ui\.(liveSeq|liveDone|bgLive|resync)\s*\[[^\]]*\]\s*=(?!=)", "slot-entry write"),
        (rf"delete\s+ui\.(liveSeq|liveDone|bgLive|resync)\s*\[", "slot-entry delete"),
        (rf"ui\.(bgLive|resync)\s*\[[^\]]*\]\s*(\?\.)?\.\w+\s*=(?!=)", "mark field write"),
        (rf"ui\.(liveTurns|observed)\s*(\?\.)?\.\w+\s*=(?!=)", "nested field write"),
        (r"ui\.liveTurns\s*\.\s*(push|pop|shift|unshift|splice|sort|reverse|fill)\s*\(", "array mutation"),
        (r"\.turn\.(session|detached)\s*=(?!=)", "turn field write"),
    ]

    def strip(text: str) -> str:  # comments carry design prose about writes
        c = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
        return re.sub(r"(?m)^\s*//.*$", " ", c)

    offenders = {}
    for f in sorted(root.glob("*.js")):
        if f.name == "runstate.js" or f.name.endswith(".min.js"):
            continue
        code = strip(f.read_text())
        hits = [label for pat, label in bans if re.search(pat, code)]
        if hits:
            offenders[f.name] = hits
    assert not offenders, gotcha(
        "runstate-write-ownership",
        "modules outside runstate.js write the lifecycle fields again — every "
        "one of them is a second source of truth beside the transition table: "
        f"{offenders}",
    )
    # The claim must not pass by vacuity: runstate itself is THE writer, so
    # all four fields see a write there (arm/clear/entry/stamp) — the slot
    # maps are written through their entry form (`ui.liveSeq[id] = …`).
    rs = strip((root / "runstate.js").read_text())
    own = {
        "resync": r"ui\.resync\s*\[[^\]]*\]\s*=(?!=)",
        "liveTurns": r"ui\.liveTurns\s*=(?!=)",
        "liveSeq": r"ui\.liveSeq\s*\[[^\]]*\]\s*=(?!=)",
        "liveDone": r"ui\.liveDone\s*\[[^\]]*\]\s*=(?!=)",
        "bgLive": r"ui\.bgLive\s*\[[^\]]*\]\s*=(?!=)",
        "observed": r"ui\.observed\s*=(?!=)",
    }
    for field, pat in own.items():
        assert re.search(pat, rs), gotcha(
            "runstate-write-ownership",
            f"runstate.js no longer writes ui.{field} — if the writes moved, "
            "this pin's exclusion just hid them; re-point the scan",
        )


def test_webui_state_fields_are_declared_where_read():
    """BK-019 Step 4 (design §9): every `ui.<field>` read in the webui must be
    a declared key of state.js's literal. An undeclared read is a phantom — it
    reads undefined, silently — and with four lifecycle fields a typo like
    `ui.liveTurn2` or a resurrected `ui.pendingChat` would mimic real state
    forever (undefined is falsy, so guards "work" wrong). The declaration is
    the whole vocabulary; this pin makes adding a field a deliberate act."""
    root = _repo_root / "src/harness/gateway/webui"
    state = (root / "state.js").read_text()
    decl = re.search(r"export const ui = \{(.*?)\n\};", state, re.S)
    assert decl, gotcha(
        "state-declared-fields",
        "state.js no longer holds the ui literal in the pinned shape — the "
        "field vocabulary must stay one parseable declaration",
    )
    declared = set(re.findall(r"(?m)^\s+(\w+):", decl.group(1)))
    assert {"sessionId", "resync", "liveTurns", "liveSeq", "liveDone", "bgLive",
            "observed"} <= declared, gotcha(
        "state-declared-fields",
        f"the ui declaration lost a lifecycle field; found {sorted(declared)}",
    )
    for f in sorted(root.glob("*.js")):
        if f.name.endswith(".min.js"):
            continue
        code = re.sub(r"/\*.*?\*/", " ", f.read_text(), flags=re.S)
        code = re.sub(r"(?m)^\s*//.*$", " ", code)
        used = set(re.findall(r"\bui\.([A-Za-z]\w*)", code)) - declared
        assert not used, gotcha(
            "state-declared-fields",
            f"{f.name} reads undeclared ui field(s) {sorted(used)} — reads of "
            "an undeclared field are always undefined; declare it in state.js "
            "(and give it an owner) or fix the name",
        )


def test_both_fxs_bind_every_effect_token_runstate_emits():
    """BK-019 Step 4 (design §5, §9): applyEffects THROWS on an unbound token,
    so each transport's fx map must be TOTAL over the tokens the transition
    table can emit — not merely along the paths a test happens to drive. This
    is the static proof: scan runstate.js's effect literals for the token set,
    then require every token to be named inside BOTH CHAT_FX (app.js) and
    RUN_FX (events.js). The maps bind the chat-only and events-only tokens of
    each other on purpose: dispatch totality is the contract, and an unbound
    token is wiring drift that must never reach a runtime event nobody
    rehearsed."""
    root = _repo_root / "src/harness/gateway/webui"
    # BK-034: the table spans runstate.js + resync.js (its verdict half);
    # BK-057 added observe.js (its observe entry half, the cap split).
    rs = "\n".join((root / f).read_text() for f in ("runstate.js", "resync.js", "observe.js"))
    rs = re.sub(r"(?m)^\s*//.*$", " ", rs)
    rs = re.sub(r"/\*.*?\*/", " ", rs, flags=re.S)
    tokens = set(re.findall(r'\["([A-Za-z][A-Za-z0-9]*)"', rs))
    assert len(tokens) >= 23, gotcha(
        "fx-total-binding",
        f"the effect-token scan found only {len(tokens)} tokens — the table "
        "changed shape (or the scan broke); re-check it against design §2.6 "
        "before trusting the binding claims below",
    )

    def fx_block(path: str, name: str) -> str:
        text = (root / path).read_text()
        start = text.index(f"const {name} = {{")
        end = text.index("\n};", start)
        assert start > text.index("import"), (
            f"{name} must be a module-level map in {path}"
        )
        # Comments inside the map cannot bind a token — strip them (full-line
        # AND trailing), or a prose mention would satisfy this pin while
        # applyEffects still throws on the unbound token.
        block = re.sub(r"/\*.*?\*/", " ", text[start:end], flags=re.S)
        return re.sub(r"//[^\n]*", " ", block)

    blocks = {
        "app.js/CHAT_FX": fx_block("app.js", "CHAT_FX"),
        "events.js/RUN_FX": fx_block("events.js", "RUN_FX"),
    }
    for where, block in blocks.items():
        missing = sorted(t for t in tokens if not re.search(rf"\b{t}\b", block))
        assert not missing, gotcha(
            "fx-total-binding",
            f"{where} does not bind every token the table can emit — missing "
            f"{missing}; applyEffects would THROW the first time that "
            "transition fires on this transport (silently, until then)",
        )


def test_transport_routers_route_lifecycle_through_runstate():
    """BK-019 Step 4 (design §5.2): the transports are ROUTERS. Inside the two
    event sinks (handleChatEvent, handleRunEvent) no renderer, status-row, or
    composer function may be called directly — every such effect reaches the
    DOM through applyEffects on the transport's fx map, so the transition
    table is the only place a lifecycle decision hides. (Non-chat router
    duties are allowed and expected: the working indicator, the toast, picker
    freshness on run_start, the sink-side dedupe mark, the tlog names.)"""
    root = _repo_root / "src/harness/gateway/webui"
    banned_common = [
        "statusStart", "statusStop", "statusWarn", "statusPhase", "statusEvent",
        "statusLane", "setSendMode", "dispatchStream", "closeSegments",
        "finalizeAgentBubble", "addErrorMsg", "addSystemMsg", "addUserMsg",
        "renderSession", "paintGapFill", "showNewChatOption", "updateRenameBtn",
    ]

    def body(path: str, start: str, end: str) -> str:
        text = (root / path).read_text()
        s = text.index(start)
        e = text.index(end, s)
        code = re.sub(r"/\*.*?\*/", " ", text[s:e], flags=re.S)
        return re.sub(r"(?m)^\s*//.*$", " ", code)

    chat = body("app.js", "function handleChatEvent", "/* ---- client timezone")
    runs = body("events.js", "function handleRunEvent", "// The auto-open gate's composerMode()")
    for name, code in (("handleChatEvent", chat), ("handleRunEvent", runs)):
        assert "applyEffects(" in code, gotcha(
            "router-purity",
            f"{name} no longer dispatches through applyEffects — the routers "
            "route transitions + effects now; a body without dispatch has "
            "grown its own decision path",
        )
        hits = sorted(n for n in banned_common if re.search(rf"\b{n}\s*\(", code))
        assert not hits, gotcha(
            "router-purity",
            f"{name} calls renderer/row/composer functions directly {hits} — "
            "those are EFFECTS: call the transition and let the fx map bind "
            "the name (design §5.2; direct calls are the second decision path "
            "BK-019 removes)",
        )
    # The BOOKKEEPING literals are parsed routing tables: a type listed there
    # but never routed by name would be marked and then fall through to the
    # paint tail (the "lists stay in sync" gotcha — pair the literal with a
    # USE assertion in the handler). This is the chat sink's ONLY wiring
    # coverage: no browser test drives T03/T10–T14 there (the scroll probe
    # runs the happy path; pwa_resume drives handleRunEvent only), and the
    # tier tests the transitions, never this router.
    def bookkeeping(path: str) -> set[str]:
        text = (root / path).read_text()
        m = re.search(r"const BOOKKEEPING = \{(.*?)\};", text, re.S)
        assert m, gotcha(
            "router-purity",
            f"{path} lost its BOOKKEEPING routing table — the sink-side dedupe "
            "mark cannot see which types it owns",
        )
        return set(re.findall(r"(\w+)\s*:", m.group(1)))

    chat_types = {"title": "titleSeen(", "turn_complete": "turnComplete(",
                  "done": "runFinish(", "stopped": "runStopped(", "error": "runError("}
    run_types = {"title": "titleSeen(", "turn_complete": "turnComplete(",
                 "stopped": "runStopped(", "error": "runError("}
    for path, types, code, required in (
        ("app.js", chat_types, chat, ("screenLeave(", "sessionAnnounce(", "paintChat(")),
        ("events.js", run_types, runs, ("catchingUp(", "paintRerouted(", "runDoneHeal(",
                                        "runDoneWatched(", "runDoneOther(")),
    ):
        declared = bookkeeping(path)
        for ev_type, transition in types.items():
            assert ev_type in declared, gotcha(
                "router-purity",
                f"{path}'s BOOKKEEPING no longer lists `{ev_type}` — the sink "
                "would stop claiming that frame for the dedupe and fall through "
                "to the paint tail",
            )
            assert transition in code, gotcha(
                "router-purity",
                f"{path} no longer routes `{ev_type}` through {transition} — a "
                "dropped transition call is invisible to the tier (it tests the "
                "transition, not this router) and no browser test drives this "
                "sink beyond the happy path",
            )
        for call in required:
            assert call in code, gotcha(
                "router-purity",
                f"{path}'s sink no longer calls {call} — that event path has "
                "lost its named transition/fx route",
            )


def test_deps_bags_supply_every_member_the_transitions_read():
    """BK-019 Step 4: runstate's transitions reach the outside world ONLY
    through injected `deps` bags — a bag missing a member the transition
    reads is a TypeError at the first real event, invisible to the DOM-free
    tier (whose fixtures pass a complete fake) and to the fx-map pins. This
    is the ES-module sibling of test_webui_modules_import_sibling_exports_
    they_call, and it earned its keep: the first browser smoke of the wired
    router died on exactly `deps.alreadyPainted is not a function`. Static
    rule: for every transition called with a given bag, all `deps.<k>` reads
    inside that transition must be keys of that bag."""
    root = _repo_root / "src/harness/gateway/webui"
    # BK-034: transitions live in runstate.js + resync.js (the verdict half);
    # BK-057 added observe.js (the observe entry half — deps-free like the
    # rest of that half's entries, so the tuple is about scan COVERAGE).
    rs = "\n".join((root / f).read_text() for f in ("runstate.js", "resync.js", "observe.js"))

    def deps_reads(fn: str) -> set[str]:
        start = rs.index(f"export function {fn}(") if f"export function {fn}(" in rs \
            else rs.index(f"export async function {fn}(")
        end = rs.index("\n}", start)
        return set(re.findall(r"\bdeps\.(\w+)", rs[start:end]))
    # multi-chat-stop: watchDetached (watch.js) is a timer, not a transition —
    # it reads no deps itself and hands the bag to watchdogTick (→ T27).
    rs_deps_reads = deps_reads

    def deps_reads(fn: str) -> set[str]:  # noqa: F811 — the timer hop
        return rs_deps_reads("watchdogTick" if fn == "watchDetached" else fn)

    # Which transition each router calls with which bag (last arg = the bag).
    calls = {
        "app.js": (("paintChat", "CHAT_DEPS"),),
        "events.js": (("paintRerouted", "RUN_DEPS"), ("runDoneHeal", "RUN_DEPS"),
                      ("visibleResume", "RUN_DEPS"), ("watchDetached", "RUN_DEPS")),
    }
    bags = {
        "CHAT_DEPS": ("app.js", "CHAT_DEPS"),
        "RUN_DEPS": ("events.js", "RUN_DEPS"),
    }
    keys = {}
    for bag, (path, name) in bags.items():
        text = (root / path).read_text()
        block = re.search(rf"const {name} = \{{(.*?)\}};", text, re.S)
        assert block, gotcha(
            "deps-bag-completeness",
            f"{name} is no longer a literal object bag in {path} — the "
            "injection shape changed; re-point this pin",
        )
        keys[bag] = set(
            re.findall(r"([A-Za-z]\w*)(?=\s*(?:[:,]|\s*$))", block.group(1), re.M)
        )
        assert keys[bag], gotcha(
            "deps-bag-completeness",
            f"{name} in {path} parsed empty — the scan broke; fix it before "
            "trusting the coverage claim",
        )
    for path, pairs in calls.items():
        for fn, bag in pairs:
            # Confirm the call really exists with that bag (guards the table
            # above drifting from the routers).
            text = (root / path).read_text()
            assert re.search(rf"{fn}\([^)]*\b{bag}\b", text), gotcha(
                "deps-bag-completeness",
                f"{path} no longer calls {fn} with {bag} — this pin's call "
                "table went stale; re-point it",
            )
            need = deps_reads(fn)
            missing = sorted(need - keys[bag])
            assert not missing, gotcha(
                "deps-bag-completeness",
                f"{bag} lacks {missing} that runstate's {fn} reads via deps.* "
                "— TypeError on the first real event that routes there",
            )
    # T27 runs INSIDE runDoneHeal/visibleResume/watchdogTick — the same
    # RUN_DEPS bag flows into it, so its six deps reads belong to that bag too.
    missing = sorted(deps_reads("resyncVerdict") - keys["RUN_DEPS"])
    assert not missing, gotcha(
        "deps-bag-completeness",
        f"RUN_DEPS lacks {missing} that runstate's resyncVerdict reads via "
        "deps.* — the verdict driver TypeErrors mid-heal on the first real "
        "resume/run_done/watchdog tick",
    )
    # BK-034: the observe watch's timer (watch.js) receives events.js's bag
    # and hands it to resync.js's observeTick (→ T27) — the same bag flows.
    events_src = (root / "events.js").read_text()
    watch_src = (root / "watch.js").read_text()
    assert re.search(r"watchObserved\(RUN_DEPS, RUN_FX\)", events_src) \
            and re.search(r"observeTick\(deps\)", watch_src) \
            and re.search(r"watchdogTick\(id, deps\)", watch_src), gotcha(
        "deps-bag-completeness",
        "the observe watch no longer hands events.js's RUN_DEPS through "
        "watch.js to observeTick — this pin's call chain went stale; re-point it",
    )
    missing = sorted(deps_reads("observeTick") - keys["RUN_DEPS"])
    assert not missing, gotcha(
        "deps-bag-completeness",
        f"RUN_DEPS lacks {missing} that resync.js's observeTick reads via deps.*",
    )


def test_recover_debug_capture_reads_on_the_phone():
    """The ?recoverdebug=1 on-device capture exists for the iPhone's Safari /
    WebKit, and what stays pinned here is the DOM half the browser tier
    cannot see (Chromium-only probe):
    (1) A default <pre> is `white-space: pre`, and a stack line is a long
        URL: on a phone it widens #chat-log into a sideways scroller (the
        card-swing gotcha) and the trace cannot be read.
    (2) The BK-022 arming premises: the arm reads ONLY the launch URL (the
        debug manifest's start_url is what puts ?recoverdebug=1 there; a
        second arming source, or one that reads anything else, silently
        breaks the icon path), and the pump's per-tick re-ensure is what
        survives resetTranscript() wiping the <pre> (BK-019's board note) —
        the re-arm must live INSIDE the 2 s interval body, not merely at
        boot.

    BK-020 step 4 retired the THIRD detail — the pump's stack-frame filter
    accepting BOTH dialects: WebKit's `fn@url:line:col` as well as V8's
    `at fn (url)` (the filter was copied V8-only from the Chromium probe's
    logLine; on the phone it dropped every frame, leaving the CALLER — the
    one column the capture was upgraded to collect — empty). BK-023 Step 2
    had moved it verbatim into trace.js's renderEntry; trace.js is
    tier-admitted and trace.test.js executes the rule: "frames: V8 dialect
    (at fn (url)) renders the caller chain, tlog frame dropped" + "frames:
    JSC dialect (fn@url:line:col) renders the caller chain, tlog frame
    dropped" (drop the `@` clause and the JSC test's caller-chain checks go
    red, V8 stays green — red-proof N8, scratch/bk020/redproofs.txt).

    Pinned in tests/test_conventions.py (DOM shape) + trace.test.js (the
    frame filter)."""
    app = (_repo_root / "src/harness/gateway/webui/app.js").read_text()
    events = (_repo_root / "src/harness/gateway/webui/events.js").read_text()
    assert re.search(
        r'pre\.style\.whiteSpace = "pre-wrap";[\s\S]{0,200}?'
        r'pre\.style\.maxHeight = "40vh";',
        events,
    ), gotcha(
        "recoverdebug-webkit-stack",
        "the capture <pre> lost its wrap/height style: long stack URLs make "
        "#chat-log a horizontal scroller on a phone (and disable the pump's "
        "scrollTop follow) — the trace is unreadable where it is meant to be read",
    )
    # BK-022 extension (never weakening the two above) — the premises the
    # debug-icon arming path rests on: arming reads ONLY the launch URL (the
    # debug manifest's start_url is what puts ?recoverdebug=1 there; a second
    # arming source, or one that reads anything else, silently breaks the
    # icon path), and the pump's per-tick re-ensure is what survives
    # resetTranscript() wiping the <pre> (BK-019's board note) — the re-arm
    # must live INSIDE the 2 s interval body, not merely at boot.
    assert '/[?&]recoverdebug=1(&|$)/.test(location.search)' in events, gotcha(
        "recoverdebug-arming",
        "armRecoverDebug no longer gates on the location.search regex — the "
        "debug icon arms the capture ONLY by launching a URL that carries "
        "?recoverdebug=1, so arming must keep reading the launch URL",
    )
    # Anchored on the pump's FIRST statement: the other setInterval in app.js
    # (stall detector) would otherwise match across to this interval's closer,
    # and the boot-time armRecoverDebug() call inside that span would keep
    # this pin green over a pump that stopped re-arming.
    pump = re.search(
        r"setInterval\(\(\) => \{\s*const pre = ([\s\S]*?)\}, 2000\);", app
    )
    assert pump and "_thinkLog" in pump.group(1), gotcha(
        "recoverdebug-arming",
        "app.js's 2 s capture pump (the interval draining _thinkLog) no "
        "longer matches its pinned shape — re-point this pin before "
        "trusting the re-arm claim",
    )
    assert "armRecoverDebug()" in pump.group(1), gotcha(
        "recoverdebug-arming",
        "the 2 s pump no longer re-arms inside its body — after "
        "resetTranscript() wipes the <pre> the capture never returns: the "
        "trace dies mid-run on the suspend/resume case it exists to record",
    )


def test_recover_debug_copy_button_rides_the_pump():
    """The capture's Copy button (trace_copy.js) — the trace leaves the device
    by paste instead of by screenshot — carries the same wipe contract as the
    <pre> it copies: resetTranscript() clears #chat-log, so the button must be
    re-ensured INSIDE the pump's per-tick re-arm (a boot-time-only creation
    dies on the first suspend/resume re-render, leaving the capture
    uncopyable exactly when it holds the evidence). And it is a focusable
    control: under 16px iPad Safari zooms the page on tap (the webui input
    rule).

    Pinned in tests/test_conventions.py (DOM shape the browser tier cannot
    see); the clipboard payload's shape is trace.test.js's copyPayload."""
    app = (_repo_root / "src/harness/gateway/webui/app.js").read_text()
    copy = (_repo_root / "src/harness/gateway/webui/trace_copy.js").read_text()
    pump = re.search(r"setInterval\(\(\) => \{\s*const pre = ([\s\S]*?)\}, 2000\);", app)
    assert pump and "copyButton(pre)" in pump.group(1), gotcha(
        "recoverdebug-copy-button",
        "app.js's 2 s pump no longer re-ensures the Copy button beside the "
        "capture <pre> — after resetTranscript() wipes #chat-log the trace "
        "can never be copied off the device again, at exactly the moment it "
        "holds the evidence",
    )
    assert re.search(r'btn\.style\.fontSize = "16px"', copy), gotcha(
        "recoverdebug-copy-button",
        "the Copy button lost its 16px font-size — a focusable control under "
        "16px makes iPad Safari zoom the page on tap (the webui input rule)",
    )


def test_codecopy_handler_is_wired_at_app_boot():
    """BK-056 Step 3: `wireCodeCopy()` must be CALLED at app.js boot. The
    delegated listener is the only path from a Copy tap to the clipboard, and
    the jsunit tier cannot see this wiring: codecopy.test.js calls
    wireCodeCopy() itself, so its own checks stay green with every Copy
    button on the page dead — measured 2026-11-20, deleting the boot call left
    `pytest tests/test_jsunit.py tests/test_conventions.py` fully green. (The
    import half is the sibling-import pin's job; a call without its import
    would throw at boot and red there.) A column-0 call is the shape, matching
    app.js's boot block (`autosizeInput(); initAttach(); …`); the call is
    idempotent by fn-reference dedupe (codecopy.test.js drives the double
    call), so only its presence is load-bearing, not its count.

    Pinned in tests/test_conventions.py."""
    app = (_repo_root / "src/harness/gateway/webui/app.js").read_text()
    assert re.search(r"^wireCodeCopy\(\);", app, re.M), gotcha(
        "codecopy-wiring",
        "app.js no longer calls wireCodeCopy() at boot — the delegated Copy "
        "handler never attaches, so every fenced block's Copy button is dead "
        "while the jsunit tier (which wires the module itself) and the chrome "
        "smoke stay green",
    )


def test_effort_picker_is_wired_at_app_boot():
    """effort-areas step 4: `wirePicker()` must be CALLED at app.js boot. It
    is the only thing that points chatChoice() at #chat-effort and applies the
    saved pick / /api/health's chat_effort; without it every send carries no
    effort (the server's chat area) whatever the select shows, and the
    picker's change handler never saves. picker.test.js calls wirePicker()
    itself, so the jsunit tier stays green with the boot call gone (the
    codecopy-wiring precedent, BK-056). Column 0 = app.js's boot block, and
    the bare call = the defaults (the real select, the real /api/health).

    Pinned in tests/test_conventions.py."""
    app = (_repo_root / "src/harness/gateway/webui/app.js").read_text()
    assert re.search(r"^wirePicker\(\);", app, re.M), gotcha(
        "picker-wiring",
        "app.js no longer calls wirePicker() at boot — the effort picker is "
        "dead: sends carry no effort and picks are never saved, while the "
        "jsunit tier (which wires the module itself) stays green",
    )


def test_thinklog_entries_stamp_event_time_at_push():
    """BK-023 criterion 2: the ?recoverdebug=1 capture must tell a paced stream
    from a catch-up burst, and only the EVENT time can do that — the pump
    drains every 2 s, so stamps taken at drain time collapse both shapes onto
    one timestamp. That makes `Date.now()` INSIDE the tlog push load-bearing in
    all THREE copies of the helper (thinking/transcript/events keep it as
    copies: the thinking↔transcript↔pills triangle is cycle-broken by
    injection, no shared module). And the stack must stay at index 2 —
    pwa_resume probe F/G/H read entries positionally (e[0]/e[1]/e[2]) — so a
    no-stack entry pads index 2 with an explicit null and the stamp is always
    e[3]. A future edit silently dropping the stamp would pass every behavioral
    probe while unmaking the criterion this pin guards.

    Pinned in tests/test_conventions.py."""
    for rel in ("thinking.js", "transcript.js", "events.js"):
        text = (_repo_root / "src/harness/gateway/webui" / rel).read_text()
        assert re.search(
            r"L\.push\(\[name, state, withStack \? new Error\(\)\.stack : null, "
            r"Date\.now\(\)\]\)",
            text,
        ), gotcha(
            "recoverdebug-event-time",
            f"{rel}'s tlog no longer stamps event time at push, or moved the "
            "stack off index 2 — the capture cannot distinguish a paced stream "
            "from a catch-up burst (BK-023 criterion 2) and the probe's "
            "positional e[0..2] readers misalign",
        )


def test_debug_manifest_arms_its_own_icon():
    """BK-022: the DEBUG home-screen icon is what arms the ?recoverdebug=1
    capture — its manifest's start_url carries the param the production "/"
    cannot. iOS keys installs on manifest identity, so the debug manifest
    must carry an EXPLICIT id distinct from production's EFFECTIVE id: an
    id-less debug manifest still resolves distinct via its start_url, which a
    naive "id differs" check would pass while silently returning iOS to
    default-identity behavior (D4) — so the pin requires the member PRESENT,
    and resolves both ids the same way (production has no id ⇒ effective id
    is its start_url, per the W3C default). name/short_name must differ (the
    add-sheet label is part of iOS identity), display must be standalone
    (what makes the icon open as a web app — the PWA being tested), scope
    explicit "/", and the icons listed must exist (parsed list + the USE:
    agreement without application is the sync-pin gotcha).

    Pinned in tests/test_conventions.py."""
    import json
    from urllib.parse import urljoin

    webui = _repo_root / "src/harness/gateway/webui"
    dbg_path = webui / "manifest-debug.webmanifest"
    assert dbg_path.exists(), gotcha(
        "recoverdebug-debug-manifest",
        "webui/manifest-debug.webmanifest is gone — the debug icon has no "
        "manifest to install, so the capture cannot arm from a home-screen "
        "launch (BK-022 criterion 1)",
    )
    try:
        dbg = json.loads(dbg_path.read_text())
        prod = json.loads((webui / "manifest.webmanifest").read_text())
    except ValueError as exc:
        pytest.fail(gotcha(
            "recoverdebug-debug-manifest",
            f"a manifest is not valid JSON ({exc}) — iOS rejects it and the "
            "debug icon installs the normal app instead",
        ))
    assert "recoverdebug=1" in str(dbg.get("start_url", "")), gotcha(
        "recoverdebug-debug-manifest",
        "the debug manifest's start_url no longer carries recoverdebug=1 — "
        "the icon launches with an empty location.search, armRecoverDebug() "
        "returns null, and the whole point of this icon is gone",
    )
    assert "id" in dbg, gotcha(
        "recoverdebug-debug-manifest",
        "the debug manifest's id member was removed — with the default id "
        "(start_url) iOS is back to default-identity behavior toward the two "
        "installs; this pin requires the member present, not merely a value "
        "that happens to differ",
    )
    dbg_id = urljoin("http://host/manifest-debug.webmanifest", dbg["id"])
    prod_id = urljoin("http://host/manifest.webmanifest",
                      prod.get("id") or prod["start_url"])
    assert dbg_id != prod_id, gotcha(
        "recoverdebug-debug-manifest",
        f"debug id resolves to {dbg_id} == production's effective id "
        f"{prod_id} — iOS treats the installs as one app: the debug icon "
        "replaces (or arms) the normal Sidekick (D2/D4)",
    )
    for member in ("name", "short_name"):
        assert dbg.get(member) and dbg[member] != prod.get(member), gotcha(
            "recoverdebug-debug-manifest",
            f"the debug manifest's {member} is missing or equal to "
            "production's — the two icons are indistinguishable at add time, "
            "and the name is part of iOS install identity",
        )
    assert dbg.get("display") == "standalone", gotcha(
        "recoverdebug-debug-manifest",
        "the debug manifest lost display:standalone — the icon opens as a "
        "browser tab, not the standalone PWA the capture was built for",
    )
    assert dbg.get("scope") == "/", gotcha(
        "recoverdebug-debug-manifest",
        "the debug manifest lost scope:\"/\" — the spec's stated best "
        "practice; it keeps the debug app's scope honest if start_url moves",
    )
    icons = dbg.get("icons") or []
    assert icons, gotcha(
        "recoverdebug-debug-manifest",
        "the debug manifest lists no icons — iOS falls back to a screenshot "
        "or monogram for the install",
    )
    for icon in icons:
        assert (webui / str(icon.get("src", "")).lstrip("/")).is_file(), gotcha(
            "recoverdebug-debug-manifest",
            f"the debug manifest lists icon {icon.get('src')!r}, which does "
            "not exist under webui/ — the icon path is broken at add time",
        )


def test_production_manifest_stays_clean():
    """D2 byte-contract guard: the PRODUCTION manifest stays out of this
    whole affair — start_url "/" is the production launch contract, the
    device checklist's stale-cache diagnosis reads that exact value, and the
    normal icon must NEVER arm a debug capture. First pin on that file; any
    later edit creeping the param (or anything recoverdebug-shaped) in goes
    red here.

    Pinned in tests/test_conventions.py."""
    import json

    prod_path = _repo_root / "src/harness/gateway/webui/manifest.webmanifest"
    raw = prod_path.read_text()
    assert "recoverdebug" not in raw, gotcha(
        "recoverdebug-production-clean",
        "recoverdebug crept into the production manifest — the normal "
        "home-screen icon would arm a debug capture (D2: it must never)",
    )
    try:
        prod = json.loads(raw)
    except ValueError as exc:
        pytest.fail(gotcha(
            "recoverdebug-production-clean",
            f"manifest.webmanifest is not valid JSON ({exc}) — the installed "
            "PWA loses its manifest entirely",
        ))
    assert prod.get("start_url") == "/", gotcha(
        "recoverdebug-production-clean",
        f"production start_url is {prod.get('start_url')!r}, not \"/\" — the "
        "production launch contract moved, and the checklist's stale-cache "
        "diagnosis leans on this exact value",
    )
    assert prod.get("display") == "standalone", gotcha(
        "recoverdebug-production-clean",
        "the production manifest lost display:standalone — the saved icon "
        "opens as a browser tab, not a web app",
    )


def test_debug_page_links_the_debug_manifest_and_never_redirects():
    """debug.html is the launcher whose linked manifest iOS installs (the
    add-time install starts from the page being added), so the link tag IS
    the debug-icon install path — and the URL bar must still read
    /debug.html when Share → Add to Home Screen opens: a redirect anywhere
    would add the NORMAL page with the NORMAL manifest (D4). The launcher is
    static by design, so this bans the whole navigation class, not just a
    meta-refresh pointed at "/": no script tag, no http-equiv, no location
    writes (script-src 'self' would refuse an inline script anyway — the ban
    keeps the page honest to read). The href is parsed and RESOLVES to the
    file the manifest pin checks — agreement without application is the
    sync-pin gotcha.

    Pinned in tests/test_conventions.py."""
    from urllib.parse import urljoin

    webui = _repo_root / "src/harness/gateway/webui"
    page = webui / "debug.html"
    assert page.exists(), gotcha(
        "recoverdebug-launcher-static",
        "webui/debug.html is gone — there is no page to install the debug "
        "icon FROM, so the debug manifest is never read at add time",
    )
    html = page.read_text()
    link = re.search(r'<link\s+rel="manifest"[^>]*href="([^"]+)"', html)
    assert link, gotcha(
        "recoverdebug-launcher-static",
        'debug.html has no <link rel="manifest"> — iOS reads the manifest '
        "linked from the page being added; without the link the install "
        "picks up the normal app",
    )
    # EXACTLY one manifest link, because the search above finds the FIRST
    # match: a second one (a commented-out debug link ahead of a live
    # /manifest.webmanifest link reads this way) would satisfy the checks
    # below while the install picks the normal app — a green light over the
    # exact failure this launcher exists to prevent.
    n_links = html.count('rel="manifest"')
    assert n_links == 1, gotcha(
        "recoverdebug-launcher-static",
        f"debug.html carries {n_links} manifest links, not 1 — the checks "
        "below judge the FIRST match, so a second (or a commented-out) link "
        "can hide a page that really installs /manifest.webmanifest",
    )
    target = urljoin("/debug.html", link.group(1))
    assert target == "/manifest-debug.webmanifest", gotcha(
        "recoverdebug-launcher-static",
        f"debug.html links {target!r}, not /manifest-debug.webmanifest — the "
        "debug icon would install whatever that manifest describes (D4)",
    )
    assert (webui / target.lstrip("/")).is_file(), gotcha(
        "recoverdebug-launcher-static",
        f"debug.html links {target!r} but that file does not exist — a 404 "
        "manifest at add time installs the normal app",
    )
    assert 'href="/?recoverdebug=1"' in html, gotcha(
        "recoverdebug-launcher-static",
        "debug.html lost its /?recoverdebug=1 anchor — the BK-019 Safari-tab "
        "vehicle is no longer reachable from the launcher",
    )
    # BK-023: the capture now renders event-stamped lines and collapses runs
    # of no-op endThinking closes into one ×N line. This page is what a device
    # run is read against, so the retired "numbered, one line per event" shape
    # must not survive here — an armed capture would read as broken.
    for retired in ("numbered trace", "one line per logged event"):
        assert retired not in html, gotcha(
            "recoverdebug-launcher-static",
            f"debug.html still describes the capture as a {retired!r} trace — "
            "BK-023 replaced ordinals with event stamps and collapses no-op "
            "runs, so a correctly armed capture would look un-armed on device",
        )
    for banned in ("<script", "http-equiv", "window.location", "location.href"):
        assert banned not in html, gotcha(
            "recoverdebug-launcher-static",
            f"debug.html contains {banned!r} — the launcher is static by "
            "design; ANY navigation (meta-refresh, script, location write) "
            "can move the URL bar off /debug.html before Add to Home Screen, "
            "and the saved icon picks up the NORMAL manifest (D4)",
        )


def test_attach_picker_extension_lists_stay_in_sync():
    """The 📎 picker's accept= (index.html), attach.js's client-side gate, and
    gateway/media.py's _DOC_EXTS are three lists of one decision. The server
    list's sync pins (MEDIA_ID_RE, _EXT_TO_MIME) do NOT cover the other two:
    add .csv server-side and the picker silently hides it; widen accept= alone
    and the client gate rejects the file before the server ever sniffs it.
    Source pin — all three must agree (plan doc-attachments Step 3).

    Pinned in tests/test_conventions.py."""
    from harness.gateway import media

    doc_exts = {e.lstrip(".") for e in media._DOC_EXTS}

    html = (_repo_root / "src/harness/gateway/webui/index.html").read_text()
    accept = re.search(r'id="chat-attach-input"[^>]*accept="([^"]+)"', html)
    assert accept, gotcha(
        "doc-attach-ext-sync", "chat-attach-input accept= missing from index.html"
    )
    tokens = {t.strip() for t in accept.group(1).split(",") if t.strip()}
    assert "image/*" in tokens, gotcha(
        "doc-attach-ext-sync", "accept= lost image/* — photos must stay pickable"
    )
    picked = tokens - {"image/*"}
    assert picked == {f".{e}" for e in doc_exts}, gotcha(
        "doc-attach-ext-sync",
        f"index.html accept= docs {sorted(picked)} != media._DOC_EXTS "
        f"{sorted(media._DOC_EXTS)}",
    )

    js = (_repo_root / "src/harness/gateway/webui/attach.js").read_text()
    gate = re.search(r"DOC_EXT_RE\s*=\s*/\\\.\(\?:([a-z|]+)\)\$/i", js)
    assert gate, gotcha(
        "doc-attach-ext-sync",
        "attach.js DOC_EXT_RE literal drifted from its pinned shape",
    )
    gated = set(gate.group(1).split("|"))
    assert gated == doc_exts, gotcha(
        "doc-attach-ext-sync",
        f"attach.js gate {sorted(gated)} != media._DOC_EXTS {sorted(doc_exts)}",
    )
    # Non-vacuity: the literal must actually GATE the picker. A defined but
    # unused DOC_EXT_RE would pass every sync above while onPick rejected
    # every document (isImg false, no gate match).
    assert "DOC_EXT_RE.test(file.name)" in js, gotcha(
        "doc-attach-ext-sync",
        "attach.js defines DOC_EXT_RE but no longer applies it in onPick",
    )


def test_bubble_doc_chips_are_display_only():
    """Doc chips must NEVER grow into links or previews: GET /media/<doc>
    serves Content-Disposition: attachment, and ANY navigation out of the
    standalone PWA strands the user with no back affordance (the target=_blank
    trap, see lightbox.js's header — the reason v1 chips are display-only). Filenames are
    server-sanitized but still untrusted-shaped, so they ride textContent.
    Source pin: the docChip builder (last function in thumbs.js — the slice
    from there to EOF is the pin's scope) creates spans via el() only and
    never touches href/target/innerHTML/lightbox plumbing; the image branch
    keeps living BEFORE that slice, so the pin cannot pass vacuously.

    Pinned in tests/test_conventions.py."""
    js = (_repo_root / "src/harness/gateway/webui/thumbs.js").read_text()
    start = js.find("function docChip")
    assert start >= 0, gotcha(
        "doc-chip-display-only", "docChip builder missing from thumbs.js"
    )
    region = js[start:]
    assert 'el("span", "doc-chip")' in region, gotcha(
        "doc-chip-display-only", "docChip no longer builds a plain <span>"
    )
    for banned in ("href", "target", "innerHTML", "attach-open", "window.open",
                   "createObjectURL", "blob:"):
        assert banned not in region, gotcha(
            "doc-chip-display-only",
            f"docChip region mentions {banned!r} — document chips are "
            "display-only; a link or generated URL navigates (or exfils) "
            "out of the standalone PWA",
        )
    assert 'el("a", "attach-open")' in js[:start], gotcha(
        "doc-chip-display-only",
        "the image branch no longer builds a.attach-open before docChip — "
        "either photos lost the lightbox or the pin's scope moved; re-check "
        "both before changing thumbs.js",
    )


def test_composer_doc_chips_are_display_only():
    """The composer's doc chip (attach.js addChip) is the OTHER render path —
    same display-only rule: no link, no preview, no generated URL (a tap that
    navigates out of the standalone PWA strands the user). Photos there render
    as a bare <img>, so the whole module is in scope; `e.target` in the pick
    handler is not a link. The `el("span", "doc-name", file.name)` anchor
    keeps the scan non-vacuous: deleting the chip code or re-routing the name
    through markup both go red.

    Pinned in tests/test_conventions.py."""
    js = (_repo_root / "src/harness/gateway/webui/attach.js").read_text()
    for banned in ('el("a"', 'setAttribute("href"', 'setAttribute("target"',
                   "innerHTML", "window.open", "createObjectURL",
                   "location.assign", "location.href"):
        assert banned not in js, gotcha(
            "doc-chip-display-only",
            f"attach.js mentions {banned!r} — composer doc chips are "
            "display-only; a link or generated URL navigates (or exfils) out "
            "of the standalone PWA",
        )
    assert 'el("span", "doc-name", file.name)' in js, gotcha(
        "doc-chip-display-only",
        "composer doc chip no longer renders the picked filename as plain "
        "text via el() (textContent) — re-check the XSS/display-only rules",
    )


_CALC_SCAN_FILES = ("src/harness/tools/calculator.py", "src/harness/tools/_calc_eval.py")
_CALC_SCAN_NEEDLES = ("eval(", "exec(", "compile(", "__import__")


def test_calculator_modules_never_contain_dynamic_execution():
    """The calculator evaluates model-authored text, so its two production
    modules must contain no path from text to executable code: no eval(, no
    exec(, no compile(, no __import__ anywhere in them. Arithmetic goes only
    through the whitelist walk over ast.parse(mode="eval") in _calc_eval
    (decisions 2026-11-17: safe parse-tree arithmetic, never the dynamic-
    execution builtins).

    Scope is exactly those two files, scanned as raw source — tests are OUT
    on purpose (the rejection corpus in tests/test_calculator.py necessarily
    carries the needle strings as input fixtures). The scan is a deliberate
    HAIR TRIGGER: the modules' contract is that the forbidden names never
    appear at all, so a future comment that spells out eval() trips this pin
    too. That is the intended behaviour — fix the comment's wording, not the
    pin (_calc_eval's docstring already avoids the names for exactly this
    reason). A renamed or deleted file fails the read outright
    (FileNotFoundError), so the scan can never go vacuously green.

    Pinned in tests/test_conventions.py."""
    hits = [
        f"{rel} contains {needle!r}"
        for rel in _CALC_SCAN_FILES
        for needle in _CALC_SCAN_NEEDLES
        if needle in (_repo_root / rel).read_text()
    ]
    assert not hits, gotcha(
        "calc-no-eval",
        "a calculator production module grew a dynamic-execution builtin "
        f"({'; '.join(hits)}). Model-authored text must never reach executable "
        "code: extend the _calc_eval whitelist instead (decisions 2026-11-17). "
        "If the hit is only a COMMENT naming the builtin, reword the comment — "
        "this pin is a hair trigger on purpose so a grep for these names in "
        "the calculator modules stays empty"
    )


def test_calculator_is_always_on_not_grouped():
    """The grouping outcome, locked (plan calculator-tool): `calculator` is
    deliberately NOT in GROUP_TOOLS — it joins the always-on everyday class
    in core/tool_groups.py (web_search/web_fetch, weather, notify). A grouped
    calculator costs two extra model round trips per sum (load_tools, then
    call_tool), cancelling the cheap-ungated-math edge that is the tool's
    whole reason to exist.

    The agreed way to change this is the prompt-budget tripwire: measure the
    definition with `uv run python scripts/prompt_budget.py --per-tool` (POST
    /tokenize over json.dumps({name, description, parameters})); the 2026-11-18
    measurement is 188 tokens against the 200 cap. If it ever exceeds 200,
    add "calculator": "calc" to GROUP_TOOLS plus a GROUP_DESCRIPTIONS line
    and amend this pin IN THE SAME CHANGE with the new number. Grouping it
    for any other reason re-opens that decision. The second assert reads the
    real group_of(), so a future deferrable flag plus a matching
    GROUP_PREFIXES entry lands here too instead of grouping silently; the
    first names GROUP_TOOLS because that is the literal a "cleanup" edits.

    Pinned in tests/test_conventions.py."""
    from harness.core.tool_groups import GROUP_TOOLS, group_of
    from harness.tools.calculator import CalculatorTool

    assert "calculator" not in GROUP_TOOLS, gotcha(
        "calc-grouping",
        '"calculator" was added to GROUP_TOOLS — every sum now costs two '
        "extra model round trips (load_tools + call_tool), defeating the "
        "tool's purpose. Only the >200-token prompt-budget tripwire justifies "
        "this (scripts/prompt_budget.py --per-tool, measured 188 on "
        "2026-11-18); amend this pin in the same change with the number"
    )
    assert group_of(CalculatorTool()) is None, gotcha(
        "calc-grouping",
        "group_of(calculator) is no longer None — something (GROUP_TOOLS or a "
        "deferrable flag + GROUP_PREFIXES match) deferred the calculator out "
        "of the always-sent prefix; the tripwire is the only agreed trigger "
        "for that (see the GROUP_TOOLS assert above)"
    )


def _run_turn_calls() -> list[tuple[str, int, bool]]:
    """Every `<x>.run_turn(...)` / `run_turn(...)` call in src/ and scripts/
    as (path, line, passes effort= by name)."""
    import ast

    found = []
    for scan_dir in (_repo_root / "src", _repo_root / "scripts"):
        for py in sorted(scan_dir.rglob("*.py")):
            tree = ast.parse(py.read_text(), filename=str(py))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                f = node.func
                name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)
                if name != "run_turn":
                    continue
                # `effort=None` literally names nothing: a local call with it raises.
                named = any(
                    kw.arg == "effort"
                    and not (isinstance(kw.value, ast.Constant) and kw.value.value is None)
                    for kw in node.keywords
                )
                found.append((str(py.relative_to(_repo_root)), node.lineno, named))
    return found


def test_every_run_turn_names_its_effort():
    """effort.json has no catch-all level: every turn runs at its AREA's level
    (chat / cron / watch; compaction is the provider's own), and a local call
    with no effort raises mid-turn. So every run_turn( call in src/ and
    scripts/ passes `effort=` BY NAME — a forgotten one would only fail at
    runtime, on the path nobody tested. The browser_delegate child passes its
    parent turn's level (effort=self.parent_effort()), so it needs no
    exemption. A `**kwargs` splat does not count: name the level.

    Pinned in tests/test_conventions.py."""
    calls = _run_turn_calls()
    # Guard against a vacuous pass (a scan that finds nothing is always green):
    # the known turn starters must all be seen.
    seen = {path for path, _, _ in calls}
    for expected in (
        "src/harness/core/orchestrator.py",
        "src/harness/gateway/routes/chat_run.py",
        "src/harness/interfaces/cli.py",
        "src/harness/main.py",
        "src/harness/tools/browser_delegate.py",
        "scripts/smoke_test.py",
    ):
        assert expected in seen, f"the run_turn scan no longer sees {expected}"
    missing = [f"{path}:{line}" for path, line, named in calls if not named]
    assert not missing, gotcha(
        "effort-areas",
        "run_turn( without effort= — the local lane has no default level, so "
        "this turn would raise mid-run. Pass the turn's area level "
        "(effort.json → areas, e.g. area_efforts()[\"cron\"]):\n"
        + "\n".join(missing),
    )
