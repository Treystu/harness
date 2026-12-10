import json
import os
import re
import sys
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir)))
from harness import cli, session
from harness.config import load_settings
from harness.ledger import AutonomyLedger
from harness.mcp import McpServer


class ThreadSafeResponder:
    def __init__(self):
        self.lock = threading.Lock()
        self.posts = []

    def get(self, url, api_key, timeout=15):
        if url.endswith("/key"):
            return {"data": {"label": "sk-or-v1-proof", "limit": 1.0,
                              "limit_remaining": 1.0, "limit_reset": "daily"}}
        if url.endswith("/models"):
            ids = {"openrouter/free", "google/gemma-4-31b-it:free",
                   "google/gemma-4-26b-a4b-it:free",
                   "inclusionai/ling-3.0-flash-fin:free",
                   "nvidia/nemotron-3-super-120b-a12b:free",
                   "cohere/north-mini-code:free"}
            return {"data": [{"id": mid, "pricing": {"prompt": "0", "completion": "0"}}
                              for mid in sorted(ids)]}
        raise AssertionError(f"unexpected GET: {url}")

    def post(self, url, api_key, payload, timeout=45):
        prompt = "\n".join(str(m.get("content") or "")
                             for m in payload.get("messages", []))
        with self.lock:
            self.posts.append(prompt)
        if not re.search(r"\bFile:\s+", prompt):
            raise AssertionError("unexpected non-apply request: " + prompt[:300])
        return 200, {"choices": [{"message": {
            "content": "HARNESS_READY: confident\nvalue = 2\n"},
            "finish_reason": "stop"}],
            "usage": {"cost": 0.0, "is_byok": False}}


@contextmanager
def in_repo(path):
    old = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(old)


def make_repo(names):
    path = tempfile.mkdtemp(prefix="harness-proof-")
    def git(*args):
        subprocess.run(["git", "-C", path, *args], check=True,
                       capture_output=True, text=True)
    git("init", "-q")
    git("config", "user.name", "proof")
    git("config", "user.email", "proof@example.invalid")
    for name in names:
        with open(os.path.join(path, name), "w", encoding="utf-8") as f:
            f.write("value = 1\n")
    git("add", "-A")
    git("commit", "-qm", "initial")
    return path


def settings(path):
    value = load_settings()
    value.ledger_path = os.path.join(path, "ledger.jsonl")
    value.use_free = True
    value.hourglass_confirm = False
    value.hourglass_parallel = True
    value.hourglass_isolate = True
    value.hourglass_require_attestation = False
    value.max_cost = 0.05
    return value


def run_cli_once():
    path = make_repo(("a.py", "b.py"))
    cfg = settings(path)
    transport = ThreadSafeResponder()
    output_path = os.path.join(path, "result.json")
    args = ["plan", "--goal", "update both values", "--file", "a.py",
            "--file", "b.py", "--execute", "--no-confirm", "--no-attestation",
            "--out", output_path]
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "sk-proof"}), \
         patch.object(cli, "load_settings", return_value=cfg), \
         patch.object(session, "HttpTransport", return_value=transport), \
         patch.object(cli, "HttpTransport", return_value=transport), \
         in_repo(path):
        cli.main(args)
    with open(output_path, encoding="utf-8") as f:
        result = json.load(f)
    assert result["status"] == "ok", result
    assert result["completed_nodes"] == 2, result
    assert len(result["results"]) == 2, result
    for name in ("a.py", "b.py"):
        with open(os.path.join(path, name), encoding="utf-8") as f:
            assert f.read() == "value = 2\n", (name, f.read())
    for node in result["results"]:
        assert node["status"] == "ok", node
        assert node["changed"] is True, node
        assert node["verify"]["passed"] is True, node
    engine = session.apply_session(cfg)
    assert engine.governor.outstanding == 0.0, engine.governor.outstanding
    return result, transport


def run_mcp_once():
    path = make_repo(("a.py",))
    cfg = settings(path)
    transport = ThreadSafeResponder()
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "sk-proof"}), \
         patch.object(session, "HttpTransport", return_value=transport), \
         in_repo(path):
        engine = session.apply_session(cfg)
        ledger = AutonomyLedger(cfg.ledger_path, caller="proof-mcp")
        server = McpServer(
            transport=transport, api_key="sk-proof", governor=engine.governor,
            ledger=ledger, router=engine.router, engine=engine,
            allow_write=True, allow_verify=True, allowed_roots=[path],
            use_free=True,
            hourglass={"confirm": False, "parallel": True, "isolate": True,
                       "require_diff_authorization": False})
        result = server._invoke("plan_and_execute", {
            "goal": "update value", "file": ["a.py"], "execute": True,
            "allow_write": True, "confirm": False,
            "require_diff_authorization": False})
    assert result["status"] == "ok", result
    node = result["results"][0]
    assert node["status"] == "ok", node
    assert node["changed"] is True, node
    assert node["verify"]["passed"] is True, node
    with open(os.path.join(path, "a.py"), encoding="utf-8") as f:
        assert f.read() == "value = 2\n"
    assert engine.governor.outstanding == 0.0, engine.governor.outstanding
    return result


if __name__ == "__main__":
    for attempt in range(1, 4):
        result, transport = run_cli_once()
        print(f"CLI run {attempt}: status={result['status']} nodes={len(result['results'])} "
              f"gates={[r['verify']['passed'] for r in result['results']]} "
              f"requests={len(transport.posts)}")
    result = run_mcp_once()
    print(f"MCP run: status={result['status']} node={result['results'][0]['status']} "
          f"gate={result['results'][0]['verify']['passed']}")
    print("DETERMINISTIC PROOF PASSED")
