"""Orphan-lease reclamation: evidence, not a timer guess (item 12 delivery path).

The defect: ``Store.claim`` records a claim with an ``expires_at`` and no holder
identity, and ``ClaimGate.acquire`` refuses every second claimant while that
record is live. A tick that is killed between claim and discharge therefore
leaves a lease whose owner is gone, and nothing reclaims it before the 900 s TTL
- so the duty parks as contention on a session that does not exist.

The cure records the holder at claim time and reclaims only when the holder is
*provably* gone: identity present, the platform says that pid is dead, and the
heartbeat is past the documented threshold. A live holder, a fresh heartbeat, an
unknown pid, or an unreadable liveness answer all refuse the reclaim.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from scripts import driver_state_store as dss

SHA = "a" * 40
ITEM = "dyn-7304664512-f90f01e9"


def _store(tmp_path):
    return dss.Store(root=tmp_path / "state", sha=SHA)


def _age_holder(store, item, seconds):
    """Rewrite the claim's heartbeat so it is ``seconds`` old."""
    record = store.read(dss.KIND_CLAIM, item)
    record["holder"]["heartbeat_at"] = dss._stamp(
        datetime.now(timezone.utc) - timedelta(seconds=seconds))
    store.write(dss.KIND_CLAIM, item, record)


def test_claim_records_holder_identity(tmp_path):
    store = _store(tmp_path)
    record = store.claim(ITEM, dispatch="#7304664512", thread="f90f01e9")
    holder = record["holder"]
    assert holder["pid"] > 0
    assert holder["heartbeat_at"]
    assert "host" in holder


def test_dead_holder_lease_is_reclaimed_with_a_receipt_naming_it(tmp_path):
    store = _store(tmp_path)
    store.claim(ITEM, dispatch="#7304664512", thread="f90f01e9")
    _age_holder(store, ITEM, dss.ORPHAN_HEARTBEAT_SECONDS + 30)
    dead_pid = store.read(dss.KIND_CLAIM, ITEM)["holder"]["pid"]

    receipt = store.reclaim_orphan(ITEM, alive=lambda pid: False)

    assert receipt is not None
    assert receipt["state"] == "deferred"
    assert str(dead_pid) in receipt["detail"]
    assert "reclaimed-orphan-lease" in receipt["detail"]
    # The lease is gone and the duty can be taken by the next claimant.
    assert store.read(dss.KIND_CLAIM, ITEM) is None
    assert store.claim_live(ITEM) is None
    again = store.claim(ITEM, dispatch="#7304664512", thread="f90f01e9")
    assert again["state"] == "claimed"


def test_live_holder_lease_is_never_reclaimed(tmp_path):
    store = _store(tmp_path)
    store.claim(ITEM, dispatch="#7304664512", thread="f90f01e9")
    _age_holder(store, ITEM, dss.ORPHAN_HEARTBEAT_SECONDS + 30)

    assert store.reclaim_orphan(ITEM, alive=lambda pid: True) is None
    assert store.claim_live(ITEM) is not None


def test_fresh_heartbeat_is_not_an_orphan(tmp_path):
    store = _store(tmp_path)
    store.claim(ITEM, dispatch="#7304664512", thread="f90f01e9")

    assert store.reclaim_orphan(ITEM, alive=lambda pid: False) is None
    assert store.claim_live(ITEM) is not None


def test_unreadable_liveness_never_reclaims(tmp_path):
    store = _store(tmp_path)
    store.claim(ITEM, dispatch="#7304664512", thread="f90f01e9")
    _age_holder(store, ITEM, dss.ORPHAN_HEARTBEAT_SECONDS + 30)

    assert store.reclaim_orphan(ITEM, alive=lambda pid: None) is None
    assert store.claim_live(ITEM) is not None


def test_claim_without_holder_identity_is_not_reclaimed(tmp_path):
    store = _store(tmp_path)
    store.claim(ITEM, dispatch="#7304664512", thread="f90f01e9")
    record = store.read(dss.KIND_CLAIM, ITEM)
    record.pop("holder")
    store.write(dss.KIND_CLAIM, ITEM, record)

    assert store.orphan_holder(ITEM, alive=lambda pid: False) is None
    assert store.reclaim_orphan(ITEM, alive=lambda pid: False) is None
    assert store.claim_live(ITEM) is not None


def test_single_holder_invariant_still_refuses_a_second_claimant(tmp_path):
    store = _store(tmp_path)
    gate = dss.ClaimGate(store)
    gate.acquire(ITEM, dispatch="#1", thread="f90f01e9")

    with pytest.raises(dss.ClaimRefused):
        gate.acquire(ITEM, dispatch="#2", thread="f90f01e9")
    assert store.read(dss.KIND_CLAIM, ITEM)["dispatch"] == "#1"


def test_gate_refuses_a_live_holder_and_admits_none(tmp_path):
    store = _store(tmp_path)
    gate = dss.ClaimGate(store)
    gate.acquire(ITEM, dispatch="#1", thread="f90f01e9")
    _age_holder(store, ITEM, dss.ORPHAN_HEARTBEAT_SECONDS + 30)

    # patch the platform liveness reading: the holder is alive
    original = dss.pid_alive
    dss.pid_alive = lambda pid: True
    try:
        with pytest.raises(dss.ClaimRefused):
            gate.acquire(ITEM, dispatch="#2", thread="f90f01e9")
    finally:
        dss.pid_alive = original


def test_gate_reclaims_a_provably_dead_holder_and_admits_the_next(tmp_path):
    store = _store(tmp_path)
    gate = dss.ClaimGate(store)
    gate.acquire(ITEM, dispatch="#1", thread="f90f01e9")
    _age_holder(store, ITEM, dss.ORPHAN_HEARTBEAT_SECONDS + 30)
    dead_pid = store.read(dss.KIND_CLAIM, ITEM)["holder"]["pid"]

    original = dss.pid_alive
    dss.pid_alive = lambda pid: False
    try:
        claimed = gate.acquire(ITEM, dispatch="#2", thread="f90f01e9")
    finally:
        dss.pid_alive = original

    assert claimed["dispatch"] == "#2"
    receipt = store.read(dss.KIND_RECEIPT, ITEM)
    assert receipt["detail"].startswith("reclaimed-orphan-lease")
    assert str(dead_pid) in receipt["detail"]


def test_pid_alive_reads_this_process_and_refuses_a_bogus_pid(tmp_path):
    import os

    assert dss.pid_alive(os.getpid()) is True
    assert dss.pid_alive("not-a-pid") is None
    assert dss.pid_alive(0) is None
