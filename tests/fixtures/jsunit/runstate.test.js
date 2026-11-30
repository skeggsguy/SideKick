/* runstate.js's transition table (T01–T22, T27) — plan bk-019-run-lifecycle
   Step 3. One owner, one table: each check names its transition (T-id) and the
   recovery path it covers, keyed to the design's §4 coverage map —
     P1 PWA suspend/detach ....... T15 (socket), T16 (reroute's first word),
                                   T20→T27 gap-fill, T06 (paint meanwhile)
     P2 watchdog ................. T21 → T27 verdicts, no timer state inside
     P3 run_done heal ............ T17 (knownTerminal — /live is NEVER asked),
                                   T18, T19
     P4 cold-open resume ......... T20 guards, T27 stale/heal/cold-join
     P5 Stop ..................... T04 + the T09/T10 outcomes
     P6 error .................... T11, T12, T13, T14
     P7 session switch ........... T03 latch, T05 suppression, T09/T10/T11
                                   clears while latched, T02 §10.2, T15, T17
     + post-terminal late title .. T07 (per-run liveDone guard, not a phase)
     + run-identity cold-join .... T27 mismatch / terminal / provisional
     + BK-057 bg Stop ........... T28's mark as Stop's fourth source: the
                                  screen hold (T09–T14/T22 withhold Send
                                  beside it), bgRunStart's on-screen arm,
                                  the run_done hand-back
     + BK-057 cross-target ..... two live runs, ONE button (step 4): the run
                                 ON SCREEN is the run stopped
     + multi-chat-stop ......... several own streams at once, one turn each
                                 (ui.liveTurns) and one resync each (the
                                 ui.resync map): the composer and Stop are
                                 the SCREEN's — a quiet screen reads Send and
                                 stops nothing (the off-screen T04 chain is
                                 gone); each stream's terminal hands back only
                                 its own screen; two resyncs recover alone
   plus the tier-contract pair pinning the runner's run-state reset.

   deps: replay.js's REAL arithmetic is injected (the same functions events.js
   will pass in Step 4); fetchLive/isReplaying are scripted fakes. Effects are
   asserted as data; the fx spy doubles as the dispatch smoke. rAF-free,
   DOM-free — which is the whole point of the module's shape (design §2.6). */

import { ui } from "./state.js";
import {
  openTurn, submit, sessionAnnounce, screenLeave, reopenResume, stopRequest, paintChat, paintRerouted,
  titleSeen, turnComplete, runFinish, runStopped, runError, sendRejected,
  sendFailed, streamEndSilent, socketDied, catchingUp,
  runDoneWatched, runDoneOther, abandonRun, bgRunStart, bgLiveClear,
  observeEnd, // BK-057 step 4: the cross-target roll-off (observed terminal → own run)
  slotFor, dropSlot, noteRunTerminal, applyEffects,
} from "./runstate.js";
// multi-chat-stop: the derived predicates moved to runclaims.js at runstate's
// cap (the resync/observe precedent — imported from where they live).
import {
  derivePhase, screenOwns, latched, pendingFor, stopTarget, screenRunLive, composerMode, turnFor,
} from "./runclaims.js";
import { screenEnter } from "./observe.js"; // multi-chat-stop: every screen change's composer restate
// BK-034: the verdict half (T17/T20/T21 → T27 + phaseNow) moved verbatim to
// resync.js at runstate's line cap — the same table, one more file.
import { phaseNow, runDoneHeal, visibleResume, watchdogTick, resyncVerdict } from "./resync.js";
import {
  alreadyPainted, markPainted, joinReason, raiseWatermark, storedWatermark,
  isProvisionalSlot, isTerminalRun, flushBuffered,
} from "./replay.js";
import { test, check, eq, slotOf } from "./runner.js";

const S = "unit-run";
const R1 = "run-aaaa";
const R2 = "run-bbbb";
const R9 = "run-cccc";

const delta = (seq, runId = R1, extra) =>
  ({ type: "delta", text: "w", seq, run_id: runId, ...(extra || {}) });

// The design §2.6 fx map (the 23 tokens Step 4 built, + BK-034's observeWatch). The spy records calls
// as [name, ...args]; every assertion on effects goes through eq/check — this
// helper reports nothing, so the tier's anti-vacuity control (replay.test.js,
// covering check AND eq) stays sufficient for this suite.
const FX_NAMES = ["statusStart", "statusPhase", "statusWarn", "statusStop",
  "statusEvent", "statusLane", "composer", "paint", "paintUser", "closeSegments",
  "finalizeBubble", "errorMsg", "systemMsg", "rerenderHeal", "rerenderCold",
  "gapFill", "pickerReload", "pickerRelabel", "pickerOpenNew", "netStop",
  "netDetach", "armWatchdog", "pollApprovalsSoon",
  "observeWatch", // BK-034: arm the observe watch (events.js owns the timer)
  "statusJoin"]; // BK-041 T34: open the row at a joined run's phase + start
function fxSpy() {
  const calls = [];
  const fx = {};
  for (const n of FX_NAMES) fx[n] = (...args) => calls.push([n, ...args]);
  return { fx, calls };
}

// The deps bag: replay.js's real arithmetic + scripted transport.
const realReplay = { alreadyPainted, markPainted, joinReason, raiseWatermark,
  storedWatermark, isProvisionalSlot };
const depsWith = (over) => ({ isReplaying: () => false, ...realReplay, ...over });
const fetcher = (res) => {
  const calls = [];
  return { calls, fetchLive: async (id, since) => { calls.push([id, since]); return res; } };
};
const neverAsk = async () => { throw new Error("T27 must not ask /live here"); };
const composerOf = (effects) => (effects || []).filter((e) => e[0] === "composer").map((e) => e[1]);

// The multi-chat seam (state.js: ui.liveTurns / the ui.resync map). A turn is
// the per-stream object the chat-SSE transitions take; fixtures arm it
// directly and hand it on, exactly as app.js's ctx.turn does.
const turnOn = (session, detached) => {
  const t = detached ? { session, detached: true } : { session };
  ui.liveTurns.push(t);
  return t;
};
const resyncOn = (id, seen = false) => { ui.resync[id] = { id, seen }; };
const noResync = () => Object.keys(ui.resync).length === 0;
// The single-slot fixtures' "recovery moved to X" shape: X's entry ALONE.
const resyncOnly = (id, seen = false) => { ui.resync = { [id]: { id, seen } }; };

// ── tier contract ──────────────────────────────────────────────────────────

test("tier: state.js DECLARES every ui field the lifecycle reads (BK-019's declaration rule)", () => {
  for (const k of ["sessionId", "expecting", "resync", "liveTurns", "liveSeq", "liveDone", "bgLive"])
    check("declaration: ui." + k + " is a declared key on the shared object",
      Object.prototype.hasOwnProperty.call(ui, k));
  check("declaration: liveSeq/liveDone/bgLive start as objects, not lazy-undefined (replay's `|| {}` init dies in Step 4)",
    typeof ui.liveSeq === "object" && typeof ui.liveDone === "object" && typeof ui.bgLive === "object");
  check("declaration (multi-chat-stop): liveTurns starts as an EMPTY ARRAY and resync as an EMPTY MAP (several streams, several recoveries)",
    Array.isArray(ui.liveTurns) && ui.liveTurns.length === 0
    && ui.resync !== null && typeof ui.resync === "object" && Object.keys(ui.resync).length === 0);
});

// The reset pair: THIS test arms, the NEXT asserts the runner cleared. If the
// arms fail, this test reds; if the reset regresses, the next test reds — one
// of the pair is always watching. (runstate transitions read/write these three
// fields; without the reset, one test's stream would leak into the next.)
// Transitions MUTATE the liveTurn they are handed (the D3 latch rides on it):
// build a fresh object per test — a reused, latched one reds like a product bug.
test("tier: THIS test arms resync/liveTurns/expecting — the next test must find them reset", () => {
  resyncOn(S);
  turnOn(S);
  ui.expecting = true;
  ui.bgLive[S] = { gap: true };
  check("tier: the arming landed (if this reads false, the shared-state seam broke)",
    ui.resync[S]?.id === S && ui.liveTurns[0]?.session === S && ui.expecting === true && ui.bgLive[S]?.gap === true);
});

test("tier: the runner re-arms the run-state fields between tests (the seam IS the reset)", () => {
  check("tier: resync/liveTurns/expecting/sessionId back to initial (the previous test armed them)",
    noResync() && ui.liveTurns.length === 0 && ui.expecting === false && ui.sessionId === null);
  eq("tier: the maps are fresh (the previous tests' slots/stamps/background marks are gone)",
    [Object.keys(ui.liveSeq).length, Object.keys(ui.liveDone).length, Object.keys(ui.bgLive).length], [0, 0, 0]);
});

// ── phase: DERIVED, never stored; no transition reads it ───────────────────

test("phase: derived from the fields alone — idle / streaming / detached", () => {
  eq("phase: no fields ⇒ idle", derivePhase(null, null), "idle");
  eq("phase: liveTurn ⇒ streaming", derivePhase(null, { session: S }), "streaming");
  eq("phase: resync ⇒ detached", derivePhase({ id: S, seen: false }, null), "detached");
  eq("phase: resync WINS over liveTurn (T15 keeps the turn while recovery arms — the screen reads detached)",
    derivePhase({ id: S, seen: false }, { session: S }), "detached");
  ui.sessionId = S;
  turnOn(S);
  eq("phase: phaseNow projects the fields", phaseNow(S), "streaming");
  ui.liveTurns = [];
  const t = turnOn(S, true);
  eq("phase: latched is a FACET — the phase still reads streaming (it gates paints, not lifecycle)",
    phaseNow(S), "streaming");
  check("predicates: latched(turn) and screenOwns() read the live fields", latched(t) === true && screenOwns() === true);
  eq("phase (multi-chat-stop): per SESSION — another chat's phase is its own", phaseNow("other"), "idle");
  ui.sessionId = "other";
  check("predicates: pendingFor(null) is false even with no resync (a name-less event must never 'match' the slot)",
    pendingFor(null) === false);
});

test("phase: 'resyncing' names an in-flight verdict and nothing else (transient, never a guard)", async () => {
  let release;
  const gate = new Promise((r) => { release = r; });
  ui.sessionId = S;
  markPainted(S, delta(3)); // primed slot: this screen is the cold-open subject
  const p = resyncVerdict(S, false, depsWith({ fetchLive: async () => { await gate; return { active: false }; } }));
  eq("phase: while the /live fetch is in flight, phaseNow reads resyncing", phaseNow(S), "resyncing");
  eq("phase: a different id is not resyncing", phaseNow("elsewhere"), "idle");
  release();
  const r = await p;
  eq("verdict: the post-fetch branch ran to its terminal verdict", r.verdict, "terminal");
  eq("phase: settles back to the derived phase once the fetch lands", phaseNow(S), "idle");
});

