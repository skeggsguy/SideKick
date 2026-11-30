# Decisions

Why A over B, for choices below plan level. Architecture-level locked decisions live
in the table at the top of docs/PLAN-v2.md — that table is the source of truth; do not
duplicate it here. Read before choosing between approaches — keep entries ~2 lines, newest first.
Full text of shortened entries: .claude/learnings-archive.md (grep the date).

Format: `YYYY-MM-DD — decision — why`

- 2026-11-25 — chat auto-naming starts at on_answer_complete (Stop/error: run()'s finally) and `done` never waits on it;
  a late title rides /api/events — rejected run-start naming (supersedes its "title while the answer streams"): on the
  utility lane it shares the GPU with the first prefill (TTFT ~570 → ~410 tok/s, user's key moment).
- 2026-11-24 — utility-lane calls THINK at effort.json `areas.utility` (low; a fifth area) with ONE 1,000-token reply cap
  per call — user's call, replacing thinking-off (zero `thinking_budget_tokens` + `reasoning_budget_message`): the model's
  normal path over a server-specific trick. Cost: triage ~7 s vs 1.8 s; extraction used 475/1000 (a fact-heavy turn can
  hit the cap → None, traced). The chat status row drops the narrower utility slot (`model_status.people_slots`, by n_ctx).

- 2026-11-24 — utilities (triage, prediction, titles, extraction) pick ONE backend via `HARNESS_UTILITY=server|apple`
  (default server; replaces `HARNESS_APPLE_FM=off`), built by one factory; no fallback — the chosen one down = utilities
  down. Server = a new thin client on :8080 `/v1/chat/completions` with `X-Lane: utility`, thinking off, json_schema
  output. Rejected reusing AnthropicProvider (agent-turn machinery, no classify/title, unconstrained output), a
  config-file key (lane availability is a host fact) and a web toggle (YAGNI). Why: a local model with enough context,
  and calls verifiably on our own box.
- 2026-11-24 — ONE shared extraction transcript cap, 40k chars/side, whichever backend — user's call, accepting that
  on `apple` a LONG turn (~>20k chars all told) overflows Apple FM's 8k window, the halved retry too, and extraction
  fails for it (short turns still fit — corrected from "every turn" after the build); documented in the README. Rejected a per-backend `transcript_chars` (below) — server is the backend in use; Apple FM is a reserve.
- 2026-11-24 — *Superseded same day (user chose one shared cap):* the extraction cap DECLARED BY THE BACKEND
  (`transcript_chars`: server 40k, Apple FM 4k).

- 2026-11-24 — effort is FOUR levels (low/medium/high/max; inkling max→xhigh 0.99, qwen high→high, max→xhigh) with
  per-AREA defaults (chat/cron/watch/compaction — NO catch-all: a caller that names no area raises) in the same config
  file as the per-model maps; areas speak the harness levels, never per-model. HARNESS_EFFORT and HARNESS_MAX_TOKENS
  retired (thinking_budget 50k in the config; compaction at 130k, leaving ~10k slack in inkling's 200k slot). Rejected per-model area defaults (the model map already
  translates) and env vars per area (.env is host/secrets, not shareable config). Reverses 2026-11-21's three levels:
  its 'xhigh needs per-model translation anyway' objection is answered by effort_levels.json.
- 2026-11-23 — concurrent turns' status rows share ONE `SlotClaims` registry (model_status.py; chats + bg runs): armed
  watchers match, in send order, the newest unclaimed PREFILLING slots above their baselines; claims drop on a llama
  restart (id_task resets). Rejected a per-watcher rule (every simultaneous chat read the newest slot — measured 13
  wrong of 25) and a pre-send /slots prime (/slots blocks to the batch boundary, ~10 s under prefill).
- 2026-11-23 — the composer is SCREEN-scoped; Stop never targets an off-screen run (`runclaims.js`: `composerMode()` =
  Stop iff a turn/resync/observed/bg claim names `ui.sessionId`; `stopTarget()` = the screen's id or null) — rejected
  the page-wide hold + BK-057's quiet-screen chain: a stream left mid-run kept Stop everywhere, swallowed chat B's
  send, and B's Stop stopped A. An off-screen run is stopped by opening its chat. Pinned in runstate.test.js.
- 2026-11-23 — the composer RESTATES exactly when a transition changes a claim on the screen's session, plus
  observe.js `screenEnter` on every screen change (wizard-endorsed) — rejected restate-on-every-transition: an
  off-screen stream's terminals would write onto a screen they don't own (jsunit pins `[]` for them). The cost, a
  missed restate = a lying label, is netted by sendmode.js `labelHeals` on both gates (source-pinned, test_conventions).
- 2026-11-23 — chats get a GLOBAL cap, `HARNESS_MAX_CHATS` (default 3; `Gateway.busy_reason`, after the per-session
  reasons) — 3 chats + the orchestrator's 2 bg runs = inkling's 5 slots at -np 5 (on fewer slots a chat waits, status row busy); the 4th
  send 409s naming the cap, never queues. Sonnet chats COUNT (simplest; the cap bounds RAM/tool load too) — rejected
  a local-only count. Bg runs never count (the orchestrator caps its own). The client shows the 409 copy verbatim
  (T12). Pinned in tests/test_chat_cap.py.
- 2026-11-21 — *Superseded 2026-11-24 (four levels, per-area defaults in config):* effort is now three levels (low/medium/high), no more off: the UI/picker/HARNESS_EFFORT speak low/medium/high and each served model's template vocabulary is mapped through effort_levels.json (efforts.py — one entry per model, added when a model is); rejected keeping four levels (xhigh needed per-model translation anyway) and a per-call config (the mapping belongs with the provider, not the picker).

- 2026-11-21 — memory extraction runs OFF the run's critical path (`MemoryExtractor.schedule()`: own task, kept
  ref, surfaced done-callback) — the 2026-11-20 stall had `done` and the composer's Send waiting 2 min 16 s on
  best-effort tail work; rejected a 30 s await bound (dead Stop button every turn) and cancelling the tail on
  Stop ("a titled chat beats a stopped one"). Pinned by test_run_turn_does_not_wait_for_memory_extraction.
- 2026-11-21 — a refused Stop press SPEAKS: netStop's catch → the status row ("Finishing up…" on 409, "Nothing
  to stop" on 404; labels.refusalLabel) — the 409/404 landed in `.catch(() => {})` and the press looked broken;
  rejected a composer hand-back on 404 (runstate stays the one lifecycle writer) and swallowing + retrying.
- 2026-11-21 — Apple FM extraction is BOUNDED: the reply is capped at RESPONSE_RESERVE
  (GenerationOptions.maximum_response_tokens — the pre-check's reserve becomes a real guarantee), 30 s timeout,
  ONE halved-transcript retry on a context overflow (the schema's tokens escape the pre-check); rejected a
  shrink-only retry (the 2026-11-20 runaway was reply-side) and no cap (malformed output accepted: best-effort).

- 2026-11-21 — the code-block Copy button is an icon-only 32px chip in a transparent 44×44 tap box, ack = glyph swap
  (check mark, never a box change) — half the old 80×44 text chip's bulk (user: "awkwardly large"); rejected
  shrinking the tap target with the chip (iOS HIG 44pt) and a ::after hit-expander (steals taps from outside the
  wrap). Geometry + rationale in copybar.css's header and test_copy_chip_reserves_a_gutter….
- 2026-11-21 — BK-057: scheduled runs ARE user-stoppable — the composer's Stop arms for a background run on
  screen (`bgLive`, route 202 via `background_runs`, row `cancelled`); rejected declaring them un-stoppable
  (criterion-5) and shell-only kill — the bg stop strands nothing a chat Stop wouldn't. See learnings 2026-11-21.
- 2026-11-21 — BK-057: with two runs live the Stop button names the run ON SCREEN — `stopTarget()`: any claim
  on `ui.sessionId` (incl. a bg mark) outranks the off-screen chain (quiet screen: liveTurn › resync › observed).
  Rejected chain-order-first: it stops an off-screen run while the visible one keeps the model slot. See learnings 2026-11-21.
  SUPERSEDED 2026-11-23 (quiet-screen clause): with several chats live the chain stopped the run you meant to keep —
  a quiet screen now reads Send and stops nothing (screen-scoped composer, above).
- 2026-11-21 — BK-057: a `live:null` join with no bg mark now RESTATES Send (was silent) — the only transition
  that frees the button after a stale bg mark heals (T34); rejected silence: the screen sits on Stop for a dead
  run until reload. One BK-034 join expectation updated. See learnings 2026-11-21.
- 2026-11-20 — Sidekick's chat-filing context blowout is fixed by a **cheap-path runbook in `scratch/backlog/README.md` +
  the `<!-- LOG-END -->` sentinel** — rejected per-item files, a `backlog_add` tool, and Google Tasks: the board job
  is capture-only and the README hook suffices; heavier fixes stay the named escalation. See learnings 2026-11-20.
- 2026-11-20 — BK-058: an egress-budget approval grants **the next block of `egress_budget` calls** (asks again at
  80, 120…), "yes"/"always" alike — rejected clearing the whole turn and never prompting: both dissolve the
  40-call chunked-exfil bound. Only the volume gate widens — never `secret_read`/`internal_probe`/`new_destination`.
  See learnings 2026-11-20.
- 2026-11-20 — the ?recoverdebug capture's Copy button lives in a new `trace_copy.js`, re-ensured per-tick by
  app.js's 2 s pump — rejected events.js (419/420 under the LOC cap) and trace.js (its pure/jsunit contract),
  and rejected a trace-upload endpoint (new ingest surface for what a paste already moves).
- 2026-11-20 — BK-056's Copy chip reserves a **horizontal gutter** (`--md-copy-w` + `padding-right`, chip
  `min-width`) — rejected a reserved bar above each block (~40 px vertical; `deltaH = 0` holds without it) and
  leaving the overlap: on a fitting line covered glyphs were unreachable, not unscrolled. See learnings 2026-11-20.
- 2026-11-20 — BK-056 **duplicates `trace_copy.js`'s clipboard dance** rather than sharing a helper —
  rejected refactoring another session's unreviewed module mid-run and importing it (it drags `trace.js` +
  `ui` state into the transcript path); a shared `clipboard.js` is the named follow-up.
- 2026-11-20 — BK-056 device proof runs in **Xcode's iOS simulator** (real WebKit, Safari + Add-to-Home-Screen
  PWA) driven by computer-use — rejected deferring criterion 2 to a Tom device run as the only proof (the
  simulator reproduces the WebKit clipboard path; only the real-phone Tailscale hop stays a spot-check).
- 2026-11-20 — BK-056's Copy button rides **renderMd's post-sanitize splice** (the `.md-table-wrap` precedent) —
  rejected a marked-renderer wrap (pre-sanitize, untrusted-adjacent) and an after-the-fact DOM pass (serialization
  mismatch makes BK-028's morph tear the button out every frame). See learnings 2026-11-20.
- 2026-11-20 — BK-056 copies **the fence content verbatim** (`textContent` minus exactly marked's one trailing
  newline), morph-updated while streaming — rejected raw textContent (invisible trailing-newline drift) and
  hide-until-settle (plumbs settle-state in for a rare tap). See learnings 2026-11-20.
- 2026-11-18 — `calculator` is **always-on**, not grouped (overriding `docs/adding-a-tool.md`) — grouped costs 2
  round trips per sum and the tool exists to be instant; the 200-prompt-token tripwire (measured 188) is the only
  agreed route to grouping. Pinned by `test_calculator_is_always_on_not_grouped`. See learnings 2026-11-18.
- 2026-11-17 — A read-only `calculator` tool: safe parse-tree arithmetic (`+ - * / // % **`, parens, sqrt/round/
  min/max) + list stats, NEVER `eval()` — rejected `sandbox_run` (MUTATING_LOCAL + Docker + group round trips;
  unreachable from restricted runs): the local Qwen is the arithmetic-weak model `convert_time` already covers.
  See learnings 2026-11-17.
- 2026-11-16 — BK-055: the writing row's space **opens and closes with the run, ANIMATED** (BK-030 accordion at
  `--cs-dur`; wheel-parked readers held by `holdShrink`) — *SUPERSEDED same day:* was "save the space" (`0c64afe`,
  the strip read as a gap); both reject keepRead's gap restore (it MOVES the top). See learnings 2026-11-16.
- 2026-11-15 — BK-052: a bad-link upload keeps its chip, retries once at 3 s, aborts at **150 s per POST
  attempt, re-armed per attempt** — rejected 60 s (slow3g × 4 MB lands in 85.6 s; 120 s lost to 123.37 s) and
  client-side compression (rewrites what the server dedupes on). Hostage ≈ 2 × 150 + 3 s ≈ 303 s. §6/§8.
  See learnings 2026-11-15.
- 2026-11-15 — BK-053: raised budgets (connect 2.0 → 8.0 s, total 25 s) **plus ONE backoff retry of the whole
  geocode+forecast attempt** — rejected a second source (YAGNI: the edge self-healed in 31 min) and editing the
  live briefing prompt (an inline trigger prompt holds its only copy). See learnings 2026-11-15.
- 2026-11-15 — BK-054: **raise RLIMIT_NOFILE best-effort at startup** and reap CONNECT tunnels idle 120 s —
  rejected a concurrency cap: it throttles browsing to fix launchd's 256 ceiling where the healthy set is ~40 FDs;
  the cap stays the escape hatch if EMFILE recurs. See learnings 2026-11-15.
- 2026-11-02 — BK-016: the tools-row fix is **a real `flex-basis` on `.tool-meta` (240px) + row wrap inside a
  `≤600px` gate (shape A)**, not a side-share budget (B starves the always-ask label to ~58 px ≈ min-content);
  BK-043's tablet decision must keep wrap+basis together below 600. See learnings 2026-11-02.
- 2026-11-02 — BK-020: a source pin retires only into a jsunit check that goes RED under a module mutation, never
  because the module "executes in the tier" — rejected the execution bar after three silent greens; partial
  coverage demotes to a GAP. See learnings 2026-11-02.
- 2026-11-01 — README is a **runnable project that is also a showcase** (Flash-Next structure) — rejected keeping
  the "published personal system, not a product" stance: the system is now runnable, and one honest "what it
  really takes" paragraph covers the cost. See learnings 2026-11-01.
- 2026-11-01 — SUPERSEDED same day (owner's call: a headline-numbers section read as a stats dump; counts moved to
  Dogfooded-on, costs to $0 local / ~US$10–20 a month Sonnet): was README headline numbers from the runs table —
  rejected approval-prediction accuracy (82.3% loses to the 95.4% always-approve baseline). See learnings 2026-11-01.
- 2026-11-01 — The README names the **concrete dogfooding workflows** (property watch, restaurant booking, holidays,
  document batches) — rejected generic phrasing: owner's call, not sensitive, and it brings the project to life.
- 2026-11-01 — The owner's display name comes from **`HARNESS_USER_NAME` in .env** (greeting + system prompt; unset =
  no name) — rejected a web-UI setting: a single-user value read at startup needs no UI or storage.

