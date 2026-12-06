"""Hermetic tests for the merge-path check (driver_core/merge_guard.py).

The fixture scenario is the #958 shape: an authorization issued for one
head, the head moved afterwards, and a merge attempted on the dead
authorization. The guard must refuse by name and the merge function must
never be called.
"""

import unittest

from driver_core import merge_guard as mg

HEAD_A = "a" * 40
HEAD_B = "b" * 40
PR = 958


def auth_body(head=HEAD_A, pr=PR):
    return ("Gate authorization: merge approved.\n\n"
            + mg.receipt_block(pr_number=pr, head=head,
                               gate="proceed/0.96/0.16")
            + "\n\nReceipt recorded on the landing surface.")


class MergeGuardTests(unittest.TestCase):
    def setUp(self):
        self.body = auth_body()
        self.hash = mg.body_hash(self.body)
        self.merged = []

    def _merge(self, pr, head):
        self.merged.append((pr, head))
        return "merged-sha"

    def _guarded(self, *, head_now=HEAD_A, body=None, hash_=None):
        return mg.guarded_merge(
            pr_number=PR,
            expected_body_hash=self.hash if hash_ is None else hash_,
            read_pr_head=lambda pr: head_now,
            read_authorization_body=lambda: self.body if body is None else body,
            merge=self._merge)

    def test_authorized_merge_executes_at_the_current_head(self):
        result = self._guarded()
        self.assertEqual(result["verdict"], mg.VERDICT_AUTHORIZED)
        self.assertTrue(result["merged"])
        self.assertEqual(self.merged, [(PR, HEAD_A)])

    def test_head_moved_after_authorization_refuses_and_never_merges(self):
        result = self._guarded(head_now=HEAD_B)
        self.assertEqual(result["verdict"], mg.VERDICT_HEAD_MOVED)
        self.assertEqual(result["authorized_head"], HEAD_A)
        self.assertEqual(self.merged, [])

    def test_edited_authorization_body_fails_the_hash_binding(self):
        tampered = self.body + "\nAlso merge everything else."
        result = self._guarded(body=tampered)
        self.assertEqual(result["verdict"], mg.VERDICT_BODY_HASH_MISMATCH)
        self.assertEqual(self.merged, [])

    def test_missing_receipt_block_refuses(self):
        plain = "Gate says proceed, trust me."
        result = self._guarded(body=plain, hash_=mg.body_hash(plain))
        self.assertEqual(result["verdict"], mg.VERDICT_NO_RECEIPT)
        self.assertEqual(self.merged, [])

    def test_empty_authorization_body_refuses_as_no_receipt(self):
        result = self._guarded(body="", hash_="")
        self.assertEqual(result["verdict"], mg.VERDICT_NO_RECEIPT)
        self.assertEqual(self.merged, [])

    def test_receipt_for_another_pr_is_malformed_for_this_merge(self):
        other = auth_body(pr=999)
        result = self._guarded(body=other, hash_=mg.body_hash(other))
        self.assertEqual(result["verdict"], mg.VERDICT_RECEIPT_MALFORMED)
        self.assertEqual(self.merged, [])

    def test_unreadable_pr_refuses(self):
        def boom(pr):
            raise RuntimeError("api down")
        result = mg.guarded_merge(
            pr_number=PR, expected_body_hash=self.hash,
            read_pr_head=boom,
            read_authorization_body=lambda: self.body, merge=self._merge)
        self.assertEqual(result["verdict"], mg.VERDICT_UNREADABLE)
        self.assertEqual(self.merged, [])

    def test_unreadable_authorization_refuses(self):
        def boom():
            raise RuntimeError("api down")
        result = mg.guarded_merge(
            pr_number=PR, expected_body_hash=self.hash,
            read_pr_head=lambda pr: HEAD_A,
            read_authorization_body=boom, merge=self._merge)
        self.assertEqual(result["verdict"], mg.VERDICT_UNREADABLE)
        self.assertEqual(self.merged, [])

    def test_verify_alone_never_merges(self):
        ruling = mg.verify_merge(
            pr_number=PR, expected_body_hash=self.hash,
            read_pr_head=lambda pr: HEAD_A,
            read_authorization_body=lambda: self.body)
        self.assertTrue(ruling["authorized"])
        self.assertNotIn("merged", ruling)