// ── P5/P7 healthy stream: T01–T11 ──────────────────────────────────────────

test("submit (T01, P5): arms the turn with the screen's session and hands the composer to Stop", () => {
  ui.sessionId = "chat-1";
  const r = fxSpy();
  const t = openTurn();
  applyEffects(submit("hello", [{ id: "a1" }], "sonnet"), r.fx);
  eq("submit: the stream's turn armed with the screen's session", ui.liveTurns, [{ session: "chat-1" }]);
  check("submit: openTurn RETURNS the registered turn (the router's ctx.turn)", ui.liveTurns[0] === t);
  eq("submit: composer→stop, lane, statusStart, paintUser — in order", r.calls,
    [["composer", "stop"], ["statusLane", "sonnet"], ["statusStart"], ["paintUser", "hello", [{ id: "a1" }]]]);
  eq("stopTarget: the turn is the Stop target now", stopTarget(), "chat-1");
  ui.sessionId = null;
  const t2 = openTurn();
  submit("hi", [], undefined);
  check("submit: a new chat arms with session null (the session frame names it — T02)", t2.session === null);
  eq("submit (multi-chat-stop): the first stream's turn is untouched — two turns live", ui.liveTurns.map((x) => x.session), ["chat-1", null]);
});

test("session frame (T02, P7 §10.2): the turn write is UNCONDITIONAL; the screen follows only while it owns", () => {
  const t = turnOn(null); // new chat, just submitted
  const r = fxSpy();
  applyEffects(sessionAnnounce({ type: "session", session_id: "chat-9" }, t), r.fx);
  eq("session frame: turn.session takes the frame's id", ui.liveTurns, [{ session: "chat-9" }]);
  eq("session frame: ui.sessionId follows while the screen owns", ui.sessionId, "chat-9");
  eq("session frame: pickerOpenNew is the only effect", r.calls, [["pickerOpenNew", "chat-9"]]);

  ui.liveTurns = [];
  const t2 = turnOn(null);
  ui.sessionId = "elsewhere"; // user switched between submit and the frame
  const r2 = fxSpy();
  applyEffects(sessionAnnounce({ type: "session", session_id: "chat-9" }, t2), r2.fx);
  eq("session frame (off-screen): turn.session STILL updated — a screen-gated write would arm T15 with no session and kill the turn's Stop/recovery", ui.liveTurns, [{ session: "chat-9" }]);
  eq("session frame (off-screen): ui.sessionId NOT dragged to the run's session", ui.sessionId, "elsewhere");
  eq("session frame (off-screen): no picker op for a stream that lost the screen", r2.calls, []);
  // multi-chat-stop: the user picked the chat the frame names BEFORE the
  // frame arrived — the turn starts claiming the screen; restate it.
  ui.liveTurns = [];
  const t3 = turnOn(null);
  ui.sessionId = "chat-10";
  eq("session frame naming the chat already on screen: Stop restated, no picker op",
    sessionAnnounce({ type: "session", session_id: "chat-10" }, t3), [["composer", "stop"]]);
  // multi-chat-stop: ownership is PER TURN — chat A's stream announcing while
  // chat B's new-chat stream owns the null screen must not drag the screen.
  ui.liveTurns = [];
  ui.sessionId = null;
  const a = turnOn("A", true), b = turnOn(null);
  eq("session frame (two streams): A's frame moves nothing", sessionAnnounce({ type: "session", session_id: "A" }, a), []);
  eq("... B's frame moves the screen it owns", sessionAnnounce({ type: "session", session_id: "B" }, b), [["pickerOpenNew", "B"]]);
  eq("... each turn carries its own session", [a.session, b.session, ui.sessionId], ["A", "B", "B"]);
});

test("session switch (T03, P7): the first off-screen chat event latches the stream once, for good", () => {
  const t = turnOn("A");
  ui.sessionId = "B";
  const r = fxSpy();
  applyEffects(screenLeave(t), r.fx);
  eq("switch: the latch rides the turn (D3 — dies with the turn, not a submit closure)", ui.liveTurns, [{ session: "A", detached: true }]);
  eq("switch: the row stops once — the visible session owns it now", r.calls, [["statusStop"]]);
  check("switch: a later event does not re-fire (one-way latch, today's ctx semantics)", screenLeave(t) === null);
  eq("switch: ... and no second statusStop", r.calls.length, 1);
  ui.liveTurns = [];
  check("switch: a retired turn ⇒ nothing to latch", screenLeave(t) === null && screenLeave(undefined) === null);
});

test("session switch (T03, multi-chat-stop): a stream leaving never stops a row another run owns on the new screen", () => {
  const a = turnOn("A");
  turnOn("B"); // this page's second stream, on screen with its row running
  ui.sessionId = "B";
  eq("switch onto B's own stream: A latches, B's row is left alone", screenLeave(a), []);
  check("... the latch still armed", latched(a) === true);
  for (const [name, arm] of [
    ["an observed run", () => { ui.observed = { id: "C", runId: "r" }; }],
    ["a dropped stream's resync", () => { resyncOn("C"); }],
    ["a bg run's mark", () => { ui.bgLive.C = { gap: false }; }],
  ]) {
    ui.liveTurns = []; ui.observed = null; ui.resync = {}; ui.bgLive = {};
    const t = turnOn("A");
    ui.sessionId = "C";
    arm();
    eq("switch onto " + name + " (its T34 row joined at render): no statusStop", screenLeave(t), []);
  }
});

test("paint (T05, P7): the screen's stream marks and paints; a latched one does neither", () => {
  const deps = depsWith({});
  const t = turnOn(S);
  ui.sessionId = S;
  const r = fxSpy();
  applyEffects(paintChat({ type: "delta", text: "x" }, t, deps), r.fx);
  eq("paint: statusEvent then paint (status-only frames ride the SAME tail — §10.11)", r.calls,
    [["statusEvent", { type: "delta", text: "x" }], ["paint", { type: "delta", text: "x" }]]);
  const r2 = fxSpy();
  applyEffects(paintChat({ type: "tool_call", name: "web_search" }, t, deps), r2.fx);
  eq("paint: a tool_call polls approvals between row and paint", r2.calls.map((c) => c[0]),
    ["statusEvent", "pollApprovalsSoon", "paint"]);
  check("paint: a seq'd event is marked for the dedupe",
    paintChat(delta(4), t, deps) !== null && alreadyPainted(S, delta(4)) === true);
  check("paint: an already-painted seq is refused (the reroute race)", paintChat(delta(4), t, deps) === null);
  t.detached = true;
  ui.sessionId = "elsewhere"; // the latch: the screen left the stream's session
  check("paint: latched paints nothing", paintChat(delta(9), t, deps) === null);
  check("paint: ... and marks nothing (its DOM is gone; reopening re-renders and re-primes the slot)",
    alreadyPainted(S, delta(9)) === false);
  const tc = { type: "tool_call", name: "web_search", seq: 12 };
  const r3 = fxSpy();
  applyEffects(paintChat(tc, t, deps), r3.fx);
  eq("paint: a LATCHED tool_call still polls approvals (today's sink polls outside its detached return — the off-screen run's card must still appear)", r3.calls, [["pollApprovalsSoon"]]);
  check("paint: ... while still marking nothing", alreadyPainted(S, tc) === false);
  // BK-024: back on its session, a latched stream still paints nothing until
  // the reopen's render un-latches it (T35) — the join owns what came before.
  ui.sessionId = S;
  check("paint: latched + back on its session, pre-render → still nothing", paintChat(delta(10), t, deps) === null);
  // multi-chat-stop: the latch is PER STREAM — a second stream on screen paints
  // while the first stays latched.
  const S2 = "unit-run-two";
  ui.sessionId = S2;
  const t2 = turnOn(S2);
  check("paint (two streams): the on-screen stream paints beside a latched one",
    paintChat(delta(1, R2), t2, deps) !== null && paintChat(delta(11), t, deps) === null);
});

test("paint (T05/T06, BK-024): mid-replay the paint is buffered, so the FLUSH marks it", () => {
  const deps = depsWith({ isReplaying: () => true });
  const t = turnOn(S);
  ui.sessionId = S;
  eq("replaying: the event still paints (into the buffer)", paintChat(delta(30), t, deps).map((c) => c[0]),
    ["statusEvent", "paint"]);
  check("replaying: ... unmarked — a mark now would make flushBuffered skip the very event it buffered",
    alreadyPainted(S, delta(30)) === false);
  const rr = delta(31, R1, { session_id: S });
  check("replaying: a rerouted paint defers its mark the same way",
    paintRerouted(rr, deps) !== null && alreadyPainted(S, rr) === false);
  const seen = [];
  eq("replaying: the flush paints both and marks them", flushBuffered(S, [delta(30), rr], (ev) => seen.push(ev.seq)), 2);
  check("replaying: ... now marked", seen.join() === "30,31" && alreadyPainted(S, delta(30)) && alreadyPainted(S, rr));
});

test("reopen (T35, BK-024): the render for the latched stream's own session un-latches it", () => {
  const t = turnOn(S, true);
  ui.sessionId = "elsewhere";
  check("reopen: another session's render leaves the latch", reopenResume("elsewhere") === null && latched(t) === true);
  check("reopen: a greeting render (id null) leaves it", reopenResume(null) === null && latched(t) === true);
  ui.sessionId = S; // the screen moved back (every caller writes it before the render)
  reopenResume(S);
  check("reopen: its own session's render un-latches", latched(t) === false);
  eq("reopen: ... and keeps the turn (Stop targets it — it is on screen)", [ui.liveTurns[0].session, stopTarget()], [S, S]);
  ui.sessionId = "elsewhere";
  eq("reopen: a later switch re-latches (T03)", screenLeave(t), [["statusStop"]]);
  ui.liveTurns = [];
  check("reopen: no turn ⇒ nothing", reopenResume(S) === null && ui.liveTurns.length === 0);
  // multi-chat-stop: only the reopened session's stream un-latches.
  const a = turnOn("A", true), b = turnOn("B", true);
  reopenResume("A");
  eq("reopen (two streams): A un-latched, B still latched", [latched(a), latched(b)], [false, true]);
});

test("paint (T06, P1): a rerouted event paints only its own session while it is on screen", () => {
  const deps = depsWith({});
  ui.sessionId = S;
  check("reroute: a screen-matched event paints", paintRerouted({ type: "delta", session_id: S }, deps) !== null);
  check("reroute: an off-screen event is refused", paintRerouted({ type: "delta", session_id: "elsewhere" }, deps) === null);
  const ev = delta(6, R1, { session_id: S });
  check("reroute: the paint marks the slot", paintRerouted(ev, deps) !== null && alreadyPainted(S, ev) === true);
  check("reroute: the duplicate is skipped (word-doubling class)", paintRerouted(ev, deps) === null);
});

