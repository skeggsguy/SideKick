/* attach.test.js — BK-052: the failed-upload contract (keep + retry + the
   150 s bound). Drives the REAL attach.js against a swapped window.fetch
   (the replay.test.js /live precedent: swap, restore in finally) and a fake
   timer clock — no test waits 150 s; the evidence (§6) pins the bound's
   value and its per-attempt re-arming HERE, because the throttled probe
   cannot tell a per-attempt deadline from one global timer.

   The chip, not the transcript, is the failure signal (evidence §5.2: the
   old addErrorMsg line behind removeChip was unreachable — a pin of "user
   sees a failure" must target the retry-state chip label).

   Page scaffold lives in suite.html: attach.js grabs #chat-attach /
   #chat-attach-input / #attach-bar at import, and #chat-log/#chat-form ride
   along for the transcript-chain trap (follow.js observes #chat-form at import). */

import * as attach from "./attach.js";
import { test, check, eq } from "./runner.js";

const { initAttach, attachBusy, attachmentsReady, clearAttachments,
        UPLOAD_TIMEOUT_MS, RETRY_BACKOFF_MS, MAX_AUTO_RETRIES } = attach;

const bar = document.getElementById("attach-bar");
const fileInput = document.getElementById("chat-attach-input");
const attachBtn = document.getElementById("chat-attach");
const OK_ID = "0123456789abcdef.jpg"; // passes thumbs.js MEDIA_ID_RE (16-hex + ext)

// Real-timer escape hatch, bound BEFORE any clock swap: flush = one real
// macrotask, enough for the pending microtask chain to settle.
const realSet = window.setTimeout.bind(window);
const flush = () => new Promise((r) => realSet(r, 0));

initAttach(); // once — wires 📎 + the file input exactly as app.js does

function installFakeClock() {
  const realClear = window.clearTimeout.bind(window);
  const timers = new Map(); // id -> {at, fn, ms}
  let now = 0;
  let seq = 0;
  window.setTimeout = (fn, ms) => {
    const id = ++seq;
    const d = Number(ms) || 0;
    timers.set(id, { at: now + d, fn, ms: d });
    return id;
  };
  window.clearTimeout = (id) => { timers.delete(id); };
  return {
    scheduled() { return [...timers.values()].map((t) => ({ due: t.at, delay: t.ms })); },
    async advance(ms) {
      const target = now + ms;
      for (;;) {
        let due = null;
        for (const [id, t] of timers) {
          if (t.at <= target && (!due || t.at < due[1].at)) due = [id, t];
        }
        if (!due) break;
        timers.delete(due[0]);
        now = Math.max(now, due[1].at);
        due[1].fn();
        await flush(); // let each fired callback's promise chain settle before the next
      }
      now = target;
      await flush();
    },
    restore() { window.setTimeout = realSet; window.clearTimeout = realClear; },
  };
}

function installFakeFetch() {
  const real = window.fetch;
  const net = {
    calls: [], // {path, opts, signal} — signal is what the abort tests read
    script: [], // per-call: {fail:"transport"|"500"} | {never:true} | {ok:true}
    die: false, // teardown mode: every later call rejects at once
    inflight: [],
    restore() { window.fetch = real; },
    rejectAll() {
      net.die = true;
      for (const f of net.inflight) f.reject(new Error("teardown"));
      net.inflight = [];
    },
  };
  window.fetch = (path, opts = {}) => {
    const call = { path, opts, signal: opts.signal || null };
    net.calls.push(call);
    const mode = net.die ? { fail: "transport" }
      : net.script.length > 1 ? net.script.shift()
      : (net.script[0] || { ok: true });
    return new Promise((resolve, reject) => {
      if (mode.never) {
        // A POST the server never answers (the stallforever profile): only
        // the caller's AbortSignal can end it — so the abort path is real.
        net.inflight.push({ call, reject });
        if (call.signal) {
          call.signal.addEventListener("abort", () => {
            reject(new DOMException("The user aborted a request.", "AbortError"));
          });
        }
        return;
      }
      if (mode.fail === "transport") reject(new Error("net::ERR_CONNECTION_RESET (fake)"));
      else if (mode.fail === "500") {
        resolve({ ok: false, status: 500, statusText: "Internal Server Error",
                  json: async () => ({ detail: "stub: upload failed (simulated)" }) });
      } else {
        resolve({ ok: true, status: 200,
                  json: async () => ({ id: mode.id || OK_ID, mime: "image/jpeg", size: 12 }) });
      }
    });
  };
  return net;
}

function photoFile(name = "photo.jpg", size = 12) {
  return new File([new Uint8Array(size).fill(7)], name, { type: "image/jpeg" });
}