class SpecT2ReplayTests(unittest.TestCase):
    """The #958 replay, both legs (spec closing test T2).

    The historical shape: a receipt issued for head e49c22a8 (authorization
    comment 7359153253) while the PR's live head was 0afd9404, during an
    owner stop. The guard must refuse on the receipt leg -- and, with the
    stop in force, on the stop leg before it.
    """

    def _body(self):
        return ("Gate authorization.\n\n"
                + mg.receipt_block(pr_number=958, head="e49c22a8",
                                   gate="proceed", verdict="proceed")
                + "\n")

    def test_receipt_leg_refuses_the_958_replay(self):
        body = self._body()
        ruling = mg.verify_merge(
            pr_number=958, expected_body_hash=mg.body_hash(body),
            read_pr_head=lambda pr: "0afd9404",
            read_authorization_body=lambda: body)
        self.assertEqual(ruling["verdict"], mg.VERDICT_HEAD_MOVED)
        self.assertEqual(ruling["authorized_head"], "e49c22a8")
        self.assertEqual(ruling["head"], "0afd9404")

    def test_stop_leg_refuses_the_958_replay_first(self):
        body = self._body()
        ruling = mg.verify_merge(
            pr_number=958, expected_body_hash=mg.body_hash(body),
            read_pr_head=lambda pr: "0afd9404",
            read_authorization_body=lambda: body,
            read_stop_state=lambda: "owner-stop")
        self.assertEqual(ruling["verdict"], mg.VERDICT_STOP_IN_FORCE)

    def test_stop_leg_refuses_even_a_valid_receipt(self):
        body = auth_body()
        ruling = mg.verify_merge(
            pr_number=PR, expected_body_hash=mg.body_hash(body),
            read_pr_head=lambda pr: HEAD_A,
            read_authorization_body=lambda: body,
            read_stop_state=lambda: "owner-stop")
        self.assertEqual(ruling["verdict"], mg.VERDICT_STOP_IN_FORCE)

    def test_no_stop_and_open_pr_passes_both_legs(self):
        body = auth_body()
        ruling = mg.verify_merge(
            pr_number=PR, expected_body_hash=mg.body_hash(body),
            read_pr_head=lambda pr: HEAD_A,
            read_authorization_body=lambda: body,
            read_stop_state=lambda: "",
            read_pr_state=lambda pr: "open")
        self.assertEqual(ruling["verdict"], mg.VERDICT_AUTHORIZED)

    def test_merged_or_closed_pr_refuses_on_the_state_leg(self):
        body = auth_body()
        for state in ("merged", "closed"):
            ruling = mg.verify_merge(
                pr_number=PR, expected_body_hash=mg.body_hash(body),
                read_pr_head=lambda pr: HEAD_A,
                read_authorization_body=lambda: body,
                read_pr_state=lambda pr, s=state: s)
            self.assertEqual(ruling["verdict"], mg.VERDICT_PR_NOT_OPEN)

    def test_receipt_without_a_verdict_field_is_malformed(self):
        body = ("Gate authorization.\n\nMERGE-RECEIPT\npr: 958\n"
                "head: " + HEAD_A + "\nEND-MERGE-RECEIPT\n")
        ruling = mg.verify_merge(
            pr_number=958, expected_body_hash=mg.body_hash(body),
            read_pr_head=lambda pr: HEAD_A,
            read_authorization_body=lambda: body)
        self.assertEqual(ruling["verdict"], mg.VERDICT_RECEIPT_MALFORMED)

    def test_refusal_filing_names_the_tuple(self):
        body = self._body()
        ruling = mg.verify_merge(
            pr_number=958, expected_body_hash=mg.body_hash(body),
            read_pr_head=lambda pr: "0afd9404",
            read_authorization_body=lambda: body)
        text = mg.refusal_filing(ruling)
        for fragment in ("958", "0afd9404", "e49c22a8",
                         mg.VERDICT_HEAD_MOVED):
            self.assertIn(fragment, text)


if __name__ == "__main__":
    unittest.main()
