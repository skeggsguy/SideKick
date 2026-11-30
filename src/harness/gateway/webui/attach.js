/* Composer attachments: 📎 opens the native picker (camera + photo library +
   documents — NO capture attribute, which would force camera-only on mobile),
   each pick POSTs the raw blob to /api/media?name=<file> (mirrors how
   dictation.js posts audio) and lands as a removable chip above the composer.
   Photos chip in as thumbnails; documents as icon + filename + size chips.

   The chip pulses while the upload runs, then the stored photo shows via
   same-origin /media/<id> — NOT a blob: object URL: the CSP is img-src 'self'
   and whether 'self' matches blob: is engine-dependent, and both chip states
   must survive iPad Safari + Android Chrome unchanged. Doc chips fill in from
   the local File immediately — docs store raw bytes, so icon/name/size never
   change when the upload lands.

   A failed upload KEEPS its chip (BK-052): the File stays retained with the
   chip, ONE automatic retry runs, and what still fails settles into a visible
   "upload failed — tap to retry" chip that re-POSTs the SAME retained bytes.
   ✕ still removes deliberately. The old catch removed the chip instead — the
   throttled repro (scratch/backlog/evidence/bk-052-throttled-repro.md)
   measured that path losing photos 17.9–183 s after the pick, silently (the
   "upload failed" message behind it was dead code), while a stalled POST held
   📎 and Send hostage forever. Each POST attempt now carries its own abort
   bound (UPLOAD_TIMEOUT_MS, re-armed per attempt) so no upload can zombie.

   index.html's accept= is a filter, not a gate: onPick re-checks every file
   (image/* or an allowed doc extension) because pickers still offer "Browse
   all files"; the server sniffs magic bytes as the backstop (415). Soft cap
   MAX_ATTACHMENTS with a gentle inline note; server caps are the backstop
   too (413 over 10 MB images / 20 MB docs). app.js blocks send while
   attachBusy() and attaches attachmentsReady()'s ids to the /api/chat body. */
"use strict";

import { $, api, el } from "./dom.js";
import { MEDIA_ID_RE, fmtSize } from "./thumbs.js";

const MAX_ATTACHMENTS = 6;
// index.html's accept= document list, kept in lockstep with
// gateway/media.py _DOC_EXTS (sync pinned by tests/test_conventions).
const DOC_EXT_RE = /\.(?:pdf|docx|xlsx|txt|md)$/i;

// BK-052 (evidence bk-052-throttled-repro.md §6): a POST attempt must die on
// the client's own clock, or a stalled upload holds 📎/Send hostage forever
// (measured: still pending at 200 s, response never coming). 150 s per
// ATTEMPT, armed when each fetch is issued and re-armed on every retry — NOT
// one global deadline: each retry re-sends the whole body from byte 0, so a
// deadline shared across retries makes a retried slow-but-alive upload
// unlanding by construction. The clock wraps the fetch CALL, so Chrome's own
// silent transport re-sends (~5 inside one fetch) live inside the same bound.
// Lower edge: the worst alive landing on the throttled matrix measured
// 123.37 s (veryslow × 1.5 MB) — any bound under that aborts an upload that
// completes today. The value and the re-arming are pinned by jsunit
// (tests/fixtures/jsunit/attach.test.js): the probe cannot tell per-attempt
// from global, so it cannot pin them.
export const UPLOAD_TIMEOUT_MS = 150000;
// ONE automatic retry, ~3 s after the failure, before the chip settles into
// tap-to-retry (evidence §5.3: Chrome already re-sends the whole POST ~5× on
// its own inside each fetch — app-level retries multiply bytes on a dying
// link, so ONE is the ceiling). Worst-case 📎/Send hostage is attempts ×
// bound + backoff ≈ 2 × 150 s + 3 s ≈ 303 s (§6), not 150 s.
export const RETRY_BACKOFF_MS = 3000;
export const MAX_AUTO_RETRIES = 1;

const btn = $("#chat-attach");
const fileInput = $("#chat-attach-input");
const bar = $("#attach-bar");
const note = el("span", "attach-note");
note.hidden = true;
bar.appendChild(note);

let items = []; // { chip, id, mime, url, name, size, doc, done, gone, file, failed, busy }
let uploading = 0;

export function initAttach() {
  btn.addEventListener("click", () => { if (!uploading) fileInput.click(); });
  fileInput.addEventListener("change", onPick);
}

// Completed uploads — [{id, mime, url, name, size}]. Only the ids ride the
// /api/chat body (app.js maps a.id); name/size feed the optimistic bubble so
// it renders the same doc chip the replay will (thumbs.js).
export function attachmentsReady() {
  return items.filter((it) => it.done).map((it) => (
    { id: it.id, mime: it.mime, url: it.url, name: it.name, size: it.size }
  ));
}

// True while any upload is in flight — app.js refuses to send mid-upload.
// Includes the backoff wait before an automatic retry: the upload is not over.
export function attachBusy() { return uploading > 0; }

// Once the /api/chat request starts: the bubble takes over the thumbnails.
export function clearAttachments() {
  for (const it of items) { it.gone = true; it.file = null; it.chip.remove(); }
  items = [];
  setNote("");
  sync();
}

async function onPick(e) {
  const files = Array.from(e.target.files || []);
  fileInput.value = ""; // re-picking the same file must fire "change" again
  for (const file of files) {
    if (items.length >= MAX_ATTACHMENTS) { setNote(`up to ${MAX_ATTACHMENTS} attachments per message`); break; }
    const isImg = String(file.type || "").startsWith("image/");
    if (!isImg && !DOC_EXT_RE.test(file.name)) {
      setNote(`${file.name}: photos, PDF, DOCX, XLSX, TXT or MD only`);
      continue;
    }
    addChip(file);
  }
  sync();
}

