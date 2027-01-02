# Release runbook — sovereign-harness 0.6.0

Run these commands in order from a clean bash clone of `Treystu/harness`.
Do not run them until Lucas gives the word. Every command that changes shared
state is marked **OWNER ONLY**; the first one is the merge of PR #1245.

State observed read-only before this runbook was written:

- Open PR: `#1245`, base `main`, head `cure/merge-cas-event-memory`, head
  `366064b9d1cdc840ff3ee40f2c8a17ee2f8eb174`, mergeable `MERGEABLE` but
  merge state `BLOCKED` at the time of the read.
- Remote `main`: `3f24019ae0b339fc4027812d1ba4ea5f8fe95b57`.
- Remote tag `v0.6.0` already exists as annotated tag object
  `a26153223dd3ded5ed78ecc291c3fc4e66441e88`, peeled to commit
  `9844e9a2c255b0fd233cff8d3dcc5e3db7d0d18e`. That commit is not an ancestor
  of remote `main` (it is on the cure branch history).
- PyPI latest release is `0.5.1`; `0.6.0` is not on PyPI. The stale tag must
  be verified, then replaced by the owner at the publish step.
- The package version is already `0.6.0` in `pyproject.toml`; no version edit
  is needed.

Set the constants once in the shell:

```bash
REPO=Treystu/harness
PR=1245
CURE_BRANCH=cure/merge-cas-event-memory
VERSION=0.6.0
TAG=v0.6.0
PRE_MERGE_MAIN=3f24019ae0b339fc4027812d1ba4ea5f8fe95b57
STALE_TAG_OBJECT=a26153223dd3ded5ed78ecc291c3fc4e66441e88
STALE_TAG_COMMIT=9844e9a2c255b0fd233cff8d3dcc5e3db7d0d18e
CURE_HEAD=$(git ls-remote origin "refs/heads/$CURE_BRANCH" | awk '{print $1}')
```

Expected: `CURE_HEAD` is the current evidence head on the cure branch, which
must also be the PR #1245 head. Must not appear: an empty `CURE_HEAD`.

## 1. Read-only preflight

```bash
gh pr view "$PR" --repo "$REPO" --json state,isDraft,headRefName,headRefOid,baseRefName,mergeable,mergeStateStatus
git ls-remote origin refs/heads/main "refs/heads/$CURE_BRANCH" "refs/tags/$TAG" "refs/tags/$TAG^{}"
git merge-base --is-ancestor "$STALE_TAG_COMMIT" origin/main; echo "stale_tag_on_main_rc=$?"
curl -sS -m 15 https://pypi.org/pypi/sovereign-harness/json | python -c "import sys,json; d=json.load(sys.stdin); print('latest', d['info']['version']); print('releases', sorted(d['releases']))"
```

Expected output:

- PR JSON: `"state":"OPEN"`, `"isDraft":false`, `"headRefName":"cure/merge-cas-event-memory"`, `"baseRefName":"main"`, `"headRefOid":"$CURE_HEAD"`, `"mergeable":"MERGEABLE"`, `"mergeStateStatus":"CLEAN"`.
- Refs: `main` is `$PRE_MERGE_MAIN`; cure branch is `$CURE_HEAD`; tag object is `$STALE_TAG_OBJECT` and peeled tag is `$STALE_TAG_COMMIT`.
- Stale tag ancestry: `stale_tag_on_main_rc=1` (not an ancestor of main).
- PyPI: `latest 0.5.1` and releases `['0.5.0', '0.5.1']`.

Must not appear: `"state":"MERGED"`, `"isDraft":true`, `"mergeable":"CONFLICTING"`, `"mergeStateStatus":"BLOCKED"`, `"mergeStateStatus":"DIRTY"`, `"mergeStateStatus":"BEHIND"`, a different `headRefOid`, `stale_tag_on_main_rc=0`, `latest 0.6.0`, or a `404` from the PyPI JSON fetch. If any of these appears, stop and report; do not merge or move the tag.

## 2. OWNER ONLY — first command that changes shared state: merge PR #1245

**OWNER ONLY.** This merges the cure branch into remote `main`.

