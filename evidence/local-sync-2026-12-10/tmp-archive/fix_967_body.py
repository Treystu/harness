from pathlib import Path
import subprocess
b = subprocess.run(["gh","pr","view","967","--json","body","--jq",".body"],
                   capture_output=True, text=True, check=True).stdout
b = b.replace("\r\n", "\n")
old = ("- `python -m unittest tests.test_commission_identity` — **2 tests, OK** at `1faa91b0`.\n"
       "- `python -m unittest tests.test_freebuff_navigation` — **202 tests, OK**.\n"
       "- CircleCI on `1faa91b0`: **17/17 success**.")
assert old in b, "block still not found; head of evidence follows:\n" + b[b.find("## Evidence"):][:400]
new = ("Head SHA: `180ea0c1c6e9c6af746bca83c9672c4bdb5d858a` (base `main` `08ff63aa`; "
       "merge-forwarded from `1faa91b0`).\n\n"
       "- `python -m unittest tests.test_commission_identity tests.test_freebuff_navigation` — "
       "**204 tests (2 identity + 202 navigation), OK at `180ea0c1`** — re-run at this head, not carried over.\n"
       "- CircleCI on `180ea0c1`: **17/17 success**, read individually per context by me, zero non-success.\n"
       "- Delta: 3 files, +48/-1.")
b = b.replace(old, new)
p = Path("tmp/pr967-body.md"); p.write_text(b, encoding="utf-8")
subprocess.run(["gh","pr","edit","967","--body-file",str(p)], check=True)
print("967 refreshed")
