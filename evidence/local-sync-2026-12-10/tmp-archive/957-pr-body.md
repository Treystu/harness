## Registry landing: two standing prompt files + Lane 1 sleep cap

Lands the two standing prompt files registered on #295 (gate ruling c.7354647698):

- `dispatch/laptop-driver/standing-prompts/driver-manager-unification.md`
- `dispatch/laptop-driver/standing-prompts/bigenergyco-full-burndown.md`

Both follow the G13 CHECK-IN STEER pattern already used by `harness-audit.md`, `lane-1.md` and the other registry entries.

This is the landing act the gate seat required before its re-file trigger fires: the files must exist in the registry the watch reads, not only in a working tree.

### Lane 1 sleep cap (item 4 of the owner-reported defect, c.7356351826)

`lane-1.md` now carries the 2026-11-30 rule as binding text on Lane 1's own steering surface: no single sleep or wait command over 30 seconds; every wait decomposes into cycles of at most 30 seconds, each ending in a state read or a work product; a genuinely long job is a background process writing to a named log that those cycles poll. The breach (a bare `sleep 300`) happened because the cap was only ever federated to a lane channel, never written into this lane's registered prompt.

### Registry pin, and the admitted bytes of the edited prompt

`tests/test_freebuff_restart_reliability.py::RegistryPinTests` now pins **all ten** standing prompts by digest, not six: the ten rows of the #960 table cannot drift without this test failing, and the two new files are named explicitly.

An edited prompt that silently overwrote its admitted bytes would defeat the pin, so `lane-1.md`'s 2026-11-22 admitted text is preserved as `dispatch/laptop-driver/standing-prompts/history/lane-1-2026-11-22.md` and pinned by `test_the_lane_1_migration_record_keeps_its_admitted_bytes`; `lane-1.md` carries a digest for its new text.

## Verification

- CircleCI at the head below: **17/17 contexts success**, read individually per context on that exact commit (a combined status is not the evidence read here); the GitHub Actions rows are the billing lock, not a signal.
- Head SHA: `b08e7692bab137d735452346ab52fd8c24c7606a` (merge of `origin/main` `38a5e129` into `chore/register-standing-prompts`).
- Diff against `origin/main`: 5 files, +67/−4.

Generated with Codebuff 🤖
Co-Authored-By: Codebuff <noreply@codebuff.com>
