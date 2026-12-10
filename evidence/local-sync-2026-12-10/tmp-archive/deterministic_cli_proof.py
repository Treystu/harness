import importlib.util
from pathlib import Path
from unittest.mock import patch

source = Path(__file__).with_name("deterministic_lane_proof.py")
spec = importlib.util.spec_from_file_location("proof_impl_cli", source)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

for attempt in range(1, 4):
    captured = []
    original_session = module.cli._session
    def capture_session(settings, *args, **kwargs):
        engine = original_session(settings, *args, **kwargs)
        captured.append(engine)
        return engine
    with patch.object(module.cli, "_session", side_effect=capture_session):
        result, transport = module.run_cli_once()
    assert len(captured) == 1
    assert captured[0].governor.outstanding == 0.0, captured[0].governor.outstanding
    assert result["status"] == "ok"
    assert len(result["results"]) == 2
    assert all(node["status"] == "ok" for node in result["results"])
    assert all(node["verify"]["passed"] is True for node in result["results"])
    assert all(node["changed"] is True for node in result["results"])
    print("CLI run %d: status=ok nodes=2 changed=[True, True] verify=[True, True] outstanding=0.000000 requests=%d" %
          (attempt, len(transport.posts)))
print("DETERMINISTIC CLI PROOF PASSED")
