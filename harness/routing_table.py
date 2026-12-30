"""Task-to-model routing table and OpenRouter floor price controls.

Provides explicit deterministic mapping from task classification to a curated
shortlist of cost-efficient models, gateway-level max_price caps, and the
canonical :floor provider selector.

EV-2 / #195 / #197:
* Loads ``packs/tiers.snapshot.json`` at import time with a bootstrap fallback
  so tier shortlists and price tables are data-driven rather than hardcoded to
  stale model generations (DF-EV-4).
* Exposes ``resolve_task_class`` for task-aware model class routing
  (``fast``, ``vote``, ``specialist``, ``implement``, ``cheap-capable``,
  ``judge``, ``plan``, ``frontier``).
* Supports reversible per-run ``trial_model`` overrides on ``get_tier_route``
  and ``resolve_task_class`` without mutating persistent config.
"""
from datetime import datetime, timezone
import json
import os
import tempfile
from typing import Any, Dict, List, Optional, Sequence

from .validation import optional_float

# Canonical tier identifiers
TIER_0 = "T0"  # Free models ($0)
TIER_1 = "T1"  # Ultra-cheap (:floor, $0.05-$0.30/M)
TIER_2 = "T2"  # Mid-tier reasoning ($0.50-$3.00/M)
TIER_3 = "T3"  # Frontier specialist ($2.00-$10.00/M)

TIER_ORDER: Sequence[str] = (TIER_0, TIER_1, TIER_2, TIER_3)

PACKS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packs")
TIERS_SNAPSHOT_PATH = os.path.join(PACKS_DIR, "tiers.snapshot.json")
DEFAULT_SNAPSHOT_MAX_AGE_DAYS = 14

_BOOTSTRAP_TIER_MODELS: Dict[str, List[str]] = {
    TIER_0: [
        "google/gemma-4-31b-it:free",
        "google/gemma-4-26b-a4b-it:free",
        "nvidia/nemotron-3-ultra-550b-a55b:free",
    ],
    TIER_1: [
        "deepseek/deepseek-v4.1-flash",
        "deepseek/deepseek-v4-flash",
        "openai/gpt-4o-mini",
    ],
    TIER_2: [
        "z-ai/glm-5.3-flash",
        "openai/gpt-5-mini",
        "openai/gpt-5.6-luna",
        "google/gemini-3.8-flash",
        "deepseek/deepseek-v4-pro",
    ],
    TIER_3: [
        "qwen/qwen3.8-max-0902",
        "openai/gpt-4.1",
        "openai/gpt-5.6-sol",
    ],
}

_BOOTSTRAP_TASK_CLASSES: Dict[str, str] = {
    "fast": TIER_1,
    "vote": TIER_1,
    "cheap-capable": TIER_1,
    "implement": TIER_1,
    "specialist": TIER_2,
    "judge": TIER_2,
    "plan": TIER_2,
    "frontier": TIER_3,
}


def _snapshot_tier_ids(tiers_raw: Any, tier: str) -> List[str]:
    """The tier list from a snapshot, or the bootstrap only when the key is
    absent. An empty list is a real value (every id in it was retired) and
    must not fall back to the bootstrap literal."""
    ids = tiers_raw.get(tier) if isinstance(tiers_raw, dict) else None
    if isinstance(ids, list):
        return [str(m) for m in ids]
    return list(_BOOTSTRAP_TIER_MODELS[tier])


def load_tier_snapshot(path: Optional[str] = None) -> Dict[str, Any]:
    """Load ``packs/tiers.snapshot.json`` with a safe bootstrap fallback."""
    target = path or TIERS_SNAPSHOT_PATH
    try:
        with open(target, encoding="utf-8") as fh:
            raw = json.load(fh)
        if not isinstance(raw, dict):
            raise ValueError("snapshot root must be a JSON object")
        tiers_raw = raw.get("tiers") or {}
        tiers = {
            t: _snapshot_tier_ids(tiers_raw, t)
            for t in TIER_ORDER
        }
        task_classes = dict(_BOOTSTRAP_TASK_CLASSES)
        if isinstance(raw.get("task_classes"), dict):
            for k, v in raw["task_classes"].items():
                if v in TIER_ORDER:
                    task_classes[str(k)] = str(v)
        price_table = raw.get("price_table")
        price_table = dict(price_table) if isinstance(price_table, dict) else {}
        return {
            "schema": int(raw.get("schema") or 1),
            "captured_at": str(raw.get("captured_at") or ""),
            "max_age_days": int(raw.get("max_age_days") or DEFAULT_SNAPSHOT_MAX_AGE_DAYS),
            "tiers": tiers,
            "task_classes": task_classes,
            "price_table": price_table,
            "retired": (dict(raw.get("retired"))
                        if isinstance(raw.get("retired"), dict) else {}),
            "source": "snapshot",
        }
    except (OSError, ValueError, TypeError):
        return {
            "schema": 1,
            "captured_at": "",
            "max_age_days": DEFAULT_SNAPSHOT_MAX_AGE_DAYS,
            "tiers": {t: list(v) for t, v in _BOOTSTRAP_TIER_MODELS.items()},
            "task_classes": dict(_BOOTSTRAP_TASK_CLASSES),
            "price_table": {},
            "retired": {},
            "source": "bootstrap",
        }


