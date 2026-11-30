/* codecopy.test.js — BK-056 Step 3: the Copy button's payload rule, both
   clipboard paths, and the ack.

   Drives the REAL codecopy.js against the REAL renderMd (marked + DOMPurify
   are suite.html's classic scripts), so payloads are byte-compared against
   what the splice ACTUALLY renders — a hand-built <pre> could drift from the
   product's shape. The corpus and its measured payloads live in
   scratch/plans/bk-056-notes.md (Fact 1/Fact 2, the S| lines).

   Stubs follow the tier precedents: swap, restore in finally (attach.test.js
   for fetch/clock; the same shape here for navigator.clipboard and
   document.execCommand). The fake clock captures codecopy's ack timer — a
   real 1200 ms timer per tap would burn the suite's virtual-time budget for
   no evidence. navigator.clipboard lives on Navigator.prototype, so the
   swap goes through defineProperty and the restore goes through delete. */

import { test, check, eq } from "./runner.js";
import { renderMd } from "./dom.js";
import { streamRender } from "./stream_md.js";
import { copyPayload, writeClipboard, wireCodeCopy, markCopied, ACK_MS } from "./codecopy.js";

// The ack is a GLYPH swap now (icon-only chip): "copy" at rest, "ok" while
// the ack stands, "none" when the chip markup is gone entirely.
const iconOf = (btn) =>
  btn.querySelector(".md-copy-ok") ? "ok" : btn.querySelector(".md-copy-i") ? "copy" : "none";

// One real macrotask settles the pending promise chain (attach.test.js).
const realSet = window.setTimeout.bind(window);
const flush = () => new Promise((r) => realSet(r, 0));

const hostWith = (md) => {
  const host = document.createElement("div");
  host.innerHTML = renderMd(md);
  return host;
};

function stubClipboard(mode) {
  // mode: "ok" | "reject" | "absent"
  const hadOwn = Object.prototype.hasOwnProperty.call(navigator, "clipboard");
  const before = Object.getOwnPropertyDescriptor(navigator, "clipboard");
  const calls = [];
  const stub = mode === "absent" ? undefined : {
    writeText: (t) => {
      calls.push(t);
      return mode === "reject" ? Promise.reject(new Error("denied (test)")) : Promise.resolve();
    },
  };
  Object.defineProperty(navigator, "clipboard", { configurable: true, writable: true, value: stub });
  return {
    calls,
    restore() {
      if (hadOwn) Object.defineProperty(navigator, "clipboard", before);
      else delete navigator.clipboard;
    },
  };
}

// Records every execCommand("copy") WITH the textarea value it saw — the
// textarea is still attached at execCommand time (legacyCopy removes it in
// its finally), so the fallback path's bytes are verifiable, not just its
// occurrence.
function installExecProbe() {
  const seen = [];
  document.execCommand = function (cmd) {
    const ta = document.querySelector("body > textarea");
    seen.push({ cmd, value: ta ? ta.value : null });
    return true;
  };
  return { seen, restore() { delete document.execCommand; } };
}

function installAckClock() {
  const real = { set: window.setTimeout, clear: window.clearTimeout };
  const armed = new Map(); // id -> { fn, ms }
  let seq = 0;
  window.setTimeout = (fn, ms) => { const id = ++seq; armed.set(id, { fn, ms }); return id; };
  window.clearTimeout = (id) => { armed.delete(id); };
  return {
    armed: () => [...armed.values()],
    fireAll() { for (const [id, t] of [...armed]) { armed.delete(id); t.fn(); } },
    restore() { window.setTimeout = real.set; window.clearTimeout = real.clear; },
  };
}

/* ---- payload rule (notes Fact 2) ---------------------------------------- */

