"""Retired name, kept as a delegating shim for the CI wiring.

This file was the drift check that pinned the vendored driver_core
against the standalone Treystu/driver-core repository. That check's
world is retired: driver_core/'s canonical home is this repository
(Segmentation RCA, 2026-12-05) and the enforcement is the canon check
in ``scripts/check_driver_core_canon.py``.

The checkout-hygiene step in ``.github/workflows/ci.yml`` still names
this path (with ``--remote``) because this seat's API token cannot
write workflow files. The shim accepts the legacy invocation --
``--remote`` included, though no remote exists anymore -- and
delegates to the canon check, so the wiring keeps working and there
is exactly one implementation. When a workflows-permitted change next
touches ci.yml, the step should call the canon check directly and
this shim should be deleted.
"""
import sys

try:
    from scripts.check_driver_core_canon import main as _canon_main
except ImportError:  # running as `python scripts/<this file>` by path
    from check_driver_core_canon import main as _canon_main


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    argv = [arg for arg in argv if arg != "--remote"]
    return _canon_main(argv)


if __name__ == "__main__":
    sys.exit(main())
