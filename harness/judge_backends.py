"""Pluggable judge backends for the apply gate (owner scope change, #1136).

Owner order 2026-12-27 (Lucas, #1136 c.8136753922): Jev is not a product
requirement. No shipped function may hard-depend on TypeSafe/Jev
availability; a path that refused solely because Jev was unreachable must
degrade to a configured alternative judge or to a named deterministic rule,
and say which it did. The judge slot accepts by configuration:

* ``jev``           - TypeSafe Jev (the existing typed evaluator);
* ``openrouter``    - an OpenRouter-routed chat judge (``HARNESS_JUDGE_MODEL``);
* ``local``         - a local model served on the host (OpenAI-compatible
                      ``/chat/completions`` endpoint in ``HARNESS_JUDGE_ENDPOINT``);
* ``deterministic`` - the code-owned mechanical rule, reported under
                      :data:`DETERMINISTIC_MODEL`, never under Jev's name;
* ``auto`` (default) - live Jev when a key is configured; else OpenRouter when
                      an OpenRouter key is present; else the local endpoint
                      when configured; else the named deterministic rule.

The code-owned mechanical checks (diff shape, path match, AST parse) always
run first and are enforced independently of any model: a structural refusal
blocks the write before an API judge is even called. They come from
``JevEvaluator.check_diff_mechanics`` directly -- never from the live
semantic path -- so the ``deterministic`` backend can never send code to Jev
or spend money there.

Paid API judge calls are spend-governed: the worst-case cost is reserved on
the shared governor before dispatch and the actual reported (or table-priced)
usage is settled afterwards, including for malformed billed responses.

Configuration is read from the environment first, then ``config.json``
(``judge_backend``, ``judge_model``, ``judge_endpoint``, ``judge_api_key``),
then the Settings object. The active backend is named on every verdict:
``model`` is the answering model (or ``deterministic-structural`` /
``structural-mechanics``), and the gate reports ``judge_backend`` beside it.
"""
import difflib
import json
import os
from typing import Any, Dict, Optional, Tuple

from .errors import HarnessError
from .jev import JevEvaluationResult
from .routing_table import snapshot_price_per_token

DETERMINISTIC_MODEL = "deterministic-structural"
STRUCTURAL_MODEL = "structural-mechanics"
DEFAULT_OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_JUDGE_MODEL = "z-ai/glm-5.3-flash"
BACKENDS = ("auto", "jev", "openrouter", "local", "deterministic")
JUDGE_MAX_TOKENS = 512

_SYSTEM_PROMPT = (
    "You are a strict code-change judge. Decide whether the candidate "
    "change implements the instruction and is safe to write. Reply with "
    "one JSON object only: {\"verdict\": \"pass\" or \"fail\", "
    "\"confidence\": a number from 0 to 1, \"reasons\": [short strings]}."
)


def _config_json(env: Dict[str, str]) -> Dict[str, Any]:
    cfg_dir = (env.get("HARNESS_CONFIG_DIR")
               or os.path.join(os.path.expanduser("~"), ".config", "harness"))
    path = os.path.join(cfg_dir, "config.json")
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def resolve_judge_config(settings=None, *, env=None, api_key=None,
                         config=None) -> Dict[str, Any]:
    """Resolve the configured judge backend, model and endpoint."""
    env = os.environ if env is None else env
    cfg = _config_json(env) if config is None else config

    def pick(name: str, env_name: str, attr: Optional[str] = None,
             default: Any = None):
        value = env.get(env_name)
        if value not in (None, ""):
            return value
        value = cfg.get(name)
        if value not in (None, ""):
            return value
        if attr is not None and settings is not None:
            value = getattr(settings, attr, None)
            if value not in (None, ""):
                return value
        return default

    raw_backend = str(pick("judge_backend", "HARNESS_JUDGE_BACKEND",
                           "judge_backend", "auto") or "auto").strip().lower()
    backend = raw_backend if raw_backend in BACKENDS else "auto"
    model = str(pick("judge_model", "HARNESS_JUDGE_MODEL", "judge_model", None)
                or getattr(settings, "judge", None)
                or DEFAULT_JUDGE_MODEL).strip()
    endpoint = pick("judge_endpoint", "HARNESS_JUDGE_ENDPOINT",
                    "judge_endpoint", None)
    endpoint = str(endpoint).strip() if endpoint else None
    local_key = str(pick("judge_api_key", "HARNESS_JUDGE_API_KEY",
                         "judge_api_key", "") or "")
    return {
        "backend": backend,
        "requested_backend": raw_backend,
        "model": model or DEFAULT_JUDGE_MODEL,
        "endpoint": endpoint,
        "local_api_key": local_key,
        "openrouter_api_key": api_key,
    }