test("late title (T07): a POST-terminal title relabels the RUN's option and touches nothing else", () => {
  markPainted(S, delta(2));
  noteRunTerminal(S, R1); // the run is OVER; a stopped detached run may still publish `title`
  ui.sessionId = "B";     // and the user has since switched screens
  const r = fxSpy();
  applyEffects(titleSeen({ type: "title", title: "Trip notes", session_id: S }, S), r.fx);
  eq("late title: pickerRelabel names the RUN's session, never the screen's (§10.6)", r.calls, [["pickerRelabel", S, "Trip notes"]]);
  eq("late title: no slot touch — the guard is per-run (liveDone), NOT a phase", [slotOf(S) && slotOf(S).painted, ui.liveDone[S]], [[[2, 2]], R1]);
  check("late title: liveTurns/resync untouched (terminality persists in liveDone, D2)", ui.liveTurns.length === 0 && noResync());
  eq("late title: a title-less frame claims the event with no effect", titleSeen({ type: "title", session_id: S }, S), []);
});

test("turn_complete (T08): the screen's own answer lands; a latched stream stops nothing", () => {
  const t = turnOn(S);
  ui.sessionId = S;
  const r = fxSpy();
  applyEffects(turnComplete({ type: "turn_complete" }, t), r.fx);
  eq("turn_complete: statusStop then closeSegments", r.calls, [["statusStop"], ["closeSegments"]]);
  check("turn_complete: no state write — naming may still run (this is not terminal)", ui.liveTurns[0]?.session === S);
  t.detached = true;
  ui.sessionId = "B";
  check("turn_complete: a latched stream is refused (today's detached statusStop would stop the VISIBLE session's row)", turnComplete({ type: "turn_complete" }, t) === null);
  check("turn_complete: events frames must name the screen's session",
    turnComplete({ type: "turn_complete", session_id: "off" }) === null
    && turnComplete({ type: "turn_complete", session_id: "B" }) !== null);
});

test("done (T09, P7): terminal lands on idle; latched suppresses PAINTS, never the clear", () => {
  const t = turnOn(S);
  ui.sessionId = S;
  const r = fxSpy();
  applyEffects(runFinish({ type: "done", title: "T" }, t), r.fx);
  check("done: the turn retired — the fields land back at idle", ui.liveTurns.length === 0);
  // Today's `done` left the composer on stop and the post-loop stream-end tail
  // (dataset-mode check) fired statusStop+send right after. With T14 stated
  // over fields (a live turn — which this clear retires), that tail can never
  // fire post-done, so the row + composer hand-back rides HERE. This is THE
  // pinning test for that move: the hand-back must be here or `done` never frees Stop.
  eq("done: reload (title present), close + finalize, then the row + composer hand-back", r.calls,
    [["pickerReload"], ["closeSegments"], ["finalizeBubble"], ["statusStop"], ["composer", "send"]]);
  check("done: the hand-back follows the clear (T14 reads the turn — double-fire is structurally impossible)",
    streamEndSilent(t, false) === null);
  // multi-chat-stop (supersedes the latched hand-back): a latched stream's
  // screen is ANOTHER chat — its row and composer are that chat's. Handing
  // Send back there (the old behaviour) dropped a Stop the other chat's own
  // run still held.
  const t2 = turnOn(S, true);
  ui.sessionId = "B";
  const r2 = fxSpy();
  applyEffects(runFinish({ type: "done" }, t2), r2.fx);
  check("done: latched still clears (terminal events always retire their turn, matching today)", ui.liveTurns.length === 0);
  eq("done (multi-chat-stop): latched touches nothing on the screen it left — no row stop, no composer", r2.calls, []);
  const t3 = turnOn(S, true);
  const r3 = fxSpy();
  applyEffects(runFinish({ type: "done", title: "T" }, t3), r3.fx);
  eq("done: even latched, a finished title reloads the picker (bookkeeping, not paint)", r3.calls, [["pickerReload"]]);
  // A resync on ANOTHER session no longer withholds Send (the old D4 tail
  // guard): that run is off screen and its own chat keeps its Stop.
  ui.sessionId = S;
  const t4 = turnOn(S);
  resyncOn("A");
  const r4 = fxSpy();
  applyEffects(runFinish({ type: "done", title: "T" }, t4), r4.fx);
  check("done: the clear still lands while a resync is armed elsewhere", ui.liveTurns.length === 0 && ui.resync.A?.id === "A");
  eq("done (multi-chat-stop): ... and the hand-back is the SCREEN's — Send, A's resync is A's chat's", r4.calls,
    [["pickerReload"], ["closeSegments"], ["finalizeBubble"], ["statusStop"], ["composer", "send"]]);
  // ... but a claim on THIS screen still holds Stop (a bg run's mark, BK-057).
  const t5 = turnOn(S);
  ui.bgLive[S] = { gap: false };
  eq("done: a claim still on the screen keeps Stop", composerOf(runFinish({ type: "done" }, t5)), ["stop"]);
});

test("stopped/error (T10/T11, P5+P6): row + composer + transcript for the screen's stream; a latched one only clears", () => {
  let t = turnOn(S);
  ui.sessionId = S;
  const r = fxSpy();
  applyEffects(runStopped({ type: "stopped" }, t), r.fx);
  eq("stopped: statusStop, composer send, close, finalize, the Stopped line", r.calls,
    [["statusStop"], ["composer", "send"], ["closeSegments"], ["finalizeBubble"], ["systemMsg", "Stopped"]]);
  check("stopped: the turn retired", ui.liveTurns.length === 0);
  t = turnOn(S, true);
  ui.sessionId = "B";
  const r2 = fxSpy();
  applyEffects(runStopped({ type: "stopped" }, t), r2.fx);
  check("stopped: latched — the clear still runs (a finished run must not keep its Stop)", ui.liveTurns.length === 0);
  eq("stopped (multi-chat-stop): latched — nothing on B's screen (its row/composer are B's)", r2.calls, []);
  t = turnOn(S, true);
  const r3 = fxSpy();
  applyEffects(runError({ type: "error", error: "boom" }, t), r3.fx);
  eq("error (multi-chat-stop): latched — clear only", [r3.calls, ui.liveTurns.length], [[], 0]);
  t = turnOn(S);
  ui.sessionId = S;
  const r4 = fxSpy();
  applyEffects(runError({ type: "error", error: "boom" }, t), r4.fx);
  eq("error: on screen the error line lands", r4.calls, [["statusStop"], ["composer", "send"], ["errorMsg", "boom"]]);
  check("error: events frames naming another session are refused", runError({ type: "error", session_id: "off", error: "x" }) === null);
});

// ── P6: failed sends and the silent end ────────────────────────────────────

test("send failure (T12/T13, P6 D5): the armed-but-never-started turn is cleared, uniformly", () => {
  ui.sessionId = "chat-1";
  let t = turnOn("chat-1");
  const r = fxSpy();
  applyEffects(sendRejected(t, "session is busy"), r.fx);
  check("rejected: the turn retired (today's leak left phaseNow reading STREAMING with no stream)", ui.liveTurns.length === 0);
  eq("rejected: error line, row stop, composer send", r.calls, [["errorMsg", "session is busy"], ["statusStop"], ["composer", "send"]]);
  ui.sessionId = "chat-2";
  t = turnOn("chat-2");
  resyncOn("A");
  const r2 = fxSpy();
  applyEffects(sendRejected(t, "busy"), r2.fx);
  // multi-chat-stop (supersedes "STAYS on stop" + the T04 resync fallback):
  // A's recovery is A's chat's; this screen has nothing live.
  eq("rejected (multi-chat-stop): a recovery pending ELSEWHERE no longer holds this screen — Send", r2.calls[2], ["composer", "send"]);
  check("rejected: ... and Stop reaches nothing from here (open A's chat to stop A)", stopTarget() === null);
  ui.sessionId = "chat-3";
  t = turnOn("chat-3");
  const r3 = fxSpy();
  applyEffects(sendFailed(t, "request failed: net down", false), r3.fx);
  check("failed: the turn retired too (D5 uniform clear)", ui.liveTurns.length === 0);
  eq("failed: error line, row stop, composer send", r3.calls, [["errorMsg", "request failed: net down"], ["statusStop"], ["composer", "send"]]);
  t = turnOn("chat-4");
  check("failed: with the stream CONFIRMED the death is recovery, not failure (T15's case — the split is the transport's flag, §10.1)", sendFailed(t, "x", true) === null);
  eq("failed: ... refused means no clear and no effects", ui.liveTurns, [{ session: "chat-4" }]);
});

test("send failure (T12, multi-chat-stop): the chat cap's 409 shows verbatim; a failure off screen leaves the screen alone", () => {
  const CAP = "3 chats are already running — wait for one to finish or stop one.";
  ui.sessionId = "D";
  let t = turnOn("D");
  eq("cap: the server's copy is the error line, verbatim; this screen hands back", sendRejected(t, CAP),
    [["errorMsg", CAP], ["statusStop"], ["composer", "send"]]);
  t = turnOn("D");
  ui.sessionId = "E"; // the user moved on before the 409 landed
  turnOn("E");        // ... to a chat whose own stream is live
  eq("off screen: the line only — E's row and Stop are E's", sendRejected(t, CAP), [["errorMsg", CAP]]);
  eq("... E's turn untouched", ui.liveTurns, [{ session: "E" }]);
});

test("silent stream end (T14, P6): the guard is FIELD state, not a DOM read", () => {
  check("silent end: no live turn ⇒ nothing", streamEndSilent({ session: S }, false) === null);
  const t = turnOn(S);
  ui.sessionId = S;
  resyncOn(S);
  check("silent end: a resync pending ⇒ recovery owns the state (a turn ∧ no resync IS the old dataset-mode test)", streamEndSilent(t, false) === null);
  eq("silent end: ... nothing written", [ui.liveTurns[0]?.session, ui.resync[S]?.id], [S, S]);
  ui.resync = {};
  resyncOn("OTHER");
  const r = fxSpy();
  applyEffects(streamEndSilent(t, false), r.fx);
  // A never-STARTED stream (no `session` frame). BK-036: a started one's
  // silent end is T15's recoverable state — senderstop.test.js.
  check("silent end: a lone turn on a never-started stream ⇒ hand the composer back (another chat's resync is no guard)", ui.liveTurns.length === 0);
  eq("silent end: row + composer", r.calls, [["statusStop"], ["composer", "send"]]);
});

// ── P1: suspend → detach → reroute ─────────────────────────────────────────

