"""Automatic model-catalog refresh for the direct backends.

Why this module exists
----------------------
Until now a model joined a direct backend (TokenRouter, Groq, Cerebras,
Kilo, NIM, Z.ai, Cloudflare, Google AI Studio) only when a human committed
an offer for it in ``direct_compat`` and a rung for it in ``config``'s
pools. Every provider catalog change -- a new $0 model, a delisting, a
price move -- waited on a manual census PR. The owner ruled that backwards
(2026-12-16): the backends publish machine-readable catalogs, so the
harness refreshes its picture from the providers' own ``/models`` feeds
and the committed tables become the offline fallback, not the gate.

What a refresh does
-------------------
For each direct backend whose key resolves (Kilo is keyless), one GET of
the provider's catalog endpoint -- never a chat call -- parsed into the
cache at ``$HARNESS_CONFIG_DIR/catalog_refresh.json`` (24 h TTL, the
``capability`` registry's pattern). Triggers: ``harness serve`` startup
(best-effort; a failure never blocks serving) and the manual
``harness economics --refresh-catalogs``.

Admission rules (the invariants this module must never break)
-------------------------------------------------------------
* GD-1 is untouched. OpenRouter ids are not direct ids and are never
  priced here; ``packs/tiers.snapshot.json`` remains their only price
  record. Fireworks likewise stays on its committed pack.
* A refreshed model is PRICED only when the provider's own feed reports
  both an input and an output per-token price, each finite, non-negative,
  and at most ``MAX_TRUSTED_PER_TOKEN`` (a plausibility bound: a larger
  number is a different unit or a broken feed, and a feed that cannot be
  trusted on units cannot price a seat). A negative price (Kilo's ``-1``
  dynamic-pricing marker) is not a price. An unpriced refreshed model is
  catalog presence only: ``direct_compat.resolve_offer`` still refuses
  it, exactly as it refuses an uncommitted id today.
* A refreshed model enters the FREE ladder only when the feed prices it
  exactly $0 in AND $0 out. Zero is unit-invariant -- $0 is $0 in any
  feed convention -- which is what makes automatic $0 admission safe
  even on a feed whose nonzero unit convention is unverified.
* Committed offers win. ``resolve_offer`` consults the committed tables
  first and the refreshed cache only for ids they do not carry, so a
  refresh can add models but can never reprice or remove a committed
  one. A failed refresh changes nothing: the previous cache (or no
  cache) stands and the report says why.

Feed shapes (catalog GETs only): OpenRouter style ``{"data": [...]}``
with per-token string pricing on Groq, Kilo and (by its gateway design)
TokenRouter; bare ``{"data": [...]}`` with no pricing on NIM and Z.ai
(presence only); Cloudflare's account model search ``{"result": [...]}``
(presence only -- Workers AI bills in Neurons, not per-token prices);
Google's native ``{"models": [...]}`` behind the ``x-goog-api-key``
header (presence only). Live-proven 2026-12-20 from the operator seat:
Groq (rows + per-token pricing), NIM, Z.ai, Cloudflare, Google.
Fixture-proven only: TokenRouter (its credential is rejected
provider-side; see #1136), Cerebras (no key held on the operator seat),
and Kilo -- Kilo's catalog endpoint answered the keyless pull with
HTTP 401 ``invalid_token`` on 2026-12-20, so that lane reports
``failed`` and the committed catalog stands until a live Kilo key is
configured; its parse/admission path is fixture-proven.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
import time
import urllib.error
import urllib.request

from . import config as _config
from .errors import HarnessError
from .output import eprint

#: Cache file name inside the harness config dir.
CATALOG_CACHE_FILENAME = "catalog_refresh.json"
CATALOG_CACHE_SCHEMA = 1

#: At most one catalog pull per backend per TTL (the capability
#: registry's 24 h pattern).
CATALOG_REFRESH_TTL = 24 * 3600

#: Plausibility bound for a provider-reported per-token price. The most
#: expensive published per-token rate in any committed table is orders of
#: magnitude below this; a feed value above it is a per-million figure or
#: garbage, and either way it must not price a seat.
MAX_TRUSTED_PER_TOKEN = 0.001

_FETCH_TIMEOUT = 20


def catalog_cache_path():
    """The refreshed-catalog cache path (config dir, like capabilities)."""
    return os.path.join(_config.CONFIG_DIR, CATALOG_CACHE_FILENAME)


# --------------------------------------------------------------------------
# Feed fetching
# --------------------------------------------------------------------------

def _default_fetch(url, api_key, auth="bearer", timeout=_FETCH_TIMEOUT):
    """One bounded catalog GET -> parsed JSON. Raises HarnessError.

    Catalog reads are best-effort by design (a failure leaves the
    committed fallback standing), so this helper deliberately does not
    ride the chat transport's retry machinery: one attempt, a short
    timeout, and the provider's own error body named in the refusal.
    """
    if auth == "google":
        headers = {"x-goog-api-key": api_key or "",
                   "User-Agent": "harness-catalog-refresh"}
    else:
        from ._http import provider_headers
        headers = provider_headers(api_key or "")
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:200]
        finally:
            exc.close()
        raise HarnessError(f"catalog GET {url} -> HTTP {exc.code}: "
                           f"{detail}") from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise HarnessError(f"catalog GET {url} failed: {exc}") from exc
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise HarnessError(f"catalog GET {url} returned non-JSON") from exc
    if isinstance(payload, dict) and payload.get("error"):
        err = payload["error"]
        msg = err.get("message", err) if isinstance(err, dict) else err
        raise HarnessError(f"catalog GET {url} returned an error: {msg}")
    return payload


def _base_url(env_name, default):
    return (os.environ.get(env_name) or default).rstrip("/")


def _catalog_url(provider, account_id=None):
    """The catalog endpoint URL for one direct backend."""
    from . import direct_compat as _dc
    if provider == _config.GROQ_PROVIDER:
        return _base_url(_dc.GROQ_BASE_URL_ENV, _config.GROQ_BASE_URL) + "/models"
    if provider == _config.CEREBRAS_PROVIDER:
        return _base_url(_dc.CEREBRAS_BASE_URL_ENV,
                         _config.CEREBRAS_BASE_URL) + "/models"
    if provider == _config.KILO_PROVIDER:
        return _base_url(_dc.KILO_BASE_URL_ENV, _config.KILO_BASE_URL) + "/models"
    if provider == _config.TOKENROUTER_PROVIDER:
        return _base_url(_dc.TOKENROUTER_BASE_URL_ENV,
                         _config.TOKENROUTER_BASE_URL) + "/models"
    if provider == _config.NIM_PROVIDER:
        return _base_url(_dc.NIM_BASE_URL_ENV, _config.NIM_BASE_URL) + "/models"
    if provider == _config.ZAI_PROVIDER:
        return _base_url(_dc.ZAI_BASE_URL_ENV, _config.ZAI_BASE_URL) + "/models"
    if provider == _config.CLOUDFLARE_PROVIDER:
        if not account_id:
            raise HarnessError("Cloudflare catalog needs an account id")
        return ("https://api.cloudflare.com/client/v4/accounts/"
                f"{account_id}/ai/models/search")
    if provider == _config.GOOGLEAI_PROVIDER:
        # The native catalog endpoint: the OpenAI-compatible base 404s on
        # /models, and the native endpoint wants the x-goog-api-key
        # header rather than a Bearer token (live-verified 2026-12-16).
        return "https://generativelanguage.googleapis.com/v1beta/models"
    raise HarnessError(f"no catalog endpoint for provider '{provider}'")


#: (provider, namespaced prefix, key resolver name, envelope key, auth).
#: The envelope is where the model rows live in the feed payload.
_BACKENDS = (
    (_config.TOKENROUTER_PROVIDER, _config.TOKENROUTER_MODEL_PREFIX,
     "resolve_tokenrouter_key", "data", "bearer"),
    (_config.GROQ_PROVIDER, _config.GROQ_MODEL_PREFIX,
     "resolve_groq_key", "data", "bearer"),
    (_config.CEREBRAS_PROVIDER, _config.CEREBRAS_MODEL_PREFIX,
     "resolve_cerebras_key", "data", "bearer"),
    (_config.KILO_PROVIDER, _config.KILO_MODEL_PREFIX,
     "resolve_kilo_key", "data", "bearer"),
    (_config.NIM_PROVIDER, _config.NIM_MODEL_PREFIX,
     "resolve_nim_key", "data", "bearer"),
    (_config.ZAI_PROVIDER, _config.ZAI_MODEL_PREFIX,
     "resolve_zai_key", "data", "bearer"),
    (_config.CLOUDFLARE_PROVIDER, _config.CLOUDFLARE_MODEL_PREFIX,
     "resolve_cloudflare_key", "result", "bearer"),
    (_config.GOOGLEAI_PROVIDER, _config.GOOGLEAI_MODEL_PREFIX,
     "resolve_google_key", "models", "google"),
)

_PROVIDERS = {row[0]: row for row in _BACKENDS}


def provider_prefix(provider):
    """The namespaced id prefix for a direct provider, else raise."""
    row = _PROVIDERS.get(provider)
    if row is None:
        raise HarnessError(f"provider '{provider}' has no catalog refresh")
    return row[1]


# --------------------------------------------------------------------------
# Feed parsing
# --------------------------------------------------------------------------

def _trusted_rate(value):
    """A provider-reported per-token price, or None when not trustworthy.

    Accepts numbers and numeric strings (the gateway feeds publish
    strings). None, non-numeric, non-finite, negative (a dynamic-pricing
    marker, e.g. Kilo's ``-1``) and implausibly large values are all
    "no price": the model stays catalog presence, never a priced seat.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        rate = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(rate) or rate < 0.0 or rate > MAX_TRUSTED_PER_TOKEN:
        return None
    return rate


def _parse_rows(provider, payload):
    """Feed payload -> [{wire, prompt, completion, context_length}].

    ``prompt``/``completion`` are floats when the feed prices the model
    trustworthily (BOTH sides), else None -- a half-priced model is an
    unpriced model. Rows without a usable wire id are skipped, never
    guessed at.
    """
    _provider, _prefix, _resolver, envelope, _auth = _PROVIDERS[provider]
    if not isinstance(payload, dict):
        raise HarnessError(f"{provider} catalog returned "
                           f"{type(payload).__name__}, not an object")
    rows = payload.get(envelope)
    if not isinstance(rows, list):
        raise HarnessError(f"{provider} catalog has no '{envelope}' list")
    parsed = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        wire = row.get("id") or row.get("name")
        if provider == _config.GOOGLEAI_PROVIDER:
            # Native shape: name is "models/<wire>", and only
            # generateContent models are chat rungs.
            if not isinstance(wire, str):
                continue
            methods = row.get("supportedGenerationMethods") or []
            if "generateContent" not in methods:
                continue
            wire = wire.removeprefix("models/")
        if provider == _config.CLOUDFLARE_PROVIDER:
            # The search row's `id` is an internal UUID; the wire id the
            # account dispatches to is its `name` (@cf/...).
            wire = row.get("name") or wire
        if not isinstance(wire, str) or not wire:
            continue
        prompt = completion = None
        pricing = row.get("pricing")
        if isinstance(pricing, dict):
            p = _trusted_rate(pricing.get("prompt"))
            c = _trusted_rate(pricing.get("completion"))
            if p is not None and c is not None:
                prompt, completion = p, c
        ctx = row.get("context_length")
        parsed.append({
            "wire": wire,
            "prompt": prompt,
            "completion": completion,
            "context_length": int(ctx) if isinstance(ctx, int) else 0,
        })
    if not parsed:
        raise HarnessError(f"{provider} catalog contained no usable rows")
    return parsed


# --------------------------------------------------------------------------
# Cache
# --------------------------------------------------------------------------

def load_catalog_cache(path=None):
    """The persisted refresh cache; {} when missing or unreadable."""
    path = path or catalog_cache_path()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("backends"), dict):
        return {}
    return data


