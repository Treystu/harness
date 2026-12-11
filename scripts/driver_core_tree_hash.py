"""Deterministic tree hash for the ``driver_core/`` tree (Segmentation Step 5).

The laptop shadow copy was possible because nothing compared the installed
tree against the pin it claimed to be. This tool is the comparison's one
definition: a per-file SHA-256 over repo-relative paths + contents, folded
in sorted order into a single hash. It is pure stdlib and reads raw bytes
as they lie on disk - no mtimes, no permissions, no line-ending translation
- so it runs identically in CI and on the laptop, and a checkout whose bytes
were re-translated (CRLF for LF) hashes differently, correctly: byte-faithful
is verified, never assumed.

The pin record (``.runtime-pin.json``, written by
``scripts/driver_runtime_home.write_pin``) carries the folded value as its
``driver_core_tree_hash`` field - one field, one home. The field is a fold
of the pin's own manifest entries for ``driver_core/``, computed by
:func:`fold` at pin-write time, so the two representations in the record
are one truth stated two ways, never two truths that can drift apart
silently. The launch check anchors that truth outside the destination:
it folds the pinned archive byte set (the ``git archive`` of the pin's
commit, the installer's own copy source) and requires the record's
field, the record's manifest, and the installed bytes to EACH agree
with the archive's fold - any disagreement is the named defect
``install_tree_hash_mismatch``, and an archive that cannot be read is
reported as an unavailable expectation, never as a pass.

CLI: ``python scripts/driver_core_tree_hash.py [ROOT] [--json]`` prints the
folded hash of ``ROOT/driver_core/``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

#: The tree this hash covers, as a repo-relative directory name.
TREE_DIR = "driver_core"
#: The pin record's field name for the folded hash (one field, one home).
PIN_FIELD = "driver_core_tree_hash"
#: The named defect a launch refuses with when the installed tree and the
#: pin record disagree (Segmentation Step 5's verdict vocabulary).
DEFECT = "install_tree_hash_mismatch"
#: Cap on the differing-file list a refusal names: named, not dumped.
DIFF_CAP = 5


def file_hashes(root: Path) -> dict[str, str]:
    """``{repo-relative path: sha256}`` for the ``driver_core/`` tree at ``root``.

    Keys are posix paths relative to ``root`` (``driver_core/...``); values
    are SHA-256 of the raw file bytes. ``__pycache__`` is not code and is
    skipped, mirroring ``driver_runtime_home.manifest``.
    """
    root = Path(root)
    base = root / TREE_DIR
    entries: dict[str, str] = {}
    if not base.is_dir():
        return entries
    for path in sorted(base.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        rel = path.relative_to(root).as_posix()
        entries[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return entries


def fold(hashes: dict[str, str]) -> str:
    """Fold a ``{path: sha256}`` mapping into one deterministic hash.

    The fold is over the mapping's own entries in sorted path order, each
    framed as ``path NUL hexdigest LF`` - so the same tree folds to the
    same value from any root, on any platform, and a rename changes the
    fold even when every content survives.
    """
    digest = hashlib.sha256()
    for rel in sorted(hashes):
        digest.update(f"{rel}\x00{hashes[rel]}\n".encode("utf-8"))
    return digest.hexdigest()


def tree_hash(root: Path) -> str:
    """The folded hash of the ``driver_core/`` tree installed at ``root``."""
    return fold(file_hashes(root))


def manifest_subset(manifest: dict) -> dict[str, str]:
    """The ``driver_core/`` entries of a pin record's per-file manifest."""
    prefix = TREE_DIR + "/"
    return {rel: digest for rel, digest in (manifest or {}).items()
            if isinstance(rel, str) and rel.startswith(prefix)}


def differing_files(expected: dict[str, str], actual: dict[str, str],
                    cap: int = DIFF_CAP) -> list[str]:
    """Sorted paths whose hashes differ (changed, missing, or added), capped."""
    differing = sorted(
        rel for rel in set(expected) | set(actual)
        if expected.get(rel) != actual.get(rel))
    return differing[:cap]


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="driver-core-tree-hash",
        description="Folded SHA-256 of a tree's driver_core/ directory (Step 5).")
    parser.add_argument("root", nargs="?", default=".",
                        help="Tree root carrying driver_core/ (default: .)")
    parser.add_argument("--json", action="store_true")
    opts = parser.parse_args(argv)
    root = Path(opts.root)
    hashes = file_hashes(root)
    payload = {"root": str(root), PIN_FIELD: fold(hashes), "files": len(hashes)}
    if opts.json:
        print(json.dumps(payload, indent=2))
    else:
        print(payload[PIN_FIELD])
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
