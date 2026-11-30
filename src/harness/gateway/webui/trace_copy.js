/* trace_copy.js — the ?recoverdebug=1 capture's Copy button. Tap → the whole
   trace plus trace.js's correlation header into the clipboard, so the trace
   leaves the device by PASTE (Universal Clipboard lands it on the Mac) instead
   of by screenshot. app.js's 2 s pump calls copyButton(pre) right after the
   capture's re-arm — the same re-ensure that survives resetTranscript()
   wiping #chat-log, so the button is re-created beside its <pre> on the next
   tick and a wipe can never strand it. Idempotent by design: one button,
   created once, re-wired per tick.

   The trace is untrusted-ish (stack URLs, tool names) — it leaves as DATA on
   the clipboard and the consumer treats it as data, per the ingest rule.
   Copying is tap-driven on purpose: writeText needs a user gesture. */
"use strict";

import { $, el } from "./dom.js";
import { copyPayload } from "./trace.js";
import { ui } from "./state.js";

const LABEL = "Copy trace";
const COPIED = "Copied ✓";

// The run to name in the header: the on-screen session's live (or last) run.
// Reads only — the slot maps are runstate's to write (runstate-write-ownership).
function runOf() {
  const slot = ui.liveSeq[ui.sessionId];
  return (slot && slot.runId) || ui.liveDone[ui.sessionId] || "-";
}

function copyNow(pre, btn) {
  const text = copyPayload(
    {
      copied: new Date().toISOString(),
      session: ui.sessionId || "-",
      run: runOf(),
    },
    pre.textContent // the pump's render is current within one 2 s tick
  );
  const done = () => {
    btn.textContent = COPIED;
    setTimeout(() => {
      btn.textContent = LABEL;
    }, 2000);
  };
  const legacy = () => {
    // writeText still fails inside some home-screen PWAs; the textarea +
    // execCommand path is deprecated but works everywhere, and both run
    // inside the tap's gesture scope.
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
    done();
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done, legacy);
  } else {
    legacy();
  }
}

/* Idempotent re-ensure (the pump's contract): returns the button, creating
   and wiring it beside the capture <pre> when missing. */
export function copyButton(pre) {
  let btn = $("#recover-copy");
  if (!btn) {
    btn = el("button", null, LABEL);
    btn.id = "recover-copy";
    btn.type = "button";
    // A focusable control under 16px makes iPad Safari zoom the page on tap
    // (the webui input rule) — and this one is tapped mid-diagnosis.
    btn.style.fontSize = "16px";
    btn.style.margin = "0 0 6px";
  }
  btn.onclick = () => copyNow(pre, btn);
  if (btn.nextSibling !== pre && pre.parentElement) {
    pre.parentElement.insertBefore(btn, pre); // above the trace it copies
  }
  return btn;
}
