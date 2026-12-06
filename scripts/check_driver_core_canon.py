"""Fail when driver_core's canon marker drifts from the canon it records.

``driver_core/`` in this repository is the package's canonical home
(the 2026-11-30 Path B ruling; Segmentation RCA, 2026-12-05). The
standalone ``Treystu/driver-core`` repository is retired at the final
commit recorded in ``driver_core/UPSTREAM.json``. This check is the
marker''s enforcement, replacing the retired drift check that pinned
this copy against that upstream:

* the marker parses and names this repository and ``driver_core/`` as
  the home;
* the marker names the retired upstream and a non-empty final commit;
* the marker's ``version`` mirrors ``driver_core/__init__.py``'s
  ``__version__`` -- the module is the version's single owner and the
  marker is its mirror, so a version change that updates only one of
  them fails here (the version single-source check);
* the retired pin's shape cannot silently return: a top-level
  ``repository`` or ``source`` field in the marker is a failure, not a
  nit.

The surfaces scan (``--scan``, Segmentation RCA Step 3 -- the CI floor
gate) extends the same verdict to the repo's declared operational
surfaces: a dispatch or build that names a non-canonical code home for
driver_core fails, in CI, before it can run. The scan reads the
declared surfaces -- ``.circleci/config.yml``, the workflows under
``.github/workflows/``, ``scripts/windows_freebuff_watch.py`` and the
dispatch-intake surface under ``driver_core/`` -- and fails on any
reference that names the retired repository as a code source: a
clone/fetch/checkout target, an import path rooted in that repo, or a
pin field naming it as ``source``/``repository``. References that name
it as history pass, by the field/position the reference occupies, with
the allowed shapes enumerated in :func:`scan_surfaces` -- the marker's
``retired_upstream`` field, prose labelled retired that carries no
operational shape, and the canon vocabulary's own RETIRED-named
constants. The scan is a pure function of the surfaces' contents: it
consults no CI result from any provider. (Gate disposition #995
c.7463824245, E4: GitHub Actions is formally retired as a signal and
CircleCI is the rail of record -- the floor gate therefore runs as a
step of CircleCI's checkout-hygiene job, and no Actions result can
pass or fail it.)

The check is offline and reads only files in this tree: there is no
upstream left to fetch. No harness imports and no third-party
dependencies, so it runs in the checkout-hygiene job before the
package is installed.
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MARKER = ROOT / "driver_core" / "UPSTREAM.json"
DEFAULT_PACKAGE = ROOT / "driver_core" / "__init__.py"
CANON_HOME_REPOSITORY = "Treystu/harness"
CANON_HOME_PATH = "driver_core/"
RETIRED_REPOSITORY = "Treystu/driver-core"
_VERSION_RE = re.compile(
    r"""^__version__\s*=\s*["']([^"']+)["']""", re.MULTILINE)


class CanonError(Exception):
    """A marker or package file cannot be used."""


def version_from_text(text, label="source"):
    """Extract ``__version__`` from Python source, or raise CanonError."""
    match = _VERSION_RE.search(text or "")
    if not match:
        raise CanonError(f"{label} does not declare a top-level __version__")
    return match.group(1).strip()


def read_version(path):
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise CanonError(f"cannot read {path}: {exc}") from exc
    return version_from_text(text, str(path))


def load_marker(path=DEFAULT_MARKER):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise CanonError(f"cannot read marker {path}: {exc}") from exc
    except ValueError as exc:
        raise CanonError(f"marker {path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise CanonError(f"marker {path} must be a JSON object")
    return data


def check_canon(marker_path=DEFAULT_MARKER, package_path=DEFAULT_PACKAGE):
    """Return a machine-readable canon result for the marker + package."""
    failures = []
    marker = {}
    package_version = None
    try:
        marker = load_marker(marker_path)
    except CanonError as exc:
        failures.append(str(exc))
    try:
        package_version = read_version(package_path)
    except CanonError as exc:
        failures.append(str(exc))

    if marker:
        home = marker.get("home")
        if not isinstance(home, dict):
            failures.append("marker home is missing or not an object")
            home = {}
        if home.get("repository") != CANON_HOME_REPOSITORY:
            failures.append(
                f"marker home repository is {home.get('repository')!r}, "
                f"canon is {CANON_HOME_REPOSITORY!r}")
        if home.get("path") != CANON_HOME_PATH:
            failures.append(
                f"marker home path is {home.get('path')!r}, "
                f"canon is {CANON_HOME_PATH!r}")
        retired = marker.get("retired_upstream")
        if not isinstance(retired, dict):
            failures.append(
                "marker retired_upstream is missing or not an object")
            retired = {}
        if retired.get("repository") != RETIRED_REPOSITORY:
            failures.append(
                f"marker retired upstream is "
                f"{retired.get('repository')!r}, canon is "
                f"{RETIRED_REPOSITORY!r}")
        if not str(retired.get("final_commit") or "").strip():
            failures.append(
                "marker retired_upstream.final_commit is missing: the "
                "retired upstream must be named with its final commit")
        for legacy_key in ("repository", "source"):
            if legacy_key in marker:
                failures.append(
                    f"marker carries the retired pin's top-level "
                    f"{legacy_key!r} field: the vendored-pin shape is "
                    f"retired and must not return")
        marker_version = marker.get("version")
        if not isinstance(marker_version, str) or not marker_version.strip():
            failures.append("marker version is missing or not a string")
            marker_version = None
        if (marker_version and package_version
                and marker_version != package_version):
            failures.append(
                f"package driver_core is {package_version}, marker "
                f"declares {marker_version}: the marker mirrors the "
                f"version's single owner (driver_core/__init__.py) and "
                f"the two must move together")
    return {
        "ok": not failures,
        "package_version": package_version,
        "marker_version": marker.get("version") if marker else None,
        "home": marker.get("home") if marker else None,
        "retired_upstream": (marker.get("retired_upstream")
                             if marker else None),
        "marker": str(marker_path),
        "failures": failures,
    }


#: The declared operational surfaces the floor gate scans, as
#: repo-relative paths. The dispatch-intake surface under driver_core/
#: is store_dispatch.py -- the store-native intake (PR #999) whose own
#: intake leg enforces the same verdict at filing time.
SCAN_FILES = (
    ".circleci/config.yml",
    "scripts/windows_freebuff_watch.py",
    "driver_core/store_dispatch.py",
)
#: Declared surfaces named by glob (the workflow wiring).
SCAN_GLOBS = (".github/workflows/*.yml",)
#: Declared pin surfaces, scanned structurally as JSON: the marker is
#: the one pin file whose retired_upstream field may name the retired
#: repository, because naming it as history is that field's whole job.
SCAN_JSON_FILES = ("driver_core/UPSTREAM.json",)

_SLUG_RE = re.compile(r"treystu/driver-core", re.IGNORECASE)
_GIT_TARGET_RE = re.compile(
    r"\bgit\s+(clone|fetch|checkout|pull|submodule)\b"
    r"|https?://\S*github\.com/\S*"
    r"|git@github\.com:\S*", re.IGNORECASE)
_IMPORT_ROOT_RE = re.compile(
    r"^\s*(from|import)\s|sys\.path|PYTHONPATH", re.IGNORECASE)
_PIN_FIELD_RE = re.compile(
    r"\b(source|repository|repo|url)\b[\"']?\s*[:=]", re.IGNORECASE)
_RETIRED_LABEL_RE = re.compile(r"retired", re.IGNORECASE)
_RETIRED_CONST_RE = re.compile(r"^[A-Za-z_]*RETIRED[A-Za-z_]*\s*=")


def _reference_kind(line):
    """Classify one line's retired-repo reference, or None if allowed.

    The allowed shapes are enumerated, not inferred: the reference
    occupies the ``retired_upstream`` field position; it is assigned
    to a RETIRED-named constant (the canon vocabulary naming the
    retired repo as retired); or it is prose labelled retired that
    carries no operational shape. Every other reference is a code
    source naming, classified by the operational shape it occupies.
    """
    stripped = line.strip()
    if "retired_upstream" in stripped:
        return None
    if _RETIRED_CONST_RE.match(stripped):
        return None
    if _GIT_TARGET_RE.search(line):
        return "a clone/fetch/checkout target"
    if _IMPORT_ROOT_RE.search(line):
        return "an import path rooted in the retired repository"
    if _PIN_FIELD_RE.search(line):
        return "a pin field naming the retired repository as a source"
    if _RETIRED_LABEL_RE.search(line):
        return None
    return "a code-source reference"


def _scan_text_surface(path, rel, failures, scanned):
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        failures.append(f"{rel}: declared operational surface cannot "
                        f"be read: {exc}")
        return
    scanned.append(rel)
    for number, line in enumerate(text.splitlines(), start=1):
        if not _SLUG_RE.search(line):
            continue
        kind = _reference_kind(line)
        if kind is not None:
            failures.append(
                f"{rel}: line {number} names {RETIRED_REPOSITORY} as "
                f"{kind}: {line.strip()}")


def _scan_json_surface(path, rel, failures, scanned):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        failures.append(f"{rel}: declared pin surface cannot be "
                        f"read: {exc}")
        return
    except ValueError as exc:
        failures.append(f"{rel}: declared pin surface is not valid "
                        f"JSON: {exc}")
        return
    scanned.append(rel)

    def walk(node, trail):
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, trail + (str(key),))
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, trail + (str(index),))
        elif isinstance(node, str) and _SLUG_RE.search(node):
            if trail and trail[0] == "retired_upstream":
                return  # naming it as history is this field's job
            if trail and trail[-1] in ("source", "repository", "repo",
                                       "url"):
                kind = ("a pin field naming the retired repository "
                        "as a source")
            else:
                kind = "a code-source reference"
            failures.append(
                f"{rel}: field {'/'.join(trail)} names "
                f"{RETIRED_REPOSITORY} as {kind}: {node!r}")

    walk(data, ())


def scan_surfaces(root=ROOT):
    """Scan the declared operational surfaces for a non-canonical home.

    Returns a machine-readable result naming every offending surface
    and reference. A declared surface that is missing is itself a
    failure: the floor gate's surface list is declared, so a surface
    that silently vanished would silently shrink the floor.
    """
    root = Path(root)
    failures = []
    scanned = []
    for rel in SCAN_FILES:
        path = root / rel
        if not path.is_file():
            failures.append(
                f"{rel}: declared operational surface is missing")
            continue
        _scan_text_surface(path, rel, failures, scanned)
    for pattern in SCAN_GLOBS:
        for path in sorted(root.glob(pattern)):
            rel = path.relative_to(root).as_posix()
            _scan_text_surface(path, rel, failures, scanned)
    for rel in SCAN_JSON_FILES:
        path = root / rel
        if not path.is_file():
            failures.append(
                f"{rel}: declared pin surface is missing")
            continue
        _scan_json_surface(path, rel, failures, scanned)
    return {"ok": not failures, "surfaces": scanned,
            "failures": failures}


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Fail when driver_core's canon marker drifts.")
    parser.add_argument("--marker", default=str(DEFAULT_MARKER))
    parser.add_argument("--package", default=str(DEFAULT_PACKAGE))
    parser.add_argument("--scan", action="store_true",
                        help="also scan the declared operational "
                             "surfaces for a non-canonical code home "
                             "(the Step 3 floor gate)")
    parser.add_argument("--root", default=str(ROOT),
                        help="repo root the --scan surfaces live under")
    parser.add_argument("--json", action="store_true",
                        help="print the machine-readable result")
    args = parser.parse_args(argv)
    result = check_canon(marker_path=Path(args.marker),
                         package_path=Path(args.package))
    if args.scan:
        scan = scan_surfaces(root=Path(args.root))
        result["scan"] = scan
        result["failures"] = result["failures"] + scan["failures"]
        result["ok"] = result["ok"] and scan["ok"]
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    elif result["ok"]:
        print(f"driver_core canon holds: home {CANON_HOME_REPOSITORY} "
              f"{CANON_HOME_PATH}, version {result['package_version']}, "
              f"retired upstream {RETIRED_REPOSITORY} at "
              f"{result['retired_upstream']['final_commit']}")
        if args.scan:
            print(f"surfaces floor holds: {len(result['scan']['surfaces'])} "
                  f"declared surfaces name no non-canonical code home")
    else:
        for failure in result["failures"]:
            print(f"canon failure: {failure}", file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