def _snapshot_env_now() -> Optional[datetime]:
    """The HARNESS_SNAPSHOT_NOW override, when set and parseable.

    A test seam (Codex patrol, PR #1115): hermetic suites pin this so
    freshness verdicts on the committed snapshot do not inherit the
    wall clock and start refusing the day the snapshot ages past its
    window. Production never sets it; an explicit ``now`` argument
    always outranks it, so stale-snapshot tests stay explicit.
    """
    raw = os.environ.get("HARNESS_SNAPSHOT_NOW") or ""
    if not raw:
        return None
    try:
        text = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def check_tier_snapshot_freshness(
    path: Optional[str] = None,
    *,
    now: Optional[datetime] = None,
    max_age_days: Optional[int] = None,
) -> Dict[str, Any]:
    """Check whether ``packs/tiers.snapshot.json`` is within its freshness window."""
    snap = load_tier_snapshot(path)
    limit_days = float(
        max_age_days if max_age_days is not None
        else (snap.get("max_age_days") or DEFAULT_SNAPSHOT_MAX_AGE_DAYS)
    )
    captured_raw = snap.get("captured_at") or ""
    if not captured_raw:
        return {
            "ok": False,
            "fresh": False,
            "captured_at": "",
            "age_days": None,
            "max_age_days": limit_days,
            "warning": "tiers snapshot has no captured_at timestamp (using bootstrap)",
        }
    try:
        ts_text = captured_raw[:-1] + "+00:00" if captured_raw.endswith("Z") else captured_raw
        captured_dt = datetime.fromisoformat(ts_text)
        if captured_dt.tzinfo is None:
            captured_dt = captured_dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return {
            "ok": False,
            "fresh": False,
            "captured_at": captured_raw,
            "age_days": None,
            "max_age_days": limit_days,
            "warning": f"tiers snapshot captured_at {captured_raw!r} is not valid ISO-8601",
        }

    ref_now = now or _snapshot_env_now() or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    age_days = max(0.0, (ref_now - captured_dt).total_seconds() / 86400.0)
    fresh = age_days <= limit_days
    warning = None
    if not fresh:
        warning = (
            f"tiers.snapshot.json is {age_days:.1f} days old "
            f"(exceeds max_age_days={limit_days:g}); refresh via "
            f"`harness economics --refresh-snapshot`."
        )
    return {
        "ok": fresh,
        "fresh": fresh,
        "captured_at": captured_raw,
        "age_days": round(age_days, 3),
        "max_age_days": limit_days,
        "warning": warning,
    }


class StaleSnapshotError(ValueError):
    """The tiers snapshot is outside its freshness window (GD-1, #1110).

    The snapshot is the single price table of record; a stale one fails
    closed wherever a price would be served or spent against -- never
    warn-and-serve.
    """


def require_fresh_snapshot(path: Optional[str] = None) -> Dict[str, Any]:
    """Return the freshness verdict, or raise :class:`StaleSnapshotError`.

    Decision surfaces (spend preflight, GUI economics, selection) call this
    before reading prices out of the snapshot, so staleness is a named
    refusal at the surface instead of a warning printed beside served
    numbers.
    """
    verdict = check_tier_snapshot_freshness(path)
    if not verdict.get("fresh"):
        raise StaleSnapshotError(
            "tiers snapshot is stale: "
            + str(verdict.get("warning") or "no captured_at timestamp")
            + " Refusing to price from a stale table of record (GD-1, #1110).")
    return verdict


def snapshot_price_per_token(model_id: Optional[str]) -> Optional[Any]:
    """Per-token (prompt, completion) USD rates from the table of record.

    Returns ``None`` when the snapshot carries no price for the id. Identity
    is exact first: an explicit catalog entry for the requested id (including
    an explicit zero-rate free alias) wins. A non-free routing suffix
    (``:floor`` / ``:nitro``) still prices as its canonical id. A ``:free``
    suffix is not a zero-price shortcut: without its own explicit snapshot
    entry it is unknown and returns ``None``.
    """
    if not model_id:
        return None
    mid = str(model_id).strip().lower()
    table = _current_price_table()
    entry = table.get(mid)
    if entry is None and not mid.endswith(":free"):
        entry = table.get(strip_variant_suffix(mid))
    if not isinstance(entry, dict):
        return None
    prompt = entry.get("prompt_per_token")
    completion = entry.get("completion_per_token")
    if prompt is None or completion is None:
        return None
    return (float(prompt), float(completion))


