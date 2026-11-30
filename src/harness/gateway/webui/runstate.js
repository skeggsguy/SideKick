/* runstate.js — ONE owner of the chat-run lifecycle (BK-019, design
   scratch/plans/bk-019-design.md §2/§3; T01–T27 as revised by §10; BK-027's
   T28/T29). app.js (chat SSE) and events.js (/api/events) route run events
   through these transitions and dispatch the effects on their own fx maps.

   THE FIELDS (declared in state.js, armed directly by fixtures — that is the
   test seam) are written ONLY here: liveTurns, resync, liveSeq, liveDone,
   bgLive, observed. multi-chat-stop made the run state PER STREAM: up to the
   server's cap of chats stream at once, so ui.liveTurns holds one turn
   object per chat stream (each stream's ctx in app.js holds ITS turn, and the
   chat-SSE transitions take it as an argument) and ui.resync is a map keyed
   by session (two dropped streams recover independently). The PHASE is
   DERIVED, never stored (runclaims.js derivePhase; resync.js's phaseNow(id)
   adds the transient "resyncing"). No transition may branch on a phase — a
   phase gate is a second source of truth. latched(turn) is a FACET
   (STREAMING⊥screen) that gates a stream's PAINTS, never lifecycle;
   terminality that persists lives per-RUN in ui.liveDone.

   THE SCREEN OWNS THE COMPOSER AND THE ROW: the composer reads Stop iff a run
   claims the on-screen session (runclaims.js composerMode), and a transition
   restates it — ["composer", composerMode()] — exactly when it changes a claim
   on the screen's session; screen changes restate it through observe.js's
   screenEnter. A run that is not on screen never touches the status row.

   The derived predicates live in runclaims.js (split at this file's cap); the
   VERDICT half (T27 resyncVerdict + askers T17/T20/T21) lives in resync.js
   and the screen-facing ENTRY half (T30/T31/T33, screenEnter) in observe.js —
   both import this module, never the reverse (DAG). observe()'s arm and
   observeEnd()'s clear stay HERE: the entry moved, the ONE writer did not.

   Pure by construction: imports state.js and runclaims.js ONLY. Renderers are
   reached through EFFECTS the caller dispatches with applyEffects(effects, fx)
   on its own fx map; replay.js's arithmetic and the /live fetch are INJECTED
   per call as a `deps` bag (D6/D7 — the DOM-free jsunit tier drives it).
   An effect is [name, ...args]; names come from the design's fx dictionary.
   A transition whose guard fails returns null and writes NOTHING; one that
   fires returns its effect array (possibly empty) and performs its writes.

   Not controller-owned (design §5.2/T23–T25): run toast + working indicator
   (T24 run_start rules), EventSource connect/disconnect, sessions.js
   navigation (T23 — screen identity), visibilityHidden's socket close, and
   the tlog plumbing — the load-bearing names ("catchingUp",
   "run_done:refetch", D8) stay the ROUTER's call at the T16/T17 sites. */
import { ui } from "./state.js";
import {
  composerMode, isLive, latched, pendingFor, screenClaimed, stopTarget, turnFor,
} from "./runclaims.js";

// The one composer restate: the SCREEN's mode, read after the writes.
function composer() {
  return ["composer", composerMode()];
}

// "Screen match" per the design's §3 header: events-stream frames name their
// session; chat-SSE frames carry no session_id (the stream IS the session), so
// their test is the stream's own latch.
function screenMatch(ev, turn) {
  return ev.session_id != null ? ev.session_id === ui.sessionId : !latched(turn);
}

// Retire ONE stream's turn (every terminal/failure clears its own — D5: a
// leaked STREAMING witness cannot outlive a run that never started).
function dropTurn(turn) {
  ui.liveTurns = ui.liveTurns.filter((t) => t !== turn);
}

// A failed/never-started turn's tail: the row + composer are the SCREEN's,
// so they hand back only when the retired turn was the screen's.
function dropOwn(turn) {
  const mine = turn.session === ui.sessionId;
  dropTurn(turn);
  return mine ? [["statusStop"], composer()] : [];
}

