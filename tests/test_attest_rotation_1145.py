"""Issue #1145: the diff-authorization verifier seat never rotated.

The verifier held ONE pinned judge model -- session.attest_model_for
returns a scalar -- and attest.authorize_diff made exactly one
chat_routed call with it. In the #1144 live proof, that judge
(google/gemma-4-31b-it:free) was returning provider 429s while other
providers served, so four successful applies became four refused
writes: "diff verifier (google/gemma-4-31b-it:free) returned no usable
verdict; refusing the write fail-closed".

The cure: authorize_diff walks a ladder -- the pinned judge first, then
the run's fallbacks (panel pool, then escalation pool, composed by
session.attest_ladder_for). A judge that returns no usable verdict is
ledgered as a diff_attestation_attempt and the walk moves on; a usable
verdict (allow or deny) is the verdict of record. The write is refused
fail-closed only when the ladder is exhausted, and the refusal names
every judge tried.
"""
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from harness.apply_gate import GatePolicy
from harness.apply_state import ApplyRequest, RunState
from harness.attest import authorize_diff
from harness.errors import HarnessError, ToolCancelled
from harness.session import attest_ladder_for
from harness.spend import SpendGovernor
from tests._fake import FakeTransport, comp, m

J1 = "verifier/v1"
J2 = "other/model-b"
J3 = "cheap/judge"

RATE_LIMITED = (429, {"error": {"message": "rate limited"}})
DOWN = (500, {"error": {"message": "down"}})


def _allow(reason="fine"):
    return comp(json.dumps({"verdict": "allow", "reason": reason}))


def _deny(reason="deletes tests"):
    return comp(json.dumps({"verdict": "deny", "reason": reason}))


class _Ledger:
    def __init__(self):
        self.events = []

    def append(self, event, **fields):
        self.events.append((event, fields))

    def of(self, kind):
        return [fields for event, fields in self.events if event == kind]


def _run(posts, ledger=None, models=(J2, J3)):
    fake = FakeTransport(models=[m(J1), m(J2), m(J3)], posts=list(posts))
    gov = SpendGovernor(fake, "sk-test")
    record = authorize_diff(
        fake, "k", gov, ledger, task_id="t", model=J1, models=list(models),
        file_path="x.py", instruction="make it better",
        current_content="old\n", new_content="new\n", round_no=2)
    return fake, record


def _attempted(fake):
    # Payloads carry the OpenRouter :floor routing tag; the walk is over
    # the canonical ids (same normalization as the #1144 suite).
    return [(p.get("model") or "").replace(":floor", "")
            for p in fake.payloads()]


class VerifierLadderWalkTests(unittest.TestCase):
    """A judge that cannot serve a usable verdict never ends the walk;
    a usable verdict always does."""

    def test_primary_429_fallback_judge_authorizes(self):
        ledger = _Ledger()
        fake, record = _run([RATE_LIMITED, _allow()], ledger=ledger)
        self.assertEqual(record["verdict"], "allow")
        self.assertEqual(record["verifier_id"], J2)
        self.assertEqual(_attempted(fake), [J1, J2])
        # The failed judge is on the record as an attempt, not a verdict.
        attempts = ledger.of("diff_attestation_attempt")
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0]["model"], J1)
        self.assertEqual(attempts[0]["status"], 429)
        self.assertEqual(attempts[0]["outcome"], "http_error")
        verdicts = ledger.of("diff_attestation")
        self.assertEqual(len(verdicts), 1)
        self.assertEqual(verdicts[0]["model"], J2)
        self.assertEqual(verdicts[0]["verdict"], "allow")

    def test_all_judges_down_refuses_and_names_every_judge(self):
        ledger = _Ledger()
        fake = FakeTransport(
            models=[m(J1), m(J2), m(J3)],
            posts=[RATE_LIMITED, DOWN, comp("looks fine to me!")])
        gov = SpendGovernor(fake, "sk-test")
        with self.assertRaises(HarnessError) as ctx:
            authorize_diff(
                fake, "k", gov, ledger, task_id="t", model=J1,
                models=[J2, J3], file_path="x.py",
                instruction="make it better", current_content="old\n",
                new_content="new\n", round_no=2)
        message = str(ctx.exception)
        for judge in (J1, J2, J3):
            self.assertIn(judge, message)
        self.assertIn("fail-closed", message)
        # Every judge was tried, none produced a verdict of record.
        self.assertEqual(_attempted(fake), [J1, J2, J3])
        self.assertEqual(len(ledger.of("diff_attestation_attempt")), 3)
        self.assertEqual(ledger.of("diff_attestation"), [])

    def test_usable_first_verdict_never_rotates(self):
        ledger = _Ledger()
        fake, record = _run([_allow()], ledger=ledger)
        self.assertEqual(record["verifier_id"], J1)
        self.assertEqual(_attempted(fake), [J1])
        self.assertEqual(ledger.of("diff_attestation_attempt"), [])

    def test_fallback_deny_is_the_verdict_of_record(self):
        ledger = _Ledger()
        fake = FakeTransport(models=[m(J1), m(J2), m(J3)],
                             posts=[RATE_LIMITED, _deny()])
        gov = SpendGovernor(fake, "sk-test")
        with self.assertRaises(HarnessError) as ctx:
            authorize_diff(
                fake, "k", gov, ledger, task_id="t", model=J1,
                models=[J2, J3], file_path="x.py",
                instruction="make it better", current_content="old\n",
                new_content="new\n", round_no=2)
        self.assertIn("deletes tests", str(ctx.exception))
        # The deny stopped the walk: the third judge was never asked.
        self.assertEqual(_attempted(fake), [J1, J2])
        verdicts = ledger.of("diff_attestation")
        self.assertEqual(len(verdicts), 1)
        self.assertEqual(verdicts[0]["verdict"], "deny")

    def test_exclusion_is_scoped_to_one_verification(self):
        # A judge that 429'd in one verification is offered first again
        # in the next: the exclusion is per-verification, never a ban.
        fake = FakeTransport(models=[m(J1), m(J2)],
                             posts=[RATE_LIMITED, _allow(), _allow()])
        gov = SpendGovernor(fake, "sk-test")
        authorize_diff(
            fake, "k", gov, None, task_id="t", model=J1, models=[J2],
            file_path="x.py", instruction="make it better",
            current_content="old\n", new_content="new\n", round_no=1)
        authorize_diff(
            fake, "k", gov, None, task_id="t", model=J1, models=[J2],
            file_path="x.py", instruction="make it better",
            current_content="old\n", new_content="new\n", round_no=2)
        self.assertEqual(_attempted(fake), [J1, J2, J1])


