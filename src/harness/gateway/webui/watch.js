/* watch.js — BK-034's observe watch: the TIMER that drives T32 (resync.js
   observeTick) while ui.observed is armed, i.e. while this page shows a chat
   run that another device started.

   Why a poll: chat events go to exactly ONE sink (gateway/routes/chat_run.py)
   — while the sender's stream is ATTACHED nothing about its run reaches
   /api/events, so without this an observer would paint the /messages join
   and then freeze, and never learn that the run stopped or finished. Once
   the sender detaches, rerouted events reach /api/events as well; the
   painted-interval dedupe (replay.js) makes the overlap harmless, and a
   rerouted `stopped`/`run_done` ends observing at once (T10/T18).

   Timer state lives HERE, never in a transition (the T21 watchdog's rule,
   §10.4): cadence, the hidden skip (the socket is closed while hidden and
   T20 asks on resume), and one tick in flight at a time. events.js supplies
   its RUN_DEPS/RUN_FX through armObserveWatch — this module imports no
   router, so the graph stays a DAG.

   The detach WATCHDOG (T21's timer) lives here too since multi-chat-stop
   moved it out of events.js (its line cap): one timer PER dropped stream,
   keyed by session, so two resyncs recover independently. */
"use strict";

import { api } from "./dom.js";
import { applyEffects } from "./runstate.js";
import { observeTick, watchdogTick } from "./resync.js";

// Cadence of the /live ask while observing: an attached sender's stream
// reaches this page in ~2 s lumps (the paced reveal smooths them), and a Stop
// from here reads back as Send within one tick of the run actually ending.
const OBSERVE_MS = 2000;

let timer = null;
let busy = false;

export function watchObserved(deps, fx) {
  if (timer) return; // one watch per page; re-arming is idempotent
  timer = setInterval(async () => {
    if (busy || document.visibilityState !== "visible") return;
    busy = true;
    try {
      const res = await observeTick(deps); // null: nothing observed on screen
      if (!res || res.verdict === "missing") {
        // "missing" = an agentd predating /live: probing it forever is the
        // worst skew behaviour (the T21 rule); Stop stays usable regardless.
        clearInterval(timer);
        timer = null;
        return;
      }
      applyEffects(res.effects, fx);
    } catch (e) {
      // fetchLive already maps network failure to the "offline" verdict, so
      // a throw here is a bug (an unbound fx token, a renderer error) — loud.
      console.error("observe watch: tick failed", e);
    } finally {
      busy = false;
    }
  }, OBSERVE_MS);
}

// Zombie-stream watchdog. The /detach POST that arms recovery can itself be
// lost in the same network failure that killed the chat stream — and if the
// server never noticed the disconnect, the run finishes as a zombie: no
// reroute, no run_done, nothing arrives. This timer owns only that retry (and
// the version-skew stop); the VERDICT every tick is resync.js's watchdogTick
// (T21) — the SAME entry point (T27 resyncVerdict) the resume and the
// run_done heal run through, so no second decision tree can drift (§10.4:
// tries and the retry POST stay with the timer, never inside a transition).
// Self-clears once events flow again (resync.seen) or the heal completes.
// One timer per session: re-arming a session restarts only ITS timer.
const detachTimers = new Map();

function clearDetach(id) {
  clearInterval(detachTimers.get(id));
  detachTimers.delete(id);
}

export function watchDetached(id, deps, fx) {
  clearDetach(id);
  let tries = 0;
  detachTimers.set(id, setInterval(async () => {
    try {
      const res = await watchdogTick(id, deps); // null: premise retired (seen / healed)
      if (!res) { clearDetach(id); return; }
      applyEffects(res.effects, fx);
      const verdict = res.verdict;
      // terminal: the verdict ran the heal; nothing left to chase.
      if (verdict === "terminal") { clearDetach(id); return; }
      if (tries < 6 && (verdict === "live" || verdict === "missing")) {
        // Keep retrying the POST that arms the reroute — the ring is the
        // resync's source even when the reroute never armed (this whole
        // watchdog's premise). On "missing" (an agentd predating /live) the
        // reroute it predates nothing: that run_done stays the healer, so
        // once the retries are spent STOP — a permanent probe against a
        // server that will never answer is the worst skew behaviour, and a
        // store render would be the lossy path (no live join either there).
        tries += 1;
        // A refused/unreachable POST = still unreachable: the next tick retries.
        await api(`/api/chat/${id}/detach`, { method: "POST" }).catch(() => {});
      } else if (verdict === "missing") {
        clearDetach(id);
      }
      // "offline": the next tick retries. "stale": recovery moved on under
      // us; the guard inside the next tick ends the timer.
    } catch (e) {
      // fetchLive maps network failure to "offline" and the POST's own catch
      // covers an unreachable server, so a throw here is a bug (an unbound fx
      // token, a renderer error) — loud, like the observe watch's.
      console.error("detach watchdog: tick failed", e);
    }
  }, 10000));
}
