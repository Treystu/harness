"""#1108 cure tests: GUI automatic model selection must not reach a paid
model by default, every automatic dispatch leaves a receipt, above-1x
dispatch is fenced pre-spend, and the owner tier is the only path above
the owner line.

Hermetic throughout: settings resolve from overrides, transports are
fakes, pricing records are fixtures. No network, no real spend.
"""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import harness.config as config
from harness.errors import HarnessError
from harness.ledger import AutonomyLedger
from harness.routing_table import load_tier_snapshot
from harness.spend import SpendGovernor
from harness.spend_approval import (find_covering_approval,
                                    load_spend_approvals, multiplier_status,
                                    record_spend_approval)
from tests._fake import FakeTransport, comp, m


GEMINI = "google/gemini-3.8-flash"
KEY = {"openrouter_api_key": "test-key-not-a-secret"}
GPT4O_MINI = "openai/gpt-4o-mini"
BASELINE = "deepseek/deepseek-v4.1-flash"  # the record's 1x baseline entry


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


def cheaper_paid_model(table):
    """A snapshot-governed paid model the record prices below the 1x
    baseline, selected from the record's raw numbers (at the S2
    refresh: z-ai/glm-5.3-flash, 0.71x)."""
    for model in sorted(table):
        if model == BASELINE or model.endswith(":free"):
            continue
        entry = table[model]
        if not isinstance(entry, dict):
            continue
        if (float(entry.get("prompt_per_token") or 0) <= 0
                or float(entry.get("completion_per_token") or 0) <= 0):
            continue
        if record_multiplier(table, model) < 1.0:
            return model
    raise AssertionError("the record prices no paid model below 1x")


def fresh_price_record():
    """The committed snapshot's real price table with a fresh capture
    stamp: the record's prices, inside its freshness window."""
    record = load_tier_snapshot()
    record["captured_at"] = datetime.now(timezone.utc).isoformat(
        timespec="seconds")
    record["max_age_days"] = 14
    return record


def future_expiry(days=7):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(
        timespec="seconds")


class PoolCompositionHonestyTests(unittest.TestCase):
    """(e) A connected key alone no longer appends the paid pools."""

    def test_default_session_with_key_has_free_panel_only(self):
        s = config.load_settings(overrides=dict(KEY))
        self.assertTrue(s.use_free)
        self.assertEqual(list(s.panel_pool), list(config.FREE_PANEL_POOL))
        self.assertNotIn(GEMINI, s.panel_pool)
        for model in config.DEFAULT_PANEL_PAID:
            self.assertNotIn(model, s.panel_pool)
            self.assertNotIn(model, s.apply_pool)
            self.assertNotIn(model, s.specialist_pool)
            self.assertNotIn(model, s.escalation_pool)

    def test_allow_escalation_defaults_off_with_key(self):
        s = config.load_settings(overrides=dict(KEY))
        self.assertFalse(s.allow_escalation)

    def test_allow_escalation_explicit_opt_in_still_honored(self):
        s = config.load_settings(
            overrides={**KEY, "allow_escalation": True})
        self.assertTrue(s.allow_escalation)

    def test_paid_failover_opt_in_restores_combined_pools(self):
        s = config.load_settings(overrides={**KEY, "paid_failover": True})
        self.assertEqual(list(s.panel_pool),
                         list(config.FREE_PANEL_POOL)
                         + list(config.DEFAULT_PANEL_PAID))
        self.assertIn(GEMINI, s.panel_pool)

    def test_paid_session_panel_unchanged(self):
        s = config.load_settings(overrides={**KEY, "use_free": False})
        self.assertEqual(list(s.panel), list(config.DEFAULT_PANEL_PAID))
        self.assertIn(GEMINI, s.panel)

    def test_new_flags_default_off(self):
        s = config.load_settings(overrides=dict(KEY))
        self.assertFalse(s.paid_failover)
        self.assertFalse(s.owner_tier)


