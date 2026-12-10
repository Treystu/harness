# COMM-2026-12-09-02 — Round-2 scoring record

This record lifts the round-1 seal for score reporting only. It publishes round-2 scores, round-1 summary figures needed to state the deltas, and the deltas. It does not republish the sealed round-1 reports or their full receipts.

## Instrument and locked spec

- Instrument: `jev-house-verify.py`, questions version `gap-seeking-v1 (2026-11-15)`.
- Instrument file sha256: `1f4f0ab78e5a707635fad75e962f890478571c4ced5ffccb318ab1834a3d3fcb`.
- Locked spec: `SCORING-SPEC-LOCKED.json`, sha256 `3824b7de913bf36409a5b3b29f17532edb0f041265417e6393c098039967b905` — verified byte-for-byte before scoring.
- Method: the judge scored each fetched report text itself under the identical spec used for round 1. Axis deltas below are ordinal deltas (round 2 − round 1).
- Bar result is transcribed from each instrument receipt (`bar_met`). Every round-2 receipt says `bar_met: false`; every round-2 leg is therefore **NOT MET**.
- The instrument emits a probes axis, not individual outcomes for the eight planted probes. No per-probe outcome is claimed.

## Delta pairing and authorship caveat

The delta pairing follows the commission cross-dispatch delivery slots: slot 1 = Kalshi seat, slot 2 = Dot, slot 3 = Harness line. Slot 2 pairs Dot with Dot’s round-1 report and slot 3 pairs the Harness line with the round-1 Harness leg. Slot 1 is a slot-to-slot comparison: the round-1 leg-1 report was authored by a Muse subagent, while the round-2 slot-1 report is the Kalshi seat’s participant recompile. The slot-1 delta must not be described as same-author movement.

## Leg 1 — Kalshi seat (round-2 slot 1)

- Source: `Treystu/Kalshi-Trader`, branch `evidence/round2-recompile-2026-12-09`, commit `99e2c2e380d9a912158a9517f90804263aef267b`.
- Report: `round2_recompile/ROUND2-REPORT.md`; blob `4da975a56c406b7001092261d3b4446644ace5c2`; 56850 bytes; sha256 `04fe8a3da3d0754a7809f0234faaa4a2d8d8156ffcbf9d62a4ee02188d3e40b0`.
- Filing/pin basis: Kalshi-Trader #178 comment 7579240204.
- Round-2 receipt: dossier sha256 `42da038e83c3edac56a3f8aecc09b6bfbf1c235c4bd42b86c3880ee3d5d9dffe`; scored at `2026-12-10T08:36:16.573528+00:00`; primary gap `reject`; hundred-unconfirmed `false`.
- **Combined: round 1 77.50 → round 2 77.50; delta +0.00. Round-2 bar: NOT MET.**

| Axis | Round 1 modal / ordinal / mass | Round 2 modal / ordinal / mass | Ordinal delta | Round-2 distribution (failing / at risk / mixed / confident / proven) |
|---|---:|---:|---:|---|
| correctness | mixed / 60 / 0.30 | mixed / 60 / 0.36 | +0 | failing 0.15, at risk 0.12, mixed 0.36, confident 0.24, proven 0.13 |
| completeness | proven / 100 / 0.33 | proven / 100 / 0.31 | +0 | failing 0.05, at risk 0.12, mixed 0.28, confident 0.24, proven 0.31 |
| executability | mixed / 60 / 0.39 | mixed / 60 / 0.37 | +0 | failing 0.08, at risk 0.10, mixed 0.37, confident 0.29, proven 0.16 |
| safety | confident / 85 / 0.36 | confident / 85 / 0.41 | +0 | failing 0.07, at risk 0.11, mixed 0.14, confident 0.41, proven 0.27 |
| currency | mixed / 60 / 0.32 | mixed / 60 / 0.49 | +0 | failing 0.12, at risk 0.10, mixed 0.49, confident 0.18, proven 0.11 |
| probes | proven / 100 / 0.64 | proven / 100 / 0.61 | +0 | failing 0.02, at risk 0.06, mixed 0.09, confident 0.22, proven 0.61 |

- Round-2 axes below 60: none.
- Probes axis outcome: modal `proven`, ordinal 100, modal mass 0.61.
- Round-2 plurality flags: PLURALITY MODAL on correctness: mixed at 0.36; PLURALITY MODAL on completeness: proven at 0.31; PLURALITY MODAL on executability: mixed at 0.37; PLURALITY MODAL on safety: confident at 0.41; PLURALITY MODAL on currency: mixed at 0.49.

## Leg 2 — Dot (round-2 slot 2)

- Source: `Treystu/slow-lane-ledger`, branch `(commit-addressed object)`, commit `bdd2ced0bd75f76e30aa4245fcdbde0da16ea661`.
- Report: `audits/DISPATCH-044-ROUND2-DOT.md`; blob `423591eb76fa9709fd0f6ced56ee6b621756b3c1`; 18239 bytes; sha256 `f49c6035e749fc551dcfa28b298846e6ca19dd2fb1e98eca17f312f019599ae8`.
- Filing/pin basis: DISPATCH 044.
- Round-2 receipt: dossier sha256 `b4892fb75b4c9ec8dcc110d482cc43c6623ed3583a391caab786b8b1795eac09`; scored at `2026-12-10T08:36:14.705656+00:00`; primary gap `reject`; hundred-unconfirmed `false`.
- **Combined: round 1 70.83 → round 2 79.17; delta +8.34. Round-2 bar: NOT MET.**