```bash
gh pr merge "$PR" --repo "$REPO" --merge --match-head-commit "$CURE_HEAD"
git fetch origin main --tags
git rev-parse origin/main
git log -1 --format='%H %P %s' origin/main
```

Expected output:

- `gh pr merge` exits `0` and prints a success line such as `✓ Merged pull request #1245`.
- `origin/main` is a new merge commit, not `$PRE_MERGE_MAIN`.
- `git log -1` shows that merge commit with parents `$PRE_MERGE_MAIN` and `$CURE_HEAD`, subject `Merge pull request #1245 from Treystu/cure/merge-cas-event-memory`.

Must not appear: `not mergeable`, `required status check`, `HTTP 405`, `merge conflict`, `Base branch was modified`, unchanged `origin/main` equal to `$PRE_MERGE_MAIN`, or a merge commit whose second parent is not `$CURE_HEAD`.

Record the new merge commit:

```bash
MERGE_SHA=$(git rev-parse origin/main)
git show -s --format='%H %P %s' "$MERGE_SHA"
```

Expected: `$MERGE_SHA` is the merge commit from the previous command. Must not appear: an empty value or a commit that is not `origin/main`.

## 3. Tag locally (not shared state yet)

The remote tag is stale; replace only the local tag now. Do not push it yet.

```bash
git tag -fa "$TAG" -m "Harness $VERSION" "$MERGE_SHA"
git cat-file -t "$TAG"
git rev-list -n 1 "$TAG"
```

Expected output:

- `git cat-file -t` prints `tag` (annotated tag).
- `git rev-list -n 1` prints `$MERGE_SHA`.

Must not appear: tag type `commit`, `$STALE_TAG_OBJECT`, `$STALE_TAG_COMMIT`, or `fatal: tag 'v0.6.0' already exists`.

## 4. Build from a clean archive of the merged main

Do not build in a working tree that contains an ignored `build/` directory.
Use a temporary directory and a clean `git archive` of `origin/main`.

```bash
BUILD_DIR=$(mktemp -d)
mkdir -p "$BUILD_DIR/src" "$BUILD_DIR/dist"
git archive origin/main | tar -x -C "$BUILD_DIR/src"
(cd "$BUILD_DIR/src" && python -m build --wheel --sdist --outdir "$BUILD_DIR/dist")
ls -l "$BUILD_DIR/dist"
sha256sum "$BUILD_DIR/dist/"*
```

Expected output:

- Build ends with `Successfully built sovereign_harness-0.6.0-py3-none-any.whl and sovereign_harness-0.6.0.tar.gz`.
- Exactly two artifacts: `sovereign_harness-0.6.0-py3-none-any.whl` (expected about 1,848,297 bytes) and `sovereign_harness-0.6.0.tar.gz` (expected about 3,700,773 bytes).
- `sha256sum` prints one SHA256 per artifact and exits `0`.

Must not appear: `ERROR`, `building ... failed`, `ModuleNotFoundError`, a different version in either filename, a missing wheel or missing sdist, or extra distribution files in `$BUILD_DIR/dist`.

## 5. Check the artifacts

