# PORT MAP — HARNESS (PUBLIC)

**Read `docs/LANE_CONTEXT.md` first.** Every lane starts there before this file.

This is the public copy. It lists only the ports that are part of the Harness
product. The full map of the owner machine, with host paths, every other
service and the process detail, is in the private `Kalshi-Trader` repo at
`docs/PORT_MAP_PRIVATE.md`.

Do not add a host path, a user name, a process id or a machine name to this
file. Those belong in the private copy only.

**Rule: one number, one owner. A new listener needs a row here and in the
private map before it starts.**

## The three Harness ports

| Port | Role | Set by | Bind | Notes |
|---|---|---|---|---|
| 8765 tcp | Harness GUI | `harness/config.py:39` `DEFAULT_UI_PORT = 8765` | 127.0.0.1 | The saved and live number. Override with `--port` or `HARNESS_UI_PORT`. |
| 8769 tcp | Media service | `harness/media_client.py:49` `DEFAULT_BASE` | 127.0.0.1 | A separate program. Override with `MEDIA_BASE_URL`, `media.json` or args. |
| 8791 tcp | Harness driver / perception | `driver_core/config.py:55`, `:57` `DEFAULT_PORT = 8791`; started at `harness/server.py:1046-1049` | 127.0.0.1 | Runs inside the Harness GUI process. |

The Harness MCP surface is stdio only. The Harness CLI runs and exits. Neither
binds a port.

## Why the numbers are what they are

- The GUI is 8765. The code default and the saved URL agree.
- Media is 8769, not 8765. Media and the GUI once shared a number; they do not
  any more. 8766 is retired, 8768 is the documented example for a second UI
  instance, and 8767 stays free.
- The driver is 8791, inside the same process as the GUI.

The media adapter refuses to talk to a Harness UI that answers at the media
address (`MediaEndpointMismatch`).

## Where the rest of the map is

The private repo holds the full table: the trader and its two GUIs, the shadow
status surface, the syslog receiver and the firewall log UI. This public copy
does not name them. Ask the owner for access to the private repo if you need the
full map.

## Filing note

The first version of this file was a full workstation map. It carried host paths
and a user name into this public repo. On 2026-12-11 the full file was removed
from the branch by commit, and this redacted copy replaced it. The full map is
private only.
