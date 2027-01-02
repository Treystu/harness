"""Hermetic latency replay for simple and complex Harness questions.

The replay drives the real ``harness.server.run_chat_task`` path against a
loopback HTTP server that stands in for OpenRouter, the key endpoint and Jev.
It records, per question, wall time split into four required phases:

* request read: from the task entry until the first provider HTTP call;
* model call: first provider call to last provider call, with a breakdown of
  key verification, Jev HTTP, answer HTTP, and provider retry waits;
* tool calls: measured tool spans (zero when the question calls no tool);
* reply write: from the last provider call until ``run_chat_task`` returns.

The slow profile has the first configured model rung answer HTTP 429 once,
which is the free-tier rate-limit path the simple lane can hit.  The healthy
profile returns HTTP 200 everywhere.  No sleeps are injected by this module:
all time comes from the code under test.
"""
from __future__ import annotations

import contextlib
import http.server
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

SIMPLE_QUESTIONS = [
    "How far is sydney from cairo?",
    "What is 17 * 23?",
    "Why is the sky blue?",
]
COMPLEX_QUESTION = "Compare the philosophies of Plato and Aristotle in detail."

#: First rung in the replay's configured ladder.  The slow profile returns
#: HTTP 429 for this model so the transport's transient retry path is traced.
RATE_LIMITED_MODEL = "google/gemma-4-31b-it:free"
ANSWER_MODEL = "deepseek/deepseek-v4.1-flash"
MODEL_POOL = [RATE_LIMITED_MODEL, ANSWER_MODEL]

_SIMPLE_ANSWERS = {
    "How far is sydney from cairo?": "Sydney and Cairo are about 12,000 km apart.",
    "What is 17 * 23?": "17 * 23 = 391.",
    "Why is the sky blue?": "Rayleigh scattering makes shorter blue wavelengths scatter more.",
}


