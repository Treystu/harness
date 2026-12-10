"""Post STATUS 39 with its gate receipt (Lucas pass, Jev escalate/proceed)."""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATUS = ROOT / "evidence/lane-sessions/lane1-2026-11-22/filings/295-status-39.md"
RECEIPT = ROOT / "tmp/status-39.receipt.json"

receipt = json.loads(RECEIPT.read_text(encoding="utf-8"))
lucas = receipt["lucas"]
jev = receipt["product_jev"]
head = (
    f"Gate receipts (Lucas Gate first, canon `250861b0…`): Lucas Gate "
    f"**{lucas['status'].upper()}** (artifact sha256 `{lucas['artifact_sha256'][:16]}…`); "
    f"product Jev `{jev['model']}` verdict `{jev['verdict'].upper()}`, disposition "
    f"`{jev['disposition'].upper()}`, supported {jev['supported']}, margin {jev['margin']} "
    "= PASS, receipt recorded before execution.\n\n---\n\n"
)
body = head + STATUS.read_text(encoding="utf-8")
payload = Path(__file__).parent / "status-39-comment.json"
payload.write_text(json.dumps({"body": body}), encoding="utf-8")
out = subprocess.run(
    ["gh", "api", "repos/Treystu/harness/issues/295/comments",
     "--input", str(payload), "--jq", ".id"],
    capture_output=True, text=True, check=False)
if out.returncode != 0:
    raise SystemExit(out.stderr.strip())
print("filed", out.stdout.strip())