// [name, markdown in, expected clipboard payload] — expected values are the
// notes' measured S| payload= strings, i.e. what is ON SCREEN minus marked's
// one block terminator.
const PAYLOAD_CASES = [
  ["F1 plain fence", "```\nhello world\n```", "hello world"],
  ["F2 language class ignored", "```python\ndef f():\n    return 1\n```", "def f():\n    return 1"],
  ["F3 tilde fence", "~~~\ntilde fence\n~~~", "tilde fence"],
  ["F4 tilde fence + language", "~~~ruby\nputs 1\n~~~", "puts 1"],
  ["F5 indented code block", "para\n\n    a\n      b\n", "a\n  b"],
  ["F6 entities decode once, never re-marked",
    "```\nA & B < tag </pre> &amp; \"q\"\n```", "A & B < tag </pre> &amp; \"q\""],
  ["F7 empty fence copies the empty string", "```\n```", ""],
  ["F8 typed trailing blank eaten by marked on display", "```\nfoo\n\n```", "foo"],
  ["F10 tilde text inside a backtick fence", "```\n~~~\ninner\n```", "~~~\ninner"],
  ["F12 script tag as text", "```\n<script>alert(1)</script>\n```", "<script>alert(1)</script>"],
];

test("codecopy: copyPayload strips exactly marked's one block terminator", () => {
  for (const [name, src, want] of PAYLOAD_CASES) {
    const pre = hostWith(src).querySelector("pre");
    eq(`payload: ${name}`, copyPayload(pre), want);
  }
  // The blank-line case carries the rule's WHY: the rule REMOVES the block
  // terminator marked always leaves inside <code>; it does NOT undo an
  // append. "foo\n\n" on screen ends with the terminator AND a visible
  // blank line — stripping more would delete content the reader can see.
  const f9 = hostWith("```\nfoo\n\n\n```").querySelector("pre");
  const got9 = copyPayload(f9);
  check("payload: F9 a blank line that survived to the screen is COPIED — the rule removes marked's block terminator, it does NOT undo an append",
    got9 === "foo\n",
    `got ${JSON.stringify(got9)} want "foo\\n" — textContent "foo\\n\\n" ends with the terminator PLUS a visible blank line; strip-one is the whole rule (notes Fact 2), stripping more deletes on-screen content and is a bug`);
  const f11 = hostWith("text\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n```\ncode\n```");
  eq("payload: F11 beside a table the code payload is still just the fence", copyPayload(f11.querySelector("pre")), "code");
  check("payload: F11 the code wrap and the table wrap coexist",
    f11.querySelectorAll(".md-code-wrap").length === 1 && f11.querySelectorAll(".md-table-wrap").length === 1);
  // The rule's "only when present" half, on synthetic textContent no render
  // produces — copyPayload must not eat a byte when there is no terminator.
  const bare = document.createElement("pre");
  bare.textContent = "x";
  eq("payload: textContent without a trailing newline passes through untouched", copyPayload(bare), "x");
  bare.textContent = "x\n\n";
  eq("payload: two trailing newlines lose exactly one", copyPayload(bare), "x\n");
});

test("codecopy: the spliced shape the handler reads (button → nextElementSibling pre)", () => {
  const btn = hostWith("```\nx\n```").querySelector(".md-copy");
  check("shape: the button's nextElementSibling is the <pre>",
    !!btn && !!btn.nextElementSibling && btn.nextElementSibling.tagName === "PRE");
  eq("shape: the spliced button carries type=\"button\" (no form submit)",
    btn ? btn.getAttribute("type") : null, "button");
});

/* ---- handler: tap → clipboard bytes, inside the gesture, with ack -------- */

