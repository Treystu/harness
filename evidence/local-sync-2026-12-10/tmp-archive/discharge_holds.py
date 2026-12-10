"""Discharge the four held duties that cannot reach a delivery, terminally in C1.

STEP 1's missing limb (#295 c.7266405738): a duty must reach a terminal state in
the C1 store -- delivered, or terminal HELD with the refusal named once. These
four have no path to a delivery on this pin, each for a named, measured reason,
so the store records the refusal and the mirror files it exactly once.

R2's cause is visible here as well: the store is empty on a pin whose live path
(watch/runner) never imports it. This script writes through the same public API
the fix will use, so the records are the shape the cured path will produce.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import driver_state_store as store  # noqa: E402

# (dispatch, thread, fingerprint, reason)
HELD = (
    (7263199512, "315608d2", "ui-unreadable:lane-in-turn",
     "deliver refused UI_UNREADABLE/lane-in-turn at 2026-11-30T02:04:51Z and again "
     "at 02:13:39Z: probes=1, budget=20.0s, warm=1231, composer row blank. The "
     "deliver phase clamped its boundary wait to 20s and refused on the first "
     "probe, so the duty could only fire inside a seconds-long inter-turn gap. "
     "TERMINAL HELD: the R2 cure (wait-for-boundary + store-backed discharge) "
     "owns the re-issue, not another claim cycle."),
    (7266893401, "315608d2", "ui-unreadable:lane-in-turn",
     "LAUNCH-ALL Lane 1 duty claimed 02:20:58Z, held lane-in-turn, and the lane "
     "stopped at 02:29:11Z with the duty undelivered: the hold is skipped by "
     "every later claim scan and only a coarse liveness tick could release it. "
     "TERMINAL HELD: this is R2's live instance; the boundary cure "
     "(hold discharges at the claim scan, deliver window waits) owns the re-issue."),
    (7266941551, "2ae32937", "bind:no session of record",
     "no session of record could be verified at 02:22:39Z: the pinned UUID "
     "`2ae32937-c991-4c33-87d4-68b8c956ba98` is absent from the app's own store "
     "(census 2026-11-30: 257 distinct session UUIDs enumerated from Local "
     "Storage and IndexedDB; the short id appears in none). TERMINAL HELD: the "
     "lane has no addressable identity; re-binding must re-derive it."),
    (7266942834, "f90f01e9", "bind:no session of record",
     "no session of record could be verified at 02:25:15Z: the pinned UUID "
     "`f90f01e9-128f-497b-b64f-2662ee4051e0` is absent from the same 257-UUID "
     "census. TERMINAL HELD: the lane has no addressable identity; re-binding "
     "must re-derive it."),
)


def main():
    instance = store.Store()
    print("sha", instance.sha, "root", store.state_root())
    out = []
    for dispatch, thread, fingerprint, reason in HELD:
        item = f"dyn-{dispatch}-{thread}"
        record, first = instance.hold(
            item, reason, fingerprint=fingerprint,
            attempts=store.MAX_ATTEMPTS, cap=store.MAX_ATTEMPTS,
            dispatch=dispatch, thread=thread)
        receipt = instance.receipt(
            item, "failed", dispatch=dispatch, thread=thread,
            detail=f"terminal HELD: {fingerprint}")
        out.append({"item": item, "first": first, "hold": record, "receipt": receipt})
        print(json.dumps(out[-1], indent=2, sort_keys=True))
    print(json.dumps(instance.summary(), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
