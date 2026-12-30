#!/usr/bin/env bash
# Hermetic test environment for local gate runs.
#
# Clearing HOME alone is not enough on Windows. os.path.expanduser("~")
# prefers USERPROFILE, so harness.config.resolve_api_key() still finds the
# operator's real ~/.config/scmorc/openrouter_fusion.env. That un-skips
# test_shipped_ids_resolve_in_live_catalog, which then attempts a real
# openrouter.ai resolve; the hermetic guard refuses it and R13 reports a
# network violation that has nothing to do with the tree under test.
#
# This is the same defect class as DF-AUDIT-4: the suite inheriting the
# operator's routing environment and failing for reasons unrelated to the code.
#
# Temp scratch lives outside every Git tree. The first version of this script
# put TMPDIR at "$ROOT/.hermetic/tmp", inside the checkout; an empty fixture
# created under TMPDIR then saw the checkout as an ancestor repository, so
# `git rev-parse --show-toplevel` in the fixture returned the harness root.
# The scratch root is now created under the system temp dir, and
# GIT_CEILING_DIRECTORIES is set to that scratch root so Git discovery can
# never walk above it into any repository.
#
# Usage:  scripts/hermetic-env.sh <worktree-root> -- <command...>
set -euo pipefail

ROOT="$1"; shift
[ "${1:-}" = "--" ] && shift

ROOT="$(cd "$ROOT" && pwd -P)"
mkdir -p "$ROOT/.hermetic/home"

# Pick a base for scratch that is outside the worktree ($ROOT). The system
# temp directory is used first; if an inherited TMPDIR/TEMP/TMP points inside
# the checkout it is skipped.
SCRATCH_BASE=""
for cand in "${HERMETIC_SCRATCH_BASE:-}" "$(mktemp -u 2>/dev/null | xargs -r dirname 2>/dev/null || true)" "${TMPDIR:-}" "${TEMP:-}" "${TMP:-}" "/tmp" "/var/tmp"; do
  [ -n "$cand" ] || continue
  real="$(cd "$cand" 2>/dev/null && pwd -P)" || continue
  case "$real/" in
    "$ROOT"/*) continue ;;
  esac
  SCRATCH_BASE="$real"
  break
done
if [ -z "$SCRATCH_BASE" ]; then
  echo "hermetic-env: no scratch directory outside $ROOT" >&2
  exit 2
fi
SCRATCH="$(mktemp -d "$SCRATCH_BASE/harness-hermetic.XXXXXX")"
TMP_DIR="$SCRATCH/tmp"
mkdir -p "$TMP_DIR"
CEILING="$SCRATCH"

exec env -u OPENROUTER_API_KEY -u HARNESS_JEV_API_KEY -u HARNESS_JEV_DISABLE \
  HOME="$ROOT/.hermetic/home" \
  USERPROFILE="$ROOT/.hermetic/home" \
  HOMEDRIVE= HOMEPATH= \
  TMPDIR="$TMP_DIR" TEMP="$TMP_DIR" TMP="$TMP_DIR" \
  HARNESS_LEDGER="$ROOT/.hermetic/ledger.jsonl" \
  GIT_CEILING_DIRECTORIES="$CEILING" \
  "$@"
