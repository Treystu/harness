"""Pinned runtime home for the laptop driver watch (G4).

The watch executes whatever bytes happen to be in the checkout it is imported
from, and it refused every tick while those bytes were dirty. Measured cost on
2026-11-27: twelve refusals, "uncommitted changes under scripts/ in the driver
worktree", each one a lane session editing the cure it was about to test in the
same tree the watch runs from.

The cure is a copy of the executing code at a named commit, materialized
outside the dev tree, with a manifest that pins the exact bytes. The watch then
reads its identity from that pin instead of from the dev tree's git state, so
dev dirtiness is never its input - and a runtime home whose bytes drifted from
its pin refuses by name rather than running unverified code.

Layout of a home::

    <home>/scripts/...            tracked code at the pinned commit
    <home>/driver_core/...        tracked code at the pinned commit
    <home>/.runtime-pin.json      {"sha": ..., "manifest": {rel: sha256, ...},
                                   "driver_core_tree_hash": <folded hash>}

``install`` reads the source through ``git archive``, so only committed bytes
are ever copied; an uncommitted edit in the source cannot leak into a home.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

#: Tracked code copied out of the source checkout at the pinned commit.
CODE_PATHS = ("scripts", "driver_core")
#: What the manifest covers: the code plus the registry snapshot (G13), so a
#: prompt that drifts from its pin refuses instead of being delivered as if it
#: were the registered text.
RUNTIME_PATHS = (*CODE_PATHS, "registry")
PIN_NAME = ".runtime-pin.json"
#: Registry snapshot layout inside the home, mirroring the ledger.
REGISTRY_DIR = "registry"
PROMPTS_DIR = "standing-prompts"


def _tree_hash_tool():
    """The Step 5 tree-hash tool (``scripts/driver_core_tree_hash.py``).

    Loaded lazily and by sibling path when needed: this module is itself
    loaded by file path from a driver checkout (the ctl's producer load),
    where a package import is not available, and the tool always sits
    beside it in ``scripts/`` - in the checkout and in every runtime home,
    which copies ``scripts/`` whole.
    """
    try:
        from . import driver_core_tree_hash
        return driver_core_tree_hash
    except Exception:
        pass
    try:
        from scripts import driver_core_tree_hash
        return driver_core_tree_hash
    except Exception:
        pass
    import importlib.util
    path = Path(__file__).with_name("driver_core_tree_hash.py")
    spec = importlib.util.spec_from_file_location("driver_core_tree_hash", str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load the tree-hash tool at {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _hidden_kwargs() -> dict:
    if sys.platform != "win32":
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return {"startupinfo": startupinfo,
            "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}


def _git(source: Path, *args: str, binary: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(source), *args],
                          capture_output=True, text=not binary, timeout=120,
                          check=False, **_hidden_kwargs())


def resolve_sha(source: Path, sha: str | None = None) -> str:
    """Resolve ``sha`` (or HEAD) in ``source`` to a full commit id, or refuse."""
    wanted = (sha or "HEAD").strip() or "HEAD"
    result = _git(source, "rev-parse", "--verify", f"{wanted}^{{commit}}")
    resolved = (result.stdout or "").strip()
    if result.returncode != 0 or not resolved:
        raise RuntimeError(f"cannot resolve {wanted!r} in {source}: "
                           f"{(result.stderr or '').strip() or 'no commit found'}")
    return resolved


def manifest(root: Path) -> dict[str, str]:
    """``{relative path: sha256}`` for the executable code under ``root``."""
    entries: dict[str, str] = {}
    for name in RUNTIME_PATHS:
        base = Path(root) / name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            rel = path.relative_to(root).as_posix()
            entries[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return entries


def _record_pin(home: Path, sha: str, *, source: str,
                entries: dict[str, str]) -> dict:
    """Write the pin record over ``entries`` (the record's one writer)."""
    home = Path(home)
    if not any(rel.endswith("windows_freebuff_watch.py") for rel in entries):
        raise RuntimeError(f"{home} does not carry scripts/windows_freebuff_watch.py")
    tool = _tree_hash_tool()
    pin = {"sha": sha, "source": source, "installed_at": _utc_now(),
           "paths": list(RUNTIME_PATHS), "manifest": entries,
           # Step 5: the folded driver_core tree hash, derived here from the
           # very manifest this write records - one field, one home, and a
           # value that is a pure function of the record's own per-file truth.
           tool.PIN_FIELD: tool.fold(tool.manifest_subset(entries))}
    (home / PIN_NAME).write_text(json.dumps(pin, indent=2, sort_keys=True) + "\n",
                                 encoding="utf-8")
    return pin


def write_pin(home: Path, sha: str, *, source: str = "") -> dict:
    """Record the current bytes of ``home`` as pinned at ``sha``."""
    return _record_pin(Path(home), sha, source=source, entries=manifest(home))


def archive_manifest(source: Path, sha: str) -> dict[str, str]:
    """``{relative path: sha256}`` for the code paths at ``sha`` in ``source``.

    Read from the ``git archive`` byte set - the same bytes ``install``
    copies - never from a destination home. This is the independent
    expectation the Step 5 launch comparison anchors to (the follow-on
    cure for the self-referential check): a destination-side record,
    however consistent, cannot rederive it, because nothing here reads
    the destination.
    """
    source = Path(source)
    resolved = resolve_sha(source, sha)
    archive = _git(source, "archive", "--format=tar", resolved, *CODE_PATHS,
                   binary=True)
    if archive.returncode != 0:
        raise RuntimeError(f"git archive {resolved[:8]} failed: "
                           f"{(archive.stderr or b'').decode('utf-8', 'replace').strip()}")
    entries: dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:") as tar:
        for member in tar.getmembers():
            if not member.isfile():
                continue
            name = member.name.replace("\\", "/")
            parts = name.split("/")
            if any(part == ".." for part in parts) or "__pycache__" in parts:
                continue
            extracted = tar.extractfile(member)
            if extracted is None:
                continue
            entries[name] = hashlib.sha256(extracted.read()).hexdigest()
    return entries


def archive_tree_hash(source: Path, sha: str) -> tuple[str, dict[str, str]]:
    """The folded tree hash of the pinned archive byte set at ``sha``.

    Returns ``(fold, per-file driver_core hashes)``: the fold is the
    independent expectation, and the per-file set is the independent
    record a refusal names differing files against - it survives even
    when the destination's own record was regenerated over the drift.
    """
    tool = _tree_hash_tool()
    subset = tool.manifest_subset(archive_manifest(source, sha))
    return tool.fold(subset), subset


def read_pin(home: Path) -> dict | None:
    """The pin recorded in ``home``, or ``None`` when it is not a pinned home."""
    path = Path(home) / PIN_NAME
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("manifest"), dict):
        return None
    return data


def verify(home: Path, pin: dict | None = None) -> tuple[bool, str]:
    """Whether the bytes in ``home`` are exactly the pinned bytes.

    Returns ``(ok, detail)``; ``detail`` names the drift so a refusal is
    actionable rather than a boolean nobody can act on.
    """
    home = Path(home)
    pin = pin if pin is not None else read_pin(home)
    if not pin:
        return False, f"{home} carries no pin"
    expected = pin.get("manifest") or {}
    actual = manifest(home)
    missing = sorted(set(expected) - set(actual))
    added = sorted(set(actual) - set(expected))
    changed = sorted(rel for rel in set(expected) & set(actual)
                     if expected[rel] != actual[rel])
    if not (missing or added or changed):
        return True, "matches the pin"
    parts = []
    if changed:
        parts.append("changed: " + ", ".join(changed[:5]))
    if missing:
        parts.append("missing: " + ", ".join(missing[:5]))
    if added:
        parts.append("not in the pin: " + ", ".join(added[:5]))
    return False, "; ".join(parts)


def _anchor_candidates(pin: dict, source, fallback_sources) -> list[Path]:
    """The sources an anchor may be read from, in the order they are tried.

    The pin's own ``source`` is tried first, so a pin that still has its
    staged tree anchors to exactly the bytes it was installed from. That path
    is unversioned: it can be moved or deleted after the install, and then a
    home whose bytes are correct refuses as ``unavailable`` (F1, #1061
    c.7579250903). The fallbacks are checkouts that carry the pinned commit -
    their git object store is versioned - and they are consulted only when
    every earlier path cannot produce the archive. A source that reads and
    disagrees is still a disagreement: the first readable anchor wins, and
    nothing here re-reads a destination.
    """
    wanted = []
    if source is not None:
        wanted.append(Path(source))
    elif str(pin.get("source") or ""):
        wanted.append(Path(str(pin.get("source"))))
    for extra in fallback_sources or ():
        if extra:
            wanted.append(Path(extra))
    seen: set[str] = set()
    ordered: list[Path] = []
    for path in wanted:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        ordered.append(path)
    return ordered


def verify_tree_hash(home: Path, pin: dict | None = None, *,
                     source: Path | None = None,
                     fallback_sources=()) -> dict:
    """The Step 5 launch comparison for the home at ``home``.

    Returns the comparison record the launch writes either way::

        {"pin": <pin sha>, "expected": <the pinned archive's folded hash>,
         "computed": <the fold of the installed bytes>, "ok": bool,
         "defect": "" or "install_tree_hash_mismatch",
         "differing_files": [repo-relative paths, capped],
         "detail": <the named reason>,
         "anchor": <the pinned archive's folded hash, "" if unread>,
         "unavailable": <True when no independent expectation exists>}

    The expectation is ANCHORED to the pinned archive byte set: the fold
    of the ``driver_core/`` bytes in the ``git archive`` of the pin's
    commit, read from the source the pin names (or ``source`` when the
    caller passes one) - never from the destination's own record or
    bytes. The record's folded field, the record's manifest, and the
    installed bytes must EACH agree with that anchor; any disagreement
    is the named defect, including a record that carries no field (a
    stale pin, written before Step 5) and a wholesale-consistent local
    rewrite (record, manifest, and field all regenerated over changed
    bytes), which the anchor refuses because the archive did not move.

    ``fallback_sources`` are further checkouts that may carry the pinned
    commit. They are tried only after every earlier candidate fails to
    produce the archive, and the record names the one that anchored it in
    ``anchor_source``. This is what keeps a home launchable when the
    installer's staged path is gone: the path is not versioned, the commit
    is.

    When no candidate can produce the archive - the pin names no source
    and no fallback carries the commit - there is no independent
    expectation to compare against, and the record says so: ``ok`` is False
    with ``unavailable`` set and no defect named, and enforced launch paths
    refuse on it by name rather than falling back to the destination's own
    say-so. This is a read: it writes nothing,
    and a mismatch never triggers a re-copy - repair is a separate,
    evidenced install act, and the launch is then retried.
    """
    home = Path(home)
    tool = _tree_hash_tool()
    pin = pin if pin is not None else read_pin(home)
    record = {"pin": "", "expected": "", "computed": "", "ok": False,
              "defect": tool.DEFECT, "differing_files": [], "detail": "",
              "anchor": "", "anchor_source": "", "unavailable": False}
    if not pin:
        record["detail"] = f"{home} carries no pin record"
        return record
    record["pin"] = str(pin.get("sha") or "")
    actual = tool.file_hashes(home)
    record["computed"] = tool.fold(actual)
    # The independent expectation: the pinned archive byte set at the
    # pin's commit, from the source the pin names (the installer's own
    # copy source) unless the caller passes one explicitly.
    candidates = _anchor_candidates(pin, source, fallback_sources)
    anchor_fold = ""
    anchor_hashes: dict[str, str] = {}
    failures: list[str] = []
    unavailable = ""
    if not candidates:
        unavailable = ("the pin record names no source archive to anchor "
                       "the expectation to")
    elif not record["pin"]:
        unavailable = "the pin record names no commit to anchor the expectation to"
    else:
        for candidate in candidates:
            try:
                anchor_fold, anchor_hashes = archive_tree_hash(candidate,
                                                               record["pin"])
            except Exception as exc:
                failures.append(f"{candidate}: {type(exc).__name__}: {exc}")
                continue
            record["anchor_source"] = str(candidate)
            break
        if not record["anchor_source"]:
            unavailable = (f"no source carrying {record['pin'][:12]} could be "
                           f"read for an anchor ({'; '.join(failures)})")
    if unavailable:
        record["defect"] = ""
        record["unavailable"] = True
        record["detail"] = f"the Step 5 expectation is unavailable: {unavailable}"
        return record
    record["anchor"] = anchor_fold
    record["expected"] = anchor_fold
    field = str(pin.get(tool.PIN_FIELD) or "")
    if not field:
        record["detail"] = ("the pin record carries no "
                            f"{tool.PIN_FIELD} (a stale pin; repair is a "
                            "fresh install, then the launch is retried)")
        return record
    if field != anchor_fold:
        record["differing_files"] = tool.differing_files(anchor_hashes, actual)
        record["detail"] = (f"the pin record's {tool.PIN_FIELD} disagrees "
                            "with the pinned archive (the record's folded "
                            "value was rewritten or carried from another tree)")
        return record
    recorded = tool.manifest_subset(pin.get("manifest") or {})
    if tool.fold(recorded) != anchor_fold:
        record["differing_files"] = tool.differing_files(anchor_hashes, actual)
        record["detail"] = ("the pin record's manifest disagrees with the "
                            "pinned archive (the manifest was regenerated "
                            "over different bytes)")
        return record
    if record["computed"] != anchor_fold:
        record["differing_files"] = tool.differing_files(anchor_hashes, actual)
        named = ", ".join(record["differing_files"]) or "none isolated"
        record["detail"] = (f"the installed driver_core tree differs from "
                            f"the pinned archive (first differing: {named})")
        return record
    record["ok"] = True
    record["defect"] = ""
    record["detail"] = ("the installed driver_core tree matches the "
                        "pinned archive's tree hash")
    return record


def install(source: Path, home: Path, *, sha: str | None = None,
            registry: Path | None = None) -> dict:
    """Materialize tracked code at ``sha`` from ``source`` into ``home``.

    Only committed bytes travel: the source is read through ``git archive``,
    so an uncommitted edit in the dev tree cannot reach the runtime home.

    ``registry`` is a directory of ``<lane>.md`` standing prompts (the ledger's
    ``dispatch/laptop-driver/standing-prompts``). It is copied into the home and
    covered by the pin, which is what lets the claim path read a lane's prompt
    FROM THE HOME - the G13 rule - instead of trusting a mutable checkout.
    """
    source, home = Path(source), Path(home)
    resolved = resolve_sha(source, sha)
    archive = _git(source, "archive", "--format=tar", resolved, *CODE_PATHS, binary=True)
    if archive.returncode != 0:
        raise RuntimeError(f"git archive {resolved[:8]} failed: "
                           f"{(archive.stderr or b'').decode('utf-8', 'replace').strip()}")
    home.mkdir(parents=True, exist_ok=True)
    # The home is the installer's own artifact, and extraction alone
    # cannot establish the absence of a destination-only stale file: a
    # code tree left behind by an earlier install is not part of the
    # pinned byte set, so the managed code trees are removed before the
    # archive is laid down. The installed tree then IS the archive byte
    # set, not the archive plus whatever was already there.
    for name in CODE_PATHS:
        stale = home / name
        if stale.is_dir():
            shutil.rmtree(stale)
    with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:") as tar:
        for member in tar.getmembers():
            if not member.isfile():
                continue
            name = member.name.replace("\\", "/")
            if any(part == ".." for part in name.split("/")):
                continue
            target = home / name
            target.parent.mkdir(parents=True, exist_ok=True)
            extracted = tar.extractfile(member)
            if extracted is not None:
                target.write_bytes(extracted.read())
    if registry is not None:
        copy_registry(Path(registry), home)
    return write_pin(home, resolved, source=str(source))


def copy_registry(source: Path, home: Path) -> list[str]:
    """Copy ``<source>/*.md`` into the home's registry snapshot; names copied.

    The snapshot is a copy, not a link: the pin covers these bytes, so editing
    the ledger afterwards cannot change what the driver delivers until the home
    is refreshed by a new install.
    """
    source = Path(source)
    if not source.is_dir():
        raise RuntimeError(f"registry directory not found: {source}")
    target = Path(home) / REGISTRY_DIR / PROMPTS_DIR
    target.mkdir(parents=True, exist_ok=True)
    # Removed registration is the deregistration mechanism: a prompt left behind
    # by an earlier snapshot would keep a removed lane continuable.
    for stale in target.glob("*.md"):
        stale.unlink()
    copied = []
    for path in sorted(source.glob("*.md")):
        if not path.is_file():
            continue
        (target / path.name).write_bytes(path.read_bytes())
        copied.append(path.name)
    if not copied:
        raise RuntimeError(f"registry directory carries no *.md prompts: {source}")
    return copied


def refresh_registry(home: Path, source: Path, *, fallback_sources=()) -> dict:
    """Re-copy the registry snapshot into a pinned home and re-pin the same sha.

    Idempotent on purpose: registration is the ownership mechanism, and a lane
    added or removed in the ledger must take effect without waiting for the
    driver's own HEAD to move. The code bytes are untouched - only the registry
    files and the pin's manifest are rewritten.

    The re-pin is ANCHORED: the code entries and the folded field are
    re-derived from the pinned archive byte set at the recorded commit,
    never from the destination's bytes. A refresh over drifted code
    bytes refuses instead - re-pinning the drift as the pin would
    launder it into a record the launch comparison trusts.
    """
    home = Path(home)
    pin = read_pin(home)
    if not pin:
        raise RuntimeError(f"{home} carries no pin; install the home before refreshing it")
    sha = str(pin.get("sha") or "")
    recorded_source = str(pin.get("source") or "")
    if not sha:
        raise RuntimeError(
            f"{home}'s pin names no source archive; a refresh cannot "
            "re-derive the expectation independently of the destination - "
            "repair is a fresh install, then the launch is retried")
    candidates = _anchor_candidates(pin, None, fallback_sources)
    anchor = None
    anchor_source = ""
    failures = []
    for candidate in candidates:
        try:
            anchor = archive_manifest(candidate, sha)
        except Exception as exc:
            failures.append(f"{candidate}: {type(exc).__name__}: {exc}")
            continue
        anchor_source = str(candidate)
        break
    if anchor is None:
        raise RuntimeError(
            f"{home}'s pin names no readable source archive for {sha[:12]} "
            f"({'; '.join(failures) or 'no candidate'}); a refresh cannot "
            "re-derive the expectation independently of the destination - "
            "repair is a fresh install, then the launch is retried")
    # The re-pin names the source that actually anchored it: a refreshed
    # record that kept a dead staged path would carry the defect forward.
    recorded_source = anchor_source
    actual = manifest(home)
    code_actual = {rel: digest for rel, digest in actual.items()
                   if rel.split("/", 1)[0] in CODE_PATHS}
    if code_actual != anchor:
        raise RuntimeError(
            f"refresh refused: the code bytes in {home} differ from the "
            f"pinned archive at {sha[:12]} - re-pinning them would launder "
            "the drift into the pin; repair is a fresh install")
    copy_registry(Path(source), home)
    entries = dict(anchor)
    entries.update({rel: digest for rel, digest in manifest(home).items()
                    if rel.startswith(REGISTRY_DIR + "/")})
    return _record_pin(home, sha, source=recorded_source, entries=entries)


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="driver-runtime-home",
        description="Materialize or verify the pinned runtime home for the watch (G4).")
    parser.add_argument("action", choices=("install", "verify", "manifest"), default="verify", nargs="?")
    parser.add_argument("--source", default=".", help="Checkout the code is pinned from")
    parser.add_argument("--home", required=True, help="Pinned runtime home directory")
    parser.add_argument("--sha", default=None, help="Commit to pin (default: the source's HEAD)")
    parser.add_argument("--registry", default=None,
                        help="Directory of <lane>.md standing prompts to pin into the home")
    parser.add_argument("--json", action="store_true")
    opts = parser.parse_args(argv)
    home = Path(opts.home)
    if opts.action == "install":
        result = install(Path(opts.source), home, sha=opts.sha,
                         registry=Path(opts.registry) if opts.registry else None)
        payload = {"state": "installed", "home": str(home), "sha": result["sha"],
                   "files": len(result["manifest"])}
    elif opts.action == "manifest":
        payload = {"home": str(home), "manifest": manifest(home)}
    else:
        ok, detail = verify(home)
        payload = {"state": "verified" if ok else "refused", "home": str(home), "detail": detail,
                   "sha": (read_pin(home) or {}).get("sha", "")}
    print(json.dumps(payload, indent=2) if opts.json else
          f"driver-runtime-home {payload['state']} {payload.get('sha', '')[:8]} {payload.get('detail', '')}".strip())
    return 0 if payload["state"] != "refused" else 1


if __name__ == "__main__":
    raise SystemExit(_main())
