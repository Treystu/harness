"""Issue #1148 (from the T9 live proof at dece0b97): apply-seat
reasoning-only stall.

Live shape (palindrome leg, apply task 528c3be8): the node's informed
ladder was the 3-rung scout ladder [gemma-4-31b-it:free,
gemma-4-26b-a4b-it:free, openrouter/free] (sliding_scale RUNG_0,
threaded by waist.node_apply_kwargs). The walk rotated 429 -> 429 ->
reasoning-only and then ended: _candidate_models confined the walk to
the informed ladder, so the seat's own apply pool (the nemotron pair
and the T6 direct ids the sibling nodes carried) was never a candidate
source. _attempt_round returned model_used=None, the round closed
api_error, and the leg died with no artifact. The orchestrator then
degraded rounds 2-3 to the bare filename: the completion nouls'
remaining for a missing artifact is the artifact's path
("palindrome.py"), and _next_round_goal returned that quoteless
candidate verbatim as the next round's goal.

Cures pinned here:
1. The run's candidate ladder is composed as the request's ordered
   ladder first, then the router's apply pool members not already in
   it (the #1145 one-ladder-owner shape). A reasoning-only response is
   an unusable attempt -- ledgered "no usable content" -- and the walk
   rotates to the next candidate, across the ladder boundary, within
   the same run.
2. _next_round_goal fail-safes: a candidate that is only a bare
   filename (or a list of them) never becomes the next goal; the
   original goal governs.
"""
import unittest

from tests._applyfixture import ApplyFixture, CHANGED, scripted_run
from tests._fake import m, comp

SCOUT = [
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "openrouter/free",
]
SEAT_POOL = SCOUT[:2] + [
    "nvidia/nemotron-3.5-lightning:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "openrouter/free",
]
RATE_LIMITED = (429, {"error": {"message": "rate limited"}})
REASONING_ONLY = comp(None, reasoning="I think a check would be...")


def _attempted_models(fake):
    return [post[2].get("model").replace(":floor", "")
            for post in fake.chat_posts()]


class ReasoningOnlyCrossesTheLadderBoundaryTests(ApplyFixture):
    """A reasoning-only response on the informed ladder's rung is an
    unusable attempt: the walk rotates into the seat pool and the leg
    completes there."""

    def test_reasoning_only_first_candidate_second_candidate_serves(self):
        """The brief's exact shape: the informed ladder's only rung
        returns reasoning-only; the next candidate -- reachable only
        through the seat pool -- serves and the leg completes."""
        p = self.make_file()
        fake, _, ledger, engine = self.make_env(
            models=[m(x) for x in SEAT_POOL],
            posts=[REASONING_ONLY, comp(CHANGED)],
            run=scripted_run([(0, "")]),
            router_kw={"apply_pool": list(SEAT_POOL)})
        result = engine.apply_edit(
            task_id="t1", file_path=p, instruction="change",
            verify_cmd="check", require_consent=False,
            model=SCOUT[0], apply_pool=[SCOUT[0]])
        self.assertEqual(result["status"], "ok")
        self.assertEqual(_attempted_models(fake),
                         [SCOUT[0], SCOUT[1]])
        with open(p, encoding="utf-8") as f:
            self.assertEqual(f.read(), CHANGED)
        # The reasoning-only attempt is ledgered as an unusable
        # attempt, never as content.
        unusable = [e for e in ledger.entries()
                    if e.get("event") == "model_result"
                    and e.get("reason") == "no usable content"]
        self.assertEqual(len(unusable), 1)
        self.assertEqual(unusable[0]["model"], SCOUT[0])

    def test_scout_ladder_exhaustion_continues_into_the_pool(self):
        """The live palindrome shape: 429, 429, reasoning-only across
        the scout ladder's rungs; the walk continues past the ladder
        and the leg lands on a later rung."""
        p = self.make_file()
        fake, _, ledger, engine = self.make_env(
            models=[m(x) for x in SEAT_POOL],
            posts=[RATE_LIMITED, RATE_LIMITED, REASONING_ONLY,
                   comp(CHANGED)],
            run=scripted_run([(0, "")]),
            router_kw={"apply_pool": list(SEAT_POOL)})
        result = engine.apply_edit(
            task_id="t1", file_path=p, instruction="change",
            verify_cmd="check", require_consent=False,
            model=SCOUT[0], apply_pool=list(SCOUT))
        self.assertEqual(result["status"], "ok")
        attempted = _attempted_models(fake)
        self.assertEqual(attempted[:2], SCOUT[:2])
        self.assertEqual(len(set(attempted)), 4)
        with open(p, encoding="utf-8") as f:
            self.assertEqual(f.read(), CHANGED)
        unusable = [e for e in ledger.entries()
                    if e.get("event") == "model_result"
                    and e.get("reason") == "no usable content"]
        self.assertEqual(len(unusable), 1)

    def test_healthy_first_candidate_is_untouched(self):
        """The extension adds rungs only behind the informed ladder: a
        serving first candidate sees no extra calls."""
        p = self.make_file()
        fake, _, _, engine = self.make_env(
            models=[m(x) for x in SEAT_POOL],
            posts=[comp(CHANGED)],
            run=scripted_run([(0, "")]),
            router_kw={"apply_pool": list(SEAT_POOL)})
        result = engine.apply_edit(
            task_id="t1", file_path=p, instruction="change",
            verify_cmd="check", require_consent=False,
            model=SCOUT[0], apply_pool=list(SCOUT))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(_attempted_models(fake), [SCOUT[0]])


class NextRoundGoalFilenameFailSafeTests(unittest.TestCase):
    """The completion nouls' remaining for a missing artifact is the
    artifact's path; that bare filename must never become the next
    round's goal."""

    GOAL = ("Create a file palindrome.py with a function "
            "is_palindrome(s) that returns True when s reads the same "
            "forwards and backwards ignoring case, and print "
            "is_palindrome('Racecar') when run as a script")

    def test_a_bare_filename_candidate_keeps_the_goal(self):
        from harness.orchestrator import _next_round_goal
        self.assertEqual(
            _next_round_goal(self.GOAL, "palindrome.py"), self.GOAL)

    def test_a_filename_list_candidate_keeps_the_goal(self):
        from harness.orchestrator import _next_round_goal
        self.assertEqual(
            _next_round_goal(self.GOAL, "palindrome.py; fib.py"),
            self.GOAL)

    def test_a_restatement_candidate_still_governs(self):
        from harness.orchestrator import _next_round_goal
        candidate = ("palindrome.py is missing; create it with a "
                     "case-insensitive is_palindrome printing "
                     "is_palindrome('Racecar')")
        self.assertEqual(_next_round_goal(self.GOAL, candidate),
                         candidate)


if __name__ == "__main__":
    unittest.main()
