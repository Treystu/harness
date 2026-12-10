## Operator requirement: Jev must not be a single point of failure

Retain Jev pre-action and post-result judgments when available. When Jev is unavailable, supported safe simple requests must still complete through deterministic capability/policy checks, bounded execution, and evidence-based result validation. Jev outage alone is not a reason to refuse an otherwise supported safe request.

- Cover missing key, authentication failure, quota exhaustion/429, timeout, transport failure, malformed judgment, and outage between pre-action and post-result judgment. An explicit valid Jev refusal is not an outage and must not be bypassed as fallback.
- Detect absent credentials without a network attempt; bound other attempts by the request deadline and circuit-break repeated failures. Do not add unbounded retries or silently escalate to expensive models.
- Preserve consent, authorization, SSRF/tool restrictions, spend caps and cancellation in degraded mode. If deterministic checks cannot establish that the requested action is permitted or evidence cannot support an answer, defer only that unresolved action/claim with an actionable explanation.
- Distinguish execution status from verification provenance: a successful deterministic result remains useful, visibly marked `Jev unavailable; deterministic verification`, with failure reason and partial pre/post judgment provenance. Never mark it Jev-verified or claim unavailable evidence.
- For the weather request (#219), continue available forecast/alert retrieval with location, source and retrieval time; bounded permitted synthesis may be used where needed. No forecast data means an honest unavailable-data result, not 'no significant weather'.
- Do not repeat an already executed action because post-result Jev failed. Preserve the original result and any incurred usage; recovery affects subsequent requests rather than replaying side effects.
- GUI, CLI and MCP must share this contract. Required tests: Jev healthy, absent before request, failed before execution, failed after execution, repeated outage, restored next request, cancellation, and valid refusal. Assert bounded calls/latency/spend, preserved policy, no duplicate execution, honest terminal status and provenance.

Both Jev-backed and Jev-unavailable modes are release gates for the simple-task matrix. Existing zero-model site smoke is partial degraded-path evidence only; it does not prove outage handling or surface parity. Applies to #207 lifecycle, #219 weather and #177 burndown; this is a plan/acceptance update, not a claim that implementation is complete.
