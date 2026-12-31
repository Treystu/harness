"""Hermetic exact receipt, race, and merge PUT/readback regressions."""

from contextlib import contextmanager
import threading
import unittest
from driver_core import merge_guard as mg

HEAD_A, HEAD_B, BASE, MERGE_SHA = (x * 40 for x in "abcd")
PR, COMMENT, OWNER = 958, 7359153253, 6300031
REPO = "Treystu/harness"
CONTEXTS = ("CircleCI: tests", "CircleCI: lint")


def auth_body(**changes):
    fields = dict(
        pr_number=PR,
        head=HEAD_A,
        base=BASE,
        repository=REPO,
        comment_id=COMMENT,
        owner_id=OWNER,
        gate="proceed/0.96/0.16",
    )
    return "Gate authorization.\n" + mg.receipt_block(**{**fields, **changes})


class MergeGuardTests(unittest.TestCase):
    def setUp(self):
        self.body = auth_body()
        self.calls = []
        self.head, self.base, self.stop, self.state = HEAD_A, BASE, False, "open"
        self.is_authorized, self.lease = True, threading.Lock()
        self.contexts = dict.fromkeys(CONTEXTS, "success")
        self.lease_available = True
        self.readback = dict(
            repository=REPO, pr=PR, head=HEAD_A, base=BASE, merged=True, merge_sha=MERGE_SHA
        )

    @contextmanager
    def acquire(self):
        acquired = self.lease_available and self.lease.acquire(blocking=False)
        try:
            yield acquired
        finally:
            if acquired:
                self.lease.release()

    def authority(self, pr):
        return dict(
            repository=REPO,
            pr=pr,
            head=self.head,
            base=self.base,
            comment=COMMENT,
            owner=OWNER,
            body_hash=mg.body_hash(self.body),
            authorized=self.is_authorized,
            reserved=False,
        )

    def ci(self, pr, head, base):
        return dict(
            repository=REPO,
            pr=pr,
            head=head,
            base=base,
            complete=True,
            up_to_date=True,
            contexts=self.contexts,
        )

    def merge(self, pr, head):
        self.calls.append((pr, head))
        self.state = "merged"
        return (200, {"merged": True, "sha": MERGE_SHA})

    def evidence(self, **kw):
        return {
            **dict(
                pr_number=PR,
                expected_body_hash=mg.body_hash(self.body),
                repository=REPO,
                comment_id=COMMENT,
                owner_id=OWNER,
                required_contexts=CONTEXTS,
                read_pr_head=lambda pr: self.head,
                read_pr_base=lambda pr: self.base,
                read_stop_state=lambda: self.stop,
                read_pr_state=lambda pr: self.state,
                read_authorization_body=lambda: self.body,
                read_authority=self.authority,
                read_ci=self.ci,
            ),
            **kw,
        }

    def run_guard(self, **kw):
        args = dict(
            merge=self.merge, acquire_lease=self.acquire, read_merge_state=lambda pr: self.readback
        )
        args.update(self.evidence(**kw))
        return mg.guarded_merge(**args)

    def refuse(self, expected, **kw):
        before = len(self.calls)
        result = self.run_guard(**kw)
        self.assertEqual(result["verdict"], expected)
        self.assertFalse(result["authorized"])
        self.assertFalse(result["merge_attempted"])
        self.assertEqual(len(self.calls), before)
        self.assertIn("merge call was not made", mg.refusal_filing(result))
        return result

    def test_authorized_only_once_and_exact_cas_sha(self):
        result = self.run_guard()
        self.assertEqual(result["verdict"], mg.VERDICT_AUTHORIZED)
        self.assertIs(result["merged"], True)
        self.assertEqual(self.calls, [(PR, HEAD_A)])
        self.assertEqual(result["http_status"], 200)
        self.refuse(mg.VERDICT_PR_NOT_OPEN)

    def test_verify_alone_no_merge(self):
        self.assertTrue(mg.verify_merge(**self.evidence())["authorized"])
        self.assertEqual(self.calls, [])

    def test_head_moved(self):
        self.head = HEAD_B
        result = self.refuse(mg.VERDICT_HEAD_MOVED)
        self.assertEqual(result["authorized_head"], HEAD_A)

    def test_base_moved(self):
        self.base = HEAD_B
        self.refuse(mg.VERDICT_BASE_MOVED)

    def test_body_edit_and_empty_hash(self):
        old = mg.body_hash(self.body)
        self.body += "\nmaterial edit"
        self.refuse(mg.VERDICT_BODY_HASH_MISMATCH, expected_body_hash=old)
        self.refuse(mg.VERDICT_UNREADABLE, expected_body_hash="")

    def test_no_receipt_and_nonstring(self):
        self.body = "Trust me."
        self.refuse(mg.VERDICT_NO_RECEIPT)
        self.refuse(mg.VERDICT_UNREADABLE, read_authorization_body=lambda: None)

    def test_receipt_identity_mismatch(self):
        for changes in (
            {"repository": "Elsewhere/repo"},
            {"pr_number": 999},
            {"comment_id": 42},
            {"owner_id": 42},
        ):
            with self.subTest(changes=changes):
                self.body = auth_body(**changes)
                self.refuse(mg.VERDICT_RECEIPT_MALFORMED)

    def test_nonaffirmative_and_ambiguous_receipts(self):
        original = self.body
        malformed = [
            auth_body(verdict=x) for x in ("deny", "fail", "escalate", "revoked", "PROCEED")
        ]
        malformed += [
            auth_body(gate="deny"),
            original + "\n" + original,
            original.replace("verdict: proceed", "verdict: deny\nverdict: proceed"),
            original.replace("head: ", "unknown: foo\nhead: "),
            original.replace("END-MERGE-RECEIPT", "garbage\nEND-MERGE-RECEIPT"),
            original.replace("END-MERGE-RECEIPT", ""),
            auth_body(head="aaaaaaaa"),
        ]
        for self.body in malformed:
            with self.subTest(body=self.body):
                self.refuse(mg.VERDICT_RECEIPT_MALFORMED)

    def test_required_readers_and_policy(self):
        for name in (
            "read_pr_head",
            "read_pr_base",
            "read_stop_state",
            "read_pr_state",
            "read_authority",
            "read_ci",
            "read_authorization_body",
            "acquire_lease",
            "read_merge_state",
        ):
            with self.subTest(reader=name):
                self.refuse(mg.VERDICT_UNREADABLE, **{name: None})
        self.refuse(mg.VERDICT_UNREADABLE, required_contexts=())

    def test_stop_unknown_versus_explicit_false(self):
        self.stop = True
        self.refuse(mg.VERDICT_STOP_IN_FORCE)
        for self.stop in (None, "", 0, "owner-stop"):
            self.refuse(mg.VERDICT_UNREADABLE)

    def test_owner_revoked_unknown_reserved(self):
        self.is_authorized = False
        self.refuse(mg.VERDICT_AUTHORITY)
        self.is_authorized = True
        self.refuse(mg.VERDICT_AUTHORITY, read_authority=lambda pr: None)
        self.refuse(
            mg.VERDICT_AUTHORITY, read_authority=lambda pr: {**self.authority(pr), "owner": 0}
        )
        self.refuse(
            mg.VERDICT_AUTHORITY, read_authority=lambda pr: {**self.authority(pr), "reserved": True}
        )
        self.refuse(
            mg.VERDICT_AUTHORITY, read_authority=lambda pr: {**self.authority(pr), "reserved": None}
        )

    def test_ci_required_current_complete(self):
        for changes in (
            {"head": HEAD_B},
            {"base": HEAD_B},
            {"complete": False},
            {"up_to_date": False},
            {"contexts": {}},
            {"contexts": {CONTEXTS[0]: "success", CONTEXTS[1]: "pending"}},
        ):
            self.refuse(mg.VERDICT_CI, read_ci=lambda pr, h, b: {**self.ci(pr, h, b), **changes})

    def test_unreadable_reader(self):
        def down(*a):
            raise OSError("fixture unavailable")

        for reader in (
            "read_pr_head",
            "read_authorization_body",
            "read_authority",
            "read_ci",
            "read_stop_state",
        ):
            self.refuse(mg.VERDICT_UNREADABLE, **{reader: down})

    def test_stop_arrives_after_ci_pass(self):
        def ci(pr, h, b):
            self.stop = True
            return self.ci(pr, h, b)

        self.refuse(mg.VERDICT_STOP_IN_FORCE, read_ci=ci)

    def test_head_base_authority_change_between_evidence_reads(self):
        for field, moved, expected in (
            ("head", HEAD_B, mg.VERDICT_HEAD_MOVED),
            ("base", HEAD_B, mg.VERDICT_BASE_MOVED),
            ("is_authorized", False, mg.VERDICT_AUTHORITY),
        ):
            self.head, self.base, self.is_authorized = HEAD_A, BASE, True

            def ci(pr, h, b):
                response = self.ci(pr, h, b)
                setattr(self, field, moved)
                return response

            self.refuse(expected, read_ci=ci)

    def test_second_actor_lease_race(self):
        with self.acquire():
            self.refuse(mg.VERDICT_LEASE)
        self.assertTrue(self.run_guard()["merged"])

    def test_actual_two_threads_compete_for_shared_lease(self):
        entered, release = threading.Event(), threading.Event()
        results = []

        def blocked(pr, head):
            entered.set()
            self.assertTrue(release.wait(3))
            return self.merge(pr, head)

        first = threading.Thread(target=lambda: results.append(self.run_guard(merge=blocked)))
        first.start()
        try:
            self.assertTrue(entered.wait(3))
            second = self.run_guard()
            self.assertEqual(second["verdict"], mg.VERDICT_LEASE)
            self.assertFalse(second["merge_attempted"])
        finally:
            release.set()
            first.join(3)
        self.assertFalse(first.is_alive())
        self.assertTrue(results[0]["merged"])
        self.assertEqual(len(self.calls), 1)

    def test_ci_changes_between_reads(self):
        count = 0

        def ci(pr, h, b):
            nonlocal count
            count += 1
            result = self.ci(pr, h, b)
            return result if count == 1 else {**result, "contexts": {CONTEXTS[0]: "failure"}}

        self.refuse(mg.VERDICT_CI, read_ci=ci)

    def test_http_failure_retains_status_body_target(self):
        self.readback["merged"] = False

        def failed(pr, head):
            self.calls.append((pr, head))
            return (405, {"merged": False, "message": "Merge already in progress"})

        result = self.run_guard(merge=failed)
        self.assertEqual(result["verdict"], mg.VERDICT_FAILED)
        self.assertIs(result["merged"], False)
        self.assertEqual(result["http_status"], 405)
        self.assertIn("Merge already in progress", result["response_body"])
        self.assertIn("/repos/Treystu/harness/pulls/958/merge", mg.refusal_filing(result))
        self.assertNotIn("merge call was not made", mg.refusal_filing(result))
        self.assertEqual(len(self.calls), 1)

    def test_502_timeout_readback_conflict_no_retry(self):
        class Failure(Exception):
            status = 502
            body = "fixture proxy fault"

        def failed(pr, head):
            self.calls.append((pr, head))
            raise Failure()

        result = self.run_guard(merge=failed)
        self.assertIsNone(result["merged"])
        self.assertEqual(result["http_status"], 502)
        self.assertEqual(result["response_body"], "fixture proxy fault")
        self.assertEqual(len(self.calls), 1)

    def test_success_requires_exact_independent_readback(self):
        for readback in (
            None,
            {**self.readback, "merged": False},
            {**self.readback, "merge_sha": HEAD_B},
            {**self.readback, "base": HEAD_B},
            {**self.readback, "repository": "other/repo"},
        ):
            self.state = "open"
            result = self.run_guard(read_merge_state=lambda pr: readback)
            self.assertEqual(result["verdict"], mg.VERDICT_UNCONFIRMED)
            self.assertIsNone(result["merged"])
        self.assertEqual(len(self.calls), 5)

    def test_http200_merged_false_never_passes(self):
        result = self.run_guard(merge=lambda pr, head: (200, {"merged": False}))
        self.assertIsNone(result["merged"])
        self.assertEqual(result["verdict"], mg.VERDICT_UNCONFIRMED)
        self.readback["merged"] = False
        result = self.run_guard(merge=lambda pr, head: (200, {"merged": False}))
        self.assertIs(result["merged"], False)
        self.assertEqual(result["verdict"], mg.VERDICT_FAILED)


if __name__ == "__main__":
    unittest.main()