class AttestLadderCompositionTests(unittest.TestCase):
    """session.attest_ladder_for: judge seat, then panel pool, then
    escalation pool -- configured order, deduped."""

    def _settings(self, **overrides):
        base = dict(judge="j/cheap", judge_top="j/top",
                    allow_escalation=True,
                    panel_pool=["p/1", "j/top"], escalation_pool=["e/1"])
        base.update(overrides)
        return SimpleNamespace(**base)

    def test_judge_top_leads_when_escalation_armed(self):
        self.assertEqual(attest_ladder_for(self._settings()),
                         ["j/top", "p/1", "e/1"])

    def test_plain_judge_leads_when_escalation_disarmed(self):
        self.assertEqual(
            attest_ladder_for(self._settings(
                allow_escalation=False, panel_pool=["p/1"])),
            ["j/cheap", "p/1", "e/1"])

    def test_empty_pools_leave_the_judge_alone(self):
        self.assertEqual(
            attest_ladder_for(self._settings(panel_pool=[],
                                             escalation_pool=[])),
            ["j/top"])


class WriteCandidateVerifierRotationTests(unittest.TestCase):
    """The enforcement seam: write_candidate walks the request's ladder
    before any bytes land."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.target = os.path.join(self._tmp.name, "t.py")
        with open(self.target, "w", encoding="utf-8", newline="") as f:
            f.write("original\n")
        self.ledger = _Ledger()

    def tearDown(self):
        self._tmp.cleanup()

    def _request(self):
        return ApplyRequest(
            task_id="t", file_path=self.target, instruction="do the thing",
            edit_snippet=None, verify_cmd="true", backend="harness",
            verify_only=False, max_lines=500, max_rounds=3, max_tokens=512,
            task_max_cost=0.1, max_rot=3, reasoning="auto", renew=True,
            allow_escalation=None, model="m", ordered=None, profiles=None,
            want_consent=False, original="original\n", task_start_spent=0.0,
            continuation={}, continuation_gate=None,
            task_runner=lambda cmd: (0, "ok"), cancel_check=None,
            require_diff_authorization=True, attest_model=J1,
            attest_models=[J2])

    def _gate(self, transport):
        return GatePolicy(self.ledger, SpendGovernor(transport, "sk-test"),
                          transport, "k")

    def _state(self):
        return RunState(rounds=[], history=[], current_content="original\n")

    def test_primary_429_fallback_allows_the_write(self):
        fake = FakeTransport(models=[m(J1), m(J2)],
                             posts=[RATE_LIMITED, _allow("ok")])
        gate = self._gate(fake)
        state = self._state()
        gate.write_candidate(self._request(), state, "new\n")
        with open(self.target, encoding="utf-8") as f:
            self.assertEqual(f.read(), "new\n")
        self.assertEqual(state.current_content, "new\n")

    def test_ladder_exhausted_refuses_the_write(self):
        fake = FakeTransport(models=[m(J1), m(J2)],
                             posts=[RATE_LIMITED, DOWN])
        gate = self._gate(fake)
        with self.assertRaises(HarnessError) as ctx:
            gate.write_candidate(self._request(), self._state(), "new\n")
        for judge in (J1, J2):
            self.assertIn(judge, str(ctx.exception))
        with open(self.target, encoding="utf-8") as f:
            self.assertEqual(f.read(), "original\n")


if __name__ == "__main__":
    unittest.main()


class CancellationAndAuthorTests(unittest.TestCase):
    """Codex disposition (#1136 c.7759893040), threads 4940192427 /
    4940192436 (both P1): ToolCancelled is not a HarnessError, so the
    walk swallowed it as a transport failure and rotated -- a
    cancelled request could spend on more judges and still write; and
    the ladder never excluded the candidate's author, so an edit
    could be self-authorized."""

    def test_a_cancelled_first_judge_stops_the_verification(self):
        calls = []

        def cancelling_routed(transport, api_key, model, messages,
                              *args, **kwargs):
            calls.append(model)
            raise ToolCancelled("cancelled by user")

        ledger = _Ledger()
        fake = FakeTransport(models=[m(J1), m(J2), m(J3)], posts=[])
        gov = SpendGovernor(fake, "sk-test")
        with mock.patch("harness.chat.chat_routed",
                        side_effect=cancelling_routed):
            with self.assertRaises(ToolCancelled):
                authorize_diff(
                    fake, "k", gov, ledger, task_id="t", model=J1,
                    models=[J2, J3], file_path="x.py",
                    instruction="make it better",
                    current_content="old\n", new_content="new\n",
                    round_no=1)
        # No rotation: the second judge was never called, and no
        # verdict or transport-failure attempt was recorded.
        self.assertEqual(calls, [J1])
        self.assertEqual(ledger.of("diff_attestation"), [])
        self.assertEqual(ledger.of("diff_attestation_attempt"), [])

    def test_author_as_sole_judge_refuses_fail_closed(self):
        ledger = _Ledger()
        fake = FakeTransport(models=[m(J1)], posts=[])
        gov = SpendGovernor(fake, "sk-test")
        with self.assertRaises(HarnessError) as ctx:
            authorize_diff(
                fake, "k", gov, ledger, task_id="t", model=J1,
                models=[], file_path="x.py",
                instruction="make it better", current_content="old\n",
                new_content="new\n", round_no=1, author_model=J1)
        self.assertIn(J1, str(ctx.exception))
        self.assertIn("author", str(ctx.exception))
        # The author was never called as its own judge.
        self.assertEqual(_attempted(fake), [])
        attempts = ledger.of("diff_attestation_attempt")
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0]["outcome"], "author_excluded")

    def test_author_in_the_ladder_is_skipped(self):
        ledger = _Ledger()
        fake, record = None, None
        fake = FakeTransport(models=[m(J1), m(J2), m(J3)],
                             posts=[RATE_LIMITED, _allow()])
        gov = SpendGovernor(fake, "sk-test")
        record = authorize_diff(
            fake, "k", gov, ledger, task_id="t", model=J1,
            models=[J2, J3], file_path="x.py",
            instruction="make it better", current_content="old\n",
            new_content="new\n", round_no=1, author_model=J2)
        # J1 429'd, the author J2 was never called, J3's verdict
        # governs.
        self.assertEqual(_attempted(fake), [J1, J3])
        self.assertEqual(record["verifier_id"], J3)
        excluded = [a for a in ledger.of("diff_attestation_attempt")
                    if a["outcome"] == "author_excluded"]
        self.assertEqual(len(excluded), 1)
        self.assertEqual(excluded[0]["model"], J2)


class WriteCandidateCancellationTests(unittest.TestCase):
    """The seam end-to-end: a verification cancelled mid-walk writes
    nothing."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.target = os.path.join(self._tmp.name, "t.py")
        with open(self.target, "w", encoding="utf-8", newline="") as f:
            f.write("original\n")
        self.ledger = _Ledger()

    def tearDown(self):
        self._tmp.cleanup()

    def test_cancelled_verification_writes_nothing(self):
        from harness.attest import DIFF_AUTH_SYSTEM_PROMPT

        def routed(transport, api_key, model, messages, *args, **kwargs):
            text = " ".join(str(msg.get("content") or "")
                            for msg in messages)
            if DIFF_AUTH_SYSTEM_PROMPT[:40] in text:
                raise ToolCancelled("cancelled by user")
            return _allow()

        fake = FakeTransport(models=[m(J1), m(J2)], posts=[])
        gate = GatePolicy(self.ledger, SpendGovernor(fake, "sk-test"),
                          fake, "k")
        req = ApplyRequest(
            task_id="t", file_path=self.target, instruction="do the thing",
            edit_snippet=None, verify_cmd="true", backend="harness",
            verify_only=False, max_lines=500, max_rounds=3, max_tokens=512,
            task_max_cost=0.1, max_rot=3, reasoning="auto", renew=True,
            allow_escalation=None, model="m", ordered=None, profiles=None,
            want_consent=False, original="original\n", task_start_spent=0.0,
            continuation={}, continuation_gate=None,
            task_runner=lambda cmd: (0, "ok"), cancel_check=None,
            require_diff_authorization=True, attest_model=J1,
            attest_models=[J2])
        state = RunState(rounds=[], history=[],
                         current_content="original\n")
        with mock.patch("harness.chat.chat_routed", side_effect=routed):
            with self.assertRaises(ToolCancelled):
                gate.write_candidate(req, state, "new\n")
        with open(self.target, encoding="utf-8") as f:
            self.assertEqual(f.read(), "original\n")
