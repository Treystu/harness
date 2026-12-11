#!/bin/sh
# E4/E1: the lane's sleep is capped and recorded, never silent.
#
# Installed as ~/bin/sleep, which precedes /usr/bin on this host's PATH
# (measured 2026-11-29: a shim at the head of PATH intercepted both `sleep 1`
# and `sleep 45` from a fresh shell, and capped the 45; /c/Users/SCM/bin is the
# third PATH entry and is writable). The shim is a pass-through unless
# HARNESS_LANE_SLEEP_GUARD is set, so the owner's own shells keep stock
# behaviour and nothing outside a lane can be surprised by it.
#
# Why this exists: the no-sleep RCA (#295 c.7251869349) found in-turn waiting was
# a rational adaptation, and that a wait over 30 s in a turn must fail by name
# rather than pass silently. E4 asked for the interception surface to be
# verified before it was built; E1's detector reads the marker below.
set -u

REAL="${HARNESS_REAL_SLEEP:-}"
if [ -z "$REAL" ]; then
    for candidate in /usr/bin/sleep /bin/sleep; do
        if [ -x "$candidate" ]; then REAL="$candidate"; break; fi
    done
fi
if [ -z "$REAL" ]; then
    # Never fall back to `sleep` by name: this shim IS that name, and the call
    # would recurse. A missing real sleep fails loudly instead.
    echo "sleep-guard: no real sleep found (/usr/bin/sleep, /bin/sleep)" >&2
    exit 127
fi

MARKER="${HARNESS_SLEEP_VIOLATIONS:-${LOCALAPPDATA:-/tmp}/harness-freebuff-runner/sleep-violations.jsonl}"
CAP="${HARNESS_SLEEP_CAP:-30}"

if [ "${HARNESS_LANE_SLEEP_GUARD:-}" != "1" ]; then
    exec "$REAL" "$@"
fi

duration="${1:-}"
case "$duration" in
    ''|*[!0-9]*)
        # Fractions, suffixes (`1m`) and bare calls pass through, recorded so the
        # parser's blind spot is visible instead of silent.
        printf '{"at":"%s","requested":"%s","capped":false,"form":"unparsed"}\n' \
            "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >> "$MARKER" 2>/dev/null
        exec "$REAL" "$@"
        ;;
esac

if [ "$duration" -gt "$CAP" ]; then
    printf '{"at":"%s","requested":%s,"capped":%s,"form":"seconds"}\n' \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$duration" "$CAP" >> "$MARKER" 2>/dev/null
    shift
    exec "$REAL" "$CAP" "$@"
fi

exec "$REAL" "$@"