// ── slot storage (D6: this module owns the MAPS — keys, entries, the terminal
//    stamp; each slot's run identity + dedupe math stay replay.js's) ────────

export function slotFor(id) {
  return (ui.liveSeq[id] = ui.liveSeq[id] || { runId: null, water: 0, painted: [] });
}

export function dropSlot(id) {
  delete ui.liveSeq[id];
}

// The identity rule's terminal stamp (replay.js's markRunDone delegates here):
// run_done names the run that ended; displacement proves an older one ended.
// Late events of a stamped run never touch the slot.
export function noteRunTerminal(id, runId) {
  if (runId == null) return;
  ui.liveDone[id] = runId;
}

// ── effect dispatch (pure over the injected fx map; a missing binding is
//    wiring drift and must be loud, never a silent no-op) ──────────────────

export function applyEffects(effects, fx) {
  for (const [name, ...args] of effects || []) {
    const fn = fx ? fx[name] : null;
    if (typeof fn !== "function") throw new Error("runstate: no fx binding for effect '" + name + "'");
    fn(...args);
  }
}

// ── T01–T11: the healthy stream ───────────────────────────────────────────

// T01 openTurn + submit (mode=send; the router has checked attachments): the
// stream's OWN turn, armed with the screen's session and handed to the
// router's ctx — every later chat-SSE transition of that stream takes it.
export function openTurn() {
  const turn = { session: ui.sessionId };
  ui.liveTurns = [...ui.liveTurns, turn];
  return turn;
}

// `model` feeds the status lane. The turn claims the screen, so the
// composer's restate reads stop.
export function submit(text, atts, model) {
  return [composer(), ["statusLane", model], ["statusStart"], ["paintUser", text, atts]];
}

// T02 `session` frame (chat): the frame names the RUN's session — the turn
// write is UNCONDITIONAL (§10.2: gated on screen ownership, a switch between
// submit and the frame arms T15 with no session, killing Stop/recovery).
// ui.sessionId/picker are screen identity — only while THIS turn owns it.
// ctx.started (per-stream confirmation) is the caller's, NOT the turn's (§10.1).
export function sessionAnnounce(ev, turn) {
  const owns = turn.session === ui.sessionId; // BEFORE the write
  turn.session = ev.session_id;
  // Not owning: the user may already be ON the named chat (picked it before
  // the frame) — the turn just started claiming it, so restate.
  if (!owns) return ev.session_id === ui.sessionId ? [composer()] : [];
  ui.sessionId = ev.session_id;
  return [["pickerOpenNew", ev.session_id]];
}

// T03 screenLeave (the router calls it before every chat event, as today's
// divergence check): the stream's for-good latch arms once. The row belongs
// to whatever session is on screen now — stopped only when no run claims
// that screen (else this stream would kill another run's row, e.g. the T34
// join of the chat just opened, or a second stream's own).
export function screenLeave(turn) {
  if (!isLive(turn) || latched(turn) || ui.sessionId === turn.session) return null;
  turn.detached = true;
  return screenClaimed(ui.sessionId) ? [] : [["statusStop"]];
}

// T35 reopenResume (BK-024; screenEnter's hook): back on a latched stream's
// session — un-latch it. The render is buffering, so the next events flush
// onto the replay; those dropped while latched are in the /messages join.
export function reopenResume(id) {
  if (id == null) return null;
  for (const t of ui.liveTurns) if (latched(t) && t.session === id) t.detached = false;
  return null;
}

// T04 Stop click: no UI change — the terminal event drives; stopTarget()
// names the SCREEN's run, never an off-screen one (multi-chat-stop).
export function stopRequest() {
  const id = stopTarget();
  return id == null ? null : [["netStop", id]];
}