def generate_tier_snapshot(
    models_by_tier: Optional[Dict[str, Sequence[str]]] = None,
    *,
    captured_at: Optional[str] = None,
    max_age_days: int = DEFAULT_SNAPSHOT_MAX_AGE_DAYS,
    price_table: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build a serializable ``tiers.snapshot.json`` payload (EV-2)."""
    base = load_tier_snapshot()
    tiers_in = models_by_tier or base["tiers"]
    tiers_out = {
        t: list(tiers_in.get(t) or _BOOTSTRAP_TIER_MODELS[t])
        for t in TIER_ORDER
    }
    ts = captured_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "schema": 1,
        "captured_at": ts,
        "max_age_days": int(max_age_days),
        "tiers": tiers_out,
        "task_classes": dict(base["task_classes"]),
        "price_table": dict(price_table if price_table is not None else base["price_table"]),
    }


class SnapshotRefreshError(ValueError):
    """A catalog read that must not be written over the committed snapshot.

    Every refusal path leaves the committed file untouched: a stale stamp is
    a visible red gate, while a snapshot refreshed from a catalog that has
    gaps (or from no catalog at all) would silently retire routing data the
    fleet still depends on.
    """


def _catalog_prices(catalog: Sequence[Any]) -> Dict[str, Dict[str, float]]:
    """Map model id -> published per-token prices from a ``/models`` read.

    The rows are free-form JSON, so the annotation is deliberately wide: a
    string, a list, or an object with no usable ``pricing`` is skipped here
    rather than refused (a refusal would mean one junk row could block the
    refresh). What the refresh does refuse is a *tier* id it cannot price.
    """
    prices: Dict[str, Dict[str, float]] = {}
    for entry in catalog or ():
        if not isinstance(entry, dict):
            continue
        model_id = entry.get("id")
        if not isinstance(model_id, str) or not model_id:
            continue
        pricing = entry.get("pricing") or {}
        if not isinstance(pricing, dict):
            continue
        prompt = optional_float(pricing.get("prompt"))
        completion = optional_float(pricing.get("completion"))
        if prompt is None or completion is None:
            continue
        prices[model_id] = {"prompt_per_token": prompt,
                           "completion_per_token": completion}
    return prices


def refresh_tier_snapshot(
    catalog: Sequence[Any],
    *,
    path: Optional[str] = None,
    now: Optional[datetime] = None,
    retire: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Rewrite ``packs/tiers.snapshot.json`` from a live catalog read (EV-5).

    The gate's advertised cure existed only in prose: nothing in the repo could
    refresh this artifact, so once it aged out (2026-11-01) every head's
    freshness check and the scheduled rankings job could only ever be red
    (#446, DF-EV-5 drift). This is the missing writer.

    Contract, in the order the checks run -- each refusal raises
    :class:`SnapshotRefreshError` and writes nothing:

    * the committed artifact must be readable, so a corrupt file is repaired by
      review rather than silently replaced with the bootstrap literal;
    * the catalog read must be non-empty;
    * **every** id named by a tier must still be offered by the catalog -- a
      catalog gap is a refusal, never a silent drop, matching
      ``capabilities --check-shipped`` -- unless the caller explicitly retires
      it through ``retire`` (CLI ``--retire-model ID=REASON``). A retired id
      is dropped from its tier and the price table and recorded, with its
      reason and last rate, under ``retired`` in the snapshot; it stays
      retired on later refreshes without repeating the flag. Retiring an id
      the live catalog still offers, or one the snapshot never listed, is a
      refusal;
    * every id already priced in ``price_table`` must still be catalogued and
      still publish both per-token rates (unless explicitly retired above),
      and no published rate may be negative.

    What it rewrites: ``captured_at`` (now), ``price_table`` values to the
    catalog's published rates, each price entry's ``tier`` to the tier that
    actually lists it, and the ``retired`` record. Tier membership (except
    explicitly retired ids), ``task_classes``, ``schema`` and ``max_age_days``
    are carried over unchanged, so the diff is a single reviewable JSON file
    and no routing decision moves. Free (``:free``) ids are
    deliberately not added to ``price_table``: they are zero by definition and
    adding keys would change the savings math in ``ledger_analytics`` -- that is
    a rotation decision, not a currency refresh.
    """
    target = path or TIERS_SNAPSHOT_PATH
    try:
        with open(target, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError) as exc:
        raise SnapshotRefreshError(
            f"committed snapshot {target} is unreadable ({exc}); refusing to "
            "replace it with a guess -- fix or restore it first") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("tiers"), dict):
        raise SnapshotRefreshError(
            f"committed snapshot {target} has no tiers object; refusing to "
            "write over it")

    prices = _catalog_prices(catalog)
    if not prices:
        raise SnapshotRefreshError(
            "the catalog read returned no usable prices; refusing to stamp a "
            "currency claim on data that was never checked")

    retire_in: Dict[str, str] = {}
    for key, reason in (retire or {}).items():
        model_id = str(key or "").strip()
        text = str(reason or "").strip()
        if not model_id or not text:
            raise SnapshotRefreshError(
                "a retirement needs both a model id and a reason "
                "(--retire-model ID=REASON)")
        retire_in[model_id] = text
    # Membership is the catalog's id list, independent of whether a row
    # carries usable rates: a live id with an incomplete pricing block is
    # still live and must refuse, never read as a delisting (Codex review,
    # PR #1202).
    catalog_ids = {
        entry["id"] for entry in (catalog or ())
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
        and entry.get("id")
    }
    still_live = sorted(m for m in retire_in if m in catalog_ids)
    if still_live:
        raise SnapshotRefreshError(
            "cannot retire ids the live catalog still offers: "
            + ", ".join(still_live))

    tiers_raw = raw["tiers"]
    current_pt = raw.get("price_table")
    current_pt = current_pt if isinstance(current_pt, dict) else {}
    snapshot_ids = set()
    for tier in TIER_ORDER:
        snapshot_ids.update(_snapshot_tier_ids(tiers_raw, tier))
    snapshot_ids.update(current_pt)
    unknown_retire = sorted(m for m in retire_in if m not in snapshot_ids)
    if unknown_retire:
        raise SnapshotRefreshError(
            "cannot retire ids the snapshot does not list: "
            + ", ".join(unknown_retire))

    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    retired_at = ref_now.astimezone(timezone.utc).strftime("%Y-%m-%d")
    previous_retired = raw.get("retired")
    previous_retired = previous_retired if isinstance(previous_retired, dict) else {}
    retired_out: Dict[str, Dict[str, Any]] = {
        str(k): dict(v) if isinstance(v, dict) else {"reason": str(v)}
        for k, v in previous_retired.items()
    }

    def _record_retired(model_id: str, tier: str, last_price: Any) -> None:
        entry = dict(retired_out.get(model_id) or {})
        if model_id in retire_in:
            entry["reason"] = retire_in[model_id]
            entry["retired_at"] = retired_at
            if isinstance(last_price, dict):
                entry["last_price"] = {
                    "prompt_per_token": last_price.get("prompt_per_token"),
                    "completion_per_token": last_price.get("completion_per_token"),
                }
        entry.setdefault("tier", tier or "")
        entry.setdefault("retired_at", retired_at)
        retired_out[model_id] = entry

    tiers_out: Dict[str, List[str]] = {}
    listed_in: Dict[str, str] = {}
    missing: List[str] = []
    for tier in TIER_ORDER:
        kept: List[str] = []
        for model_id in _snapshot_tier_ids(tiers_raw, tier):
            if model_id in prices:
                kept.append(model_id)
                listed_in.setdefault(model_id, tier)
            elif ((model_id in retire_in or model_id in retired_out)
                  and model_id not in catalog_ids):
                _record_retired(model_id, tier, current_pt.get(model_id))
            else:
                missing.append(model_id)
        tiers_out[tier] = kept
    if missing:
        raise SnapshotRefreshError(
            "these tier ids are absent from the live catalog or publish no "
            "usable per-token rate (no silent drop; name an explicit "
            "retirement with --retire-model ID=REASON): "
            + ", ".join(sorted(missing)))

    price_table: Dict[str, Dict[str, Any]] = {}
    unpriced: List[str] = []
    negative: List[str] = []
    for model_id in sorted(current_pt):
        rates = prices.get(model_id)
        if rates is None:
            if ((model_id in retire_in or model_id in retired_out)
                    and model_id not in catalog_ids):
                _record_retired(model_id, listed_in.get(model_id) or "",
                                current_pt.get(model_id))
                continue
            unpriced.append(model_id)
            continue
        if rates["prompt_per_token"] < 0 or rates["completion_per_token"] < 0:
            negative.append(model_id)
            continue
        price_table[model_id] = {
            "prompt_per_token": rates["prompt_per_token"],
            "completion_per_token": rates["completion_per_token"],
            "tier": listed_in.get(model_id)
                    or str((current_pt.get(model_id) or {}).get("tier") or TIER_1),
        }
    if unpriced:
        raise SnapshotRefreshError(
            "these priced ids are absent from the live catalog or publish no "
            "per-token rate (no silent drop; name an explicit retirement with "
            "--retire-model ID=REASON): " + ", ".join(sorted(unpriced)))
    if negative:
        raise SnapshotRefreshError(
            "the catalog publishes a negative rate for: " + ", ".join(sorted(negative)))

    captured_at = ref_now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {
        "schema": int(raw.get("schema") or 1),
        "captured_at": captured_at,
        "max_age_days": int(raw.get("max_age_days") or DEFAULT_SNAPSHOT_MAX_AGE_DAYS),
        "tiers": tiers_out,
        "task_classes": dict(raw.get("task_classes") or _BOOTSTRAP_TASK_CLASSES),
        "price_table": price_table,
    }
    if retired_out:
        payload["retired"] = retired_out

    previous = str(raw.get("captured_at") or "")
    changed = sorted(
        key for key in payload
        if payload[key] != raw.get(key)
    )

    # Atomic replace: a reader (or an import of this module) never sees a
    # half-written snapshot, and a refused or interrupted run leaves the
    # committed artifact exactly as it was.
    directory = os.path.dirname(os.path.abspath(target)) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".tiers.snapshot.", suffix=".tmp",
                                    dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp_path, target)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    return {
        "ok": True,
        "path": target,
        "captured_at": captured_at,
        "previous_captured_at": previous,
        "max_age_days": payload["max_age_days"],
        "catalog_size": len(prices),
        "tier_ids_validated": len(listed_in),
        "price_table_entries": len(price_table),
        "retired_ids": sorted(retired_out),
        "changed_fields": changed,
    }


