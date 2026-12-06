"""One resolver for the session registry: env, then pinned home, then installed.

Measured 2026-12-06 (K6b): two writers, two files. The pinned watch wrote
``~/.harness/driver-watch/runtime/session-registry.json``; the dispatch, running
from the driver checkout with no pinned home, wrote
``~/.harness/driver-watch/session-registry.json``. The two disagreed - 5 lanes
against 3, and two dispatch pointers nulled in the root copy that the runtime copy
recorded - so a claim read a different answer depending on which process asked.

The runtime copy is the authoritative one (gate c.7463072615), and this module is
the single resolver both processes import. Reverting to a private resolver in
either module reintroduces the split brain, so the watch cannot go back to
resolving the root copy from ``DEFAULT_CONTROL_PATH``.

Order, and why:

* ``HARNESS_SESSION_REGISTRY`` - an explicit address wins, so a test or a second
  install can point at its own file without touching the installed one;
* ``HARNESS_DRIVER_RUNTIME_ROOT`` - a pinned home's parent is the runtime
  directory, which is where the authoritative copy lives;
* the installed runtime copy - stable from every process, including a dispatch
  that runs from a checkout where no pin is set.
"""
from __future__ import annotations

import os
from pathlib import Path

FILENAME = "session-registry.json"


def installed_path() -> Path:
    """The authoritative registry as installed on this host."""
    return Path.home() / ".harness" / "driver-watch" / "runtime" / FILENAME


def registry_path() -> Path:
    """Resolve the registry every session reader and writer must share."""
    override = os.environ.get("HARNESS_SESSION_REGISTRY", "").strip()
    if override:
        return Path(override)
    pinned = os.environ.get("HARNESS_DRIVER_RUNTIME_ROOT", "").strip()
    if pinned:
        return Path(pinned).parent / FILENAME
    return installed_path()
