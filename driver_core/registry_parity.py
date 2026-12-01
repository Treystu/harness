"""Registry parity: the declared vocabulary and the handler table must agree.

Two registries describe the same fact in two places:

* ``driver_core/actions.py`` -- ``DEFAULT_VOCABULARY``, what the driver may
  *name* (an action is ``read_only``, ``mutating`` or ``irreversible``, and
  carries the executor name it resolves to);
* ``driver_core/executor_registry.py`` -- ``WRITE_EXECUTORS`` (:162), the
  handlers this package can actually *do* for the write classes.

Nothing compared them, so a declared write action with no handler would resolve,
pass the consent gate, and fail at execution time with "no executor" -- and a
handler with no declared action would be unreachable code that no test could
name. Today the two agree exactly (9 declared write executors, 9 handlers), which
is precisely why a guard is needed: agreement is currently a coincidence of
review, not a checked invariant.

The comparison is read-only and scoped to the write classes, because read-only
actions are built in and are not part of the write capability gate.
"""

from __future__ import annotations

from .actions import IRREVERSIBLE, MUTATING
from .executor_registry import WRITE_EXECUTORS

#: The classes whose actions need a registered write executor.
WRITE_CLASSES = (MUTATING, IRREVERSIBLE)


def declared_write_executors(vocabulary):
    """The executor names the vocabulary declares for its write-class actions."""
    return {action.executor for action in vocabulary
            if action.action_class in WRITE_CLASSES}


def parity_gaps(vocabulary, handlers=None):
    """Where the declared vocabulary and the handler table disagree.

    Returns ``declared_unhandled`` (named, trusted, not implemented) and
    ``handled_undeclared`` (implemented, unreachable by any declared action),
    both sorted so a receipt reads the same twice. ``clean`` is the single
    predicate a gate should read.
    """
    table = WRITE_EXECUTORS if handlers is None else handlers
    declared = declared_write_executors(vocabulary)
    handled = set(table)
    declared_unhandled = sorted(declared - handled)
    handled_undeclared = sorted(handled - declared)
    return {
        "declared_unhandled": declared_unhandled,
        "handled_undeclared": handled_undeclared,
        "clean": not declared_unhandled and not handled_undeclared,
    }


def require_parity(vocabulary, handlers=None):
    """Refuse by name when the registries drift, rather than at execution time."""
    gaps = parity_gaps(vocabulary, handlers)
    if not gaps["clean"]:
        raise AssertionError(
            "declared vocabulary and executor registry disagree: "
            f"declared-but-unhandled={gaps['declared_unhandled']} "
            f"handled-but-undeclared={gaps['handled_undeclared']}")
    return gaps
