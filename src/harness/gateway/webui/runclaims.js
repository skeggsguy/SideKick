/* runclaims.js — the run lifecycle's DERIVED predicates: who claims which
   session, and what that makes the screen's composer. Split out of
   runstate.js at its 420-line cap (plan multi-chat-stop Step 2), the way
   BK-034 split resync.js and BK-057 split observe.js.

   READ-ONLY by construction: imports state.js ONLY and writes nothing —
   runstate.js stays the ONE writer of the lifecycle fields. Every reader
   reads ui fresh at call time (fixtures arm the fields directly, so nothing
   may cache a field's value). DAG: runstate/resync/observe → runclaims →
   state.

   A CLAIM is a live run naming a session. Four sources: this page's own
   streams (ui.liveTurns, one turn per chat stream — up to the server's
   HARNESS_MAX_CHATS at once), their dropped streams' recoveries (ui.resync,
   keyed by session), another device's run on screen (ui.observed, BK-034),
   and a background run's mark (ui.bgLive, T28). The server allows one run
   per session, so at most one claim is LIVE per session.

   THE COMPOSER IS THE SCREEN's (multi-chat-stop; supersedes the 2026-11-21
   "quiet screen: chain" clause): it reads Stop iff a run claims the session
   ON SCREEN, Send otherwise — a run in another chat never holds this
   screen's button, and Stop never reaches an off-screen run (open its chat
   to stop it). */
import { ui } from "./state.js";

// The pure phase of ONE session: what its fields say, nothing else.
// resync.js's phaseNow(id) adds the transient "resyncing".
export function derivePhase(resync, turn) {
  if (resync) return "detached";
  if (turn) return "streaming";
  return "idle";
}

// The for-good stream latch (D3) of ONE turn: gates its paints, not lifecycle.
export function latched(turn) {
  return turn?.detached === true;
}

// The turn this page streams for `id` (null === null: a new chat's turn
// before its `session` frame names it).
export function turnFor(id) {
  return ui.liveTurns.find((t) => t.session === id) || null;
}

// A dropped stream's recovery is pending for `id` (T15 armed it).
export function pendingFor(id) {
  return id != null && !!ui.resync[id];
}

// A turn still registered (no terminal has retired it yet).
export function isLive(turn) {
  return !!turn && ui.liveTurns.includes(turn);
}

// THE claim test. A turn claims its session even while latched (the screen
// came back before T35's render un-latched it); a null id matches only a
// turn — resyncs, observations and marks always name a session.
export function screenClaimed(id) {
  if (turnFor(id)) return true;
  return id != null && (pendingFor(id) || ui.observed?.id === id || !!ui.bgLive[id]);
}

// The screen's own stream owns the screen (true pre-`session` for a new
// chat). The divergence test that arms a latch — never the latch itself.
export function screenOwns() {
  return !!turnFor(ui.sessionId);
}

// D1 (frontend-smoothness step 4; follow.js readerOpened): more of the
// on-screen session is still coming — ANY claim on it.
export function screenRunLive() {
  return screenClaimed(ui.sessionId);
}

// The ONE composer derivation: every transition that changes a claim on the
// screen, and every screen change, emits ["composer", composerMode()].
export function composerMode() {
  return screenClaimed(ui.sessionId) ? "stop" : "send";
}

// T04's target: the screen's session iff something claims it. A new chat's
// unannounced turn has no id yet — nothing to stop (matching app.js always).
export function stopTarget() {
  return ui.sessionId != null && screenClaimed(ui.sessionId) ? ui.sessionId : null;
}
