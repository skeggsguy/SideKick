#!/opt/homebrew/bin/python3
"""Real-model, three-chat check against a SCRATCH agentd (realmodel_agentd.py: zero MCP servers, scratch DB,
free port) on the shared llama server (-np 5). Manual / not in run_probe: it spends real model time and
needs HARNESS_LOCAL_URL (default http://127.0.0.1:8080) with >=3 idle slots. Prompts use no tools or the
READ_ONLY local file read of scratch/hello.txt only. Drives A/B/C through the web UI (WebKit,
service_workers=block), records per-chat ring events + /slots snapshots to scratch/realmodel3/out.json.
  /opt/homebrew/bin/python3 tests/fixtures/smoothness/realmodel3.py"""
from __future__ import annotations

import json, os, random, signal, socket, subprocess, sys, threading, time, urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
OUT = REPO / "scratch" / "realmodel3"
LLAMA = os.environ.get("HARNESS_LOCAL_URL", "http://127.0.0.1:8080")
T0 = time.time()


def now(): return round(time.time() - T0, 2)
def get(url, t=5):
    with urllib.request.urlopen(url, timeout=t) as r: return json.load(r)
def slots():
    return [{k: s.get(k) for k in ("id", "is_processing", "id_task")} | {
        "n_decoded": ((s.get("next_token") or [{}])[0]).get("n_decoded"),
        "n_prompt": s.get("n_prompt_tokens"), "cache": s.get("n_prompt_tokens_cache"),
        "proc": s.get("n_prompt_tokens_processed")} for s in get(f"{LLAMA}/slots")]


def filler(seed, n=900):
    r = random.Random(seed)
    w = "amber basalt cedar delta ember fjord glacier harbor island juniper kelp lagoon meadow nectar orchid prairie quartz reef sorrel tundra umber valley willow yarrow zephyr".split()
    return " ".join(r.choice(w) for _ in range(n))