- 2026-11-01 — BK-024: reopening your own chat mid-run **un-latches the stream** (runstate T35 `reopenResume`;
  supersedes BK-019 D9's paint freeze) — rejected an explicit "run in flight elsewhere" state: the join + buffered
  flush already dedupe a mid-run open. See learnings 2026-11-01.
- 2026-11-01 — BK-015: phone md-table sizing is **cell-level word sizing + a `min-width: 3em` column floor
  (variant B), not `table-layout: fixed` equal columns (A)** — measured 390px: A crushed the Item column
  190→90.3 px; B's floor is honoured in BOTH engines (0 COLLAPSE, docSW==390).
- 2026-10-31 — BK-031: "Show less" holds **its own button** under the finger (follow.js `keepAt`: scrollTop −=
  the shrink, never a clamp) while "Show all" keeps scrollTop (keepRead) — rejected keepRead for both (the button
  jumps 634 px) and an animated toggle. See learnings 2026-10-31.
- 2026-10-31 — BK-030: an UNPINNED reader's animated accordion close holds its header by **bottom slack** (follow.js
  `holdShrink`: the clamp deficit reserved as padding before the close, trimmed only after) — rejected per-frame
  scrollTop compensation (the clamp IS the move) and transform/clip (layout height still drops). See learnings 2026-10-31.
