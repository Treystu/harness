"""Issue #1118: the web-research loop defects (D1-D7) and the
capability-denial extension (P2/P3).

Each test pins one cured behavior; the defect-side expectations were
verified to fail on the pristine pin tree (3787c2f3) before the cure.
Hermetic throughout: stubbed reviewers, searches and fetches only.
"""
import unittest

from harness.web import apply_result_review


class _StubReviewer:
    """Duck-typed result reviewer: the admission rule is what is pinned."""

    keyed = True

    def __init__(self, verdicts, *, outage=False):
        self.verdicts = verdicts
        self.outage = outage
        self.calls = 0

    def evaluate_result_relevance(self, prompt, results, *, site, task_id):
        self.calls += 1
        if self.outage:
            return None, {"results": [], "outage": True,
                          "outage_reason": "stub outage", "cost": 0.0}
        return None, {"results": [
            {"verdict": v, "probability": 0.9 if v == "relevant" else 0.1,
             "reason": "stub"} for v in self.verdicts], "cost": 0.0}


def _search_sources(n=3):
    return [{"kind": "search", "ok": True, "evidence": "snippet",
             "url": f"https://a.test/{i}", "title": f"result {i}",
             "text": f"snippet {i}"} for i in range(n)]


class AllExcludedMarkerTests(unittest.TestCase):
    """D1: admission keeping 0 of N is a visible state, not an empty list."""

    def test_all_excluded_returns_a_marker_naming_the_found_set(self):
        policy = _StubReviewer(["rejected", "uncertain", "rejected"])
        out = apply_result_review("prompt", _search_sources(3), policy,
                                  site="web-results", task_id="t")
        self.assertEqual([s for s in out if s.get("ok")], [])
        markers = [s for s in out if s.get("review") == "all_excluded"]
        self.assertEqual(len(markers), 1)
        marker = markers[0]
        self.assertEqual(marker["gathered"], 3)
        self.assertEqual(marker["excluded"], 3)
        self.assertEqual([f["url"] for f in marker["found"]],
                         ["https://a.test/0", "https://a.test/1",
                          "https://a.test/2"])
        self.assertIn("admitted 0", marker["note"])

    def test_one_admission_means_no_marker(self):
        policy = _StubReviewer(["rejected", "relevant", "uncertain"])
        out = apply_result_review("prompt", _search_sources(3), policy,
                                  site="web-results", task_id="t")
        self.assertEqual(len([s for s in out if s.get("ok")]), 1)
        self.assertEqual(
            [s for s in out if s.get("review") == "all_excluded"], [])

    def test_an_outage_keeps_its_own_marker_not_the_all_excluded_one(self):
        policy = _StubReviewer([], outage=True)
        out = apply_result_review("prompt", _search_sources(2), policy,
                                  site="web-results", task_id="t")
        self.assertEqual([s for s in out if s.get("review") == "outage"],
                         [out[-1]])
        self.assertEqual(
            [s for s in out if s.get("review") == "all_excluded"], [])


if __name__ == "__main__":
    unittest.main()