// The shared paint tail (T05/T06): status row + transcript, approvals poll on
// tool_call. Status-only frames (model_wait, compaction_start, notices) ride
// this tail too (§10.11) — a content-only reading would silently stop the pill.
function paintTail(ev) {
  const effects = [["statusEvent", ev]];
  if (ev.type === "tool_call") effects.push(["pollApprovalsSoon"]);
  effects.push(["paint", ev]);
  return effects;
}

// T05 the chat-SSE tail of ONE stream. A latched stream paints nothing and
// marks nothing: its session's DOM is gone; reopening re-renders and
// un-latches (T35). The approvals poll still runs: an off-screen run's
// tool_call refreshes the card. Mid-replay the paint is BUFFERED: the flush
// marks it (marked now, it skips it).
export function paintChat(ev, turn, deps) {
  if (latched(turn)) return ev.type === "tool_call" ? [["pollApprovalsSoon"]] : null;
  if (deps.alreadyPainted(turn.session, ev)) return null;
  if (!deps.isReplaying()) deps.markPainted(turn.session, ev);
  return paintTail(ev);
}

// T06 the same set rerouted to /api/events — only for the session on screen.
// BK-034: a seq-stamped (chat-run) event other than `done` also proves a live
// run on screen — the third page that opened the chat before the run began.
export function paintRerouted(ev, deps) {
  if (ev.session_id !== ui.sessionId || deps.alreadyPainted(ev.session_id, ev)) return null;
  if (!deps.isReplaying()) deps.markPainted(ev.session_id, ev); // T05's mid-replay rule
  const arm = ev.seq != null && ev.type !== "done" ? observe(ev.session_id, ev.run_id ?? null, true) : [];
  return [...paintTail(ev), ...arm];
}

// T07 `title` (either transport; works POST-terminal — the per-run liveDone
// guard lives in replay's slot refusal, and this relabel never touches a slot).
// `runSession` is the RUN's session (chat: the stream's turn.session; events:
// ev.session_id) — never ui.sessionId, or a post-switch title relabels the
// wrong option (§10.6).
export function titleSeen(ev, runSession) {
  return ev.title ? [["pickerRelabel", runSession, ev.title]] : [];
}

// T08 `turn_complete`: answer landed; naming may still run. A latched
// stream's frame is screen-mismatched by definition — its statusStop would
// stop the VISIBLE session's row; the screen-match guard refuses it.
export function turnComplete(ev, turn) {
  if (!screenMatch(ev, turn)) return null;
  return [["statusStop"], ["closeSegments"]];
}

// T09 `done` (chat). Terminality persists in liveDone (D2), not here: the
// stream's turn retires. Transcript effects + the row only while the stream
// paints (on screen; a latched stream's row was stopped at T03); the
// composer restates when the retired turn claimed the screen — a turn
// elsewhere never touches this screen's button (multi-chat-stop: the old
// `lone` hold, which kept Stop for ANY live run, is what let chat B's Stop
// reach chat A).
export function runFinish(ev, turn) {
  const paints = !latched(turn); // read BEFORE the clear
  const mine = turn.session === ui.sessionId;
  dropTurn(turn);
  const effects = [];
  if (ev.title) effects.push(["pickerReload"]);
  if (paints) effects.push(["closeSegments"], ["finalizeBubble"], ["statusStop"]);
  if (mine) effects.push(composer());
  return effects;
}

// T10/T11's shared clear: the run's turn retires — chat: the stream's own;
// events: whichever turn this page holds on ev's session (BK-036 (e): an
// events frame ends ITS session's turn only). The composer restates iff a
// claim on the SCREEN actually ended.
function endTurn(ev, turn) {
  const observed = ev.session_id != null && observeEnd(ev.session_id, ev.run_id) !== null;
  const t = ev.session_id == null ? turn : turnFor(ev.session_id);
  const dropped = isLive(t);
  if (dropped) dropTurn(t);
  const id = ev.session_id ?? t?.session;
  return (observed || dropped) && id === ui.sessionId ? [composer()] : [];
}

