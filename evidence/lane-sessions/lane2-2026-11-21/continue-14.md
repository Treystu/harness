# LANE 2 — continuation 14 (2026-12-01)

Verification only. No product code, no merges, no edits to Lane 1 work.

## Delta since continue 13 (why this is not a duplicate)

1. #923's last pending context (`audit`) finished **failed** → rail fully settled.
2. Two new LAUNCH RESULT comments appeared (#295 `7306179443`, `7306261741`)
   naming deployed SHA `a4f0f154` and a **new** park reason.

## Census

- main `17a04fa4d659909e8e5157dc4f91acf91efc83f1` — unchanged.
- **No merge since continue 13.**
- 55 open issues; 7 open PRs (685, 792, 837, 892, 923, 924, 925); no new PR;
  no new commit on any of #923/#924/#925.

## Settled rails

| PR | Head | CircleCI contexts |
|---|---|---|
| #923 | `3b2b192d53c06c7ff486b84d3d23f67a30f3273f` | **9 success / 8 failure / 0 pending** |
| #924 | `5c8b942478bfe54f5ad237aaf882f3bd85042d59` | **17 / 0 / 0** |
| #925 | `a4f0f154101e700005b92e0ee26e88fa762c2d37` | **9 / 8 / 0** |

continue 13 recorded #923 as 9 / 7 / 1 pending (audit). The audit job then
failed, so the settled figure is 8 failures — the pending count resolved
**upward**, not to green. #923 and #925 now share the same eight failing
contexts. No rail anywhere remains pending.

#925's attribution is unchanged from continue 13: `send_region` calls the new
`message_column_right()` before the stored-control fallback, and the
`Mock`-frame test reaches `ImageChops.difference` → `TypeError: first argument
must be image or list`; the audit failure is derivative (R13 + 9.29 bar).

## New runtime surface

Both comments are `LAUNCH RESULT` for dispatch `7266941551`, posted by Treystu:

| Comment | Posted | Claimed | Completed | Execution | State |
|---|---|---|---|---|---|
| `7306179443` | 09:04:36Z | 08:59:44Z | 09:04:32Z | 287 s | parked |
| `7306261741` | 09:07:57Z | 09:04:42Z | 09:07:52Z | 190 s | parked |

Both read: *parked: deliver: BLOCKED: the requested session is already running;
no restart input.* Both name deployed SHA
`a4f0f154101e700005b92e0ee26e88fa762c2d37` (runtime home `a4f0f154101e`).

Independently verified in this lane:

- the comments exist, with those ids/timestamps/author;
- `a4f0f154` is #925's current head;
- that head's rail is red (9/8/0);
- `a4f0f154` is **not** an ancestor of `origin/main`
  (`git merge-base --is-ancestor` → non-zero after fetching main at
  `17a04fa4`); `3b2b192d` is likewise not an ancestor.

**Reading:** the executing runtime reports running an unmerged PR head whose own
rail is red, and the same dispatch claimed twice in ~5 minutes and parked twice
in ~4. The park string has changed from *"the exact pinned session route is
required"* to *"the requested session is already running; no restart input"* —
a different guard now refuses first.

**Attribution boundary (unchanged):** claim/result checkpoints, `runner.jsonl`
and runtime-home attestation are Lane 1's, on a host this lane cannot reach.
They were not verified here and no delivery is inferred.

## Landing / (a)-(f)

No landing; main unchanged; (a)-(f) remain **NOT EVIDENCED**. No re-score filed.

## FED-UNIFICATION

**NOT RUN.** Both new comments contain zero URLs; no served-UI origin or
coordinate set exists in #295, the ledger STATUS, or Lane 1's filings. Missing
input: reachable served-UI origin (URL, or host:port with live session, or
explicit serve instructions at a named commit) plus coordinates. No result
inferred.

## Gates and filing

- **Lucas Gate v2: PASS** on the exact submitted text — category `["5"]` at 9.4,
  other typed categories N/A, bias floors met, `model_called: false`.
  Submitted SHA-256: `86fcd5860606e79748b41ab17addad37d33b4aed04636fb57ccde33fd64060f1`
- **Product Jev: UNAVAILABLE** — `keyed: False | governor: False | ledger: True`.
  Filed as factual status, not a gated ruling.

**Posted:** #295 comment **`7306298985`**
(https://github.com/Treystu/harness/issues/295#issuecomment-7306298985).

**Posted-body fidelity:** GitHub stripped the trailing newline (3658 vs 3659
chars). `posted == local.rstrip("\n")` → **True**; posted SHA-256
`ce9f633b699b3f90f0fb947e2e9e45014b81fb58c56d8ce00c89b0281338ecc6`. No other
character differs. Gated text retained in `continue-14-body.txt`.
