"""One admission rule for every driver surface: a pin is a published main commit.

Measured 2026-12-02: the watcher's worktree gate compared HEAD with its own
upstream, so a cure branch was its own upstream and the unmerged ``daefde35`` was
admitted - the R13 class. The scheduled wrapper, the watcher, the ctl adoption and
the mission variants each carried a variant of the ancestor test, so they could
disagree about the same checkout. This module owns the rule once:

* ``checkout`` - the commit the worktree has checked out;
* ``published`` - the commit ``origin/main`` names;
* ``admitted`` - ``checkout`` is contained in ``origin/main``;
* ``reason`` - why admission was refused, by name, when it was.

A stale ``origin/main`` ref is not evidence of unreachability (measured
2026-11-25), so a refusal pays for one targeted fetch and one re-test; the common
path never touches the network.
"""
from __future__ import annotations

from . import osal

#: The only branch a pin may come from.
PUBLISHED_REF = "origin/main"


def _git(root, *args, timeout=10):
    """Run one git command in ``root``; ``None`` when it cannot answer.

    The child is launched through :func:`driver_core.osal.run`, the package's
    only OS boundary, so this module stays free of subprocess and platform
    probes (tests/test_driver_core/test_declarations.py enforces that).
    """
    done = osal.run(["git", "-C", str(root), *args], timeout=timeout)
    if not done.ok:
        return None
    return done.stdout.strip()


def checkout_sha(root):
    """The commit checked out in ``root``, or ``''``."""
    return _git(root, "rev-parse", "HEAD") or ""


def published_sha(root):
    """The commit ``origin/main`` names in ``root``, or ``''``."""
    return _git(root, "rev-parse", PUBLISHED_REF) or ""


def is_ancestor(root, sha, base=PUBLISHED_REF):
    """True when ``sha`` is contained in ``base``."""
    if not sha:
        return False
    return _git(root, "merge-base", "--is-ancestor", sha, base) is not None


def lands_on_main(root, sha, *, fetch=True):
    """True when ``sha`` is a published main commit.

    The cheap ancestor test runs first; only a refusal pays for one targeted
    fetch, which repairs a stale remote-tracking ref.
    """
    if not sha:
        return False
    if is_ancestor(root, sha):
        return True
    if not fetch:
        return False
    _git(root, "fetch", "--quiet", "--no-tags", "origin", "main", timeout=60)
    return is_ancestor(root, sha)


def admit(root):
    """The admission verdict for the checkout in ``root``."""
    checkout = checkout_sha(root)
    published = published_sha(root)
    admitted = bool(checkout) and lands_on_main(root, checkout)
    reason = ""
    if not admitted:
        reason = (f"HEAD {checkout[:12] or '(unreadable)'} is not published on "
                  f"{PUBLISHED_REF}")
    return {
        "checkout": checkout,
        "published": published,
        "admitted": admitted,
        "reason": reason,
    }


def sha_report(*, checkout="", installed="", executing=""):
    """The three SHAs, reported separately and never conflated.

    ``checkout`` is what the worktree has, ``installed`` is what the runtime home
    recorded at install time, and ``executing`` is what the running process
    imported. They are equal only when the pin is adopted and the checkout is the
    pin, so one field can never stand in for the other two.
    """
    checkout = str(checkout or "")
    installed = str(installed or "")
    executing = str(executing or "")
    return {
        "checkout": checkout,
        "installed": installed,
        "executing": executing,
        "consistent": bool(checkout) and checkout == installed == executing,
    }
