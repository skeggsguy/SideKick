#!/opt/homebrew/bin/python3
"""Suite `multichat` — plan multi-chat-stop Step 4: three chats stream at once in ONE page against the
REAL gateway (cap 3). Script: A, B, C streaming; a 4th send 409s with the cap copy and the composer
returns to Send; B (on screen) Stop -> "Stopped", A and C keep streaming (deltas still arriving);
switch to A -> Stop; the original bug (A streaming, open a new chat -> Send, not Stop); A finishes ->
Send on A while C still reads Stop. Plus `natural_finish`: a long A ends ON ITS OWN while C streams —
user on A (Send + final text) and user on C (C's Stop untouched). Runs at iPad + iPhone viewports per engine.
  /opt/homebrew/bin/python3 tests/fixtures/smoothness/multichat.py [--engines=webkit]"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.request

import common

ROWS = common.Rows()
BASE = ""
CAP = "3 chats are already running — wait for one to finish or stop one."
MODE = "(document.querySelector('#chat-send').dataset.mode || 'send')"
VPS = {"iphone": common.IPHONE, "ipad": common.IPAD}
PwTimeout = TimeoutError


def check(n, ok, d=None): ROWS.check(n, ok, d)
def mode(p): return p.evaluate(MODE)
def sid(p): return p.evaluate("import('/state.js').then((m) => m.ui.sessionId)")
def log(p): return p.evaluate("document.querySelector('#chat-log').innerText.replace(/\\s+/g, ' ')")
def live(s):
    with urllib.request.urlopen(f"{BASE}api/chat/{s}/live", timeout=5) as r:
        return json.load(r).get("active")


def wait_mode(p, m, ms=4000):
    try:
        p.wait_for_function(f"(m) => {MODE} === m", arg=m, timeout=ms, polling=50)
        return True
    except PwTimeout:
        return False


def tagmax(p, tag):
    ws = [int(x) for x in re.findall(rf"\b{tag}(\d+)\b", log(p))]
    return max(ws) if ws else -1


def grows(p, tag, secs=2.5):
    a = tagmax(p, tag)
    for _ in range(40):  # the switch re-renders the transcript: wait for the first sample
        if a >= 0: break
        time.sleep(0.1); a = tagmax(p, tag)
    time.sleep(secs); b = tagmax(p, tag)
    return a >= 0 and b >= a + 8, (a, b)


def new_chat(p): p.select_option("#session-select", "")
def open_chat(p, s): p.select_option("#session-select", s)


def send(p, text):
    p.fill("#chat-input", text); p.click("#chat-send")


def start(p, tag, n=600):
    new_chat(p)
    send(p, f"go tag={tag} n={n}")
    ok = wait_mode(p, "stop", 3000)
    for _ in range(40):
        s = sid(p)
        if s and live(s):
            SIDS.append(s)
            return ok, s
        time.sleep(0.1)
    return False, sid(p)


SIDS: list[str] = []


def reap() -> None:
    """Stop every run this probe started (a failed scenario must not poison the next one's cap)."""
    for s in SIDS:
        try:
            urllib.request.urlopen(urllib.request.Request(f"{BASE}api/chat/{s}/stop", method="POST"), timeout=5).read()
        except Exception:  # noqa: BLE001 — 404/409 = already ended; the probe's own cleanup only
            pass


def scenario(eng, dev, b):
    t = f"[{eng}/{dev}]"
    ctx = b.new_context(viewport=VPS[dev], service_workers="block", has_touch=dev == "iphone")
    p = ctx.new_page(); errs = []
    p.on("pageerror", lambda e: errs.append(str(e)))
    p.goto(BASE); p.wait_for_selector("#chat-send"); p.wait_for_timeout(400)
    p.evaluate("window.__probeMark = 1")
    ok, A = start(p, "a", 900)
    check(f"{t} 1 send in A -> Stop, live", ok)
    ok, Bs = start(p, "b", 900)
    check(f"{t} 2 new chat B: Send on empty screen, send -> Stop", ok and sid(p) == Bs and Bs != A)
    new_chat(p)
    check(f"{t} 2b A+B streaming, fresh new chat reads Send (the original bug)", mode(p) == "send", mode(p))
    ok, Cs = start(p, "c", 900)
    check(f"{t} 3 C streaming, three runs live", ok and all(live(s) for s in (A, Bs, Cs)))
    # 4th send
    new_chat(p)
    send(p, "go tag=d n=900")
    p.wait_for_timeout(1200)
    check(f"{t} 4 4th send shows the 409 cap copy", CAP in log(p), log(p)[-160:])
    check(f"{t} 4b composer back to Send after the 409", wait_mode(p, "send", 2000), mode(p))
    check(f"{t} 4c no 4th run created; 3 live", [live(s) for s in (A, Bs, Cs)] == [True] * 3)
    # Stop in B
    open_chat(p, Bs)
    check(f"{t} 5 open B -> Stop", wait_mode(p, "stop", 3000))
    g, d = grows(p, "b", 1.5)
    check(f"{t} 5b B still receiving deltas on screen", g, d)
    p.click("#chat-send")
    check(f"{t} 5c B Stop -> Send", wait_mode(p, "send", 5000))
    p.wait_for_timeout(500)
    check(f"{t} 5d B shows Stopped", "Stopped" in log(p), log(p)[-100:])
    check(f"{t} 5e B run ended; A and C still live", live(Bs) is False and live(A) is True and live(Cs) is True)
    # A keeps streaming
    open_chat(p, A)
    check(f"{t} 6 switch to A -> Stop", wait_mode(p, "stop", 3000))
    a0 = tagmax(p, "a")
    g, d = grows(p, "a", 3)
    check(f"{t} 6b A deltas keep arriving", g, d)
    st = p.evaluate("(() => { const e = document.querySelector('#chat-status'); return !e.hidden && e.textContent.trim().length > 0 })()")
    check(f"{t} 6c A's status row is live", st)
    open_chat(p, Cs)
    check(f"{t} 7 C: Stop", wait_mode(p, "stop", 3000))
    g, d = grows(p, "c", 2.5)
    check(f"{t} 7b C deltas still arriving (never lost when away)", g, d)
    # Let A finish: stop-free finish needs a short run; use A via natural end — A is n=900 (90 s), so
    # instead verify with a fresh short run D after freeing B's slot.
    ok, Ds = start(p, "d", 50)
    check(f"{t} 8 slot freed by B's Stop: a new chat D runs (cap lets it in)", ok)
    wait_for_end = False
    try:
        p.wait_for_function("() => document.querySelector('#chat-log').innerText.includes('END.')", timeout=15000)
        wait_for_end = True
    except PwTimeout:
        pass
    check(f"{t} 8b D finishes on screen", wait_for_end)
    check(f"{t} 8c D screen Send after finish", wait_mode(p, "send", 3000))
    open_chat(p, Cs)
    check(f"{t} 9 back to C: still Stop", wait_mode(p, "stop", 3000))
    open_chat(p, A)
    check(f"{t} 9b A: still Stop", wait_mode(p, "stop", 3000))
    # tidy: stop A and C
    for s in (A, Cs):
        open_chat(p, s); wait_mode(p, "stop", 3000); p.click("#chat-send"); wait_mode(p, "send", 5000)
    check(f"{t} 10 all runs ended after Stops", not any(live(s) for s in (A, Bs, Cs, Ds)))
    check(f"{t} 11 no reload, no page errors", p.evaluate("window.__probeMark === 1") and not errs, errs[:3])
    ctx.close()


def wait_ended(s, secs=40):
    for _ in range(int(secs * 10)):
        if not live(s): return True
        time.sleep(0.1)
    return False


def natural_finish(eng, dev, b):
    """A long chat finishes on ITS OWN (no Stop, no short-chat stand-in) while C still streams: (1) user on A —
    composer goes Stop -> Send with A's final text; (2) user on C — A2's finish leaves C's Stop and deltas
    untouched, and opening A2 afterwards shows Send + its final text."""
    t = f"[{eng}/{dev}/natural]"
    ctx = b.new_context(viewport=VPS[dev], service_workers="block", has_touch=dev == "iphone")
    p = ctx.new_page(); errs = []
    p.on("pageerror", lambda e: errs.append(str(e)))
    p.goto(BASE); p.wait_for_selector("#chat-send"); p.wait_for_timeout(400)
    p.evaluate("window.__probeMark = 1")
    ok, Cs = start(p, "c", 900)
    check(f"{t} 1 C streaming (long, outlives A)", ok)
    ok, A = start(p, "a", 120)
    check(f"{t} 2 A (n=120, ~12 s) streaming on screen -> Stop", ok and mode(p) == "stop" and A != Cs)
    check(f"{t} 3 A finishes on its own with the user on A: composer -> Send",
          wait_mode(p, "send", 30000) and "END." in log(p), mode(p))
    check(f"{t} 3b A's run ended by itself, C still live", live(A) is False and live(Cs) is True)
    open_chat(p, Cs)
    check(f"{t} 3c C still Stop after A's finish", wait_mode(p, "stop", 3000))
    ok, A2 = start(p, "e", 120)
    check(f"{t} 4 second long chat A2 streaming", ok and A2 != A)
    open_chat(p, Cs)
    check(f"{t} 4b user moved to C: Stop", wait_mode(p, "stop", 3000))
    check(f"{t} 5 A2 finishes by itself while the user is on C", wait_ended(A2))
    p.wait_for_timeout(600)
    check(f"{t} 5b A2's finish leaves C on Stop, C live", mode(p) == "stop" and live(Cs) is True, mode(p))
    g, d = grows(p, "c", 2.0)
    check(f"{t} 5c C deltas still arriving after A2's finish", g, d)
    check(f"{t} 5d C's transcript carries no A2 text", "e0 " not in log(p))
    open_chat(p, A2)
    check(f"{t} 6 switch to A2 -> Send", wait_mode(p, "send", 3000), mode(p))
    p.wait_for_timeout(400)
    check(f"{t} 6b A2 shows its final text (END.)", "END." in log(p), log(p)[-80:])
    open_chat(p, Cs)
    check(f"{t} 7 back to C: Stop still", wait_mode(p, "stop", 3000))
    p.click("#chat-send"); wait_mode(p, "send", 5000)
    check(f"{t} 8 no reload, no page errors", p.evaluate("window.__probeMark === 1") and not errs, errs[:3])
    ctx.close()


def main(argv):
    global BASE, PwTimeout
    args = common.suite_args(argv)
    from playwright.sync_api import TimeoutError as PwTimeout
    from playwright.sync_api import sync_playwright
    common.hang_alarm(900)
    srv, BASE, errlog = common.spawn_server("multichat_server.py", args.webui, "multichat_server.stderr.txt")
    try:
        with sync_playwright() as pw:
            for eng in args.engines:
                b = getattr(pw, eng).launch()
                for dev in VPS:
                    print(f"== {eng} {dev} ==", flush=True)
                    try:
                        scenario(eng, dev, b)
                        reap(); time.sleep(1.0)
                        natural_finish(eng, dev, b)
                    except Exception as e:
                        check(f"[{eng}/{dev}] scenario ran", False, repr(e)[:300])
                    reap(); time.sleep(1.0)
                b.close()
    finally:
        common.stop_server(srv, errlog)
    return ROWS.finish()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