test("socket died mid-run (T15, P1+P7): recovery arms with the STREAM's session; Stop stays with its chat", () => {
  turnOn("A", true);
  ui.sessionId = "B"; // the screen moved on
  const r = fxSpy();
  applyEffects(socketDied("A", true), r.fx);
  eq("detach: resync armed with the stream's session — never the screen's (a screen id would break pendingFor and Stop for the whole turn)", ui.resync, { A: { id: "A", seen: false } });
  eq("detach: the turn KEPT — Stop stays armed on its chat while the server run lives", ui.liveTurns, [{ session: "A", detached: true }]);
  // multi-chat-stop: B's row is B's — the warn rides only an on-screen drop.
  eq("detach (multi-chat-stop): off screen — the reroute POST + A's own watchdog, no row warn", r.calls, [["netDetach", "A"], ["armWatchdog", "A"]]);
  eq("detach (multi-chat-stop): B's Stop reaches nothing (A's is in A's chat)", stopTarget(), null);
  ui.sessionId = "A";
  eq("detach: ... and back on A, Stop targets the detached run", stopTarget(), "A");
  check("detach: a pre-confirmation death is T13's case, not a recovery (§10.1)", socketDied("A", false) === null);
  eq("detach: ... no new resync armed for a run that never started", ui.resync, { A: { id: "A", seen: false } });
  eq("detach: on screen the row warns", socketDied("A", true),
    [["statusWarn", "Reconnecting · still working"], ["netDetach", "A"], ["armWatchdog", "A"]]);
});

test("reroute's first word (T16, P1 §10.10): seen flips ONCE, for the pending run ON its screen", () => {
  resyncOnly(S, false);
  ui.sessionId = S;
  const r = fxSpy();
  applyEffects(catchingUp({ type: "delta", session_id: S }), r.fx);
  check("catching: the ONE flip (it also retires the watchdog's premise — its timer reads seen)", ui.resync[S].seen === true);
  eq("catching: the row reframes once", r.calls, [["statusPhase", "Catching up…", { waiting: true }]]);
  check("catching: a second event does not re-fire", catchingUp({ type: "delta", session_id: S }) === null);
  eq("catching: ... no second effect", r.calls.length, 1);
  resyncOnly(S, false);
  ui.sessionId = "B";
  check("catching: an OFF-SCREEN reroute is refused before the flip", catchingUp({ type: "delta", session_id: S }) === null);
  check("catching: ... seen stays false (no 'Catching up…' in the visible session's row, no early watchdog-premise retirement a target)", ui.resync[S].seen === false);
  resyncOnly("OTHER", false);
  check("catching: needs a resync pending for THAT session", catchingUp({ type: "delta", session_id: S }) === null);
  ui.resync = {};
  check("catching: nothing armed ⇒ nothing to flip", catchingUp({ type: "delta", session_id: S }) === null);
});

test("resume (T20→T27 gap-fill, P1): the ring tail paints into the EXISTING DOM, watermarked from the response's own seq", async () => {
  resyncOnly(S, true);
  ui.sessionId = S;
  markPainted(S, delta(3)); // the slot vouches for R1, water 3
  const f = fetcher({ active: true, seq: 9, events: [delta(4), delta(5)] });
  const r = fxSpy();
  const res = await visibleResume(depsWith(f));
  eq("resume: verdict live", res.verdict, "live");
  eq("resume: the /live ask carries OUR stored watermark (two-sinces rule: never a fresh 0)", f.calls, [[S, 3]]);
  eq("resume: one gapFill effect carrying the batch (no client gap flag, no seq arithmetic)", res.effects, [["gapFill", S, [delta(4), delta(5)]]]);
  eq("resume: the watermark rode the response's seq", storedWatermark(S), 9);
  check("resume: the resync is NOT cleared — the run is still live", !noResync());
  applyEffects(res.effects, r.fx); // dispatch smoke
  ui.sessionId = "B";
  const f2 = fetcher({ active: true, seq: 12, events: [] });
  const res2 = await resyncVerdict(S, false, depsWith(f2));
  eq("resume: off-screen returns live with NO paint effect", res2.effects, []);
  eq("resume: ... the watermark still advanced (it is state, not paint)", storedWatermark(S), 12);
  ui.sessionId = S;
  const f3 = fetcher({ active: true, seq: 20, events: [] });
  const res3 = await resyncVerdict(S, false, depsWith({ ...f3, isReplaying: () => true }));
  eq("resume: mid-replay suppresses the paint effect (the gap-fill race guard)", res3.effects, []);
  check("resume: the isReplaying guard did not change the verdict", res3.verdict, "live");
});

test("verdict tree (T27, P1+P4): offline / missing / stale are side-effect-free", async () => {
  resyncOnly(S, false);
  let res = await resyncVerdict(S, false, depsWith({ fetchLive: async () => null }));
  eq("offline: fetch null ⇒ the caller asks again", res.verdict, "offline");
  eq("offline: zero effects", res.effects, []);
  res = await resyncVerdict(S, false, depsWith({ fetchLive: async () => ({ missing: true }) }));
  eq("missing: the 404 sentinel — the watchdog STOPs probing (a store render there is the lossy path: no live join)", res.verdict, "missing");
  eq("missing: zero effects", res.effects, []);
  resyncOnly("OTHER", false); // recovery moved to another run
  res = await resyncVerdict(S, false, depsWith({ fetchLive: async () => ({ active: true, seq: 1, events: [] }) }));
  eq("stale: neither the pending run nor the cold-open subject ⇒ recovery moved on", res.verdict, "stale");
  eq("stale: zero effects", res.effects, []);
  check("verdict tree: the resync slot survived untouched (refused branches write NOTHING)",
    ui.resync.OTHER?.id === "OTHER" && ui.liveTurns.length === 0 && Object.keys(ui.liveDone).length === 0);
});

test("T27 (P1+P2): the branch is `active` ITSELF — an inactive answer that carries a seq is still terminal, never live", async () => {
  // /live's `active` is the ONLY liveness predicate (resync.js §3.1 header).
  // Every older inactive fake OMITS seq, so swapping the branch key —
  // `res.seq != null` for `res.active === true` — survived the whole tier.
  // A run that ENDED still answers {active:false, seq:N}: the seq survives
  // the run in the response shape; the heal must not read it as liveness.
  ui.sessionId = S;
  markPainted(S, delta(3)); // a primed slot: a real resume subject either way
  resyncOnly(S, false);
  let res = await resyncVerdict(S, false,
    depsWith({ fetchLive: async () => ({ active: false, seq: 9, events: [] }) }));
  eq("T27: inactive WITH a seq ⇒ terminal — the heal ran, not the live branch", res.verdict, "terminal");
  eq("T27: ... the full heal rides (scoped clear + row + composer + the persisted refetch)", res.effects,
    [["statusStop"], ["composer", "send"], ["rerenderHeal", S]]);
  check("T27: ... and the resync is cleared (the run is OVER — a seq above my water changes nothing)",
    noResync());
  resyncOnly(S, false);
  res = await resyncVerdict(S, false,
    depsWith({ fetchLive: async () => ({ active: true, seq: 9, events: [delta(4)] }) }));
  eq("T27: the converse — ACTIVE with a seq is live; seq presence never forces the heal either", res.verdict, "live");
  eq("T27: ... the gap fill rides (the batch the slot vouches for)", res.effects,
    [["gapFill", S, [delta(4)]]]);
});

// ── P2: the watchdog ───────────────────────────────────────────────────────

test("watchdog (T21, P2 §10.4): a tick RETURNS the verdict and holds NO timer state", async () => {
  check("watchdog: nothing pending ⇒ no tick, no /live ask", (await watchdogTick(S, depsWith({ fetchLive: neverAsk }))) === null);
  resyncOnly(S, true);
  check("watchdog: events flowed (seen) ⇒ premise retired ⇒ no tick", (await watchdogTick(S, depsWith({ fetchLive: neverAsk }))) === null);
  ui.sessionId = S;
  markPainted(S, delta(2));
  resyncOnly(S, false);
  let res = await watchdogTick(S, depsWith({ fetchLive: async () => ({ active: true, seq: 6, events: [delta(3)] }) }));
  eq("watchdog: a live run ⇒ 'live' + the gapFill effect (the retry POST stays the timer OWNER's)", res.verdict, "live");
  eq("watchdog: effects ride along for the caller", res.effects.map((e) => e[0]), ["gapFill"]);
  resyncOnly(S, false);
  res = await watchdogTick(S, depsWith({ fetchLive: async () => ({ active: false }) }));
  eq("watchdog: the server says over ⇒ 'terminal' (the owner clears its timer on this)", res.verdict, "terminal");
  check("watchdog: the terminal tick ran the heal — the resync is gone", noResync());
  resyncOnly(S, false);
  res = await watchdogTick(S, depsWith({ fetchLive: async () => ({ missing: true }) }));
  eq("watchdog: 'missing' is the stop-probing signal", res.verdict, "missing");
  resyncOnly(S, false);
  res = await watchdogTick(S, depsWith({ fetchLive: async () => null }));
  eq("watchdog: 'offline' means the next tick retries", res.verdict, "offline");
});

// ── P3: run_done ───────────────────────────────────────────────────────────

test("run_done heal (T17, P3): the event IS the verdict — /live is NEVER asked (run_done can't be served by it)", async () => {
  resyncOnly(S, false);
  ui.sessionId = S;
  const asked = [];
  const deps = depsWith({ fetchLive: async (id, since) => { asked.push([id, since]); return { active: true, seq: 99, events: [] }; } });
  const r = fxSpy();
  applyEffects(await runDoneHeal({ type: "run_done", session_id: S, run_id: R1 }, deps), r.fx);
  eq("heal: ZERO /live asks — knownTerminal skips the fetch entirely", asked, []);
  eq("heal: the terminal stamp landed", ui.liveDone[S], R1);
  check("heal: the resync is cleared", noResync());
  eq("heal: row + composer, then the persisted refetch, picker reload LAST", r.calls,
    [["statusStop"], ["composer", "send"], ["rerenderHeal", S], ["pickerReload"]]);
});

test("heal off-screen (T17, P7): the state heals and the stamp lands, NOTHING renders", async () => {
  resyncOnly(S, false);
  ui.sessionId = "B";
  const effects = await runDoneHeal({ type: "run_done", session_id: S, run_id: R1 }, depsWith({}));
  eq("heal: no rerenderHeal for a session that is not on screen", effects.filter((e) => e[0] === "rerenderHeal"), []);
  check("heal: still cleared, still stamped", noResync() && ui.liveDone[S] === R1);
  eq("heal: the picker still reloads (the run's auto-name may have landed)", effects[effects.length - 1], ["pickerReload"]);
});

