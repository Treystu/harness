from pathlib import Path
import json, subprocess

def get(pr):
    out = subprocess.run(["gh","pr","view",str(pr),"--json","body","--jq",".body"],
                         capture_output=True, text=True, check=True)
    return out.stdout

def put(pr, body, name):
    p = Path("tmp/%s" % name); p.write_text(body, encoding="utf-8")
    subprocess.run(["gh","pr","edit",str(pr),"--body-file",str(p)], check=True)

# ---------- #965 ----------
b965 = get(965)
assert "Head SHA" not in b965, "already has a head line"
b965 = b965.rstrip() + """

## Head and evidence at this head

Head SHA: `f7210df943f706191d2450bf5b8cb9535b971ac0` (base `main` `08ff63aa`; merge-forwarded from `dd0329f3`).

- `python -m unittest tests.test_desktop_containment` — **3 tests, OK at `f7210df9`** (re-run at this head).
- CircleCI at `f7210df9`: **17/17 contexts success**, read individually per context by me, zero non-success.
- Delta: 1 file, `tests/test_desktop_containment.py`, +171/-0. Tests only; no production code.
"""
put(965, b965, "pr965-body.md")

# ---------- #967 ----------
b967 = get(967)
old = ("- `python -m unittest tests.test_commission_identity` — **2 tests, OK** at `1faa91b0`.\n"
       "- `python -m unittest tests.test_freebuff_navigation` — **202 tests, OK**.\n"
       "- CircleCI on `1faa91b0`: **17/17 success**.")
assert old in b967, "967 evidence block not found"
new = ("Head SHA: `180ea0c1c6e9c6af746bca83c9672c4bdb5d858a` (base `main` `08ff63aa`; "
       "merge-forwarded from `1faa91b0`).\n\n"
       "- `python -m unittest tests.test_commission_identity tests.test_freebuff_navigation` — "
       "**204 tests (2 identity + 202 navigation), OK at `180ea0c1`** — re-run at this head, not carried over.\n"
       "- CircleCI on `180ea0c1`: **17/17 success**, read individually per context by me, zero non-success.\n"
       "- Delta: 3 files, +48/-1.")
b967 = b967.replace(old, new)
put(967, b967, "pr967-body.md")
print("bodies refreshed")
