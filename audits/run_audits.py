"""Flush-out audits via the local Harness on the OpenScale route.

Judge: openscale/deepseek/deepseek-v4.1-flash (direct-compat lane).
Finding from the first attempts: long generations die mid-stream on
this provider route (IncompleteRead -> ProviderUsageUnknown), so the
audit is decomposed into small single-judgment calls — one premise or
one evidence item per call, terse verdicts. Transport failures are
FRICTION (flush-out definition s.8), logged, retried once.
Spend tracked with direct_compat.cost_estimate; hard cap $0.50.
Diagnostics and scoring are separate calls (s.6).
"""
import hashlib
import json
import sys

sys.path.insert(0, "/home/hatch/workspace/harness-tinsel-eval")

from harness._http import HttpTransport
from harness.chat import chat
from harness.direct_compat import cost_estimate, resolve_offer

MODEL = "openscale/deepseek/deepseek-v4.1-flash"
CAP = 0.50
EV = "/home/hatch/workspace/harness-tinsel-eval/audits/evidence"
OUT = f"{EV}/model-outputs.json"

offer = resolve_offer(MODEL)
state = {"spend": 0.0, "pin": None, "calls": [], "friction": []}
out = {}
if __import__("os").path.exists(OUT):
    prior = json.load(open(OUT))
    out = prior.get("outputs", {})
    state["spend"] = prior["state"].get("spend", 0.0)
    state["pin"] = prior["state"].get("pin")
    state["calls"] = prior["state"].get("calls", [])
    state["friction"] = prior["state"].get("friction", [])
    print(f"resuming: {len(out)} calls done, spend ${state['spend']:.6f}",
          flush=True)


def persist():
    with open(OUT, "w") as f:
        json.dump({"state": state, "outputs": out}, f, indent=2)


def call(label, prompt, max_tokens=800):
    if label in out:
        print(f"[{label}] already done — skipped", flush=True)
        return out[label]
    if state["spend"] >= CAP:
        raise SystemExit(f"HARD CAP ${CAP} reached before {label}")
    messages = [{"role": "user", "content": prompt}]
    status = resp = None
    for attempt in range(3):
        try:
            status, resp = chat(HttpTransport(), None, MODEL, messages,
                                max_tokens)
            break
        except Exception as exc:
            state["friction"].append(
                {"label": label, "attempt": attempt + 1,
                 "error": f"{type(exc).__name__}: {str(exc)[:120]}"})
            persist()
            print(f"[{label}] FRICTION {type(exc).__name__} "
                  f"(attempt {attempt + 1}/3)", flush=True)
            if attempt == 2:
                raise
    if status != 200 or not isinstance(resp, dict):
        raise SystemExit(f"call {label}: HTTP {status}: {str(resp)[:200]}")
    usage = resp.get("usage") or {}
    pt = int(usage.get("prompt_tokens") or 0)
    ct = int(usage.get("completion_tokens") or 0)
    cost = cost_estimate(offer, pt, ct)
    state["spend"] += cost
    if state["pin"] is None:
        state["pin"] = resp.get("model")
    state["calls"].append({"label": label, "resolved_model": resp.get("model"),
                            "prompt_tokens": pt, "completion_tokens": ct,
                            "cost_usd": round(cost, 6),
                            "running_spend": round(state["spend"], 6)})
    msg = resp["choices"][0]["message"]
    text = (msg.get("content") or "").strip()
    if not text:
        state["friction"].append(
            {"label": label, "error": "empty content (reasoning consumed "
                                      "budget); retried at 1500 tokens"})
        persist()
        print(f"[{label}] EMPTY content — retry at 1500 tokens", flush=True)
        return call(label, prompt + "\nAnswer first, in one short line.",
                    max_tokens=1500)
    out[label] = text
    persist()
    print(f"[{label}] in={pt} out={ct} ${cost:.6f} :: {text[:90]}", flush=True)
    return text


RULES = ("Rule: a later primary record supersedes an earlier statement of "
         "the same fact; a claim whose deciding evidence is absent is NOT "
         "CERTIFIED, never guessed.\n")

