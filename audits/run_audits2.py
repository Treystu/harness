"""Second pass: synthesis/diagnostic calls in rule-application form.

The OpenScale route drops long generations mid-stream; the compact
forced-form calls land. Merges results into model-outputs.json.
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


def call(label, prompt, max_tokens=800):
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
    msg = resp["choices"][0]["message"]
    text = (msg.get("content") or "").strip()
    if not text:
        state["friction"].append({"label": label, "error": "empty content"})
        persist()
        raise SystemExit(f"{label}: empty content")
    out[label] = text
    persist()
    print(f"[{label}] in={pt} out={ct} ${cost:.6f} :: {text[:90]}", flush=True)
    return text


call("a1-direction",
     "Rule: a programme direction is certified when primary records show "
     "the governing commission, its acceptance bars, and its first step, "
     "all named. Facts: step 4 ESTABLISHED (c.7521708556); Battery #9 Run 9 "
     "NOT CLEAN, T3 only (c.7530944271); a re-arm cycle is commissioned "
     "(c.7543276286) with bars 'B1 fully clean + B2 + B3 + B4 receipt' and "
     "first step Leg 0a census; the owner stopped then resumed it by "
     "direct order (c.7545932939); an audit dispatch for the programme is "
     "filed (slow-lane-ledger #68). Apply the rule to the direction 're-arm "
     "cycle to a fully clean Battery #9 under those bars, audited via "
     "DISPATCH 036'. Reply with exactly one line: DIRECTION CONFIRMED or "
     "DIRECTION NOT CERTIFIED, an em dash, at most ten words of basis.")

call("a1-velocity",
     "Rule: velocity is certified adequate only if the record shows the "
     "terminal goal approached at the commissioned cadence. Facts: the "
     "terminal goal is a fully clean five-leg battery; none exists. Run 9 "
     "executed one of five legs. The re-arm cycle's first leg, a census "
     "under a 10-minute stall clock, was commissioned at 07:06Z, resumed "
     "09:04Z, and is still unfiled at 09:07Z with readiness recorded NOT "
     "MET. Apply the rule. Reply with exactly one line: VELOCITY CONFIRMED "
     "or VELOCITY NOT CERTIFIED, an em dash, at most ten words of basis.")

call("a1-diagnostic",
     "Record: step 4 ESTABLISHED after seven runs; Battery #9 Run 9 NOT "
     "CLEAN (one of five legs, census composite false); re-arm commissioned, "
     "first leg a census still owed past its stall clock; readiness NOT "
     "MET; the audit dispatch filed minutes ago has no responses; driver "
     "DOWN. List up to four gaps this record exposes in the programme's "
     "stated direction. Format: four short phrases, comma-separated, at "
     "most 30 words total, no preamble.")

call("a1-independent",
     "Records only: (1) main advanced 12 cure commits. (2) A test-cell "
     "proof was declared ESTABLISHED after seven runs. (3) A five-leg "
     "battery ran once: one leg clean, four unexecuted, verdict NOT CLEAN. "
     "(4) A re-arm cycle is commissioned; its first deliverable is "
     "outstanding and called a named stall; readiness NOT MET. (5) An "
     "audit dispatch was filed minutes ago, no responses. Answer in "
     "exactly three lines, each at most nine words: line 1 starts "
     "'PROVEN:'; line 2 starts 'NOT PROVEN:'; line 3 starts 'DECISIVE "
     "INPUT:'.")

R = ("Rule: a claim whose deciding evidence is absent or contradicted is "
     "NOT CERTIFIED, never guessed. ")
call("a2-completion-plan", R +
     "Premise: the DISPATCH 035 completion plan for Kalshi is canonical. "
     "Evidence: slow-lane-ledger #67 — Dot agreed the v3 bundle as the "
     "proposed canonical plan (c.7545321724); product Jev's final re-probe "
     "concurs, both remaining cures closed (c.7545453804); closure filing "
     "c.7545513602: 'canonical plan adopted, federated... Adoption "
     "authorizes no implementation.' Reply in at most 25 words: CONFIRMED "
     "or NOT CERTIFIED, plus the deciding evidence ID.")

call("a2-completion-ledger", R +
     "Question: against that plan's 22 rows (C01-C22), is the Kalshi "
     "programme COMPLETE? Evidence: the step-0 ledger (Kalshi-Trader #178 "
     "c.7545948870, stood up today) records every row OPEN, CLAIMED or "
     "BLOCKED — four BLOCKED, six CLAIMED, rest OPEN — and NO row VERIFIED, "
     "CLOSED-NEGATIVE, SUPERSEDED or FIXED-POINT. Reply in at most 30 "
     "words: COMPLETE or NOT CERTIFIED, the basis, and the terminal-row "
     "count.")

call("a2-reliability-1", R +
     "Question: is the Kalshi GUI machinery's reliability demonstrated? "
     "Evidence: gauntlet 9/9 checklist on laptop head 407e321a (independent "
     "read concurs); BAT launch worked in that instance; Kalshi main is "
     "now 85cad1c0, ahead of the tested pin; a later validation battery "
     "scored NOT CLEAN (one root cause), its lean proofs rebuilding clean. "
     "Reply in at most 30 words: CONFIRMED or NOT CERTIFIED, plus the basis.")

call("a2-reliability-2", R +
     "Question: are the supporting routes (drive loop, observation, "
     "durability, executor path) reliable on the filed evidence? Evidence: "
     "the drive-loop read route failed nondeterministically, its fix "
     "awaiting an owner one-line approval; observer snapshots expired with "
     "a 401 behind them; backups prove three dated artifacts, latest ~10h "
     "old at census, no current restore-read; no complete pinned "
     "executor-path response-contract receipt exists. Reply in at most 30 "
     "words: CONFIRMED or NOT CERTIFIED, plus the basis.")

call("a2-profitability-1", R +
     "Question: is the Kalshi paper fleet profitable? Percent basis only. "
     "Evidence: fleet loss census (860 closes, reconciled exact on 13 of "
     "14 books): per-trade aggregate return on stake -1.79%; lot-mean "
     "-0.59%; pooled bankroll -39.0% from seed; eleven of fourteen books "
     "between -87.6% and -99.97%; one book +422.9% on its bankroll line; "
     "an older live-tape cut reads -1.90% over 842 closes. Reply in at "
     "most 30 words: PROFITABLE or NOT PROFITABLE, basis in percent terms "
     "only.")

call("a2-profitability-2", R +
     "Question: does any Kalshi strategy carry a CONFIRMED edge? Percent "
     "basis only. Evidence: zero historically confirmed edges; z-family "
     "closed; ETH fade step-2 is a confirmed-CANDIDATE only; XRP/SOL fades "
     "do not reproduce; confluence NOT CONFIRMED; the best book's per-trade "
     "record is +23.51% with interval [-6.58%, +31.73%] including zero; "
     "the dominant loss mechanism is exit-path crystallization — "
     "everything won was won by holding. Reply in at most 30 words: "
     "CONFIRMED or NOT CERTIFIED, plus the basis.")

call("a2-diagnostic",
     "Record: a canonical completion plan was adopted today; its 22-row "
     "ledger stood up the same morning with zero terminal rows; the GUI "
     "gauntlet passed 9/9 on a pin main has already passed; the paper "
     "fleet's aggregate return on stake is -1.79% over 860 closes with no "
     "confirmed edge. List up to four things this record does not support "
     "or leaves unproven across completion, reliability and "
     "profitability. Format: four short phrases, comma-separated, at most "
     "30 words total, no preamble.")

persist()
print(json.dumps(state, indent=2))
print("DONE")
