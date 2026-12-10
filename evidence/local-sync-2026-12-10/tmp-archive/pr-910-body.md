## STATUS 43 filing + the queue-until-free send

**Head SHA:** `23c365cd13d06d1d27e1466916b7ac1a44adfd0b`

### Filed
- `evidence/.../filings/295-status-43.md` (posted to #295 c.7274083605).

### Cured: the deliver phase could only wait, never queue
Measured 2026-11-30 09:33Z on `efca1b38`: the launch duty filed on #844 (c.7274250233) was claimed, waited 300 s, and refused `lane-in-turn` (`warm=1231`) because lane 1 was in one long turn; the duty re-armed and would repeat forever. The authorised queue-until-free channel (#295 c.7264792576) had only its wait half.

- `surface_preflight(accept_queue=True)`: a verified-empty composer inside the card's column, with the control painting the running state and the row byte-identical across two reads, is accepted as `surface-verified-queue` (every other running surface still waits or refuses).
- `queue_submit()`: submits the staged prompt with the Return key - never a click on the stop disc, which would end the turn - and accepts only when the composer reads empty again with the turn still running. A refused submit clears the draft and files `queue-refused` by name.
- `deliver_when_free(queue_when_busy=True)` wired through the deliver phase only (`--queue-when-busy`, `-QueueWhenBusy` in the phase helper).

### Verification
- `python -W error::ResourceWarning -m unittest tests.test_surface_preflight tests.test_freebuff_restart_reliability tests.test_launch_duty_grammar tests.test_freebuff_watch`: **299 tests OK** (3 new pinned tests for the queue surface, the accepted submit and the cleared refusal).
- Ruff clean.