_INITIAL_SNAPSHOT = load_tier_snapshot()

# Curated model shortlists per tier (loaded from packs/tiers.snapshot.json)
TIER_MODELS: Dict[str, List[str]] = _INITIAL_SNAPSHOT["tiers"]
TASK_CLASS_TIERS: Dict[str, str] = _INITIAL_SNAPSHOT["task_classes"]
SNAPSHOT_PRICE_TABLE: Dict[str, Dict[str, Any]] = _INITIAL_SNAPSHOT["price_table"]

def _snapshot_file_key() -> Optional[Any]:
    try:
        st = os.stat(TIERS_SNAPSHOT_PATH)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


#: (mtime_ns, size) of the snapshot file SNAPSHOT_PRICE_TABLE was loaded
#: from, as last observed by _current_price_table.
_SNAPSHOT_FILE_KEY: Optional[Any] = _snapshot_file_key()


def _current_price_table() -> Dict[str, Dict[str, Any]]:
    """The price table of the snapshot version freshness would validate.

    The table is loaded once at import, but the freshness checkers read
    the file on every call -- so after `harness economics
    --refresh-snapshot` rewrites the file, a long-running process would
    price from the old table while its freshness verdicts pass on the
    new one (Codex patrol, PR #1115). This read path closes that split:
    when the file's (mtime, size) moves, the table reloads IN PLACE --
    the dict's identity is stable, so holders of SNAPSHOT_PRICE_TABLE
    (including test fixtures that register rates into it) see the same
    object, and no reload happens until a real file change.
    """
    global _SNAPSHOT_FILE_KEY
    key = _snapshot_file_key()
    if key is None:
        return SNAPSHOT_PRICE_TABLE
    if key != _SNAPSHOT_FILE_KEY:
        SNAPSHOT_PRICE_TABLE.clear()
        SNAPSHOT_PRICE_TABLE.update(load_tier_snapshot()["price_table"])
        _SNAPSHOT_FILE_KEY = key
    return SNAPSHOT_PRICE_TABLE

