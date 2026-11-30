/* The live model-status row — the chat's ONLY visible "working" indicator.

   Owns #chat-status (an in-flow row at the transcript's foot whose SPACE opens
   and closes WITH THE RUN — BK-055: the .acc wrapper animates the collapse, so
   the transcript settles into the freed height instead of dropping; aria-hidden
   — a 1 Hz timer must never tick inside the aria-live log).
   start() on submit, phase() on every stream event that
   changes what's happening, warn() for a dropped stream, stop() at the turn's
   end. The mm:ss timer runs for the whole turn; the "local model can take a
   while" hint appears after 20 s of waiting. All text via textContent. */
"use strict";

import { $ } from "./dom.js";
// BK-017 + BK-055: the row is IN FLOW (chat.css #chat-status) and its
// open/close is ANIMATED (chat.css .cs-acc at --cs-dur), so that height change
// lands over frames and a FOLLOWER settles into it — the clamp easing them
// down is the fix. An UNPINNED reader must not move at all (BK-029: a press
// means "stop moving") — that is stop()'s holdShrink below. The row's CONTENT
// writes are the other case: a wrapping label or the 20 s sub-line change the
// box's height IN ONE FRAME, and so #chat-log's clientHeight and maxTop,
// clamping an unfollowed near-bottom view with no scroll call anywhere.
// keepRead compensates those measured deltas.
import { keepRead, holdShrink, follow } from "./follow.js";
import { approvalOverlay, labelFor, refusalLabel } from "./labels.js";

const row = $("#chat-status");
const labelEl = $("#chat-status-label");
const timerEl = $("#chat-status-timer");
const subEl = $("#chat-status-sub");

const SLOW_HINT_MS = 20000;
const SUB_LOCAL = "The local model can take a while on long chats.";
const SUB_SONNET = "Sonnet · medium effort — this answer leaves the machine.";
subEl.textContent = SUB_LOCAL;

/* Which model the NEXT turn goes to (app.js calls this before start()):
   swaps the sub-line. Queue phases ("busy", "reading %") only ever fire
   on the local lane — Sonnet turns have no slot watcher. */
export function setLane(model) {
  subEl.textContent = model === "sonnet" ? SUB_SONNET : SUB_LOCAL;
}

let interval = null;
let t0 = 0;
let waitingSince = null; // phase clock for the slow-model hint
let shown = null; // {label, waiting} on the row now
let covered = null; // the label the approval overlay hides (BK-041 G1)