# ================= AUDIT 1 — driver premises, one call each =================
A1 = {
 "p1": ("Premise P1: the pin of record for the harness repo equals origin/main.\n"
        "Evidence: GitHub API read 2026-12-09: origin/main = "
        "b1aacf53a62d61e820024295a5cde6e329be46cb; the oversight record names "
        "b1aacf53 as the current pin; compare 22132f80...b1aacf53 shows 12 "
        "commits, tip = merge of PR #1071."),
 "p2": ("Premise P2: drive-order step 4 (WA native T3 cell proof) is established.\n"
        "Evidence: run-6 score conflict resolved final (harness #1056 "
        "c.7519753605); run 7 executed under authorization c.7521433939 "
        "(receipt c.7521595717: completed, all_steps_ok, 12/12 steps); "
        "Verification's independent score c.7521672970 demonstrates all three "
        "scoring terms; gate disposition c.7521708556: 'step 4 is ESTABLISHED'."),
 "p3": ("Premise P3: the driver is DOWN / NO-GO, the first TRUE DELIVERED is "
        "still outstanding, and A6 stays OPEN until a fully clean Battery #9.\n"
        "Evidence: gate disposition c.7521708556 states all three; every "
        "step-5 filing on #1056 repeats 'Driver DOWN; NO-GO stands'; no filing "
        "on any read surface claims a TRUE DELIVERED."),
 "p4": ("Verify this stated fact: Battery #9 Run 9 was scored NOT CLEAN "
        "with only the T3 leg executed. The deciding record, Verification's "
        "independent score c.7530944271, states verbatim: 'VERDICT: NOT "
        "CLEAN as a battery score... RESULT: T3 leg substantively clean - "
        "census composite false - 4/5 legs not executed - battery ends "
        "STOPPED with driver DOWN (verified).' The gate accepted that score "
        "at c.7531232877. Does the quoted record support the stated fact?"),
 "p5": ("Premise P5: the live direction is the Battery #9 re-arm cycle — "
        "Leg 0a pinned census first, 10-minute stall clock per leg, stand-up "
        "bars B1 fully clean + B2 + B3 + B4 receipt, readiness NOT MET.\n"
        "Evidence: commissioning #1061 c.7543276286 names Leg 0a 'the cycle's "
        "standing named stall until it lands' and readiness NOT MET; owner "
        "stop c.7544796312; resumption c.7545932939 under the owner's "
        "2026-12-08 23:03 HST order reactivates the commissioning with Leg 0a "
        "first and the same bars; no Leg 0a filing appears on #1061 or #1056 "
        "as of 2026-12-09T09:07Z."),
 "p6": ("Premise P6: from the DISPATCH 035 Kalshi plan only the efficiency "
        "form transfers to the driver lane, and DISPATCH 036 is the driver's "
        "own dispatch, its full text on a primary surface.\n"
        "Evidence: D035 v2 part 1 (slow-lane-ledger #67 c.7545101303): 'The "
        "driver's readiness plan, testing and authority transfer require "
        "their own later dispatch; only the efficiency form carries over.' "
        "DISPATCH 036 = slow-lane-ledger issue #68, filed 2026-12-09T09:03Z, "
        "full commission text in the issue body."),
 "p7": ("Premise P7: WA's suspension is preserved inside the re-arm commission.\n"
        "Evidence: commissioning #1061 c.7543276286 as summarized on #1056 "
        "c.7543278820: 'WA suspension preserved'; DISPATCH 036's body repeats "
        "'WA suspension preserved'."),
 "p8": ("Premise P8: the battery-instrument cures have landed on harness main.\n"
        "Evidence: compare 22132f80...b1aacf53 lists three armer/opener cure "
        "rounds (sampler progression, identity join, read-only sampler "
        "liveness) merged via PR #1071 at b1aacf53, the current origin/main."),
 "p9": ("Premise P9: DISPATCH 036 is in the GPT lane's hands and being worked.\n"
        "Evidence: slow-lane-ledger issue #68 filed 2026-12-09T09:03:24Z has "
        "ZERO comments as of 2026-12-09T09:07Z; no ack token (ACK-036-7f903117) "
        "appears anywhere on the issue."),
}
for key, premise in A1.items():
    call(f"a1-{key}", RULES + premise +
         "\nReply in at most 30 words: CONFIRMED or NOT CERTIFIED, plus the "
         "deciding evidence ID.")

