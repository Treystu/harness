import json, os, pathlib, subprocess, sys, threading, time, datetime

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import h01_env

SCRATCH = ROOT / os.environ.get("H01_CLI_SCRATCH", "scratch-cli")
LAUNCH = h01_env.launcher()
OUTDIR = ROOT / os.environ.get("H01_CLI_DIR", "cli")
OUTDIR.mkdir(parents=True, exist_ok=True)
SCRATCH.mkdir(parents=True, exist_ok=True)
if not (SCRATCH / "config.json").exists():
    (SCRATCH / "config.json").write_text((ROOT / "config" / "config.json").read_text(encoding="utf-8"), encoding="utf-8")
CASES = [
    (1, "short-ok01", "Reply with exactly: OK-01"),
    (2, "short-math", "What is 17 + 25? Reply with only the number."),
    (3, "short-capital", "What is the capital of France? Reply with one word."),
    (4, "short-done04", "Reply with exactly: DONE-04"),
    (5, "sydney-cairo", "How far is sydney from cairo?"),
]

env = h01_env.isolated_env(SCRATCH)
summary = []
for idx, slug, prompt in CASES:
    base = OUTDIR / f"case{idx:02d}_{slug}"
    for suf in (".events.jsonl", ".stdout.txt", ".stderr.txt", ".timing.json"):
        p = pathlib.Path(str(base) + suf)
        if p.exists():
            p.unlink()
    t0 = time.monotonic()
    t0_utc = datetime.datetime.now(datetime.timezone.utc).isoformat()
    p = subprocess.Popen(
        LAUNCH + ["ask", prompt, "--session-id", f"installed-cli-8e852d1e-{os.environ.get('H01_TAG','exe')}-{idx:02d}",
         "--events", str(base) + ".events.jsonl"],
        cwd=str(SCRATCH), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        encoding="utf-8", errors="replace", bufsize=1,
    )
    out_lines, err_lines = [], []
    first_out = [None]
    def rd(stream, sink, mark_first):
        for line in iter(stream.readline, ""):
            sink.append(line)
            if mark_first and line.strip() and first_out[0] is None:
                first_out[0] = time.monotonic() - t0
        stream.close()
    t_out = threading.Thread(target=rd, args=(p.stdout, out_lines, True))
    t_err = threading.Thread(target=rd, args=(p.stderr, err_lines, False))
    t_out.start(); t_err.start()
    rc = p.wait(timeout=180)
    t_out.join(); t_err.join()
    t1 = time.monotonic()
    stdout_text = "".join(out_lines)
    stderr_text = "".join(err_lines)
    pathlib.Path(str(base) + ".stdout.txt").write_text(stdout_text, encoding="utf-8")
    pathlib.Path(str(base) + ".stderr.txt").write_text(stderr_text, encoding="utf-8")
    try:
        result = json.loads(stdout_text)
    except Exception:
        result = None
    answer = (result or {}).get("response")
    cost = (result or {}).get("cost")
    model = (result or {}).get("model")
    status = (result or {}).get("status")
    timing = {
        "case": idx, "slug": slug, "prompt": prompt,
        "started_utc": t0_utc, "wall_s": round(t1 - t0, 3),
        "first_stdout_line_s": round(first_out[0], 3) if first_out[0] is not None else None,
        "returncode": rc, "status": status, "model": model,
        "cost_usd": cost, "answer": answer,
        "stderr_bytes": len(stderr_text.encode("utf-8")),
        "events_bytes": pathlib.Path(str(base) + ".events.jsonl").stat().st_size if pathlib.Path(str(base) + ".events.jsonl").exists() else 0,
    }
    pathlib.Path(str(base) + ".timing.json").write_text(json.dumps(timing, indent=2), encoding="utf-8")
    summary.append(timing)
    print(f"CASE {idx:02d} {slug} rc={rc} status={status} wall={timing['wall_s']}s first_stdout={timing['first_stdout_line_s']}s cost={cost} model={model} answer={str(answer)[:200]!r}")
    if rc != 0 or status != "ok":
        print("STDERR:", stderr_text[-1500:])
        print("STDOUT:", stdout_text[-800:])
        break

(OUTDIR / "cli_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
