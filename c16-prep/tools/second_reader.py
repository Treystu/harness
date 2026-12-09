#!/usr/bin/env python3
"""Second reader for the observer evidence index. C16-PREP, OFFLINE ONLY.

Offline preparation. It reads fixture documents from this branch. It never
reads the live observer index, never starts the observer, and its results
support no claim about the live surface.

Hardening (version 2.0.0) closes the gap the auditor named in the 1.0.0 set:

* A row's ``payload_sha256`` is no longer taken as evidence. The reader FETCHES
  the payload at the row's ``path`` from a declared payload root, PINS the bytes
  it got (sha256, byte count, source), and refuses when the route does not
  answer, the payload is missing, or the fetched hash differs from the declared
  one. A declared hash is a claim; the pin is the read.
* The reader enforces the source clock and its own read time. No source stamp
  may be later than the read time. The reader applies its OWN maximum age
  (``MAX_AGE_S``) and its OWN maximum expiry window (``MAX_WINDOW_S``); it never
  uses ``freshness_bound_s`` from the document to decide anything. The claimed
  bound is recorded, not trusted.
* Every refusal is named (``REFUSE_*``) and carries a reason. An unexpected
  fault is caught and returned as ``REFUSE_READER_FAULT``; the runner never
  prints a traceback.

The base signal is the published reader, imported byte-for-byte
(``base_reader_evidence_publisher_read.py``). That reader answers CURRENT or
STALE for a standing snapshot and answers INDEX for an index document: it does
not age-check an index and it has no notion of authorization, content,
generation, payload or lifecycle. This module adds those checks in a fixed
order and returns one verdict per document.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import pathlib
import sys
from datetime import datetime, timezone

SECOND_READER_VERSION = "2.0.0"
INDEX_SCHEMA = "harness.evidence.index/v1"
BASE_READER_FILE = "base_reader_evidence_publisher_read.py"

# The reader's own bounds. These are NOT read from the document.
MAX_AGE_S = 300
MAX_WINDOW_S = 600
MAX_PAYLOAD_BYTES = 1024 * 1024

CHECKS = ("schema", "authorization", "content", "generation", "rows",
          "payload", "source_clock", "freshness", "lifecycle")

# Named refusals. A reader that refuses must say which rule refused.
REFUSALS = {
    "REFUSE_PARSE": "the document is not a JSON object",
    "REFUSE_SCHEMA": "the schema or the app map is wrong",
    "REFUSE_AUTHORIZATION": "the document does not state tokenless access",
    "REFUSE_CONTENT": "the document is not readable in full",
    "REFUSE_GENERATION": "the document mixes generations",
    "REFUSE_ROW_SHAPE": "a row is missing a field or has a bad time window",
    "REFUSE_PAYLOAD_UNSERVABLE": "the payload route does not answer",
    "REFUSE_PAYLOAD_MISSING": "the payload route answers, but the payload is absent",
    "REFUSE_PAYLOAD_HASH_MISMATCH": "the fetched bytes do not match the declared hash",
    "REFUSE_SOURCE_CLOCK": "a source stamp is later than the read time",
    "REFUSE_EXPIRY_WINDOW": "the row window is longer than the reader allows",
    "REFUSE_EXPIRED": "the read time is past the row's own expiry",
    "REFUSE_MAX_AGE_EXCEEDED": "the row is older than the reader allows",
    "REFUSE_STATE": "the row does not claim CURRENT",
    "REFUSE_LIFECYCLE": "the lifecycle is interrupted or unknown",
    "REFUSE_READER_FAULT": "the reader itself failed; the read is refused",
}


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


def _stamp(value):
    return value.strftime("%Y-%m-%dT%H:%M:%SZ") if value else None


def _is_hex64(value) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    return all(c in "0123456789abcdef" for c in value.lower())


def fetch_payload(root, rel_path, app, label=None) -> dict:
    """Fetch one payload and pin it. Never raises.

    ``status`` is ``ok``, ``unservable`` or ``missing``. ``unservable`` means
    the payload route cannot answer at all (no root, unsafe path, read error,
    oversized object). ``missing`` means the route answers but there is no
    object at the path. ``label`` is the route name written into the pin, so a
    committed run record does not depend on the build path.
    """
    label = label or (str(root) if root is not None else "<no route>")
    pin = {"app": app, "path": rel_path, "declared_sha256": None,
           "fetched_sha256": None, "bytes": 0, "source": "",
           "status": "unservable", "detail": ""}
    try:
        if not isinstance(rel_path, str) or not rel_path:
            pin["detail"] = "row has no payload path"
            return pin
        parts = pathlib.PurePosixPath(rel_path).parts
        if (pathlib.PurePosixPath(rel_path).is_absolute()
                or ".." in parts or not parts
                or ":" in parts[0]):
            pin["detail"] = "payload path %r is not a servable relative path" % (rel_path,)
            return pin
        root = pathlib.Path(root) if root is not None else None
        pin["source"] = "%s/%s" % (label.rstrip("/"), rel_path)
        if root is None or not root.is_dir():
            pin["detail"] = ("payload route %s does not answer: not a directory"
                             % (label,))
            return pin
        target = (root / rel_path).resolve()
        try:
            target.relative_to(root.resolve())
        except ValueError:
            pin["detail"] = "payload path escapes the payload root"
            return pin
        if not target.is_file():
            pin["status"] = "missing"
            pin["detail"] = "no payload at %s" % (pin["source"],)
            return pin
        with target.open("rb") as handle:
            data = handle.read(MAX_PAYLOAD_BYTES + 1)
        if len(data) > MAX_PAYLOAD_BYTES:
            pin["detail"] = ("payload is larger than the reader limit of %d bytes"
                             % MAX_PAYLOAD_BYTES)
            return pin
        pin["bytes"] = len(data)
        pin["fetched_sha256"] = hashlib.sha256(data).hexdigest()
        pin["status"] = "ok"
        return pin
    except OSError as exc:
        pin["detail"] = "payload route failed: %s" % (exc,)
        return pin
    except Exception as exc:  # pin must never take the reader down
        pin["detail"] = "payload fetch fault: %s: %s" % (type(exc).__name__, exc)
        return pin


def _read_index(doc, read_time, base, payload_root, payload_label) -> dict:
    result = {"accepted": True, "rejected_by": None, "refusal": None,
              "reason": "", "checks": [], "generation": None,
              "lifecycle": None, "claimed_bound_s": None,
              "reader_max_age_s": MAX_AGE_S,
              "reader_max_window_s": MAX_WINDOW_S,
              "read_time_utc": _stamp(read_time), "documents": None,
              "payload_pins": [], "base_reader_label": None}

    def record(name, ok, detail=""):
        result["checks"].append({"name": name, "ok": ok, "detail": detail})

    def fail(name, refusal, reason):
        record(name, False, reason)
        result["accepted"] = False
        result["rejected_by"] = name
        result["refusal"] = refusal
        result["reason"] = reason
        return result

    if not isinstance(doc, dict):
        return fail("schema", "REFUSE_PARSE", "document is not an object")

    if doc.get("schema") != INDEX_SCHEMA:
        return fail("schema", "REFUSE_SCHEMA",
                    "schema is %r, not %s" % (doc.get("schema"), INDEX_SCHEMA))
    record("schema", True, INDEX_SCHEMA)

    apps = doc.get("apps")
    if not isinstance(apps, dict) or not apps:
        return fail("schema", "REFUSE_SCHEMA", "apps is missing or empty")

    access = doc.get("access")
    if not isinstance(access, dict):
        return fail("authorization", "REFUSE_AUTHORIZATION",
                    "authorization is not stated; the reader fails closed")
    authorization = access.get("authorization")
    if authorization != "tokenless":
        return fail("authorization", "REFUSE_AUTHORIZATION",
                    "authorization is %r, not tokenless; the reader fails closed"
                    % (authorization,))
    record("authorization", True, "tokenless")

    content = access.get("content")
    if content != "full":
        return fail("content", "REFUSE_CONTENT",
                    "content is metadata-only (%r); the reader will not accept an "
                    "index it cannot read in full" % (content,))
    record("content", True, "full")

    generation = doc.get("generation")
    gid = generation.get("id") if isinstance(generation, dict) else None
    if not gid:
        return fail("generation", "REFUSE_GENERATION",
                    "generation id is not stated; the reader refuses the whole read")
    wrong = {app: row.get("generation_id")
             for app, row in apps.items()
             if row.get("generation_id") != gid}
    if wrong:
        return fail("generation", "REFUSE_GENERATION",
                    "two generations in one document: top-level %r but rows carry %r; "
                    "the reader refuses the whole read rather than picking one"
                    % (gid, wrong))
    result["generation"] = gid
    record("generation", True, gid)

    made = []
    for app, row in apps.items():
        if not isinstance(row, dict):
            return fail("rows", "REFUSE_ROW_SHAPE", "row %r is not an object" % (app,))
        if not isinstance(row.get("path"), str) or not isinstance(row.get("port"), int):
            return fail("rows", "REFUSE_ROW_SHAPE", "row %r lacks path or port" % (app,))
        if not _is_hex64(row.get("payload_sha256")):
            return fail("rows", "REFUSE_ROW_SHAPE",
                        "row %r payload_sha256 is not 64 hex characters" % (app,))
        published = _utc(row.get("published_at_utc"))
        expires = _utc(row.get("expires_at_utc"))
        if published is None or expires is None or expires < published:
            return fail("rows", "REFUSE_ROW_SHAPE",
                        "row %r has an unreadable or inverted time window" % (app,))
        made.append((app, row, published, expires))
    record("rows", True, "%d rows well formed" % len(made))

    # Payload: fetch and pin every row. The declared hash decides nothing on
    # its own; the reader compares it with the bytes it actually got.
    for app, row, _published, _expires in made:
        pin = fetch_payload(payload_root, row["path"], app, payload_label)
        pin["declared_sha256"] = row["payload_sha256"]
        result["payload_pins"].append(pin)
        if pin["status"] == "unservable":
            return fail("payload", "REFUSE_PAYLOAD_UNSERVABLE",
                        "payload for %s is unservable: %s"
                        % (app, pin["detail"]))
        if pin["status"] == "missing":
            return fail("payload", "REFUSE_PAYLOAD_MISSING",
                        "payload for %s is missing: %s" % (app, pin["detail"]))
        if pin["fetched_sha256"] != row["payload_sha256"]:
            return fail("payload", "REFUSE_PAYLOAD_HASH_MISMATCH",
                        "payload for %s does not match the declared hash: declared "
                        "%s, fetched %s from %d bytes at %s"
                        % (app, row["payload_sha256"], pin["fetched_sha256"],
                           pin["bytes"], pin["source"]))
    record("payload", True, "%d payloads fetched and pinned" % len(made))

    # Source clock: the reader's read time is the ceiling. A stamp after it is
    # a clock that disagrees with this read, not a fresh record.
    source_stamps = [(app, published) for app, _row, published, _exp in made]
    gen_published = _utc(generation.get("published_at_utc"))
    if gen_published is not None:
        source_stamps.append(("generation", gen_published))
    for who, stamp in source_stamps:
        if stamp > read_time:
            return fail("source_clock", "REFUSE_SOURCE_CLOCK",
                        "%s is stamped %s, after the read time %s; the source clock "
                        "is ahead of the reader" % (who, _stamp(stamp),
                                                    _stamp(read_time)))
    record("source_clock", True, "no source stamp after %s" % _stamp(read_time))

    claimed = doc.get("freshness_bound_s")
    result["claimed_bound_s"] = claimed
    for app, row, published, expires in made:
        window = (expires - published).total_seconds()
        if window > MAX_WINDOW_S:
            return fail("freshness", "REFUSE_EXPIRY_WINDOW",
                        "%s claims a window of %d s, longer than the reader's own "
                        "maximum of %d s; the document's freshness_bound_s (%r) does "
                        "not set this bound" % (app, int(window), MAX_WINDOW_S, claimed))
        if read_time > expires:
            return fail("freshness", "REFUSE_EXPIRED",
                        "%s expired %d s before the read at %s"
                        % (app, int((read_time - expires).total_seconds()),
                           _stamp(read_time)))
        age = (read_time - published).total_seconds()
        if age > MAX_AGE_S:
            return fail("freshness", "REFUSE_MAX_AGE_EXCEEDED",
                        "%s is %d s old at the read, over the reader's own maximum "
                        "of %d s (the document claims freshness_bound_s %r)"
                        % (app, int(age), MAX_AGE_S, claimed))
        if row.get("state") != "CURRENT":
            return fail("freshness", "REFUSE_STATE",
                        "state is %r, not CURRENT" % (row.get("state"),))
    record("freshness", True,
           "%d rows inside the reader's own %d s age and %d s window"
           % (len(made), MAX_AGE_S, MAX_WINDOW_S))

    lifecycle = doc.get("lifecycle")
    if not isinstance(lifecycle, dict):
        return fail("lifecycle", "REFUSE_LIFECYCLE",
                    "lifecycle is not stated; the reader fails closed")
    state = lifecycle.get("state")
    result["lifecycle"] = state
    if state == "interrupted":
        return fail("lifecycle", "REFUSE_LIFECYCLE",
                    "lifecycle is 'interrupted': the cycle was cut off mid-cycle and "
                    "no clean stop record exists")
    if state not in ("running", "stopped_clean"):
        return fail("lifecycle", "REFUSE_LIFECYCLE",
                    "lifecycle is %r, which the reader does not know" % (state,))
    stop = lifecycle.get("stop_record")
    if state == "stopped_clean":
        if (not isinstance(stop, dict) or stop.get("clean") is not True
                or stop.get("generation_id") != gid):
            return fail("lifecycle", "REFUSE_LIFECYCLE",
                        "lifecycle says stopped_clean but the stop record is missing, "
                        "not clean, or from another generation")
    elif stop not in (None, {}):
        return fail("lifecycle", "REFUSE_LIFECYCLE",
                    "lifecycle says running but a stop record is present")
    record("lifecycle", True, state)

    result["reason"] = ("accepted: generation %s, lifecycle %s, all rows inside the "
                        "reader's own %d s age and %d s window; %d payloads fetched "
                        "and pinned" % (gid, state, MAX_AGE_S, MAX_WINDOW_S, len(made)))
    result["documents"] = len(made)
    try:
        result["base_reader_label"] = base.verdict(doc, read_time)["reader_labels"]
    except Exception as exc:  # the base reader must not decide this read
        result["base_reader_label"] = "unavailable: %s: %s" % (type(exc).__name__, exc)
    return result


def read_index(doc, read_time, base, payload_root, payload_label="payloads") -> dict:
    """One verdict for one document. A fault becomes a named refusal."""
    try:
        return _read_index(doc, read_time, base, payload_root, payload_label)
    except Exception as exc:
        return {"accepted": False, "rejected_by": "reader",
                "refusal": "REFUSE_READER_FAULT",
                "reason": "reader fault while reading: %s: %s"
                          % (type(exc).__name__, exc),
                "checks": [], "generation": None, "lifecycle": None,
                "claimed_bound_s": None, "reader_max_age_s": MAX_AGE_S,
                "reader_max_window_s": MAX_WINDOW_S,
                "read_time_utc": _stamp(read_time), "documents": None,
                "payload_pins": [], "base_reader_label": None}


def evaluate(case_dir, base, read_time_override=None) -> list:
    expected = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))
    case_root = expected.get("payload_root")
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
        read_time = _utc(stamp)
        if read_time_override is not None:
            read_time = read_time_override
        if read_time is None:
            out.append({"document": name, "case": expected["case"], "passed": False,
                        "detail": "fixture has no readable c16_prep.evaluated_at_utc"})
            continue
        root = want.get("payload_root", case_root) or "../_payloads"
        payload_root = (case_dir / root).resolve()
        verdict = read_index(doc, read_time, base, payload_root, root)
        ok = (verdict["accepted"] == want["accepted"]
              and verdict["refusal"] == want.get("refusal"))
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
    ap.add_argument("--read-time", default=None,
                    help="override the fixture read time (ISO Z)")
    args = ap.parse_args(argv)

    read_time_override = _utc(args.read_time) if args.read_time else None
    if args.read_time and read_time_override is None:
        print("read time %r is not ISO Z; nothing was read" % (args.read_time,))
        return 2

    base_path = pathlib.Path(args.base_reader)
    base_bytes = base_path.read_bytes()
    base = load_base_reader(base_path)
    reader_bytes = pathlib.Path(__file__).read_bytes()
    print("C16-PREP second reader %s -- OFFLINE FIXTURES, NOT A LIVE OBSERVATION"
          % SECOND_READER_VERSION)
    print("reader: %s sha256=%s" % (pathlib.Path(__file__).name,
                                   hashlib.sha256(reader_bytes).hexdigest()))
    print("base reader: %s sha256=%s" % (base_path.name,
                                         hashlib.sha256(base_bytes).hexdigest()))
    print("reader bounds: max age %d s, max window %d s, max payload %d bytes"
          % (MAX_AGE_S, MAX_WINDOW_S, MAX_PAYLOAD_BYTES))

    fixtures_meta = []
    for path in sorted(pathlib.Path(args.fixtures).rglob("*.json")):
        rel = path.relative_to(pathlib.Path(args.fixtures).parent).as_posix()
        fixtures_meta.append({"path": rel,
                              "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})

    results = []
    for case_dir in sorted(pathlib.Path(args.fixtures).iterdir()):
        if not (case_dir / "expected.json").exists():
            continue
        try:
            rows = evaluate(case_dir, base, read_time_override)
        except Exception as exc:  # one bad case must not take the run down
            rows = [{"document": "<case>", "case": case_dir.name, "passed": False,
                     "detail": "case unreadable: %s: %s" % (type(exc).__name__, exc)}]
        for row in rows:
            results.append(row)
            verdict = row.get("verdict") or {}
            print("case %s / %s: %s  accepted=%s refusal=%s lifecycle=%s"
                  % (row.get("case", case_dir.name), row["document"],
                     "PASS" if row["passed"] else "FAIL",
                     verdict.get("accepted"), verdict.get("refusal"),
                     verdict.get("lifecycle")))
            print("   reason: %s" % (verdict.get("reason")
                                     or row.get("detail") or ""))
            for pin in verdict.get("payload_pins") or []:
                print("   pin %s: status=%s bytes=%d fetched=%s declared=%s"
                      % (pin.get("app"), pin.get("status"), pin.get("bytes"),
                         pin.get("fetched_sha256"), pin.get("declared_sha256")))

    passed = sum(1 for row in results if row["passed"])
    failed = len(results) - passed
    print("%d documents, %d PASS, %d FAIL" % (len(results), passed, failed))

    if args.json:
        record = {"tool": "c16-prep/tools/second_reader.py",
                  "tool_version": SECOND_READER_VERSION,
                  "offline_preparation": True,
                  "not_a_live_observation": True,
                  "reader_sha256": hashlib.sha256(reader_bytes).hexdigest(),
                  "base_reader": {"file": base_path.name,
                                  "sha256": hashlib.sha256(base_bytes).hexdigest()},
                  "bounds": {"max_age_s": MAX_AGE_S, "max_window_s": MAX_WINDOW_S,
                             "max_payload_bytes": MAX_PAYLOAD_BYTES},
                  "read_time_source": ("override" if read_time_override
                                       else "fixture c16_prep.evaluated_at_utc "
                                            "(offline simulated clock)"),
                  "refusals": REFUSALS,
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