```bash
python -m twine check --strict "$BUILD_DIR/dist/"*
python - "$BUILD_DIR/dist/sovereign_harness-0.6.0-py3-none-any.whl" \
        "$BUILD_DIR/dist/sovereign_harness-0.6.0.tar.gz" <<'PY'
import hashlib
import tarfile
import zipfile
from pathlib import Path
import sys

wheel = Path(sys.argv[1])
sdist = Path(sys.argv[2])
expected_wrapper = "0b194043430e2ba006c44c2d6171ce6147478247e8848b66a3e50130991d00ab"
with zipfile.ZipFile(wheel) as z:
    assert "sovereign_harness-0.6.0.dist-info/METADATA" in z.namelist()
    meta = z.read("sovereign_harness-0.6.0.dist-info/METADATA").decode()
    assert "\nName: sovereign-harness\n" in "\n" + meta
    assert "\nVersion: 0.6.0\n" in "\n" + meta
    wb = z.read("windows_service/windows_harness_service.ps1")
    assert hashlib.sha256(wb).hexdigest() == expected_wrapper
with tarfile.open(sdist, "r:gz") as t:
    meta_member = next(m for m in t.getmembers() if m.name.endswith("PKG-INFO") and m.name.count("/") == 1)
    meta = t.extractfile(meta_member).read().decode()
    assert "Name: sovereign-harness" in meta and "Version: 0.6.0" in meta
    sb = t.extractfile("sovereign_harness-0.6.0/windows_service/windows_harness_service.ps1").read()
    assert hashlib.sha256(sb).hexdigest() == expected_wrapper
print("metadata Name: sovereign-harness; Version: 0.6.0; wrapper SHA256:", expected_wrapper)
PY
SMOKE_VENV=$(mktemp -d)/venv
python -m venv "$SMOKE_VENV"
"$SMOKE_VENV/bin/python" -m pip install --no-deps "$BUILD_DIR/dist/sovereign_harness-0.6.0-py3-none-any.whl"
"$SMOKE_VENV/bin/pip" check
"$SMOKE_VENV/bin/harness" --version
```

Expected output:

- `twine check --strict`: both artifacts `PASSED`.
- Inspection script: `metadata Name: sovereign-harness; Version: 0.6.0; wrapper SHA256: 0b194043430e2ba006c44c2d6171ce6147478247e8848b66a3e50130991d00ab`.
- Clean install: `pip check` prints `No broken requirements found.`; `harness --version` prints `harness 0.6.0`.

Must not appear: `FAILED`, `WARNING`, `AssertionError`, `Version: 0.5.1`, `Name: harness` (without `sovereign-`), a missing `windows_service/windows_harness_service.ps1`, `No module named harness`, or `pip check` reporting broken requirements.

## 6. OWNER ONLY — move the tag and publish

**OWNER ONLY.** This changes shared state: it deletes the stale remote tag and
pushes the new tag, which triggers `.github/workflows/publish.yml` and the
trusted-publishing upload to PyPI.

```bash
git push origin ":refs/tags/$TAG"
git push origin "refs/tags/$TAG"
```

Expected output:

- Delete: `- [deleted] v0.6.0` (or `To https://github.com/Treystu/harness.git` followed by the deletion).
- Push: `* [new tag] v0.6.0 -> v0.6.0`.

Must not appear: `[rejected]`, `already exists`, `stale info`, `remote rejected`, `permission denied`, or `error: unable to delete`.

Watch the publish run:

```bash
gh run list --repo "$REPO" --workflow publish.yml --limit 1
# Replace RUN_ID with the id printed above.
gh run watch RUN_ID --repo "$REPO"
```

Expected output:

- One `publish` run for tag `v0.6.0`; final conclusion `success`.
- The job `build, verify, and publish` is green; the step `Publish to PyPI (trusted publishing, OIDC)` ran (not skipped), and its post step completed.

Must not appear: conclusion `failure` or `cancelled`, step `Publish to PyPI` with status `skipped`, `403`, `invalid-publisher`, `Rehearsal only -- skipping upload`, or `No matching distribution`.

Final read-back from PyPI:

```bash
curl -sS -m 20 https://pypi.org/pypi/sovereign-harness/json | python -c "import sys,json; d=json.load(sys.stdin); print('latest', d['info']['version']); print('releases', sorted(d['releases'])); print([(f['filename'], f['digests']['sha256']) for f in d['releases']['0.6.0']])"
```

Expected output:

- `latest 0.6.0`.
- `releases` contains `0.6.0` (and the older `0.5.0`, `0.5.1`).
- Two files for `0.6.0`: the wheel and the sdist, with SHA256 values matching the build output.

Must not appear: `latest 0.5.1`, missing `0.6.0`, a `404`, or SHA256 values different from the built artifacts.

If the publish step fails with `403` or `invalid-publisher`, stop. The repository
in this runbook is `Treystu/harness`; the PyPI trusted-publisher entry for
`sovereign-harness` must name the same GitHub repository and workflow
`publish.yml` with an empty environment. That is an owner-side PyPI setting, not
a credential or token step.