def save_catalog_cache(cache, path=None):
    """Persist the cache atomically (temp file + replace, config's way)."""
    path = path or catalog_cache_path()
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory or ".",
                               prefix=".catalog_refresh-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------
# Refresh
# --------------------------------------------------------------------------

def refresh_catalogs(fetch=None, path=None, force=False, now=None,
                     keys=None):
    """Refresh every direct backend's catalog entry in the cache.

    ``fetch(url, api_key, auth=...)`` is injectable for tests; the default
    is the bounded urllib GET above. ``keys`` may override a provider's
    key (presence is what matters; values are never logged or cached).

    Returns ``{provider: {"status", "models", "priced", "error"}}`` with
    status one of ``refreshed`` / ``fresh`` (inside TTL) /
    ``skipped-no-key`` / ``failed``. A failure never raises and never
    touches the backend's previous cache entry: refresh failure changes
    nothing, and the report says why.
    """
    fetch = fetch or _default_fetch
    now = time.time() if now is None else now
    cache = load_catalog_cache(path)
    backends = cache.setdefault("backends", {})
    cache["schema_version"] = CATALOG_CACHE_SCHEMA
    report = {}
    dirty = False
    for provider, _prefix, resolver_name, _envelope, auth in _BACKENDS:
        entry = backends.get(provider)
        if keys is not None and provider in keys:
            key = keys[provider]
        else:
            key = getattr(_config, resolver_name)()
        if not key:
            report[provider] = {"status": "skipped-no-key", "models": 0,
                                "priced": 0, "error": None}
            continue
        if (provider == _config.KILO_PROVIDER
                and key == _config.KILO_NO_KEY_SENTINEL):
            # Kilo's keyless mode: dispatch translates the sentinel to
            # an empty posted key (chat.py), because Kilo rejects bearer
            # <redacted> it did not issue. The catalog fetch must do the
            # same or the keyless lane's refresh fails on every pull.
            key = ""
        if (not force and isinstance(entry, dict)
                and now - float(entry.get("fetched_at") or 0)
                < CATALOG_REFRESH_TTL):
            models = entry.get("models") or []
            report[provider] = {
                "status": "fresh", "models": len(models),
                "priced": sum(1 for m in models
                              if m.get("prompt") is not None),
                "error": entry.get("error")}
            continue
        try:
            account_id = (_config.resolve_cloudflare_account_id()
                          if provider == _config.CLOUDFLARE_PROVIDER
                          else None)
            url = _catalog_url(provider, account_id=account_id)
            payload = fetch(url, key, auth=auth)
            models = _parse_rows(provider, payload)
        except Exception as exc:  # refresh failure changes nothing
            report[provider] = {"status": "failed", "models": 0,
                                "priced": 0, "error": str(exc)}
            eprint(f"[warn] catalog refresh failed for {provider}: {exc}")
            continue
        backends[provider] = {"fetched_at": now, "error": None,
                              "models": models}
        dirty = True
        report[provider] = {
            "status": "refreshed", "models": len(models),
            "priced": sum(1 for m in models if m.get("prompt") is not None),
            "error": None}
    if dirty:
        save_catalog_cache(cache, path)
    return report


