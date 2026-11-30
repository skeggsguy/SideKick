# Gotchas

Traps no code owns — tooling, host ops, environment, cross-cutting process. Read before your first edit each
session; 1–2 lines each, capped at 8,000 chars by `/party:long-rest`. Traps that live in code are comments and test
failure messages there now; full text of anything moved or shortened: .claude/learnings-archive.md (grep the date).

## Store, data, live daemon

- Any harness command opening the live harness.db applies pending migrations — scratch
  HARNESS_DB_PATH for CLI smoke; back up with raw `sqlite3 .backup` (see learnings 2026-07-17).
- A chat beat runs the BASE chat prompt (paste deployed rule bytes, never paraphrase) plus an auto-injected `<memory>`
  block that can hand an "un-premed" proof — or a recall check — its own answer: verify `messages.idx=0` (see learnings 2026-10-25).
- A stale remembered fact OUTRANKS any documented rule: `<memory>` is a top-8-of-~140 vector pick on the opening
  message — supersede the stale fact FIRST, then test a doc channel (the 25-Oct filing recipe won 10:0 against the
  README-first fact, which had never been injected) (see learnings 2026-11-20).
- A live DB's mtime moving during a scratch smoke is NOT contamination (the Gmail watcher writes `watch_state` on its
  120s cadence) — prove isolation from artifacts (scratch log's `listening on` port, row counts), never mtimes. (see learnings 2026-10-19).

## Host ops & deploy

- Deploy = `launchctl kickstart -k gui/501/com.harness.agentd` ONLY — never kill the shared :8080 llama server — and
  only when no run is active: a kickstart KILLS an in-flight chat run unrecoverably (see learnings 2026-10-10).
- A chat run DETACHES on client disconnect: a curl `-m` timeout leaves it RUNNING and holding the
  shared :8080 slot — free it with `POST /api/chat/{sid}/stop`, confirm via `lsof :8080` (the runs.status row can stay 'running') (see learnings 2026-10-14).
- A quiet kickstart window = THREE reads (`running`=0 goes stale): empty `lsof -nP -i TCP:8080 -sTCP:ESTABLISHED` AND the same
  on `TCP:8787` — lsof's `-i` flags OR, so `lsof -i :8080 -i TCP` matches every socket on the host. Restart proof = `launchctl print
  gui/501/com.harness.agentd` (`state`/`pid`/`last exit code`) + the `agentd listening` line + no new `sweep_orphans` `killed` row (see learnings 2026-11-18/20).
- The live agentd's cwd IS the working tree (no-cache): uncommitted/branch statics are already served to the devices —
  a mid-run bug report can come from code that never lands, and a branch `?v=` bump IS live (ETag revalidation makes the
  staleness invisible) (see learnings 2026-10-31/11-20).
- Scratch agentd: HARNESS_LOCAL_URL=http://127.0.0.1:9 (empty exits; the real one reaches the
  live model); never `pkill -f agentd` (matches the live daemon) (see learnings 2026-10-13).
- A real-socket smoke needs a model that CLOSES: `HARNESS_LOCAL_URL=http://127.0.0.1:9` fails calls in ms (an ACTIVE
  `/live` payload is undemonstrable with it — fake Anthropic-SSE upstream instead); the fake must close-frame (HTTP/1.0)
  after `message_stop` or the SDK hangs with everything parsed. (see learnings 2026-10-19).
- Measure prompt-shape changes with the fork's POST /v1/messages/count_tokens; a prefix gain is
  invisible on a cold start — confirm a warm bookmark (/slots) first (see learnings 2026-10-10).
- Headless Mac: strip com.apple.quarantine before an app's first launch, else it freezes at
  _dyld_start; `sudo killall syspolicyd` clears a stuck verdict (see learnings 2026-09-30).

## Tooling

- No node on the Mac: syntax-check webui with jsc `checkModuleSyntax` or tree-sitter (esprima chokes);
  rm is denied — retire files with a pointer stub (see learnings 2026-10-02).