test("codecopy: a tap copies the fence bytes, acks the glyph and announces", async () => {
  wireCodeCopy();
  wireCodeCopy(); // re-wiring must be a no-op: same listener fn, addEventListener dedupes
  const host = hostWith("```py\ndef f():\n    return 1\n```");
  document.body.appendChild(host); // detached trees never bubble to document
  const clock = installAckClock();
  const clip = stubClipboard("ok");
  try {
    const sr = document.getElementById("sr-status");
    sr.textContent = "";
    const btn = host.querySelector(".md-copy");
    btn.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    // Synchronous BEFORE any await: the copy must be ENTERED inside the
    // tap's gesture (user activation) — and a double-wired listener would
    // read 2 calls here, which is what the double wireCodeCopy() above is for.
    check("tap: writeText entered synchronously inside the click dispatch, exactly once",
      clip.calls.length === 1,
      `calls=${clip.calls.length} — an await before writeText loses user activation (trace_copy.js rule); 2 means the second wireCodeCopy() stacked a listener`);
    eq("tap: the captured bytes are the fence content, terminator stripped", clip.calls[0], "def f():\n    return 1");
    await flush();
    eq("tap: the glyph swaps to the check ack", iconOf(btn), "ok");
    eq("tap: the screen-reader live region announces the copy", sr.textContent, "Copied code to clipboard");
    const armed = clock.armed();
    check("tap: exactly one revert timer, armed at the exported ACK_MS",
      armed.length === 1 && armed[0].ms === ACK_MS, JSON.stringify(armed.map((t) => t.ms)));
    eq("the ack window is the plan's 1.2 s (value pinned here)", ACK_MS, 1200);
    clock.fireAll();
    eq("tap: the revert puts the copy glyph back on the same button", iconOf(btn), "copy");
  } finally {
    clock.fireAll(); clock.restore(); clip.restore(); host.remove();
  }
});

test("codecopy: tap-spam re-arms the ack timer, never stacks it", async () => {
  wireCodeCopy();
  const host = hostWith("```\nspam\n```");
  document.body.appendChild(host);
  const clock = installAckClock();
  const clip = stubClipboard("ok");
  try {
    const btn = host.querySelector(".md-copy");
    btn.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await flush();
    btn.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await flush();
    eq("spam: each tap copies on its own (two taps, two writes)", clip.calls.length, 2);
    const armed = clock.armed();
    check("spam: one live timer, not one per tap (clearTimeout re-arm)",
      armed.length === 1, JSON.stringify(armed.map((t) => t.ms)));
    eq("spam: the glyph still shows the ack between taps", iconOf(btn), "ok");
    clock.fireAll();
    eq("spam: one revert returns the glyph to the copy icon", iconOf(btn), "copy");
  } finally {
    clock.fireAll(); clock.restore(); clip.restore(); host.remove();
  }
});

test("codecopy: a writeText rejection falls back to textarea + execCommand", async () => {
  wireCodeCopy();
  const host = hostWith("```\nlegacy bytes\n```");
  document.body.appendChild(host);
  const clock = installAckClock();
  const clip = stubClipboard("reject");
  const exec = installExecProbe();
  try {
    const btn = host.querySelector(".md-copy");
    btn.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await flush();
    eq("fallback: writeText was tried first", clip.calls.length, 1);
    check("fallback: execCommand(\"copy\") ran once on the rejection path",
      exec.seen.length === 1 && exec.seen[0].cmd === "copy", JSON.stringify(exec.seen.map((e) => e.cmd)));
    eq("fallback: the textarea carried the exact payload bytes",
      exec.seen[0] ? exec.seen[0].value : null, "legacy bytes");
    eq("fallback: the ack still fires — both paths are a copy", iconOf(btn), "ok");
    eq("fallback: the announce still fires", document.getElementById("sr-status").textContent, "Copied code to clipboard");
    check("fallback: the textarea is removed after the copy", !document.querySelector("body > textarea"));
  } finally {
    clock.fireAll(); clock.restore(); clip.restore(); exec.restore(); host.remove();
  }
});

test("codecopy: writeClipboard resolves which path ran (clipboard | legacy)", async () => {
  let clip = stubClipboard("ok");
  let path = await writeClipboard("alpha");
  check("writeClipboard: resolves \"clipboard\" when writeText resolves",
    path === "clipboard" && clip.calls[0] === "alpha", `path=${path} text=${JSON.stringify(clip.calls[0])}`);
  clip.restore();

  clip = stubClipboard("reject");
  let exec = installExecProbe();
  path = await writeClipboard("beta");
  check("writeClipboard: a writeText rejection runs execCommand and resolves \"legacy\"",
    path === "legacy" && exec.seen.length === 1 && exec.seen[0].value === "beta",
    `path=${path} seen=${JSON.stringify(exec.seen)}`);
  exec.restore(); clip.restore();

  clip = stubClipboard("absent");
  exec = installExecProbe();
  path = await writeClipboard("gamma");
  check("writeClipboard: an absent navigator.clipboard goes straight to execCommand, resolves \"legacy\"",
    path === "legacy" && exec.seen.length === 1 && exec.seen[0].value === "gamma",
    `path=${path} seen=${JSON.stringify(exec.seen)}`);
  exec.restore(); clip.restore();
});

