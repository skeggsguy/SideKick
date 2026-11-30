/* Model/effort picker — one <select>, sent with each /api/chat.
   Four effort levels (low/medium/high/max) plus a single "Sonnet" entry
   (opt-in cloud, pinned to medium server-side) revealed when /api/health
   says the host has a key.

   The server is the source of truth for the default: a device with no saved
   choice starts on /api/health's `chat_effort` (effort.json → areas.chat),
   and is NOT pinned to it — only the user's own pick is saved, so a device
   that never picks follows the server's chat area when it changes. Until
   health answers (or if it fails) the select shows no level and
   chatChoice() sends no effort, so the server applies the chat area — the
   client never invents a level of its own.

   The saved pick is per device: localStorage, wrapped like theme.js
   (private mode / storage-blocked PWAs throw). An unknown saved value
   (e.g. a retired level) counts as no saved choice. */
"use strict";

import { $, api } from "./dom.js";

const EFFORTS = ["low", "medium", "high", "max"];
const SONNET = "sonnet";
const KEY = "effort";

let sel = null;

const known = (v) => v === SONNET || EFFORTS.includes(v);

function load() {
  try { return localStorage.getItem(KEY); } catch (e) { return null; /* private mode */ }
}
function save(v) {
  try {
    if (v) localStorage.setItem(KEY, v);
    else localStorage.removeItem(KEY);
  } catch (e) { /* private mode */ }
}

// /api/chat body fragment: Sonnet rides `model` and omits effort; no level
// yet (health pending or failed) omits both — the server's chat area applies.
export function chatChoice() {
  const v = sel?.value;
  if (!known(v)) return {};
  return v === SONNET ? { model: SONNET } : { effort: v };
}

// The server's chat area, unless the device already holds a level (a saved
// pick, or one the user made while health was in flight). Never saved.
function takeServerDefault(level) {
  if (known(sel.value)) return;
  if (EFFORTS.includes(level)) sel.value = level;
  else sel.selectedIndex = -1;
}

/* Boot: app.js calls wirePicker() once. The jsunit tier passes its own
   <select> and a controllable health promise. Returns the settle promise
   (the tier awaits it; app.js ignores it). */
export function wirePicker(el = $("#chat-effort"), health = api("/api/health")) {
  sel = el;
  const saved = load();
  if (known(saved)) sel.value = saved;
  else sel.selectedIndex = -1; // no level shown until the server names one
  sel.addEventListener("change", () => save(known(sel.value) ? sel.value : null));
  // The Sonnet option ships hidden; a host with an API key reveals it.
  // Unknown health status (fetch failed) leaves it hidden — same policy as
  // the mic button. A device left on Sonnet on a host that reports no key drops the
  // saved Sonnet and falls back to the server's default level.
  const noSonnet = (level, healthKnown) => {
    const opt = sel.querySelector('option[value="sonnet"]');
    if (opt) opt.hidden = true;
    if (sel.value === SONNET) {
      sel.selectedIndex = -1;
      // Only a health ANSWER of "no key" forgets the pick; a failed fetch
      // is transient, so the saved Sonnet survives for the next load.
      if (healthKnown) save(null);
    }
    takeServerDefault(level);
  };
  return health
    .then((h) => {
      if (h?.sonnet === true) {
        sel.querySelector('option[value="sonnet"]').hidden = false;
        takeServerDefault(h.chat_effort);
      } else noSonnet(h?.chat_effort, true);
    })
    .catch(() => noSonnet(null, false));
}
