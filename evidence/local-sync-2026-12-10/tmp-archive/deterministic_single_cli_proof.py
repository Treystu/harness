import json
import os
from unittest.mock import patch
import importlib.util
from pathlib import Path

source = Path(__file__).with_name("deterministic_lane_proof.py")
spec = importlib.util.spec_from_file_location("proof_impl_single", source)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
path = module.make_repo(("a.py",))
cfg = module.settings(path)
transport = module.ThreadSafeResponder()
out = os.path.join(path, "result.json")
captured = []
original_session = module.cli._session
def capture_session(settings, *args, **kwargs):
    engine = original_session(settings, *args, **kwargs)
    captured.append(engine)
    return engine
args = ["plan", "--goal", "update value", "--file", "a.py", "--execute",
        "--no-confirm", "--no-attestation", "--out", out]
with patch.dict(os.environ, {"OPENROUTER_API_KEY": "sk-proof"}), \
     patch.object(module.cli, "load_settings", return_value=cfg), \
     patch.object(module.session, "HttpTransport", return_value=transport), \
     patch.object(module.cli, "HttpTransport", return_value=transport), \
     patch.object(module.cli, "_session", side_effect=capture_session), \
     module.in_repo(path):
    module.cli.main(args)
with open(out, encoding="utf-8") as f:
    result = json.load(f)
node = result["results"][0]
assert result["status"] == "ok", result
assert node["status"] == "ok" and node["verify"]["passed"] is True
assert node["changed"] is True
assert Path(path, "a.py").read_text(encoding="utf-8") == "value = 2\n"
assert captured[0].governor.outstanding == 0.0
print("CLI single: status=ok node=ok changed=True verify=True outstanding=0.000000")
