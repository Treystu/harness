"""Pinning tests for results._http_error (patch 2 of the Tinsel eval).

Providers return the error field in three shapes: a dict with a message,
a plain string (e.g. Kilo's {"error": "invalid_token"}), or nothing
useful at all. The string shape used to crash the formatter
(``str has no .get``), which masked the real HTTP error and aborted
failover. Every shape must render, always carrying the status prefix
that terminal-saturation detection reads.
"""
import unittest

from harness.results import _http_error


class HttpErrorShapeTests(unittest.TestCase):
    def test_dict_error_uses_its_message(self):
        out = _http_error(429, {"error": {"message": "Rate limit exceeded"}})
        self.assertEqual(out, "HTTP 429: Rate limit exceeded")

    def test_string_error_renders_without_throwing(self):
        out = _http_error(401, {"error": "invalid_token"})
        self.assertEqual(out, "HTTP 401: invalid_token")

    def test_missing_error_falls_back_to_body(self):
        out = _http_error(500, {"detail": "boom"})
        self.assertTrue(out.startswith("HTTP 500: "))
        self.assertIn("boom", out)

    def test_non_dict_body_renders(self):
        self.assertEqual(_http_error(502, "bad gateway"), "HTTP 502: bad gateway")
        self.assertEqual(_http_error(503, None), "HTTP 503: None")


if __name__ == "__main__":
    unittest.main()
