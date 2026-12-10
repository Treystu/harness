"""Arm the launch-boundary identity gate for a test process.

The MCP server refuses every driver/worker act on an unpinned runtime
(``driver_core/runtime_identity.py``). A test that exercises such an act must
therefore declare the runtime it is testing, exactly as production must -- the
gate is not turned off for tests, it is given the truth about the checkout the
tests run from: HEAD as the commit, and the digest of the working tree.

Without ``git`` the helper leaves the gate unarmed and the acts refuse, which
is the correct fail-closed behaviour rather than a silent pass.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path

from driver_core import runtime_identity

_ARMED = None


def arm_working_checkout():
    """Declare this checkout's identity; return the pin path or ``""``."""
    global _ARMED
    if _ARMED is not None:
        return _ARMED
    declared = os.environ.get(runtime_identity.PIN_ENV, "").strip()
    if declared:
        _ARMED = declared
        return _ARMED
    root = Path(__file__).resolve().parent.parent
    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(root), capture_output=True,
            text=True, timeout=10, check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        head = ""
    if not head:
        _ARMED = ""
        return _ARMED
    from harness import __version__
    pin = {
        "sha": head,
        "manifest_digest": runtime_identity.manifest_digest(root),
        "package": "sovereign-harness",
        "version": __version__,
        "code_root": str(root),
    }
    directory = tempfile.mkdtemp(prefix="harness-runtime-pin-")
    path = Path(directory) / "pin.json"
    path.write_text(json.dumps(pin, indent=2), encoding="utf-8")
    os.environ[runtime_identity.PIN_ENV] = str(path)
    _ARMED = str(path)
    return _ARMED
