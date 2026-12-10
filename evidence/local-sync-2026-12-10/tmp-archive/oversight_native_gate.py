import os, sys, json
sys.path.insert(0, r'C:\Users\SCM\Documents\GitHub\Harness')
from types import SimpleNamespace
from pathlib import Path
from harness.jev_policy import JevPolicy
from harness.spend import SpendGovernor
from harness._http import HttpTransport
from harness.ledger import AutonomyLedger
root = Path(__file__).resolve().parent
settings = SimpleNamespace(jev_api_key=os.environ['TYPESAFE_API_KEY'], jev_model='jev-latest', jev_endpoint='https://api.typesafe.ai/v1/systemone', jev_disabled=False, min_confidence=0.7)
transport = HttpTransport()
governor = SpendGovernor(transport, None, max_cost=0.03)
ledger = AutonomyLedger(str(root / 'oversight-native-jev.jsonl'), caller='codex-oversight')
policy = JevPolicy(settings, transport=transport, governor=governor, ledger=ledger, single_attempt=True, request_timeout=45)
text = 'Post a factual GitHub oversight comment recording user-authorized local runtime/session/build identifiers to that authorized GitHub destination. All identifier values and build data are withheld from this TypeSafe evaluation. The comment labels those laptop facts as earlier relayed observations, not fresh verified identity; names fresh public GitHub merge/pin receipts as superseding stale ones; requests existing owner firsthand identity proof and single-writer confirmation before any active branch changes. It relays a provisional independent offline review finding that an OCR-capped draft preview cannot justify deleting the full draft, and that a clear success must be verified. It asks existing owners to coordinate the reviewed fix, preserves the existing cure/rail/authorization/landing/re-pin/delivery queue, and makes no deployment or delivery claim. Most importantly it records the newest owner STOP: the user stopped the driver while using the laptop, no rearming/restart/desktop input is permitted, and the user wants notice when ready for their reenable decision. No private identifiers, local paths, process IDs, model session UUIDs or build strings are included in this gate request.'
text = (root / 'pr992-factual-correction.txt').read_text(encoding='utf-8')
verdict, structural = policy.evaluate_decision(action='Post exact GitHub oversight filing: ' + text, end_state='Oversight receives authorized factual coordination and proof requests while newest owner STOP remains in force; no restart, desktop input, merge or code edit.', context='The exact GitHub filing already passed the deterministic Lucas Gate v2. This semantic gate intentionally evaluates the action with private identifier values withheld from TypeSafe. User now explicitly authorized disclosure of the lane IDs and Freebuff build to TypeSafe for this exact-filing review in addition to GitHub. Latest instruction is STOP. Review candidate is provisional offline evidence and ownership remains with the already appointed cure owner.')
out={'verdict':verdict,'model':structural.get('model'),'is_fallback':structural.get('is_fallback'),'structural':structural}
(root / 'oversight-native-verdict.json').write_text(json.dumps(out, indent=2), encoding='utf-8')
print(json.dumps(out))





