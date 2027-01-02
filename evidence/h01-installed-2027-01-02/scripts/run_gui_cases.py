import json, os, pathlib, re, subprocess, sys, time, datetime, urllib.request

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import h01_env

PORT = int(os.environ.get("H01_GUI_PORT", "8875"))
BASE = f"http://127.0.0.1:{PORT}"
SCRATCH = ROOT / os.environ.get("H01_GUI_SCRATCH", "scratch-gui")
GUI = ROOT / os.environ.get("H01_GUI_DIR", "gui")
WEB = ROOT / os.environ.get("H01_WEB_DIR", "website")
GUI.mkdir(parents=True, exist_ok=True)
WEB.mkdir(parents=True, exist_ok=True)
SCRATCH.mkdir(parents=True, exist_ok=True)
if not (SCRATCH / "config.json").exists():
    (SCRATCH / "config.json").write_text((ROOT / "config" / "config.json").read_text(encoding="utf-8"), encoding="utf-8")
CHROME = r"C:/Users/SCM/AppData/Local/ms-playwright/chromium-1248/chrome-win64/chrome.exe"
CASES = [
    (1, "short-ok01", "Reply with exactly: GUI-OK-01"),
    (2, "sydney-cairo", "How far is sydney from cairo?"),
    (3, "short-math", "What is 17 + 25? Reply with only the number."),
]

env = h01_env.isolated_env(SCRATCH)
log_path = GUI / f"serve-{PORT}.log"
if log_path.exists():
    log_path.unlink()
log_fh = open(log_path, "w", encoding="utf-8")
creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
proc = subprocess.Popen(
    h01_env.launcher() + ["serve", "--host", "127.0.0.1", "--port", str(PORT),
     "--log-file", str(log_path)],
    cwd=str(SCRATCH), env=env,
    stdout=log_fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
    creationflags=creationflags,
)


def wait_ready(timeout=30):
    t0 = time.monotonic()
    token = None
    while time.monotonic() - t0 < timeout:
        tokf = SCRATCH / "desktop_token"
        if tokf.exists():
            token = tokf.read_text(encoding="utf-8").strip()
            try:
                req = urllib.request.Request(BASE + "/api/status", headers={"X-Harness-Auth": token})
                with urllib.request.urlopen(req, timeout=2) as r:
                    if r.status == 200:
                        return token, json.loads(r.read().decode("utf-8"))
            except Exception:
                pass
        time.sleep(0.1)
    raise SystemExit("server did not become ready")


def api_get(path, token):
    req = urllib.request.Request(BASE + path, headers={"X-Harness-Auth": token})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def api_post(path, token, data=None):
    body = json.dumps(data or {}).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=body, method="POST",
        headers={"X-Harness-Auth": token, "Content-Type": "application/json",
                 "Origin": BASE})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


token, status0 = wait_ready()
(GUI / "api_status_at_start.json").write_text(json.dumps(status0, indent=2), encoding="utf-8")
gui_open = (SCRATCH / "gui-open.url").read_text(encoding="utf-8")
m = re.search(r"(http://127\.0\.0\.1:\d+/\S*)", gui_open)
gui_url = m.group(1) if m else None
print("server ready pid=", proc.pid, "gui_url_host=", (gui_url or "")[:40], "auth_required=", status0.get("auth_required"))

from playwright.sync_api import sync_playwright

