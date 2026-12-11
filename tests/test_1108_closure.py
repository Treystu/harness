"""#1108 fixed-point closure tests (PR #1113 acceptance ground 1).

Part 1 -- the operator approval writer: a CLI verb over
harness.spend_approval.write_operator_approval writes an approval record
the shipped verifier accepts, bound to the exact model, its CURRENT
multiplier from the committed snapshot record, and an expiry -- and
refuses, writing nothing, when the requested multiplier does not match
the current record.

Part 2 -- receipt stamping on the remaining lanes: the apply,
escalation, convergence, and capability lanes' automatic dispatches now
carry the same receipt fields (multiplier + receipt id + approver) the
panel/hourglass/chat lanes gained in the #1108 cure.

Hermetic throughout: fake transports, fixture price records, temp
ledgers. No network, no real spend.
"""
import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

import harness.config as config
from harness.errors import HarnessError
from harness.ledger import AutonomyLedger
from harness.routing_table import load_tier_snapshot
from harness.spend import SpendGovernor
from harness.spend_approval import (load_spend_approvals, multiplier_status,
                                    write_operator_approval)
from tests._fake import FakeTransport, comp, m

GEMINI = "google/gemini-3.8-flash"
GPT4O_MINI = "openai/gpt-4o-mini"          # the band model (3.01x at the S2 refresh)
LUNA = "openai/gpt-5.6-luna"               # the wrong-model target (6.02x at the S2 refresh)
BASELINE = "deepseek/deepseek-v4.1-flash"  # 1.0x by definition
KEY = {"openrouter_api_key": "test-key-not-a-secret"}


def record_multiplier(table, model):
    """The multiplier the record implies for ``model``, derived from
    its raw per-token prices: the larger of the prompt and completion
    ratios against the baseline entry. Derived here from the numbers
    themselves -- never by calling the fence code under test -- so a
    snapshot refresh (S2, #1110) moves the expectations with the
    record instead of leaving stale constants behind."""
    entry, base = table[model], table[BASELINE]
    return max(
        float(entry["prompt_per_token"]) / float(base["prompt_per_token"]),
        float(entry["completion_per_token"])
        / float(base["completion_per_token"]))


def fresh_price_record():
    """The committed snapshot's real price table with a fresh capture
    stamp (same fixture as tests/test_1108_gui_routing.py)."""
    record = load_tier_snapshot()
    record["captured_at"] = datetime.now(timezone.utc).isoformat(
        timespec="seconds")
    record["max_age_days"] = 14
    return record


def future_expiry(days=7):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(
        timespec="seconds")


def _fake(*entries):
    return FakeTransport(models=list(entries))


def _mini_entry():
    return m(GPT4O_MINI, prompt="0.00000015", completion="0.0000006")


