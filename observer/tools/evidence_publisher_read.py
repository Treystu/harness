#!/usr/bin/env python3
"""Read-back and freshness verifier for the evidence publisher (FB-REQ 28).

Two independent remote routes are read and compared:
  1. the public raw endpoint (no token, no laptop-local state):
     https://raw.githubusercontent.com/<repo>/<branch>/<path>
  2. the GitHub API through gh (authenticated),
and both are checked against the record's own payload_sha256.

It then applies the freshness rule a remote seat applies:
  CURRENT only while now <= deadman.expires_at_utc AND state == CURRENT;
  otherwise STALE.

Exit 0 when every requested record is CURRENT and hash-clean, 1 otherwise.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

DEFAULT_REPO = "treystu/harness"
DEFAULT_BRANCH = "evidence/live-observer"


def canonical_sha256(obj: dict) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=True).encode()).hexdigest()


def parse_utc(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def raw_get(repo: str, branch: str, path: str) -> bytes:
    # Cache-bust: the raw CDN answers a cached copy for about a minute, and a
    # cached copy is not a read-back. The nonce is the only query the host gets.
    nonce = int(time.time() * 1000)
    url = (f"https://raw.githubusercontent.com/{repo}/{branch}/{path}"
           f"?readback={nonce}")
    # No Cache-Control request header: measured 2026-12-09T07:41Z, the header
    # made the request answer from a stale cache node (x-cache HIT, one revision
    # behind) while the plain request answered the current revision.
    with urllib.request.urlopen(urllib.request.Request(url), timeout=20) as r:
        body = r.read()
        if r.headers.get("x-cache", "").upper() == "HIT":
            print("   note: raw answered from an edge cache node", file=sys.stderr)
        return body


def api_get(repo: str, branch: str, path: str) -> bytes:
    p = subprocess.run(["gh", "api", "-H", "Accept: application/vnd.github.raw",
                        f"repos/{repo}/contents/{path}?ref={branch}"],
                       capture_output=True, timeout=60)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode()[:300])
    return p.stdout


def verdict(rec: dict, now: datetime) -> dict:
    if "deadman" not in rec:  # the index document: a listing, not a snapshot
        return {"state_field": None, "hash_ok": None, "age_s": None,
                "expires_in_s": None, "reader_labels": "INDEX",
                "run_id": None, "complete": None,
                "published_at_utc": None, "expires_at_utc": None,
                "port": None, "pid": None}
    exp = rec.get("deadman", {}).get("expires_at_utc")
    pub = rec.get("publisher", {}).get("published_at_utc")
    body = {k: v for k, v in rec.items() if k != "payload_sha256"}
    hash_ok = canonical_sha256(body) == rec.get("payload_sha256")
    age = (now - parse_utc(pub)).total_seconds() if pub else None
    left = (parse_utc(exp) - now).total_seconds() if exp else None
    fresh = left is not None and left >= 0
    state = rec.get("state")
    label = "CURRENT" if (fresh and state == "CURRENT" and hash_ok) else "STALE"
    return {"state_field": state, "hash_ok": hash_ok, "age_s": age,
            "expires_in_s": left, "reader_labels": label,
            "run_id": (rec.get("run") or {}).get("id"),
            "complete": (rec.get("completeness") or {}).get("complete"),
            "published_at_utc": pub, "expires_at_utc": exp,
            "port": (rec.get("app") or {}).get("port"),
            "pid": (rec.get("instance") or {}).get("pid")}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--branch", default=DEFAULT_BRANCH)
    ap.add_argument("--apps", default="kalshi-gui,harness-gui,index")
    ap.add_argument("--now", default=None,
                    help="override now (ISO Z) to test the expiry rule")
    args = ap.parse_args(argv)
    now = (parse_utc(args.now) if args.now
           else datetime.now(timezone.utc))
    failures = 0
    for app in [a.strip() for a in args.apps.split(",") if a.strip()]:
        path = ("observer/index.json" if app == "index"
                else f"observer/standing/{app}/latest.json")
        try:
            raw = raw_get(args.repo, args.branch, path)
        except (urllib.error.URLError, OSError) as e:
            print(f"{app}: raw read FAILED {e}")
            failures += 1
            continue
        try:
            api = api_get(args.repo, args.branch, path)
        except RuntimeError as e:
            print(f"{app}: api read FAILED {e}")
            failures += 1
            continue
        rec = json.loads(raw or b"{}")
        rec_api = json.loads(api or b"{}")
        v = verdict(rec, now)
        va = verdict(rec_api, now)
        # The public raw CDN can answer one revision behind (measured: x-cache
        # HIT, the previous publish, for up to its TTL). A revision behind is
        # still a real remote read; it is judged by ITS own timestamps, and the
        # freshest of the two routes gives the label.
        freshest = v if (va["published_at_utc"] or "") <= (
            v["published_at_utc"] or "") else va
        labels = {v["reader_labels"], va["reader_labels"]}
        overall = "CURRENT" if "CURRENT" in labels and not (
            "STALE" in labels and "CURRENT" not in labels) else freshest[
                "reader_labels"]
        print(f"{app}: reader_labels={overall} "
              f"raw={v['reader_labels']} api={va['reader_labels']} "
              f"raw_hash_ok={v['hash_ok']} api_hash_ok={va['hash_ok']} "
              f"raw_age_s={v['age_s']} api_age_s={va['age_s']} "
              f"port={freshest['port']} pid={freshest['pid']} "
              f"run={freshest['run_id']} complete={v['complete']} "
              f"publisher_run={(rec.get('publisher') or {}).get('run_id')}")
        print(f"   raw_sha256={hashlib.sha256(raw).hexdigest()} "
              f"bytes={len(raw)} raw_published={v['published_at_utc']} "
              f"expires={v['expires_at_utc']}")
        print(f"   api_bytes={len(api)} api_published={va['published_at_utc']} "
              f"api_expires={va['expires_at_utc']}")
        if app != "index" and (overall != "CURRENT"
                               or not v["hash_ok"] or not va["hash_ok"]
                               or va["reader_labels"] != "CURRENT"):
            failures += 1
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
