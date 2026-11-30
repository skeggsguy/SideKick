#!/opt/homebrew/bin/python3
"""Suite `bgstop` — BK-057: a scheduled run is user-stoppable end-to-end,
against the REAL gateway + the REAL Orchestrator (bgstop_server.py: create_app
over a scratch DB, fire-now via the real POST /api/triggers/{id}/fire,
ephemeral port — never agentd's 8787).

Scenarios, one pass per engine (row names byte-identic to step 1's red
baseline record, which measured the SAME checks failing pre-fix):

  baseline   fire-now -> open the run's chat mid-run -> the three facts that
             were RED pre-fix and are GREEN now: the composer arms Stop while
             the scheduled run is on screen; a send into a live bg session is
             refused only while the run lives (or Stop is armed); POST
             /api/chat/<sid>/stop answers 202.
  stop       the plan's end-to-end: fire -> open the chat on TWO pages ->
             both composers read Stop -> press on one -> the stop route 202s;
             the run is evicted (bg_live gone); BOTH pages see exactly one
             run_done on their /api/events stream (the broadcaster's
             exactly-one-sink rule, no duplicate terminal); both composers
             return to Send with no reload; the runs row reads `cancelled`
             (scratch DB read); the session frees (a send is no longer 409).
  defer      fire with a "DEFER" playbook -> wait until the run is INSIDE its
             silent tool -> press Stop -> 202 but the run keeps running (a
             cancel mid-tool would strand the side effect without its history
             or audit row); it ends only once add_step has persisted the
             step: tool_use AND tool_result both in `messages`, the row still
             `cancelled`, one run_done.

Exit is honestly 0 when every scenario passes on the fixed tree (the suite is
registered in run_probe.py's SUITES with the MIN_ROWS floor of the both-engine
green run).

Run standalone (needs Playwright, so /opt/homebrew/bin/python3):
  /opt/homebrew/bin/python3 tests/fixtures/smoothness/bgstop.py [--engines=webkit] [--webui=DIR] [--scenario=NAME]
Evidence: redirect the whole run
  ... > scratch/backlog/evidence/bk-057-green.txt 2>&1"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request

import common

ROWS = common.Rows()
BASE = ""
ORIGIN = ""  # BASE without the trailing slash — what require_same_origin compares to Host
PwTimeout = TimeoutError  # rebound to Playwright's TimeoutError in main()

# The probe server's one trigger row ships with this playbook; the defer
# scenario swaps it for a DEFER-shaped one and restores it before it exits.
DEFAULT_PROMPT = (
    "Probe job: stream slowly so the BK-057 probe can open the run's chat "
    "mid-run."
)
DEFER_PROMPT = "Probe job: DEFER shape — speak a lead, run the long tool, stop only after the step persists."


def check(name, ok, detail=None):
    return ROWS.check(name, ok, detail)


def api(method, path, body=None, keep_stream=False):
    """urllib against the probe server only. POSTs MUST carry Origin — the
    same-origin guard (gateway/security.py) 403s state-changing requests
    without it (GETs no-op through). keep_stream: a 200 /api/chat IS an SSE
    stream — never parse it (json.load there blocks until timeout)."""
    data = json.dumps(body).encode() if body is not None else None
    rq = urllib.request.Request(BASE + path, data=data, method=method,
                                headers={"Origin": ORIGIN, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(rq, timeout=10) as r:
            if keep_stream and r.status == 200:
                return r.status, None
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")[:300]
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw


MODE = "(document.querySelector('#chat-send').dataset.mode || 'send')"
def mode(p): return p.evaluate(MODE)
def open_chat(p, s): p.evaluate("(s) => document.dispatchEvent(new CustomEvent('open-session', { detail: s }))", s)
def page_sid(p): return p.evaluate("import('/state.js').then((m) => m.ui.sessionId)")

# Captures every /api/events frame the page receives as [type, session_id].
# The frames are plain `data:` JSON (routes/_sse.py), so one "message" listener
# on the wrapped EventSource sees them all; the suite reads window.__esEvts.
# Without this, "exactly one run_done" cannot be told apart from "no sink got
# it" — the DOM alone looks identical for both.
ESWRAP = """
window.__esEvts = [];
(() => {
  const ES = window.EventSource;
  window.EventSource = class extends ES {
    constructor(url, opts) {
      super(url, opts);
      this.addEventListener("message", (e) => {
        let d = null;
        try { d = JSON.parse(e.data); } catch (err) { return; }
        window.__esEvts.push([d.type || "message", d.session_id || null]);
      });
    }
  };
})();
"""


def device(b, inits=()):
    # service_workers="block": once /sw.js controls the page, headless WebKit
    # never answers page.evaluate (it hangs). The worker is not under test.
    ctx = b.new_context(viewport={"width": 390, "height": 844}, service_workers="block")
    for js in inits:
        ctx.add_init_script(js)
    p = ctx.new_page(); errs = []
    p.on("pageerror", lambda e: errs.append(str(e)))
    p.on("console", lambda m: m.type == "error" and errs.append("console: " + m.text))
    p.goto(BASE); p.wait_for_selector("#chat-send"); p.wait_for_timeout(400)
    p.evaluate("window.__probeMark = 1")
    return ctx, p, errs


def trigger_id():
    # The probe server starts with exactly one trigger row; fires are serial
    # and its LABEL is re-PATCHed per fire (so the run's session title
    # identifies the run), which is why the id lookup cannot key on label.
    st, d = api("GET", "api/triggers")
    if st != 200 or not isinstance(d, list) or len(d) != 1:
        raise RuntimeError(f"probe server has no single trigger row: {st} {d!r:.200}")
    return d[0]["id"]


def session_by_title(title):
    st, d = api("GET", "api/sessions")
    if st != 200:
        return None
    return next((s["id"] for s in d if s.get("title") == title), None)


def bg_live(sid):
    # A bg run's /api/sessions ROW lands ~1 s BEFORE its bg_live mark (the deferred `run_start` rides the
    # first emit, BK-041 G2a) — so session discovery and liveness are two polls, never one read.
    st, d = api("GET", f"api/sessions/{sid}/messages")
    return d.get("bg_live") if st == 200 and isinstance(d, dict) else None


def messages(sid):
    st, d = api("GET", f"api/sessions/{sid}/messages")
    return d if st == 200 and isinstance(d, dict) else {}


def wait_until(fn, tries=150, gap=0.1):
    for _ in range(tries):
        v = fn()
        if v:
            return v
        time.sleep(gap)
    return None


def fire(label, prompt=None):
    """(Re-)label the one trigger row — optionally swap its playbook — and
    fire it now through the REAL route. The new run's session is titled with
    the label; its shape follows the playbook (DEFER keyword, server-side)."""
    tid = trigger_id()
    st, _ = api("PATCH", f"api/triggers/{tid}",
                {"label": label} if prompt is None else {"label": label, "prompt": prompt})
    if st != 200:
        return tid, False
    st, _ = api("POST", f"api/triggers/{tid}/fire")
    return tid, st == 200


def launch_run(eng, label, scenario, prompt=None):
    """fire -> session appears -> run goes live (bg_live). Returns sid or
    None; the caller emits its own skip-FAIL rows when None (a run that never
    went live measures nothing, like baseline's guard)."""
    tid, ok = fire(label, prompt)
    if not check(f"[{eng}] {scenario}: fire-now route accepted the job", ok, tid):
        return None
    sid = wait_until(lambda: session_by_title(label), tries=100)
    if not check(f"[{eng}] {scenario}: the run's session appeared (title={label})", sid is not None):
        return None
    mark = wait_until(lambda: bg_live(sid))
    check(f"[{eng}] {scenario}: the scheduled run is live (bg_live on /messages)",
          mark is not None, {"session": sid, "bg_live": mark})
    return sid if mark else None


def skip(scenario, eng, why):
    check(f"[{eng}] {scenario}: (skipped) the rest of the scenario", False, why)


def es_events(p, sid=None, evtype=None):
    try:
        evts = p.evaluate("window.__esEvts || []")
    except Exception:
        return []
    return [e for e in evts
            if (sid is None or e[1] == sid) and (evtype is None or e[0] == evtype)]


def press_stop(p, sid):
    """Click the composer's Stop and capture the route's answer (status, body)."""
    url = BASE + f"api/chat/{sid}/stop"
    with p.expect_response(lambda r: r.url == url, timeout=10000) as info:
        p.click("#chat-send")
    r = info.value
    try:
        body = r.json()
    except Exception:
        body = None
    return r.status, body


def wait_send(p, timeout_ms=15000):
    """Composer back to Send, no reload. True/False; the caller reads mode()."""
    try:
        p.wait_for_function(
            "() => (document.querySelector('#chat-send').dataset.mode || 'send') === 'send'",
            timeout=timeout_ms)
        return True
    except PwTimeout:
        return False


def run_rows(sid):
    """The scratch DB's runs rows for one session. The bg fake opens its row
    via RunStore exactly like agent.py::_open_run, and the chat fake keeps no
    RunStore, so a scenario's session holds at most one run row — and the
    `cancelled` status BK-057 promises is a store fact here, not a UI read.
    mode=ro because the server owns the WAL writer (its -shm exists)."""
    db = common.REPO / "scratch" / "smoothness_fixture" / "db-bk057" / "probe.db"
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return [r[0] for r in con.execute(
            "SELECT status FROM runs WHERE session_id = ?", (sid,))]
    finally:
        con.close()


def sc_baseline(eng, b):
    ctx, p, errs = device(b)
    tid = trigger_id()
    label = f"BK057-{eng}"  # becomes the run's session title (CronFired.label)
    api("PATCH", f"api/triggers/{tid}", {"label": label})
    st, _ = api("POST", f"api/triggers/{tid}/fire")
    check(f"[{eng}] baseline: the fire-now route accepted the job", st == 200, st)

    sid = None
    for _ in range(150):  # Session.create lands ~instantly after the fire
        sid = session_by_title(label)
        if sid:
            break
        time.sleep(0.1)
    mark = None
    for _ in range(100):  # run_start -> BgLive ~1 s later (BK-041 G2a deferral)
        mark = bg_live(sid) if sid else None
        if mark:
            break
        time.sleep(0.1)
    if not check(f"[{eng}] baseline: the scheduled run is live on its session (bg_live on /messages)",
                 mark is not None, {"session": sid, "bg_live": mark}):
        check(f"[{eng}] baseline: (skipped) the three red facts — no live run to measure", False,
              "the fire-now path never produced a bg run; the rest of the scenario is meaningless")
        ctx.close()
        return

    open_chat(p, sid)
    p.wait_for_timeout(400)  # the join's fetch+render is async (stopanywhere's settle)
    # The red facts below are only evidence if the page actually opened THIS
    # chat: openSession sets ui.sessionId synchronously, so a page that never
    # landed is caught here, not misread as "the composer never arms".
    joined = page_sid(p)
    if not check(f"[{eng}] baseline: the page is on the run's chat (open-session landed)",
                 joined == sid, {"page": joined, "run": sid}):
        check(f"[{eng}] baseline: (skipped) the three red facts — the page never opened the chat", False,
              "open-session never landed on the run's session; mode reads would measure a blank screen")
        ctx.close()
        return
    m0 = mode(p)
    p.wait_for_timeout(2000); m2 = mode(p)
    p.wait_for_timeout(3000); m5 = mode(p)
    reads = {"t+0s": m0, "t+2s": m2, "t+5s": m5}
    armed = any(m == "stop" for m in (m0, m2, m5))
    ROWS.measure(f"mode_reads[{eng}]", reads)
    check(f"[{eng}] baseline: composer arms Stop while the scheduled run is on screen", armed, reads)

    st, d = api("POST", "api/chat", {"text": "please stop", "session_id": sid}, keep_stream=True)
    copy_ = d.get("detail") if isinstance(d, dict) else d
    ROWS.measure(f"send_status[{eng}]", st)
    check(f"[{eng}] baseline: not locked out of the running chat (send goes through, or Stop is armed)",
          st == 200 or armed, {"send_status": st, "busy_copy": copy_, "stop_armed": armed})

    st2, d2 = api("POST", f"api/chat/{sid}/stop")
    ROWS.measure(f"stop_status[{eng}]", st2)
    check(f"[{eng}] baseline: POST /api/chat/<sid>/stop stops the scheduled run (202)", st2 == 202,
          {"stop_status": st2, "detail": d2.get("detail") if isinstance(d2, dict) else d2})

    check(f"[{eng}] baseline: no page errors", not errs, errs[:3])
    ctx.close()


def sc_stop(eng, b):
    """The plan's headline: Stop pressed on the run's chat ENDS the scheduled
    run — terminal to every page watching it, row cancelled, session freed."""
    ctx, p, errs = device(b, inits=(ESWRAP,))
    ctx2, p2, errs2 = device(b, inits=(ESWRAP,))
    try:
        label = f"BK057S-{eng}"
        sid = launch_run(eng, label, "stop")
        if sid is None:
            skip("stop", eng, "no live scheduled run to stop; nothing below is measurable")
            return

        open_chat(p, sid)
        open_chat(p2, sid)  # a second watcher on the SAME chat (two sinks)
        p.wait_for_timeout(500); p2.wait_for_timeout(500)
        joined = (page_sid(p), page_sid(p2))
        if not check(f"[{eng}] stop: both pages are on the run's chat",
                     joined == (sid, sid), {"pages": joined, "run": sid}):
            skip("stop", eng, "a page never opened the run's chat; presses would measure the wrong screen")
            return
        modes = (mode(p), mode(p2))
        check(f"[{eng}] stop: both composers read Stop while the run is on screen",
              modes == ("stop", "stop"), {"page1": modes[0], "page2": modes[1]})
        # The capture itself is part of the evidence: with no run_start frame
        # logged, a later "0 run_done" could not be told from a dead capture.
        check(f"[{eng}] stop: each page's /api/events capture saw the run announce itself",
              len(es_events(p, sid, "run_start")) >= 1 and len(es_events(p2, sid, "run_start")) >= 1,
              {"p1": es_events(p, sid), "p2": es_events(p2, sid)})

        st, body = press_stop(p, sid)
        check(f"[{eng}] stop: pressing Stop answers 202 stopped",
              st == 202 and isinstance(body, dict) and body.get("stopped") is True,
              {"status": st, "body": body})

        gone = wait_until(lambda: bg_live(sid) is None, tries=100)
        check(f"[{eng}] stop: the run is evicted (bg_live gone)", gone is not None)

        # Exactly one run_done per watching page — the broadcaster's
        # exactly-one-sink rule (a duplicate terminal double-heals state; a
        # missing one strands the other page on Working).
        d1, d2 = len(es_events(p, sid, "run_done")), len(es_events(p2, sid, "run_done"))
        check(f"[{eng}] stop: the pressing page got exactly one run_done", d1 == 1, d1)
        check(f"[{eng}] stop: the second page got exactly one run_done", d2 == 1, d2)

        back = (wait_send(p), wait_send(p2))
        alive = (p.evaluate("window.__probeMark === 1"), p2.evaluate("window.__probeMark === 1"))
        check(f"[{eng}] stop: both composers return to Send with no reload",
              back == (True, True) and alive == (True, True),
              {"send": list(back), "still_loaded": list(alive),
               "modes": [mode(p), mode(p2)]})

        statuses = run_rows(sid)
        check(f"[{eng}] stop: the runs row reads cancelled (never ok, never stranded running)",
              statuses == ["cancelled"], statuses)

        st, d = api("POST", "api/chat", {"text": "fast hello", "session_id": sid}, keep_stream=True)
        copy_ = d.get("detail") if isinstance(d, dict) else d
        ROWS.measure(f"post_stop_send_status[{eng}]", st)
        check(f"[{eng}] stop: the session is free again — a send is not 409",
              st == 200, {"send_status": st, "copy": copy_})

        check(f"[{eng}] stop: no page errors", not errs and not errs2, {"p1": errs[:2], "p2": errs2[:2]})
    finally:
        ctx.close()
        ctx2.close()


def sc_defer(eng, b):
    """Stop inside a tool DEFERS: the run ends only once add_step persisted
    tool_use + result — the side effect never loses its history or audit row."""
    ctx, p, errs = device(b, inits=(ESWRAP,))
    try:
        try:
            label = f"BK057D-{eng}"
            sid = launch_run(eng, label, "defer", prompt=DEFER_PROMPT)
            if sid is None:
                skip("defer", eng, "no live tool-shaped run; deferral is not measurable")
                return
            phase = wait_until(
                lambda: (lambda m: m if m and m.get("phase", {}).get("type") == "tool_call" else None)(bg_live(sid)))
            if not check(f"[{eng}] defer: the run is inside its silent tool (tool_call phase visible)",
                         phase is not None, phase):
                skip("defer", eng, "the tool never started; the press would measure the cancel path")
                return

            open_chat(p, sid)
            p.wait_for_timeout(400)
            if not check(f"[{eng}] defer: the page is on the run's chat", page_sid(p) == sid):
                skip("defer", eng, "the page never opened the run's chat")
                return
            check(f"[{eng}] defer: the composer reads Stop while the tool runs", mode(p) == "stop", mode(p))

            st, body = press_stop(p, sid)
            check(f"[{eng}] defer: pressing Stop answers 202 stopped", st == 202,
                  {"status": st, "body": body})
            p.wait_for_timeout(600)  # deep inside the 8 s tool window
            still = bg_live(sid)
            check(f"[{eng}] defer: the run is STILL live right after Stop (deferred, not cancelled)",
                  still is not None and mode(p) == "stop",
                  {"bg_live": still, "mode": mode(p)})

            gone = wait_until(lambda: bg_live(sid) is None, tries=200)
            check(f"[{eng}] defer: the run ends once the tool completes", gone is not None)

            rows = messages(sid).get("messages", [])
            tool_use = [m for m in rows if m.get("role") == "assistant" and m.get("tool_calls")]
            tool_res = [m for m in rows if m.get("role") == "tool"]
            check(f"[{eng}] defer: the step persisted whole — tool_use AND tool_result in the transcript",
                  len(tool_use) == 1 and len(tool_res) == 1,
                  {"tool_use": len(tool_use), "tool_result": len(tool_res)})

            statuses = run_rows(sid)
            check(f"[{eng}] defer: the runs row reads cancelled", statuses == ["cancelled"], statuses)
            check(f"[{eng}] defer: the page got exactly one run_done",
                  len(es_events(p, sid, "run_done")) == 1, es_events(p, sid, "run_done"))
            check(f"[{eng}] defer: the composer returns to Send with no reload",
                  wait_send(p) and p.evaluate("window.__probeMark === 1"), mode(p))
            check(f"[{eng}] defer: no page errors", not errs, errs[:3])
        finally:
            # Restore the shared trigger row's playbook however the scenario
            # ended — a crash OR an early skip-FAIL must not leak the DEFER
            # shape into the next scenario's run (and the next engine's
            # baseline, which only re-labels the row).
            api("PATCH", f"api/triggers/{trigger_id()}", {"prompt": DEFAULT_PROMPT})
    finally:
        ctx.close()


SCENARIOS = (("baseline", sc_baseline), ("stop", sc_stop), ("defer", sc_defer))


def main(argv: list[str]) -> int:
    global BASE, ORIGIN, PwTimeout
    args = common.suite_args(argv, lambda ap: ap.add_argument("--scenario"))
    from playwright.sync_api import TimeoutError as PwTimeout
    from playwright.sync_api import sync_playwright
    common.hang_alarm(600)
    srv, BASE, errlog = common.spawn_server("bgstop_server.py", args.webui, "bgstop_server.stderr.txt")
    ORIGIN = BASE.rstrip("/")
    try:
        with sync_playwright() as pw:
            for eng in args.engines:
                b = common.launch(pw, eng)
                for name, fn in SCENARIOS:
                    if args.scenario and name != args.scenario:
                        continue
                    print(f"== {eng} {name} ==", flush=True)
                    try:
                        fn(eng, b)
                    except Exception as e:  # a crashed scenario is a failed one, loudly
                        check(f"[{eng}] {name}: scenario ran", False, repr(e)[:300])
                b.close()
    finally:
        common.stop_server(srv, errlog)
    return ROWS.finish()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
