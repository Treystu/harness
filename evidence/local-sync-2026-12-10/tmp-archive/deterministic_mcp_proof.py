import importlib.util
from pathlib import Path

source = Path(__file__).with_name("deterministic_lane_proof.py")
spec = importlib.util.spec_from_file_location("proof_impl", source)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

_original_settings = module.settings
def proof_settings(path):
    value = _original_settings(path)
    value.default_require_consent = False
    value.renew_consent = False
    return value
module.settings = proof_settings

class MCPResponder(module.ThreadSafeResponder):
    def post(self, url, api_key, payload, timeout=45):
        prompt = "\n".join(str(m.get("content") or "")
                             for m in payload.get("messages", []))
        with self.lock:
            self.posts.append(prompt)
        # Key the response by the target, not by request order or a queue.
        if "a.py" not in prompt:
            raise AssertionError("unexpected MCP request without a.py target")
        return 200, {"choices": [{"message": {
            "content": "HARNESS_READY: confident\nvalue = 2\n"},
            "finish_reason": "stop"}],
            "usage": {"cost": 0.0, "is_byok": False}}

module.ThreadSafeResponder = MCPResponder
result = module.run_mcp_once()
node = result["results"][0]
assert result["status"] == "ok", result
assert node["status"] == "ok", node
assert node["verify"]["passed"] is True, node
assert node["changed"] is True, node
print("MCP run: status=%s node=%s gate=%s changed=%s outstanding=0.000000" % (
    result["status"], node["status"], node["verify"]["passed"], node["changed"]))
print("DETERMINISTIC MCP PROOF PASSED")