class OperatorWriterTests(unittest.TestCase):
    """Part 1: the writer binds to the record's current rate, or refuses."""

    def _write(self, ledger, **kw):
        kw.setdefault("model", GPT4O_MINI)
        kw.setdefault("approver", "oversight")
        kw.setdefault("expires_at", future_expiry())
        kw.setdefault("price_record", fresh_price_record())
        return write_operator_approval(ledger, **kw)

    def test_written_approval_binds_the_current_multiplier_exactly(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            _status, current = multiplier_status(
                GPT4O_MINI, fresh_price_record()["price_table"])
            # The operator's confirmation figure is the record's
            # current rate rounded to 2dp (the writer's tolerance):
            # 3.01 at the S2 refresh, for a current rate of 3.0120x
            # (derived from the raw prices, not a pinned constant).
            row = self._write(ledger,
                              requested_multiplier=round(current, 2))
            # The record's exact rate is written, not the operator's
            # rounded confirmation figure.
            self.assertEqual(row["max_multiplier"], current)
            self.assertAlmostEqual(
                row["max_multiplier"],
                record_multiplier(fresh_price_record()["price_table"],
                                  GPT4O_MINI),
                places=6)
            self.assertEqual(row["model"], GPT4O_MINI)
            self.assertEqual(row["receipt_id"], row["hash"])
            approvals = load_spend_approvals(ledger)
            self.assertEqual(len(approvals), 1)
            self.assertEqual(approvals[0]["receipt_id"], row["receipt_id"])

    def test_written_row_verifies_in_the_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ledger.jsonl")
            ledger = AutonomyLedger(path)
            self._write(ledger)
            ledger.append("model_result", model=GPT4O_MINI, status="ok")
            ok, bad = AutonomyLedger(path).verify()
            self.assertTrue(ok, f"chain must verify ({bad})")

    def test_requested_mismatch_refuses_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            with self.assertRaises(HarnessError) as cm:
                self._write(ledger, requested_multiplier=5.0)
            self.assertIn("does not match", str(cm.exception))
            # The refusal names the record's current rate at 4dp:
            # 3.0120 at the S2 refresh, derived from the raw prices.
            current = record_multiplier(
                fresh_price_record()["price_table"], GPT4O_MINI)
            self.assertIn(f"{current:.4f}", str(cm.exception))
            self.assertEqual(load_spend_approvals(ledger), [])
            self.assertEqual(
                [e for e in ledger.entries()
                 if e.get("event") == "spend_approval"], [])

    def test_no_requested_figure_binds_the_record_rate(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            row = self._write(ledger)
            self.assertAlmostEqual(
                row["max_multiplier"],
                record_multiplier(fresh_price_record()["price_table"],
                                  GPT4O_MINI),
                places=6)

    def test_stale_record_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            with self.assertRaises(HarnessError) as cm:
                # A stale record as an explicit fixture state: the
                # shipped snapshot's prices under an aged capture
                # stamp. (At the #1113 pin the shipped snapshot itself
                # was stale; the S2 refresh, #1110, made it fresh, so
                # the state is constructed here rather than read off
                # the committed file's age.)
                stale = load_tier_snapshot()
                stale["captured_at"] = "2026-11-03T11:00:23Z"
                self._write(ledger, price_record=stale)
            self.assertIn("stale", str(cm.exception))
            self.assertEqual(load_spend_approvals(ledger), [])

    def test_free_unpriced_ungoverned_and_wildcard_refuse(self):
        record = fresh_price_record()
        cases = [
            ("google/gemma-4-31b-it:free", "$0"),
            ("acme/not-in-the-record", "not priced"),
            ("muse-spark-1.3", "not governed"),
            ("*", "exact model"),
        ]
        for model, needle in cases:
            with tempfile.TemporaryDirectory() as tmp:
                ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
                with self.assertRaises(HarnessError) as cm:
                    self._write(ledger, model=model, price_record=record)
                self.assertIn(needle, str(cm.exception), model)
                self.assertEqual(load_spend_approvals(ledger), [], model)

    def test_above_the_owner_line_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            with self.assertRaises(HarnessError) as cm:
                self._write(ledger, model=GEMINI)
            self.assertIn("owner line", str(cm.exception))
            self.assertEqual(load_spend_approvals(ledger), [])

    def test_already_expired_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            with self.assertRaises(HarnessError) as cm:
                self._write(ledger, expires_at=future_expiry(days=-1))
            self.assertIn("already expired", str(cm.exception))
            self.assertEqual(load_spend_approvals(ledger), [])


class WrittenApprovalDispatchTests(unittest.TestCase):
    """Part 1: a written approval admits the exact dispatch through
    SpendGovernor.preflight; wrong-model, expired, and multiplier-moved
    approvals all refuse."""

    def _ledger_with_written_approval(self, tmp, **kw):
        ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
        kw.setdefault("model", GPT4O_MINI)
        kw.setdefault("approver", "oversight")
        kw.setdefault("expires_at", future_expiry())
        kw.setdefault("price_record", fresh_price_record())
        write_operator_approval(ledger, **kw)
        return ledger

    def _gov(self, fake, ledger, record=None):
        return SpendGovernor(
            fake, "sk-test", max_cost=1.0,
            price_record=record or fresh_price_record(),
            spend_approvals=load_spend_approvals(ledger))

    def test_written_approval_admits_the_exact_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = self._ledger_with_written_approval(tmp)
            gov = self._gov(_fake(_mini_entry()), ledger)
            gov.preflight("hi", [("vote", GPT4O_MINI, 100, 0)])
            fields = gov.receipt_fields(GPT4O_MINI, "panel")
            self.assertEqual(fields["approver"], "oversight")
            self.assertAlmostEqual(
                fields["multiplier"],
                record_multiplier(fresh_price_record()["price_table"],
                                  GPT4O_MINI),
                places=6)

    def test_wrong_model_approval_does_not_admit(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = self._ledger_with_written_approval(tmp)
            fake = _fake(m(LUNA, prompt="0.0000002", completion="0.0000008"))
            gov = self._gov(fake, ledger)
            with self.assertRaises(HarnessError) as cm:
                gov.preflight("hi", [("vote", LUNA, 100, 0)])
            self.assertIn("tier fence", str(cm.exception))
            self.assertEqual(gov.spent, 0.0)

    def test_expired_approval_does_not_admit(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = self._ledger_with_written_approval(
                tmp, expires_at=(datetime.now(timezone.utc)
                                  + timedelta(seconds=0.4)).isoformat(
                                      timespec="milliseconds"))
            time.sleep(0.5)
            gov = self._gov(_fake(_mini_entry()), ledger)
            with self.assertRaises(HarnessError) as cm:
                gov.preflight("hi", [("vote", GPT4O_MINI, 100, 0)])
            self.assertIn("tier fence", str(cm.exception))

    def test_multiplier_moved_after_writing_does_not_admit(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = self._ledger_with_written_approval(tmp)
            moved = fresh_price_record()
            table = moved["price_table"]
            # The record refreshes under the approval: gpt-4o-mini's
            # completion price moves its multiplier from the written
            # cap to 4.0x, above the cap, still inside the band.
            table[GPT4O_MINI]["completion_per_token"] = (
                4.0 * table[BASELINE]["completion_per_token"])
            _status, now_mult = multiplier_status(GPT4O_MINI, table)
            self.assertAlmostEqual(now_mult, 4.0, places=6)
            gov = self._gov(_fake(_mini_entry()), ledger, record=moved)
            with self.assertRaises(HarnessError) as cm:
                gov.preflight("hi", [("vote", GPT4O_MINI, 100, 0)])
            self.assertIn("no verified approval", str(cm.exception))
            self.assertEqual(gov.spent, 0.0)


class SpendApproveCliTests(unittest.TestCase):
    """Part 1: the `harness spend-approve` verb end to end (parser ->
    handler -> run ledger), with the snapshot loader fixture-fresh."""

    def _run_verb(self, tmp, argv):
        import harness.cli as cli
        ledger_path = os.path.join(tmp, "ledger.jsonl")
        settings = config.load_settings(
            overrides={**KEY, "ledger_path": ledger_path})
        opts = cli.build_parser().parse_args(argv)
        with mock.patch.object(cli, "load_tier_snapshot",
                               return_value=fresh_price_record()):
            with redirect_stdout(io.StringIO()):
                cli._cmd_spend_approve(opts, settings)
        return AutonomyLedger(ledger_path)

    def test_verb_writes_a_verified_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            # The confirmation figure is the record's current rate at
            # 2dp (3.01 at the S2 refresh), derived from the raw
            # prices in the same fixture record the verb is patched
            # to load.
            confirm = record_multiplier(
                fresh_price_record()["price_table"], GPT4O_MINI)
            ledger = self._run_verb(tmp, [
                "spend-approve", "--model", GPT4O_MINI,
                "--approver", "oversight", "--hours", "24",
                "--max-multiplier", f"{confirm:.2f}",
                "--reason", "panel band"])
            approvals = load_spend_approvals(ledger)
            self.assertEqual(len(approvals), 1)
            self.assertEqual(approvals[0]["model"], GPT4O_MINI)
            self.assertEqual(approvals[0]["approver"], "oversight")
            self.assertAlmostEqual(approvals[0]["max_multiplier"],
                                   confirm, places=6)
            ok, bad = ledger.verify()
            self.assertTrue(ok, f"chain must verify ({bad})")

    def test_verb_refusal_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            import harness.cli as cli
            ledger_path = os.path.join(tmp, "ledger.jsonl")
            settings = config.load_settings(
                overrides={**KEY, "ledger_path": ledger_path})
            opts = cli.build_parser().parse_args([
                "spend-approve", "--model", GPT4O_MINI,
                "--approver", "oversight", "--hours", "24",
                "--max-multiplier", "9.99"])
            with mock.patch.object(cli, "load_tier_snapshot",
                                   return_value=fresh_price_record()):
                with self.assertRaises(HarnessError):
                    cli._cmd_spend_approve(opts, settings)
            self.assertEqual(
                load_spend_approvals(AutonomyLedger(ledger_path)), [])


def _approval_governor(fake, tmp, **record_kw):
    """A governor over a fresh record plus one written approval for
    GPT4O_MINI (approver 'oversight') -- the shared Part 2 fixture."""
    ledger = AutonomyLedger(os.path.join(tmp, "approvals.jsonl"))
    write_operator_approval(
        ledger, model=GPT4O_MINI, approver="oversight",
        expires_at=future_expiry(), price_record=fresh_price_record())
    return SpendGovernor(
        fake, "sk-test", max_cost=1.0, price_record=fresh_price_record(),
        spend_approvals=load_spend_approvals(ledger), **record_kw)


def _stamped_rows(ledger, **match):
    rows = [e for e in ledger.entries() if e.get("event") == "model_result"]
    for key, value in match.items():
        rows = [e for e in rows if e.get(key) == value]
    return rows


class ApplyReceiptLaneTests(unittest.TestCase):
    """Part 2 (apply + its escalation funnel): _record_billable rows are
    stamped, under the lane that dispatched."""

    def _engine(self, gov, ledger):
        from harness.apply_policy import ApplyEngineMixin
        engine = ApplyEngineMixin.__new__(ApplyEngineMixin)
        engine.governor = gov
        engine.ledger = ledger
        return engine

    def _req(self):
        return SimpleNamespace(task_id="t-1108c", backend="openrouter",
                               task_start_spent=0.0, task_max_cost=10.0)

    def test_apply_attempt_row_is_stamped(self):
        with tempfile.TemporaryDirectory() as tmp:
            gov = _approval_governor(_fake(_mini_entry()), tmp)
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            ledger.ensure_offered_task_id("t-1108c", source="test")
            self._engine(gov, ledger)._record_billable(
                self._req(), GPT4O_MINI, 0.001, "ok")
            rows = _stamped_rows(ledger, model=GPT4O_MINI)
            self.assertEqual(len(rows), 1)
            self.assertAlmostEqual(
                rows[0]["multiplier"],
                record_multiplier(fresh_price_record()["price_table"],
                                  GPT4O_MINI),
                places=6)
            self.assertEqual(rows[0]["approver"], "oversight")
            self.assertEqual(rows[0]["receipt_id"], rows[0]["hash"])

    def test_escalation_attempt_stamps_the_escalation_lane(self):
        with tempfile.TemporaryDirectory() as tmp:
            gov = SpendGovernor(_fake(m(BASELINE)), "sk-test", max_cost=1.0,
                                price_record=fresh_price_record())
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            ledger.ensure_offered_task_id("t-1108c", source="test")
            engine = self._engine(gov, ledger)
            engine._record_billable(self._req(), BASELINE, 0.001, "ok",
                                    escalation=True)
            engine._record_billable(self._req(), BASELINE, 0.001, "ok")
            rows = _stamped_rows(ledger, model=BASELINE)
            self.assertEqual(len(rows), 2)
            approvers = sorted(r["approver"] for r in rows)
            self.assertEqual(approvers, ["automatic:apply",
                                         "automatic:escalation"])
            for row in rows:
                self.assertEqual(row["receipt_id"], row["hash"])
                self.assertEqual(row["multiplier"], 1.0)


class EscalationReceiptLaneTests(unittest.TestCase):
    """Part 2 (escalation driver): each rung's ledger row is stamped."""

    def test_rung_row_is_stamped(self):
        with tempfile.TemporaryDirectory() as tmp:
            gov = _approval_governor(_fake(_mini_entry()), tmp)
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            ledger.ensure_offered_task_id("t-1108c", source="test")
            from harness.escalation import EscalationDriver
            driver = EscalationDriver.__new__(EscalationDriver)
            driver.governor = gov
            driver.ledger = ledger
            driver.task_id = "t-1108c"
            driver._ledger(GPT4O_MINI, 0, "ok", 0.001)
            rows = _stamped_rows(ledger, model=GPT4O_MINI)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["event_note"], "escalation_rung_0")
            self.assertAlmostEqual(
                rows[0]["multiplier"],
                record_multiplier(fresh_price_record()["price_table"],
                                  GPT4O_MINI),
                places=6)
            self.assertEqual(rows[0]["approver"], "oversight")
            self.assertEqual(rows[0]["receipt_id"], rows[0]["hash"])


class ConvergenceReceiptLaneTests(unittest.TestCase):
    """Part 2 (convergence): the specialist's per-attempt rows are
    stamped."""

    def test_specialist_attempt_row_is_stamped(self):
        from harness.convergence import run_convergence_specialist
        claims = {"c1": {"real": True, "confidence": 0.9}}
        panel_results = [
            {"model": "inclusionai/ling-2.6-flash",
             "content": json.dumps(claims)},
            {"model": "meta-llama/llama-3.1-8b-instruct",
             "content": json.dumps(claims)}]
        spec = json.dumps({"converged": True, "agreement": "high",
                           "confidence": 0.9, "claims": {}})
        fake = FakeTransport(models=[m(BASELINE)], posts=[comp(spec)])
        gov = SpendGovernor(fake, "sk-test", max_cost=1.0,
                            price_record=fresh_price_record())
        with tempfile.TemporaryDirectory() as tmp:
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            ledger.ensure_offered_task_id("t-1108c", source="test")
            run_convergence_specialist(
                fake, "sk-test", gov, panel_results, BASELINE,
                ledger=ledger, task_id="t-1108c", reasoning_effort="off")
            rows = _stamped_rows(ledger, event_note="convergence")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["model"], BASELINE)
            self.assertEqual(rows[0]["multiplier"], 1.0)
            self.assertEqual(rows[0]["approver"], "automatic:convergence")
            self.assertEqual(rows[0]["receipt_id"], rows[0]["hash"])


class CapabilityReceiptLaneTests(unittest.TestCase):
    """Part 2 (capability): probe rows are stamped when the governor can
    answer receipt_fields; partial governor doubles stay unstamped and
    unbroken (the lane's standing tolerance)."""

    def _probe(self, gov, ledger):
        from unittest import mock as _mock
        import harness.chat as chat_mod
        from harness.capability import probe_json_reliability
        with _mock.patch.object(chat_mod, "chat") as mock_chat, \
             _mock.patch.object(chat_mod, "extract_content_and_cost") \
                as mock_extract, \
             _mock.patch.object(chat_mod, "_extract_json") as mock_parse:
            mock_chat.return_value = (200, {"ok": True})
            mock_extract.return_value = ("raw", "stop", 0.0, False)
            mock_parse.side_effect = [{"answer": v}
                                      for v in [4, 56, True, 1024, 11]]
            return probe_json_reliability(
                "t", "k", gov, [GPT4O_MINI], max_tokens=64, ledger=ledger)

    def test_probe_rows_are_stamped(self):
        with tempfile.TemporaryDirectory() as tmp:
            gov = _approval_governor(_fake(_mini_entry()), tmp)
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            self._probe(gov, ledger)
            rows = _stamped_rows(ledger, model=GPT4O_MINI)
            self.assertEqual(len(rows), 5)
            expected = record_multiplier(
                fresh_price_record()["price_table"], GPT4O_MINI)
            for row in rows:
                self.assertAlmostEqual(row["multiplier"], expected,
                                       places=6)
                self.assertEqual(row["approver"], "oversight")
                self.assertEqual(row["receipt_id"], row["hash"])

    def test_partial_governor_double_still_probes(self):
        class Gov:
            def check_byok(self, m):
                pass

            def preflight(self, prompt_text, calls):
                return 0.0, []
        with tempfile.TemporaryDirectory() as tmp:
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            res = self._probe(Gov(), ledger)
            self.assertEqual(res[GPT4O_MINI]["calls"], 5)
            rows = _stamped_rows(ledger, model=GPT4O_MINI)
            self.assertEqual(len(rows), 5)
            for row in rows:
                self.assertNotIn("multiplier", row)


if __name__ == "__main__":
    unittest.main()