// T10 `stopped` (chat: the stream's latch / events: screen match).
export function runStopped(ev, turn) {
  const paints = screenMatch(ev, turn);
  if (ev.session_id != null && !paints) return null;
  const end = endTurn(ev, turn);
  if (!paints) return end;
  return [["statusStop"], ...end, ["closeSegments"], ["finalizeBubble"], ["systemMsg", "Stopped"]];
}

// T11 `error` (chat: the stream's latch / events: screen match).
export function runError(ev, turn) {
  const paints = screenMatch(ev, turn);
  if (ev.session_id != null && !paints) return null;
  const end = endTurn(ev, turn);
  if (!paints) return end;
  return [["statusStop"], ...end, ["errorMsg", ev.error]];
}

// ── T12–T16: failed sends, the drop, the reroute's first word ─────────────

// T12 !resp.ok (409 busy, the chat cap, etc.). D5: clear the armed-but-never-
// started turn. The detail passes through verbatim (the server's copy names
// the cap). The composer restates for the screen — Stop where a run still
// claims it (BK-057: the bg guard's 409 lands beside a live mark).
export function sendRejected(turn, detail) {
  return [["errorMsg", detail], ...dropOwn(turn)];
}

// T13 fetch throw BEFORE the server confirmed the run (§10.1: the per-stream
// `started` flag is the transport's — turn.session cannot stand in for it,
// T01 arms it at submit). turnStarted ⇒ the router takes T15 instead.
export function sendFailed(turn, message, turnStarted) {
  if (turnStarted) return null;
  return [["errorMsg", message], ...dropOwn(turn)]; // D5
}

// T14 reader closed with no terminal event. Guard over FIELDS (§10.5): every
// terminal retires its turn, so a live turn without its own resync IS the old
// dataset test, minus the DOM read. BK-036: once started, a clean end proves
// nothing (iOS/a proxy closes a suspended stream error-free while the run goes
// on): T15's state, /live decides. Never started: hand back.
export function streamEndSilent(turn, turnStarted) {
  if (!isLive(turn) || pendingFor(turn.session)) return null;
  if (turnStarted) return socketDied(turn.session, true);
  return dropOwn(turn);
}

// T15 transport death AFTER the run started: a recoverable state, not an
// error line — the resync arms for the STREAM's session (its turn.session
// once T02 ran), never the screen's; the turn is KEPT so its screen keeps
// Stop. The row warns only when that run is on screen. The /detach POST +
// the per-session watchdog arm are effects; the timer lives with its owner.
export function socketDied(streamSession, turnStarted) {
  if (!turnStarted) return null; // the router splits on the transport flag (§10.1)
  ui.resync[streamSession] = { id: streamSession, seen: false };
  const row = streamSession === ui.sessionId ? [["statusWarn", "Reconnecting · still working"]] : [];
  return [...row, ["netDetach", streamSession], ["armWatchdog", streamSession]];
}

// T16 the FIRST rerouted event for a pending run flips its `seen` ONCE — the
// status row's one-time "Catching up…" — and thereby retires its watchdog's
// premise (the timer reads seen). Screen match is a guard (§10.10: without it
// an off-screen reroute paints the visible session's row and retires another
// resync's premise early). The router keeps the tlog("catchingUp", …) call (D8).
export function catchingUp(ev) {
  const id = ev.session_id;
  if (id !== ui.sessionId || !pendingFor(id) || ui.resync[id].seen) return null;
  ui.resync[id].seen = true;
  return [["statusPhase", "Catching up…", { waiting: true }]];
}

// ── T18–T22: run_done, the ONE clear (T17/T20/T21 + T27 live in resync.js) ──