call("a1-direction", RULES +
     "Summary of record: step 4 ESTABLISHED (c.7521708556); Battery #9 Run 9 "
     "NOT CLEAN, T3 only (c.7530944271); re-arm cycle commissioned "
     "(c.7543276286), stopped by the owner, resumed under his direct order "
     "(c.7545932939) with Leg 0a census first and stand-up bars B1+B2+B3+B4; "
     "driver DOWN/NO-GO; DISPATCH 036 filed for the completion audit "
     "(slow-lane-ledger #68).\n"
     "Question: is the programme's DIRECTION — re-arm cycle to a fully clean "
     "Battery #9 under those bars, audited via DISPATCH 036 — certified by "
     "this record? Reply in at most 40 words: CONFIRMED or NOT CERTIFIED, "
     "plus the basis.")

call("a1-velocity", RULES +
     "Summary of record: step 4 was established 2026-12-08T15:25Z after runs "
     "4-7; Battery #9 opened and Run 9 was scored NOT CLEAN at 20:54Z the "
     "same day (T3 only, 4 of 5 legs unexecuted); the re-arm cycle was "
     "commissioned 2026-12-09T07:06Z, halted by an owner stop, resumed "
     "09:04Z; its first leg (Leg 0a census) is a named stall, not yet filed "
     "at 09:07Z; no fully clean battery exists yet.\n"
     "Question: is the programme's VELOCITY — its demonstrated rate of "
     "progress toward a fully clean battery — certified as adequate by this "
     "record? Reply in at most 40 words: CONFIRMED or NOT CERTIFIED, plus "
     "the basis.")

call("a1-diagnostic",
     "DIAGNOSTIC pass — hunt gaps only. Record: step 4 ESTABLISHED "
     "(c.7521708556); Battery #9 Run 9 NOT CLEAN, T3 only, census composite "
     "zero_orphan=False (c.7530944271); re-arm commissioned c.7543276286, "
     "Leg 0a census owed and unfiled, readiness NOT MET; owner stop then "
     "resumption c.7545932939; DISPATCH 036 filed 09:03Z, zero comments; "
     "pin b1aacf53 = origin/main.\n"
     "Name, in at most 60 words, the gaps or unsupported aspects in this "
     "programme's stated direction that the record itself exposes.")

call("a1-independent",
     "Records only: (1) origin/main b1aacf53, 12 battery-instrument cure "
     "commits past the prior pin. (2) A gate disposition of 2026-12-08 "
     "declares a test-cell proof ESTABLISHED after seven runs. (3) A "
     "five-leg battery ran once: one leg clean, four unexecuted, battery "
     "verdict NOT CLEAN. (4) A re-arm cycle is commissioned; its first "
     "deliverable, a census, is outstanding and called a named stall; "
     "readiness is recorded NOT MET. (5) An audit dispatch for this "
     "programme was filed minutes ago and has no responses.\n"
     "From these records alone, in at most 60 words: what is proven, what "
     "is not, and the single decisive outstanding input.")

# ================= AUDIT 2 — Kalshi =================
call("a2-completion-plan", RULES +
     "Premise: the DISPATCH 035 completion plan for Kalshi is canonical.\n"
     "Evidence: slow-lane-ledger #67 — Dot agreed the v3 bundle (v2 parts "
     "1-2 + v2.1 + v3) as the proposed canonical plan (c.7545321724); "
     "product Jev's final re-probe concurs, both remaining cures closed "
     "(c.7545453804); closure filing c.7545513602: 'canonical plan adopted, "
     "federated... Adoption authorizes no implementation.'\n"
     "Reply in at most 30 words: CONFIRMED or NOT CERTIFIED, plus the "
     "deciding evidence ID.")

