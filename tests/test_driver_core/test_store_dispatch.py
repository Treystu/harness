"""Store-native dispatch intake: the C1 store is the queue's only home.

Each acceptance property gets its own fixture, against the real C1 store
(``scripts.driver_state_store``) and its real claim gate -- the intake is
exercised through the machine it rides, not a double of it:

1. bounded claim -- the claim path touches a constant number of single
   records no matter how much history the store carries, and never lists
   records at all;
2. atomic claim -- two driver instances racing one dispatch produce
   exactly one claim;
3. idempotent re-delivery -- filing and discharging again after a
   simulated crash resume the same records and duplicate nothing;
4. mirror isolation -- a mirror that fails on every post leaves the
   dispatch's claim and discharge untouched, and catches up later;
5. single home -- the module carries no GitHub-reading machinery, and
   the whole lifecycle runs with the poster never called until the
   mirror step itself runs.
"""
import ast
import hashlib
import json
import tempfile
import threading
import unittest
from pathlib import Path

from driver_core import store_dispatch
from driver_core.store_dispatch import DispatchRefused
from scripts import driver_state_store as state_store

SHA = "9f073d69a8f2059f4c14f75d8b52dbdc483e1fac"
THREAD = "30cf9748"


def _payload(text="hello world"):
    return {"app": "notepad", "text": text, "save_as": None,
            "close_app": True}


class IntakeCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "state"
        self.store = state_store.Store(root=self.root, sha=SHA)
        self.gate = state_store.ClaimGate(self.store)

    def file(self, dispatch_id="gui-1", **overrides):
        kwargs = {"kind": "gui_task", "payload": _payload(),
                  "lane": "lane-1"}
        kwargs.update(overrides)
        return store_dispatch.file_dispatch(
            self.store, dispatch_id, **kwargs)

    def claim(self, dispatch_id="gui-1"):
        return store_dispatch.claim_dispatch(
            self.store, self.gate, dispatch_id, thread=THREAD)

    def record_files(self, kind):
        directory = self.root / kind
        if not directory.is_dir():
            return []
        return sorted(path.name for path in directory.glob("*.json"))