# Counter tracking models that required substring-heuristic tier classification
_UNLISTED_TIER_FALLBACKS: Dict[str, int] = {}


def unlisted_tier_fallbacks() -> Dict[str, int]:
    """Return a copy of the heuristic-fallback counter map (EV-2)."""
    return dict(_UNLISTED_TIER_FALLBACKS)


def reset_unlisted_tier_fallbacks() -> None:
    """Clear the heuristic-fallback counter map (for hermetic tests)."""
    _UNLISTED_TIER_FALLBACKS.clear()


# Gateway-level price ceilings (USD per 1M tokens) for OpenRouter provider.max_price
TIER_MAX_PRICE: Dict[str, Dict[str, float]] = {
    TIER_0: {"prompt": 0.0, "completion": 0.0},
    TIER_1: {"prompt": 0.35, "completion": 1.50},
    TIER_2: {"prompt": 1.50, "completion": 5.00},
    TIER_3: {"prompt": 5.00, "completion": 20.00},
}

# Cost band labels for telemetry and reporting
TIER_COST_BANDS: Dict[str, str] = {
    TIER_0: "$0",
    TIER_1: "$0.05-$0.30/M",
    TIER_2: "$0.50-$3.00/M",
    TIER_3: "$2.00-$10.00/M",
}