test("run_done bookkeeping (T18/T19, P3): watched closes the screen; other runs only stamp + reload", () => {
  ui.sessionId = S;
  const r = fxSpy();
  applyEffects(runDoneWatched({ type: "run_done", session_id: S, run_id: R1 }), r.fx);
  eq("watched: row stop, close, finalize, reload", r.calls, [["statusStop"], ["closeSegments"], ["finalizeBubble"], ["pickerReload"]]);
  eq("watched: stamped terminal", ui.liveDone[S], R1);
  resyncOnly(S, true);
  check("watched: refused while a resync is pending for that run (that is T17)", runDoneWatched({ type: "run_done", session_id: S, run_id: R1 }) === null);
  ui.resync = {};
  check("watched: refused off-screen", runDoneWatched({ type: "run_done", session_id: "off", run_id: R2 }) === null);
  const r2 = fxSpy();
  ui.sessionId = "B";
  applyEffects(runDoneOther({ type: "run_done", session_id: S, run_id: R9 }), r2.fx);
  eq("other: picker freshness only", r2.calls, [["pickerReload"]]);
  eq("other: still stamped — late events of THAT run must never touch a newer slot", ui.liveDone[S], R9);
  const r3 = fxSpy();
  applyEffects(runDoneOther({ type: "run_done" }), r3.fx);
  eq("other: a name-less run_done still reloads the picker", r3.calls, [["pickerReload"]]);
  check("other: ... and stamps NOTHING (no id to stamp — the map stays clean)",
    !Object.prototype.hasOwnProperty.call(ui.liveDone, "undefined") && !Object.prototype.hasOwnProperty.call(ui.liveDone, "null"));
});

// ── P4: cold-open resume and the run-identity cold-join ────────────────────

test("cold-open (T20, P4): a primed screen asks, a settled screen does not", async () => {
  ui.sessionId = S;
  check("cold-open: no resync, no watermark, no slot ⇒ nothing to ask", (await visibleResume(depsWith({ fetchLive: neverAsk }))) === null);
  markPainted(S, delta(2)); // renderSession primed the slot during boot
  const f = fetcher({ active: false });
  const res = await visibleResume(depsWith(f));
  eq("cold-open: a stored watermark is enough to ask", res.verdict, "terminal");
  eq("cold-open: asked with the stored watermark", f.calls, [[S, 2]]);
  eq("cold-open heal with NOTHING armed still returns the composer (a turn the server forgot)", res.effects,
    [["statusStop"], ["composer", "send"], ["rerenderHeal", S]]);
  ui.liveSeq = {};
  slotFor(S); // an empty-tail join left a PROVISIONAL slot: runId null, no watermark
  const f2 = fetcher({ active: true, seq: 4, events: [delta(3, R2)] });
  const res2 = await visibleResume(depsWith(f2));
  eq("cold-open: a provisional slot asks too (no watermark, but a live run to ask about)", res2.verdict, "live");
  eq("cold-join: a batch MEETING a provisional slot cold-joins (identity rule)", res2.effects, [["rerenderCold", S, false]]);
});

test("cold-join (T27, P4 identity): a batch the slot cannot vouch for repairs via the ONE fetch — never a gap fill", async () => {
  markPainted(S, delta(3)); // the slot vouches for R1
  ui.sessionId = S;
  resyncOnly(S, true);
  const f = fetcher({ active: true, seq: 2, events: [delta(1, R2), delta(2, R2)] }); // ANOTHER run's head
  const r = fxSpy();
  const res = await resyncVerdict(S, false, depsWith(f));
  applyEffects(res.effects, r.fx);
  eq("cold-join: verdict 'live' — the join IS the catch-up", res.verdict, "live");
  eq("cold-join: displacement proves the OLD run ended — stamped terminal", ui.liveDone[S], R1);
  check("cold-join: the armed resync is abandoned (its heal IS this join)", noResync());
  eq("cold-join: the scoped clear's row+composer, then the cold render (discard flag OFF for a mismatch)", r.calls,
    [["statusStop"], ["composer", "send"], ["rerenderCold", S, false]]);
  resyncOnly(S, true);
  const f2 = fetcher({ active: true, seq: 5, events: [delta(4)] }); // batch names the TERMINAL R1
  const res2 = await resyncVerdict(S, false, depsWith(f2));
  eq("cold-join: a terminal batch renders WITH the discard flag (recovering=terminal)", res2.effects[res2.effects.length - 1], ["rerenderCold", S, true]);
  eq("cold-join: ... verdict still 'live' for the watchdog", res2.verdict, "live");
  resyncOnly(S, true);
  const f3 = fetcher({ active: true, seq: 6, events: [delta(5, R2)] });
  const res3 = await resyncVerdict(S, false, depsWith({ ...f3, isReplaying: () => true }));
  eq("cold-join: mid-replay suppresses the render", res3.effects.filter((e) => e[0] === "rerenderCold").length, 0);
  eq("cold-join: ... the displacement stamp still lands", ui.liveDone[S], R1);
  check("cold-join: no gapFill was ever offered (the identity rule never fills blind)", isProvisionalSlot(S) === false && storedWatermark(S) === 3);
});

test("cold-join (T27, P4 identity): an EMPTY batch below my watermark cold-joins THROUGH the entry point — the seq argument is load-bearing", async () => {
  // replay.test.js pins joinReason(S, [], 3) === "mismatch" called DIRECTLY;
  // nothing drove it through resyncVerdict with an empty batch. `events: []`
  // names no run, so the ONLY identity witness the entry point can hand
  // joinReason is the third argument — dropping it (deps.joinReason(id,
  // res.events)) reads a SHORT new run (whole head below my number) as
  // "caught up": invisible until run_done.
  ui.sessionId = S;
  for (const n of [1, 2, 3, 4, 5]) markPainted(S, delta(n)); // water 5, slot vouches R1
  const f = fetcher({ active: true, seq: 3, events: [] }); // EMPTY batch, seq below water
  const res = await resyncVerdict(S, false, depsWith(f));
  eq("cold-join empty batch: the ask carried the stored watermark (the batch's numbers restart below it)", f.calls, [[S, 5]]);
  eq("cold-join empty batch: verdict live via the COLD JOIN, never a blind gap fill", res.verdict, "live");
  eq("cold-join empty batch: ... the ONE render effect, discard flag OFF (mismatch, not a terminal batch)", res.effects,
    [["rerenderCold", S, false]]);
  eq("cold-join empty batch: ... and the displacement still stamps the slot's run terminal (the empty batch IS an identity witness)", ui.liveDone[S], R1);
});

test("cold-join (T27, P4 identity): an off-screen cold join repairs the STATE and renders NOTHING — the screen half of the guard", async () => {
  // resync.js pushes rerenderCold under `ui.sessionId === id &&
  // !deps.isReplaying()`. Every case above cold-joins with the screen ON the
  // run, so deleting the screen clause survived the tier. Off screen the
  // repair is still owed to the STATE (stamp + abandon the resync), but the
  // render — a store refetch + swap of a hidden screen — steals nothing.
  markPainted(S, delta(3)); // the slot vouches for R1
  ui.sessionId = "B"; // a different chat owns the screen
  ui.liveTurns = [{ session: "B" }]; // B owns row + Stop: S's clear stays SCOPED
  resyncOnly(S, true); // S's detached run (T15 shape), off screen
  const f = fetcher({ active: true, seq: 2, events: [delta(1, R2), delta(2, R2)] });
  const res = await resyncVerdict(S, false, depsWith(f));
  eq("cold-join off-screen: verdict live — the repair is owed", res.verdict, "live");
  check("cold-join off-screen: S's resync is abandoned (its heal IS the join)", noResync());
  eq("cold-join off-screen: B's turn SURVIVES the scoped clear", ui.liveTurns, [{ session: "B" }]);
  eq("cold-join off-screen: the displacement stamp still lands", ui.liveDone[S], R1);
  eq("cold-join off-screen: ZERO effects — no rerenderCold for a screen the user is not on", res.effects, []);
  // The A/B half: same state, screen back on the run — the render appears.
  ui.sessionId = S;
  resyncOnly(S, true);
  const res2 = await resyncVerdict(S, false, depsWith(f));
  // multi-chat-stop: S's clear now restates S's row + composer (was withheld
  // while B's turn lived — the page-wide hold); B's turn is B's chat's.
  eq("cold-join on-screen (same batch): the render rides — the clause is the SCREEN, not the batch", res2.effects,
    [["statusStop"], ["composer", "send"], ["rerenderCold", S, false]]);
  eq("... B's turn still untouched", ui.liveTurns, [{ session: "B" }]);
});

// ── BK-027: background (cron/watcher) runs in flight across a hide ─────────
// The page closes /api/events while hidden, so a background run's run_done
// can land unseen. The mark (T28 at run_start, cleared in T17–T19) makes the
// screen's run a resume subject; the render is T27's ordinary verdict — /live
// knows no background run, so it answers inactive and the heal is the atomic
// store render (offline ⇒ nothing, a live CHAT run ⇒ gap-fill as ever).

const RUN_DONE = (sid, extra) => ({ type: "run_done", session_id: sid, text: "", ...(extra || {}) });

test("bg run_start (T28): marks the run's session in flight; a name-less run_start marks nothing", () => {
  eq("bg start: returns NO effects (toast + auto-open stay the router's, T24)", bgRunStart({ type: "run_start", session_id: S, title: "Job" }), []);
  eq("bg start: the session is marked, its paint whole so far", ui.bgLive[S], { gap: false });
  check("bg start: a run_start without a session is refused and writes nothing",
    bgRunStart({ type: "run_start" }) === null && Object.keys(ui.bgLive).length === 1);
});

test("bg resume (T20→T27, BK-027): the screen's background run that finished while hidden gets the atomic store render", async () => {
  ui.sessionId = S;
  bgRunStart({ type: "run_start", session_id: S });
  const f = fetcher({ active: false }); // /live knows no background run: inactive
  const res = await visibleResume(depsWith(f));
  check("bg resume: a marked screen IS a resume subject (it used to ask nothing and stay frozen)", res !== null);
  eq("bg resume: asked /live ONCE, with no watermark (a background run has no seq)", f.calls, [[S, null]]);
  eq("bg resume: the verdict is T27's persisted heal", res && res.verdict, "terminal");
  eq("bg resume: ... whose ONE render is the atomic rerenderHeal of THIS screen", res && res.effects.filter((e) => e[0].startsWith("rerender")), [["rerenderHeal", S]]);
  eq("bg resume: the mark STAYS until run_done (the run may still be going) and now carries the hole", ui.bgLive[S], { gap: true });
});

test("run_done on screen stops the status row (BK-038): a background run sends no turn_complete", () => {
  // The orchestrator's bg runs emit deltas/tools/thinking but never turn_complete
  // — run_done is their ONLY terminal, so T18 must stop the row T06 painted, or
  // the last phase ("Working…") hangs until a chat switch's statusStop.
  ui.sessionId = S;
  const r = fxSpy();
  applyEffects(runDoneWatched(RUN_DONE(S)), r.fx);
  check("bg run_done on screen: the row stops", r.calls.some((c) => c[0] === "statusStop"));
  ui.liveTurns = [{ session: S, detached: false }];
  const r2 = fxSpy();
  applyEffects(runDoneWatched(RUN_DONE(S)), r2.fx);
  check("own chat turn still streaming here: its own terminal stops the row, not run_done",
    !r2.calls.some((c) => c[0] === "statusStop"));
  ui.liveTurns = [];
});