- 2026-10-31 — BK-036: a chat stream that ends **cleanly after the run started is T15, not T14's "agentd
  restarted"** — resync armed, Stop kept, /live decides; plus T33: a T27 gap-fill arms Stop when nothing holds it.
  Rejected keeping T14's hand-back (dropped the sender's Stop for a whole tool call). See learnings 2026-10-31.
- 2026-10-31 — BK-029: **any press in `#chat-log` unpins** — touchstart (reaffirmed by the user) plus mouse/pen
  pointerdown, bare taps included; a mid-run pill/thinking open pauses too. Rejected tap-hold + 10 px slop (built,
  then reversed): touching the transcript means "stop moving". See learnings 2026-10-31.
- 2026-10-31 — BK-037: confabulated routify/OSS relay hosts are blocked **host-anchored — one regex, two call
  sites** (`check_target` before DNS + `egress_proxy.target_addresses` before connect) — rejected scanning call
  arguments/whole URLs (over-fires on prose) and the `/etc/hosts` sinkhole (a network error, not a directive).
  See learnings 2026-10-31.
- 2026-10-31 — BK-037: the relay refusal is a **directive-shaped tool result** (`RefusedConfabulated(Refused)`,
  audit `is_error=0`), never `RefusedInternal` — rejected the egress taint (29 dials carried no user data) and
  raising for `is_error=True` (six files of churn). See learnings 2026-10-31.
