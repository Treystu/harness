"""File the C1 terminal states once on #844 and mark the mirror.

STEP 1's missing limb is the filing, not the silence: the C1 store now holds
four terminal HELD records at the deployed pin (#295 c.7266405738).
"""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import driver_state_store as store  # noqa: E402

REPO = "Treystu/harness"
ISSUE = 844

BODY = """## TERMINAL HELD — C1 store discharge (Lane 1, 2026-11-30T03:07Z)

STEP 1's owed limb (#295 c.7266405738): four held duties now carry a **terminal HELD in the C1 store** (`~/.harness/driver-watch/state`), each stamped with the deployed pin `dfc829e12e9d14adbd1bb30b3a38851e6e857934`, each with a `failed` receipt, each refusal named once. No further claim cycle is owed for any of them.

| duty | thread | store state | fingerprint | why it can never deliver on this pin |
|---|---|---|---|---|
| `dyn-7263199512-315608d2` | Lane 1 | terminal HELD + failed receipt | `ui-unreadable:lane-in-turn` | refused twice (02:04:51Z, 02:13:39Z) at `probes=1`, `budget_seconds=20.0`, `warm=1231` |
| `dyn-7266893401-315608d2` | Lane 1 | terminal HELD + failed receipt | `ui-unreadable:lane-in-turn` | claimed 02:20:58Z, held lane-in-turn, undelivered when the lane stopped 02:29:11Z |
| `dyn-7266941551-2ae32937` | SCMessenger A | terminal HELD + failed receipt | `bind:no session of record` | pinned UUID `2ae32937-c991-…` absent from the app's store |
| `dyn-7266942834-f90f01e9` | Workspace Audit | terminal HELD + failed receipt | `bind:no session of record` | pinned UUID `f90f01e9-128f-…` absent from the same census |

**Refusing evidence for the two bind failures (measured this turn, read-only):** a census of the app's own Partitions stores (`Local Storage/leveldb`, `IndexedDB/https_freebuff.com_0.indexeddb.leveldb`) enumerated **257 distinct session UUIDs**. `2ae32937` and `f90f01e9` appear in none of them, while `315608d2`, `918dad1a`, `0d7e2f37`, `0319b9f6`, `6d39cf4f`, `46472fcc`, `7d4a9b14` all resolve. The pins cannot verify because the sessions no longer exist under those ids — re-binding must re-derive an id, not re-trust the pin.

**Cause behind both Lane 1 holds, at the cause (R2's live instance):** `deliver_when_free` clamps its boundary window with `budget = min(wait_seconds, UI_PROBE_BUDGET_SECONDS)` — a 900 s deliver window becomes 20 s — and `surface_preflight` treats a `running` control as decisive, refusing on probe 1. So the duty's own wait-for-the-arrow channel made a single 3 s read and refused, while a hold is then skipped by every later claim scan (`if duty_hold(...): continue`) and releasable only by a coarse liveness tick that must itself catch an idle probe in the seconds-long inter-turn gap. Evidence: the phase closed in 3 s on every attempt (`failure.json`: `probes: 1`, `budget_seconds: 20.0`), not in the 780 s window the claim set (`phase_timeout >= 780`).

**Cure direction (in code this turn):** the deliver window waits the boundary it was given while keeping every *decisive* fault decisive (occupied composer, pane bleed, unreadable control stay terminal on the first read); a turn-class hold becomes a claimable deferral rather than a dead end; and the live path writes its state to this store instead of marker files alone (the store is currently reachable only from its own unit test).

Store summary at filing: `{"claim": 0, "dispatch": 0, "hold": 4, "held": 4, "receipt": 4, "sha": "dfc829e12e9d…"}`.
"""


def post(body):
    path = Path(__file__).parent / "terminal-held-844.json"
    path.write_text(json.dumps({"body": body}), encoding="utf-8")
    out = subprocess.run(
        ["gh", "api", f"repos/{REPO}/issues/{ISSUE}/comments",
         "--input", str(path), "--jq", ".id"],
        capture_output=True, text=True, check=False)
    if out.returncode != 0:
        raise SystemExit(f"post failed: {out.stderr.strip()}")
    return int(out.stdout.strip())


def main():
    comment = post(BODY)
    print("filed", comment)
    instance = store.Store()
    for dispatch, thread in ((7263199512, "315608d2"), (7266893401, "315608d2"),
                             (7266941551, "2ae32937"), (7266942834, "f90f01e9")):
        item = f"dyn-{dispatch}-{thread}"
        for kind in (store.KIND_HOLD, store.KIND_RECEIPT):
            instance.mark_mirrored(kind, item, comment)
    print(json.dumps(instance.summary(), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