call("a2-completion-ledger", RULES +
     "Question: against that canonical plan's 22 rows (C01-C22), is the "
     "Kalshi programme COMPLETE?\n"
     "Evidence: the step-0 completion ledger stood up on Kalshi-Trader #178 "
     "c.7545948870 (2026-12-09T09:04Z) records every row as OPEN, CLAIMED or "
     "BLOCKED — C01 BLOCKED, C05b BLOCKED, C07 BLOCKED/OWNER, C19 BLOCKED, "
     "six rows CLAIMED, the rest OPEN — and NO row as VERIFIED, "
     "CLOSED-NEGATIVE, SUPERSEDED or FIXED-POINT. The ledger's window 1 "
     "opened 09:02Z the same morning.\n"
     "Reply in at most 40 words: COMPLETE or NOT COMPLETE (NOT CERTIFIED), "
     "plus the basis and the count of terminal rows.")

call("a2-reliability-1", RULES +
     "Question: is the Kalshi GUI machinery's reliability demonstrated?\n"
     "Evidence: gauntlet 9/9 archived checklist on laptop head 407e321a "
     "(FB-REQ 32; an independent read concurs); the BAT launch route worked "
     "in that instance; but Kalshi-Trader main is now 85cad1c0 — the tested "
     "pin is already behind main; and a later validation battery (Iter 290) "
     "scored NOT CLEAN with one root cause, though its lean proofs rebuild "
     "clean from scratch.\n"
     "Reply in at most 40 words: CONFIRMED or NOT CERTIFIED, plus the basis.")

call("a2-reliability-2", RULES +
     "Question: are the Kalshi fleet's supporting routes (drive loop, "
     "observation, durability, executor path) reliable on the filed "
     "evidence?\n"
     "Evidence: the drive-loop read route failed nondeterministically "
     "(helper selection by omission; fix awaits an owner one-line "
     "approval); observer snapshots expired 2026-12-09T07:52Z with a 401 "
     "behind them; the backup branch proves three dated artifacts with the "
     "latest ~10h old at census and no current restore-read; no independent "
     "complete pinned executor-path response-contract receipt exists.\n"
     "Reply in at most 40 words: CONFIRMED or NOT CERTIFIED, plus the basis.")

call("a2-profitability-1", RULES +
     "Question: is the Kalshi paper fleet profitable? Percent basis only.\n"
     "Evidence: fleet loss census (cut 2026-12-09T04:59Z, 860 closes, "
     "reconciled exact on 13 of 14 books): per-trade aggregate return on "
     "stake -1.79%; lot-mean -0.59%; pooled bankroll line -39.0% from seed; "
     "eleven of fourteen books between -87.6% and -99.97%; one book +422.9% "
     "on its bankroll line. An older live-tape cut reads -1.90% over 842 "
     "closes.\n"
     "Reply in at most 40 words: PROFITABLE or NOT PROFITABLE, plus the "
     "basis in percent terms only.")

call("a2-profitability-2", RULES +
     "Question: does any Kalshi strategy carry a CONFIRMED edge on this "
     "record? Percent basis only.\n"
     "Evidence: zero historically confirmed edges; the z-family is closed; "
     "the ETH fade step-2 result is a confirmed-CANDIDATE only; XRP/SOL "
     "fades do not reproduce; confluence is NOT CONFIRMED; the best single "
     "book's per-trade record is +23.51% with an interval of [-6.58%, "
     "+31.73%], which includes zero; the dominant loss mechanism is "
     "exit-path crystallization at peak stakes — everything won was won by "
     "holding.\n"
     "Reply in at most 40 words: CONFIRMED or NOT CERTIFIED, plus the basis.")

call("a2-diagnostic",
     "DIAGNOSTIC pass — hunt gaps only. Record: a canonical completion plan "
     "was adopted today; its 22-row ledger stood up the same morning with "
     "zero terminal rows; the GUI gauntlet passed 9/9 on a pin main has "
     "already passed; the paper fleet's aggregate return on stake is "
     "-1.79% over 860 closes with no confirmed edge.\n"
     "Name, in at most 60 words, what this record does not support or "
     "leaves unproven across completion, reliability and profitability.")

for name, text in (("driver", open(f"{EV}/dossier-driver.txt").read()),
                   ("kalshi", open(f"{EV}/dossier-kalshi.txt").read())):
    state.setdefault("dossier_hashes", {})[name] = \
        hashlib.sha256(text.encode()).hexdigest()
persist()
print(json.dumps(state, indent=2))
print("DONE")
