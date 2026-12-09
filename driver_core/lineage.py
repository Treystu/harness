"""Creation-time pid-reuse guard for the runner descendant census.

A pid is a number the operating system reuses. The census a termination walk is
built from joins rows by parent pid, so a recycled pid can attach a process to a
runner it never descended from -- and a stop built on that row reaches a process
the runner does not own. Creation time settles it: a process that already existed
before its supposed parent was created did not descend from it, whatever its
current PPID row says.

This module owns that rule so it can be named, tested and reported. It is pure:
no platform call, no clock read. Identities are the tokens
:func:`driver_core.osal.process_identity` returns.

* ``windows:<FILETIME>`` -- 100 ns ticks since 1601-01-01; one clock.
* ``linux:<boot-id>:<starttime>`` -- ticks since boot; one clock per boot.

Two tokens from different clocks are not comparable. That case is reported as
unknown, never assumed to be safe and never assumed to be a reuse.
"""
from __future__ import annotations

DESCENDANT = "descendant"
RECYCLED = "recycled"
UNKNOWN = "unknown"


def creation_point(identity):
    """Split an identity token into ``(clock, counter)``, or None when unreadable.

    None means "this census cannot say", which is distinct from "these times
    disagree". A caller must report None as uncertainty, never as a pass.
    """
    if not isinstance(identity, str) or not identity:
        return None
    head, sep, tail = identity.rpartition(":")
    if not sep or not head or not tail.isdigit():
        return None
    return head, int(tail)


def judge(parent_identity, child_identity):
    """Decide whether a candidate child lies inside its parent's lifetime.

    Returns ``(decision, reason)``:

    * :data:`DESCENDANT` -- the child was created at or after the parent, so it
      can have descended from it. The boundary is inclusive: a process created in
      the same tick as its parent is admitted, because the census cannot separate
      them and the parent was already alive.
    * :data:`RECYCLED` -- the child predates the parent. The pid or the PPID row
      was reused, and the row must not join the lineage.
    * :data:`UNKNOWN` -- a token is missing, unreadable, or from another clock.
      The census cannot prove descent, so the reason says which.
    """
    parent = creation_point(parent_identity)
    child = creation_point(child_identity)
    if parent is None:
        return UNKNOWN, "parent creation time unreadable"
    if child is None:
        return UNKNOWN, "child creation time unreadable"
    if parent[0] != child[0]:
        return UNKNOWN, "creation clocks differ (%s vs %s)" % (parent[0], child[0])
    if child[1] < parent[1]:
        return RECYCLED, (
            "child was created %d units before its parent; a recycled pid cannot "
            "join the lineage" % (parent[1] - child[1]))
    return DESCENDANT, ""
