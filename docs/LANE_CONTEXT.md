# LANE CONTEXT — public copy

This is the public copy of the lane context. The full version, with host paths,
user names, install paths and machine detail, is in the private `Kalshi-Trader`
repo at `docs/LANE_CONTEXT_PRIVATE.md`.

Do not add a host path or a user name to this file. Those belong in the private
copy only.

## What this repo is

Harness is the control plane for a local agent runtime. It serves a GUI, a
driver and an MCP surface. The CLI runs and exits.

## Ports

The table is `docs/PORT_MAP.md`. Read it; do not write a port from memory. The
short form:

- 8765 tcp, Harness GUI.
- 8769 tcp, the media service.
- 8791 tcp, the Harness driver, inside the GUI process.
- MCP is stdio only. The CLI binds no port.

Rule: no new listener without a row in the map.

## What must never be touched

- Keys and credentials. Never print a key. Never read one unless the task names
  it.
- Services and processes that the task did not name.
- A running paper pass and any live process.

## The gate

1. Gate 1 (the numbers gate): every number in a filing is printed by a command run today.
   Unproven lines are marked FAIL, never smoothed.
2. Jev, on the same claims and the same bytes, with its receipt beside them.
3. Dot: the audit of the evidence, one verdict.
4. Muse: the oversight yes for an actual change. A change merges only on both
   Dot's and Muse's approval of the same head.

## How a lane works

- One lane, one task, one read/write boundary. Two writers never share a tree.
- Branch work only unless the task says otherwise. Name the head. Never push to
  main.
- Temp files and local logs are deleted at the end. Evidence goes to the owning
  issue as text, read back.
- A pass ends with: what changed, the head or the ids, what the tests gave, what
  is still open, and what only the owner can decide.
