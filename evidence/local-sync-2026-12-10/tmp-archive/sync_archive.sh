#!/usr/bin/env bash
# Archive regular text files from Harness/tmp into the evidence branch, skipping regenerable trees.
set -u
cd /c/Users/SCM/Documents/GitHub/Harness || exit 1
DEST=evidence/local-sync-2026-12-10/tmp-archive
mkdir -p "$DEST"
n=0
find tmp -type f \
  -not -path 'tmp/pr981-fad8f03/*' \
  -not -path 'tmp/pr213-installed/*' \
  -not -path 'tmp/candidate-pycache/*' \
  -not -path 'tmp/codex-hv5-pycache-aj/*' \
  -not -path 'tmp/codex-hv5-pycache-kz/*' \
  -not -path '*/__pycache__/*' \
  -not -path 'tmp/worktrees/*' \
  -not -path 'tmp/snap/*' \
  -not -path 'tmp/ui_preview/*' \
  -not -path 'tmp/clear-probe/*' \
  -not -path 'tmp/clear-leftover/*' \
  -not -path 'tmp/a14-rehearsal-*/*' \
  -size -2048k 2>/dev/null | while read -r f; do
    rel="${f#tmp/}"
    mkdir -p "$DEST/$(dirname "$rel")"
    cp "$f" "$DEST/$rel" 2>/dev/null && echo "$rel"
  done > /tmp/tmp_archive_list.txt
n=$(wc -l < /tmp/tmp_archive_list.txt)
echo "files copied: $n"
du -sh "$DEST"