# Escalation triggers documenting when to transition up the ladder
TIER_ESCALATION_TRIGGERS: Dict[str, str] = {
    TIER_0: "Output fails syntax or structural verification",
    TIER_1: "Verification confidence < threshold (calibrated abstention)",
    TIER_2: "Multi-step planning or complex debugging failure",
    TIER_3: "Terminal tier (manual operator escalation only)",
}

# Suffixes that already specify a variant endpoint and should not take :floor
_NON_FLOOR_SUFFIXES = (":free", ":floor", ":nitro", ":extended", ":exact")

# Complexity classification keywords
_T0_KEYWORDS = (
    "comment", "docstring", "lint", "format", "typo", "rename",
    "whitespace", "style", "signature", "explain", "summarize",
)

_T3_KEYWORDS = (
    "architect", "concurrency", "deadlock", "race condition", "mutex",
    "lock", "thread", "parallel", "cryptograph", "security", "exploit",
    "vulnerability", "consensus", "protocol", "invariant", "migration",
    "distributed", "zero-copy", "memory leak", "tamper", "hash chain",
)

_T2_KEYWORDS = (
    "plan", "dag", "multi-file", "refactor", "debug", "investigate",
    "failing test", "traceback", "exception", "state machine", "rollback",
)


def floor_model(model_id: str, enable_floor: bool = True) -> str:
    """Format an OpenRouter model identifier with :floor unless already variant-tagged.

    If enable_floor is False or model_id is empty or already ends with a known
    variant tag (:free, :floor, :nitro, etc.), returns model_id as-is.
    """
    if not enable_floor or not model_id:
        return model_id
    if any(model_id.endswith(s) for s in _NON_FLOOR_SUFFIXES):
        return model_id
    return f"{model_id}:floor"


def strip_variant_suffix(model_id: str) -> str:
    """Strip variant tags like :floor or :free for canonical pricing or BYOK lookups."""
    if not model_id:
        return model_id
    for s in _NON_FLOOR_SUFFIXES:
        if model_id.endswith(s):
            return model_id[:-len(s)]
    return model_id


def classify_task_tier(prompt: str, target_files: Optional[Sequence[str]] = None) -> str:
    """Classify a task or prompt into an explicit tier (T0, T1, T2, T3)."""
    p_lower = prompt.lower()
    files = list(target_files or [])

    # Multi-file edits immediately qualify for at least Tier 2
    if len(files) > 2:
        if any(kw in p_lower for kw in _T3_KEYWORDS):
            return TIER_3
        return TIER_2

    # Check high-complexity markers
    if any(kw in p_lower for kw in _T3_KEYWORDS):
        return TIER_3

    # Check mid-complexity markers
    if any(kw in p_lower for kw in _T2_KEYWORDS) or len(files) >= 2:
        return TIER_2

    # Check ultra-simple T0 markers
    if any(kw in p_lower for kw in _T0_KEYWORDS) and len(files) <= 1:
        return TIER_0

    # Default workhorse tier is T1 (ultra-cheap draft)
    return TIER_1


def next_tier(current_tier: str) -> Optional[str]:
    """Return the next escalated tier, or None if already at T3."""
    try:
        idx = TIER_ORDER.index(current_tier)
        if idx + 1 < len(TIER_ORDER):
            return TIER_ORDER[idx + 1]
    except ValueError:
        pass
    return None


def get_tier_route(
    tier: str,
    enable_floor: bool = True,
    *,
    trial_model: Optional[str] = None,
) -> Dict[str, Any]:
    """Return complete routing metadata for a given tier.

    When ``trial_model`` (#197) is supplied, it is placed at the head of the
    run's candidate list while preserving the rest of the tier's fallback
    ladder and without mutating ``TIER_MODELS``.
    """
    t = tier if tier in TIER_MODELS else TIER_1
    canonical = list(TIER_MODELS[t])
    trial_active = False
    if trial_model and str(trial_model).strip():
        tm_clean = strip_variant_suffix(str(trial_model).strip())
        canonical = [tm_clean] + [m for m in canonical if strip_variant_suffix(m) != tm_clean]
        trial_active = True
    models = [floor_model(m, enable_floor) for m in canonical]
    if trial_active and str(trial_model).strip().endswith(_NON_FLOOR_SUFFIXES):
        models[0] = str(trial_model).strip()
    out = {
        "tier": t,
        "models": models,
        "canonical_models": canonical,
        "max_price": dict(TIER_MAX_PRICE[t]),
        "cost_band": TIER_COST_BANDS[t],
        "escalation_trigger": TIER_ESCALATION_TRIGGERS[t],
    }
    if trial_active:
        out["trial_model"] = str(trial_model).strip()
        out["reversible_trial"] = True
    return out