// Fire the real change → onPick → gate → addChip → upload() chain.
async function pick(file) {
  Object.defineProperty(fileInput, "files", { configurable: true, value: [file] });
  fileInput.dispatchEvent(new Event("change"));
  await flush();
}

// End every test level: kill in-flight fakes, fire whatever backoff/abort
// timers are still armed (upload() loops terminate after MAX_AUTO_RETRIES),
// drop the chips, put the page's real fetch/clock back.
async function drain(clock, net) {
  net.rejectAll();
  await clock.advance(1e9);
  clearAttachments();
  net.restore();
  clock.restore();
}

test("attach: a failed upload KEEPS the chip, settled as tap-to-retry", async () => {
  const clock = installFakeClock();
  const net = installFakeFetch();
  try {
    net.script = [{ fail: "transport" }, { fail: "transport" }];
    await pick(photoFile());
    check("attach.a_first_attempt", net.calls.length === 1, `calls=${net.calls.length}`);
    const chip = bar.querySelector(".attach-chip");
    check("attach.a_pending_during_backoff",
          !!chip && chip.classList.contains("pending") && attachBusy() === true);
    await clock.advance(RETRY_BACKOFF_MS); // auto retry → second failure → settle
    check("attach.a_auto_retry_issued", net.calls.length === 2, `calls=${net.calls.length}`);
    // RED pre-fix: the catch removed the chip and the error line was dead code.
    check("attach.a_chip_kept", bar.contains(chip));
    check("attach.a_chip_not_pending", !chip.classList.contains("pending"));
    check("attach.a_chip_failed", chip.classList.contains("failed"));
    const txt = chip.textContent || "";
    check("attach.a_retry_label", txt.includes("upload failed") && txt.includes("retry"), txt);
    check("attach.a_not_sendable", attachmentsReady().length === 0);
    check("attach.a_unblocked", attachBusy() === false && attachBtn.disabled === false);
  } finally { await drain(clock, net); }
});

test("attach: the automatic retry lands the upload and completes the chip", async () => {
  const clock = installFakeClock();
  const net = installFakeFetch();
  try {
    net.script = [{ fail: "500" }, { ok: true }];
    await pick(photoFile());
    check("attach.b_first_failed", net.calls.length === 1);
    check("attach.b_still_pending", bar.querySelector(".attach-chip").classList.contains("pending"));
    await clock.advance(RETRY_BACKOFF_MS);
    check("attach.b_retry_issued", net.calls.length === 2);
    const chip = bar.querySelector(".attach-chip");
    check("attach.b_completed",
          !chip.classList.contains("pending") && attachmentsReady().length === 1);
    eq("attach.b_ready_id", attachmentsReady()[0].id, OK_ID);
    eq("attach.b_thumb_url", attachmentsReady()[0].url, `/media/${OK_ID}`);
    // CSP img-src 'self' contract: the thumb is same-origin /media/<id>, not blob:.
    check("attach.b_thumb_img", !!chip.querySelector('img[src="/media/' + OK_ID + '"]'));
    check("attach.b_idle", attachBusy() === false);
    // A landed attempt must not leave its deadline armed (it would kill a
    // later tap-retry before its time).
    check("attach.b_no_stray_deadline",
          !clock.scheduled().some((t) => t.delay === UPLOAD_TIMEOUT_MS));
  } finally { await drain(clock, net); }
});

test("attach: tap-to-retry re-POSTs the retained bytes", async () => {
  const clock = installFakeClock();
  const net = installFakeFetch();
  try {
    const file = photoFile("cam.jpg", 24);
    net.script = [{ fail: "transport" }, { fail: "500" }];
    await pick(file);
    await clock.advance(RETRY_BACKOFF_MS); // both auto attempts fail → settled chip
    const chip = bar.querySelector(".attach-chip");
    check("attach.c_settled_first", chip.classList.contains("failed"));
    net.script = [{ ok: true }];
    chip.click(); // the tap IS the retry affordance
    // upload() runs synchronously up to its first await: the re-POST, the
    // re-pend and the busy flip are observable before any flush.
    check("attach.c_reposted", net.calls.length === 3, `calls=${net.calls.length}`);
    const body = net.calls[2].opts.body;
    // The SAME retained File went back on the wire — bytes live as long as the chip.
    check("attach.c_same_retained_bytes",
          body === file && body.name === "cam.jpg" && body.size === 24);
    check("attach.c_busy_retrying", attachBusy() === true);
    check("attach.c_repended",
          chip.classList.contains("pending") && !chip.classList.contains("failed"));
    chip.click(); // a second tap mid-flight must not stack uploads
    check("attach.c_no_double_start", net.calls.length === 3, `calls=${net.calls.length}`);
    await flush(); // the scripted ok lands
    check("attach.c_completed",
          attachmentsReady().length === 1 && !chip.classList.contains("pending"));
    check("attach.c_label_cleared", !chip.querySelector(".attach-retry"));
    check("attach.c_idle_after", attachBusy() === false);
  } finally { await drain(clock, net); }
});

