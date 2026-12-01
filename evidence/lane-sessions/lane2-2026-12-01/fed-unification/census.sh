#!/usr/bin/env bash
# Lane 2 FED-UNIFICATION served-UI census: observed HTTP behaviour only.
set -uo pipefail
BASE="http://127.0.0.1:8765"
TOKEN="$(cat /tmp/fedgit-cfg/desktop_token)"
OUT=/tmp/census/observations.tsv
: > "$OUT"
probe() { # group path
  local group="$1" path="$2"
  local body=/tmp/census/body.tmp
  local meta
  meta=$(curl -sS -o "$body" -D /tmp/census/hdr.tmp \
      -w '%{http_code}\t%{content_type}\t%{size_download}\t%{time_total}' \
      -H "X-Harness-Auth: $TOKEN" "$BASE$path")
  local commit ctype sig
  commit=$(grep -i '^X-Harness-Commit:' /tmp/census/hdr.tmp | tr -d '\r' | awk '{print $2}')
  sig=$(python3 - "$body" "$3" <<'PY'
import json, sys, pathlib, re
p = pathlib.Path(sys.argv[1]); kind = sys.argv[2]
raw = p.read_bytes()
try:
    txt = raw.decode('utf-8')
except Exception:
    print('binary %d bytes' % len(raw)); raise SystemExit
if kind == 'json' or txt.lstrip().startswith(('{','[')):
    try:
        d = json.loads(txt)
        if isinstance(d, dict):
            keys = sorted(d.keys())
            print('json keys=' + ','.join(keys[:8]) + ('…' if len(keys) > 8 else ''))
        else:
            print('json list len=%d' % len(d))
    except Exception:
        print('unparseable json, %d bytes' % len(raw))
else:
    title = re.search(r'<title>(.*?)</title>', txt, re.S)
    print('html title=%r bytes=%d' % (title.group(1).strip() if title else None, len(raw)))
PY
)
  printf '%s\t%s\t%s\t%s\n' "$group" "$path" "$meta" "$commit | $sig" >> "$OUT"
}
# GUI
probe gui / index html
probe gui /app.js script text
probe gui /app.css css css
probe gui /panes.js script text
probe gui /panes.css css css
# STUDIO (static site + snapshot)
probe studio / index html
probe studio /site/ index html
probe studio /site/index.html index html
probe studio /api/snapshot json json
probe studio /api/site/demo-snapshot json json
# STATUS / CLI-visible API
probe status /api/status json json
probe status /api/capabilities json json
probe status /api/settings json json
probe status /api/diagnostics json json
probe status /api/trust json json
# DRIVER
probe driver /api/driver/health json json
probe driver /api/driver/vocabulary json json
probe driver /api/driver/schemas json json
probe driver /api/driver/watch/status json json
# LEDGER / SPEND
probe ledger /api/ledger/verify json json
probe ledger /api/ledger/tail json json
probe ledger /api/spend json json
probe ledger /api/economics json json
# RUNS / MISSIONS / EVENTS
probe runs /api/missions json json
probe runs /api/runs json json
probe runs /api/events json json
# MODELS
probe models /api/models json json
probe models /api/rankings json json
probe models /api/jev-calibration json json
# DOCS CARDS (workspace-scoped)
probe docs "/api/cards?repo_root=/tmp/fed-git" json json
# MCP probes (expected absent as HTTP surfaces)
probe mcp /api/mcp json json
probe mcp /api/mcp/tools json json
# 404 control
probe control /no-such-route json json
