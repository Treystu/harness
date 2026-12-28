"""Issue #1151 (from the #1148 live proof at aad4c6f): the apply
dispatch ended jev_failed on ONE candidate's structural Jev refusal.

Live shape (palindrome leg, apply task b73d3eb2): the primary produced
a candidate, the structural Jev evaluation at the apply site refused
it (ledger jev_refusal, verdict fail, supported 0.01), and the
dispatch terminated jev_failed with rounds=[] and rotations=0 -- the
composed candidate ladder held five untried rungs and was never
consulted. The evaluation sits in the GATE phase
(GatePolicy.apply_candidate), downstream of the candidate walk
(_attempt_round), and its refusal returned as a terminal result that
_apply_edit returned immediately: the refused model never joined
failed_models and no round entry was appended.

Cure pinned here: a structural refusal is an unusable attempt of the
round, the verifier seat's discipline (#1145) applied to the apply
seat. The gate records the refusal per candidate (model, verdict,
supported, the evaluator's reasons) in the ledger, in rounds[] as a
jev_refused entry, and in state.jev_refusals; the dispatch marks the
model failed, carries the refusal's feedback into the next
candidate's prompt via round_ctx, and rotates within the same round.
Ladder exhaustion returns jev_failed naming EVERY refusal, and no
refused candidate is ever written. The evaluator's verdict shape
(JevEvaluationResult: verdict + supported + confidence + reasons)
carries no hard-refusal class, so every non-passing verdict rotates;
a "defer" verdict rotates too, pinned below.

D12 cure (PR #1152, audit build 34668): three changed lines in
apply_policy.py sat below the coverage bar -- the rotation re-walk's
deferral return, the deferral path's escalation return, and the
round-context branch for a refusal-terminated history. Each is
pinned by a behavior test below (RotatedWalkDeferralTests,
DeferralEscalationResultTests, RefusalRoundContextTests).
"""
import unittest
from types import SimpleNamespace

from harness.jev import JevEvaluationResult
from tests._applyfixture import (ApplyFixture, CHANGED, CODER_A, ESC,
                                 ORIGINAL, scripted_run)
from tests._fake import m, comp

POOL = [
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "openrouter/free",
    "nvidia/nemotron-3.5-lightning:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
]
# A candidate that does not implement the instruction ("add"): the
# structural reviewer's refusal case.
REFUSED = "def add(a, b):\n    return a - b\n"
REFUSAL_REASON = "The changed behavior does not address the instruction."


class _Settings:
    min_confidence = 0.70


class _RefusingJevPolicy:
    """An evaluator stub: refuses any candidate carrying the refused
    marker with the configured verdict; passes everything else. The
    verdict shape is the real JevEvaluationResult, so is_passing is
    exercised honestly."""

    def __init__(self, marker="a - b", verdict="fail"):
        self.settings = _Settings()
        self.marker = marker
        self.verdict = verdict
        self.calls = []

    def evaluate_candidate(self, original, candidate, instruction,
                           file_path, task_id=None):
        self.calls.append(candidate)
        if self.marker in candidate:
            result = JevEvaluationResult(
                self.verdict, 0.9, 0.01, {}, [REFUSAL_REASON],
                model="jev-stub")
            return result, {"site": "apply", "verdict": self.verdict}
        result = JevEvaluationResult(
            "pass", 0.95, 0.95, {}, ["implements the instruction"],
            model="jev-stub")
        return result, {"site": "apply", "verdict": "pass"}


def _attempted_models(fake):
    return [p.get("model", "").replace(":floor", "")
            for p in fake.payloads()]


def _refusal_rows(ledger):
    return [e for e in ledger.entries() if e.get("event") == "jev_refusal"]