def _failure(reason: str, model: str, *, cost: float = 0.0) -> JevEvaluationResult:
    return JevEvaluationResult(
        "fail", 0.0, 0.0, {"judge_backend_error": reason}, [reason],
        cost=max(0.0, float(cost or 0.0)), is_fallback=True,
        discarded=bool(cost and cost > 0.0), model=model, fallback_reason=reason)


def _parse_json_content(content: str) -> Optional[Dict[str, Any]]:
    text = (content or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        lines = [line for line in text.splitlines() if not line.strip().startswith("```")]
        text = "\n".join(lines).strip()
    try:
        parsed = json.loads(text)
    except ValueError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            parsed = json.loads(text[start:end + 1])
        except ValueError:
            return None
    return parsed if isinstance(parsed, dict) else None


def _diff_text(original: str, candidate: str, file_path: str) -> str:
    return "".join(difflib.unified_diff(
        original.splitlines(keepends=True),
        candidate.splitlines(keepends=True),
        fromfile="a/" + os.path.basename(file_path),
        tofile="b/" + os.path.basename(file_path),
    ))


def _diff_prompt(original: str, candidate: str, instruction: str,
                 file_path: str) -> str:
    return (
        "Instruction:\n" + (instruction or "") + "\n\n"
        "File: " + os.path.basename(file_path) + "\n\n"
        "Proposed change (unified diff):\n"
        + _diff_text(original, candidate, file_path)[:24000]
    )


def _mechanical_eval(jev_policy, original: str, candidate: str,
                     instruction: str, file_path: str,
                     task_id: Optional[str]):
    """Run the code-owned mechanical checks only; no live semantic call.

    A real JevPolicy exposes its evaluator's ``check_diff_mechanics``, which
    is purely local. Policies without one (test doubles) keep their own
    ``evaluate_candidate`` contract.
    """
    evaluator = getattr(jev_policy, "evaluator", None)
    checker = getattr(evaluator, "check_diff_mechanics", None)
    if callable(checker):
        diff = _diff_text(original, candidate, file_path)
        _state, result = checker(diff, instruction, file_path, candidate=candidate)
        structural = {
            "site": "apply",
            "verdict": result.verdict,
            "is_fallback": bool(result.is_fallback),
            "model": result.model,
            "mechanical_checks": dict(result.answers or {}),
        }
        return result, structural
    return jev_policy.evaluate_candidate(
        original, candidate, instruction, file_path, task_id=task_id)


def _estimate_worst_cost(model: str, prompt_chars: int) -> float:
    rates = snapshot_price_per_token(model) or (1e-6, 5e-6)
    prompt_tokens = max(1, (int(prompt_chars) + 3) // 4)
    return prompt_tokens * rates[0] + JUDGE_MAX_TOKENS * rates[1]


def _actual_cost(resp: Any, model: str, prompt_tokens: int,
                 completion_tokens: int) -> float:
    usage = resp.get("usage") if isinstance(resp, dict) else None
    usage = usage if isinstance(usage, dict) else {}
    reported = usage.get("cost")
    if isinstance(reported, (int, float)) and not isinstance(reported, bool):
        return max(0.0, float(reported))
    rates = snapshot_price_per_token(model)
    if rates is None:
        return 0.0
    return max(0.0, prompt_tokens * rates[0] + completion_tokens * rates[1])


def _reserve_judge(governor, model: str, prompt_chars: int):
    reserve = getattr(governor, "reserve", None)
    if not callable(reserve):
        return None
    return reserve(_estimate_worst_cost(model, prompt_chars),
                   "judge:" + model)


def _settle_judge(governor, token, cost: float, model: str) -> None:
    if governor is None:
        return
    reconcile = getattr(governor, "reconcile", None)
    if token is not None and callable(reconcile):
        try:
            reconcile(token, cost, lane="judge")
        except TypeError:
            try:
                reconcile(token, cost)
            except Exception:
                pass
        except Exception:
            pass
        return
    record = getattr(governor, "record_actual", None)
    if callable(record):
        try:
            record(cost, model)
        except Exception:
            pass


def _call_chat_judge(*, transport, url: str, api_key: str, model: str,
                     original: str, candidate: str, instruction: str,
                     file_path: str, governor=None) -> JevEvaluationResult:
    prompt = _diff_prompt(original, candidate, instruction, file_path)
    token = None
    try:
        token = _reserve_judge(governor, model,
                               len(_SYSTEM_PROMPT) + len(prompt))
    except HarnessError as exc:
        return _failure("budget_refused: " + str(exc), model)
    if transport is None:
        _settle_judge(governor, token, 0.0, model)
        return _failure("transport_missing", model)
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "max_tokens": JUDGE_MAX_TOKENS,
        "temperature": 0,
    }
    try:
        status, resp = transport.post(url, api_key, payload)
    except Exception:
        _settle_judge(governor, token, 0.0, model)
        return _failure("transport_failure", model)
    usage = (resp or {}).get("usage") if isinstance(resp, dict) else None
    usage = usage if isinstance(usage, dict) else {}

    def _tokens(key: str) -> int:
        value = usage.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) \
            and value >= 0 else 0

    prompt_tokens = _tokens("prompt_tokens")
    completion_tokens = _tokens("completion_tokens")
    cost = _actual_cost(resp, model, prompt_tokens, completion_tokens)
    if status != 200:
        _settle_judge(governor, token, cost, model)
        return _failure(f"http_{status}", model, cost=cost)
    try:
        content = ((resp or {}).get("choices") or [{}])[0].get(
            "message", {}).get("content") or ""
    except Exception:
        content = ""
    parsed = _parse_json_content(content)
    if not parsed:
        _settle_judge(governor, token, cost, model)
        return _failure("malformed_response", model, cost=cost)
    verdict = str(parsed.get("verdict") or "").strip().lower()
    if verdict not in ("pass", "fail"):
        _settle_judge(governor, token, cost, model)
        return _failure("malformed_response", model, cost=cost)
    try:
        confidence = float(parsed.get("confidence", 0.5))
    except (TypeError, ValueError):
        confidence = 0.5
    confidence = max(0.0, min(1.0, confidence))
    reasons = parsed.get("reasons") or []
    if isinstance(reasons, str):
        reasons = [reasons]
    reasons = [str(reason) for reason in reasons][:5]
    _settle_judge(governor, token, cost, model)
    supported = confidence if verdict == "pass" else 0.0
    return JevEvaluationResult(
        verdict, confidence, supported,
        {"verdict": verdict, "judge_backend_model": model},
        reasons, cost=cost, input_tokens=prompt_tokens,
        output_tokens=completion_tokens, is_fallback=False, model=model,
        usage_observed=bool(usage))