def refresh_catalogs_best_effort(**kwargs):
    """Server-start trigger: refresh, and never let it break the caller.

    The one opt-out is ``HARNESS_CATALOG_REFRESH_DISABLE=1``: the unit
    suite pins it in ``tests/__init__`` (the ledger/focus/control
    isolation pattern), because a server start inside a test must stay
    hermetic -- key resolvers legitimately find the operator's real
    keys, and a catalog pull from a test is a real network call. The
    manual ``harness economics --refresh-catalogs`` path is NOT gated:
    an explicit operator request always runs.
    """
    if os.environ.get("HARNESS_CATALOG_REFRESH_DISABLE") == "1":
        return {}
    try:
        return refresh_catalogs(**kwargs)
    except Exception as exc:  # pragma: no cover - belt and braces
        eprint(f"[warn] catalog refresh skipped: {exc}")
        return {}


# --------------------------------------------------------------------------
# Consumers
# --------------------------------------------------------------------------

def refreshed_models(provider, path=None):
    """The cached refreshed rows for one provider ([] when none)."""
    cache = load_catalog_cache(path)
    entry = (cache.get("backends") or {}).get(provider)
    if not isinstance(entry, dict):
        return []
    return [m for m in (entry.get("models") or []) if isinstance(m, dict)]