class FirstRefusalRotatesTests(ApplyFixture):
    def test_first_candidate_refused_second_candidate_serves_and_is_written(self):
        p = self.make_file()
        stub = _RefusingJevPolicy()
        fake, _, ledger, engine = self.make_env(
            models=[m(x) for x in POOL],
            posts=[comp(REFUSED), comp(CHANGED)],
            run=scripted_run([(0, "")]),
            router_kw={"apply_pool": list(POOL)},
            jev_policy=stub)
        result = engine.apply_edit(
            task_id="t1", file_path=p, instruction="change",
            verify_cmd="check", require_consent=False,
            model=POOL[0], apply_pool=[POOL[0]])
        self.assertEqual(result["status"], "ok")
        self.assertEqual(_attempted_models(fake), POOL[:2])
        with open(p, encoding="utf-8") as f:
            self.assertEqual(f.read(), CHANGED)
        # The refusal is ledgered per candidate: model + verdict +
        # the evaluator's reasons.
        rows = _refusal_rows(ledger)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["model"], POOL[0])
        self.assertEqual(rows[0]["verdict"], "fail")
        self.assertEqual(rows[0]["reasons"], [REFUSAL_REASON])
        # rounds[] names the refused attempt; the run's refusal record
        # carries it too.
        refused_entries = [r for r in result["rounds"]
                           if r.get("status") == "jev_refused"]
        self.assertEqual(len(refused_entries), 1)
        self.assertEqual(refused_entries[0]["model"], POOL[0])
        # The refusal reason reached the next candidate's prompt.
        second_prompt = fake.payloads()[1]["messages"][0]["content"]
        self.assertIn("refused by the structural reviewer", second_prompt)
        self.assertIn(REFUSAL_REASON, second_prompt)

    def test_a_defer_verdict_rotates_too(self):
        """The evaluator's verdict shape has no hard-refusal class:
        a non-passing "defer" verdict is a refusal and rotates the
        same way a "fail" does."""
        p = self.make_file()
        stub = _RefusingJevPolicy(verdict="defer")
        fake, _, ledger, engine = self.make_env(
            models=[m(x) for x in POOL],
            posts=[comp(REFUSED), comp(CHANGED)],
            run=scripted_run([(0, "")]),
            router_kw={"apply_pool": list(POOL)},
            jev_policy=stub)
        result = engine.apply_edit(
            task_id="t1", file_path=p, instruction="change",
            verify_cmd="check", require_consent=False,
            model=POOL[0], apply_pool=[POOL[0]])
        self.assertEqual(result["status"], "ok")
        self.assertEqual(_attempted_models(fake), POOL[:2])
        rows = _refusal_rows(ledger)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["verdict"], "defer")
        with open(p, encoding="utf-8") as f:
            self.assertEqual(f.read(), CHANGED)


class ExhaustionNamesEveryRefusalTests(ApplyFixture):
    def test_all_candidates_refused_ends_jev_failed_naming_each(self):
        p = self.make_file()
        stub = _RefusingJevPolicy()
        fake, _, ledger, engine = self.make_env(
            models=[m(x) for x in POOL],
            posts=[comp(REFUSED) for _ in POOL],
            run=scripted_run([(0, "")]),
            router_kw={"apply_pool": list(POOL)},
            jev_policy=stub)
        result = engine.apply_edit(
            task_id="t1", file_path=p, instruction="change",
            verify_cmd="check", require_consent=False,
            model=POOL[0], apply_pool=[POOL[0]])
        self.assertEqual(result["status"], "jev_failed")
        # Fail-closed: nothing was written, ever.
        with open(p, encoding="utf-8") as f:
            self.assertEqual(f.read(), ORIGINAL)
        # Every rung was tried exactly once, in ladder order.
        self.assertEqual(_attempted_models(fake), POOL)
        # The terminal names every refusal: candidate + reason each.
        refusals = result["jev_refusals"]
        self.assertEqual([r["model"] for r in refusals], POOL)
        for refusal in refusals:
            self.assertEqual(refusal["reason"], "structural Jev refusal")
            self.assertEqual(refusal["reasons"], [REFUSAL_REASON])
        refused_entries = [r for r in result["rounds"]
                           if r.get("status") == "jev_refused"]
        self.assertEqual([r["model"] for r in refused_entries], POOL)
        self.assertEqual(len(_refusal_rows(ledger)), len(POOL))
        completes = [e for e in ledger.entries()
                     if e.get("event") == "complete"]
        self.assertEqual(completes, [])


class RotatedWalkAccountingTests(ApplyFixture):
    def test_terminal_accounting_is_refreshed_after_the_rotated_walk(self):
        """Codex P2 on PR #1152: the gate builds the jev_failed
        terminal at the first refusal; when the rotated walk then
        spends further attempts and yields nothing usable, the saved
        terminal's cost/rotations must still equal what the run
        actually spent, not the first refusal's snapshot."""
        p = self.make_file()
        stub = _RefusingJevPolicy()
        reasoning_only = comp(None, reasoning="thinking about it...")
        fake, gov, ledger, engine = self.make_env(
            models=[m(x) for x in POOL],
            posts=[comp(REFUSED)] + [reasoning_only] * (len(POOL) - 1),
            run=scripted_run([(0, "")]),
            router_kw={"apply_pool": list(POOL)},
            jev_policy=stub)
        result = engine.apply_edit(
            task_id="t1", file_path=p, instruction="change",
            verify_cmd="check", require_consent=False,
            model=POOL[0], apply_pool=[POOL[0]])
        self.assertEqual(result["status"], "jev_failed")
        # The walk went past the refused candidate and spent further
        # attempts (the rotation budget, not the ladder's end, is what
        # stops it here).
        attempted = _attempted_models(fake)
        self.assertEqual(attempted[0], POOL[0])
        self.assertGreaterEqual(len(attempted), 3)
        # The terminal's scalars are the run's real totals, not the
        # first refusal's snapshot (cost after one billed attempt,
        # rotations 0).
        self.assertEqual(result["cost"], gov.spent)
        self.assertGreater(result["rotations"], 0)
        self.assertEqual(len(result["jev_refusals"]), 1)
        with open(p, encoding="utf-8") as f:
            self.assertEqual(f.read(), ORIGINAL)


