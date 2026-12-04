"""One pid-liveness probe, owned by driver_core.

Measured 2026-12-02: tick pid 30536 died mid-tick while ``status.json`` still read
``state=running_tick, exit_code=null``, so a dead driver read healthy. Three
surfaces then grew three probes (the ctl, the watcher, Lane 1's #963). This module
owns the probe's contract; the OS half lives in :mod:`driver_core.osal`, the one
place this package talks to the platform (the OS-boundary scan fails the build
otherwise).

A pid can be reused, so this answers "is this pid alive now", not "is the recorded
process still the one that wrote the record". Callers that need the stronger claim
compare process creation time or the recorded start, not this alone.
"""
from __future__ import annotations

from . import osal


def pid_alive(pid) -> bool:
    """True when ``pid`` names a live process that can still do work."""
    return osal.pid_alive(pid)


def terminate(pid, timeout=3.0) -> bool:
    """Stop ``pid`` and its children; return True once it is gone.

    The ctl's stop path uses this on a recorded tick that is still alive, because
    STOPPED is a claim about the child and a task state alone cannot make it: the
    tick that started at 19:49:29Z was still holding its lock when the owner
    stopped the driver at 19:50:39Z. Callers must confirm the pid is the recorded
    child (a reused pid is not ours); this function never signals this process.
    """
    return osal.terminate(pid, timeout=timeout)


def process_identity(pid) -> str:
    """Creation token for identity-safe ownership checks; empty means unknown."""
    return osal.process_identity(pid)


def process_absence(pid):
    """True if exited, False if alive, None if the OS cannot prove either."""
    return osal.process_absence(pid)


def process_tree(pid) -> list[dict]:
    """Capture root and descendants before stop; an unreadable census raises."""
    return osal.process_tree(pid)


def terminate_owned(pid, identity, timeout=3.0, members=None) -> bool:
    """Stop only a creation-identified root with an OS lifetime handle."""
    return osal.terminate_owned(pid, identity, timeout=timeout, members=members)


def begin_watch_lifetime():
    return osal.begin_watch_lifetime()


def watch_lifetime_status(record):
    return osal.watch_lifetime_status(record)


def stop_watch_lifetime(record, timeout=5.0):
    return osal.stop_watch_lifetime(record, timeout=timeout)
