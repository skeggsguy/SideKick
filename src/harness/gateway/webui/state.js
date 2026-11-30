/* Cross-module mutable state. ES-module bindings are read-only for importers,
   so shared mutables live as properties on this one object. */

export const ui = {
  // The session currently on screen (null = empty new-chat view).
  sessionId: null,
  // Set by "Fire now" so the next run_start may auto-open its session.
  expecting: false,
  // THE recovery state (Step 7; was a TWO-flag pair that had to be armed and
  // torn down in pairs — and drifted apart doing it): [sessionId] = { id,
  // seen } for each chat run whose stream DIED but whose server-side run
  // survived (PWA suspension kills the socket; the server detaches, never
  // cancels). id is the session to resync (= the key), seen flips on the
  // first rerouted /api/events event (the status row's one-time "Catching
  // up…"). A MAP since multi-chat-stop: several chats stream at once, so
  // two dropped streams must recover independently (one slot let the second
  // overwrite the first's recovery). BK-019: every verdict (run_done heal,
  // visibility resume, per-session detach watchdog) runs through resync.js's
  // resyncVerdict(), the ONE entry point: it GETS an entry and CLEARS it
  // (abandonRun); nothing else writes this field outside runstate.js.
  resync: {},
  // This page's own chat streams, one TURN object per stream:
  // { session, detached }. session = the run's session (null until a new
  // chat's `session` frame names it); `detached` is the stream's for-good
  // screen latch (BK-019 D3; undefined ≡ false) — it rides the turn so the
  // latch dies with the turn. multi-chat-stop: an ARRAY (was the single
  // `liveTurn` slot, which assumed one stream per page): each stream's ctx
  // in app.js holds its own turn and the chat-SSE transitions take it. A turn
  // claims its session's Stop (runclaims.js) — Composer state, NOT recovery.
  liveTurns: [],
  // Per-session dedupe slots (replay.js arithmetic): [sessionId] =
  // { runId, water, painted: [[lo,hi],…] } — seq space is RUN-LOCAL, so the
  // watermark belongs to its run_id. runId null = PROVISIONAL (empty-tail
  // join): holds no marks and no watermark. BK-019 D6: the MAPS (keys, entry
  // create/delete, the terminal stamp below) are owned by runstate.js's
  // storage trio; slot CONTENT arithmetic stays in replay.js.
  liveSeq: {},
  // [sessionId] = runId of the last run known OVER on that session (seen via
  // run_done or displaced by a successor). Guards the late events of the run
  // that just ended (a stopped detached run can publish `title` after
  // run_done): they may relabel the picker but never touch a newer slot.
  liveDone: {},
  // BK-027: [sessionId] = { gap } for a background (cron/watcher) run seen at
  // run_start and not yet at run_done — written ONLY by runstate.js (T28 sets,
  // T29 = the delete in T17–T19). BK-057: the SCREEN's mark is also Stop's
  // FOURTH claim (runclaims.js screenClaimed) — while it stands the
  // composer on its chat reads Stop; the mark's own set/clear rules are
  // unchanged (a missed run_done's stale mark frees Stop through the join's
  // bg_live:null heal, T34→T31).
  // The page closes /api/events while hidden, so
  // such a run's run_done can land unseen and freeze its chat; at resume
  // (T20) every mark gets `gap` (its live paint has a hole) and the SCREEN's
  // mark is a resume subject. Its verdict is T27's: /live knows no background
  // run, so it answers inactive and the heal is the atomic store render —
  // offline asks again next resume; a live CHAT run on that session gap-fills
  // as ever. If the run is in fact still going, that render lacks the
  // in-flight call's head (decisions 2026-10-17), so a gapped run's run_done
  // on screen heals once more (T18). A mark whose run_done was missed is
  // never cleared: it costs a /live + /messages per resume while that chat is
  // on screen, until a run_done for the session or a reload.
  bgLive: {},
  // BK-034: the THIRD Stop source — { id, runId } for the on-screen
  // session's live CHAT run that this page did NOT start (another device's,
  // or its own from before a reload); runId null = an empty-tail join named
  // none yet. Armed from the /messages live join (T31) or a rerouted run
  // event (T06); cleared by that run's terminal (stopped/error/run_done/the
  // T27 heal, T22) or by the screen leaving the session (T30). While armed
  // the composer reads Stop and stopTarget() names it; the observe
  // watch in events.js polls T27 for it (an ATTACHED sender's run publishes
  // nothing on /api/events — one sink per event). Written ONLY by runstate.js.
  observed: null,
};

let expectingTimer = null;
export function expectRun() {
  ui.expecting = true;
  clearTimeout(expectingTimer);
  expectingTimer = setTimeout(() => { ui.expecting = false; }, 20000);
}
