#!/usr/bin/env python
"""Fill the landing report's suite-result placeholder with the measured run."""
import pathlib
import sys

NEW = (
    "`python -m pytest tests/ -q` at `38f3bf992bd0499e245128e6fcf4fe9eb08fe6da`, in a clean "
    "detached worktree checked out to that exact commit: **9012 passed, 89 skipped, 0 failed, "
    "1385 subtests passed in 660s** (11:00), exit 0. The two warnings are pytest's own "
    "resource/thread warnings, not failures; the 89 skips are the suite's markers."
    "\n\n"
    "Two named defects are carried, not waived: the `test_ledger_sweep_336` timer-thread "
    "intermittence and the `BusyLaneDeferral` order-leak are still in this suite, and this run "
    "did not shake them into failure - which is evidence of today's behavior, not proof they "
    "are cured. They stay 5b / Gate Two items."
)


def main() -> int:
    path = pathlib.Path("tmp/295-landing-report-953-965-967.md")
    body = path.read_text(encoding="utf-8")
    if body.count("FULL_SUITE_PLACEHOLDER") != 1:
        print("REFUSED: placeholder count", body.count("FULL_SUITE_PLACEHOLDER"))
        return 1
    path.write_text(body.replace("FULL_SUITE_PLACEHOLDER", NEW), encoding="utf-8")
    print("filled bytes=", len(path.read_bytes()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
