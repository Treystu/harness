"""Target file for live paid apply-ladder dogfood (harness-owned, not SCMessenger)."""


def add(a, b):
    return a - b  # BUG: should be +
