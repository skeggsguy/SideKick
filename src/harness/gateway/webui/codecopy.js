/* codecopy.js — BK-056: the Copy button on every fenced code block.

   renderMd splices <button type="button" class="md-copy"> beside each <pre>
   (dom.js, the .md-table-wrap precedent); this module answers the taps.
   ONE delegated click listener on document, wired once by app.js: the
   button lives inside the morph'd render output (BK-028's streamRender),
   so a per-button listener would be torn out and re-added by the morph —
   delegation keeps the handler entirely outside the morph.

   The clipboard pattern mirrors trace_copy.js (the ?recoverdebug capture's
   Copy button) deliberately: same failure modes, same reasoning — writeText
   first, hidden-textarea + execCommand fallback on rejection, and BOTH
   entered inside the tap's user gesture (writeText can fail inside
   home-screen PWAs; a fallback that runs after the gesture window is dead
   fails too). The two modules are NOT shared code on purpose: trace_copy
   rides trace.js and ui state, which have no business in the transcript
   path. A shared clipboard helper is a named follow-up, not this build. */
"use strict";

import { announce, el } from "./dom.js";

const ACK_ANNOUNCE = "Copied code to clipboard";

/* The ack GLYPH — the check mark the chip shows for ACK_MS after a tap. The
   button is icon-only now (dom.js splices the copy glyph), so the ack swaps
   the glyph, never a label and never a box: both states are the same 32px
   chip. Marked aria-hidden like the copy glyph: the announcement below is
   what carries the ack to a screen reader. */
const ACK_ICON = '<svg class="md-copy-ok" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.25" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"></path></svg>';

// Ack window for the glyph swap. Exported so the test pins the value the
// way attach.js exports UPLOAD_TIMEOUT_MS.
export const ACK_MS = 1200;

/* The payload rule, measured (scratch/plans/bk-056-notes.md Fact 2): marked
   v12 ALWAYS leaves exactly one terminating newline INSIDE <code> — even an
   empty fence renders textContent "\n". So this removes the block
   terminator; it does NOT undo an append. A block whose text ends in two
   newlines keeps one: the surviving blank line is on the reader's screen,
   so it is on the clipboard too (criterion 1). Never raw textContent, never
   strip-more. */
export function copyPayload(pre) {
  const t = pre.textContent;
  return t.endsWith("\n") ? t.slice(0, -1) : t;
}

/* The deprecated-but-works path (trace_copy.js): a detached-look textarea,
   selected and copied through execCommand. The textarea must be IN the
   document for the selection to exist; it goes the moment the copy is done. */
function legacyCopy(text) {
  const ta = el("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  try {
    document.execCommand("copy");
  } finally {
    ta.remove();
  }
}

/* Copy via navigator.clipboard, falling back to legacyCopy when writeText
   rejects (some home-screen PWAs) or when the API is absent entirely.
   Resolves to which path ran — "clipboard" | "legacy" — so a caller (and
   the test) can tell. Both paths are inside the caller's tap gesture: the
   rejection handler is a microtask, still holding user activation. */
export function writeClipboard(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    return navigator.clipboard.writeText(text).then(
      () => "clipboard",
      () => (legacyCopy(text), "legacy"),
    );
  }
  legacyCopy(text);
  return Promise.resolve("legacy");
}

/* The glyph swap, split out so the morph tests (Fact 7) can put the button
   in the ack state exactly as the handler does. The resting glyph is saved
   on the chip ONCE (innerHTML string, structure-agnostic — the shape-guard
   test acks chipless stand-ins) and restored verbatim on the revert: the
   splice literal is duplicated nowhere. markRest is a no-op until a
   markCopied saved something, so a stray revert can never blank a chip. */
export function markCopied(btn) {
  const chip = btn.querySelector(".md-copy-chip") || btn;
  if (chip._skRestHtml === undefined) chip._skRestHtml = chip.innerHTML;
  chip.innerHTML = ACK_ICON;
}

export function markRest(btn) {
  const chip = btn.querySelector(".md-copy-chip") || btn;
  if (chip._skRestHtml === undefined) return;
  chip.innerHTML = chip._skRestHtml;
  chip._skRestHtml = undefined;
}

// Glyph swap + live-region announcement. The revert timer is per-button on
// the button node itself: a re-tap re-arms it (clearTimeout first), so
// tap-spam shows one check glyph that outlives the last tap instead of
// stacking timers that each revert the glyph early.
function ack(btn) {
  markCopied(btn);
  announce(ACK_ANNOUNCE);
  if (btn._skAck) clearTimeout(btn._skAck);
  btn._skAck = setTimeout(() => {
    btn._skAck = null;
    markRest(btn);
  }, ACK_MS);
}

// Delegation: only the spliced button answers. The pre is the button's
// nextElementSibling — the exact shape renderMd splices (measured stable
// across morph frames, notes Fact 3).
function onTap(ev) {
  const t = ev.target;
  const btn = t && t.closest ? t.closest("button.md-copy") : null;
  if (!btn) return;
  const pre = btn.nextElementSibling;
  if (!pre || pre.tagName !== "PRE") return;
  writeClipboard(copyPayload(pre)).then(() => ack(btn));
}

/* Wire the handler. Call at boot (app.js), once. Safe to call twice: the
   listener is this module's onTap by reference, and addEventListener
   dedupes identical (type, callback, options) — no import-time work here,
   which is what lets the jsunit tier import this module untouched. */
export function wireCodeCopy() {
  document.addEventListener("click", onTap);
}