function fmt(ms) {
  const s = Math.floor(ms / 1000);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

/* The row's own open/close duration (chat.css: --cs-dur, mapped onto --acc-dur
   by .cs-acc): holdShrink must hold its slack at least that long. */
function csMs() {
  const v = getComputedStyle(row).getPropertyValue("--cs-dur").trim();
  const n = parseFloat(v) || 0;
  return v.endsWith("ms") ? n : n * 1000;
}

function tick() {
  const now = Date.now();
  timerEl.textContent = fmt(now - t0);
  const hidden = !(waitingSince !== null && now - waitingSince >= SLOW_HINT_MS);
  // The 20 s slow-hint appearing shrinks #chat-log by a line: bracket the
  // toggle (only a real toggle — keepRead reads layout, don't force it free).
  if (hidden !== subEl.hidden) keepRead(() => { subEl.hidden = hidden; });
}

function show(label, waiting) {
  // The same wait re-announced (an observer's 2 s /live tick, an approvals
  // poll) keeps its clock — else the 20 s slow hint could never appear.
  const same = waiting && waitingSince !== null && shown?.label === label;
  shown = { label, waiting };
  if (!same) waitingSince = waiting ? Date.now() : null;
  // The row's CONTENT can change the box's height in one frame (a wrapping
  // label, a still-showing sub-line), so the whole transition runs in ONE
  // keepRead bracket. The `hidden` writes keep their guards: the probe's
  // setter spy counts REAL toggles only.
  let opened = false;
  keepRead(() => {
    labelEl.textContent = label;
    if (!subEl.hidden) subEl.hidden = true;
    if (row.hidden) { row.hidden = false; opened = true; }
  });
  // BK-055: the OPEN animates (the row's space eases in over --cs-dur), so a
  // follower must ease UP with it. Deferred one frame ON PURPOSE: the send
  // path applies ["statusStart", "paintUser"] in order and addUserMsg's
  // unconditional jumpToBottom() stops this spring right after it starts —
  // the rAF lands after that snap and begins the chase from the real bottom.
  if (opened) requestAnimationFrame(follow);
  if (interval === null) {
    t0 = Date.now();
    tick();
    interval = setInterval(tick, 1000);
  }
}

export function start() {
  show("Waiting for model…", true);
}

export function phase(label, opts = {}) {
  covered = null; // the run moved on: an approval overlay never restores past this
  if (row.hidden) {
    // Mid-run join (recovery path): first sight of the turn starts the timer.
    start();
    show(label, !!opts.waiting);
    return;
  }
  row.classList.remove("warn");
  show(label, !!opts.waiting);
}

/* A mid-run join (BK-041 G4): the server's {started_ms, phase} for a run
   already under way — /messages' live or bg_live. The row opens at the run's
   current label with its REAL elapsed time, not "Waiting for model…" from
   0:00. A row already running (this page's own stream) is left alone. */
export function join(view) {
  if (!view || !row.hidden) return;
  const l = labelFor(view.phase) || { label: "Waiting for model…", waiting: true };
  phase(l.label, { waiting: l.waiting });
  if (view.started_ms > 0) t0 = Math.min(view.started_ms, Date.now());
  tick();
}

/* The stream DIED but the run is alive server-side — amber, still counting.
   Not an error: the reply catches up via /api/events. */
export function warn(label) {
  row.classList.add("warn");
  show(label, false);
}

/* A REFUSED Stop press (netStop's catch in app.js/events.js): the server's
   word — 409 "already finishing" (answer done; only the naming/extraction
   tail runs) or 404 (nothing live). Silent before 2026-11-21, so the press
   looked broken (the 2026-11-20 device trace). The note rides the row and the
   run's own `done` closes it (statusStop) — it never outlives the run. */
export function stopRefused(err) {
  phase(refusalLabel(err && err.message), { waiting: true });
}

/* approvals.js, on every poll: is an approval pending for the on-screen chat?
   Only a visible row is overlaid — no run on screen, nothing to explain. */
export function approvalWait(pending) {
  if (row.hidden) { covered = null; return; }
  const r = approvalOverlay(shown, covered, pending);
  covered = r.covered;
  if (r.show) show(r.show.label, r.show.waiting);
}

export function stop() {
  covered = null;
  clearInterval(interval);
  interval = null;
  waitingSince = null;
  // BK-055: the row's space CLOSES ANIMATED (chat.css .cs-acc over --cs-dur),
  // so the transcript SETTLES into the freed height instead of dropping 28 px
  // in one frame (the pre-BK-055 clamp — scroll_follow status-clamp measured
  // topDrop 28 = maxDrop). A follower rides that settle: the clamp easing them
  // down IS the fix. An UNPINNED reader must not move at all (BK-029: a press
  // means "stop moving") — holdShrink reserves the height as bottom slack
  // BEFORE the close, sized on the MEASURED delta (row.offsetHeight: a turn
  // ending with the sub-line showing closes 45, not 28) and held for the row's
  // own duration. The guard stays — the probe's setter spy counts REAL toggles.
  if (!row.hidden) {
    holdShrink(row.offsetHeight, csMs());
    row.hidden = true;
  }
  row.classList.remove("warn");
}

// One phase map for both renderers (chat SSE + /api/events recovery) — the
// words live in labels.js (pure, jsunit-pinned).
export function applyEvent(ev) {
  const l = labelFor(ev);
  if (l) phase(l.label, { waiting: l.waiting });
}
