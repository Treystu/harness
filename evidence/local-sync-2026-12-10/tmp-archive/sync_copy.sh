#!/usr/bin/env bash
# Copy small unique uncommitted files from merged worktrees into the evidence branch.
set -u
cd /c/Users/SCM/Documents/GitHub/Harness || exit 1
DEST=evidence/local-sync-2026-12-10
mkdir -p "$DEST"

copy() {
  root="$1"; rel="$2"; label="$3"
  src="$root/$rel"
  if [ ! -e "$src" ]; then echo "MISSING $src"; return; fi
  sz=$(du -k "$src" 2>/dev/null | cut -f1)
  if [ "${sz:-0}" -gt 5120 ]; then echo "SKIP-BIG ${sz}K $src"; return; fi
  mkdir -p "$DEST/$label"
  ( cd "$root" && cp -r --parents "$rel" "/c/Users/SCM/Documents/GitHub/Harness/$DEST/$label/" ) \
    && echo "COPIED ${sz}K $label/$rel" || echo "FAILED $src"
}

B=/c/Users/SCM/.harness/worktrees/bisect
copy "$B" scripts/windows_freebuff_watch.py bisect
copy "$B" scripts/windows_freebuff_dispatch.py bisect
copy "$B" tests/test_freebuff_watch.py bisect
copy "$B" tests/test_freebuff_navigation.py bisect

D=/c/Users/SCM/.harness/worktrees/driver-948d5247
copy "$D" scripts/windows_freebuff_watch.py driver-948d5247
copy "$D" scripts/windows_freebuff_runner.py driver-948d5247

T=/c/Users/SCM/Documents/GitHub/Harness-t3-track-a-scratch
copy "$T" run_cells.py t3-track-a-scratch
copy "$T" cell_results.json t3-track-a-scratch

S=/c/Users/SCM/Documents/GitHub/Harness-wt-6e7ae205
copy "$S" synthetic-run wt-6e7ae205

C=/c/Users/SCM/Harness-install/checkout-076d65d4
copy "$C" artifacts/battery checkout-076d65d4

R=/c/Users/SCM/.harness/worktrees/registry-landing
copy "$R" audits/self registry-landing

P=/c/Users/SCM/.harness/worktrees/paused-guard
copy "$P" audits/self paused-guard

for pair in "composer-surface:/c/Users/SCM/.harness/worktrees/composer-surface" \
            "mainbase:/c/Users/SCM/.harness/worktrees/mainbase" \
            "laptop-vision:/c/Users/SCM/Documents/GitHub/Harness-laptop-vision-20261122"; do
  label="${pair%%:*}"; root="${pair#*:}"
  copy "$root" _ruling336.txt "$label"
  copy "$root" .full476.log "$label"
  copy "$root" .full476b.log "$label"
done
copy /c/Users/SCM/Documents/GitHub/Harness-laptop-vision-20261122 tmpl1g4m4fw.py laptop-vision
copy /c/Users/SCM/Documents/GitHub/Harness-laptop-vision-20261122 evidence-path/driver.jsonl laptop-vision
copy /c/Users/SCM/Documents/GitHub/Harness-laptop-vision-20261122 evidence-path/driver.jsonl.lock laptop-vision

echo "=== TOTAL ==="
du -sh "$DEST"
find "$DEST" -type f | wc -l
