#!/usr/bin/env python
"""Replace #967's head/evidence block with the merge-forwarded head. Raw bytes only."""
import json
import sys

OLD = (
    "Head SHA: `180ea0c1c6e9c6af746bca83c9672c4bdb5d858a` (base `main` `08ff63aa`; "
    "merge-forwarded from `1faa91b0`).\n"
    "\n"
    "- `python -m unittest tests.test_commission_identity tests.test_freebuff_navigation` \u2014 "
    "**204 tests (2 identity + 202 navigation), OK at `180ea0c1`** \u2014 re-run at this head, not carried over.\n"
    "- CircleCI on `180ea0c1`: **17/17 success**, read individually per context by me, zero non-success.\n"
    "- Delta: 3 files, +48/-1.\n"
)

NEW = (
    "Head SHA: `f4b9a2e37f091515d1b67812b73e4b23d2770c0e` (base `main` `bc9e35ff`, "
    "the post-#965 main; merge-forwarded from `180ea0c1`).\n"
    "\n"
    "- Merge-forward: merge tree `cefc3ebb` equals the precomputed `git merge-tree bc9e35ff 180ea0c1` "
    "\u2014 zero conflict resolution. Authored patch content byte-identical to `180ea0c1`'s (94 diff lines, `index` lines excluded).\n"
    "- `python -m unittest tests.test_commission_identity` \u2014 **2 tests, OK at `f4b9a2e3`** \u2014 re-run at this head, not carried over.\n"
    "- CircleCI on `f4b9a2e3`: the rail restarted at the new head; the per-context read is taken and recorded before any landing.\n"
    "- Delta against the new base: 3 files, +48/-1.\n"
)


OLD_FAIL = (
    "- `tests.test_freebuff_watch` has one local failure "
    "(`test_a_refused_tick_files_the_reason_instead_of_going_silent`) that reproduces on a "
    "clean `origin/main` worktree; not caused by this change.\n"
)

NEW_FAIL = (
    "- `python -m unittest tests.test_freebuff_watch` \u2014 **195 tests, OK at `f4b9a2e3`**. "
    "The single local failure noted at `180ea0c1` "
    "(`test_a_refused_tick_files_the_reason_instead_of_going_silent`) did not reproduce at this head.\n"
)


def main() -> int:
    with open("tmp/967-body-old.md", "rb") as fh:
        body = fh.read().decode("utf-8")
    if body.count(OLD) != 1 or body.count(OLD_FAIL) != 1:
        print("REFUSED: anchors found %d / %d" % (body.count(OLD), body.count(OLD_FAIL)))
        return 1
    out = body.replace(OLD, NEW).replace(OLD_FAIL, NEW_FAIL)
    with open("tmp/967-body-new.md", "wb") as fh:
        fh.write(out.encode("utf-8"))
    with open("tmp/967-body.json", "wb") as fh:
        fh.write(json.dumps({"body": out}, ensure_ascii=False).encode("utf-8"))
    print("ok bytes=%d emdash=%d" % (len(out.encode("utf-8")), out.count("\u2014")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