test("codecopy: an empty fence copies \"\" and acks (cleric direction — no skip branch)", async () => {
  wireCodeCopy();
  // marked renders an empty fence with textContent "\n" (notes Fact 2) →
  // payload "". The ack is the only proof the tap registered; a skip would
  // read as a dead button.
  const host = hostWith("```\n```");
  document.body.appendChild(host);
  const clock = installAckClock();
  const clip = stubClipboard("ok");
  try {
    const btn = host.querySelector(".md-copy");
    btn.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await flush();
    eq("empty: writeText called once with the empty string", clip.calls, [""]);
    eq("empty: the glyph swaps to the ack anyway", iconOf(btn), "ok");
    eq("empty: the announce fires anyway", document.getElementById("sr-status").textContent, "Copied code to clipboard");
  } finally {
    clock.fireAll(); clock.restore(); clip.restore(); host.remove();
  }
});

test("codecopy: clicks outside a .md-copy do nothing", async () => {
  wireCodeCopy();
  const host = hostWith("lead para\n\n```\nnope\n```");
  document.body.appendChild(host);
  const clip = stubClipboard("ok");
  try {
    const sr = document.getElementById("sr-status");
    sr.textContent = "sentinel";
    host.querySelector("p").dispatchEvent(new MouseEvent("click", { bubbles: true }));
    host.querySelector("pre").dispatchEvent(new MouseEvent("click", { bubbles: true }));
    host.querySelector("code").dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await flush();
    eq("outside: a p / pre / code tap never touches the clipboard", clip.calls, []);
    eq("outside: the live region is untouched", sr.textContent, "sentinel");
  } finally {
    clip.restore(); host.remove();
  }
});

// The handler's other half of "fails closed": it copies ONLY when the button's
// nextElementSibling is a real <pre> (the shape renderMd splices). Without the
// tagName guard a widened selector — `closest("button.md-copy, pre")`, the
// shape a reviewer reaches for — copies the prose a reader tapped; the guard
// alone is what turns that open into a close (plant G, 2026-11-20), so it gets
// its own check or a later edit can drop it with the tier green.
test("codecopy: a .md-copy without a <pre> sibling stays inert (shape guard)", async () => {
  wireCodeCopy();
  const clip = stubClipboard("ok");
  const host = document.createElement("div");
  const withNoSibling = document.createElement("button");
  withNoSibling.type = "button";
  withNoSibling.className = "md-copy";
  withNoSibling.textContent = "Copy";
  const withProse = withNoSibling.cloneNode(true);
  const prose = document.createElement("div");
  prose.textContent = "not code";
  host.append(withNoSibling, withProse, prose);
  document.body.appendChild(host);
  // The "never acks" half is a NO-CHANGE check on the stand-ins' content: the
  // ack is a glyph swap (markCopied rewrites innerHTML), so anything written
  // into a stray button — ack or otherwise — reddens this.
  const restHtml = [withNoSibling.innerHTML, withProse.innerHTML];
  try {
    withNoSibling.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await flush();
    eq("shape-drift: a button with no next sibling copies nothing", clip.calls, []);
    withProse.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await flush();
    eq("shape-drift: a button whose sibling is not a <pre> copies nothing", clip.calls, []);
    eq("shape-drift: neither stray button acks (no copy ever happened)",
      [withNoSibling.innerHTML, withProse.innerHTML], restHtml);
  } finally {
    clip.restore(); host.remove();
  }
});

