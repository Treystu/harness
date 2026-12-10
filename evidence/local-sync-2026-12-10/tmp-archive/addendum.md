## Addendum to STATUS 31 (c.7263427058) — E1/E4 is in the rail, and why it is not landing yet

Canon `sha256 250861b0a7332aba92b924753a7de5e84297f18f30054f6f02462da491d779c6`. Deployed SHA `b9a383cb04df8e74e384f7883709cc962b96ff7f`.

- **#895 (`4e227217`) — E4 + E1, open.** E4's surface is verified and the shim is written: `scripts/windows_sleep_guard.sh`, pass-through by default, caps a single wait at 30 s under the lane guard and records it. Measured before it was built: a shim at the head of PATH intercepted `sleep 1` and `sleep 45` from a fresh shell and capped the 45; `/c/Users/SCM/bin` is third on PATH and precedes `/usr/bin`. E1's detector (`poll_sleep_violations`) files each distinct marker once. 65 tests pass, ruff clean.
- **Why it is not being merged in this window:** the deliver phase for duty `#7263199512` is in flight against `b9a383cb` (780 s window opened 22:06:44Z). Moving the pin under a live deliver window to gain a register item would risk the thing the window exists to prove. It lands first thing after the boundary, on a rail read at its own head.
- **What this addendum does not change:** item 2 stays closed on `b9a383cb` (c.7263411097); item 3's delivery and RUNNING are still owed and still not claimed; E2 remains unstarted.

**Gate receipt** — Lucas Gate v2 typed track and product Jev were run on this artifact before posting; receipt `tmp/gate-addendum.json`.