def evaluate_candidate(*, jev_policy, original: str, candidate: str,
                       instruction: str, file_path: str,
                       task_id: Optional[str] = None, transport=None,
                       api_key=None, governor=None, ledger=None,
                       settings=None, env=None,
                       config=None) -> Tuple[JevEvaluationResult, Dict[str, Any], str]:
    """Judge one candidate through the configured backend.

    Returns ``(result, structural, backend_name)``. Code-owned mechanical
    checks run first and hard-fail before any model verdict is accepted or
    any API judge is called. A live judge verdict (pass or fail) is returned
    as delivered; only an unavailable or malformed judge degrades, and the
    degradation is named on the result and in ``backend_name``.
    """
    if jev_policy is None:
        raise HarnessError("judge backends require the shared jev policy")
    resolved_settings = settings if settings is not None \
        else getattr(jev_policy, "settings", None)
    cfg = resolve_judge_config(resolved_settings, env=env, api_key=api_key,
                               config=config)
    requested = cfg["backend"]
    cache: Dict[str, Any] = {}

    def mechanical():
        if "mechanical" not in cache:
            cache["mechanical"] = _mechanical_eval(
                jev_policy, original, candidate, instruction, file_path,
                task_id)
        return cache["mechanical"]

    def named(result, kind, structural):
        structural = dict(structural or {}, judge_backend=kind,
                          model=result.model)
        return result, structural, kind

    def structural_refusal(mech, structural, kind):
        reasons = [str(reason) for reason in (mech.reasons or [])] \
            or ["code-owned structural checks refused the candidate"]
        result = JevEvaluationResult(
            "fail", 0.0, 0.0,
            dict(mech.answers or {}, judge_backend=STRUCTURAL_MODEL,
                 refused_backend=kind),
            reasons, is_fallback=False, model=STRUCTURAL_MODEL)
        structural = dict(structural or {}, judge_backend=STRUCTURAL_MODEL,
                          model=STRUCTURAL_MODEL, verdict="fail")
        return result, structural, STRUCTURAL_MODEL

    def deterministic(mech, structural, why):
        reasons = [str(reason) for reason in (mech.reasons or [])]
        reasons.append(
            f"named deterministic structural rule; judge backend unavailable ({why})")
        result = JevEvaluationResult(
            mech.verdict, float(mech.confidence or 0.0),
            float(mech.supported or 0.0),
            dict(mech.answers or {}, judge_backend=DETERMINISTIC_MODEL),
            reasons, is_fallback=False, model=DETERMINISTIC_MODEL)
        structural = dict(structural or {}, verdict=mech.verdict)
        return named(result, DETERMINISTIC_MODEL, structural)

    def api_attempt(kind: str):
        model = cfg["model"]
        if kind == "openrouter":
            url = cfg["endpoint"] or DEFAULT_OPENROUTER_CHAT_URL
            key = cfg["openrouter_api_key"]
            if not key:
                return _failure("missing_key", model)
        else:
            url = cfg["endpoint"]
            if not url:
                return _failure("local_endpoint_missing", model)
            key = cfg["local_api_key"] or "local"
        result = _call_chat_judge(
            transport=transport, url=url, api_key=key, model=model,
            original=original, candidate=candidate,
            instruction=instruction, file_path=file_path,
            governor=governor)
        if ledger is not None and not result.is_fallback:
            try:
                ledger.append(
                    "judge_eval", task_id=task_id, site="apply",
                    judge_backend=kind, model=result.model,
                    verdict=result.verdict, confidence=result.confidence,
                    cost=result.cost, reasons=list(result.reasons))
            except Exception:
                pass
        return result

    if requested == "jev":
        result, structural = jev_policy.evaluate_candidate(
            original, candidate, instruction, file_path, task_id=task_id)
        return result, structural, "jev"
    if requested == "deterministic":
        mech, structural = mechanical()
        return deterministic(mech, structural,
                             mech.fallback_reason or "configured deterministic rule")
    if requested in ("openrouter", "local"):
        mech, structural = mechanical()
        if mech.verdict != "pass":
            return structural_refusal(mech, structural, requested)
        result = api_attempt(requested)
        if not result.is_fallback:
            return named(result, requested, structural)
        return deterministic(
            mech, structural,
            f"{requested} backend failed: {result.fallback_reason}")

    # auto: live Jev when keyed, then a configured API judge, then the rule.
    if getattr(jev_policy, "keyed", True):
        live, live_structural = jev_policy.evaluate_candidate(
            original, candidate, instruction, file_path, task_id=task_id)
        if not live.is_fallback:
            return live, live_structural, "jev"
    mech, structural = mechanical()
    if mech.verdict != "pass":
        return structural_refusal(mech, structural, "auto")
    last_reason = mech.fallback_reason or "no_live_judge_configured"
    order = []
    if cfg["openrouter_api_key"]:
        order.append("openrouter")
    if cfg["endpoint"]:
        order.append("local")
    for kind in order:
        result = api_attempt(kind)
        if not result.is_fallback:
            return named(result, kind, structural)
        last_reason = f"{kind}: {result.fallback_reason}"
    return deterministic(mech, structural, last_reason)