def resolve_task_class(
    task_class: str,
    *,
    enable_floor: bool = True,
    trial_model: Optional[str] = None,
) -> Dict[str, Any]:
    """Resolve a named task class (#195) into its tier route and candidate ladder.

    Supported task classes: ``fast``, ``vote``, ``cheap-capable``, ``implement``,
    ``specialist``, ``judge``, ``plan``, ``frontier`` (plus direct tier names
    ``T0``..``T3``). Unknown classes default safely to ``T1``.
    """
    key = str(task_class or "implement").strip().lower()
    if key.upper() in TIER_MODELS:
        tier = key.upper()
    else:
        tier = TASK_CLASS_TIERS.get(key, TIER_1)
    route = get_tier_route(tier, enable_floor=enable_floor, trial_model=trial_model)
    route["task_class"] = key
    return route


# ---- Provider backends (#447 / EV-7) -------------------------------------
# The table names MODELS; this registry names the PROVIDERS those models are
# dispatched to, so "which backend" is a table concept instead of a branch
# inside chat(). The three backends are the ones ``fireworks.resolve_route``
# already implements, and that function stays the single owner of the actual
# provider decision (offer resolution and fail-closed behaviour included).
OPENROUTER_BACKEND = "openrouter"


def backend_for_model(model_id: str) -> str:
    """The provider a model id belongs to, by the id's own shape.

    ``muse-`` ids are Meta's; every namespaced direct id (``groq/``,
    ``cerebras/``, ``kilo/``, ``tokenrouter/``, ``nim/``, ``zai/``,
    ``cloudflare/``, ``googleai/``) belongs to its direct backend --
    that mapping is owned by :func:`harness.direct_compat.provider_for`
    and delegated to here, never re-implemented; confirmed Fireworks
    paths are Fireworks'; everything else is OpenRouter. The
    precedence is this function's own -- Meta, then the direct-compat
    mapping, then Fireworks, then OpenRouter -- exposed as data so
    the table can report its coverage. It is not
    ``fireworks.resolve_route``'s precedence: that function decides
    only among Meta, Fireworks and OpenRouter (with their enablement
    gates) and has no direct-compat branch.
    """
    from .config import (FIREWORKS_PROVIDER, META_PROVIDER,
                         is_fireworks_model_path, is_meta_model_id)
    from .direct_compat import provider_for as _direct_provider_for
    from .errors import HarnessError
    if not isinstance(model_id, str) or not model_id.strip():
        raise ValueError("a model id is required to resolve a backend")
    if is_meta_model_id(model_id):
        return META_PROVIDER
    try:
        return _direct_provider_for(model_id)
    except HarnessError:
        pass  # not a direct-backend id: fall through to Fireworks/OR
    if is_fireworks_model_path(model_id):
        return FIREWORKS_PROVIDER
    return OPENROUTER_BACKEND


def backend_registry() -> Dict[str, str]:
    """Every registered backend and the key surface that serves it.

    One list, so adding a provider is a registry entry rather than another
    special case. The key text is a pointer for diagnostics, never a value.
    """
    from .config import (CEREBRAS_PROVIDER, CLOUDFLARE_PROVIDER,
                         FIREWORKS_PROVIDER, GOOGLEAI_PROVIDER,
                         GROQ_PROVIDER, KILO_PROVIDER, META_PROVIDER,
                         NIM_PROVIDER, TOKENROUTER_PROVIDER, ZAI_PROVIDER)
    return {
        META_PROVIDER: "META_API_KEY/MUSE_API_KEY (~/.config/harness/meta.env)",
        GROQ_PROVIDER: "GROQ_API_KEY (~/.config/harness/groq.env)",
        CEREBRAS_PROVIDER: "CEREBRAS_API_KEY (~/.config/harness/cerebras.env)",
        KILO_PROVIDER: "no key required (free gateway); optional KILO_API_KEY (~/.config/harness/kilo.env)",
        TOKENROUTER_PROVIDER: "TOKENROUTER_API_KEY (~/.config/harness/tokenrouter.env)",
        NIM_PROVIDER: "NVIDIA_API_KEY (~/.config/harness/nvidia.env)",
        ZAI_PROVIDER: "ZAI_API_KEY (~/.config/harness/zai.env)",
        CLOUDFLARE_PROVIDER: "CLOUDFLARE_API_TOKEN + CLOUDFLARE_ACCOUNT_ID (~/.config/harness/cloudflare.env)",
        GOOGLEAI_PROVIDER: "GOOGLE_API_KEY (~/.config/harness/google.env)",
        FIREWORKS_PROVIDER: "FIREWORKS_API_KEY (~/.config/harness/fireworks.env)",
        OPENROUTER_BACKEND: "OPENROUTER_API_KEY",
    }