test("codecopy: the button is type=button — a tap never submits a surrounding form", async () => {
  wireCodeCopy();
  const form = document.createElement("form");
  const host = hostWith("```\nfoo\n```");
  form.appendChild(host);
  document.body.appendChild(form);
  const clock = installAckClock();
  const clip = stubClipboard("ok");
  try {
    let submitted = 0;
    form.addEventListener("submit", (e) => { e.preventDefault(); submitted += 1; });
    host.querySelector(".md-copy").dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await flush();
    check("form: the Copy tap fired no submit event (type=\"button\" spliced)",
      submitted === 0, `submitted=${submitted} — a submit-typed button would double-post the chat form on every copy`);
  } finally {
    clock.fireAll(); clock.restore(); clip.restore(); form.remove();
  }
});

test("codecopy: the ack glyph under a morph frame (notes Fact 7 — asserted, not fixed)", () => {
  const md = document.createElement("div");
  streamRender(md, "```py\nab");
  const btn = md.querySelector(".md-copy");
  check("fact7: the first frame renders the button", !!btn);
  markCopied(btn); // a mid-stream ack, exactly as the handler sets it
  streamRender(md, "```py\nabc"); // a frame that GROWS the block
  check("fact7: a growing frame keeps the button node by identity (no churn)",
    md.querySelector(".md-copy") === btn);
  check("fact7: a growing frame resets the ack to the copy glyph — BY DESIGN, not a bug to fix",
    iconOf(btn) === "copy",
    `got ${iconOf(btn)} — streamRender diffs against the PREVIOUS FRAME's serialization, not the live DOM, so the morph replaces the live check glyph with the fresh copy glyph; the ack is a tap acknowledgement, never state that survives a re-render, and the resting glyph is correct (notes Fact 7)`);
  markCopied(btn);
  streamRender(md, "```py\nabc\n"); // a frame whose serialization is UNCHANGED → the node is skipped whole
  check("fact7: an unchanged frame leaves the ack standing on the same node",
    iconOf(btn) === "ok" && md.querySelector(".md-copy") === btn);
});

/* ---- streaming safety (Step 4, criterion 3) ------------------------------

   The button rides INSIDE the morph'd render output (decision 1), so BK-028's
   morph is what must keep it sane: exactly one per <pre> at every frame, the
   same objects frame after frame, and a payload that tracks the block as it
   grows. The frames below replay notes Fact 3's B1/B2/B3 probes against the
   REAL streamRender + splice — per-frame violations accumulate into arrays
   and report as one check per rule (the stream_md.test.js shape: one FAIL
   names every offending frame). */

// The per-frame wrap shape, as measured at rest (notes Fact 3): the <pre>
// sits in a top-level .md-code-wrap whose first child is the button,
// adjacent to the pre — the exact shape the delegated handler reads.
const wrapShapeOk = (p, root) => {
  const w = p.parentElement;
  if (!w || w.className !== "md-code-wrap" || w.parentElement !== root) return false;
  const b = w.firstElementChild;
  return w.children.length === 2 && !!b && b.tagName === "BUTTON" &&
    b.classList.contains("md-copy") && b.getAttribute("type") === "button" &&
    b.nextElementSibling === p;
};

const countsAt = (md) =>
  [md.querySelectorAll(".md-code-wrap").length, md.querySelectorAll(".md-copy").length,
   md.querySelectorAll("pre").length].join("/");

