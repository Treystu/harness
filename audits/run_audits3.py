"""Third pass: micro fact-checks whose conjunction carries the
direction/velocity verdicts, plus one-gap diagnostic calls.
Merges into model-outputs.json.
"""
import json
import sys

sys.path.insert(0, "/home/hatch/workspace/harness-tinsel-eval")
from harness._http import HttpTransport
from harness.chat import chat
from harness.direct_compat import cost_estimate, resolve_offer

MODEL = "openscale/deepseek/deepseek-v4.1-flash"
CAP = 0.50
OUT = "/home/hatch/workspace/harness-tinsel-eval/audits/evidence/model-outputs.json"

offer = resolve_offer(MODEL)
d = json.load(open(OUT))
state, out = d["state"], d["outputs"]


def persist():
    json.dump({"state": state, "outputs": out}, open(OUT, "w"), indent=2)


def call(label, prompt, max_tokens=700):
    if label in out:
        print(f"[{label}] done — skip", flush=True)
        return out[label]
    if state["spend"] >= CAP:
        raise SystemExit("CAP reached")
    messages = [{"role": "user", "content": prompt}]
    resp = None
    for attempt in range(3):
        try:
            status, resp = chat(HttpTransport(), None, MODEL, messages,
                                max_tokens)
            break
        except Exception as exc:
            state["friction"].append(
                {"label": label, "attempt": attempt + 1,
                 "error": f"{type(exc).__name__}: {str(exc)[:110]}"})
            persist()
            print(f"[{label}] FRICTION {type(exc).__name__} "
                  f"({attempt + 1}/3)", flush=True)
            if attempt == 2:
                raise
    usage = resp.get("usage") or {}
    pt = int(usage.get("prompt_tokens") or 0)
    ct = int(usage.get("completion_tokens") or 0)
    cost = cost_estimate(offer, pt, ct)
    state["spend"] += cost
    state["calls"].append({"label": label, "resolved_model": resp.get("model"),
                            "prompt_tokens": pt, "completion_tokens": ct,
                            "cost_usd": round(cost, 6),
                            "running_spend": round(state["spend"], 6)})
    text = (resp["choices"][0]["message"].get("content") or "").strip()
    if not text:
        state["friction"].append({"label": label, "error": "empty content"})
        persist()
        raise SystemExit(f"{label}: empty content")
    out[label] = text
    persist()
    print(f"[{label}] in={pt} out={ct} ${cost:.6f} :: {text[:90]}", flush=True)
    return text


F = ("Fact-check. Reply with exactly one line: the stated fact, then "
     "CONFIRMED or NOT CERTIFIED, then an em dash, then at most eight "
     "words of basis.\nFact: ")

call("a1-dir-b", F +
     "the re-arm cycle's stand-up bars are B1 fully clean battery score "
     "plus B2, B3 and B4 receipts. Records: resumption filing #1061 "
     "c.7545932939 states 'Stand-up bars unchanged (B1 fully clean + B2 "
     "+ B3 + B4 receipt)'.")

call("a1-dir-c", F +
     "the re-arm cycle's first step is the Leg 0a pinned census. "
     "Records: gate pointer #1056 c.7543278820 states 'Leg 0a census "
     "first'; resumption c.7545932939 states the same ordering.")

call("a1-vel-a", F +
     "a fully clean Battery #9 exists on the record. Records: Run 9's "
     "independent score (c.7530944271) is NOT CLEAN — one of five legs "
     "executed; no other battery run is scored clean anywhere in the "
     "record.")

call("a1-vel-b", F +
     "the Leg 0a census was filed inside its 10-minute stall clock. "
     "Records: the cycle was commissioned 2026-12-09T07:06Z and resumed "
     "09:04Z with the clock running from the resumption filing; at "
     "09:07Z no Leg 0a filing appears on harness #1061 or #1056.")

call("a1-diagnostic-1",
     "From this record — step 4 established after seven runs; Battery "
     "#9 Run 9 NOT CLEAN with four of five legs unexecuted; re-arm first "
     "leg still owed; readiness NOT MET — name the single largest gap. "
     "Reply: one phrase, at most ten words, no preamble.")

call("a1-diagnostic-2",
     "From this record — the audit dispatch for the driver programme "
     "(slow-lane-ledger #68) was filed at 09:03Z and shows zero comments "
     "at 09:07Z; the programme's completion audit has not begun on its "
     "surface — name the gap this creates. Reply: one phrase, at most "
     "ten words, no preamble.")

call("a1-independent",
     "Records only: (1) main advanced 12 cure commits. (2) A test-cell "
     "proof was declared ESTABLISHED after seven runs. (3) A five-leg "
     "battery ran once: one leg clean, four unexecuted, verdict NOT "
     "CLEAN. (4) A re-arm cycle is commissioned; its first deliverable "
     "is outstanding and called a named stall; readiness NOT MET. (5) "
     "An audit dispatch was filed minutes ago, no responses. Answer in "
     "exactly three lines, each at most nine words: line 1 starts "
     "'PROVEN:'; line 2 starts 'NOT PROVEN:'; line 3 starts 'DECISIVE "
     "INPUT:'.")

call("a2-diagnostic-1",
     "From this record — a canonical Kalshi completion plan adopted "
     "today; its 22-row ledger stood up the same morning with zero "
     "terminal rows — name the single largest completion gap. Reply: "
     "one phrase, at most ten words, no preamble.")

call("a2-diagnostic-2",
     "From this record — the Kalshi GUI gauntlet passed 9/9 on laptop "
     "pin 407e321a while Kalshi main already stands at 85cad1c0 — name "
     "the reliability gap this creates. Reply: one phrase, at most ten "
     "words, no preamble.")

persist()
print(json.dumps(state, indent=2))
print("DONE")