- 2026-10-30 — BK-023: the `?recoverdebug` capture **collapses no-op `endThinking` runs at render** (key = name +
  state + rendered frames → one `first-last … ×N` line) — rejected dropping them at the `tlog` push: the raw
  `_thinkLog` keeps every entry (probe G counts raw ones). See learnings 2026-10-30.
- 2026-10-30 — BK-023: trace entries carry **event time stamped AT PUSH as `e[3]`**, stack at index 2 with an
  explicit `null` pad — rejected drain-time stamps (a 2 s drain cannot separate pacing from a catch-up burst) and
  reordering the tuple (`probe.js`/the capture read `e[0..2]` positionally). See learnings 2026-10-30.
- 2026-10-30 — gotchas.md stays **one file**; the cutback evicts by kind (dead decisions, test-guarded gotchas) —

  rejected splitting gotchas into per-area files loaded on demand (Tom's call: a trap met outside its area would be out of view).
- 2026-10-30 — BK-022's on-device recovery trace arms from a **second manifest's `start_url` (`/?recoverdebug=1`)** behind
  a static launcher page — rejected a stored/tab-set flag: Home-Screen apps are storage-isolated from Safari (webkit 181849).
- 2026-10-30 — BK-019: the chat-run phase is **derived, never stored** (`runstate.js derivePhase`; `done`/
  `stopped`/`error` are transitions) — rejected a stored `ui.phase` (fixtures arm `ui.resync`/`liveTurn` directly,
  so it desyncs) and holding `done` (a late `title` must still land). See learnings 2026-10-30.
- 2026-10-30 — `runstate.js` owns slot **existence and identity**; `replay.js` keeps the per-slot dedupe arithmetic —
  rejected absorbing replay's watermark logic (~270 lines; fixtures write `ui.liveSeq` directly) and a stored-effects
  queue (transitions RETURN effect tokens; the router applies them). See learnings 2026-10-30.
- 2026-10-30 — the `thinking`/`pills`/`transcript` cycle breaks by **injection wired in `transcript.js`'s module
  body** — rejected re-export indirection (cycle stays live), a `bubble.js` extraction (can't break `thinking↔pills`)
  and hoisting close calls to callers (probe F pins `endThinking`'s stack). See learnings 2026-10-30.
- 2026-10-30 — the JS unit tier runs the **real webui modules in cached headless Chrome over `http.server`** via
  `tests/test_jsunit.py` — rejected installing node/bun (none on this Mac) and browser-only lifecycle tests (~0.65 s/test
  keeps it affordable offline). See learnings 2026-10-30.

- 2026-10-29 — BK-017 **amends** the 2026-09-28 gesture-only unpin: follow.js also unpins on an upward scroll that is
  not an app write (±2 px) and lands `gap > 1` (keyboard/scrollbar fire no gesture) — rejected unpin on ANY upward
  scroll (a follower unpins at every thinking-strip collapse). See learnings 2026-10-29.
- 2026-10-29 — BK-017 read-position preservation is **two-branch** (keep `scrollTop` if ≤ the new `maxTop`, else
  restore the pre-change gap), gated by `isFollowing()` captured BEFORE the change — rejected pure distance-from-
  bottom (blind to clamps) and pure gap-preservation (drags a reader 47–71 px per collapse). See learnings 2026-10-29.
- 2026-10-29 — `#chat-log { overflow-anchor: none }` **kept though not load-bearing** — rejected removing it (a gap-0
  unpinned view still gets carried down and read as intent) and a ResizeObserver net (sees only the clamped value).
  See learnings 2026-10-29.
- 2026-10-25 — Background runs ride the **chat lane**, not code: a chat waits behind a run's in-flight call — rejected
  keeping code (cuts + 300s holds stalled runs; preemption let a chat slip into a live run's session). See learnings 2026-10-25.
- 2026-10-25 — BK-001 tool-result images, `view_page` and a scheduled job's vision verdicts **reverted** (too heavy for
  the local model; BK-003 stayed); its ruling stands: bounded jail writes are MUTATING_LOCAL, never READ_ONLY. See learnings 2026-10-25.
- 2026-10-24 — Backlog work runs as **one supervised party run** (fighter builds, cleric reviews each, checkpoint commit
  per item) — rejected an autonomous scheduled loop: unattended code + destructive tools, and review can't stay honest.
- 2026-10-24 — **`scratch/backlog/` is the backlog SSOT** (its own git repo); `todo.md` went to `Parked.md` — rejected
  a parallel `todo.md` (two sources of truth) and filing it in Archive.md (shipped/closed items only). See learnings 2026-10-24.

- 2026-10-22 — Compaction summarizer **thinks on `low` with a fenced transcript** (lead-in + closing "now write the
  summary") — rejected raising effort (the framing was broken, not think depth) and softening the cut (gate-gaming). See learnings 2026-10-22.
- 2026-10-22 — **No deterministic output guards on the compaction summary** (Tom) — the eval measures instead; rejected
  a verbatim-coverage guard: the parrot was confabulation, not copy. See learnings 2026-10-22.
- 2026-10-22 — Compaction output **10k think + 10k text** (`COMPACTION_MAX_TOKENS` 20k, parameterized `answer_headroom`)
  — rejected 14,096 with the stock reserve: only 4,096 of text, so a ceiling summary truncates silently. See learnings 2026-10-22.
- 2026-10-22 — An **implausibly short summary is a failed summary** (< max(200 chars, 2% of band target) → failed path,
  no retry) — rejected persisting it as success: a frozen `ack` folds forward forever. Pinned test_echoed_instruction_summary_persists_as_failed.
- 2026-10-22 — Compaction STILL rides the -np 1 llama slot on a **corrected premise**: persisted checkpoints make it one
  cold prefill per budget crossing — rejected moving it off-server; supersedes 2026-09-30's premise. See learnings 2026-10-22.
- 2026-10-22 — Compaction is **persisted** (`session_checkpoints`, migration 015) and resume rebuilds it byte-identically —
  supersedes 2026-06-12's in-memory half; the full-history `messages` half stands. See learnings 2026-10-22.
- 2026-10-21 — A **failed summary is persisted too** (`summarized=0`), no retry — rejected skipping the write: it
  resurrects the per-turn re-summarize loop on a transient outage. Pinned by a test.
- 2026-10-20 — A doc upload needs a **claimed extension matching its magic bytes** — rejected a magic-only sniff: it flips
  `test_post_rejects_non_image_with_415` to 200, and only the claim fixes the suffix `read_document` dispatches on.
- 2026-10-20 — The original filename lives in an `uploads/<hash>.name` **sidecar, re-sanitized on read**, not copied by
  `copy_file` — rejected embedding it in the id (widens the traversal regex, breaks hash dedupe). See learnings 2026-10-20.
- 2026-10-20 — The document hint carries the **absolute** jail path — rejected the relative form (file tools anchor to
  daemon cwd); cost: the host path reaches the opt-in Sonnet lane.
- 2026-10-20 — `copy_file` **refuses secret-class sources outright** rather than serving them and tainting —
  rejected the `read_file` taint route: egress taint is name-based and would not follow copied bytes.
- 2026-10-19 — Doc attachments (pdf/docx/xlsx/txt, 20 MB, no OCR) are read **on demand** via a path hint +
  `read_document` — rejected inline extraction at upload (a 200-page PDF eats the window, can't be paged) and OCR tooling.
- 2026-10-19 — Doc saving is **chat-driven** (scratch copy / `drive_upload`); uploads land in `scratch/uploads` —
  rejected UI save chips (same deferral as images, 2026-10-14).
- 2026-10-19 — resume replays the **unpersisted tail**, joined at `ChatRun.persisted_seq` — rejected replaying the ring
  from 0: persisted tool steps re-paint, and rows carry no `seq` to dedupe against.
- 2026-10-19 — ring capacity **65,536** (~105 min, 2.1× the longest run), overflow reported as `gap` — rejected
  `QUEUE_MAXSIZE`'s 4000 (≈6.4 min; a lost mid-run head can't heal) and a byte cap. See learnings 2026-10-19.
- 2026-10-18 — Run identity: a slot vouches for exactly ONE run; a batch it can't vouch for COLD-JOINS — rejected
  gap-fill heuristics (seq restarts per run; a guessed mark is token loss). Pinned probe_live (see learnings 2026-10-18).
- 2026-10-18 — System-prompt trim (option A): file/sandbox tools defer to a group, web tools stay native, tool guidance
  lives only in descriptions — rejected deferring web tools (most-used). *Superseded in part:* notify stays native. See learnings 2026-10-18.
- 2026-10-18 — Recall reinforced for OPS LESSONS (recall before a repeat task; `remember` the method after a
  multi-attempt one) — rejected leaving saves to the extractor alone.
- 2026-10-18 — PWA "accurate on reopen" = **server contract first** (seq + per-run ring + projection, then one client
  resync) — rejected the advice's literal order (re-learns the reverted lossy re-sync) (see learnings 2026-10-18).
- 2026-10-17 — iOS PWA resume flash: **atomic re-render only** (fetch-then-swap) — rejected re-sync-on-first-recovered-
  event (built, REVERTED: it wipes the partial head). *Amended 2026-10-18:* only STORE-sourced mid-call re-sync is banned.
- 2026-10-16 — Settings panes keep **one vertical scroller** (`.cards`) on its own merits, NOT as the phone-swing fix
  (that was horizontal overflow; the "nested touch layers" theory was disproven on device). See learnings 2026-10-16.
- 2026-10-14 — Attachment thumbs load same-origin `/media/<id>`, not `blob:` URLs (WebKit CSP `img-src 'self'` rejects
  `blob:`); cost: a placeholder during upload (see learnings 2026-10-14).
- 2026-10-14 — Image attachments v1 = attach + see + respond (picker, removable chips, uploads kept on disk as path refs)
  — rejected Drive-save, reverse-search and a prune job as premature. See learnings 2026-10-14.
- 2026-10-12 — reddit_comments reads the post's .rss Atom feed over the .json API (403s
  non-browser clients) — rejected curl_cffi spoofing, an OAuth app, redlib mirrors; cost: no scores (see learnings 2026-10-12).
- 2026-10-10 — Apple FM triage refusals fixed by a named `<email>` tag + one free-text retry,
  over permissive guardrails (no effect) or restoring the cloud fallback (see learnings 2026-10-10).
- 2026-10-10 — Always-on profile/preference facts move to the END of the system prompt, FROZEN per
  session in sessions.memory_profile — rejected per-run rebuild (re-prefills) and an in-memory map (see learnings 2026-10-10).
- 2026-10-02 — Cloud fallback tier DELETED: local lane mandatory, Sonnet 5 a per-chat opt-in (one
  picker, effort medium, no tool groups) — the silent ladder made cloud the invisible default (see learnings 2026-10-02).
- 2026-10-02 — Split every file past ~400 lines, pinned by cap tests at 420 (one exemption) — the
  monoliths were where bugs hid; the number is a tripwire, not the goal (see learnings 2026-10-02).
- 2026-10-01 — Chat responsiveness: 15s heartbeat, live status row, reconnect pill, title at turn
  start, extraction off the critical path, explicit Stop; opencode contention surfaced, not fixed (see learnings 2026-10-01).
- 2026-09-30 — Compaction may use the -np 1 llama server; extraction stays off it (fires every turn) (see learnings
  2026-09-30). *Superseded 2026-10-22:* the "prefix is lost anyway" premise was wrong; the practice stands.
- 2026-09-28 — Cutover to the Mac mini done; WSL files deleted with a recovery note (docs/macos-host.md
  "Formerly WSL") rather than kept as fallback (see learnings 2026-09-28).
- 2026-09-28 — "Feel" UI choices (scroll, pacing) settled with a live slider demo on the iPad, not
  prose — the chosen slider values became the constants (see learnings 2026-09-28).
- 2026-09-28 — Chat follow = spring scroll + client-paced reveal + "↓ Latest" pill, unpin on gesture —
  rejected instant snap (jumps) and smooth scrollTo (stutters).
- 2026-09-28 — Mic shows only when the server has Whisper on (HARNESS_STT) — rejected deleting STT
  (may return) and hide-only (Whisper loaded for nothing).
- 2026-09-28 — Text pacing lives in each CLIENT, not a server smoothStream — server delay would drag
  through detach/replay. Cost: ~30 lines per client.
- 2026-09-28 — Tool groups (load_tools + call_tool, in-conversation) revisit search_tools for local
  prefill cost, not discovery; call_tool over native names (0/6 vs 6/6); profiles stay closed (see learnings 2026-09-28).
- 2026-09-28 — Main model = local Qwen via the fork's Anthropic-shaped /v1/messages as a base_url'd
  AnthropicProvider, not a new class; side calls off the lane. *Amended:* utilities → Apple FM (see learnings 2026-09-28).
- 2026-09-06 — Mac mini direction: Swift = thin client only (no harness rewrite), voice = STT only,
  STT server-side, inference server by benchmark, ONE resident Qwen + per-run effort (see learnings 2026-09-06).
- 2026-08-11 — search_tools + delegate RETIRED for disuse; with them went the soft-vs-hard profile
  split (search_tools was activate()'s only caller) — one closed profile concept (see learnings 2026-08-11).
- 2026-08-04 — Social cross-posting RETIRED from the harness: a standalone tool already
  does it; porting it re-added injection machinery for an identity transform (see learnings 2026-08-04).
- 2026-07-23 — Secret taint stays NAME-pattern based (innocuous-named sensitive files don't taint):
  broadening would strip egress on every CSV read; the destination gate blocks the send anyway (see learnings 2026-07-23).
- 2026-07-23 — Extraction: confidence replaced by source + horizon (strict); extractor sees recent
  memory; supersedes is TRACE-ONLY — Tom rejected auto-forget (see learnings 2026-07-23).
- 2026-07-18 — Memory categories expanded to nine (all new ones recall-only) over raising the
  always-on cap — the tier was polluted by an undefined enum (see learnings 2026-07-18).
- 2026-07-17 — Cron runs send no completion push (noise); watcher, notify-tool and approval pushes
  stay; a job that must alert calls notify. Removal, not a toggle (see learnings 2026-07-17).
- 2026-07-17 — Lane B v3: envelope-only (no per-action mode), identity refs in ClientConfigStore,
  child on the main tier, budget counts page ACTIONS, approved boundaries audit "approved" (see learnings 2026-07-17).
- 2026-07-14 — Open-loops sweep ROLLED BACK: background extraction into tables lost to the model
  reading Gmail live; closure detection is where it died (see learnings 2026-07-14).
- 2026-07-14 — Calendar outward = SEPARATE OUTWARD tools (attendees, respond) over attendee params
  on create/update; delete is DESTRUCTIVE with a notify flag (see learnings 2026-07-14).
- 2026-07-14 — Approval context = server-side live resolution at review time (gateway/preview.py),
  never model-supplied labels (injectable) (see learnings 2026-07-14).
- 2026-07-12 — Approval pushes suppressed SERVER-side when a client is visibly in-app, not in the
  service worker (iOS penalizes silent pushes); no safety-net re-push (see learnings 2026-07-12).
- 2026-07-07 — Scheduled jobs: AUTONOMOUS honors the GLOBAL allowlist; rows are self-contained
  (playbooks = templates); schedule_* always-ask, never DESTRUCTIVE. *Superseded in part:* 2026-08-11 (see learnings 2026-07-07).
- 2026-07-03 — Web search = Brave in-process tool + keyless web_fetch over Anthropic's server tool
  (bypasses policy/audit, provider complexity, ~$10/1k) (see learnings 2026-07-03).
- 2026-06-28 — Irreversible (OUTWARD/destructive) approvals use a confirm modal, never a press-and-
  hold bar — a background poll re-rendered the bar and detached its cancel path (see learnings 2026-06-28).
- 2026-06-28 — memory_hygiene is deliberately TWO-PHASE (propose, Tom replies, then apply) — the
  split IS the review gate; don't fold it back into one message (see learnings 2026-06-28).
- 2026-06-19 — Google scopes broadened to full per-service (gmail.modify ceiling): the policy engine,
  not the scope, is the boundary; ends the per-tool re-auth treadmill (see learnings 2026-06-19).
- 2026-06-19 — In-app vendor OAuth (/api/oauth/{vendor}/start|callback, Web-app client) over
  SSH copy/paste; no token-holding aggregators (see learnings 2026-06-19).
- 2026-06-16 — Allowlist eligibility = MUTATING_LOCAL only, so OUTWARD sends can never auto-fire;
  inviting is separate OUTWARD from own-calendar events.
- 2026-06-16 — calendar_event_create idempotency = client-side id hashed from (summary,start,end) —
  self-contained, crash-retry 409s instead of double-booking.
- 2026-06-16 — Interactive chat stays on the full catalog (no write profile) — no cache benefit for
  the maintenance (see learnings 2026-06-16).
- 2026-06-12 — Gmail triage failure raises mail as ACTIONABLE (fail-visible) over dropping it —
  extra runs are bounded; silently lost urgent mail isn't (see learnings 2026-06-12).
- 2026-06-12 — ms365 connector PAUSED by Tom: keep enabled=false, don't "finish" it unprompted
  (see learnings 2026-06-12).
- 2026-06-12 — delegate sub-runs link via trigger "delegate:<run_id>" over a parent_run_id migration
  (migrations auto-apply to the live db) (see learnings 2026-06-12).
- 2026-06-12 — Compaction is in-memory only; the messages table stays full history — rewriting it loses audit and
  breaks resume. *Superseded in part 2026-10-22:* compaction is persisted; the append-only messages rule stands.
