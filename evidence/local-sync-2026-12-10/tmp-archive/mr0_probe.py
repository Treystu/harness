"""MR-0 hermetic probe: does a consent probe's cost exceed a tier-0-style
$0.01 task ceiling and kill the node at consent?

Hermetic: FakeTransport, JUDGE priced at $5/M prompt so a ~4K-token consent
probe bills ~$0.02 > $0.01. Expect HarnessError("consent cost exceeded task
ceiling") when consent is required -- and NO such error when consent is not
required (the plan lane's posture).
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._applyfixture import ApplyFixture, CHANGED, JUDGE
from harness.errors import HarnessError

fx = ApplyFixture()
fx.setUp()
try:
    # Consent accepts; the apply that follows would succeed if reached.
    posts = [{"choices": [{"message": {"content": json.dumps({"decision": "accept"})},
                           "finish_reason": "stop"}],
              "usage": {"prompt_tokens": 3000, "completion_tokens": 10,
                        "is_byok": False}},
             {"choices": [{"message": {"content": CHANGED}, "finish_reason": "stop"}],
              "usage": {"cost": 0.0, "is_byok": False}}]
    # JUDGE at $5/M prompt: a 4-5K-token consent probe costs ~$0.02+.
    fake, gov, ledger, engine = fx.make_env(posts=posts, models=[
        {"id": "deepseek/deepseek-chat", "pricing": {"prompt": "0.00000001", "completion": "0.00000002"}},
        {"id": JUDGE, "pricing": {"prompt": "0.000005", "completion": "0.00000001"}},
    ])
    path = fx.make_file(("x = 1  # " + "p" * 90 + "\n") * 480)
    big_instruction = "Refactor this module carefully."

    # Lane A: consent required (the default apply posture).
    try:
        res = engine.apply_edit(file_path=path, instruction=big_instruction,
                                task_max_cost=0.01, require_consent=True,
                                allow_verify=False)
        print("A) consent-required: NO error; status:", res.get("status"),
              "cost:", res.get("cost"))
    except HarnessError as e:
        print("A) consent-required: HarnessError ->", str(e)[:90])

    # Lane B: consent waived (the plan lane's posture; same tight ceiling).
    res = engine.apply_edit(file_path=path, instruction=big_instruction,
                            task_max_cost=0.01, require_consent=False,
                            allow_verify=False)
    print("B) consent-waived: status:", res.get("status"), "cost:", res.get("cost"))
finally:
    fx.tearDown()
