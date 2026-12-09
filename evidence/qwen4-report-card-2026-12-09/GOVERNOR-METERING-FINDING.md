# FINDING — SpendGovernor does not meter the `chat_routed` library path

**Filed:** 2026-12-09, local seat (evidence only; no fix attempted).
**Surfaced by:** the QWEN4 external-model report-card run (see
`QWEN4-REPORT-CARD.md`), which drove paid models through the library
`chat_routed` path under a hard dollar cap and found the operative cap
control had to be the runner's own cost sum, because the governor's
`spent` counter never moved.
**Severity:** any caller that relies on the SpendGovernor alone to cap
spend on this path is **uncapped** (see Risk).

## Minimal reproduction

One paid call through `chat_routed` with a freshly constructed governor
(the dedicated probe run for this finding, 2026-12-09; settings loaded
with `model_preset=""`, `HARNESS_MODEL_PRESET` unset, OpenRouter key from
the operator's configured key file, value never printed):

```
fresh governor: spent before = 0.0
fetch_pricing(qwen/qwen4-35b-a3b) = (2.4e-08, 1.44e-07)   # $0.024/$0.144 per 1M
is_free(qwen/qwen4-35b-a3b) = False
HTTP status = 200; response usage.cost = 3.96792e-06; content = 'ok'
fresh governor: spent after = 0.0
governor._cost_by_model = {}
```

The response carried a real, nonzero, provider-reported cost; the
governor's `spent` stayed exactly `0.0` and its per-model ledger stayed
empty. The same behaviour held at battery scale in the cure pass's
whole-battery qwen4-max run (2026-12-09T13:30Z): 20 calls, the runner's
own sum $0.005722, and the run record's `governor_spent` field printed
exactly `0.0`.

## The code path

- Entry: `harness/chat.py::chat_routed` → `chat_for_route` → `chat`
  (the OpenRouter branch). This is the path `scripts/run_free_baseline.py`
  uses, and the path any library caller holding a model id uses.
- What the governor **did** do on this path:
  - `SpendGovernor.check_byok` ran (chat.py, in `chat`).
  - `SpendGovernor.assert_no_tools` ran on the payload.
  - `SpendGovernor.fetch_pricing` fetched and held the **real live
    prices** from the live OpenRouter catalog (`harness/spend.py::
    fetch_pricing`), and `is_free` answered correctly from them.
  - `chat._ensure_accounted` used the governor to price a response whose
    usage lacked a cost, and normalized `usage["cost"]` on the response
    (`harness/chat.py::_ensure_accounted`, called from `chat._account`).
- What the governor **did not** do on this path:
  - **No preflight.** `SpendGovernor.preflight` (`harness/spend.py`) —
    the worst-case reservation checked against the phase ceiling — is
    never called from `chat`/`chat_routed`. Its only caller is
    `governed_completion`.
  - **No booking.** `SpendGovernor.record_actual` (`harness/spend.py`,
    the method that does `self.spent += actual`) is never called on the
    `chat` success path. Inside `chat`, `record_actual`/`record_overrun`
    appear only on error paths (`account_unknown_usage`,
    `account_cancelled`). The success path returns via `_account`, which
    normalizes the cost into the response usage and stops there.
  - The one success-path booking lives in the wrapper:
    `harness/chat.py::governed_completion` calls `governor.preflight(...)`
    before dispatch and `governor.record_actual(cost, model)` after a
    200 response. Its docstring names it "the sole preflight/chat/billing
    owner for direct text helpers" — i.e. the metering contract is
    fulfilled only for callers who go through `governed_completion` /
    `governed_text`, not for callers who drive `chat`/`chat_routed`
    directly with a governor attached.

## Risk statement

The governor's presence on the `chat_routed` path looks like a cap: it
verifies pricing, checks BYOK, and normalizes costs. But because neither
the preflight reservation nor the actual booking runs, `governor.spent`
remains `0.0` no matter how much the provider bills, and
`governor.remaining()` never decreases. **Any caller relying on the
governor alone for a cap on this path is uncapped** — spend is bounded
only by whatever the caller sums itself from per-response usage (which
is what the report-card runner did) or by the provider key's own limit.
`scripts/run_free_baseline.py` illustrates the trap's benign form: it
exits nonzero if `governor.spent != 0.0`, a check that is meaningful for
the $0 free preset it was written for (where `is_free` zeroes every
cost) but vacuous for a paid model on the same path — it would report
$0.00 spent and exit 0 after any amount of paid dispatch.

## Scope note

This finding is about the library `chat_routed`/`chat` path only. The
governed wrapper path (`governed_completion`) preflights and books
correctly by construction, and nothing here speaks to the session/CLI
lanes that drive it. No fix is attempted in this document; it is the
evidence pack for a harness issue filing.
