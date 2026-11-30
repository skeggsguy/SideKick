/* picker.test.js — the effort picker (picker.js), effort-areas plan step 4.

   Drives the REAL wirePicker() against a detached <select> carrying
   index.html's options (test_effort.py pins that list against the harness's
   EFFORTS) and a health promise the test controls — resolved, rejected or
   left pending. The rules:
   - a saved pick wins, and survives whatever health says;
   - no saved pick: no level shown and chatChoice() sends NO effort until
     health answers, then the server's chat_effort — never saved, so the
     device keeps following the server's chat area;
   - health failing leaves it sending no effort (the server's area applies);
   - a user pick is saved and beats a late health answer;
   - Sonnet: revealed only by `sonnet: true`; a saved Sonnet on a host
     without a key drops back to the server's level and forgets the save.

   localStorage is the tier page's real storage: each test snapshots the
   "effort" key and restores it in finally. */

import { test, check, eq } from "./runner.js";
import { chatChoice, wirePicker } from "./picker.js";

const OPTIONS = ["low", "medium", "high", "max", "sonnet"];

function makeSelect() {
  const sel = document.createElement("select");
  for (const v of OPTIONS) {
    const o = document.createElement("option");
    o.value = v;
    o.textContent = v;
    if (v === "sonnet") o.hidden = true;
    sel.appendChild(o);
  }
  return sel;
}

const deferred = () => {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
};

const stored = () => localStorage.getItem("effort");

async function withSaved(value, fn) {
  const before = stored();
  if (value === null) localStorage.removeItem("effort");
  else localStorage.setItem("effort", value);
  try { await fn(); } finally {
    if (before === null) localStorage.removeItem("effort");
    else localStorage.setItem("effort", before);
  }
}

const pick = (sel, v) => {
  sel.value = v;
  sel.dispatchEvent(new Event("change"));
};

test("picker: a fresh device sends no effort until health names the chat area", () =>
  withSaved(null, async () => {
    const sel = makeSelect();
    const h = deferred();
    const settled = wirePicker(sel, h.promise);
    eq("picker.fresh.pending.choice", chatChoice(), {});
    eq("picker.fresh.pending.shown", sel.selectedIndex, -1);
    h.resolve({ ok: true, sonnet: false, chat_effort: "high" });
    await settled;
    eq("picker.fresh.value", sel.value, "high");
    eq("picker.fresh.choice", chatChoice(), { effort: "high" });
    eq("picker.fresh.not_saved", stored(), null);
  }));

test("picker: the server's chat area can be max", () =>
  withSaved(null, async () => {
    const sel = makeSelect();
    await wirePicker(sel, Promise.resolve({ sonnet: false, chat_effort: "max" }));
    eq("picker.area_max.choice", chatChoice(), { effort: "max" });
  }));

test("picker: health failing leaves the server's area in charge (no effort sent)", () =>
  withSaved(null, async () => {
    const sel = makeSelect();
    await wirePicker(sel, Promise.reject(new Error("offline (test)")));
    eq("picker.fail.choice", chatChoice(), {});
    eq("picker.fail.shown", sel.selectedIndex, -1);
    check("picker.fail.sonnet_hidden", sel.querySelector('option[value="sonnet"]').hidden);
    eq("picker.fail.not_saved", stored(), null);
  }));

test("picker: an unknown chat_effort from health is not invented into a level", () =>
  withSaved(null, async () => {
    const sel = makeSelect();
    await wirePicker(sel, Promise.resolve({ sonnet: false, chat_effort: "turbo" }));
    eq("picker.bad_area.choice", chatChoice(), {});
  }));

test("picker: a saved pick wins over the server's chat area", () =>
  withSaved("low", async () => {
    const sel = makeSelect();
    const h = deferred();
    const settled = wirePicker(sel, h.promise);
    eq("picker.saved.pending.choice", chatChoice(), { effort: "low" });
    h.resolve({ sonnet: false, chat_effort: "high" });
    await settled;
    eq("picker.saved.value", sel.value, "low");
    eq("picker.saved.choice", chatChoice(), { effort: "low" });
    eq("picker.saved.kept", stored(), "low");
  }));

test("picker: an unknown saved value counts as no saved pick", () =>
  withSaved("turbo", async () => {
    const sel = makeSelect();
    const h = deferred();
    const settled = wirePicker(sel, h.promise);
    eq("picker.stale.pending.choice", chatChoice(), {});
    h.resolve({ sonnet: false, chat_effort: "medium" });
    await settled;
    eq("picker.stale.choice", chatChoice(), { effort: "medium" });
  }));

test("picker: picking Max sends effort max and is saved", () =>
  withSaved(null, async () => {
    const sel = makeSelect();
    await wirePicker(sel, Promise.resolve({ sonnet: false, chat_effort: "high" }));
    pick(sel, "max");
    eq("picker.max.choice", chatChoice(), { effort: "max" });
    eq("picker.max.saved", stored(), "max");
  }));

test("picker: a pick made while health is in flight beats the late answer", () =>
  withSaved(null, async () => {
    const sel = makeSelect();
    const h = deferred();
    const settled = wirePicker(sel, h.promise);
    pick(sel, "medium");
    h.resolve({ sonnet: false, chat_effort: "high" });
    await settled;
    eq("picker.race.value", sel.value, "medium");
    eq("picker.race.saved", stored(), "medium");
  }));

test("picker: Sonnet is revealed by a keyed host and rides `model`", () =>
  withSaved("sonnet", async () => {
    const sel = makeSelect();
    await wirePicker(sel, Promise.resolve({ sonnet: true, chat_effort: "high" }));
    check("picker.sonnet.revealed", !sel.querySelector('option[value="sonnet"]').hidden);
    eq("picker.sonnet.choice", chatChoice(), { model: "sonnet" });
    eq("picker.sonnet.kept", stored(), "sonnet");
  }));

test("picker: a fresh device on a keyed host still starts on the chat area", () =>
  withSaved(null, async () => {
    const sel = makeSelect();
    await wirePicker(sel, Promise.resolve({ sonnet: true, chat_effort: "high" }));
    eq("picker.keyed_fresh.choice", chatChoice(), { effort: "high" });
  }));

test("picker: a saved Sonnet without a key falls back to the server's level", () =>
  withSaved("sonnet", async () => {
    const sel = makeSelect();
    await wirePicker(sel, Promise.resolve({ sonnet: false, chat_effort: "high" }));
    check("picker.nokey.hidden", sel.querySelector('option[value="sonnet"]').hidden);
    eq("picker.nokey.choice", chatChoice(), { effort: "high" });
    eq("picker.nokey.forgotten", stored(), null);
  }));

test("picker: a saved Sonnet with health down sends nothing but is kept for next load", () =>
  withSaved("sonnet", async () => {
    const sel = makeSelect();
    await wirePicker(sel, Promise.reject(new Error("offline (test)")));
    eq("picker.sonnet_fail.choice", chatChoice(), {});
    eq("picker.sonnet_fail.kept", stored(), "sonnet");
  }));