- Playwright WebKit "hangs" (evaluate/locators time out at 0% CPU) once `sw.js` claims the page — always
  `new_context(service_workers="block")` for WebKit; real Safari is unaffected (BK-050 verify, 2026-11-09).
- Playwright lives in `/opt/homebrew/bin/python3`; in an agent shell `python3` = /usr/bin/python3 (NO playwright) —
  the scroll_follow README claims otherwise (see learnings 2026-10-31).
- `DOM.setFileInputFiles` (CDP) drives the real upload path on a HIDDEN file input, no `Runtime.enable` and no product
  change; for pure render checks skip the daemon — `dom.js` + the module under test beside a probe page on `http.server`. (see learnings 2026-10-20).
- `scratch/backlog`: take the next BK id from Board ∪ Archive IMMEDIATELY before filing (chat filings land uncommitted);
  recount `Counts:` from headings anchored `^### ` PER LINE (the Inbox placeholder carries an inline `### ` — a
  substring count silently reads 1 inbox) (`archived` = every `### ` in Archive.md, migrated `A-` blocks included — a
  close-out that forgets its bump self-corrects at the next close, an Archive MOVE never does); never infer ids from the
  off-by-one BK-02x log lines; log continuations are 29 SPACES
  (headers col 31) — edit against `cat -vet` under `LC_ALL=C` (a UTF-8 shell's awk/sed break on `—`/`→` — do structured surgery in Python), never a rendered read (see learnings 2026-10-25).
- Backlog close-out edits: criteria are NOT blank-line separated — append criterion evidence per `- [ ]`, never
  "to the next blank line" (it swallows all four into one); a filed item's DURABLE pointer names `Archive.md`/the board,
  never `scratch/` or "on branch X" — scratch is gitignored and the worktree dies (BK-016/BK-047). Close out ONE item
  fully then commit before starting the next: a single-file board cannot stage two items' edits apart (BK-052's
  `git add -A` commit carried BK-053/054's close-out text). Scripted filings must write each junction as
  blank/`---`/blank — a new item landing on a closing `---` makes `text\n---`, a SETEXT H2, and `check_contract.py` misses it (BK-057).
- A "supply" pin written as `"name" in module_source` is satisfied by the module's IMPORT line and by comments — it
  stays green when the dep is dropped from its bag. Anchor supply pins on the bag literal AND strip comments inside it:
  the completeness net below shares the same silent green if you skip either (BK-020; BK-046).
- The jsunit tier wires its OWN subject: every *.test.js calls the module's wire fn itself, so the tier pins membership
  + behaviour but never a boot CALL SITE — a webui module activated from app.js needs a test_conventions source pin
  (BK-056: 47 green checks with every Copy button dead).
- The live catalog is `GET http://127.0.0.1:8787/api/tools`, Bearer-guarded (token in `.env`) — and `.env` is
  CRLF: pipe through `tr -d '\r\n'`, or `source .env` spews `command not found: ^M` (see learnings 2026-11-18).
- Geometry probes inside a NESTED scroller: element and full-page shots clip to the viewport (a plausible-looking blank
  PNG). Record the box, grow the viewport HEIGHT to the element's (width is the criterion), `scroll_into_view_if_needed()`,
  then shoot. And closed `<details>` children lay out but paint/hit-test NOTHING — open folds before measuring (BK-016).
- `scratch/backlog` is a git repo two live party runs share: a board edit can interleave with another run's mid-work —
  anchor deletions/appends on CONTENT (never remembered line numbers), touch no git state there from a member session,
  and let the Guide stage (BK-037).
- Close-out ticks: a criterion's explanatory prose is a claim like its numbers — quote the artifact's field + engine,
  not a blended paraphrase (BK-015's Archive said "overflows into the wrap" where its own JSON said
  `scrollWidth == clientWidth`; corrections ride `## Log` lines, see ccc2100).
- Mutation gates can't grep the bare word `MUTATION` (a committed comment holds it — exit 0 on a CLEAN tree): use a
  unique marker per mutation and CONFIRM it is present before believing any red/green that depends on it — a batched
  edit call can silently drop one edit (BK-057 close-outs; the calculator quest).
