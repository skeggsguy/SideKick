# jsunit — the offline JS unit tier (minimal BK-020)

Stood up by plan `bk-019-run-lifecycle` Step 2 because BK-019's
transition-table criterion needs a place to unit-test DOM-free modules.

**What this tier is:** the REAL webui ES modules, imported unmodified by test
modules, driven under the cached `chrome-headless-shell` (no node on this
Mac — recipe from `tests/fixtures/pwa_resume/run_probe.py`: symlink mirror →
`http.server` → `--dump-dom` → parse the `JSUNIT-RESULTS` block).

**What may be tested here:** DOM-free modules only — `replay.js` and
`runstate.js` (design §2.6 keeps runstate renderer-free precisely so).
`transcript.js`/`status.js` touch the page at import time → they stay with
the probe fixtures. A module that only builds DETACHED elements and touches
nothing at import (`stream_md.js`, BK-028) is fine. **rAF never fires under `--virtual-time-budget`
(gotchas) — anything rAF-paced belongs to the probe tier, never here**, and
that admission rule is ENFORCED: `suite.html` replaces `requestAnimationFrame`
with a thrower and the suite (plus its page-error handler) turns any rAF use
into a loud red, never a silent no-op PASS.

## Run

```sh
uv run pytest tests/test_jsunit.py -q          # the tier's entry point
python3 tests/fixtures/jsunit/run_jsunit.py    # standalone (stdlib only)
```

Exit codes (pwa_resume precedent): `0` all green · `1` a check FAILED (red
tier) · `2` harness broke (jsc parse, no cached chrome, suite never
reported).

## Layout

- `suite.html` — the bare runner page (a `<pre>` + a page-error handler).
- `suite.js` — entry module: imports every `*.test.js`, calls `runAll()` once.
- `runner.js` — micro-runner: `test`/`xtest`/`check`/`eq`, per-test reset of
  `ui` (fixtures arming `ui` directly IS the project's test seam).
- `replay.test.js` — replay.js's dedupe rules as they exist pre-BK-019:
  per-run watermark, painted-interval skipping, the gap suffix, the
  run-identity cold-join triggers, `markRunDone` terminal stamping. Each
  check's name states the rule it pins. BK-020's `/live` section runs the
  real `fetchLive` over the tier's own `http.server`: a real 404 answers
  the `{missing:true}` sentinel, transport down answers null (the one
  `window.fetch` swap — that section's note says why it must be a swap).
  The ask's `?since=` suffix is NOT pinned here: every `/api/…` path 404s
  with or without a query, so no answer can discriminate it.
- `runstate.test.js` — the run-lifecycle controller (BK-019 Step 3): one or
  more tests per transition T01–T22 + async T27, keyed to the recovery paths
  (names quote the design §4 table), plus the phase-derivation matrix, the
  D4/D5/D6 pins, and the reset pair pinning `resetUi()`'s runstate fields;
  BK-027's `bg …` tests cover the background-run marks (T28/T29, `ui.bgLive`).
  T17/T20/T21/T27 live in resync.js since BK-034 and are imported from there;
  BK-057 step 3 added the `bg Stop …` tests (T28's mark as Stop's fourth
  source: the D4 hold beside it, the on-screen `bgRunStart` arm, the
  run_done hand-back) — T30/T31/T33 moved to observe.js at runstate's cap.
  multi-chat-stop added the `multi-chat …` tests: several own streams (one
  turn each in `ui.liveTurns`, one entry each in the `ui.resync` map), the
  screen-scoped composer and Stop (the derived predicates are imported from
  runclaims.js), each terminal handing back only its own screen, and two
  dropped streams recovering independently.
- `observe.test.js` — BK-034's observed run (the third Stop source,
  `ui.observed`): the arm from the /messages join (T31) and rerouted events
  (T06), leave/switch (T30), the terminals (T10/T11/T18/T22), the observe-watch
  tick (T32), stop racing done, and hidden mid-run. BK-057 step 3's `bg join`
  tests ride T31: a `live:null` join on a screen marked by a bg run (T28)
  arms Stop — the mark is the hold — and restates Send once the join's
  `bg_live:null` heal frees it. The entry half (observe.js) and the
  arm/clear writes (runstate.js) are imported separately, mirroring the split.
  Its `screen mount` pair covers `screenEnter` (multi-chat-stop; it replaced
  BK-057's `bgArm`): the toast / Fire-now mount runs no `/messages` join, so
  the mark's Stop arms there instead (read-only), and every screen change
  restates the composer for the NEW screen.
- `stream_md.test.js` — BK-028's streaming markdown renderer (`stream_md.js`):
  `settle()`'s hold-back and repair table, the per-frame invariant (the
  morphed bubble equals a fresh `renderMd(settle(prefix))` on every frame),
  no re-type / raw marker / dropped node between frames, selection and
  `<pre>` identity, and the 3g golden (final == `renderMd(raw)`). It uses
  DETACHED elements — fine here — but there is still no `index.html` DOM
  fixture and no rAF. `suite.html` loads the real `marked.min.js` +
  `purify.min.js` for it: without them `renderMd` falls back to `esc()` and
  every golden passes vacuously, which its first test pins.
- `picker.test.js` — the effort picker (`picker.js`, effort-areas step 4):
  `wirePicker()` over a DETACHED `<select>` and a health promise the test
  resolves, rejects or leaves pending — saved pick wins, a fresh device sends
  no effort until `/api/health`'s `chat_effort`, Max, Sonnet reveal/fallback.
  It uses the page's real `localStorage` ("effort" key, restored per test).
  The app.js boot call is pinned in `test_conventions.py`, not here.
- `jsc_check.js` — jsc `checkModuleSyntax` parse-check (trust the printed
  line, `quit(1)` exits 0).
- `run_jsunit.py` — the driver; `main()` returns the exit code so
  `tests/test_jsunit.py` can call it in-process.

## Adding a test file

Create `<module>.test.js` here, import it from `suite.js`, add both to
`jsc_check.js`. `run_jsunit.py` symlinks `*.test.js` automatically.

## Proving it can still go red

The tier guards nothing if it cannot fail. Two rituals, both belong in the run
report, never a commit:

1. **A rule's expectation:** flip an expected value in any test, rerun, expect
   a `FAIL` line naming the rule and exit 1 — then revert.
2. **The runner itself:** the permanent `xtest` control covers BOTH reporting
   primitives (a false `check` AND a deliberately-unequal `eq`), so a rot to
   "always passes" reds instead of greening the file. `suite.html` throws on
   `requestAnimationFrame` and `replay.test.js` asserts that throw, so the
   admission rule is enforced, not prose; and an async test proves an await
   chain completes before the dump (an unfinished one exits 2, never PASS).