test("bg still running at resume (BK-027): its run_done heals once more — the mid-run render lacks the in-flight head", async () => {
  ui.sessionId = S;
  bgRunStart({ type: "run_start", session_id: S });
  await visibleResume(depsWith(fetcher({ active: false })));
  const r = fxSpy();
  applyEffects(runDoneWatched(RUN_DONE(S)), r.fx);
  eq("bg heal: today's close/finalize, then the persisted heal, picker reload, then the composer hand-back (T17's order + BK-057)", r.calls,
    [["statusStop"], ["closeSegments"], ["finalizeBubble"], ["rerenderHeal", S], ["pickerReload"], ["composer", "send"]]);
  check("bg heal: run_done cleared the mark", !(S in ui.bgLive));
  bgRunStart({ type: "run_start", session_id: S }); // watched live start to finish, never hidden
  const r2 = fxSpy();
  applyEffects(runDoneWatched(RUN_DONE(S)), r2.fx);
  eq("bg heal: a run watched WHOLE costs no fetch — T18 plus BK-057's hand-back", r2.calls,
    [["statusStop"], ["closeSegments"], ["finalizeBubble"], ["pickerReload"], ["composer", "send"]]);
  check("bg heal: ... and its mark is cleared too", !(S in ui.bgLive));
});

test("bg off-screen (BK-027): the screen is another chat — nothing asked, nothing rendered; T19 still clears the mark", async () => {
  ui.sessionId = "B";
  bgRunStart({ type: "run_start", session_id: S });
  check("bg off-screen: a settled screen asks NOTHING (the mark is not the screen's)",
    (await visibleResume(depsWith({ fetchLive: neverAsk }))) === null);
  eq("bg off-screen: the hide still marked the run's hole (opened later mid-run, its run_done heals)", ui.bgLive[S], { gap: true });
  const r = fxSpy();
  applyEffects(runDoneWatched(RUN_DONE(S)) || runDoneOther(RUN_DONE(S)), r.fx);
  eq("bg off-screen: run_done is T19 — picker freshness only, no render", r.calls, [["pickerReload"]]);
  check("bg off-screen: ... and the mark is gone", !(S in ui.bgLive));
});

test("bg several (BK-027): marks are per session — resume renders only the screen's, a run_done clears only its own", async () => {
  const S2 = "unit-run-2";
  bgRunStart({ type: "run_start", session_id: S });
  bgRunStart({ type: "run_start", session_id: S2 });
  ui.sessionId = S2;
  const f = fetcher({ active: false });
  const res = await visibleResume(depsWith(f));
  eq("bg several: ONE ask, for the screen's run only", f.calls, [[S2, null]]);
  eq("bg several: ONE render, of the screen", res.effects.filter((e) => e[0].startsWith("rerender")), [["rerenderHeal", S2]]);
  check("bg several: both runs carry the hole", ui.bgLive[S].gap === true && ui.bgLive[S2].gap === true);
  runDoneOther(RUN_DONE(S));
  check("bg several: S's run_done cleared S alone", !(S in ui.bgLive) && ui.bgLive[S2]?.gap === true);
});

test("bg no double render (BK-027): a chat path already handling the screen gets ONE verdict, and a live chat run still gap-fills", async () => {
  ui.sessionId = S;
  resyncOnly(S, false);
  ui.bgLive[S] = { gap: false }; // a stale mark beside the chat's own recovery
  const f = fetcher({ active: false });
  const res = await visibleResume(depsWith(f));
  eq("bg dedupe: resync + mark on the same session ⇒ ONE /live ask", f.calls.length, 1);
  eq("bg dedupe: ⇒ ONE render", res.effects.filter((e) => e[0].startsWith("rerender")), [["rerenderHeal", S]]);
  ui.resync = {};
  markPainted(S, delta(3)); // a chat stream on this screen painted through seq 3
  const f2 = fetcher({ active: true, seq: 4, events: [delta(4)] });
  const res2 = await visibleResume(depsWith(f2));
  eq("bg dedupe: watermark + mark ⇒ ONE ask, at the CHAT's watermark", f2.calls, [[S, 3]]);
  // Still an EXACT list (a rerender here would fail it). BK-036 added the
  // tail: nothing holds Stop for this live chat run (no liveTurn/resync/
  // observed), so T33's backstop arms it — senderstop.test.js owns that rule.
  eq("bg dedupe: a live chat run on a marked screen gap-fills — the mark never buys a mid-call store render (2026-10-17)",
    res2.effects.map((e) => e[0]), ["gapFill", "composer", "observeWatch"]);
});

test("primed screen + another chat's resync (multi-chat-stop): BOTH get their verdict — the screen is not skipped", async () => {
  // One slot meant "a resync is armed ⇒ it IS the screen's or nothing"; with
  // several chats streaming, an off-screen resync must not starve the screen.
  resyncOn("Y");
  ui.sessionId = S;
  markPainted(S, delta(3)); // a primed screen (watermark 3)
  const f = fetcher({ active: true, seq: 3, events: [] });
  await visibleResume(depsWith(f));
  eq("both asked, the resync first, then the screen at its watermark", f.calls, [["Y", null], [S, 3]]);
});

test("bg + another chat's resync (BK-027): BOTH subjects get their verdict, each exactly once", async () => {
  resyncOnly("Y", false); // a chat stream died off-screen
  ui.sessionId = S;
  bgRunStart({ type: "run_start", session_id: S });
  const f = fetcher({ active: false });
  const res = await visibleResume(depsWith(f));
  eq("bg + resync: the resync's run first, then the screen's background run", f.calls, [["Y", null], [S, null]]);
  eq("bg + resync: only the SCREEN renders (Y is off screen)", res.effects.filter((e) => e[0].startsWith("rerender")), [["rerenderHeal", S]]);
  check("bg + resync: Y's resync is healed (cleared)", noResync());
  eq("bg + resync: the verdict reported is the resync's (the first subject)", res.verdict, "terminal");
});

test("bg offline at resume (BK-027): no render (a failed /messages would blank the screen); the mark waits for the next resume", async () => {
  ui.sessionId = S;
  bgRunStart({ type: "run_start", session_id: S });
  const res = await visibleResume(depsWith(fetcher(null)));
  eq("bg offline: verdict offline", res.verdict, "offline");
  eq("bg offline: no effects at all", res.effects, []);
  check("bg offline: the mark survives", ui.bgLive[S]?.gap === true);
});

// ── BK-057: the screen's bg mark is Stop's fourth claim ───────────────────
// Step 2 taught POST /api/chat/{sid}/stop to answer 202 for a bg-owned
// session; this is the UI half: the composer READS Stop while the screen's
// session carries a T28 mark, and the run's own terminal frees it. The mark
// is a CLAIM like the other three (runclaims.js screenClaimed): it holds THIS
// screen's button only — multi-chat-stop retired the page-wide D4 hold, under
// which a turn ending in another chat had to tiptoe around it.

test("bg Stop (BK-057): a run_start ON the screen arms the composer; off screen it only marks", () => {
  ui.sessionId = S;
  eq("bg start on screen: composer→stop RETURNED (the composer is effect-driven — a stopTarget answer alone repaints nothing)",
    bgRunStart({ type: "run_start", session_id: S }), [["composer", "stop"]]);
  eq("... stopTarget names the marked screen", stopTarget(), S);
  eq("... Stop posts the session's /stop", stopRequest(), [["netStop", S]]);
  eq("bg start on ANOTHER session: marks, no composer effect", bgRunStart({ type: "run_start", session_id: "elsewhere" }), []);
  check("... a mark elsewhere buys no Stop (the SCREEN's mark only)", stopTarget() === S);
  ui.sessionId = null; // New chat
  check("... a null screen never matches a mark", stopTarget() === null && stopRequest() === null);
});

test("bg Stop (BK-057 + multi-chat-stop): a turn ending in ANOTHER chat never touches the marked screen's Stop", () => {
  // This page's own turn on another chat ends while the screen carries a bg
  // run's mark. Its terminals belong to that chat: nothing reaches this screen
  // (the old D4 hold reached the same answer by withholding a page-wide Send).
  const own = () => { ui.sessionId = S; ui.bgLive[S] = { gap: false }; return turnOn("elsewhere", true); };
  eq("T09 done: no effect here", runFinish({ type: "done" }, own()), []);
  eq("T10 own stopped (chat SSE, no session_id): none", runStopped({ type: "stopped" }, own()), []);
  eq("T11 own error: none", runError({ type: "error", error: "e" }, own()), []);
  eq("T13 send failed: the line only", sendFailed(own(), "m", false), [["errorMsg", "m"]]);
  eq("T14 silent end: none", streamEndSilent(own(), false), []);
  // multi-chat-stop: the T12 case changed — the old `["stop"]` was the hold
  // RE-STATING a button nobody had flipped; now the off-screen 409 says nothing.
  eq("T12 rejected off screen (multi-chat-stop): the line only", sendRejected(own(), "busy"), [["errorMsg", "busy"]]);
  check("own terminals: the marked screen is still the Stop target, every turn retired",
    stopTarget() === S && ui.liveTurns.length === 0);
  // The bg guard's 409 ON the screen (a send raced the mark): Stop for the mark.
  const t = turnOn(S);
  eq("T12 rejected ON the marked screen: composer stays stop (the bg guard's 409 lands beside a live mark)",
    composerOf(sendRejected(t, "busy")), ["stop"]);
});

test("bg Stop hold (BK-057): the ONE clear (T22) holds beside the screen's mark; the mark's own clear frees it", () => {
  ui.sessionId = S;
  ui.bgLive[S] = { gap: false };
  resyncOn(S, true);
  turnOn(S);
  eq("clear beside the screen's mark: row and composer HOLD (the mark still claims the screen, and this clear is neither its terminal nor T34's heal)",
    abandonRun(S), []);
  check("... the fields cleared anyway (the hold is about the hand-back)",
    noResync() && ui.liveTurns.length === 0 && ui.bgLive[S]?.gap === false);
  bgLiveClear(S); // what frees Stop is the run's OWN evidence (T17–T19, T34)
  eq("with the mark gone, a clear with nothing live hands back", abandonRun(S), [["statusStop"], ["composer", "send"]]);
  ui.bgLive[S] = { gap: false };
  turnOn(S);
  ui.sessionId = "B";
  // multi-chat-stop (was [statusStop, composer send]): a clear OFF screen is
  // that chat's business — B's row and button are B's.
  eq("a clear OFF screen touches nothing on the screen", abandonRun(S), []);
});