def route_for_model(model_id: str, *, settings: Any = None,
                    openrouter_enabled: Optional[bool] = None,
                    fireworks_enabled: Optional[bool] = None,
                    meta_enabled: Optional[bool] = None):
    """Resolve one model id to its ``Route`` through the backend registry.

    Flag precedence: an explicit argument wins; else the settings surface when
    one is supplied; else the backend the id itself names. A Muse id is only
    ever placed in a pool under the Muse preset, and a Fireworks id is only
    ever placed there by naming its confirmed serverless path, so either id's
    own identity is the honest default when no settings object was threaded --
    the fail-closed gates stay where they belong, at the uncommitted-offer
    lookup and the missing-key check in dispatch.

    #304: the Fireworks half of that rule is load-bearing. ``panel_judge`` has
    no settings surface, so its ``chat_routed`` calls resolve with
    ``settings=None``; without the identity default every Fireworks panel seat
    raised "fireworks is disabled" even in a deployment whose settings (and
    env) enabled the provider.
    """
    from .config import (is_direct_compat_id, is_fireworks_model_path,
                         is_meta_model_id)
    from .fireworks import resolve_route
    if is_direct_compat_id(model_id):
        # W0.5 (#510): a namespaced direct id routes by identity, exactly
        # like the Fireworks identity default below -- there is no enable
        # toggle for these backends, the key is the gate and it is enforced
        # at dispatch, not here. An uncommitted wire id fails closed in
        # resolve_offer rather than falling back to another provider.
        from . import direct_compat as _dc
        from .fireworks import Route
        return Route(_dc.provider_for(model_id), model_id,
                     _dc.resolve_offer(model_id))
    if openrouter_enabled is None:
        openrouter_enabled = bool(
            getattr(settings, "openrouter_enabled", True))
    if fireworks_enabled is None:
        if settings is not None:
            fireworks_enabled = bool(
                getattr(settings, "fireworks_enabled", False))
        else:
            fireworks_enabled = is_fireworks_model_path(model_id)
    if meta_enabled is None:
        if settings is not None:
            meta_enabled = bool(getattr(settings, "meta_enabled", False))
        else:
            meta_enabled = is_meta_model_id(model_id)
    return resolve_route(model_id, openrouter_enabled=bool(openrouter_enabled),
                         fireworks_enabled=bool(fireworks_enabled),
                         meta_enabled=bool(meta_enabled))


def classify_model_tier(model_id: str, *, profile: Any = None) -> str:
    """Classify an OpenRouter model ID into its cost tier (T0, T1, T2, T3).

    Resolution order (EV-2):
    1. Exact snapshot price-table entry's tier (explicit catalog identity;
       an explicit zero-rate free alias is ``T0``).
    2. Snapshot ``TIER_MODELS`` membership.
    3. Snapshot price entry or supplied ``profile`` per-token pricing.
    4. Substring heuristics (increments ``unlisted_tier_fallbacks`` counter).

    A ``:free`` suffix alone is never a ``T0`` shortcut: an unlisted or
    nonzero-rate ``:free`` id is classified from its actual catalog entry
    (or refused/fallback-classified like any other unlisted id).
    """
    if not model_id:
        return TIER_0
    m = str(model_id).lower()
    table = _current_price_table()
    exact_entry = table.get(m)
    if isinstance(exact_entry, dict) and exact_entry.get("tier") in TIER_ORDER:
        return str(exact_entry["tier"])
    clean = strip_variant_suffix(m)
    for tier in (TIER_0, TIER_1, TIER_2, TIER_3):
        if any(m == x.lower() or clean == strip_variant_suffix(x.lower())
               for x in TIER_MODELS[tier]):
            return tier
    pt_entry = table.get(clean)
    if isinstance(pt_entry, dict) and pt_entry.get("tier") in TIER_ORDER:
        return str(pt_entry["tier"])
    if profile is not None:
        if getattr(profile, "free", False):
            return TIER_0
        cp = float(getattr(profile, "completion_price", 0.0) or 0.0)
        if cp > 0.0:
            if cp <= 1.0e-6:
                return TIER_1
            if cp <= 4.5e-6:
                return TIER_2
            return TIER_3
    _UNLISTED_TIER_FALLBACKS[clean] = _UNLISTED_TIER_FALLBACKS.get(clean, 0) + 1
    # Heuristics for models outside the default curated list
    if any(k in clean for k in ("max", "o3", "o1", "gpt-4", "gpt-5", "sol", "r1")):
        return TIER_3
    if any(k in clean for k in ("flash", "reasoner", "mini", "medium")):
        return TIER_2
    if any(k in clean for k in ("coder", "small", "lite", "8b", "7b", "chat")):
        return TIER_1
    return TIER_2



