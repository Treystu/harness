#!/usr/bin/env python3
"""Run the free-pool admission baseline (harness/free_baseline.py) live.

Usage:
    python3 scripts/run_free_baseline.py MODEL [MODEL ...] \
        [--out packs/free_baseline.records.json] [--raw /tmp/raw.jsonl]

Every call goes through Harness itself -- load_settings with the free
preset, a SpendGovernor, and chat_routed -- so the run is also the
dogfood proof: only $0 models can dispatch, the governor's spend must
read $0.00 at the end, and 429/503 responses are retried (recorded in
the raw log) rather than escalated to anything paid. No key is printed;
the OpenRouter key resolves from the operator's configured key file.
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from harness._http import HttpTransport  # noqa: E402
from harness.chat import chat_routed, extract_content_and_cost  # noqa: E402
from harness.config import load_settings, resolve_api_key  # noqa: E402
from harness.free_baseline import run_baseline  # noqa: E402
from harness.spend import SpendGovernor  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="+")
    ap.add_argument("--out", default=None)
    ap.add_argument("--raw", default=None)
    ap.add_argument("--max-tokens", type=int, default=400)
    args = ap.parse_args()

    settings = load_settings(overrides={"model_preset": "free"})
    transport = HttpTransport()
    api_key = resolve_api_key() or ""
    governor = SpendGovernor(transport, api_key,
                             max_cost=settings.max_cost)
    raw = open(args.raw, "a", encoding="utf-8") if args.raw else None

    def complete(model, prompt, max_tokens):
        last_error = None
        for attempt in range(3):
            started = time.monotonic()
            try:
                status, resp = chat_routed(
                    transport, api_key, model,
                    [{"role": "user", "content": prompt}], max_tokens,
                    governor=governor, settings=settings)
            except Exception as exc:  # transport-level failure: retry
                status, resp = None, {}
                last_error = str(exc)
            latency = round(time.monotonic() - started, 3)
            content = ""
            cost = None
            if status == 200:
                try:
                    content, _finish, cost, _byok = \
                        extract_content_and_cost(resp)
                except Exception:
                    content = ""
            if raw:
                raw.write(json.dumps({
                    "model": model, "attempt": attempt, "status": status,
                    "latency_s": latency, "cost": cost,
                    "error": last_error,
                    "content_head": (content or "")[:200],
                }) + "\n")
                raw.flush()
            if status == 200:
                return content or ""
            if status in (429, 503) or status is None:
                time.sleep(2 * (attempt + 1))
                continue
            raise RuntimeError(f"HTTP {status} for {model}: {last_error}")
        raise RuntimeError(f"exhausted retries for {model}: {last_error}")

    records = {}
    if args.out and os.path.exists(args.out):
        with open(args.out, encoding="utf-8") as f:
            records = json.load(f).get("models", {})
    for model in args.models:
        record = run_baseline(complete, model, max_tokens=args.max_tokens)
        record["baselined_at"] = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        record["route"] = ("kilo-keyless" if model.startswith("kilo/")
                           else "openrouter-key")
        records[model] = record
        print(f"{model}: accuracy={record['accuracy']:.2f} "
              f"admitted={len(record['admitted_activities'])}/"
              f"{len(record['activities'])} "
              f"errors={record['operational']['errors']}")
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump({
                "schema": "free-baseline/v1",
                "note": ("Probationary per-model x per-activity tiers "
                         "from harness/free_baseline.py. A model is "
                         "admitted to the free ladder only for "
                         "activities with tier >= 1."),
                "models": records,
            }, f, indent=1, sort_keys=True)
    print(f"governor spent: ${governor.spent:.6f}")
    if raw:
        raw.close()
    return 0 if governor.spent == 0.0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