test("bg Stop (BK-057): run_done on the marked screen hands Send back — whatever runs elsewhere", () => {
  ui.sessionId = S;
  bgRunStart({ type: "run_start", session_id: S });
  const fx = runDoneWatched(RUN_DONE(S));
  eq("bg run_done: the composer hand-back rides the run's ONLY terminal (observeEnd alone would strand Stop)",
    composerOf(fx), ["send"]);
  check("... the mark is gone with the run", !(S in ui.bgLive));
  bgRunStart({ type: "run_start", session_id: S });
  turnOn("B"); // another chat streams
  // multi-chat-stop (was []: the page-wide D4 hold): B's run keeps B's Stop.
  eq("bg run_done with a live turn elsewhere: Send — this chat is idle", composerOf(runDoneWatched(RUN_DONE(S))), ["send"]);
  ui.liveTurns = [];
  bgRunStart({ type: "run_start", session_id: S });
  resyncOn("B"); // a detached run elsewhere
  eq("bg run_done with a detached run elsewhere: Send (was [] — the same hold)", composerOf(runDoneWatched(RUN_DONE(S))), ["send"]);
  check("... B's recovery untouched", ui.resync.B?.id === "B");
});

// ── Cross-target Stop: the SCREEN's run, and only it (BK-057 step 4,
//    narrowed by multi-chat-stop) ─────────────────────────────────────────
// Several runs overlap (the server's chat cap + MAX_CONCURRENT_RUNS). Stop is
// the SCREEN's: the run the press LOOKS AT is the run stopped, and a quiet
// screen stops nothing — every run is stoppable from its own chat. (BK-057's
// quiet-screen T04 chain, which named an off-screen own run, is gone: it is
// what made chat B's Stop reach chat A.) A bg mark + own chat run on the SAME
// session is structurally impossible (a bg run owns a fresh session;
// busy_reason bars chat writes into it) — every combination is cross-session.

const OWN = "own-turn";

test("cross-target (BK-057): a bg run on screen while the page's own turn is latched away — Stop names the run ON SCREEN", () => {
  ui.sessionId = S;
  ui.bgLive[S] = { gap: false };                       // the screen's bg run (T28)
  turnOn(OWN, true);                                   // own chat turn, latched away
  eq("... stopTarget names the SCREEN's bg run, not the off-screen own turn", stopTarget(), S);
  eq("... and the click posts the screen's run", stopRequest(), [["netStop", S]]);
  resyncOn(OWN); // the own stream died too (T15 shape)
  eq("... still the screen's run over the off-screen resync", stopTarget(), S);
});

test("cross-target (multi-chat-stop): the screen's OBSERVED run ends — the off-screen own turn does NOT inherit the button", () => {
  ui.sessionId = S;
  ui.observed = { id: S, runId: R1 };                  // BK-034's third claim, on screen
  turnOn(OWN, true);
  eq("screen's observed wins while its run lives", stopTarget(), S);
  eq("... the click posts the observed run", stopRequest(), [["netStop", S]]);
  eq("the observed run's terminal restates the SCREEN: Send", observeEnd(S, R1), [["composer", "send"]]);
  eq("... and Stop reaches nothing (was OWN: the quiet-screen chain)", [stopTarget(), stopRequest()], [null, null]);
  ui.sessionId = OWN;
  eq("... OWN's Stop is in OWN's chat", stopTarget(), OWN);
});

test("cross-target (BK-057): the reverse — own turn ON screen, bg run elsewhere — Stop names the own stream; the mark buys nothing off screen", () => {
  ui.sessionId = OWN;
  turnOn(OWN);                                         // this page's stream, on screen
  ui.bgLive[S] = { gap: false };                       // a bg run on ANOTHER session
  eq("the screen's own stream is the target", stopTarget(), OWN);
  eq("... the click posts it", stopRequest(), [["netStop", OWN]]);
  const r = fxSpy();
  applyEffects(runDoneOther(RUN_DONE(S)), r.fx);       // the bg run ends off screen (T19)
  check("the bg run_done cleared only its own mark", !(S in ui.bgLive));
  eq("... the own stream keeps its Stop target", stopTarget(), OWN);
});

test("cross-target: each terminal frees ITS screen only (T18/T09, both directions)", () => {
  // (a) the screen's bg run ends FIRST beside a live own turn elsewhere: this
  // screen goes to Send (multi-chat-stop; was [] + the chain onto OWN).
  ui.sessionId = S;
  bgRunStart({ type: "run_start", session_id: S });
  const own = turnOn(OWN, true);
  eq("bg run_done beside an own turn elsewhere: Send here", composerOf(runDoneWatched(RUN_DONE(S))), ["send"]);
  eq("... Stop here reaches nothing; the own turn lives on", [stopTarget(), ui.liveTurns.length], [null, 1]);
  // (b) the own turn ends FIRST beside a live mark: nothing touches the screen.
  ui.bgLive[S] = { gap: false };
  eq("own done beside the mark: no effect here", runFinish({ type: "done" }, own), []);
  eq("... Stop stays on the screen's bg run", stopTarget(), S);
});

test("quiet screen (multi-chat-stop): a screen with nothing live reads Send and stops nothing — whatever runs elsewhere", () => {
  // Supersedes BK-057's "the old T04 chain still names the off-screen own run".
  ui.sessionId = "quiet";
  turnOn(OWN, true);
  resyncOn(OWN);
  ui.bgLive[S] = { gap: false };
  ui.observed = null;
  eq("own turn + its resync + a mark, all elsewhere: Send", composerMode(), "send");
  eq("... and Stop has no target", [stopTarget(), stopRequest()], [null, null]);
  ui.liveTurns = [];
  eq("... the detached run alone: still nothing (was OWN via resync.id)", stopTarget(), null);
});

// ── multi-chat-stop: several own streams, each with its own screen ─────────
// The bug this plan fixes: with chat A streaming, chat B's composer still
// read Stop (the page-wide lone/hold rules), so B could not send, and B's
// Stop posted A's id. These drive the router's real sequence — app.js's
// submit (openTurn + submit), screen changes (observe.js screenEnter), the
// chat-SSE terminals with each stream's own turn.

test("multi-chat (a+b+c): A streams; open B — Send; send in B — a second turn; Stop on B posts B only", () => {
  ui.sessionId = "A";
  const a = openTurn();
  eq("A: submit arms Stop", composerOf(submit("q", [], undefined)), ["stop"]);
  ui.sessionId = "B"; // the picker switch (sessions.js writes the screen first)
  eq("(a) on B the composer reads Send (A's stream claims A only)", screenEnter("B"), [["composer", "send"]]);
  eq("... A's next frame latches A's stream and leaves B's row alone (nothing claims B)", screenLeave(a), [["statusStop"]]);
  const b = openTurn();
  eq("(b) the send in B arms B's own Stop", composerOf(submit("q2", [], undefined)), ["stop"]);
  eq("(b) ... two turns live, one per chat", ui.liveTurns.map((t) => t.session), ["A", "B"]);
  check("(b) ... each stream holds ITS turn", ui.liveTurns[0] === a && ui.liveTurns[1] === b && latched(a) && !latched(b));
  eq("(c) Stop on B posts B's id — never A's", stopRequest(), [["netStop", "B"]]);
});

test("multi-chat (d): B's done hands back only B; back on A, A still reads Stop and Stop posts A", () => {
  ui.sessionId = "A";
  const a = openTurn();
  submit("q", [], undefined);
  ui.sessionId = "B";
  screenEnter("B");
  screenLeave(a);
  const b = openTurn();
  submit("q2", [], undefined);
  eq("B's done: B's transcript + row + Send", runFinish({ type: "done" }, b),
    [["closeSegments"], ["finalizeBubble"], ["statusStop"], ["composer", "send"]]);
  eq("... A's turn untouched", ui.liveTurns, [{ session: "A", detached: true }]);
  ui.sessionId = "A";
  eq("(d) switching back to A restates Stop (T35 un-latched A's stream)", screenEnter("A"), [["composer", "stop"]]);
  check("... A paints again", latched(a) === false);
  eq("... Stop on A posts A", stopRequest(), [["netStop", "A"]]);
  ui.sessionId = "B";
  screenEnter("B");
  screenLeave(a); // A's next frame latches it (the router runs T03 before every event)
  eq("A's done while B is on screen: clear only — B's Send and row stand", runFinish({ type: "done" }, a), []);
  check("... and A's turn retired", ui.liveTurns.length === 0);
});

test("multi-chat: each terminal kind hands back only its own screen — exhaustively over two streams", () => {
  // Every (terminal, which-stream-ends, which-screen) combination: the ended
  // stream's chat goes to Send only when it is on screen; the other chat's
  // claim and the other chat's composer are untouched.
  const kinds = {
    done: (t) => runFinish({ type: "done" }, t),
    stopped: (t) => runStopped({ type: "stopped" }, t),
    error: (t) => runError({ type: "error", error: "x" }, t),
    rejected: (t) => sendRejected(t, "busy"),
    failed: (t) => sendFailed(t, "net", false),
    silent: (t) => streamEndSilent(t, false),
  };
  for (const [kind, end] of Object.entries(kinds)) {
    for (const ender of ["A", "B"]) {
      for (const screen of ["A", "B", "C"]) {
        ui.liveTurns = []; ui.resync = {};
        const ta = turnOn("A"), tb = turnOn("B");
        ui.sessionId = screen;
        for (const t of [ta, tb]) screenLeave(t); // the off-screen stream(s) latch, as the router does
        const fx = end(ender === "A" ? ta : tb);
        const tag = kind + " of " + ender + " on screen " + screen;
        const want = screen === ender ? ["send"] : [];
        eq(tag + ": the composer restates only its own screen", composerOf(fx), want);
        check(tag + ": the other stream's turn lives", turnFor(ender === "A" ? "B" : "A") !== null);
        check(tag + ": no row stop off its screen",
          screen === ender || !(fx || []).some((e) => e[0] === "statusStop"));
        eq(tag + ": the screen's mode is its own claim", composerMode(), screen === "C" || screen === ender ? "send" : "stop");
      }
    }
  }
});