test("codecopy stream: one button per <pre> at EVERY frame, identity-stable while the code grows", () => {
  const raw = "Here is code:\n\n```py\ndef f():\n    return 42\n```\n\nDone.";
  const md = document.createElement("div");
  let pre0 = null, btn0 = null, code0 = null, txt0 = null;
  const stack = [], shape = [], ident = [], grow = [];
  let prevLen = -1, prevPay = null;
  for (let n = 1; n <= raw.length; n++) {
    streamRender(md, raw.slice(0, n));
    const pres = Array.from(md.querySelectorAll("pre"));
    const btns = md.querySelectorAll(".md-copy").length;
    const wraps = md.querySelectorAll(".md-code-wrap").length;
    if (wraps !== pres.length || btns !== pres.length)
      stack.push(`n=${n} wraps/btns/pres=${countsAt(md)}`);
    for (const p of pres) if (!wrapShapeOk(p, md)) shape.push(`n=${n}`);
    if (pres.length && !pre0) { // the FIRST frame that shows a pre — decision 3: the button is already there
      pre0 = pres[0];
      btn0 = pre0.parentElement.firstElementChild;
      code0 = pre0.querySelector("code");
      txt0 = code0 ? code0.firstChild : null;
    }
    if (pre0) {
      if (pres[0] !== pre0 || md.querySelector(".md-copy") !== btn0 ||
          pre0.querySelector("code") !== code0 || !code0 || code0.firstChild !== txt0)
        ident.push(`n=${n}`);
      // The text half of "grows, never re-types", measured: marked leaves the
      // block's terminating "\n" at the END of the code text on EVERY frame, so
      // the RAW text node is not prefix-continuous while it grows — "d\n" ->
      // "de\n" is deleteData(1,1)+appendData("e\n") on the same node, and the
      // first content frame ("\n" -> "d\n") re-seeds the whole node. Assert the
      // prefix on the PAYLOAD (one terminator stripped) instead: it IS
      // prefix-monotone on the correct product, while a raw startsWith() goes
      // red at n=22. A whole-node re-type is already ruled out by BK-028's
      // range-survival check (a reseed collapses the range — measured); this
      // adds the per-frame payload continuity (no earlier content rewritten)
      // plus non-decreasing length.
      const len = txt0 ? txt0.data.length : -1;
      const pay = txt0 ? copyPayload(pre0) : "";
      if (len < prevLen) grow.push(`n=${n}: length ${prevLen}->${len}`);
      if (prevPay !== null && !pay.startsWith(prevPay))
        grow.push(`n=${n}: ${JSON.stringify(prevPay)} -> ${JSON.stringify(pay)}`);
      prevLen = len;
      prevPay = pay;
    }
  }
  streamRender(md, raw, true);
  check("stream: every frame carries exactly ONE .md-code-wrap and ONE .md-copy per <pre> (no stacking)",
    stack.length === 0, `stacking at ${stack.length} frame(s): ${stack.slice(0, 3).join("; ")}`);
  check("stream: every frame keeps the splice shape (top-level wrap, type=button first child, button adjacent to its pre)",
    shape.length === 0, `shape broken at ${shape.slice(0, 3).join("; ")}`);
  check("stream: the <pre>, .md-copy, <code> and code text node are the SAME objects through every frame (no churn)",
    ident.length === 0, `identity lost at ${ident.slice(0, 3).join("; ")}`);
  check("stream: the block's text only ever GROWS — payload prefix-monotone, length non-decreasing (behavior-level no-re-type/jump proxy)",
    grow.length === 0, grow.slice(0, 3).join("; "));
  check("stream: the button exists on the FIRST frame that shows a <pre> (decision 3 — shows as the block renders)",
    !!btn0 && btn0.classList.contains("md-copy"));
  eq("stream: the final payload is the full fence content byte-for-byte",
    copyPayload(pre0), "def f():\n    return 42");
});

test("codecopy stream: a mid-stream tap copies the block rendered SO FAR; the final tap the full fence", async () => {
  wireCodeCopy();
  const raw = "Here is code:\n\n```py\ndef f():\n    return 42\n```\n\nDone.";
  const mid = raw.indexOf("42") + 1; // prefix ends "...return 4" — fence still OPEN
  const md = document.createElement("div");
  document.body.appendChild(md); // detached trees never bubble to document
  const clock = installAckClock();
  const clip = stubClipboard("ok");
  try {
    for (let n = 1; n <= mid; n++) streamRender(md, raw.slice(0, n));
    const btn = md.querySelector(".md-copy");
    check("midstream: the open block already carries exactly one button",
      md.querySelectorAll(".md-copy").length === 1 && !!btn);
    btn.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    eq("midstream: the tap's payload is the block as rendered SO FAR, byte-exact (notes B1-f7)",
      clip.calls, ["def f():\n    return 4"]);
    await flush();
    eq("midstream: the ack shows", iconOf(btn), "ok");
    streamRender(md, raw.slice(0, mid + 1)); // the NEXT GROWING FRAME
    check("midstream: the growing frame keeps the tapped button by identity (Fact 7)",
      md.querySelector(".md-copy") === btn);
    eq("midstream: the growing frame RESETS the glyph to the copy icon — by design (Fact 7: streamRender diffs against the previous frame's serialization, not the live DOM), never a standing state to assert",
      iconOf(btn), "copy");
    for (let n = mid + 2; n <= raw.length; n++) streamRender(md, raw.slice(0, n));
    streamRender(md, raw, true);
    btn.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    eq("midstream: after the final render the payload is the FULL fence content, byte-exact (notes B1-final)",
      clip.calls[1], "def f():\n    return 42");
    check("midstream: one and the same button node from the open block to the finalized one",
      md.querySelector(".md-copy") === btn && btn.nextElementSibling === md.querySelector("pre"));
  } finally {
    clock.fireAll(); clock.restore(); clip.restore(); md.remove();
  }
});