function addChip(file) {
  const isDoc = !String(file.type || "").startsWith("image/"); // gate already passed
  const chip = el("div", "attach-chip pending" + (isDoc ? " doc" : ""));
  const x = el("button", "attach-x", "✕");
  x.type = "button";
  x.setAttribute("aria-label", `Remove ${file.name}`);
  const item = {
    chip, id: "", mime: "", url: "", name: isDoc ? file.name : "",
    size: file.size, doc: isDoc, done: false, gone: false,
    file, failed: false, busy: false, // BK-052: the bytes live as long as the chip
  };
  x.addEventListener("click", () => removeChip(item));
  chip.appendChild(x);
  // BK-052: a settled failed chip re-POSTs the retained bytes on tap. ✕'s
  // click (above) removes the item first; by the time it bubbles here,
  // item.gone stops any retry. A tap during an in-flight retry is inert
  // (failed is false) and upload() itself guards against double-starts.
  chip.addEventListener("click", () => {
    if (item.failed && !item.gone && item.file) upload(item, item.file);
  });
  if (isDoc) {
    const icon = el("span", "doc-icon", "📄");
    icon.setAttribute("aria-hidden", "true");
    chip.appendChild(icon);
    chip.appendChild(el("span", "doc-name", file.name)); // textContent — untrusted
    chip.appendChild(el("span", "doc-size", fmtSize(file.size)));
  }
  bar.insertBefore(chip, note);
  items.push(item);
  upload(item, file);
}

const sleep = (ms) => new Promise((res) => setTimeout(res, ms));

// One pick's upload: attempt, ONE automatic retry, then settle into the
// failed chip. Never removes the chip — retention is the fix (BK-052).
async function upload(item, file) {
  if (item.busy) return; // a tap cannot stack uploads
  item.busy = true;
  if (item.failed) { // tap-to-retry: clear the settled state, re-pend the chip
    item.failed = false;
    const cl = item.chip.classList;
    if (cl.contains("failed")) cl.replace("failed", "pending");
    item.chip.removeAttribute("title");
    const lbl = item.chip.querySelector(".attach-retry");
    if (lbl) lbl.remove();
  }
  uploading++; sync();
  let retries = 0;
  try {
    for (;;) {
      try {
        await postOnce(item, file);
        return;
      } catch {
        if (item.gone) return; // ✕/clearAttachments mid-flight: bytes dropped on purpose
        if (retries >= MAX_AUTO_RETRIES) { settleFailed(item); return; }
        retries++;
        await sleep(RETRY_BACKOFF_MS);
        if (item.gone) return; // removed during the backoff
      }
    }
  } finally {
    item.busy = false;
    uploading--; sync();
  }
}

// A single POST attempt with its OWN deadline (BK-052, §6): fresh
// AbortController armed when the fetch is issued, cleared when it settles —
// so an aborted attempt can never spend the next attempt's budget, and a
// landed attempt never leaves a stray timer to kill a later tap-retry. The
// abort rejection enters the SAME catch as transport errors: it feeds the
// retry path, never a separate give-up (§3).
async function postOnce(item, file) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), UPLOAD_TIMEOUT_MS);
  try {
    // ?name= feeds the doc sidecar (the server sanitizes it); the image
    // branch ignores the parameter. Raw blob, not multipart — the route
    // sniffs magic bytes.
    const r = await api(`/api/media?name=${encodeURIComponent(file.name)}`, {
      method: "POST",
      headers: { "Content-Type": file.type || "application/octet-stream" },
      body: file,
      signal: ctrl.signal,
    });
    if (!MEDIA_ID_RE.test(String(r && r.id || ""))) throw new Error("unexpected media id");
    item.id = r.id; item.mime = r.mime; item.url = `/media/${r.id}`; item.done = true;
    if (!item.gone) {
      if (item.doc) {
        item.name = r.name || file.name; // the sanitized sidecar name — what the bubble shows
      } else {
        const img = el("img");
        img.setAttribute("src", item.url); // same-origin, CSP img-src 'self'
        img.setAttribute("alt", "");
        img.setAttribute("aria-hidden", "true"); // the ✕ carries the accessible name
        item.chip.insertBefore(img, item.chip.firstChild);
      }
      item.chip.classList.remove("pending");
    }
  } finally {
    clearTimeout(timer);
  }
}

// The chip's settled failure state — KEPT, bytes retained, tap re-runs the
// upload. The label IS the user-visible failure signal: the old catch's
// addErrorMsg line was unreachable (removeChip set gone before the guard),
// so the retry chip, not the transcript, carries it (evidence §5.2).
function settleFailed(item) {
  item.failed = true;
  const cl = item.chip.classList;
  if (cl.contains("pending")) cl.replace("pending", "failed");
  else cl.add("failed");
  item.chip.setAttribute("title", "upload failed — tap to retry");
  item.chip.appendChild(el("span", "attach-retry", "upload failed — tap to retry"));
}

function removeChip(item) {
  const i = items.indexOf(item);
  if (i < 0) return;
  items.splice(i, 1);
  item.gone = true; // an in-flight upload may still land — harmless, and it will not retry
  item.file = null; // BK-052: retained bytes drop with the chip (✕ / send)
  item.chip.remove();
  sync();
}

function setNote(msg) {
  note.textContent = msg || "";
  note.hidden = !msg;
  clearTimeout(setNote._t);
  if (msg) setNote._t = setTimeout(() => setNote(""), 4000);
}

function sync() {
  btn.classList.toggle("uploading", uploading > 0);
  btn.disabled = uploading > 0;
  bar.hidden = items.length === 0 && note.hidden;
}
