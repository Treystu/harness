"""Opt-in faulthandler: a native hang or crash leaves a traceback behind.

The driver's worst failure this month was a tick that held ``watch.lock`` for 53
minutes with nothing written and ``consecutive_failures`` still 0. A Python
traceback dump at the point of the hang would have named the frame in seconds;
``faulthandler`` existed nowhere in the tree (zero hits), so there was nothing
to read.

This module is **opt-in and inert by default**. With ``HARNESS_FAULTHANDLER``
unset -- the state every existing run is in -- :func:`enable_if_requested`
returns ``False`` and touches no interpreter state, so behaviour is byte-identical
to before. With it set it enables the dump, and with a numeric value it also
schedules a repeating dump at that interval, which is what turns a silent hang
into evidence.

Any process that wants the dump calls this once at start-up; nothing calls it
implicitly, and no existing entry point is modified here.
"""

from __future__ import annotations

import faulthandler
import os
import sys

#: The variable that requests the dump. Unset means "do nothing".
FAULTHANDLER_ENV = "HARNESS_FAULTHANDLER"

_FALSE = ("", "0", "false", "no", "off")
_TRUE = ("1", "true", "yes", "on")


def requested():
    """The raw request, stripped and lower-cased; empty when unset."""
    return os.environ.get(FAULTHANDLER_ENV, "").strip().lower()


def dump_interval_seconds():
    """The repeating dump interval, or ``None`` for "only on a fatal signal".

    A truthy non-numeric value enables the dumpless signal handler and schedules
    nothing: a typo in an environment variable must not become a traceback storm.
    """
    raw = requested()
    if raw in _FALSE or raw in _TRUE:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value > 0 else None


def enable_if_requested(stream=None):
    """Enable the dump only when asked. Returns whether it is now enabled."""
    raw = requested()
    if raw in _FALSE:
        return False
    if raw not in _TRUE:
        try:
            if not float(raw) > 0:
                return False
        except ValueError:
            # A non-numeric, non-boolean value is not a request.
            return False
    faulthandler.enable(file=stream or sys.stderr)
    interval = dump_interval_seconds()
    if interval is not None:
        faulthandler.dump_traceback_later(interval, repeat=True,
                                          file=stream or sys.stderr)
    return True