test("codecopy stream: finalize over a partial (unterminated-fence) block — one button, right payload", async () => {
  wireCodeCopy();
  const raw = "intro\n\n```\npartial code"; // the stream ENDS mid-fence (notes B2)
  const md = document.createElement("div");
  document.body.appendChild(md);
  const clock = installAckClock();
  const clip = stubClipboard("ok");
  try {
    for (let n = 1; n < raw.length; n++) streamRender(md, raw.slice(0, n));
    const btnMid = md.querySelector(".md-copy");
    streamRender(md, raw, true); // the finalize the run does when the stream dies mid-block
    check("partial: the finalized bubble shows exactly one wrap/button for the unterminated fence",
      countsAt(md) === "1/1/1", countsAt(md));
    check("partial: it is the SAME button that streamed in — the finalize morphs, it does not re-type",
      md.querySelector(".md-copy") === btnMid);
    check("partial: the splice shape survives the finalize (type=button, adjacent pre)",
      wrapShapeOk(md.querySelector("pre"), md));
    btnMid.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    eq("partial: the tap copies the rendered text under the same payload rule (notes B2)",
      clip.calls, ["partial code"]);
  } finally {
    clock.fireAll(); clock.restore(); clip.restore(); md.remove();
  }
});

test("codecopy stream: a second block arriving never disturbs the first block's button", () => {
  const raw = "```\nfirst\n```\n\nmid\n\n```\nsecond\n```";
  const md = document.createElement("div");
  let pre1 = null, btn1 = null, code1 = null;
  const stack = [], ident = [];
  for (let n = 1; n <= raw.length; n++) {
    streamRender(md, raw.slice(0, n));
    const pres = Array.from(md.querySelectorAll("pre"));
    if (md.querySelectorAll(".md-code-wrap").length !== pres.length ||
        md.querySelectorAll(".md-copy").length !== pres.length)
      stack.push(`n=${n} ${countsAt(md)}`);
    if (pres.length && !pre1) { pre1 = pres[0]; btn1 = md.querySelector(".md-copy"); code1 = pre1.querySelector("code"); }
    if (pre1 && (pres[0] !== pre1 || md.querySelectorAll(".md-copy")[0] !== btn1 ||
                 pre1.querySelector("code") !== code1))
      ident.push(`n=${n}`);
  }
  streamRender(md, raw, true);
  const pres = Array.from(md.querySelectorAll("pre"));
  check("two blocks: every frame keeps one wrap AND one button per <pre> (2/2/2 once block two lands, no stacking)",
    stack.length === 0 && countsAt(md) === "2/2/2", `frames ${stack.slice(0, 3).join("; ")}; end ${countsAt(md)}`);
  check("two blocks: block one's <pre>/.md-copy/<code> are untouched while block two arrives",
    ident.length === 0, `identity lost at ${ident.slice(0, 3).join("; ")}`);
  check("two blocks: each <pre> rides its OWN top-level wrap (no shared or nested wrap)",
    pres.length === 2 && pres[0].parentElement !== pres[1].parentElement &&
      pres.every((p) => wrapShapeOk(p, md)));
  eq("two blocks: the payloads stay per-block (\"first\" / \"second\")",
    pres.map((p) => copyPayload(p)), ["first", "second"]);
});
