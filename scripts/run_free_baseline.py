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
from harness.chat import (REASONING_FALLBACK_PREFIX, chat_routed,  # noqa: E402
                          extract_content_and_cost, valid_reported_cost)
from harness.config import load_settings, resolve_api_key  # noqa: E402
from harness.direct_compat import provider_for  # noqa: E402
from harness.errors import HarnessError  # noqa: E402
from harness.free_baseline import run_baseline  # noqa: E402
from harness.spend import SpendGovernor  # noqa: E402


#: Route labels that break the "<provider>-key" pattern, taken from the
#: committed baseline records: Kilo's gateway is keyless, and the
#: Cloudflare/Google lanes are recorded as connector routes.
_ROUTE_LABELS = {
    "kilo": "kilo-keyless",
    "cloudflare": "cloudflare-connector",
    "googleai": "googleai-connector",
}


def _route_label(model):
    """The route a baselined model actually dispatched through.

    Derived from the model's own backend (direct_compat.provider_for),
    never assumed: a TokenRouter/NIM/Z.ai/Cloudflare/Google model is not
    an "openrouter-key" call. Non-direct ids are OpenRouter's.
    """
    try:
        provider = provider_for(model)
    except HarnessError:
        return "openrouter-key"
    return _ROUTE_LABELS.get(provider, f"{provider}-key")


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
            # Per-attempt error state: an attempt's raw-log row and any
            # raised message name THIS attempt's failure, never a stale
            # error carried over from an earlier attempt.
            last_error = None
            started = time.monotonic()
            try:
                status, resp = chat_routed(
                    transport, api_key, model,
                    [{"role": "user", "content": prompt}], max_tokens,
                    governor=governor, settings=settings,
                    bill_to_governor=False)
            except Exception as exc:  # transport-level failure: retry
                status, resp = None, {}
                last_error = f"{type(exc).__name__}: {exc}"
            latency = round(time.monotonic() - started, 3)
            content = ""
            cost = None
            billed = None
            cost_unknown = False
            if status == 200:
                try:
                    content, _finish, cost, _byok = \
                        extract_content_and_cost(resp)
                except Exception:
                    content = ""
                if content and content.startswith(
                        REASONING_FALLBACK_PREFIX):
                    # Reasoning-only output is not an answer: the probe
                    # checkers must never score a reasoning trace, and
                    # the response counts as empty downstream.
                    content = ""
                if not valid_reported_cost(cost):
                    # Null/absent/unusable cost is UNKNOWN, never free:
                    # the run's $0 claim rests on every call's cost
                    # being established, so an unpriced response stops
                    # the run (raised after the raw row below, like the
                    # billed stop) instead of passing as a $0 call --
                    # the chat lanes' own rule, applied at the runner.
                    cost_unknown = True
                elif cost > 0:
                    # Book every nonzero reported charge with the
                    # governor BEFORE any $0 claim is made on this run
                    # (the record_actual/record_overrun pattern chat.py
                    # uses), and stop: a billed "free" call is evidence
                    # the run must surface, not absorb.
                    try:
                        governor.record_actual(cost, model)
                    except HarnessError:
                        governor.record_overrun(cost, model)
                    billed = cost
            elif status is not None:
                try:
                    body = json.dumps(resp)[:300]
                except Exception:
                    body = str(resp)[:300]
                last_error = f"HTTP {status}: {body}"
            if raw:
                raw.write(json.dumps({
                    "model": model, "attempt": attempt, "status": status,
                    "latency_s": latency, "cost": cost,
                    "error": last_error,
                    "content_head": (content or "")[:200],
                }) + "\n")
                raw.flush()
            if cost_unknown:
                raise RuntimeError(
                    f"usage cost unknown for {model} (provider "
                    f"reported {cost!r}); refusing to treat the "
                    f"response as free")
            if billed is not None:
                raise RuntimeError(
                    f"nonzero cost ${billed:.6f} reported for free "
                    f"model {model}; booked with the governor, "
                    f"stopping the run")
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
        record["route"] = _route_label(model)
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