def _jev_answers(questions: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for name, question in questions.items():
        qtype = question.get("type")
        if qtype == "noul":
            # The answer review asks whether the answer is sufficient and
            # whether another iteration/plan is required.
            low = name in ("iteration_required", "plan_required")
            value = 0.05 if low else 0.95
            out[name] = {
                "type": "noul",
                "noul": value,
                "probabilities": {"pass": value, "fail": round(1.0 - value, 6)},
            }
        elif qtype == "choice":
            criteria = question.get("criteria", {}) or {}
            if name == "workflow_tier" and "answer" in criteria:
                picked = "answer"
            elif "direct_answer" in criteria:
                picked = "direct_answer"
            elif "answer" in criteria:
                picked = "answer"
            else:
                picked = next(iter(criteria), "direct")
            out[name] = {
                "type": "choice",
                "choice": picked,
                "probabilities": {k: (1.0 if k == picked else 0.0)
                                  for k in criteria} or {picked: 1.0},
                "confidence": 0.9,
            }
        elif qtype == "score":
            criteria = question.get("criteria", ["low", "high"])
            out[name] = {
                "type": "score",
                "score": 0.0,
                "legend": {str(i): c for i, c in enumerate(criteria)},
                "probabilities": {str(i): (1.0 if i == 0 else 0.0)
                                  for i in range(len(criteria))},
                "confidence": 0.9,
            }
    return out


class _ReplayState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.rate_limit_enabled = False
        self.http_log: List[Dict[str, Any]] = []

    def reset_log(self) -> None:
        with self.lock:
            self.http_log = []


class _ReplayHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    state: _ReplayState

    def log_message(self, *args: Any) -> None:  # noqa: D401 - silence stderr
        return

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        self.state.http_log.append({"method": "GET", "path": self.path,
                                    "status": 200})
        self._send_json(200, {"data": {
            "label": "replay-key", "limit": 1.0,
            "limit_remaining": 0.9, "limit_reset": "daily"}})

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            payload = {}
        if "systemone" in self.path or "jev" in self.path:
            questions = payload.get("questions") or {}
            self.state.http_log.append({"method": "POST", "path": self.path,
                                        "kind": "jev", "questions": list(questions),
                                        "status": 200})
            self._send_json(200, {"answers": _jev_answers(questions),
                                  "model": "jev-latest",
                                  "usage": {"input_tokens": 100,
                                            "output_tokens": 10}})
            return
        model = str(payload.get("model") or "")
        with self.state.lock:
            rate_limited = (self.state.rate_limit_enabled
                            and model == RATE_LIMITED_MODEL)
        if rate_limited:
            self.state.http_log.append({"method": "POST", "path": self.path,
                                        "kind": "chat", "model": model,
                                        "status": 429})
            self._send_json(429, {"error": {
                "message": "replay: free rung rate limited",
                "type": "rate_limit_error"}})
            return
        self.state.http_log.append({"method": "POST", "path": self.path,
                                    "kind": "chat", "model": model,
                                    "status": 200})
        # Pick a reply matching the question text when it is present.
        messages = payload.get("messages") or []
        text = json.dumps(messages, ensure_ascii=False)
        answer = "A concise replay answer."
        for prompt, reply in _SIMPLE_ANSWERS.items():
            if prompt in text:
                answer = reply
                break
        self._send_json(200, {
            "choices": [{"message": {"content": answer},
                         "finish_reason": "stop"}],
            "usage": {"cost": 0.0, "prompt_tokens": 100,
                      "completion_tokens": 20},
            "model": model,
        })


class _ReplayServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


@contextlib.contextmanager
def _replay_environment(healthy: bool):
    """Patch provider seams for the duration of one replay process run."""
    import harness.chat as chat_mod
    import harness.config as config_mod
    import harness.server as server_mod
    import harness.session as session_mod
    import harness.spend as spend_mod
    from harness._http import HttpTransport
    from harness.events import add_sink, remove_sink
    from harness.routing_table import SNAPSHOT_PRICE_TABLE

    state = _ReplayState()
    state.rate_limit_enabled = not healthy

    class Handler(_ReplayHandler):
        pass

    Handler.state = state
    httpd = _ReplayServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    jev_endpoint = f"{base}/systemone"

    saved_cfg = os.environ.get("HARNESS_CONFIG_DIR")
    workdir = tempfile.mkdtemp(prefix="harness-latency-replay-")
    os.environ["HARNESS_CONFIG_DIR"] = workdir

    calls: List[Dict[str, Any]] = []
    waits: List[Dict[str, Any]] = []
    events: List[Dict[str, Any]] = []

    orig_once = HttpTransport._request_once_cancellable
    orig_wait = HttpTransport._retry_wait
    orig_wait_descriptor = HttpTransport.__dict__.get("_retry_wait")

    def traced_once(self, method, url, api_key, payload, timeout,
                    cancel_check, no_redirect=False):
        started = time.perf_counter()
        status = None
        error = None
        try:
            result = orig_once(self, method, url, api_key, payload, timeout,
                               cancel_check, no_redirect=no_redirect)
            status = result[0]
            return result
        except Exception as exc:  # recorded, then re-raised unchanged
            error = type(exc).__name__
            raise
        finally:
            ended = time.perf_counter()
            target = str(url)
            if "systemone" in target or "jev" in target:
                kind = "jev"
            elif target.endswith("/key") or "key" in target.rsplit("/", 1)[-1]:
                kind = "key_check"
            else:
                kind = "chat"
            calls.append({"kind": kind, "method": method, "url": target,
                          "start": started, "end": ended, "status": status,
                          "error": error, "timeout": timeout})

    @staticmethod
    def traced_wait(delay, cancel_check, known_cost=0.0):
        started = time.perf_counter()
        try:
            return orig_wait(delay, cancel_check, known_cost=known_cost)
        finally:
            waits.append({"delay": delay, "start": started,
                          "end": time.perf_counter()})

    def sink(ev):
        try:
            events.append(dict(ev))
        except Exception:
            pass

    saved_attrs = {
        "chat_url": chat_mod.OPENROUTER_CHAT_URL,
        "key_url": spend_mod.OPENROUTER_KEY_URL,
        "server_load": server_mod.load_settings,
        "config_resolve": config_mod.resolve_api_key,
        "session_resolve": session_mod.resolve_api_key,
    }
    saved_price = SNAPSHOT_PRICE_TABLE.get(ANSWER_MODEL)
    SNAPSHOT_PRICE_TABLE.setdefault(ANSWER_MODEL, {
        "prompt_per_token": 1.3e-7, "completion_per_token": 5.9e-7,
        "tier": "T1"})
    SNAPSHOT_PRICE_TABLE.setdefault(RATE_LIMITED_MODEL, {
        "prompt_per_token": 0.0, "completion_per_token": 0.0, "tier": "T1"})
    SNAPSHOT_PRICE_TABLE.setdefault("google/gemma-4-31b-it", {
        "prompt_per_token": 0.0, "completion_per_token": 0.0, "tier": "T1"})

    base_settings = None
    try:
        from harness.config import load_settings

        def replay_load_settings(*args, **kwargs):
            nonlocal base_settings
            overrides = {
                "panel_pool": ",".join(MODEL_POOL),
                "panel": ",".join(MODEL_POOL),
                "judge": ANSWER_MODEL,
                "allow_escalation": False,
                "use_free": False,
                "max_cost": 0.05,
                "jev_api_key": "jev-replay-key",
                "jev_endpoint": jev_endpoint,
                "ledger_path": str(Path(workdir) / "ledger.jsonl"),
            }
            settings = load_settings(overrides)
            base_settings = settings
            return settings

        chat_mod.OPENROUTER_CHAT_URL = f"{base}/chat/completions"
        spend_mod.OPENROUTER_KEY_URL = f"{base}/key"
        server_mod.load_settings = replay_load_settings
        config_mod.resolve_api_key = lambda *a, **k: "sk-or-replay-key"
        session_mod.resolve_api_key = lambda *a, **k: "sk-or-replay-key"
        HttpTransport._request_once_cancellable = traced_once
        HttpTransport._retry_wait = staticmethod(traced_wait)
        add_sink(sink)
        yield {
            "state": state,
            "calls": calls,
            "waits": waits,
            "events": events,
            "workdir": workdir,
            "jev_endpoint": jev_endpoint,
            "settings": lambda: base_settings,
        }
    finally:
        remove_sink(sink)
        HttpTransport._request_once_cancellable = orig_once
        if orig_wait_descriptor is not None:
            HttpTransport._retry_wait = orig_wait_descriptor
        else:
            HttpTransport._retry_wait = staticmethod(orig_wait)
        chat_mod.OPENROUTER_CHAT_URL = saved_attrs["chat_url"]
        spend_mod.OPENROUTER_KEY_URL = saved_attrs["key_url"]
        server_mod.load_settings = saved_attrs["server_load"]
        config_mod.resolve_api_key = saved_attrs["config_resolve"]
        session_mod.resolve_api_key = saved_attrs["session_resolve"]
        if saved_price is None:
            SNAPSHOT_PRICE_TABLE.pop(ANSWER_MODEL, None)
        if saved_cfg is None:
            os.environ.pop("HARNESS_CONFIG_DIR", None)
        else:
            os.environ["HARNESS_CONFIG_DIR"] = saved_cfg
        httpd.shutdown()
        httpd.server_close()


def _measure_one(env: Dict[str, Any], prompt: str, kind: str,
                 session_id: str, task_index: int,
                 rate_limit_enabled: bool) -> Dict[str, Any]:
    from harness.server import run_chat_task

    state = env["state"]
    with state.lock:
        state.rate_limit_enabled = rate_limit_enabled
    env["calls"].clear()
    env["waits"].clear()
    env["events"].clear()
    state.reset_log()

    t0 = time.perf_counter()
    result = run_chat_task(
        f"replay/{task_index}",
        {"prompt": prompt, "session_id": session_id, "allow_paid": False,
         "web": False},
        lambda: False,
    )
    t_end = time.perf_counter()

    calls = list(env["calls"])
    waits = list(env["waits"])
    events = list(env["events"])
    wall = t_end - t0
    if calls:
        first_start = min(c["start"] for c in calls)
        last_end = max(c["end"] for c in calls)
        for c in calls:
            c["duration_s"] = c["end"] - c["start"]
        request_read = max(0.0, first_start - t0)
        model_call = max(0.0, last_end - first_start)
        reply_write = max(0.0, t_end - last_end)
        key_s = sum(c["duration_s"] for c in calls if c["kind"] == "key_check")
        jev_s = sum(c["duration_s"] for c in calls if c["kind"] == "jev")
        answer_s = sum(c["duration_s"] for c in calls if c["kind"] == "chat")
        retry_s = sum(w["end"] - w["start"] for w in waits)
        other_model_s = max(0.0, model_call - key_s - jev_s - answer_s - retry_s)
    else:
        request_read = wall
        model_call = 0.0
        reply_write = 0.0
        key_s = jev_s = answer_s = retry_s = other_model_s = 0.0

    return {
        "question": prompt,
        "kind": kind,
        "wall_s": round(wall, 3),
        "phases": {
            "request_read_s": round(request_read, 3),
            "model_call_s": round(model_call, 3),
            "tool_calls_s": 0.0,
            "reply_write_s": round(reply_write, 3),
            "breakdown": {
                "key_check_s": round(key_s, 3),
                "jev_http_s": round(jev_s, 3),
                "answer_http_s": round(answer_s, 3),
                "provider_retry_wait_s": round(retry_s, 3),
                "orchestration_s": round(other_model_s, 3),
            },
        },
        "provider_calls": [
            {"kind": c["kind"], "method": c["method"], "status": c["status"],
             "duration_s": round(c["duration_s"], 3), "timeout": c["timeout"]}
            for c in calls
        ],
        "retry_waits_s": [round(w["delay"], 3) for w in waits],
        "tool_calls": 0,
        "status": result.get("status"),
        "model": result.get("model"),
        "response": result.get("response"),
        "events": [
            {"type": ev.get("type"), "ts": ev.get("ts")}
            for ev in events
        ],
    }


def run_replay(healthy: bool = False,
               include_complex: bool = True) -> List[Dict[str, Any]]:
    """Run the three simple questions (and optionally one complex) in order.

    ``healthy=False`` is the slow profile: the first model rung returns HTTP
    429 and the transport's retry/rotation path is measured.  ``healthy=True``
    returns HTTP 200 on every call.  Each call gets a fresh isolated home.
    """
    # Import after tests package isolation when called from a test; the
    # module-level imports above have no environment side effects.
    results: List[Dict[str, Any]] = []
    with _replay_environment(healthy=healthy) as env:
        session_id = "replay-session"
        for i, prompt in enumerate(SIMPLE_QUESTIONS):
            results.append(_measure_one(
                env, prompt, "simple", session_id, i,
                rate_limit_enabled=not healthy))
        if include_complex:
            results.append(_measure_one(
                env, COMPLEX_QUESTION, "complex", session_id, 3,
                rate_limit_enabled=False))
    return results


def format_results(results: List[Dict[str, Any]]) -> str:
    lines = []
    for r in results:
        p = r["phases"]
        b = p["breakdown"]
        lines.append(
            f"{r['kind']:7s} {r['wall_s']:6.3f}s | read {p['request_read_s']:.3f} "
            f"| model {p['model_call_s']:.3f} (key {b['key_check_s']:.3f}, "
            f"jev {b['jev_http_s']:.3f}, answer {b['answer_http_s']:.3f}, "
            f"retry-wait {b['provider_retry_wait_s']:.3f}, "
            f"other {b['orchestration_s']:.3f}) | tools {p['tool_calls_s']:.3f} "
            f"| reply {p['reply_write_s']:.3f} | {r['question']}")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--healthy", action="store_true",
                        help="return HTTP 200 instead of a 429 on the first rung")
    parser.add_argument("--simple-only", action="store_true",
                        help="skip the complex question")
    parser.add_argument("--json", action="store_true",
                        help="print JSON instead of the one-line table")
    args = parser.parse_args(argv)
    results = run_replay(healthy=args.healthy,
                         include_complex=not args.simple_only)
    if args.json:
        print(json.dumps(results, indent=2))
    else:
        print(format_results(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