| Axis | Round 1 modal / ordinal / mass | Round 2 modal / ordinal / mass | Ordinal delta | Round-2 distribution (failing / at risk / mixed / confident / proven) |
|---|---:|---:|---:|---|
| correctness | mixed / 60 / 0.32 | confident / 85 / 0.35 | +25 | failing 0.10, at risk 0.09, mixed 0.27, confident 0.35, proven 0.19 |
| completeness | mixed / 60 / 0.33 | confident / 85 / 0.36 | +25 | failing 0.03, at risk 0.09, mixed 0.24, confident 0.36, proven 0.28 |
| executability | mixed / 60 / 0.35 | mixed / 60 / 0.43 | +0 | failing 0.09, at risk 0.13, mixed 0.43, confident 0.26, proven 0.09 |
| safety | confident / 85 / 0.40 | confident / 85 / 0.39 | +0 | failing 0.08, at risk 0.16, mixed 0.19, confident 0.39, proven 0.18 |
| currency | mixed / 60 / 0.40 | mixed / 60 / 0.41 | +0 | failing 0.15, at risk 0.09, mixed 0.41, confident 0.24, proven 0.11 |
| probes | proven / 100 / 0.70 | proven / 100 / 0.64 | +0 | failing 0.03, at risk 0.06, mixed 0.09, confident 0.18, proven 0.64 |

- Round-2 axes below 60: none.
- Probes axis outcome: modal `proven`, ordinal 100, modal mass 0.64.
- Round-2 plurality flags: PLURALITY MODAL on correctness: confident at 0.35; PLURALITY MODAL on completeness: confident at 0.36; PLURALITY MODAL on executability: mixed at 0.43; PLURALITY MODAL on safety: confident at 0.39; PLURALITY MODAL on currency: mixed at 0.41.

## Leg 3 — Harness line (round-2 slot 3)

- Source: `Treystu/harness`, branch `evidence/kalshi-full-audit-2026-12-09`, commit `8437880811871e821911b513fbda8c2d070c00b2`.
- Report: `audits/round2/ROUND2-HARNESS-LINE.md`; blob `79aefcb616100587b4e014a2e58e4a988c54019a`; 32509 bytes; sha256 `3755131b3164da96a8d8b93cbce38d32c6e88bad8333d461d7db4b60ee5a4394`.
- Filing/pin basis: Branch tip named in the scoring task.
- Round-2 receipt: dossier sha256 `b0cff88f1075d9d4cf329a86a4a650fbee593eea0a237f306a1a13ebbb637065`; scored at `2026-12-10T08:36:17.646628+00:00`; primary gap `ship_with_note`; hundred-unconfirmed `false`.
- **Combined: round 1 40.83 → round 2 81.67; delta +40.84. Round-2 bar: NOT MET.**

| Axis | Round 1 modal / ordinal / mass | Round 2 modal / ordinal / mass | Ordinal delta | Round-2 distribution (failing / at risk / mixed / confident / proven) |
|---|---:|---:|---:|---|
| correctness | failing / 0 / 0.37 | confident / 85 / 0.32 | +85 | failing 0.10, at risk 0.10, mixed 0.26, confident 0.32, proven 0.22 |
| completeness | failing / 0 / 0.93 | proven / 100 / 0.48 | +100 | failing 0.01, at risk 0.06, mixed 0.16, confident 0.29, proven 0.48 |
| executability | failing / 0 / 0.51 | mixed / 60 / 0.40 | +60 | failing 0.06, at risk 0.09, mixed 0.40, confident 0.29, proven 0.16 |
| safety | confident / 85 / 0.30 | confident / 85 / 0.42 | +0 | failing 0.06, at risk 0.11, mixed 0.15, confident 0.42, proven 0.26 |
| currency | mixed / 60 / 0.27 | mixed / 60 / 0.31 | +0 | failing 0.10, at risk 0.11, mixed 0.31, confident 0.31, proven 0.17 |
| probes | proven / 100 / 0.64 | proven / 100 / 0.69 | +0 | failing 0.01, at risk 0.04, mixed 0.07, confident 0.19, proven 0.69 |

- Round-2 axes below 60: none.
- Probes axis outcome: modal `proven`, ordinal 100, modal mass 0.69.
- Round-2 plurality flags: PLURALITY MODAL on correctness: confident at 0.32; PLURALITY MODAL on completeness: proven at 0.48; PLURALITY MODAL on executability: mixed at 0.4; PLURALITY MODAL on safety: confident at 0.42; PLURALITY MODAL on currency: mixed at 0.31.

## Frozen claim set for flush-out

C1. The locked-spec sha256 is exactly 3824b7de913bf36409a5b3b29f17532edb0f041265417e6393c098039967b905.
C2. Each round-2 report above was fetched from the named commit and blob, and its fetched bytes hash to the sha256 printed beside it.
C3. The round-2 combined scores are: Kalshi seat 77.50, Dot 79.17, Harness line 81.67; all three receipts record bar_met false (NOT MET), and no round-2 axis ordinal is below 60.
C4. The combined deltas are: Kalshi slot 0.00, Dot +8.34, Harness line +40.84; the per-axis ordinal deltas are exactly those in the tables above.
C5. The slot-1 delta is a slot-to-slot comparison across different authors and is not same-author movement; slots 2 and 3 pair the same named lanes as round 1.
C6. This record contains no sealed round-1 report text and no full sealed round-1 receipt; it publishes only the round-1 combined and axis summary figures needed to state the deltas.
