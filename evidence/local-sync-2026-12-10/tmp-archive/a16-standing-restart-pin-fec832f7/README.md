# A16 standing restart pin handoff

Base commit `fec832f734744d9f608560d3a770932f72882275`. This candidate stays offline until the owner authorizes A16 after #992 and Component B. Apply the patch only against the verified integration base, or revalidate it if the base has moved.

The burndown and liveness watch paths both omitted the mission pin. They now build the mission in one place and use the verified bytes of the watch's current runtime home. The independent runner gate still checks its loaded home. The tests materialize two distinct home manifests, simulate their adoption, and exercise both watch paths through the real runner pin audit. A verified matching home advances to the mocked pre-desktop boundary. Changed files, a missing runner pin, and a watch that moved ahead of the runner stop before any window is constructed.

The patch affects two tracked paths. All changes here are an ignored handoff artifact. No worktree branch, production watcher, dispatch queue, or GitHub state was changed for A16.

## Verify offline

Run `python tmp/a16-standing-restart-pin-fec832f7/build_and_test.py` from the Harness clone. The script extracts the exact base to an operating-system temporary directory, checks and applies the patch, compares both applied file contents with the candidate, runs Ruff, and runs the targeted test nodes. Add `--export` to regenerate the portable patch and manifest here.

The rehearsal passed 20 tests and 8 subtests on Python 3.14, plus Ruff and `git apply --check`. Pytest emitted one deprecation warning from the installed AnyIO plugin.

Patch SHA256 `54d5140d2268e178b0ed48338118aaa8922a5a4f6259dbfa57d08416bef610f2`.

