"""The active-session helper's route grammar, pinned against its shapes.

``scripts/windows_freebuff_active_session.ps1`` is the route grammar's
home: it reads the active FreeBuff document's own URL and exposes the
session identifier only when the URL is one of the declared route
shapes. Gate Two's Verify reads those identifiers; when the app moved
to publishing the query form (``https://freebuff.com/?thread=<uuid>``)
the helper's path-only grammar returned nothing and Verify fell back
to selection.

These tests extract the two patterns from the shipped helper itself --
the grammar under test is the artifact's, not a mirror kept in this
file -- and evaluate them the way PowerShell's ``-match`` does
(unanchored search, case-insensitive) against the commissioned shapes:
the path form matches, the query form matches, and the non-UUID and
wrong-parameter shapes still refuse.
"""

import re
import unittest
from pathlib import Path

HELPER = (Path(__file__).resolve().parent.parent
          / "scripts" / "windows_freebuff_active_session.ps1")

UUID = "2ae32937-1234-4abc-8def-0123456789ab"


def _shipped_pattern(variable):
    source = HELPER.read_text(encoding="utf-8")
    match = re.search(
        r"\$url\." + variable + r" -match '([^']+)'", source)
    if match is None:
        raise AssertionError(
            f"the shipped helper carries no -match pattern on "
            f"$url.{variable}; the route grammar is not findable in "
            f"the artifact it belongs to")
    return re.compile(match.group(1), re.IGNORECASE)


class ActiveSessionRouteGrammarTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.path_pattern = _shipped_pattern("AbsolutePath")
        cls.query_pattern = _shipped_pattern("Query")

    def test_the_path_form_matches(self):
        for path in (f"/c/{UUID}", f"/chat/{UUID}", f"/chats/{UUID}",
                     f"/session/{UUID}", f"/sessions/{UUID}",
                     f"/c/{UUID}/"):
            with self.subTest(path=path):
                match = self.path_pattern.search(path)
                self.assertIsNotNone(match)
                self.assertEqual(match.group(1).lower(), UUID)

    def test_the_query_form_matches(self):
        match = self.query_pattern.search(f"?thread={UUID}")
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1).lower(), UUID)

    def test_a_non_uuid_thread_value_refuses(self):
        for query in ("?thread=not-a-uuid",
                      "?thread=2ae32937",
                      f"?thread={UUID}extra",
                      "?thread="):
            with self.subTest(query=query):
                self.assertIsNone(self.query_pattern.search(query))

    def test_a_wrong_parameter_refuses(self):
        for query in (f"?session={UUID}", f"?c={UUID}",
                      f"?id={UUID}"):
            with self.subTest(query=query):
                self.assertIsNone(self.query_pattern.search(query))

    def test_thread_beside_another_parameter_refuses(self):
        for query in (f"?thread={UUID}&other=1",
                      f"?other=1&thread={UUID}"):
            with self.subTest(query=query):
                self.assertIsNone(self.query_pattern.search(query))

    def test_a_non_uuid_path_refuses(self):
        for path in ("/c/not-a-uuid", "/c/2ae32937",
                     f"/settings/{UUID}"):
            with self.subTest(path=path):
                self.assertIsNone(self.path_pattern.search(path))


if __name__ == "__main__":
    unittest.main()
