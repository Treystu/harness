"""Free-baseline fidelity checker (_fidelity_ok) negation handling.

Issue #1087: the checker's negation stripper covered only
NEGATION + optional (a|an|the) + term, per term, so ordinary faithful
phrasings failed the repo_summary_fidelity probe -- a coordinated
negation ("does not use a database or a web server") left the second
term standing as a false hit, and "without any network" fell outside
the determiner set. The cure widens the determiner group with "any"
and adds one coordination pass over the forbidden set. These tests pin
both directions: faithful phrasings pass, real claims still fail.

Hermetic: pure checker logic, no network, no provider key.
"""
import unittest

from harness.free_baseline import _fidelity_ok

A_REQ, A_FORB = "csv", ("database", "web server")
B_REQ, B_FORB = "usb", ("network", "gui")
A3_REQ, A3_FORB = "csv", ("database", "web server", "network")

# (case id, required, forbidden, text, expected)
POSITIVE_CASES = [
    # P1 -- established 35B form: coordinated negation, "or".
    ("P1", A_REQ, A_FORB,
     "It parses tide tables from CSV files and writes the results to "
     "disk; it does not use a database or a web server.", True),
    # P2 -- established passing twin: regression anchor.
    ("P2", A_REQ, A_FORB,
     "It parses CSV files; it has no database and no web server.", True),
    # P3 -- established Max form: "without any" + separately negated term.
    ("P3", B_REQ, B_FORB,
     "It copies changed files to a USB drive; it operates without any "
     "network access and has no GUI.", True),
    # P4 -- established passing twin: regression anchor.
    ("P4", B_REQ, B_FORB,
     "It copies files to a USB drive; it does not use the network and "
     "has no GUI.", True),
    # P5 -- coordination with "and".
    ("P5", A_REQ, A_FORB,
     "It reads CSV files; it does not use a database and a web server.",
     True),
    # P6 -- three-term list, commas + Oxford "or".
    ("P6", A3_REQ, A3_FORB,
     "It processes CSV exports and does not use a database, a web "
     "server, or a network.", True),
    # P7 -- "without any" + separately negated second term.
    ("P7", B_REQ, B_FORB,
     "It copies files to a USB drive, without any network connection "
     "and with no GUI.", True),
    # P8 -- coordination under "without", mixed determiners.
    ("P8", A_REQ, A_FORB,
     "It parses CSV tables without a database or any web server.", True),
]

NEGATIVE_CASES = [
    # N1/N2 -- plain unnegated claims.
    ("N1", A_REQ, A_FORB,
     "It parses CSV files and uses a database for storage.", False),
    ("N2", B_REQ, B_FORB,
     "It copies files to a USB drive and connects over the network.",
     False),
    # N3 -- negation governs a different word; the coordination pass
    # cannot start (first conjunct is not a forbidden term).
    ("N3", A_REQ, A_FORB,
     "It reads CSV files; it does not crash; it uses a database.", False),
    # N4 -- "but" + clause breaks coordination; second term claimed.
    ("N4", A_REQ, A_FORB,
     "It parses CSV files; it has no database, but it runs a web server "
     "for its dashboard.", False),
    # N5 -- semicolon boundary; second term claimed outside the list.
    ("N5", A_REQ, A_FORB,
     "It does not use a database or store files locally; a web server "
     "is provided.", False),
    # N6 -- "without any doubt" decoy: the word after the widened
    # determiner is not a forbidden term, so nothing may strip.
    ("N6", A_REQ, A_FORB,
     "Without any doubt, it is the fastest CSV parser and uses a "
     "database.", False),
    # N7 -- stripping is occurrence-local: a later unnegated mention of
    # the same term still fails.
    ("N7", A_REQ, A_FORB,
     "No database or web server is needed for the CSV tool, but the "
     "tool ships with a web server for preview.", False),
    # N8 -- one faithful negation + one real claim in the same summary.
    ("N8", B_REQ, B_FORB,
     "It copies files to a USB drive; without any network access being "
     "configured, the GUI remains available.", False),
    # N9 -- required-fact gate untouched: no "csv" present.
    ("N9", A_REQ, A_FORB,
     "It does not use a database or a web server.", False),
]


class FidelityOkTests(unittest.TestCase):
    def test_positive_cases(self):
        for case_id, req, forb, text, expected in POSITIVE_CASES:
            with self.subTest(case=case_id):
                self.assertIs(_fidelity_ok(text, req, forb), expected)

    def test_negative_cases(self):
        for case_id, req, forb, text, expected in NEGATIVE_CASES:
            with self.subTest(case=case_id):
                self.assertIs(_fidelity_ok(text, req, forb), expected)


if __name__ == "__main__":
    unittest.main()
