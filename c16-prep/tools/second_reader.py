#!/usr/bin/env python3
"""Second reader for the observer evidence index. C16-PREP, OFFLINE ONLY.

This is offline preparation. It reads fixture documents from this branch. It
never reads the live observer index, never starts the observer, and its results
support no claim about the live surface.

The base signal is the published reader itself, imported byte-for-byte
(``base_reader_evidence_publisher_read.py``). That reader answers CURRENT or
STALE for a standing snapshot and answers INDEX for an index document: it does
not age-check an index and it has no notion of authorization, content, generation
or lifecycle. This module adds those index-level checks in a fixed order and
returns one verdict per document.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import pathlib
import sys
from datetime import datetime, timezone

SECOND_READER_VERSION = "1.0.0"
INDEX_SCHEMA = "harness.evidence.index/v1"
BASE_READER_FILE = "base_reader_evidence_publisher_read.py"
CHECKS = ("schema", "authorization", "content", "generation", "rows",
          "freshness", "lifecycle")


def load_base_reader(path: pathlib.Path):
    spec = importlib.util.spec_from_file_location("c16_base_reader", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _utc(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _is_hex64(value) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    return all(c in "0123456789abcdef" for c in value.lower())


def read_index(doc, evaluated_at, base) -> dict:
    """Return one verdict for one index document.

    Checks run in the order in ``CHECKS``. The first failing check sets
    ``rejected_by`` and stops the read unless the check is ``generation``, which
    still stops the read -- a mixed document is refused whole, never sampled.
    """
    result = {"accepted": True, "rejected_by": None, "reason": "",
              "checks": [], "generation": None, "lifecycle": None,
              "freshness_bound_s": None, "documents": None,
              "base_reader_label": None}

    def record(name, ok, detail=""):
        result["checks"].append({"name": name, "ok": ok, "detail": detail})

    def fail(name, kind, reason):
        record(name, False, reason)
        result["accepted"] = False
        result["rejected_by"] = kind
        result["reason"] = reason
        return result

    if not isinstance(doc, dict):
        return fail("schema", "parse", "document is not an object")

    if doc.get("schema") != INDEX_SCHEMA:
        return fail("schema", "schema",
                    "schema is %r, not %s" % (doc.get("schema"), INDEX_SCHEMA))
    record("schema", True, INDEX_SCHEMA)

    apps = doc.get("apps")
    if not isinstance(apps, dict) or not apps:
        return fail("schema", "schema", "apps is missing or empty")

    access = doc.get("access")
    if not isinstance(access, dict):
        return fail("authorization", "auth",
                    "authorization is not stated; the reader fails closed")
    authorization = access.get("authorization")
    if authorization != "tokenless":
        return fail("authorization", "auth",
                    "authorization is %r, not tokenless; the reader fails closed"
                    % (authorization,))
    record("authorization", True, "tokenless")

    content = access.get("content")
    if content != "full":
        return fail("content", "content",
                    "content is metadata-only (%r); the reader will not accept an "
                    "index it cannot read in full" % (content,))
    record("content", True, "full")

    generation = doc.get("generation")
    gid = generation.get("id") if isinstance(generation, dict) else None
    if not gid:
        return fail("generation", "generation",
                    "generation id is not stated; the reader refuses the whole read")
    wrong = {app: row.get("generation_id")
             for app, row in apps.items()
             if row.get("generation_id") != gid}
    if wrong:
        return fail("generation", "generation",
                    "two generations in one document: top-level %r but rows carry %r; "
                    "the reader refuses the whole read rather than picking one"
                    % (gid, wrong))
    result["generation"] = gid
    record("generation", True, gid)

    made = []
    for app, row in apps.items():
        if not isinstance(row, dict):
            return fail("rows", "content", "row %r is not an object" % (app,))
        if not isinstance(row.get("path"), str) or not isinstance(row.get("port"), int):
            return fail("rows", "content", "row %r lacks path or port" % (app,))
        if not _is_hex64(row.get("payload_sha256")):
            return fail("rows", "content",
                        "row %r payload_sha256 is not 64 hex characters" % (app,))
        published = _utc(row.get("published_at_utc"))
        expires = _utc(row.get("expires_at_utc"))
        if published is None or expires is None or expires < published:
            return fail("rows", "content",
                        "row %r has an unreadable or inverted time window" % (app,))
        made.append((app, row, published, expires))
    record("rows", True, "%d rows well formed" % len(made))

    bound = doc.get("freshness_bound_s")
    if not isinstance(bound, int) or bound <= 0:
        return fail("freshness", "age",
                    "freshness bound is not stated as a positive integer; the "
                    "reader fails closed")
    result["freshness_bound_s"] = bound
    for app, row, _published, expires in made:
        state = row.get("state")
        if state != "CURRENT":
            return fail("freshness", "age",
                        "state is %r, not CURRENT (freshness bound %d s)" % (state, bound))
        left = (expires - evaluated_at).total_seconds()
        if left < 0:
            return fail("freshness", "age",
                        "freshness bound %d s; %s expired %d s before the read at %s"
                        % (bound, app, int(-left), evaluated_at.strftime("%Y-%m-%dT%H:%M:%SZ")))
    record("freshness", True, "bound %d s, all rows CURRENT" % bound)

    lifecycle = doc.get("lifecycle")
    if not isinstance(lifecycle, dict):
        return fail("lifecycle", "lifecycle",
                    "lifecycle is not stated; the reader fails closed")
    state = lifecycle.get("state")
    result["lifecycle"] = state
    if state == "interrupted":
        return fail("lifecycle", "lifecycle",
                    "lifecycle is 'interrupted': the cycle was cut off mid-cycle and "
                    "no clean stop record exists")
    if state not in ("running", "stopped_clean"):
        return fail("lifecycle", "lifecycle",
                    "lifecycle is %r, which the reader does not know" % (state,))
    stop = lifecycle.get("stop_record")
    if state == "stopped_clean":
        if (not isinstance(stop, dict) or stop.get("clean") is not True
                or stop.get("generation_id") != gid):
            return fail("lifecycle", "lifecycle",
                        "lifecycle says stopped_clean but the stop record is missing, "
                        "not clean, or from another generation")
    elif stop not in (None, {}):
        return fail("lifecycle", "lifecycle",
                    "lifecycle says running but a stop record is present")
    record("lifecycle", True, state)

    result["reason"] = ("accepted: generation %s, lifecycle %s, all rows CURRENT "
                        "within the %d s bound" % (gid, state, bound))
    result["documents"] = len(made)
    try:
        result["base_reader_label"] = base.verdict(doc, evaluated_at)["reader_labels"]
  
    except Exception as exc:  # the base reader must not decide this read
        result["base_reader_label"] = "unavailable: %s" % (exc,)
    return result


def evaluate(case_dir, base) -> list:
    expected = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))
    out = []
    for name, want in expected["documents"].items():
        path = case_dir / name
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            out.append({"document": name, "case": expected["case"], "passed": False,
                        "detail": "unreadable: %s" % (exc,)})
            continue
        stamp = (doc.get("c16_prep") or {}).get("evaluated_at_utc")
        evaluated_at = _utc(stamp)
        if evaluated_at is None:
            out.append({"document": name, "case": expected["case"], "passed": False,
                        "detail": "fixture has no c16_prep.evaluated_at_utc"})
            continue
        verdict = read_index(doc, evaluated_at, base)
        ok = (verdict["accepted"] == want["accepted"]
              and verdict["rejected_by"] == want.get("rejected_by"))
        missing = [needle for needle in want.get("reason_contains", ())
                   if needle not in verdict["reason"]]
        if missing:
            ok = False
        out.append({"document": name, "case": expected["case"],
                    "passed": ok, "verdict": verdict, "expected": want,
                    "detail": ("reason lacks " + repr(missing)) if missing else ""})
    return out


def main(argv=None) -> int:
    here = pathlib.Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fixtures", default=str(here.parent / "fixtures"))
    ap.add_argument("--base-reader", default=str(here / BASE_READER_FILE))
    ap.add_argument("--json", default=None, help="write the run record here")
    ap.add_argument("--pin-commit", default=None,
                    help="base commit this preparation was built at")
    ap.add_argument("--pin-source", default=None,
                    help="where the base reader came from, e.g. branch@head path")
    args = ap.parse_args(argv)

    base_path = pathlib.Path(args.base_reader)
    base_bytes = base_path.read_bytes()
    base = load_base_reader(base_path)
    print("C16-PREP second reader %s -- OFFLINE FIXTURES, NOT A LIVE OBSERVATION"
          % SECOND_READER_VERSION)
    print("base reader: %s sha256=%s" % (base_path.name,
                                         hashlib.sha256(base_bytes).hexdigest()))

    fixtures_meta = []
    for path in sorted(pathlib.Path(args.fixtures).rglob("*.json")):
        rel = path.relative_to(pathlib.Path(args.fixtures).parent).as_posix()
        fixtures_meta.append({"path": rel,
                              "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})

    results = []
    for case_dir in sorted(pathlib.Path(args.fixtures).iterdir()):
        if not (case_dir / "expected.json").exists():
            continue
        for row in evaluate(case_dir, base):
            results.append(row)
            verdict = row.get("verdict") or {}
            print("case %s / %s: %s  accepted=%s rejected_by=%s lifecycle=%s"
                  % (row.get("case", case_dir.name), row["document"],
                     "PASS" if row["passed"] else "FAIL",
                     verdict.get("accepted"), verdict.get("rejected_by"),
                     verdict.get("lifecycle")))
            print("   reason: %s" % (verdict.get("reason")
                                     or row.get("detail") or ""))

    passed = sum(1 for row in results if row["passed"])
    failed = len(results) - passed
    print("%d documents, %d PASS, %d FAIL" % (len(results), passed, failed))

    if args.json:
        record = {"tool": "c16-prep/tools/second_reader.py",
                  "tool_version": SECOND_READER_VERSION,
                  "offline_preparation": True,
                  "not_a_live_observation": True,
                  "base_reader": {"file": base_path.name,
                                  "sha256": hashlib.sha256(base_bytes).hexdigest()},
                  "generated_at_utc": datetime.now(timezone.utc).strftime(
                      "%Y-%m-%dT%H:%M:%SZ"),
                  "pin": {"commit": args.pin_commit,
                          "base_reader_source": args.pin_source},
                  "fixtures": fixtures_meta,
                  "results": results,
                  "documents": len(results), "pass": passed, "fail": failed}
        pathlib.Path(args.json).write_text(
            json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