class WriterTests(IntakeCase):
    def test_a_filed_dispatch_is_a_schema_versioned_store_record(self):
        record, created = self.file()
        self.assertTrue(created)
        self.assertEqual(record["schema"], store_dispatch.DISPATCH_SCHEMA)
        self.assertEqual(record["kind"], "dispatch")
        self.assertEqual(record["dispatch"], "gui-1")
        self.assertEqual(record["dispatch_kind"], "gui_task")
        self.assertEqual(record["payload"], _payload())
        self.assertEqual(record["state"], "armed")
        self.assertEqual(record["mirror"], "pending")
        self.assertEqual(record["sha"], SHA)
        self.assertEqual(record["text_sha256"],
                         store_dispatch.payload_sha256(_payload()))
        self.assertEqual(self.record_files("dispatch"), ["gui-1.json"])

    def test_the_payload_digest_is_canonical(self):
        left = store_dispatch.payload_sha256({"b": 1, "a": {"d": 4, "c": 3}})
        right = store_dispatch.payload_sha256({"a": {"c": 3, "d": 4}, "b": 1})
        self.assertEqual(left, right)
        self.assertEqual(
            left,
            hashlib.sha256(json.dumps(
                {"a": {"c": 3, "d": 4}, "b": 1},
                sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest())

    def test_refiling_the_same_payload_returns_the_same_record(self):
        first, created = self.file()
        again, created_again = self.file()
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(again, first)
        self.assertEqual(self.record_files("dispatch"), ["gui-1.json"])

    def test_refiling_a_different_payload_under_a_spent_id_refuses(self):
        self.file()
        with self.assertRaises(DispatchRefused):
            self.file(payload=_payload("different text"))

    def test_an_id_held_by_a_foreign_record_is_not_adopted(self):
        self.store.write(state_store.KIND_DISPATCH, "gui-1", {
            "dispatch": "gui-1", "lane": "lane-1",
            "text_sha256": "a" * 64, "state": "armed"})
        with self.assertRaises(DispatchRefused):
            self.file()

    def test_filing_refuses_unshaped_input(self):
        for kwargs in ({"kind": ""}, {"lane": ""},
                       {"payload": ["not", "a", "mapping"]},
                       {"payload": {"bad": object()}}):
            with self.subTest(kwargs=sorted(kwargs)):
                with self.assertRaises(DispatchRefused):
                    self.file(**kwargs)
        with self.assertRaises(DispatchRefused):
            self.file("not a plain id")
        self.assertEqual(self.record_files("dispatch"), [])

    def test_pending_dispatches_reads_the_store_only(self):
        self.file("gui-1")
        self.file("gui-2")
        self.store.write(state_store.KIND_DISPATCH, "legacy-1", {
            "dispatch": "legacy-1", "lane": "lane-1",
            "text_sha256": "b" * 64, "state": "armed"})
        self.claim("gui-1")
        store_dispatch.discharge_dispatch(
            self.store, self.gate, "gui-1", "delivered")
        pending = store_dispatch.pending_dispatches(self.store)
        self.assertEqual([r["item"] for r in pending], ["gui-2"])


class LifecycleTests(IntakeCase):
    def test_claim_and_delivered_discharge_consume_the_dispatch(self):
        self.file()
        claim = self.claim()
        self.assertEqual(claim["state"], "claimed")
        receipt = store_dispatch.discharge_dispatch(
            self.store, self.gate, "gui-1", "delivered",
            detail="typed and closed")
        self.assertEqual(receipt["state"], "delivered")
        record = store_dispatch.read_dispatch(self.store, "gui-1")
        self.assertEqual(record["state"], "consumed")
        claim_after = self.store.read(state_store.KIND_CLAIM, "gui-1")
        self.assertEqual(claim_after["state"], "released")

    def test_a_second_claim_while_claimed_is_refused_by_the_gate(self):
        self.file()
        self.claim()
        other_store = state_store.Store(root=self.root, sha=SHA)
        other_gate = state_store.ClaimGate(other_store)
        with self.assertRaises(state_store.ClaimRefused):
            store_dispatch.claim_dispatch(
                other_store, other_gate, "gui-1", thread="742ec55d")

    def test_failed_discharge_leaves_the_dispatch_armed_and_reclaimable(self):
        self.file()
        self.claim()
        receipt = store_dispatch.discharge_dispatch(
            self.store, self.gate, "gui-1", "failed", detail="app not found")
        self.assertEqual(receipt["state"], "failed")
        record = store_dispatch.read_dispatch(self.store, "gui-1")
        self.assertEqual(record["state"], "armed")
        phase, _ = store_dispatch.resume_dispatch(self.store, "gui-1")
        self.assertEqual(phase, "armed")
        self.claim()
        receipt = store_dispatch.discharge_dispatch(
            self.store, self.gate, "gui-1", "delivered")
        self.assertEqual(receipt["state"], "delivered")
        self.assertEqual(
            store_dispatch.read_dispatch(self.store, "gui-1")["state"],
            "consumed")

    def test_claim_and_discharge_refusals_name_themselves(self):
        with self.assertRaises(DispatchRefused):
            self.claim("ghost-1")
        with self.assertRaises(DispatchRefused):
            store_dispatch.discharge_dispatch(
                self.store, self.gate, "ghost-1", "delivered")
        self.file()
        with self.assertRaises(DispatchRefused):
            store_dispatch.discharge_dispatch(
                self.store, self.gate, "gui-1", "exploded")
        self.claim()
        store_dispatch.discharge_dispatch(
            self.store, self.gate, "gui-1", "delivered")
        with self.assertRaises(DispatchRefused):
            self.claim()
        with self.assertRaises(DispatchRefused):
            store_dispatch.discharge_dispatch(
                self.store, self.gate, "gui-1", "failed")


class CountingStore:
    """A store proxy that counts every call the claim path makes."""

    def __init__(self, inner):
        self.inner = inner
        self.calls = []

    def __getattr__(self, name):
        target = getattr(self.inner, name)
        if not callable(target):
            return target

        def counted(*args, **kwargs):
            self.calls.append(name)
            return target(*args, **kwargs)

        return counted


class BoundedClaimTests(IntakeCase):
    """Acceptance 1: claim cost is independent of dispatch history."""

    HISTORY = 400

    def _prefill_history(self):
        for index in range(self.HISTORY):
            item = f"hist-{index}"
            self.store.write(state_store.KIND_DISPATCH, item, {
                "dispatch": item, "lane": "lane-1",
                "text_sha256": "c" * 64, "state": "consumed"})
            self.store.write(state_store.KIND_RECEIPT, item, {
                "dispatch": item, "state": "delivered"})
            self.store.write(state_store.KIND_CLAIM, item, {
                "dispatch": item, "thread": THREAD, "state": "released",
                "claimed_at": "2026-12-01T00:00:00Z",
                "expires_at": "2026-12-01T00:15:00Z"})

    def _claim_through_counting_store(self):
        counting = CountingStore(self.store)
        gate = state_store.ClaimGate(counting)
        store_dispatch.claim_dispatch(
            counting, gate, "gui-1", thread=THREAD)
        return counting.calls

    def test_claim_operations_do_not_grow_with_history(self):
        self.file()
        bare = self._claim_through_counting_store()
        # Release the claim so the same dispatch can be claimed again
        # through the counting store once history exists.
        self.store.release("gui-1")
        self._prefill_history()
        loaded = self._claim_through_counting_store()
        self.assertEqual(sorted(bare), sorted(loaded),
                         "the claim path's store operations must be the "
                         "same with an empty store and a full one")
        self.assertNotIn("records", loaded,
                         "the claim path must never scan the store")
        self.assertNotIn("pending_mirror", loaded)
        self.assertLessEqual(len(loaded), 8,
                             "the claim is a bounded set of single-record "
                             "reads plus the gate's one claim write")


class AtomicClaimTests(IntakeCase):
    """Acceptance 2: two racing claimants, exactly one claim succeeds."""

    def test_racing_instances_claim_exactly_once(self):
        for round_ in range(12):
            dispatch_id = f"race-{round_}"
            self.file(dispatch_id)
            stores = [state_store.Store(root=self.root, sha=SHA)
                      for _ in range(2)]
            gates = [state_store.ClaimGate(store) for store in stores]
            barrier = threading.Barrier(2)
            outcomes = []

            def racer(index):
                barrier.wait(timeout=10)
                try:
                    store_dispatch.claim_dispatch(
                        stores[index], gates[index], dispatch_id,
                        thread=f"thread-{index}")
                    outcomes.append("claimed")
                except state_store.ClaimRefused:
                    outcomes.append("refused")

            threads = [threading.Thread(target=racer, args=(index,))
                       for index in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)
            self.assertEqual(sorted(outcomes), ["claimed", "refused"],
                             f"round {round_}: exactly one racer may hold "
                             "the dispatch")
            claim = self.store.read(state_store.KIND_CLAIM, dispatch_id)
            self.assertEqual(claim["state"], "claimed")


class IdempotentRedeliveryTests(IntakeCase):
    """Acceptance 3: a crash re-reads state; nothing is duplicated."""

    def test_crash_between_claim_and_discharge_resumes_clean(self):
        self.file()
        self.claim()
        # The crash: every handle is dropped and rebuilt on the same root.
        store = state_store.Store(root=self.root, sha=SHA)
        gate = state_store.ClaimGate(store)
        phase, claim = store_dispatch.resume_dispatch(store, "gui-1")
        self.assertEqual(phase, "claimed")
        self.assertEqual(claim["state"], "claimed")
        receipt = store_dispatch.discharge_dispatch(
            store, gate, "gui-1", "delivered")
        self.assertEqual(receipt["state"], "delivered")
        # Re-delivery of the same filing changes nothing.
        record, created = store_dispatch.file_dispatch(
            store, "gui-1", kind="gui_task", payload=_payload(),
            lane="lane-1")
        self.assertFalse(created)
        self.assertEqual(record["state"], "consumed")
        # A second discharge returns the same single receipt.
        again = store_dispatch.discharge_dispatch(
            store, gate, "gui-1", "delivered")
        self.assertEqual(again["state"], "delivered")
        self.assertEqual(self.record_files("dispatch"), ["gui-1.json"])
        self.assertEqual(self.record_files("receipt"), ["gui-1.json"])
        phase, _ = store_dispatch.resume_dispatch(store, "gui-1")
        self.assertEqual(phase, "discharged")

    def test_crash_between_receipt_and_release_completes_the_discharge(self):
        self.file()
        self.claim()
        # The gate's first half landed; its release never ran.
        self.store.receipt("gui-1", "delivered", dispatch="gui-1")
        receipt = store_dispatch.discharge_dispatch(
            self.store, self.gate, "gui-1", "delivered")
        self.assertEqual(receipt["state"], "delivered")
        claim = self.store.read(state_store.KIND_CLAIM, "gui-1")
        self.assertEqual(claim["state"], "released")
        self.assertEqual(
            store_dispatch.read_dispatch(self.store, "gui-1")["state"],
            "consumed")
        self.assertEqual(self.record_files("receipt"), ["gui-1.json"])

    def test_resume_reports_each_phase_from_the_store(self):
        self.assertEqual(store_dispatch.resume_dispatch(self.store, "gui-1"),
                         ("absent", None))
        self.file()
        phase, _ = store_dispatch.resume_dispatch(self.store, "gui-1")
        self.assertEqual(phase, "armed")
        self.claim()
        phase, _ = store_dispatch.resume_dispatch(self.store, "gui-1")
        self.assertEqual(phase, "claimed")
        store_dispatch.discharge_dispatch(
            self.store, self.gate, "gui-1", "delivered")
        phase, _ = store_dispatch.resume_dispatch(self.store, "gui-1")
        self.assertEqual(phase, "discharged")


class Poster:
    """The mirror's filing hand: records calls, fails on demand."""

    def __init__(self):
        self.calls = []
        self.failing = True

    def __call__(self, record, text):
        self.calls.append((record.get("kind"), record.get("item"), text))
        if self.failing:
            raise RuntimeError("mirror unavailable")
        return f"comment-{len(self.calls)}"


class MirrorIsolationTests(IntakeCase):
    """Acceptance 4: the mirror fails alone; the dispatch never notices."""

    def test_a_dead_mirror_never_blocks_claim_or_discharge(self):
        poster = Poster()
        self.file()
        self.claim()
        store_dispatch.discharge_dispatch(
            self.store, self.gate, "gui-1", "delivered")
        self.assertEqual(poster.calls, [],
                         "filing, claiming and discharging must not "
                         "touch the mirror at all")
        result = store_dispatch.mirror_pending(self.store, poster)
        self.assertEqual(result["mirrored"], [])
        self.assertEqual(
            sorted((kind, item) for kind, item, _ in result["failed"]),
            [("dispatch", "gui-1"), ("receipt", "gui-1")])
        self.assertTrue(all("mirror unavailable" in error
                            for _, _, error in result["failed"]))
        # The dispatch's state is exactly where the store left it.
        self.assertEqual(
            store_dispatch.read_dispatch(self.store, "gui-1")["state"],
            "consumed")
        self.assertEqual(
            store_dispatch.read_dispatch(self.store, "gui-1")["mirror"],
            "pending")
        # The mirror catches up later, on its own retry.
        poster.failing = False
        result = store_dispatch.mirror_pending(self.store, poster)
        self.assertEqual(sorted(result["mirrored"]),
                         [("dispatch", "gui-1"), ("receipt", "gui-1")])
        self.assertEqual(result["failed"], [])
        record = store_dispatch.read_dispatch(self.store, "gui-1")
        self.assertEqual(record["mirror"], "mirrored")
        self.assertTrue(record["mirror_comment"].startswith("comment-"))
        self.assertEqual(record["state"], "consumed")

    def test_the_mirror_carries_the_dispatch_id_and_skips_foreign_records(self):
        self.store.hold("other-1", "a hold", fingerprint="fp")
        self.store.write(state_store.KIND_DISPATCH, "legacy-1", {
            "dispatch": "legacy-1", "lane": "lane-1",
            "text_sha256": "d" * 64, "state": "armed",
            "mirror": "pending"})
        self.file()
        poster = Poster()
        poster.failing = False
        result = store_dispatch.mirror_pending(self.store, poster)
        self.assertEqual(result["mirrored"], [("dispatch", "gui-1")])
        self.assertEqual(len(poster.calls), 1)
        _, _, text = poster.calls[0]
        self.assertIn("gui-1", text)
        self.assertIn("store-dispatch", text)


class SingleHomeTests(IntakeCase):
    """Acceptance 5: no code path reads GitHub for dispatch state."""

    def test_the_module_carries_no_network_or_github_machinery(self):
        source = Path(store_dispatch.__file__).read_text(encoding="utf-8")
        for token in ("urllib", "http.client", "api.github.com",
                      "requests.", "subprocess", "socket", "gh api",
                      "list_comments", "get_issue"):
            self.assertNotIn(token, source,
                             f"store_dispatch must not carry {token!r}: "
                             "the store is the only state surface")
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    imported.add(".relative")
                else:
                    imported.add(node.module or "")
        self.assertLessEqual(
            imported,
            {"__future__", "hashlib", "json", "re", ".relative"},
            "the intake imports stdlib and its own package only; the "
            "store and the mirror hand arrive by injection")

    def test_the_lifecycle_needs_no_mirror_and_no_network(self):
        poster = Poster()
        self.file()
        self.assertEqual(
            [r["item"] for r in
             store_dispatch.pending_dispatches(self.store)], ["gui-1"])
        self.claim()
        store_dispatch.discharge_dispatch(
            self.store, self.gate, "gui-1", "delivered")
        phase, _ = store_dispatch.resume_dispatch(self.store, "gui-1")
        self.assertEqual(phase, "discharged")
        self.assertEqual(poster.calls, [],
                         "discovery, claim, discharge and resume all "
                         "answered from the store; the poster is the "
                         "mirror step's alone")


if __name__ == "__main__":
    unittest.main()
