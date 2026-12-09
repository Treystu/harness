# PLAN 3 — Backup restore-read

Offline preparation. **No restore was run.** No backup was created, changed or
deleted. The two ledger bundles were read with read-only commands only:
`git bundle list-heads` and `git bundle verify` against the local repo. Those
read the bundle's index and its object graph; they do not restore it.

## What exists today

Search: `C:\Users\SCM` to depth 6, `.bundle` files; plus `.zip/.7z/.tar.gz`
under `C:\Users\SCM\Documents\GitHub` to depth 3. Read 10:34–10:38Z.

| # | Name | Path | Bytes | Date (UTC) | Holds | Verified now |
|---|---|---|---|---|---|---|
| A | `slow-lane-ledger-allrefs-20261203T174132Z.bundle` | `C:\Users\SCM\Documents\GitHub\ledger-bundles\` | 1,080,246,268 (1.006 GiB) | 2026-12-03T17:41:40Z | 9 refs: `main`, `laptop-vision-20261122`, `preservation/pre-git-ledger-20261114`, 3 remotes, HEAD | "The bundle records a complete history" (10:36Z). **Does not hold** `audit-true-main-03928bf` |
| B | `slow-lane-ledger-allrefs-20261128.bundle` | same folder | 285,893,525 (0.266 GiB) | 2026-11-28T00:31:34Z | 8 refs, including `refs/heads/audit-true-main-03928bf` → `03928bf7` | "complete history" (10:36Z). Holds that ref as a branch; the 12-03 bundle does not. Origin still serves it at the same sha (10:41Z), so this is a second copy, not the only one |
| C | `claude-projects.tar.gz` | `C:\Users\SCM\Documents\GitHub\process-watch-work\` | 185,857,684 (0.173 GiB) | 2026-12-05T04:12:22Z | 2,912 entries under `projects/` — Claude session JSONL | Lists and reads (10:38Z, `tar --force-local -tzf`). Not a repo backup |
| D | `unpushed-local-refs.bundle` | `C:\Users\SCM\Documents\GitHub\SCMessenger\tmp\scm-backup-20260921T215218Z\` | ~0.1 MB | 2026-09-21 | SCMessenger local refs | Out of scope for the fleet |

**There is no backup of the fleet.** No `.bundle` of `Treystu/harness` exists
anywhere in the profile. No copy of `evidence/live-observer` as a git object
exists on this machine — the branch is on GitHub only. No copy of the pinned
runtime tree (`C:\Users\SCM\Harness-install\22132f80\tree`) exists.

Windows backup is not a fallback: no File History configuration exists, and
`Documents` is not redirected to OneDrive (read 10:37Z). Nothing on this
machine is copied off it except what was pushed to GitHub.

So the honest answer to "which backups exist now": **two bundles of a
different repo, one archive of chat transcripts, and nothing of the fleet.**
A and B are the only things on this machine that could rebuild a repository
from cold. C rebuilds conversation history, not code. D is unrelated.

## Custody outside the failure domain

A file on the same disk as the thing it protects is a **copy**, not custody.
The two ledger bundles are on `C:\`, the same disk as the repos they describe;
a disk failure takes both. GitHub is not custody either: the build source, the
CI config and the evidence branch share one account and one provider, so an
account or provider failure loses the copy and the original together.

Custody means the bundle is held where **none** of these is shared with Adam:

| Shared thing | Not custody if shared | Custody requires |
|---|---|---|
| Disk | same volume or same physical disk | a different device, read back by its own listing |
| Power | same outlet, UPS or PDU | a different power path |
| Account | same GitHub account, same cloud tenant | a different holder or account |
| Network | same LAN or same provider | a path that survives the LAN |
| Control | the same person with the same keys | the owner holds the copy; the agent does not |

**The check is a read-back, not a claim.** Custody is proven by listing the
bundle from the custody location and comparing size and sha256 with the manifest.
A statement that a copy "was made" is not custody.

## Bundle contents and source manifest

Every bundle is written with a manifest beside it. The manifest is the thing a
restore-read compares against, and it is hashed itself:

```json
{
  "schema": "harness.backup.manifest/v1",
  "bundle": {"path": "...", "sha256": "...", "bytes": 0, "created_utc": "..."},
  "source": {"repo": "C:/Users/SCM/Documents/GitHub/Harness", "head": "...", "branch": "..."},
  "refs": [{"name": "refs/heads/main", "sha": "..."},
           {"name": "refs/heads/evidence/live-observer", "sha": "..."}],
  "object_count": 0,
  "tool": {"name": "git", "version": "...", "command": "git bundle create --all"},
  "verify": {"command": "git bundle verify", "result": "complete history", "read_utc": "..."},
  "runtime_tree": {"path": "...", "sha256": "..."},
  "custody": {"location": "...", "holder": "owner", "off_machine": true, "checked_utc": "..."},
  "restore_read": {"reader_path": "...", "restore_path": "...", "verdict": null}
}
```

The contents list is explicit: every ref with its tip, the object count, the
source repo head, the runtime tree hash, and the tool and version that made the
bundle. Without it, a restore can only be compared with the bundle itself, and a
bundle that lost a ref stays internally consistent.

## What a restore-read means, per candidate

"Restore-read" means: restore into a scratch path, then **read the content
back out** and compare it with a fact that did not come from the restore.

| # | A restore-read proves | It cannot prove |
|---|---|---|
| A | The 1.006 GiB bundle yields a repo whose 9 refs and tips match `list-heads`, whose objects pass `fsck`, and whose `main` tip reads the same bytes as the source repo | That it is current: the bundle's `main` is `8c4814ef`, the local repo is at `12837e16`. The bundle is behind |
| B | The same, plus: `audit-true-main-03928bf` at `03928bf7` still opens as a branch — locally it exists only as a remote-tracking ref | That the ref was ever merged or is wanted. It is a preservation ref |
| C | The 2,912-entry archive extracts, every file opens, and a sampled JSONL parses | Anything about code state. It holds transcripts |
| D | Nothing the fleet needs | — |

## Procedure — restore-read of a git bundle (A or B)

Run by an operator, on a machine with the space, under an approved window.
**Space needed:** bundle size plus the working tree — budget 2.2 GiB for A,
0.7 GiB for B. Disk free on C: was 15.14 GiB at 10:34:34Z.

```bash
# 0. Preconditions
#    - owner approves the restore window
#    - RESTORE is a scratch path outside every repo and outside the install tree
#    - READER is a separate path the restore never writes to; it supplies the
#      comparison and the verifier, so the restored tree never judges itself
#    - record free space and the bundle hash first
RESTORE=/c/restore-read/20261209
READER=/c/verify/reader
mkdir -p "$RESTORE"
test "$(git -C "$READER" rev-parse --show-toplevel)" != "$RESTORE/repo" || exit 1
sha256sum "$BUNDLE"
df -h /c