class LedgerReceiptStampTests(unittest.TestCase):
    """(b) receipt_id is the row's own chain hash, ledger-assigned."""

    def test_stamped_row_receipt_id_is_its_hash_and_chain_verifies(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ledger.jsonl")
            ledger = AutonomyLedger(path)
            ledger.append("offer", task_id="t1", model="m/one")
            row = ledger.append("model_result", task_id="t1",
                                stamp_receipt=True, model="m/one",
                                status="ok")
            self.assertEqual(row["receipt_id"], row["hash"])
            ledger.append("model_result", task_id="t1", model="m/one",
                          status="ok")  # unstamped rows still fine
            ok, bad = AutonomyLedger(path).verify()
            self.assertTrue(ok, f"chain must verify with stamped rows ({bad})")

    def test_caller_injected_receipt_id_is_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            row = ledger.append("model_result", receipt_id="f" * 64,
                                model="m/one", status="ok")
            self.assertNotIn("receipt_id", row)


class SpendApprovalRecordTests(unittest.TestCase):
    """(b/c) approval records: only chain-verified rows can cover."""

    def _ledger_with_approval(self, tmp, **kw):
        ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
        kw.setdefault("model", GPT4O_MINI)
        kw.setdefault("max_multiplier", 5.0)
        kw.setdefault("approver", "oversight")
        kw.setdefault("expires_at", future_expiry())
        row = record_spend_approval(ledger, **kw)
        return ledger, row

    def test_record_round_trips_through_the_verified_loader(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger, row = self._ledger_with_approval(tmp)
            self.assertEqual(row["receipt_id"], row["hash"])
            approvals = load_spend_approvals(ledger)
            self.assertEqual(len(approvals), 1)
            self.assertEqual(approvals[0]["approver"], "oversight")
            cover = find_covering_approval(approvals, GPT4O_MINI, 3.33)
            self.assertIsNotNone(cover)

    def test_forged_receipt_id_never_covers(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger, row = self._ledger_with_approval(tmp)
            forged = dict(row)
            forged["receipt_id"] = "0" * 64
            self.assertEqual(load_spend_approvals(
                _StaticLedger([forged])), [])
            self.assertIsNone(find_covering_approval(
                load_spend_approvals(_StaticLedger([forged])),
                GPT4O_MINI, 3.33))

    def test_expired_and_under_cap_and_wrong_model_do_not_cover(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger, _row = self._ledger_with_approval(
                tmp, max_multiplier=2.0)
            approvals = load_spend_approvals(ledger)
            self.assertIsNone(find_covering_approval(
                approvals, GPT4O_MINI, 3.33))       # cap below the rate
            self.assertIsNone(find_covering_approval(
                approvals, GEMINI, 1.5))            # different model
            self.assertIsNotNone(find_covering_approval(
                approvals, GPT4O_MINI, 1.5))
        with tempfile.TemporaryDirectory() as tmp:
            ledger, _row = self._ledger_with_approval(
                tmp, expires_at=future_expiry(days=-1))
            approvals = load_spend_approvals(ledger)
            self.assertIsNone(find_covering_approval(
                approvals, GPT4O_MINI, 3.33))       # expired

    def test_wildcard_record_covers_any_model_up_to_its_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger, _row = self._ledger_with_approval(
                tmp, model="*", max_multiplier=4.0)
            approvals = load_spend_approvals(ledger)
            self.assertIsNotNone(find_covering_approval(
                approvals, GPT4O_MINI, 3.33))
            self.assertIsNone(find_covering_approval(
                approvals, GEMINI, 16.67))


class ChainIntegrityLoaderTests(unittest.TestCase):
    """Patrol P1 (PR #1113, r4882244470): the loader must verify the
    ledger's hash chain before extracting approvals -- a row whose
    receipt stamp matches its own hash is not chain integrity when the
    linkage around it is broken."""

    def _rewrite_without(self, path, drop_seq):
        with open(path, encoding="utf-8") as fh:
            lines = fh.readlines()
        kept = [ln for ln in lines
                if json.loads(ln).get("seq") != drop_seq]
        self.assertEqual(len(kept), len(lines) - 1)
        with open(path, "w", encoding="utf-8") as fh:
            fh.writelines(kept)

    def test_deleted_predecessor_yields_no_approvals(self):
        # The patrol's construction: an offer followed by a stamped
        # approval, then the offer line is deleted from the file.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ledger.jsonl")
            ledger = AutonomyLedger(path)
            offer = ledger.append("offer", task_id="t1", model=GPT4O_MINI)
            record_spend_approval(
                ledger, model=GPT4O_MINI, max_multiplier=5.0,
                approver="oversight", expires_at=future_expiry())
            self.assertEqual(len(load_spend_approvals(ledger)), 1)
            self._rewrite_without(path, offer["seq"])
            reloaded = AutonomyLedger(path)
            ok, _bad = reloaded.verify()
            self.assertFalse(ok)
            self.assertEqual(load_spend_approvals(reloaded), [])

    def test_break_after_an_approval_keeps_only_the_valid_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ledger.jsonl")
            ledger = AutonomyLedger(path)
            record_spend_approval(
                ledger, model=GPT4O_MINI, max_multiplier=5.0,
                approver="oversight", expires_at=future_expiry())
            filler = ledger.append("offer", task_id="t1",
                                    model=GPT4O_MINI)
            record_spend_approval(
                ledger, model=GEMINI, max_multiplier=25.0,
                approver="second", expires_at=future_expiry())
            self.assertEqual(len(load_spend_approvals(ledger)), 2)
            self._rewrite_without(path, filler["seq"])
            reloaded = AutonomyLedger(path)
            ok, _bad = reloaded.verify()
            self.assertFalse(ok)
            approvals = load_spend_approvals(reloaded)
            self.assertEqual([a["approver"] for a in approvals],
                             ["oversight"])


class _StaticLedger:
    """Minimal entries() stand-in for loader unit tests."""

    def __init__(self, rows):
        self._rows = rows

    def entries(self):
        return list(self._rows)


class MultiplierStatusTests(unittest.TestCase):
    """(b/c) the multiplier arithmetic against the record."""

    def setUp(self):
        self.table = load_tier_snapshot()["price_table"]

    def test_gemini_multiplier_matches_the_record(self):
        status, mult = multiplier_status(GEMINI, self.table)
        self.assertEqual(status, "priced")
        # Derived from the refreshed record's raw prices: prompt
        # 7.5e-07 / 4.98e-08 = 15.06, completion 3.75e-06 / 1.992e-07
        # = 18.83; the multiplier is the larger ratio, 18.83x (the S2
        # refresh, #1110, repriced Gemini from the old 16.67x).
        self.assertAlmostEqual(
            mult, record_multiplier(self.table, GEMINI), places=6)

    def test_floor_variant_prices_as_its_canonical_model(self):
        status, mult = multiplier_status(GEMINI + ":floor", self.table)
        self.assertEqual(status, "priced")
        self.assertAlmostEqual(
            mult, record_multiplier(self.table, GEMINI), places=6)

    def test_free_forms_are_zero(self):
        for model in ("google/gemma-4-31b-it:free", "openrouter/free"):
            status, mult = multiplier_status(model, self.table)
            self.assertEqual((status, mult), ("free", 0.0), model)

    def test_baseline_is_one_and_cheaper_paid_is_below_one(self):
        self.assertEqual(
            multiplier_status(BASELINE, self.table), ("priced", 1.0))
        # The below-1x subject is selected from the record: the S2
        # refresh repriced the previous subject (ling-3.0-flash) to
        # 1.20x, above the line; at the refreshed record the below-1x
        # paid model is z-ai/glm-5.3-flash (0.71x).
        cheaper = cheaper_paid_model(self.table)
        status, mult = multiplier_status(cheaper, self.table)
        self.assertEqual(status, "priced")
        self.assertAlmostEqual(
            mult, record_multiplier(self.table, cheaper), places=6)
        self.assertLess(mult, 1.0)

    def test_baseline_resolves_from_the_configured_default(self):
        # Patrol P1 (PR #1113, r4882244481): the fence's 1x baseline is
        # the configured default paid apply model, not a second literal
        # -- rebinding the configuration must move the baseline.
        import importlib
        from unittest import mock
        import harness.spend_approval as spend_approval
        try:
            with mock.patch.object(config, "DEFAULT_APPLY_MODEL_PAID",
                                   GPT4O_MINI):
                reloaded = importlib.reload(spend_approval)
                self.assertEqual(reloaded.BASELINE_MODEL, GPT4O_MINI)
                self.assertEqual(
                    reloaded.multiplier_status(GPT4O_MINI, self.table),
                    ("priced", 1.0))
        finally:
            # Restore AFTER the patch exits: a reload under the patch
            # would leave the module bound to the patched baseline for
            # every later test in the process.
            importlib.reload(spend_approval)

    def test_unknown_governed_model_is_unpriced(self):
        status, mult = multiplier_status("acme/not-in-the-record",
                                         self.table)
        self.assertEqual((status, mult), ("unpriced", None))

    def test_routes_with_their_own_records_are_not_governed(self):
        for model in ("muse-spark-1.3", "accounts/fireworks/models/x",
                      "groq/openai/gpt-oss-120b"):
            status, mult = multiplier_status(model, self.table)
            self.assertEqual((status, mult), ("not_governed", None), model)


class _PanelFake(FakeTransport):
    """Answers one panel model's vote and the judge synthesis; the rest
    of the FakeTransport catalog machinery prices the preflight."""

    def __init__(self, models, answer_model):
        super().__init__(models=models)
        self.answer_model = answer_model
        self.posts = []

    def post(self, url, api_key, payload, timeout=45):
        model = payload.get("model")
        self.posts.append(model)
        content = ""
        try:
            content = payload["messages"][-1]["content"]
        except Exception:
            pass
        if "independent models were asked the same question" in content:
            return 200, comp(json.dumps(
                {"verdict": "agree", "agreement": "high",
                 "confidence": 0.9, "disagreements": [], "defer": False}),
                cost=0.0)
        base = str(model or "").split(":floor")[0]
        if base == self.answer_model:
            return 200, comp("a usable vote", cost=0.001)
        return 500, {"error": {"message": "simulated provider failure"}}


class PanelReceiptTests(unittest.TestCase):
    """(b) a panel dispatch's row carries multiplier + receipt + approver."""

    def test_panel_row_is_stamped(self):
        from harness.panel import panel_judge
        judge = "google/gemma-4-31b-it:free"
        fake = _PanelFake(
            models=[m(GEMINI, prompt="0.000000825",
                      completion="0.000004125"),
                    m(judge, prompt="0", completion="0")],
            answer_model=GEMINI)
        gov = SpendGovernor(fake, "sk-test", max_cost=1.0,
                            price_record=fresh_price_record(),
                            owner_tier=True)
        with tempfile.TemporaryDirectory() as tmp:
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            ledger.ensure_offered_task_id("t-1108", source="test")
            result = panel_judge(
                transport=fake, api_key="sk-test", governor=gov,
                prompt="Should this ship?", panel=[GEMINI], judge=judge,
                max_panelists=1, ledger=ledger, task_id="t-1108")
            self.assertEqual([r["model"] for r in result["panel_results"]],
                             [GEMINI])
            rows = [e for e in ledger.entries()
                    if e.get("event") == "model_result"
                    and e.get("model") == GEMINI]
            self.assertEqual(len(rows), 1)
            row = rows[0]
            # The stamped multiplier is the record's current rate for
            # Gemini (18.83x at the S2 refresh), derived from the raw
            # prices in the governor's own record fixture.
            self.assertAlmostEqual(
                row["multiplier"],
                record_multiplier(fresh_price_record()["price_table"],
                                  GEMINI),
                places=6)
            self.assertEqual(row["receipt_id"], row["hash"])
            self.assertEqual(row["approver"], "owner_tier")


class HourglassReceiptTests(unittest.TestCase):
    """(b) the hourglass answer ladder writes model_result rows."""

    def test_answer_attempt_writes_a_stamped_row(self):
        from unittest.mock import patch
        from harness.agent import AutonomousAgent
        baseline = "deepseek/deepseek-v4.1-flash"  # 1.0x: passes uncovered
        with tempfile.TemporaryDirectory() as tmp:
            ledger_path = os.path.join(tmp, "ledger.jsonl")
            settings = config.load_settings(overrides={
                **KEY, "panel_pool": baseline, "judge": "j1",
                "convergence_model": "c1", "escalation_pool": "e1",
                "ledger_path": ledger_path})
            agent = AutonomousAgent(settings=settings, root_dir=tmp,
                                    history_dir=tmp)
            fake = FakeTransport(models=[m(baseline)])
            gov = SpendGovernor(fake, "sk-test", max_cost=1.0,
                                price_record=fresh_price_record())
            answer = (200, {"choices": [{"message": {
                "content": "the answer"}, "finish_reason": "stop"}],
                "usage": {"cost": 0.001}})
            with patch("harness.hourglass_lifecycle.chat_routed",
                       return_value=answer):
                result = agent._hourglass_answer_once(
                    "q", "context", governor=gov, api_key="sk-test")
            self.assertEqual(result["model"], baseline)
            rows = [e for e in AutonomyLedger(ledger_path).entries()
                    if e.get("event") == "model_result"]
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row["event_note"], "hourglass")
            self.assertEqual(row["status"], "ok")
            self.assertAlmostEqual(row["multiplier"], 1.0, places=2)
            self.assertEqual(row["receipt_id"], row["hash"])
            self.assertEqual(row["approver"], "automatic:hourglass")


class TierFenceTests(unittest.TestCase):
    """(c) preflight refuses above-1x pre-spend without verified cover;
    a stale record or an unpriced model fails closed."""

    def _gov(self, fake, **kw):
        kw.setdefault("price_record", fresh_price_record())
        return SpendGovernor(fake, "sk-test", max_cost=1.0, **kw)

    def _fake(self, *entries):
        return FakeTransport(models=list(entries))

    def test_free_and_baseline_candidates_pass(self):
        # The third candidate is a paid model the record prices below
        # 1x, selected from the record: the S2 refresh repriced the
        # previous third candidate (ling-3.0-flash) to 1.20x, above
        # the fence line, where the fence now correctly refuses it.
        cheaper = cheaper_paid_model(fresh_price_record()["price_table"])
        fake = self._fake(
            m("google/gemma-4-31b-it:free", prompt="0", completion="0"),
            m(BASELINE),
            m(cheaper))
        gov = self._gov(fake)
        total, _ = gov.preflight("hi", [
            ("a", "google/gemma-4-31b-it:free", 100, 0),
            ("b", BASELINE, 100, 0),
            ("c", cheaper, 100, 0)])
        self.assertGreaterEqual(total, 0.0)

    def test_above_1x_refuses_without_approval_with_named_reason(self):
        fake = self._fake(m(GPT4O_MINI, prompt="0.00000015",
                            completion="0.0000006"))
        gov = self._gov(fake)
        with self.assertRaises(Exception) as cm:
            gov.preflight("hi", [("vote", GPT4O_MINI, 100, 0)])
        self.assertIn("tier fence", str(cm.exception))
        # The named rate is the record's current multiplier for the
        # model at 2dp: 3.01x at the S2 refresh (was 3.33x before it).
        expected = record_multiplier(
            fresh_price_record()["price_table"], GPT4O_MINI)
        self.assertIn(f"{expected:.2f}x", str(cm.exception))
        self.assertEqual(gov.spent, 0.0)

    def test_verified_approval_admits_and_names_the_approver(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            record_spend_approval(
                ledger, model=GPT4O_MINI, max_multiplier=5.0,
                approver="oversight", expires_at=future_expiry())
            fake = self._fake(m(GPT4O_MINI, prompt="0.00000015",
                                completion="0.0000006"))
            gov = self._gov(fake,
                            spend_approvals=load_spend_approvals(ledger))
            gov.preflight("hi", [("vote", GPT4O_MINI, 100, 0)])
            fields = gov.receipt_fields(GPT4O_MINI, "panel")
            self.assertEqual(fields["approver"], "oversight")
            self.assertAlmostEqual(
                fields["multiplier"],
                record_multiplier(fresh_price_record()["price_table"],
                                  GPT4O_MINI),
                places=6)

    def test_receipt_keeps_the_admission_approver_after_cover_lapses(self):
        # Patrol P2 (PR #1113, r4882244485): the receipt must state who
        # admitted the dispatch. A cover that no longer validates at
        # receipt time -- an approval expiring mid-request is the named
        # case -- must not rewrite the approver to automatic:{lane}.
        with tempfile.TemporaryDirectory() as tmp:
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            record_spend_approval(
                ledger, model=GPT4O_MINI, max_multiplier=5.0,
                approver="oversight", expires_at=future_expiry())
            fake = self._fake(m(GPT4O_MINI, prompt="0.00000015",
                                completion="0.0000006"))
            gov = self._gov(fake,
                            spend_approvals=load_spend_approvals(ledger))
            gov.preflight("hi", [("vote", GPT4O_MINI, 100, 0)])
            gov._spend_approvals = []  # the cover has lapsed by now
            fields = gov.receipt_fields(GPT4O_MINI, "panel")
            self.assertEqual(fields["approver"], "oversight")
            self.assertAlmostEqual(
                fields["multiplier"],
                record_multiplier(fresh_price_record()["price_table"],
                                  GPT4O_MINI),
                places=6)

    def test_receipt_without_preflight_still_recomputes(self):
        # Behavior preserved for recorders whose governor never
        # preflighted this model: the decision is computed on the spot
        # from the approvals the governor currently holds.
        with tempfile.TemporaryDirectory() as tmp:
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            record_spend_approval(
                ledger, model=GPT4O_MINI, max_multiplier=5.0,
                approver="oversight", expires_at=future_expiry())
            fake = self._fake(m(GPT4O_MINI, prompt="0.00000015",
                                completion="0.0000006"))
            gov = self._gov(fake,
                            spend_approvals=load_spend_approvals(ledger))
            fields = gov.receipt_fields(GPT4O_MINI, "panel")
            self.assertEqual(fields["approver"], "oversight")

    def test_expired_approval_does_not_admit(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            record_spend_approval(
                ledger, model=GPT4O_MINI, max_multiplier=5.0,
                approver="oversight", expires_at=future_expiry(days=-1))
            fake = self._fake(m(GPT4O_MINI))
            gov = self._gov(fake,
                            spend_approvals=load_spend_approvals(ledger))
            with self.assertRaises(Exception) as cm:
                gov.preflight("hi", [("vote", GPT4O_MINI, 100, 0)])
            self.assertIn("tier fence", str(cm.exception))

    def test_stale_record_fails_closed_for_priced_candidates(self):
        record = fresh_price_record()
        record["captured_at"] = "2026-11-03T11:00:23Z"  # the shipped age
        fake = self._fake(m(GPT4O_MINI),
                          m("google/gemma-4-31b-it:free", prompt="0",
                            completion="0"))
        gov = self._gov(fake, price_record=record)
        with self.assertRaises(Exception) as cm:
            gov.preflight("hi", [("vote", GPT4O_MINI, 100, 0)])
        self.assertIn("stale", str(cm.exception))
        # A $0 candidate makes no price decision: it still passes.
        gov.preflight("hi", [("vote", "google/gemma-4-31b-it:free", 100, 0)])

    def test_unpriced_governed_model_fails_closed(self):
        fake = self._fake(m("acme/not-in-the-record"))
        gov = self._gov(fake)
        with self.assertRaises(Exception) as cm:
            gov.preflight("hi", [("vote", "acme/not-in-the-record", 100, 0)])
        self.assertIn("not priced", str(cm.exception))

    def test_no_record_governor_keeps_library_posture(self):
        fake = self._fake(m(GPT4O_MINI, prompt="0.00000015",
                            completion="0.0000006"))
        gov = SpendGovernor(fake, "sk-test", max_cost=1.0)
        gov.preflight("hi", [("vote", GPT4O_MINI, 100, 0)])  # no fence


class OwnerTierTests(unittest.TestCase):
    """(d) owner_tier is the only path above the owner line."""

    def test_above_owner_line_refuses_even_with_an_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            record_spend_approval(
                ledger, model=GEMINI, max_multiplier=25.0,
                approver="oversight", expires_at=future_expiry())
            fake = FakeTransport(models=[m(
                GEMINI, prompt="0.000000825", completion="0.000004125")])
            gov = SpendGovernor(
                fake, "sk-test", max_cost=1.0,
                price_record=fresh_price_record(),
                spend_approvals=load_spend_approvals(ledger))
            with self.assertRaises(Exception) as cm:
                gov.preflight("hi", [("vote", GEMINI, 100, 0)])
            self.assertIn("owner line", str(cm.exception))

    def test_owner_tier_admits_above_the_line(self):
        fake = FakeTransport(models=[m(
            GEMINI, prompt="0.000000825", completion="0.000004125")])
        gov = SpendGovernor(fake, "sk-test", max_cost=1.0,
                            price_record=fresh_price_record(),
                            owner_tier=True)
        gov.preflight("hi", [("vote", GEMINI, 100, 0)])
        self.assertEqual(gov.receipt_fields(GEMINI, "panel")["approver"],
                         "owner_tier")

    def test_owner_tier_settings_flag_round_trips(self):
        self.assertFalse(config.load_settings(
            overrides=dict(KEY)).owner_tier)
        self.assertTrue(config.load_settings(
            overrides={**KEY, "owner_tier": True}).owner_tier)


class InvertedReplicationTests(unittest.TestCase):
    """The audit's replication, inverted: the default session can no
    longer reach Gemini, and a paid session's fence fires pre-spend."""

    def test_default_session_panel_never_dispatches_gemini(self):
        from harness.panel import panel_judge
        settings = config.load_settings(overrides=dict(KEY))
        pool = list(settings.panel_pool)
        self.assertNotIn(GEMINI, pool)
        fake = _PanelFake(
            models=[m(mid, prompt="0", completion="0") for mid in pool]
                   + [m(settings.judge, prompt="0", completion="0")],
            answer_model="__none__")
        gov = SpendGovernor(fake, "sk-test", max_cost=1.0,
                            price_record=fresh_price_record())
        with tempfile.TemporaryDirectory() as tmp:
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            ledger.ensure_offered_task_id("t-inv", source="test")
            with self.assertRaises(HarnessError):
                panel_judge(transport=fake, api_key="sk-test", governor=gov,
                            prompt="Replication question?", panel=pool,
                            judge=settings.judge, max_panelists=3,
                            ledger=ledger, task_id="t-inv", free_tier=True)
        self.assertNotIn(GEMINI, fake.posts)
        self.assertNotIn(GEMINI + ":floor", fake.posts)

    def test_paid_session_fence_refuses_before_any_dispatch(self):
        from harness.panel import panel_judge
        pool = list(config.DEFAULT_PANEL_PAID)
        fake = _PanelFake(
            models=[m(mid) for mid in pool]
                   + [m(config.DEFAULT_JUDGE_PAID)],
            answer_model="__none__")
        gov = SpendGovernor(fake, "sk-test", max_cost=1.0,
                            price_record=fresh_price_record())
        with tempfile.TemporaryDirectory() as tmp:
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            ledger.ensure_offered_task_id("t-inv", source="test")
            with self.assertRaises(Exception) as cm:
                panel_judge(transport=fake, api_key="sk-test", governor=gov,
                            prompt="Replication question?", panel=pool,
                            judge=config.DEFAULT_JUDGE_PAID, max_panelists=3,
                            ledger=ledger, task_id="t-inv")
        self.assertIn("tier fence", str(cm.exception))
        self.assertEqual(fake.posts, [])

    def test_approved_dispatch_proceeds_and_stamps_the_row(self):
        from harness.panel import panel_judge
        judge = "google/gemma-4-31b-it:free"
        with tempfile.TemporaryDirectory() as tmp:
            ledger = AutonomyLedger(os.path.join(tmp, "ledger.jsonl"))
            ledger.ensure_offered_task_id("t-inv", source="test")
            record_spend_approval(
                ledger, model=GPT4O_MINI, max_multiplier=5.0,
                approver="oversight", expires_at=future_expiry())
            fake = _PanelFake(
                models=[m(GPT4O_MINI, prompt="0.00000015",
                          completion="0.0000006"),
                        m(judge, prompt="0", completion="0")],
                answer_model=GPT4O_MINI)
            gov = SpendGovernor(
                fake, "sk-test", max_cost=1.0,
                price_record=fresh_price_record(),
                spend_approvals=load_spend_approvals(ledger))
            result = panel_judge(
                transport=fake, api_key="sk-test", governor=gov,
                prompt="Should this ship?", panel=[GPT4O_MINI], judge=judge,
                max_panelists=1, ledger=ledger, task_id="t-inv")
            self.assertEqual([r["model"] for r in result["panel_results"]],
                             [GPT4O_MINI])
            rows = [e for e in ledger.entries()
                    if e.get("event") == "model_result"
                    and e.get("model") == GPT4O_MINI]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["approver"], "oversight")
            self.assertAlmostEqual(
                rows[0]["multiplier"],
                record_multiplier(fresh_price_record()["price_table"],
                                  GPT4O_MINI),
                places=6)
            self.assertEqual(rows[0]["receipt_id"], rows[0]["hash"])


class SessionWiringTests(unittest.TestCase):
    """(c) session construction always wires the fence."""

    def test_fence_kwargs_tolerates_a_stub_settings_object(self):
        # The economics branch-coverage suite drives governor_for with a
        # bare Mock settings object whose ledger_path auto-vivifies to a
        # non-path value. The fence wiring must read that as "no verified
        # approvals" (fail-closed for above-1x), never as a construction
        # crash -- session construction behaves as it did pre-cure.
        from unittest.mock import Mock

        from harness.session import _fence_kwargs
        kwargs = _fence_kwargs(Mock())
        self.assertEqual(kwargs["spend_approvals"], ())
        self.assertIs(kwargs["owner_tier"], False)
        self.assertIsNotNone(kwargs["price_record"])

    def test_governor_for_carries_the_record_and_ledger_approvals(self):
        from unittest.mock import patch

        from harness.session import governor_for
        with tempfile.TemporaryDirectory() as tmp:
            ledger_path = os.path.join(tmp, "ledger.jsonl")
            ledger = AutonomyLedger(ledger_path)
            record_spend_approval(
                ledger, model=GPT4O_MINI, max_multiplier=5.0,
                approver="oversight", expires_at=future_expiry())
            settings = config.load_settings(overrides={
                "use_meta": True, "meta_key": "test-meta-key",
                "ledger_path": ledger_path})
            # Staleness as an explicit fixture state: the shipped
            # record's own prices under an aged capture stamp. At the
            # #1113 pin the shipped snapshot itself was stale (captured
            # 2026-11-03); the S2 refresh (#1110) made the committed
            # record fresh, so the stale state is constructed here and
            # the fail-closed assertion below runs at full strength
            # regardless of the committed file's age.
            stale_record = load_tier_snapshot()
            stale_record["captured_at"] = "2026-11-03T11:00:23Z"
            with patch("harness.routing_table.load_tier_snapshot",
                       return_value=stale_record):
                _key, gov = governor_for(settings)
            # The shipped record is wired in, and the ledger's verified
            # approval was loaded with it.
            self.assertIsNotNone(gov._price_record)
            self.assertEqual(len(gov._spend_approvals), 1)
            self.assertEqual(gov._spend_approvals[0]["approver"],
                             "oversight")
            # The wired record is stale (past its 14-day window), so
            # the wired fence fails closed on it -- GD-1 operating as
            # decided.
            _mult, _approver, refusal = gov._fence_decision(GPT4O_MINI)
            self.assertIn("stale", refusal)


if __name__ == "__main__":
    unittest.main()