// T18 run_done on screen, recovery not pending (+ T29's heal). BK-038: a bg run's ONLY row stop.
export function runDoneWatched(ev) {
  const id = ev.session_id;
  if (pendingFor(id) || id !== ui.sessionId) return null;
  if (id) noteRunTerminal(id, ev.run_id);
  const heal = ui.bgLive[id]?.gap ? [["rerenderHeal", id]] : [];
  const wasBg = !!ui.bgLive[id]; // BK-057: the screen's Stop was the bg run's (T28/T31)
  delete ui.bgLive[id];
  const end = observeEnd(id, ev.run_id); // BK-034: the observed run finished
  const row = turnFor(id) ? [] : [["statusStop"]];
  // BK-057: the mark's Stop has no observed entry, so observeEnd alone would
  // strand the button on Stop at the run's ONLY terminal — restate here.
  const hand = wasBg && !end ? [composer()] : [];
  return [...row, ["closeSegments"], ["finalizeBubble"], ...heal, ["pickerReload"], ...(end || []), ...hand];
}

// T19 run_done for any other run: the stamp + picker freshness only.
export function runDoneOther(ev) {
  if (pendingFor(ev.session_id) || ev.session_id === ui.sessionId) return null;
  if (ev.session_id) noteRunTerminal(ev.session_id, ev.run_id);
  delete ui.bgLive[ev.session_id]; // T29
  return [["pickerReload"]];
}

// T28 background run_start (toast/auto-open stay T24's; T29 = the T17–T19
// clear). BK-057: on screen the mark is a Stop claim — the arming rides this
// transition and must RETURN the effect (the composer is effect-driven).
export function bgRunStart(ev) {
  if (ev.session_id == null) return null;
  ui.bgLive[ev.session_id] = { gap: false };
  return ev.session_id === ui.sessionId ? [composer()] : [];
}

// The bgLive writes resync.js's T17/T20 make — HERE, so this module stays the
// one writer of the field: T29's clear, and T20's "hidden ⇒ every mark has a hole".
export function bgLiveClear(id) { delete ui.bgLive[id]; }
export function bgLiveGapAll() { for (const sid in ui.bgLive) ui.bgLive[sid].gap = true; }

// T22 the ONE owner of the clear, SCOPED to its run (D4): this session's
// resync, turn and observation — never another's. Row + composer are the
// SCREEN's: touched only when the cleared session is on screen, and the row
// only when nothing (a bg mark — BK-057) still claims it.
export function abandonRun(id) {
  delete ui.resync[id];
  const t = turnFor(id);
  if (id != null && t) dropTurn(t);
  if (ui.observed && ui.observed.id === id) ui.observed = null; // BK-034
  if (id == null || id !== ui.sessionId || screenClaimed(id)) return [];
  return [["statusStop"], composer()];
}

// ── The observed run's internals (BK-034; entries T30/T31/T33 in observe.js
//    since BK-057's cap split — the writes stayed) ───────────────────────────
// ui.observed is a third claim: armed by observe() (from T31's join or a
// rerouted T06 event), cleared by observeEnd() at the run's terminal
// (T10/T11/T18/T22) or when the screen leaves (T30). It always names the
// session on screen, which is the only session a page observes.

// Arm. Own runs never observe — their claim is the turn's/resync's — and a
// run already stamped over (run_done passed it) is not live. `quiet`: a
// rerouted event re-arming the SAME session adopts the run's id with no
// effects (setSendMode per delta would re-measure the composer per token);
// a join (once per render) always restates Stop and the watch.
export function observe(id, runId, quiet) {
  if (id == null || turnFor(id) || pendingFor(id)) return [];
  if (runId != null && ui.liveDone[id] === runId) return [];
  const had = ui.observed?.id === id;
  ui.observed = { id, runId: runId ?? (had ? ui.observed.runId : null) };
  return had && quiet ? [] : [composer(), ["observeWatch"]];
}

// The shared clear: only the observed run's own terminal (a frame naming an
// EARLIER run of the session — serial runs — must not disarm a newer one).
// Null = nothing cleared; otherwise the screen's restate when it was on screen.
export function observeEnd(id, runId) {
  const o = ui.observed;
  if (!o || o.id !== id || (runId != null && o.runId != null && runId !== o.runId)) return null;
  ui.observed = null;
  return id === ui.sessionId ? [composer()] : [];
}
