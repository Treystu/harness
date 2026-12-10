## CLOSED on its own close test — PR #971 merged at `fff37048`

The disposition at c.7372106500 named what this issue needed to close: one table, a typed refusal, round-trip fixtures, and a registry bijection. All four are on main now (merge `fff37048c1e652a297507de2d7ef6c317bbc5790`, head `db9ab1f1`, rail 17/17 per context, gate authorization c.7374616967).

- **One table** — `scripts/lane_manifest.py`, 13 rows. The dispatcher's `PINNED_UUIDS` (8), `PROJECT_OF`, `SESSIONS`, `BURN_SESSIONS`, `SESSION_TITLES`, `LANE_MARKERS` and the watch's `REGISTRY_STEMS` (5) and `LANE_ALIASES` (12) are derived from it, each shape pinned by test.
- **Typed refusal** — `LaneIdentityError` with `unknown-lane`, `no-thread`, `ambiguous-lane`; a prefix is not an identity; a body naming two lanes parks the duty instead of binding the earliest alias, and the parked record now carries `ambiguous-lane` rather than a generic `no-lane`.
- **Round-trip fixtures** — every row drives manifest -> dispatcher tables -> watch tables -> back to its own thread; a lane addressable on one surface and unknown on the other fails.
- **Bijection** — every registry `*.md` is either bound to exactly one row or named in `UNBOUND_REGISTRY_FILES`; a bound stem resolves back to its own row.

Two identity collisions this issue existed to end, both fixed and tested at the merge head: the SCMessenger lane was receiving the Commission's `driver-manager-unification.md` because its label was slugged (it is `scm-lane-a.md` at `2ae32937`), and the Workspace Audit lane asked for `workspace-audit.md` while the registry holds `audit-workspace.md`, which parked every continuation for `742ec55d` as unregistered.

Named residuals, unchanged and not hidden by this close: the `bigenergyco.md` / `bigenergyco-full-burndown.md` pair stays one lane with two files pending the owner's naming decision; runtime-copy provenance from the admitted commit and runtime enforcement of the 30-second rule remain ask (3)/(4) work, carried on the Gate Two gap list.
