#!/usr/bin/env python
"""Replace #965's head/evidence block with the merge-forwarded head. Raw bytes only."""
import json
import sys

CR = "\r\n"

OLD = CR.join([
    "Head SHA: `f7210df943f706191d2450bf5b8cb9535b971ac0` (base `main` `08ff63aa`; "
    "merge-forwarded from `dd0329f3`).",
    "",
    "- `python -m unittest tests.test_desktop_containment` \u2014 **3 tests, OK at `f7210df9`** (re-run at this head).",
    "- CircleCI at `f7210df9`: **17/17 contexts success**, read individually per context by me, zero non-success.",
    "- Delta: 1 file, `tests/test_desktop_containment.py`, +171/-0. Tests only; no production code.",
    "",
])

NEW = CR.join([
    "Head SHA: `01b5d97a1a22ae1bd0ad843bcf3437a61fd2b424` (base `main` `ae6257b9`, "
    "the post-#953 main; merge-forwarded from `f7210df9`).",
    "",
    "- Merge-forward: merge tree `e02cc9de` equals the precomputed `git merge-tree ae6257b9 f7210df9` "
    "\u2014 zero conflict resolution. Authored patch content byte-identical to `f7210df9`'s (176 diff lines, `index` lines excluded).",
    "- `python -m unittest tests.test_desktop_containment` \u2014 **3 tests, OK at `01b5d97a`** (re-run at this head).",
    "- CircleCI at `01b5d97a`: the rail restarted at the new head; the per-context read is taken and recorded before any landing.",
    "- Delta: 1 file, `tests/test_desktop_containment.py`, +171/-0. Tests only; no production code.",
    "",
])


def main() -> int:
    src = "tmp/965-body-old.md"
    with open(src, "rb") as fh:
        raw = fh.read()
    body = raw.decode("utf-8")
    if body.count(OLD) != 1:
        print("REFUSED: anchor found %d times" % body.count(OLD))
        return 1
    out = body.replace(OLD, NEW)
    with open("tmp/965-body-new.md", "wb") as fh:
        fh.write(out.encode("utf-8"))
    with open("tmp/965-body.json", "wb") as fh:
        fh.write(json.dumps({"body": out}, ensure_ascii=False).encode("utf-8"))
    print("ok bytes=%d emdash=%d" % (len(out.encode("utf-8")), out.count("\u2014")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