# 1. Fingerprint the bundle without restoring it, and read the manifest
git bundle list-heads "$BUNDLE" | sort > "$RESTORE/heads-before.txt"
git -C "$READER" bundle verify "$BUNDLE" | tail -3
sha256sum "$MANIFEST"   # compare with the recorded manifest hash

# 2. Restore into the scratch path (clone = restore; no worktree needed yet)
git clone --no-checkout "$BUNDLE" "$RESTORE/repo"

# 3. Compare refs and tips with step 1 — the core read-back
git -C "$RESTORE/repo" show-ref | sort > "$RESTORE/heads-after.txt"
diff "$RESTORE/heads-before.txt" "$RESTORE/heads-after.txt"   # must be empty

# 4. Integrity of every restored object
git -C "$RESTORE/repo" fsck --full --strict

# 5. Read the content back and compare it with a fact not from the restore
#    The reader runs from READER, never from $RESTORE/repo.
git -C "$RESTORE/repo" checkout --detach <tip>
sha256sum "$RESTORE/repo/README.md"
git -C "$READER" show <tip>:README.md | sha256sum            # must match
git -C "$RESTORE/repo" rev-list --count --all               # must equal manifest object_count

# 6. For B only: the preservation ref
git -C "$RESTORE/repo" show-ref refs/heads/audit-true-main-03928bf
git -C "$RESTORE/repo" log -1 --format='%H %cI' 03928bf7

# 7. Record, then remove the scratch clone (only after the record is committed)
```

**Pass** = step 3 empty, step 4 silent, step 5 hashes equal, step 1 verify says
"complete history", and the restored refs and tips equal the manifest's `refs`
list. **Fail** = any ref missing, any object damaged, any hash different, the
manifest missing, or the restore path reachable from the reader path. The reader
path must be distinct: `$READER` is never written by the restore, and
`git -C "$RESTORE/repo"`, not the reader, is what gets restored. A fail is
published, not repaired in place.

**The one thing that makes this a real read and not a ritual:** step 5. The
comparison hash comes from the source repo, not from the restore. Without it,
a restore of a damaged bundle that is internally consistent passes.

## Procedure — restore-read of the transcript archive (C)

```bash
gzip -t "$ARCHIVE"                              # CRC over the whole stream
tar --force-local -tzf "$ARCHIVE" | wc -l       # 2,912 entries at 10:38Z
mkdir -p "$SCRATCH/tar" && tar --force-local -xzf "$ARCHIVE" -C "$SCRATCH/tar"
find "$SCRATCH/tar/projects" -type f | wc -l    # must equal the archive listing
# read back: parse a sample, do not just count bytes
python -c "import json,sys;[json.loads(l) for l in open(sys.argv[1]) if l.strip()]" <sample>.jsonl
```

**Pass** = CRC clean, listed count equals extracted count, every sampled JSONL
line parses. This proves the archive is readable. It says nothing about the
fleet.

## What must be created before a fleet restore-read is possible

1. **A bundle of `Treystu/harness` at a named pin**, with `evidence/live-observer`
   included as a ref. Today neither exists locally, so there is nothing to
   restore. A clone of GitHub is a copy, not a backup: it shares the same
   single source.
2. **A copy of the pinned runtime tree** (`Harness-install\22132f80\tree`), or a
   reproducible recipe that rebuilds it and hashes the result. Without it, a
   restored fleet has no runtime to boot.
3. **A manifest beside the bundle** (`harness.backup.manifest/v1`): bundle hash
   and size, source repo and head, every ref with its tip, the object count, the
   runtime-tree hash, and the tool and version. Without it there is nothing to
   compare a restore against.
4. **Custody outside the failure domain.** The copy must not share disk, power,
   account, network or control with Adam. Today every backup above is on the same
   disk as the thing it protects. The owner holds the custody copy.
5. **An external expected-run watcher** (PLAN 2), armed before the first boot, so
   a run that never started alarms instead of leaving an empty chain.

## The blocking item

**No backup of the fleet exists.** The two bundles hold `slow-lane-ledger`, not
`Treystu/harness`, not the driver, not the evidence branch, not the runtime.
So a real restore-read of the fleet cannot start: there is nothing to restore.
Someone must create the fleet bundle first, with its manifest, and put it in
custody outside Adam. That is an owner action.