def refreshed_offer(model, path=None):
    """A DirectOffer priced from the refreshed cache, else None.

    Consulted by ``direct_compat.resolve_offer`` only for ids the
    committed tables do not carry. Returns None -- leaving the caller to
    refuse as it does today -- unless the provider's own feed priced the
    model trustworthily (both sides, inside the plausibility bound,
    re-validated here so a hand-edited cache cannot price a seat).
    """
    from .direct_compat import DirectOffer, provider_for
    try:
        provider = provider_for(model)
    except HarnessError:
        return None
    row = _PROVIDERS.get(provider)
    if row is None:
        return None
    wire = model[len(row[1]):]
    for entry in refreshed_models(provider, path):
        if entry.get("wire") != wire:
            continue
        prompt = _trusted_rate(entry.get("prompt"))
        completion = _trusted_rate(entry.get("completion"))
        if prompt is None or completion is None:
            return None
        return DirectOffer(model, wire, provider, prompt, completion)
    return None


def refreshed_free_models(provider, path=None):
    """Namespaced ids the feed prices exactly $0 in AND $0 out.

    These -- and only these -- join the free ladder automatically (see
    ``config.free_ladder``). Feed order is preserved; the caller dedups
    against the committed rungs.
    """
    prefix = provider_prefix(provider)
    out = []
    for entry in refreshed_models(provider, path):
        if entry.get("prompt") == 0.0 and entry.get("completion") == 0.0:
            out.append(prefix + entry["wire"])
    return out