summary = []
with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=CHROME, headless=True,
        args=["--disable-background-networking", "--disable-sync", "--no-first-run"])
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.goto(gui_url, wait_until="domcontentloaded")
    page.wait_for_selector("#prompt-input", timeout=15000)
    page.wait_for_timeout(900)

    for idx, slug, prompt in CASES:
        if idx > 1:
            btn = page.query_selector("#btn-new-chat")
            if btn:
                btn.click()
                page.wait_for_timeout(300)
        before_runs = api_get("/api/runs", token)
        existing_ids = {r.get("id") for r in before_runs.get("runs", [])}
        t0 = time.monotonic()
        submitted_utc = datetime.datetime.now(datetime.timezone.utc).isoformat()
        page.fill("#prompt-input", prompt)
        page.click("#btn-send")
        run_id = None
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            cur = api_get("/api/runs", token)
            for r in cur.get("runs", []):
                if r.get("id") not in existing_ids and r.get("kind") == "chat":
                    run_id = r.get("id")
                    break
            if run_id:
                break
            page.wait_for_timeout(80)
        if not run_id:
            raise SystemExit(f"no run id for case {idx}")
        running_shot = False
        first_useful = None
        running_text = None
        phases_running = None
        while True:
            now = time.monotonic() - t0
            try:
                dom = page.evaluate("""() => {
                  const cards=[...document.querySelectorAll('.message.agent')];
                  const c=cards[cards.length-1];
                  if(!c) return null;
                  return {
                    title:(c.querySelector('.stepper-title-text')||{}).textContent||'',
                    spinnerHidden:(c.querySelector('.spinner')||{}).hidden,
                    body:(c.querySelector('.markdown-body')||{}).innerText||'',
                    phases:[...c.querySelectorAll('.step-item')].map(x=>x.innerText),
                    check:(c.querySelector('.check')||{}).textContent||'',
                    stopHidden:(document.querySelector('#btn-stop')||{}).hidden
                  };
                }""")
            except Exception:
                dom = None
            if dom and dom.get("body", "").strip() and first_useful is None:
                first_useful = round(now, 3)
            if (not running_shot) and dom and (not dom.get("spinnerHidden", True)) and now >= 0.35:
                page.screenshot(path=str(GUI / f"case{idx:02d}_{slug}_running.png"))
                (GUI / f"case{idx:02d}_{slug}_running_dom.html").write_text(page.content(), encoding="utf-8")
                running_text = dom.get("title")
                phases_running = dom.get("phases")
                running_shot = True
            res = api_get(f"/api/runs/{run_id}/result", token)
            if res.get("status") != "running":
                break
            page.wait_for_timeout(60)
        page.wait_for_timeout(500)
        terminal_wall = round(time.monotonic() - t0, 3)
        dom = page.evaluate("""() => {
          const cards=[...document.querySelectorAll('.message.agent')];
          const c=cards[cards.length-1];
          if(!c) return null;
          return {
            title:(c.querySelector('.stepper-title-text')||{}).textContent||'',
            body:(c.querySelector('.markdown-body')||{}).innerText||'',
            phases:[...c.querySelectorAll('.step-item')].map(x=>x.innerText),
            check:(c.querySelector('.check')||{}).textContent||'',
            footer:(c.querySelector('.msg-footer')||{}).innerText||''
          };
        }""")
        if first_useful is None:
            first_useful = terminal_wall
        page.screenshot(path=str(GUI / f"case{idx:02d}_{slug}_terminal.png"))
        (GUI / f"case{idx:02d}_{slug}_terminal_dom.html").write_text(page.content(), encoding="utf-8")
        events = api_get(f"/api/runs/{run_id}/events?after=0", token)
        (GUI / f"case{idx:02d}_{slug}_events.json").write_text(json.dumps(events, indent=2), encoding="utf-8")
        (GUI / f"case{idx:02d}_{slug}_result.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
        result_body = res.get("result") or {}
        cost = result_body.get("cost")
        answer = result_body.get("response")
        model = result_body.get("model")
        ev_list = events.get("events") or []
        phase_sequence = []
        for e in ev_list:
            t = e.get("type")
            if t == "lifecycle_progress":
                phase_sequence.append(f"phase:{e.get('stage')}:{e.get('status')}")
            elif t == "availability_selection":
                phase_sequence.append("availability_selection:" + ",".join(e.get("ladder") or []))
            elif t in ("model_request_start", "model_request_end", "provider_http_attempt",
                       "chat_response", "simple_request_complete", "chat_turn_start",
                       "intent_classified", "spend_check", "chat_context", "run_accepted",
                       "run_finished"):
                extra = ""
                if t == "provider_http_attempt":
                    extra = f":{e.get('phase')}:{e.get('model')}:{e.get('duration_s')}:{e.get('http_status')}"
                elif t == "model_request_start":
                    extra = f":{e.get('model')}"
                phase_sequence.append(t + extra)
        timing = {
            "case": idx, "slug": slug, "prompt": prompt, "run_id": run_id,
            "submitted_utc": submitted_utc,
            "running_captured_s": None if not running_shot else "captured",
            "running_status_text": running_text,
            "running_phases": phases_running,
            "first_useful_output_s": first_useful,
            "terminal_wall_s": terminal_wall,
            "result_created_at": res.get("created_at"),
            "result_finished_at": res.get("finished_at"),
            "run_span_s": round(res.get("finished_at") - res.get("created_at"), 3) if res.get("finished_at") and res.get("created_at") else None,
            "status": res.get("status"), "model": model, "cost_usd": cost,
            "answer": answer,
            "terminal_title": (dom or {}).get("title"),
            "terminal_check": (dom or {}).get("check"),
            "terminal_phases": (dom or {}).get("phases"),
            "phase_sequence": phase_sequence,
        }
        (GUI / f"case{idx:02d}_{slug}_timing.json").write_text(json.dumps(timing, indent=2), encoding="utf-8")
        summary.append(timing)
        print(f"GUI CASE {idx:02d} {slug} run={run_id} status={res.get('status')} first_useful={first_useful}s wall={terminal_wall}s span={timing['run_span_s']} cost={cost} model={model} answer={str(answer)[:140]!r}")

    page.wait_for_timeout(700)
    page.screenshot(path=str(WEB / "harness_page_after_runs.png"), full_page=True)
    (WEB / "harness_page_after_runs_dom.html").write_text(page.content(), encoding="utf-8")
    runs_json = api_get("/api/runs", token)
    (WEB / "api_runs_after_runs.json").write_text(json.dumps(runs_json, indent=2), encoding="utf-8")
    status_json = api_get("/api/status", token)
    (WEB / "api_status_after_runs.json").write_text(json.dumps(status_json, indent=2), encoding="utf-8")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector("#prompt-input", timeout=15000)
    page.wait_for_timeout(900)
    page.screenshot(path=str(WEB / "harness_page_reloaded.png"), full_page=True)
    (WEB / "harness_page_reloaded_dom.html").write_text(page.content(), encoding="utf-8")
    browser.close()

(GUI / "gui_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

try:
    api_post("/api/service/exit", token)
except Exception as e:
    print("exit api:", e)
time.sleep(1.0)
if proc.poll() is None:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except Exception:
        proc.kill()
log_fh.close()
print("server stopped rc=", proc.poll())