class HealthyCandidateUntouchedTests(ApplyFixture):
    def test_passing_first_candidate_sees_no_rotation(self):
        p = self.make_file()
        stub = _RefusingJevPolicy()
        fake, _, ledger, engine = self.make_env(
            models=[m(x) for x in POOL],
            posts=[comp(CHANGED)],
            run=scripted_run([(0, "")]),
            router_kw={"apply_pool": list(POOL)},
            jev_policy=stub)
        result = engine.apply_edit(
            task_id="t1", file_path=p, instruction="change",
            verify_cmd="check", require_consent=False,
            model=POOL[0], apply_pool=[POOL[0]])
        self.assertEqual(result["status"], "ok")
        self.assertEqual(_attempted_models(fake), POOL[:1])
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual(_refusal_rows(ledger), [])
        self.assertEqual(result.get("jev_refusals"), None)
        with open(p, encoding="utf-8") as f:
            self.assertEqual(f.read(), CHANGED)


class RotatedWalkDeferralTests(ApplyFixture):
    def test_refusal_then_rotated_walk_defers_lands_deferral_not_terminal(self):
        """The rotation re-walk can itself end with no usable candidate:
        here every remaining rung answers the readiness probe with a
        defer. That outcome has its own honest terminal -- the
        readiness deferral -- and it, not the gate's saved jev_failed
        terminal, is what the dispatch returns. The refusal is still
        on the record (ledger row + rounds entry); it just does not
        outrank the re-walk's own ending."""
        p = self.make_file()
        stub = _RefusingJevPolicy()
        posts = [comp(REFUSED)] + [
            comp("HARNESS_READY: defer not qualified for this edit\n")
            for _ in POOL[1:]]
        fake, _, ledger, engine = self.make_env(
            models=[m(x) for x in POOL],
            posts=posts,
            run=scripted_run([(0, "")]),
            router_kw={"apply_pool": list(POOL)},
            jev_policy=stub)
        result = engine.apply_edit(
            task_id="t1", file_path=p, instruction="change",
            verify_cmd="check", require_consent=False,
            model=POOL[0], apply_pool=[POOL[0]],
            allow_escalation=False, max_rotations=10)
        self.assertEqual(result["status"], "deferred")
        self.assertEqual(result["category"], "readiness")
        self.assertIn("not qualified", result["reason"])
        # Every rung was tried exactly once, in ladder order: the
        # refused primary, then the re-walk's deferring rungs.
        self.assertEqual(_attempted_models(fake), POOL)
        # Fail-closed: the refused candidate was never written, and a
        # deferral writes nothing either.
        with open(p, encoding="utf-8") as f:
            self.assertEqual(f.read(), ORIGINAL)
        # The refusal is recorded, and the rounds show both endings:
        # the refusal that rotated the walk and the deferral that
        # closed it.
        self.assertEqual(len(_refusal_rows(ledger)), 1)
        statuses = [r.get("status") for r in result["rounds"]]
        self.assertIn("jev_refused", statuses)
        self.assertIn("deferred", statuses)
        defer_rows = [e for e in ledger.entries()
                      if e.get("event") == "defer_midtask"]
        self.assertEqual(len(defer_rows), 1)
        self.assertEqual(defer_rows[0]["category"], "readiness")


