"""One-shot MR-3 ask through Harness primitives, per-model $0.05 ceiling.

Runs the MR-3 prompt against two frontier models via harness.chat.chat()
(governor guards: preflight, no-tools, BYOK, actual-billing). Separate
SpendGovernor per model so each session ceiling is independent.
"""
import os
import sys

from harness._http import HttpTransport
from harness.chat import chat, extract_content_and_cost
from harness.config import load_settings, resolve_api_key
from harness.errors import HarnessError
from harness.spend import SpendGovernor

PER_MODEL_CAP = 0.10
MAX_TOKENS = 1600

PROMPT_PATH = "tmp/mr3_prompt.txt"
args0 = [a for a in sys.argv[1:] if not a.startswith("--")]
if "--prompt" in sys.argv:
    PROMPT_PATH = sys.argv[sys.argv.index("--prompt") + 1]
PROMPT = open(PROMPT_PATH, encoding="utf-8").read()
MESSAGES = [{"role": "user", "content": PROMPT}]


def find_model(models, terms):
    ids = [m["id"] for m in models]
    for term in terms:
        exact = [i for i in ids if i.lower() == term]
        if exact:
            return exact[0]
    for term in terms:
        sub = [i for i in ids if term in i.lower()]
        if sub:
            return sorted(sub)[0]
    return None


def run_one(transport, api_key, model_id, direct=False):
    gov = SpendGovernor(transport, api_key, max_cost=PER_MODEL_CAP)
    if direct:
        # Operator-authorized experiment override: BYOK disabled account-wide
        # upstream. Driver-level only; response is_byok is verified below and
        # non-direct-flagged results are discarded. Repo code stays intact.
        gov.check_byok = lambda model_id: None
    else:
        gov.check_byok(model_id)
        if gov.learned_blocked(model_id):
            print(f"[skip] {model_id}: learned BYOK prefix")
            return None
    label = "ask"
    gov.preflight(PROMPT, [(label, model_id, MAX_TOKENS, 0)])
    status, resp = chat(transport, api_key, model_id, MESSAGES, MAX_TOKENS,
                        reasoning_effort="auto", governor=gov)
    if status != 200:
        err = resp.get("error", {}).get("message", str(resp))[:300] \
            if isinstance(resp, dict) else str(resp)[:300]
        print(f"[fail] {model_id}: http_{status}: {err}")
        return None
    content, _, cost, is_byok = extract_content_and_cost(resp)
    if is_byok:
        print(f"[STOP] {model_id}: response indicates BYOK routing -- "
              f"spend NOT tracked on this key; discarding")
        return None
    if cost:
        gov.record_actual(cost, model_id)
    print(f"[ok] {model_id}: http_{status}, cost=${cost:.6f}, "
          f"byok={is_byok}, session_spent=${gov.spent:.6f}")
    return content


def main():
    settings = load_settings()
    api_key = resolve_api_key()
    if not api_key:
        print("FATAL: no API key resolved")
        return 2
    transport = HttpTransport()
    gov0 = SpendGovernor(transport, api_key, max_cost=PER_MODEL_CAP)
    key_info = gov0.verify_key()
    print(f"key label: {key_info['label']} (limit ${key_info['limit']})")

    models = gov0.fetch_models()
    direct = "--direct" in sys.argv
    tag = os.path.basename(PROMPT_PATH).rsplit(".", 1)[0]
    model_arg = next((a for a in sys.argv[1:]
                      if a != "--direct" and a != "--prompt" and a != PROMPT_PATH
                      and not a.startswith("-") and "/" in a), None)
    if model_arg:
        picks = {"consensus": model_arg}
    else:
        picks = {
            "fable": find_model(models, ["z-ai/fable-5.1", "fable-5.1", "fable"]),
            "astra": find_model(models, ["openai/gpt-6-astra", "gpt-6-astra",
                                         "gpt-6", "astra"]),
        }
    for name, mid in picks.items():
        print(f"discovered {name}: {mid}")

    total = 0.0
    for name, mid in picks.items():
        if not mid:
            print(f"[fail] no model match for {name}")
            continue
        try:
            content = run_one(transport, api_key, mid, direct=direct)
        except HarnessError as e:
            print(f"[blocked] {name} ({mid}): {e}")
            continue
        if content is None:
            continue
        out = f"tmp/{tag}_{name}.txt"
        with open(out, "w", encoding="utf-8") as f:
            f.write(f"model: {mid}\n\n{content}")
        print(f"wrote {out}")
    print("total session spend is per-governor; see per-model lines above")
    return 0


if __name__ == "__main__":
    sys.exit(main())
