/* observe.js — the screen-facing ENTRY half of the lifecycle: the observe
   doors (T30 observeLeave, T31 observeJoin, T33 observeLive, the third claim
   ui.observed, BK-034) and screenEnter — every screen change's one entry
   (multi-chat-stop; it absorbed BK-057's bg mount arm). Split out of
   runstate.js at its 420-line cap the way BK-034 split resync.js (BK-057
   step 3).

   Ownership is UNCHANGED: runstate.js stays the ONE writer of the lifecycle
   fields. The writes — observe()'s arm, observeEnd()'s clear, T35's un-latch
   — STAY THERE and this module reaches them through imports while reading
   ui directly (resync.js's precedent). DAG: observe → runstate → runclaims →
   state; events.js and resync.js import this module; runstate never imports
   it (acyclic, pinned). Pure like both: renderers are reached only through
   returned effect tokens.

   BK-057 rides T31: a join must NOT disarm a background run. A page that
   opens a bg-run's chat mid-run joins while the chat-liveness predicate says
   live:null (a bg run has no ChatRun — gateway/live.py), and T28's run_start
   fired before this page ever looked. ui.bgLive[id] is the claim: T28's
   mark, restated by the SAME /messages fetch as bg_live through resync.js's
   rowJoin, which the wireScreen join hook runs BEFORE this transition
   (events.js). The effect must be RETURNED here — the composer is
   effect-driven (events.js binds "composer" to setSendMode), so a
   stopTarget() answer alone repaints nothing (verified on the bgstop probe).
   The screens that mount WITHOUT a join (events.js's openLiveSession: the
   run toast and the Fire-now auto-open) restate through screenEnter. */
import { ui } from "./state.js";
import { observe, observeEnd, reopenResume } from "./runstate.js";
import { composerMode } from "./runclaims.js";

// T33 (BK-036 backstop, resync.js's gap fill): T27's "live" for the screen is
// the server's word a chat run lives here — arm Stop if no source holds it.
export function observeLive(id, runId) {
  return id != null && id === ui.sessionId ? observe(id, runId, true) : [];
}

// T30 the screen is moving to `id` (renderSession's entry; events.js's
// openLiveSession): an observed run of ANOTHER session is no longer on screen.
export function observeLeave(id) {
  const o = ui.observed;
  if (!o || o.id === id) return null;
  return observeEnd(o.id, null);
}

// The screen moved to `id` (renderSession's entry hook; events.js's
// openLiveSession — the run toast and Fire-now mount with no /messages join):
// T35 un-latches this page's own stream on `id`, T30 drops an observation of
// the screen left behind, and the composer is RE-DERIVED for the new screen.
// multi-chat-stop: this restate is where the one-chat-at-a-time bug died —
// leaving chat A mid-stream used to keep its Stop on every other screen, so
// chat B could neither send nor stop anything but A. ui.sessionId is the
// destination already (every caller writes it first). The mark is only READ
// (re-marking would clobber a pending gap/T34 heal).
export function screenEnter(id) {
  reopenResume(id);
  observeLeave(id); // its own restate (if any) is subsumed by the one below
  return [["composer", composerMode()]];
}

// T31 the swap's /messages live join (renderSession, after consumeLiveJoin):
// `live` non-null = a chat run is live on this session (gateway/live.py's
// one predicate); null = none (see below); undefined = the fetch failed or
// the server predates the field — unknown, change nothing. (Its row: T34.)
// `null` ends a stale observation (its chat-run premise died) and RESTATES
// the composer — Stop while another claim (BK-057: a bg run's mark, this
// page's own turn or resync) holds the screen, else Send: the release that
// lets a Stop armed from a mark whose run_done was missed fall back to Send
// on the next render (rowJoin's bg_live:null just healed it, T34).
export function observeJoin(id, live) {
  if (id == null || id !== ui.sessionId || live === undefined) return null;
  if (!live) {
    observeEnd(id, null);
    return [["composer", composerMode()]];
  }
  const tail = live.events || [];
  const arm = observe(id, tail.length ? tail[tail.length - 1].run_id ?? null : null, false);
  // No arm (an own run, or a run_done-stamped one): the same join hook's
  // rowJoin may just have set/cleared a mark — restate (multi-chat-stop).
  return arm.length ? arm : [["composer", composerMode()]];
}