test("attach: the 150 s bound aborts the POST and feeds the retry, never a give-up", async () => {
  const clock = installFakeClock();
  const net = installFakeFetch();
  try {
    // The value is pinned HERE (evidence §6): the probe cannot discriminate
    // 150 s from 60 s or 250 s beyond bracketing (123.37 s, 200 s).
    eq("attach.d_bound_value", UPLOAD_TIMEOUT_MS, 150000);
    eq("attach.d_backoff_value", RETRY_BACKOFF_MS, 3000);
    eq("attach.d_auto_retries", MAX_AUTO_RETRIES, 1);
    net.script = [{ never: true }, { never: true }]; // the stallforever profile
    await pick(photoFile());
    const armed = clock.scheduled().filter((t) => t.delay === UPLOAD_TIMEOUT_MS);
    check("attach.d_deadline_armed_on_fetch", armed.length === 1,
          JSON.stringify(clock.scheduled()));
    const chip = bar.querySelector(".attach-chip");
    const sig1 = net.calls[0].signal;
    check("attach.d_signal_carried", !!sig1 && sig1.aborted === false);
    await clock.advance(UPLOAD_TIMEOUT_MS - 1);
    check("attach.d_not_early", sig1.aborted === false && attachBusy() === true);
    await clock.advance(1);
    check("attach.d_aborted_at_bound", sig1.aborted === true);
    // §3: the abort must enter the retry path, NOT a separate give-up settle.
    check("attach.d_abort_feeds_retry",
          chip.classList.contains("pending") && !chip.classList.contains("failed")
          && attachBusy() === true);
    check("attach.d_backoff_armed", clock.scheduled().some((t) => t.delay === RETRY_BACKOFF_MS));
    await clock.advance(RETRY_BACKOFF_MS);
    check("attach.d_retry_fetched", net.calls.length === 2);
    check("attach.d_retry_signal_fresh", !!net.calls[1].signal && net.calls[1].signal.aborted === false);
  } finally { await drain(clock, net); }
});

test("attach: the deadline re-arms per attempt — attempt 1 cannot spend attempt 2's budget", async () => {
  const clock = installFakeClock();
  const net = installFakeFetch();
  try {
    net.script = [{ never: true }, { never: true }];
    await pick(photoFile());
    await clock.advance(UPLOAD_TIMEOUT_MS); // attempt 1 dies at ITS bound
    await clock.advance(RETRY_BACKOFF_MS);  // retry re-issues with a fresh clock
    const sig2 = net.calls[1].signal;
    check("attach.e_second_inflight", net.calls.length === 2 && sig2.aborted === false);
    // A deadline shared across retries would be PAST here (150 s + 3 s since
    // the pick); a per-attempt one cannot be. This is the §4 proof obligation
    // the throttled probe structurally cannot cover.
    await clock.advance(UPLOAD_TIMEOUT_MS - 1);
    check("attach.e_budget_fresh", sig2.aborted === false && attachBusy() === true);
    await clock.advance(1); // attempt 2 dies at ITS OWN bound (pick + 153 + 150)
    check("attach.e_second_aborted", sig2.aborted === true);
    // Auto retries spent: the chip settles into tap-to-retry, bytes retained,
    // 📎/Send released (the ≤303 s hostage ceiling of evidence §6).
    const chip = bar.querySelector(".attach-chip");
    check("attach.e_settled_kept",
          !!chip && chip.classList.contains("failed") && !chip.classList.contains("pending"));
    check("attach.e_unblocked", attachBusy() === false && attachmentsReady().length === 0);
  } finally { await drain(clock, net); }
});

test("attach: ✕ on a settled failed chip still removes it deliberately", async () => {
  const clock = installFakeClock();
  const net = installFakeFetch();
  try {
    net.script = [{ fail: "transport" }, { fail: "transport" }];
    await pick(photoFile());
    await clock.advance(RETRY_BACKOFF_MS); // fail twice → settled failed chip
    const chip = bar.querySelector(".attach-chip");
    check("attach.f_failed_first", chip.classList.contains("failed"));
    chip.querySelector(".attach-x").click();
    await flush();
    check("attach.f_removed", !bar.contains(chip) && attachmentsReady().length === 0);
    check("attach.f_no_retry_after_x", net.calls.length === 2, `calls=${net.calls.length}`);
    chip.click(); // a stray tap on the detached node must not resurrect it
    await flush();
    check("attach.f_stays_gone",
          net.calls.length === 2 && bar.querySelector(".attach-chip") === null);
  } finally { await drain(clock, net); }
});
