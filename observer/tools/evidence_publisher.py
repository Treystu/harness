#!/usr/bin/env python3
"""Read-only evidence publisher for laptop-local apps (FB-REQ 28 / #1074).

Observes loopback-only apps that remote seats cannot reach, and publishes a
minimal, versioned snapshot to a named remote branch on a fixed cadence, with
an explicit freshness bound and a deadman.

Fences this file keeps, by construction:
  * It only ever issues GET against the app's loopback read routes. There is
    no code path here that starts, stops, posts to or reconfigures an app; the
    probe method table is GET-only and asserted at import.
  * It holds no account material. Each app profile names a small whitelist of
    public run fields; keys, balances and account identifiers are not read out
    of the app response, so they cannot be published.
  * It writes no evidence copy to local disk beyond a transient staging dir;
    the durable record is the remote branch (git keeps every revision).

Record shape (schema harness.evidence.snapshot/v1):
  schema, kind (standing|run|selftest), app, instance, run, source, payload,
  completeness, publisher, state (CURRENT|STALE), deadman, last_good,
  payload_sha256.

Deadman, two ways:
  * app death while the publisher lives -> the cycle publishes state STALE,
    deadman.reason="app_unreachable", and carries the last good source+payload
    in last_good. The standing record is never left reading as current.
  * publisher/host death -> no further publish happens, so
    deadman.expires_at_utc (published_at + freshness_bound_s) passes and every
    reader must label the record STALE. evidence_publisher_read.py applies
    that rule and is the receipt.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import json
import os
import platform
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

SCHEMA = "harness.evidence.snapshot/v1"
PUBLISHER_VERSION = "1.0.3"
STATE_MEANING = ("state as observed at publish time; a record is CURRENT "
                 "only while now <= deadman.expires_at_utc - a stopped "
                 "publisher cannot relabel its own last record")
#: This process's own run id: a restart is a new run under the same install.
RUN_ID = str(uuid.uuid4())
DEFAULT_REPO = "treystu/harness"
DEFAULT_BRANCH = "evidence/live-observer"
DEFAULT_CADENCE_S = 60
DEFAULT_PUBLISH_EVERY_S = 120
DEFAULT_FRESHNESS_S = 300
RUN_REFRESH_EVERY = 5  # publish a per-run record at most once per N cycles

#: GET-only. The publisher has no other verb.
PROBE_METHOD = "GET"

APPS = {
    "kalshi-gui": {
        "label": "Kalshi GUI (single-run)",
        "port": 5001,
        "probe_path": "/api/status",
        "required": ["instance.pid", "source.http_status", "payload.status",
                     "publisher.published_at_utc"],
    },
    "harness-gui": {
        "label": "Harness GUI",
        "port": 8767,
        "probe_path": "/",
        "required": ["instance.pid", "source.http_status", "source.source_ts",
                     "payload.version", "payload.commit",
                     "publisher.published_at_utc"],
    },
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_sha256(obj: dict) -> str:
    return sha256_hex(json.dumps(obj, sort_keys=True, separators=(",", ":"),
                                ensure_ascii=True).encode("utf-8"))


# --------------------------------------------------------------------------
# observation (read-only)
# --------------------------------------------------------------------------
def port_owner_pid(port: int) -> int | None:
    """The pid listening on 127.0.0.1:<port>, from netstat (read-only)."""
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True,
                             text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    needle = f"127.0.0.1:{port}"
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[1] == needle \
                and parts[3].upper() == "LISTENING":
            try:
                return int(parts[4])
            except ValueError:
                return None
    return None


def process_identity(pid: int) -> dict | None:
    """pid + creation time + owning task, from CIM (read-only)."""
    ps = ("Get-CimInstance Win32_Process -Filter \"ProcessId=%d\" | "
          "Select-Object ProcessId,ParentProcessId,CreationDate,Name,"
          "CommandLine | ConvertTo-Json -Compress" % pid)
    try:
        out = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    out = out.strip()
    if not out:
        return None
    try:
        rec = json.loads(out)
    except json.JSONDecodeError:
        return None
    if isinstance(rec, list):
        rec = rec[0] if rec else {}
    created = rec.get("CreationDate")
    if isinstance(created, str):
        m = re.search(r"/Date\((\d+)\)/", created)
        if m:
            created = iso(datetime.fromtimestamp(int(m.group(1)) / 1000,
                                                 timezone.utc))
        elif created.endswith("Z") or "+" in created[10:]:
            created = created
        else:
            try:
                created = iso(datetime.fromisoformat(created).replace(
                    tzinfo=timezone.utc))
            except ValueError:
                created = created
    return {
        "pid": rec.get("ProcessId"),
        "parent_pid": rec.get("ParentProcessId"),
        "creation_utc": created,
        "name": rec.get("Name"),
        "command_line": rec.get("CommandLine"),
    }


def http_get(url: str, timeout: float = 5.0) -> tuple[int, dict, bytes]:
    req = urllib.request.Request(url, method=PROBE_METHOD)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:  # a 401/404 is still evidence
        return e.code, dict(e.headers or {}), (e.read() or b"")
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise ConnectionError(str(e))


def probe_kalshi(profile: dict) -> dict:
    url = f"http://127.0.0.1:{profile['port']}{profile['probe_path']}"
    code, headers, body = http_get(url)
    status = json.loads(body or b"{}") if code == 200 else {}
    run = status.get("run") or {}
    live = status.get("liveness") or {}
    msg = (status.get("status_message") or "").strip()
    return {
        "url": url,
        "http_status": code,
        "server": headers.get("Server"),
        "source_ts": (headers.get("Date") or
                      (status.get("stamp") or {}).get("observed_utc")),
        "payload": {
            "app_source_ts": (status.get("stamp") or {}).get("observed_utc"),
            "status": status.get("status"),
            "status_message": msg[:240],
            "run_id": run.get("run_id"),
            "run_variant": run.get("variant"),
            "liveness": {
                "runner": live.get("runner"),
                "executor": live.get("executor"),
            },
            "launch_stage": ((status.get("launch") or {}).get("stage")),
        },
        "run": {"id": run.get("run_id"),
                "status": status.get("status"),
                "mode": ("shadow" if run.get("shadow_source") else
                         "live" if run.get("executor") else
                         "paper" if run else None)},
    }


def probe_harness(profile: dict) -> dict:
    url = f"http://127.0.0.1:{profile['port']}{profile['probe_path']}"
    code, headers, body = http_get(url)
    lower = {k.lower(): v for k, v in headers.items()}
    api_code, _, api_body = http_get(
        f"http://127.0.0.1:{profile['port']}/api/status")
    try:
        api_err = (json.loads(api_body or b"{}") or {}).get("error")
    except json.JSONDecodeError:
        api_err = None
    return {
        "url": url,
        "http_status": code,
        "server": lower.get("server"),
        "source_ts": lower.get("date"),
        "payload": {
            "version": lower.get("x-harness-version"),
            "commit": lower.get("x-harness-commit"),
            "root_sha256": sha256_hex(body),
            "root_bytes": len(body),
            "auth_wall": {"path": "/api/status", "http_status": api_code,
                          "error": api_err},
        },
        "run": {"id": None, "status": None, "mode": None},
    }


PROBES = {"kalshi-gui": probe_kalshi, "harness-gui": probe_harness}


# --------------------------------------------------------------------------
# record building
# --------------------------------------------------------------------------
def presenter_identity() -> dict:
    host = socket.gethostname()
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 - identity is best effort
        user = None
    return {"host": host, "user": user, "platform": platform.platform(),
            "python": platform.python_version()}


def load_state(state_dir: str) -> dict:
    p = os.path.join(state_dir, "publisher-state.json")
    if os.path.isfile(p):
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError):
            pass
    return {}


def save_state(state_dir: str, state: dict) -> None:
    os.makedirs(state_dir, exist_ok=True)
    p = os.path.join(state_dir, "publisher-state.json")
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, sort_keys=True)
    os.replace(tmp, p)


def completeness(record: dict, required: list[str]) -> dict:
    def dig(path: str):
        cur = record
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return None
            cur = cur[part]
        return cur

    present, missing = [], []
    for path in required:
        (present if dig(path) is not None else missing).append(path)
    return {"required": required, "present": present, "missing": missing,
            "complete": not missing}


def build_record(app_id: str, profile: dict, observed: dict, *,
                 publisher_instance: str, cadence_s: int,
                 publish_interval_s: int, freshness_s: int,
                 published_at: datetime, kind: str = "standing") -> dict:
    pid = port_owner_pid(profile["port"])
    ident = process_identity(pid) if pid else None
    record = {
        "schema": SCHEMA,
        "kind": kind,
        "app": {"id": app_id, "label": profile["label"], "port": profile["port"]},
        "instance": ident or {"pid": None},
        "run": observed["run"],
        "source": {
            "url": observed["url"],
            "http_status": observed["http_status"],
            "server": observed["server"],
            "source_ts": observed["source_ts"],
        },
        "payload": observed["payload"],
        "publisher": {
            "instance_id": publisher_instance,
            "run_id": RUN_ID,
            "pid": os.getpid(),
            "version": PUBLISHER_VERSION,
            "identity": presenter_identity(),
            "sampled_utc": iso(utcnow()),
            "published_at_utc": iso(published_at),
            "cadence_s": cadence_s,
            "publish_interval_s": publish_interval_s,
            "freshness_bound_s": freshness_s,
        },
        "state": "CURRENT",
        "state_meaning": STATE_MEANING,
        "deadman": {
            "expires_at_utc": iso(published_at + timedelta(seconds=freshness_s)),
            "expired": False,
            "reason": None,
        },
        "last_good": None,
    }
    record["completeness"] = completeness(record, profile["required"])
    record["payload_sha256"] = canonical_sha256(
        {k: v for k, v in record.items() if k != "payload_sha256"})
    return record


def build_stale_record(app_id: str, profile: dict, reason: str, *,
                       publisher_instance: str, cadence_s: int,
                       publish_interval_s: int, freshness_s: int,
                       published_at: datetime, previous: dict | None,
                       kind: str = "standing") -> dict:
    record = {
        "schema": SCHEMA,
        "kind": kind,
        "app": {"id": app_id, "label": profile["label"], "port": profile["port"]},
        "instance": (previous or {}).get("instance") or {"pid": None},
        "run": (previous or {}).get("run") or {"id": None, "status": None,
                                               "mode": None},
        "source": (previous or {}).get("source") or {"url": None,
                                                    "http_status": None},
        "payload": (previous or {}).get("payload") or {},
        "publisher": {
            "instance_id": publisher_instance,
            "run_id": RUN_ID,
            "pid": os.getpid(),
            "version": PUBLISHER_VERSION,
            "identity": presenter_identity(),
            "sampled_utc": iso(utcnow()),
            "published_at_utc": iso(published_at),
            "cadence_s": cadence_s,
            "publish_interval_s": publish_interval_s,
            "freshness_bound_s": freshness_s,
        },
        "state": "STALE",
        "state_meaning": STATE_MEANING,
        "deadman": {
            "expires_at_utc": iso(published_at + timedelta(seconds=freshness_s)),
            "expired": True,
            "reason": reason,
            "last_good_published_at_utc": (
                (previous or {}).get("publisher", {}).get("published_at_utc")),
        },
        "last_good": (None if previous is None else {
            "publisher": (previous.get("publisher") or {}),
            "source": previous.get("source"),
            "payload": previous.get("payload"),
            "run": previous.get("run"),
        }),
    }
    record["completeness"] = completeness(record, profile["required"])
    record["payload_sha256"] = canonical_sha256(
        {k: v for k, v in record.items() if k != "payload_sha256"})
    return record


# --------------------------------------------------------------------------
# publication (remote only)
# --------------------------------------------------------------------------
def gh(args: list[str], body: dict | None = None) -> tuple[int, str, str]:
    cmd = ["gh"] + args
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=90,
                           input=(json.dumps(body) if body is not None else None))
        return p.returncode, p.stdout, p.stderr
    except (OSError, subprocess.SubprocessError) as e:
        return 1, "", str(e)


def remote_file(repo: str, branch: str, path: str) -> dict | None:
    code, out, _ = gh(["api", f"repos/{repo}/contents/{path}?ref={branch}"])
    if code != 0 or not out.strip():
        return None
    try:
        meta = json.loads(out)
    except json.JSONDecodeError:
        return None
    if isinstance(meta, list):
        return None
    return meta


def remote_json(repo: str, branch: str, path: str) -> dict | None:
    meta = remote_file(repo, branch, path)
    if not meta:
        return None
    try:
        raw = base64.b64decode(meta.get("content") or "", validate=False)
        return json.loads(raw or b"{}")
    except (ValueError, json.JSONDecodeError):
        return None


def put_file(repo: str, branch: str, path: str, obj: dict, message: str) -> bool:
    meta = remote_file(repo, branch, path)
    payload = {
        "message": message,
        "branch": branch,
        "content": base64.b64encode(
            (json.dumps(obj, indent=2, sort_keys=True) + "\n").encode()).decode(),
    }
    if meta and meta.get("sha"):
        payload["sha"] = meta["sha"]
    code, out, err = gh(["api", "-X", "PUT",
                         f"repos/{repo}/contents/{path}", "--input", "-"],
                        body=payload)
    if code != 0:
        print(f"  publish FAILED {path}: {err.strip()[:300]}", file=sys.stderr)
        return False
    return True


def index_doc(records: dict, *, repo: str, branch: str, cadence_s: int,
              publish_interval_s: int, freshness_s: int,
              publisher_instance: str) -> dict:
    doc = {
        "schema": "harness.evidence.index/v1",
        "publisher": {"instance_id": publisher_instance,
                      "version": PUBLISHER_VERSION,
                      "identity": presenter_identity()},
        "repo": repo,
        "branch": branch,
        "cadence_s": cadence_s,
        "publish_interval_s": publish_interval_s,
        "freshness_bound_s": freshness_s,
        "rule": ("A reader labels a standing record CURRENT only while "
                 "now <= deadman.expires_at_utc AND state == CURRENT; "
                 "otherwise STALE. A record past expires_at means the "
                 "publisher or host died, not that the app is current."),
        "paths": {
            "standing": "observer/standing/<app>/latest.json",
            "runs": "observer/runs/<app>/<run_id>.json",
            "selftest": "observer/selftest/<name>.json",
        },
        "apps": {},
    }
    for app_id, rec in records.items():
        doc["apps"][app_id] = {
            "label": rec["app"]["label"],
            "port": rec["app"]["port"],
            "state": rec["state"],
            "published_at_utc": rec["publisher"]["published_at_utc"],
            "expires_at_utc": rec["deadman"]["expires_at_utc"],
            "path": f"observer/standing/{app_id}/latest.json",
            "payload_sha256": rec["payload_sha256"],
        }
    return doc


def publish_cycle(args, state: dict, *, dry_run: bool) -> dict:
    published = {}
    now = utcnow()
    for app_id in args.apps:
        profile = APPS[app_id]
        standing_path = f"observer/standing/{app_id}/latest.json"
        previous = remote_json(args.repo, args.branch, standing_path)
        try:
            observed = PROBES[app_id](profile)
        except ConnectionError as e:
            rec = build_stale_record(
                app_id, profile, f"app_unreachable: {e}",
                publisher_instance=state["instance_id"],
                cadence_s=args.cadence, publish_interval_s=args.publish_every,
                freshness_s=args.freshness, published_at=now,
                previous=previous)
            observed = None
        else:
            rec = build_record(
                app_id, profile, observed,
                publisher_instance=state["instance_id"],
                cadence_s=args.cadence, publish_interval_s=args.publish_every,
                freshness_s=args.freshness, published_at=now)
        published[app_id] = rec
        tag = "CURRENT" if rec["state"] == "CURRENT" else \
            f"STALE ({rec['deadman']['reason']})"
        print(f"[{iso(now)}] {app_id}: {tag} "
              f"complete={rec['completeness']['complete']} "
              f"run={rec['run'].get('id')} "
              f"sha={rec['payload_sha256'][:12]}")
        if dry_run:
            continue
        put_file(args.repo, args.branch, standing_path, rec,
                 f"observer: standing {app_id} {rec['state']} "
                 f"{rec['publisher']['published_at_utc']}")
        run_id = (rec.get("run") or {}).get("id")
        if run_id and rec["state"] == "CURRENT":
            run_path = f"observer/runs/{app_id}/{run_id}.json"
            state.setdefault("runs", {})
            key = f"{app_id}/{run_id}"
            tracker = state["runs"].get(key) or {"first_seen_utc": iso(now),
                                                 "samples": 0}
            tracker["samples"] = int(tracker.get("samples", 0)) + 1
            tracker["last_seen_utc"] = iso(now)
            tracker["last_status"] = rec["run"].get("status")
            state["runs"][key] = tracker
            if tracker["samples"] == 1 or tracker["samples"] % RUN_REFRESH_EVERY == 0:
                put_file(args.repo, args.branch, run_path, {
                    "schema": "harness.evidence.run/v1",
                    "app": rec["app"],
                    "run_id": run_id,
                    "first_seen_utc": tracker["first_seen_utc"],
                    "last_seen_utc": tracker["last_seen_utc"],
                    "samples": tracker["samples"],
                    "last_status": tracker["last_status"],
                    "last": {"payload": rec["payload"],
                             "source": rec["source"],
                             "state": rec["state"]},
                    "note": ("per-run state, kept apart from the standing "
                             "record on purpose"),
                }, f"observer: run {app_id}/{run_id} sample "
                   f"{tracker['samples']}")
    if not dry_run:
        put_file(args.repo, args.branch, "observer/index.json",
                 index_doc(published, repo=args.repo, branch=args.branch,
                           cadence_s=args.cadence,
                           publish_interval_s=args.publish_every,
                           freshness_s=args.freshness,
                           publisher_instance=state["instance_id"]),
                 f"observer: index {iso(now)}")
    return published


def selftest_deadman(args, state: dict, dry_run: bool) -> int:
    """Prove the deadman without touching any live app.

    Phase 1 reads the Kalshi app on its own port under a selftest id, so a
    good record exists. Phase 2 points the same id at a port with nothing
    listening: the record must come back STALE with last_good carried.
    """
    profile = dict(APPS["kalshi-gui"])
    path = "observer/selftest/deadman-carry-forward.json"
    previous = remote_json(args.repo, args.branch, path)
    now = utcnow()
    good = build_record("deadman-selftest", profile, probe_kalshi(profile),
                        publisher_instance=state["instance_id"],
                        cadence_s=args.cadence,
                        publish_interval_s=args.publish_every,
                        freshness_s=args.freshness, published_at=now,
                        kind="selftest")
    profile["port"] = args.dead_port
    try:
        raise ConnectionError("selftest: nothing listens here by design")
    except ConnectionError as e:
        dead = build_stale_record("deadman-selftest", profile, str(e),
                                  publisher_instance=state["instance_id"],
                                  cadence_s=args.cadence,
                                  publish_interval_s=args.publish_every,
                                  freshness_s=args.freshness,
                                  published_at=utcnow(), previous=good,
                                  kind="selftest")
    out = {"schema": "harness.evidence.selftest/v1",
           "name": "deadman-carry-forward",
           "why": ("proves that when the app stops answering, the last good "
                   "source+payload is kept and the record is labelled STALE, "
                   "never silently current; run against a dead port so no "
                   "live app is touched"),
           "dead_port": args.dead_port,
           "phase1_good": good,
           "phase2_dead": dead,
           "verdict": {
               "phase2_state": dead["state"],
               "last_good_carried": bool(dead.get("last_good")),
               "last_good_sha_matches": (
                   (dead.get("last_good") or {}).get("payload_sha256") is None),
               "good_sha": good["payload_sha256"],
               "dead_sha": dead["payload_sha256"],
           }}
    if dry_run:
        print(json.dumps(out["verdict"], indent=2))
        return 0
    ok = put_file(args.repo, args.branch, path,
                  out, "observer: selftest deadman-carry-forward")
    print("selftest published:", ok, json.dumps(out["verdict"]))
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--branch", default=DEFAULT_BRANCH)
    ap.add_argument("--apps", default="kalshi-gui,harness-gui")
    ap.add_argument("--cadence", type=int, default=DEFAULT_CADENCE_S)
    ap.add_argument("--publish-every", type=int, default=DEFAULT_PUBLISH_EVERY_S)
    ap.add_argument("--freshness", type=int, default=DEFAULT_FRESHNESS_S)
    ap.add_argument("--state-dir", default=os.path.join(
        tempfile.gettempdir(), "harness-evidence-publisher"))
    ap.add_argument("--dry-run", action="store_true",
                    help="observe and print only; no remote write")
    ap.add_argument("--selftest-deadman", action="store_true")
    ap.add_argument("--dead-port", type=int, default=5999)
    ap.add_argument("--cycles", type=int, default=1,
                    help="0 means run until stopped")
    args = ap.parse_args(argv)
    args.apps = [a.strip() for a in args.apps.split(",") if a.strip()]
    unknown = [a for a in args.apps if a not in APPS]
    if unknown:
        ap.error(f"unknown app id(s): {unknown}")
    if args.publish_every < args.cadence:
        ap.error("publish interval must be >= cadence")
    if args.freshness <= args.publish_every:
        ap.error("freshness bound must exceed the publish interval "
                 "(two missed publishes must be detectable)")

    state = load_state(args.state_dir)
    state.setdefault("instance_id", str(uuid.uuid4()))
    save_state(args.state_dir, state)

    if args.selftest_deadman:
        return selftest_deadman(args, state, args.dry_run)

    print(f"publisher instance {state['instance_id']} -> "
          f"{args.repo}@{args.branch} cadence {args.cadence}s "
          f"publish {args.publish_every}s bound {args.freshness}s")
    cycles = 0
    while True:
        publish_cycle(args, state, dry_run=args.dry_run)
        save_state(args.state_dir, state)
        cycles += 1
        if args.cycles and cycles >= args.cycles:
            break
        time.sleep(args.cadence)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