class DeferralEscalationResultTests(ApplyFixture):
    def test_all_candidates_defer_and_escalation_rung_completes(self):
        """A readiness defer is evidence the current rung cannot
        finish, not a terminal handoff: when every candidate defers,
        the configured escalation ladder gets its chance BEFORE the
        deferral envelope is returned, and a rung that passes the
        gate is the dispatch's result."""
        p = self.make_file()
        fake, _, ledger, engine = self.make_env(
            posts=[comp("HARNESS_READY: defer not qualified\n"),
                   comp("HARNESS_READY: defer still not qualified\n"),
                   comp(CHANGED)],
            run=scripted_run([(0, "")]),
            router_kw={"apply_pool": [CODER_A],
                       "escalation_pool": [ESC],
                       "allow_escalation": True})
        result = engine.apply_edit(
            task_id="t1", file_path=p, instruction="change",
            verify_cmd="check", require_consent=False, max_rotations=3)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result.get("escalated"))
        # The deferring candidates were the primary and the pool rung;
        # the escalation rung is what served.
        self.assertEqual(_attempted_models(fake),
                         ["deepseek/deepseek-chat", CODER_A, ESC])
        with open(p, encoding="utf-8") as f:
            self.assertEqual(f.read(), CHANGED)
        ready = [e for e in ledger.entries() if e.get("event") == "readiness"]
        self.assertEqual([e["decision"] for e in ready], ["defer", "defer"])
        esc_entries = [r for r in result["rounds"]
                       if r.get("round") == "escalation"]
        self.assertEqual(len(esc_entries), 1)
        self.assertEqual(esc_entries[0]["model"], ESC)
        self.assertEqual(esc_entries[0]["status"], "ok")
        # No deferral was landed: the escalation result replaced it.
        self.assertEqual([e for e in ledger.entries()
                          if e.get("event") == "defer_midtask"], [])


class RefusalRoundContextTests(ApplyFixture):
    def test_round_context_after_refusal_is_the_refusals_own_feedback(self):
        """_round_context contract: when the last recorded attempt was
        refused by the gate, the next round's retry context is the
        refusal's own recorded feedback -- the generic text would
        claim the attempt "was applied", which a refused candidate
        never was -- and the refusal is not a broken gate."""
        from harness.apply_state import RunState
        from harness.results import _round_entry
        _, _, _, engine = self.make_env()
        req = SimpleNamespace(model="m0", backend="harness",
                              verify_cmd="check")
        feedback = (
            "Your previous attempt was refused by the structural "
            "reviewer and was not written.\n"
            f"Refusal: {REFUSAL_REASON}\n\n"
            "Return the corrected COMPLETE file content.")
        entry = _round_entry(1, "m0", "jev_refused", changed=True,
                             verify_passed=False, cost=0.0,
                             verify_output=feedback)
        state = RunState(rounds=[entry], history=[],
                         current_content=ORIGINAL)
        ctx, gate_broken = engine._round_context(req, state)
        self.assertEqual(ctx, feedback)
        self.assertFalse(gate_broken)
        # No gate_broken entry was recorded against the refusal.
        self.assertEqual(state.rounds, [entry])
        # Contrast: a verify failure DOES take the generic path, whose
        # text asserts the attempt was applied -- the claim the
        # refusal branch exists to avoid.
        failed = _round_entry(1, "m0", "verify_failed", changed=True,
                              verify_passed=False, cost=0.0,
                              verify_output="boom")
        state2 = RunState(rounds=[failed], history=[],
                          current_content=ORIGINAL)
        ctx2, gate_broken2 = engine._round_context(req, state2)
        self.assertIn("was applied but did not pass verification", ctx2)
        self.assertFalse(gate_broken2)

    def test_resumed_run_after_refusal_gets_no_fabricated_context(self):
        """End to end: a continuation whose recorded history ends in
        a Jev refusal resumes without the generic applied-and-failed
        context (the restored entry carries no output of its own, so
        the resumed round starts clean) and without a broken-gate
        stop; the new candidate is dispatched and lands."""
        from harness.continuation import gate_id
        from harness.filesafety import file_content_hash
        p = self.make_file()
        fake, _, _, engine = self.make_env(
            posts=[comp(CHANGED)], run=scripted_run([(0, "")]))
        cont = {
            "schema_version": 1,
            "file_path": p,
            "target_hash": file_content_hash(p),
            "task_id": "t1",
            "backend": "harness",
            "verify_only": False,
            "edit_snippet": None,
            "verify_cmd": "check",
            "verify_gate_id": gate_id("check"),
            "verification_required": True,
            "remaining_scope": "change",
            "reason": "verification did not pass on the free tier",
            "history": [{"round": 1, "model": "m0",
                         "status": "jev_refused"}],
        }
        result = engine.apply_edit(continuation=cont,
                                   require_consent=False)
        self.assertEqual(result["status"], "ok")
        # The restored refusal entry really is the run's first round.
        self.assertEqual(result["rounds"][0].get("status"), "jev_refused")
        prompt = fake.payloads()[0]["messages"][0]["content"]
        self.assertNotIn("was applied but did not pass verification",
                         prompt)
        self.assertNotIn("gate_broken",
                         [r.get("status") for r in result["rounds"]])
        with open(p, encoding="utf-8") as f:
            self.assertEqual(f.read(), CHANGED)


if __name__ == "__main__":
    unittest.main()