test("multi-chat (e): two dropped streams recover INDEPENDENTLY — own resync, own watchdog, own heal", async () => {
  const ta = turnOn("A"), tb = turnOn("B");
  ui.sessionId = "B";
  screenLeave(ta);
  eq("A drops off screen: A's own watchdog, no warn on B's row", socketDied("A", true), [["netDetach", "A"], ["armWatchdog", "A"]]);
  eq("B drops on screen: B's warn + B's watchdog", socketDied("B", true),
    [["statusWarn", "Reconnecting · still working"], ["netDetach", "B"], ["armWatchdog", "B"]]);
  eq("two recoveries armed, neither overwrote the other", ui.resync, { A: { id: "A", seen: false }, B: { id: "B", seen: false } });
  check("both turns kept (Stop stays with each chat)", ui.liveTurns.length === 2 && composerMode() === "stop");
  // A's watchdog: the server says A is over → A heals alone.
  const askedA = [];
  const resA = await watchdogTick("A", depsWith({ fetchLive: async (id) => { askedA.push(id); return { active: false }; } }));
  eq("A's tick asks about A only", askedA, ["A"]);
  eq("A's verdict: terminal — healed off screen, nothing touches B's screen", [resA.verdict, resA.effects], ["terminal", []]);
  eq("... A's recovery + turn gone, B's intact", [Object.keys(ui.resync), ui.liveTurns.map((t) => t.session)], [["B"], ["B"]]);
  // B's watchdog: still live → B keeps Stop; then B's run_done heal frees B.
  const resB = await watchdogTick("B", depsWith({ fetchLive: async () => ({ active: true, seq: 0, events: [] }) }));
  eq("B's tick: live — Stop stays on B", [resB.verdict, composerMode()], ["live", "stop"]);
  const heal = await runDoneHeal({ type: "run_done", session_id: "B", run_id: R2 }, depsWith({}));
  eq("B's run_done heal: B's row + Send + the persisted re-render", heal,
    [["statusStop"], ["composer", "send"], ["rerenderHeal", "B"], ["pickerReload"]]);
  check("every recovery and turn retired", noResync() && ui.liveTurns.length === 0);
  check("a tick for a healed session is a no-op (its timer clears on null)", (await watchdogTick("A", depsWith({ fetchLive: neverAsk }))) === null);
});

test("multi-chat: the new-chat view reads Send unless THIS page's own not-yet-announced stream is on it", () => {
  ui.sessionId = "A";
  turnOn("A");
  ui.sessionId = null; // New chat, while A streams
  eq("new-chat view beside A's stream: Send", screenEnter(null), [["composer", "send"]]);
  const t = openTurn(); // a send from the new-chat view, before its `session` frame
  eq("... its own unannounced stream: Stop", composerMode(), "stop");
  eq("... but Stop has no id to post yet (matching app.js always)", stopRequest(), null);
  eq("the frame names it — the screen follows, Stop now posts it", sessionAnnounce({ type: "session", session_id: "N" }, t), [["pickerOpenNew", "N"]]);
  eq("... the target", stopTarget(), "N");
  ui.sessionId = null; // back to New chat again
  eq("... a fresh new-chat view reads Send again (N's stream claims N)", screenEnter(null), [["composer", "send"]]);
});

// ── T22 / D4: the ONE clear, scoped in writes AND effects ──────────────────

test("the ONE clear (T22, D4): a survivor's turn, status row, and Stop button all live on", () => {
  resyncOnly("A", true);
  turnOn("B"); // the user started B while A detached
  ui.sessionId = "B";
  const r = fxSpy();
  applyEffects(abandonRun("A"), r.fx); // A's run_done heal routes here
  check("clear: A's resync cleared", noResync());
  check("clear: B's turn SURVIVES (today's abandonPendingRun nuked it mid-stream)", ui.liveTurns[0]?.session === "B");
  eq("clear: NO row stop, NO composer hand-back — B's row and Stop belong to B", r.calls, []);
  const r2 = fxSpy();
  applyEffects(abandonRun("C"), r2.fx);
  check("clear: a stranger's clear changes nothing", ui.liveTurns[0]?.session === "B");
  eq("clear: ... and fires nothing", r2.calls, []);
  const r3 = fxSpy();
  applyEffects(abandonRun("B"), r3.fx);
  check("clear: B's own clear retires its turn", ui.liveTurns.length === 0);
  eq("clear: ... and only THEN the row + composer (nothing live remains)", r3.calls, [["statusStop"], ["composer", "send"]]);
});

// ── T04: Stop ──────────────────────────────────────────────────────────────

test("Stop (T04, P5 + multi-chat-stop): the SCREEN's run — own stream or detached run — silence when neither", () => {
  check("stop: nothing live ⇒ no request", stopRequest() === null);
  turnOn("B");
  resyncOn("A", true);
  ui.sessionId = "B";
  const r = fxSpy();
  applyEffects(stopRequest(), r.fx);
  eq("stop: on B, B's live turn", r.calls, [["netStop", "B"]]);
  ui.liveTurns = [];
  eq("stop (multi-chat-stop): B quiet — nothing, A's detached run is A's chat's (was the resync.id fallback)", stopRequest(), null);
  ui.sessionId = "A";
  const r2 = fxSpy();
  applyEffects(stopRequest(), r2.fx);
  eq("stop: on A, its detached run is still Stop-able (the server run lives)", r2.calls, [["netStop", "A"]]);
  check("stop: state untouched — the terminal event drives, not the click", ui.resync.A?.id === "A");
  ui.resync = {};
  ui.sessionId = null;
  turnOn(null); // a new chat before its session frame
  check("stop: no id yet ⇒ nothing to stop (matching app.js today)", stopRequest() === null);
});

// ── D6 storage + the effect dispatcher ─────────────────────────────────────

test("storage trio (D6): slotFor owns entries, noteRunTerminal owns the stamp", () => {
  const s = slotFor(S);
  eq("storage: a fresh slot is {runId:null, water:0, painted:[]} (the provisional shape, byte-identical to replay's)", s, { runId: null, water: 0, painted: [] });
  check("storage: slotFor is get-or-create (same object back)", slotFor(S) === s);
  dropSlot(S);
  check("storage: dropSlot forgets the entry (marks never outlive their DOM)", slotOf(S) === undefined);
  noteRunTerminal(S, R1);
  check("storage: noteRunTerminal stamps the terminal run (replay's guard sees it)", ui.liveDone[S] === R1 && isTerminalRun(S, R1) === true);
  noteRunTerminal(S, null);
  check("storage: ... and ignores a null run id (the stamp survives)", ui.liveDone[S] === R1);
});

test("effects dispatcher: pure over the fx map, loud about drift", () => {
  const r = fxSpy();
  applyEffects(null, r.fx);
  applyEffects([], r.fx);
  eq("effects: null/empty are clean no-ops", r.calls, []);
  applyEffects([["statusStop"], ["composer", "send"]], r.fx);
  eq("effects: tokens dispatch in order with their args", r.calls, [["statusStop"], ["composer", "send"]]);
  let threw = false;
  try { applyEffects([["noSuchEffect"]], r.fx); } catch (e) { threw = /noSuchEffect/.test(String((e && e.message) || e)); }
  check("effects: an unbound token THROWS — wiring drift is loud, never a silent no-op", threw);
});

test("effects surface: EVERY token the table can emit is in the design's fx dictionary (Step 4 builds exactly this map)", async () => {
  const r = fxSpy();
  const deps = depsWith({});
  const emitted = [];
  const run = (effects) => { emitted.push(...(effects || [])); applyEffects(effects, r.fx); };
  ui.sessionId = S;
  const t = openTurn();
  run(submit("t", [], undefined));
  run(sessionAnnounce({ session_id: S }, t));
  ui.sessionId = "gone";
  run(screenLeave(t));
  ui.sessionId = S;
  run(stopRequest());
  t.detached = false; // un-latch: the tail transitions paint un-suppressed
  run(paintChat({ type: "tool_call" }, t, deps));
  run(titleSeen({ title: "T" }, S));
  run(turnComplete({}, t));
  run(runFinish({ type: "done", title: "x" }, t));
  const smoke = [...new Set(emitted.map((e) => e[0]))].sort();
  eq("effects: no token outside the §2.6 fx dictionary (dispatch smoke)", smoke.filter((n) => !FX_NAMES.includes(n)), []);
  check("effects: the smoke covered a dozen+ distinct tokens (got " + smoke.length + ")", smoke.length >= 12);
  // The smoke drives a subset. The WIRING claim is about the whole table, so
  // scan the module source: every effect literal must be a dictionary token,
  // or Step 4 ships a transition whose fx binding doesn't exist — silently
  // until that event fires (applyEffects throws at runtime, no test sees it).
  // BK-034: the table spans runstate.js + resync.js (the verdict half) and
  // observe.js (the entry half, BK-057's cap split) — scan all three.
  const src = (await (await fetch("/runstate.js")).text())
    + (await (await fetch("/resync.js")).text())
    + (await (await fetch("/observe.js")).text());
  const scanned = [...new Set([...src.matchAll(/\["([A-Za-z][A-Za-z0-9]*)"/g)].map((m) => m[1]))].sort();
  check("effects: the source scan found the whole table's surface (a broken scan must not pass by finding nothing; got " + scanned.length + ")", scanned.length >= 23);
  eq("effects: no token OUTSIDE the dictionary, across every transition (source scan)", scanned.filter((n) => !FX_NAMES.includes(n)), []);
});

// D1 (frontend-smoothness step 4): follow.js's readerOpened pauses following
// only while screenRunLive() — any run source naming the ON-SCREEN session.
test("D1 screenRunLive: each run source naming the screen is live; naming another session, latched, or none is not", () => {
  const O = "other-d1";
  const snap = () => JSON.stringify(ui);
  ui.sessionId = S;
  check("D1: no run source at all → not live (an open just opens, as before D1)", screenRunLive() === false);
  const sources = {
    "own stream (screenOwns)": () => { ui.liveTurns = [{ session: S }]; },
    "detached resync": () => { resyncOnly(S, true); },
    "observed run (BK-034)": () => { ui.observed = { id: S, runId: "r" }; },
    "background run mark (T28)": () => { ui.bgLive[S] = { gap: false }; },
  };
  const elsewhere = {
    "own stream": () => { ui.liveTurns = [{ session: O }]; },
    "detached resync": () => { resyncOnly(O, true); },
    "observed run": () => { ui.observed = { id: O, runId: "r" }; },
    "background run mark": () => { ui.bgLive[O] = { gap: false }; },
  };
  const clear = () => { ui.liveTurns = []; ui.resync = {}; ui.observed = null; ui.bgLive = {}; };
  for (const [name, arm] of Object.entries(sources)) {
    clear(); arm();
    const before = snap();
    check("D1: " + name + " on the screen's session → live", screenRunLive() === true);
    check("D1: " + name + " — the predicate writes nothing", snap() === before);
  }
  // Every subset of the four sources armed on ANOTHER session: never live.
  const names = Object.keys(elsewhere);
  for (let mask = 1; mask < 1 << names.length; mask++) {
    clear();
    names.forEach((n, i) => { if (mask & (1 << i)) elsewhere[n](); });
    check("D1: sources on another session only (mask " + mask + ") → not live", screenRunLive() === false);
  }
  clear();
  ui.liveTurns = [{ session: O, detached: true }]; // latched: the screen left the stream
  check("D1: a latched own stream (screen moved away) → not live", screenRunLive() === false);
  clear();
  ui.sessionId = null; ui.liveTurns = [{ session: null }]; // new chat, pre-`session` frame
  check("D1: a new chat's own stream before its session frame → live", screenRunLive() === true);
  clear();
  ui.bgLive[S] = { gap: false };
  check("D1: a null screen never matches a session's background mark", screenRunLive() === false);
});