PROMPTS = {
    "A": "First use your file-reading tool to read scratch/hello.txt, then quote its passphrase and write a 400 word story about a narwhal lighthouse keeper. Reference list (ignore): " + filler(1),
    "B": "Write a detailed 500 word essay on tide pool ecology, with headings. Reference list (ignore): " + filler(2),
    "C": "Write a detailed 500 word essay on how volcanoes form islands, with headings. Reference list (ignore): " + filler(3),
}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    idle = [s for s in slots() if not s["is_processing"]]
    print(f"[{now()}] idle slots before: {len(idle)}", flush=True)
    if len(idle) < 3:
        print("ABORT: fewer than 3 idle slots"); return 2
    sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
    assert port != 8787
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC")} | {
        "HARNESS_PORT": str(port), "HARNESS_DB_PATH": str(OUT / "db" / "harness.db"),
        "HARNESS_LOCAL_URL": LLAMA, "HARNESS_LOCAL_MODEL": "inkling",
        "HARNESS_GMAIL_WATCHER": "off", "HARNESS_DB_BACKUP": "off",
        "HARNESS_STT": "off", "HARNESS_MAX_CHATS": "3", "HARNESS_API_TOKEN": "scratch-token"}
    (OUT / "db").mkdir(exist_ok=True)
    err = open(OUT / "agentd.stderr.txt", "w")
    d = subprocess.Popen(["uv", "run", "python", str(REPO / "tests/fixtures/smoothness/realmodel_agentd.py")],
                         cwd=REPO, env=env, stdout=err, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}/"
    for _ in range(300):
        try: get(base + "api/health"); break
        except Exception: time.sleep(0.2)
    else:
        d.kill(); print("daemon never came up"); return 1
    print(f"[{now()}] scratch agentd up on {port}, uv pid {d.pid}", flush=True)
    snaps, evs, stop = [], {}, threading.Event()
    sids = {}

    def sampler():
        while not stop.is_set():
            try: snaps.append({"t": now(), "slots": slots()})
            except Exception as e: snaps.append({"t": now(), "err": repr(e)})
            for tag, s in list(sids.items()):
                try:
                    for e in get(f"{base}api/chat/{s}/live?since=0").get("events", []) or []:
                        k = (tag, e.get("seq"))
                        if k not in evs and e.get("type") not in ("delta", "thinking_delta"):
                            evs[k] = {"t": now(), "tag": tag, **e}
                except Exception: pass
            stop.wait(0.5)
    th = threading.Thread(target=sampler, daemon=True); th.start()
    res = {}
    from playwright.sync_api import sync_playwright
    try:
        with sync_playwright() as pw:
            b = pw.webkit.launch()
            ctx = b.new_context(viewport={"width": 820, "height": 1180}, service_workers="block")
            p = ctx.new_page(); p.goto(base); p.wait_for_selector("#chat-send"); p.wait_for_timeout(500)
            mode = lambda: p.evaluate("document.querySelector('#chat-send').dataset.mode || 'send'")
            sid = lambda: p.evaluate("import('/state.js').then((m) => m.ui.sessionId)")
            sent = {}
            for tag in "ABC":
                p.select_option("#session-select", "")
                p.fill("#chat-input", PROMPTS[tag]); p.click("#chat-send"); sent[tag] = now()
                for _ in range(50):
                    s = sid()
                    if s: sids[tag] = s; break
                    time.sleep(0.05)
            res["send_times"] = sent; res["sids"] = dict(sids)
            print(f"[{now()}] sent A,B,C at {sent}", flush=True)
            time.sleep(25)
            p.select_option("#session-select", sids["B"])
            res["B_mode_before_stop"] = mode()
            p.click("#chat-send"); tstop = now(); res["B_stop_clicked"] = tstop
            for _ in range(100):
                if mode() == "send": break
                time.sleep(0.1)
            res["B_mode_after_stop"] = mode(); res["B_stop_latency"] = round(now() - tstop, 2)
            res["B_log_tail"] = p.evaluate("document.querySelector('#chat-log').innerText.slice(-60)")
            res["live_after_B_stop"] = {t: get(f"{base}api/chat/{s}/live").get("active") for t, s in sids.items()}
            print(f"[{now()}] B stopped: {res['B_mode_after_stop']} live={res['live_after_B_stop']}", flush=True)
            # 4th + cap: with B stopped only 2 live; start D (fills cap), then E must 409
            p.select_option("#session-select", ""); p.fill("#chat-input", "Write a 300 word note on kelp forests. " + filler(4, 300)); p.click("#chat-send")
            time.sleep(1.0); sids["D"] = sid(); res["D_started_live"] = get(f"{base}api/chat/{sids['D']}/live").get("active")
            p.select_option("#session-select", ""); p.fill("#chat-input", "say hi"); p.click("#chat-send"); time.sleep(1.5)
            res["E_cap409_text"] = "3 chats are already running" in p.evaluate("document.querySelector('#chat-log').innerText")
            res["E_mode"] = mode()
            print(f"[{now()}] cap check: {res['E_cap409_text']}", flush=True)
            # wait for A, C, D to finish (<= 420 s)
            deadline = time.time() + 420
            while time.time() < deadline:
                lv = {t: get(f"{base}api/chat/{s}/live").get("active") for t, s in sids.items() if t != "B"}
                if not any(lv.values()): break
                time.sleep(2)
            res["finished_naturally"] = {t: (not get(f"{base}api/chat/{s}/live").get("active")) for t, s in sids.items()}
            res["finish_t"] = now()
            for t, s in sids.items():  # tidy any still running
                try: urllib.request.urlopen(urllib.request.Request(f"{base}api/chat/{s}/stop", method="POST", headers={"Authorization": "Bearer scratch-token"}), timeout=5).read()
                except Exception: pass
            time.sleep(3)
            res["sessions"] = get(base + "api/sessions")
            res["messages_tail"] = {t: [m.get("content") if isinstance(m.get("content"), str) else str(m.get("content"))[:200] for m in get(f"{base}api/sessions/{s}/messages").get("messages", [])][-1:] for t, s in sids.items()}
            b.close()
    finally:
        stop.set(); th.join(3)
        d.send_signal(signal.SIGINT)
        try: d.wait(25)
        except subprocess.TimeoutExpired: d.terminate(); d.wait(10)
        res["daemon_exit"] = d.returncode
        time.sleep(3)
        res["slots_after"] = slots()
        res["events"] = sorted(evs.values(), key=lambda e: e["t"]); res["snaps"] = snaps
        (OUT / "out.json").write_text(json.dumps(res, indent=1, default=str))
        print(f"[{now()}] daemon exit {d.returncode}; slots after: {[s['is_processing'] for s in res['slots_after']]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
