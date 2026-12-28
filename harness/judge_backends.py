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
* ``deterministic`` - the code-owned structural rule, reported under
                      :data:`DETERMINISTIC_MODEL`, never under Jev's name;
* ``auto`` (default) - Jev when a key is configured and the call is live; else
                      OpenRouter when an OpenRouter key is present; else the
                      local endpoint when configured; else the named
                      deterministic rule.

Configuration is read from the environment first, then ``config.json``
(``judge_backend``, ``judge_model``, ``judge_endpoint``, ``judge_api_key``),
then the Settings object. The active backend is named on every verdict:
``model`` is the answering model (or ``deterministic-structural``), and the
gate reports ``judge_backend`` beside it.
"""
import difflib
import json
import os
from typing import Any, Dict, Optional, Tuple

from .errors import HarnessError
from .jev import JevEvaluationResult

DETERMINISTIC_MODEL = "deterministic-structural"
DEFAULT_OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_JUDGE_MODEL = "z-ai/glm-5.3-flash"
BACKENDS = ("auto", "jev", "openrouter", "local", "deterministic")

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


def _failure(reason: str, model: str) -> JevEvaluationResult:
    return JevEvaluationResult(
        "fail", 0.0, 0.0, {"judge_backend_error": reason}, [reason],
        is_fallback=True, model=model, fallback_reason=reason)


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


def _diff_prompt(original: str, candidate: str, instruction: str,
                 file_path: str) -> str:
    diff = "".join(difflib.unified_diff(
        original.splitlines(keepends=True),
        candidate.splitlines(keepends=True),
        fromfile="a/" + os.path.basename(file_path),
        tofile="b/" + os.path.basename(file_path),
    ))
    return (
        "Instruction:\n" + (instruction or "") + "\n\n"
        "File: " + os.path.basename(file_path) + "\n\n"
        "Proposed change (unified diff):\n" + diff[:24000]
    )


def _call_chat_judge(*, transport, url: str, api_key: str, model: str,
                     original: str, candidate: str, instruction: str,
                     file_path: str) -> JevEvaluationResult:
    if transport is None:
        return _failure("transport_missing", model)
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": _diff_prompt(
                original, candidate, instruction, file_path)},
        ],
        "max_tokens": 512,
        "temperature": 0,
    }
    try:
        status, resp = transport.post(url, api_key, payload)
    except Exception:
        return _failure("transport_failure", model)
    if status != 200:
        return _failure("http_%s" % status, model)
    try:
        content = ((resp or {}).get("choices") or [{}])[0].get(
            "message", {}).get("content") or ""
    except Exception:
        content = ""
    parsed = _parse_json_content(content)
    if not parsed:
        return _failure("malformed_response", model)
    verdict = str(parsed.get("verdict") or "").strip().lower()
    if verdict not in ("pass", "fail"):
        return _failure("malformed_response", model)
    try:
        confidence = float(parsed.get("confidence", 0.5))
    except (TypeError, ValueError):
        confidence = 0.5
    confidence = max(0.0, min(1.0, confidence))
    reasons = parsed.get("reasons") or []
    if isinstance(reasons, str):
        reasons = [reasons]
    reasons = [str(reason) for reason in reasons][:5]
    usage = (resp or {}).get("usage") if isinstance(resp, dict) else {}
    usage = usage if isinstance(usage, dict) else {}

    def _tokens(key: str) -> int:
        value = usage.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) \
            and value >= 0 else 0

    supported = confidence if verdict == "pass" else 0.0
    return JevEvaluationResult(
        verdict, confidence, supported,
        {"verdict": verdict, "judge_backend_model": model},
        reasons, input_tokens=_tokens("prompt_tokens"),
        output_tokens=_tokens("completion_tokens"),
        is_fallback=False, model=model, usage_observed=bool(usage))


def evaluate_candidate(*, jev_policy, original: str, candidate: str,
                       instruction: str, file_path: str,
                       task_id: Optional[str] = None, transport=None,
                       api_key=None, governor=None, ledger=None,
                       settings=None, env=None,
                       config=None) -> Tuple[JevEvaluationResult, Dict[str, Any], str]:
    """Judge one candidate through the configured backend.

    Returns ``(result, structural, backend_name)``. A live judge verdict
    (pass or fail) is returned as delivered; only an unavailable or
    malformed judge degrades, and the degradation is named on the result and
    in ``backend_name``. The structural checks are always the code-owned ones
    from the shared JevPolicy evaluator.
    """
    if jev_policy is None:
        raise HarnessError("judge backends require the shared jev policy")
    resolved_settings = settings if settings is not None \
        else getattr(jev_policy, "settings", None)
    cfg = resolve_judge_config(resolved_settings, env=env, api_key=api_key,
                               config=config)
    requested = cfg["backend"]

    def structural_call():
        return jev_policy.evaluate_candidate(
            original, candidate, instruction, file_path, task_id=task_id)

    def deterministic(base, structural, why):
        reasons = [str(reason) for reason in (base.reasons or [])]
        reasons.append(
            "named deterministic structural rule; judge backend unavailable (%s)"
            % why)
        result = JevEvaluationResult(
            base.verdict, base.confidence, base.supported,
            dict(base.answers or {}, judge_backend=DETERMINISTIC_MODEL),
            reasons, is_fallback=False, model=DETERMINISTIC_MODEL)
        return result, structural, DETERMINISTIC_MODEL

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
            instruction=instruction, file_path=file_path)
        if not result.is_fallback and governor is not None:
            try:
                governor.record_actual(0.0, result.model or model)
            except Exception:
                pass
        if ledger is not None and not result.is_fallback:
            try:
                ledger.append(
                    "judge_eval", task_id=task_id, site="apply",
                    judge_backend=kind, model=result.model,
                    verdict=result.verdict, confidence=result.confidence,
                    reasons=list(result.reasons))
            except Exception:
                pass
        return result

    if requested == "jev":
        result, structural = structural_call()
        return result, structural, "jev"
    if requested == "deterministic":
        base, structural = structural_call()
        return deterministic(base, structural,
                             base.fallback_reason or "configured deterministic rule")
    if requested in ("openrouter", "local"):
        result = api_attempt(requested)
        base, structural = structural_call()
        if not result.is_fallback:
            structural = dict(structural, judge_backend=requested, model=result.model)
            return result, structural, requested
        return deterministic(
            base, structural,
            "%s backend failed: %s" % (requested, result.fallback_reason))

    # auto: live Jev first, then a configured API judge, then the named rule.
    base = None
    structural = None
    if getattr(jev_policy, "keyed", True):
        base, structural = structural_call()
        if not base.is_fallback:
            return base, structural, "jev"
    last_reason = ((base.fallback_reason if base is not None else None)
                   or "no_live_judge_configured")
    order = []
    if cfg["openrouter_api_key"]:
        order.append("openrouter")
    if cfg["endpoint"]:
        order.append("local")
    for kind in order:
        result = api_attempt(kind)
        if not result.is_fallback:
            if base is None:
                base, structural = structural_call()
            structural = dict(structural, judge_backend=kind, model=result.model)
            return result, structural, kind
        last_reason = "%s: %s" % (kind, result.fallback_reason)
    if base is None:
        base, structural = structural_call()
    return deterministic(base, structural, last_reason)
