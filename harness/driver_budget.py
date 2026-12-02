"""The one place that knows the tick envelope's name, parse and defaults.

D-CONST: ``HARNESS_DRIVER_TICK_ENVELOPE`` was read in two modules with two
different fallbacks -- ``harness/laptop_driver_ctl.py`` fell back to ``1020``
and ``scripts/windows_freebuff_watch.py`` fell back to ``1200`` -- so "the tick
envelope" had two answers that agreed only while the launcher had already
written the variable into the environment.

This module is the single source of truth for the *name*, the *parse* and the
declared fallbacks. It deliberately does **not** collapse the two fallbacks into
one: at runtime they never disagree (the controller ``setdefault``\\ s ``1020``
before it starts the watch), and changing the watch's standalone fallback would
re-tune a bound rather than single-source it. What is unified is the meaning;
each fallback stays the number it has always been, declared once, here.
"""

from __future__ import annotations

import os

#: The environment variable both the controller and the watch read.
TICK_ENVELOPE_ENV = "HARNESS_DRIVER_TICK_ENVELOPE"

#: The controller's fallback, and the value it publishes to its children.
DEFAULT_TICK_ENVELOPE_SECONDS = 1020.0

#: The watch's standalone fallback, used only when nothing launched it with the
#: variable already set. Kept at its historical value: re-tuning it is a
#: different decision from single-sourcing it.
STANDALONE_WATCH_FALLBACK_SECONDS = 1200.0


def tick_envelope_seconds(fallback=DEFAULT_TICK_ENVELOPE_SECONDS):
    """The configured tick envelope, or ``fallback`` when it is not set.

    Parsing is exactly what the two call sites did inline -- ``float(env or
    fallback)`` -- including its refusal to accept a non-numeric value: a
    malformed envelope is a configuration error, not something to quietly
    replace with a default.
    """
    raw = os.environ.get(TICK_ENVELOPE_ENV, "")
    return float(raw or fallback)
