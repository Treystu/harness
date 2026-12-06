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


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Fail when driver_core's canon marker drifts.")
    parser.add_argument("--marker", default=str(DEFAULT_MARKER))
    parser.add_argument("--package", default=str(DEFAULT_PACKAGE))
    parser.add_argument("--json", action="store_true",
                        help="print the machine-readable result")
    args = parser.parse_args(argv)
    result = check_canon(marker_path=Path(args.marker),
                         package_path=Path(args.package))
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    elif result["ok"]:
        print(f"driver_core canon holds: home {CANON_HOME_REPOSITORY} "
              f"{CANON_HOME_PATH}, version {result['package_version']}, "
              f"retired upstream {RETIRED_REPOSITORY} at "
              f"{result['retired_upstream']['final_commit']}")
    else:
        for failure in result["failures"]:
            print(f"canon failure: {failure}", file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
