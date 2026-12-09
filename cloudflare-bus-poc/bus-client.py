#!/usr/bin/env python3
"""bus-client.py — client for the muse-bus-poc Worker.

Reads the bus token from bus-token.txt next to this script (never printed).
Each invocation is a fresh process and prints: HTTP status, round-trip
latency (client-side wall clock, ms), and the JSON response.

Usage:
  bus-client.py post <channel> <from> <kind> <body>
  bus-client.py get  <channel> [since_seq]
  bus-client.py get-bad-token <channel>     # negative auth test
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = "https://muse-bus-poc.bigenergyco.workers.dev"
HERE = os.path.dirname(os.path.abspath(__file__))


def load_token():
    with open(os.path.join(HERE, "bus-token.txt")) as f:
        return f.read().strip()


def call(method, path, token, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    # Cloudflare's edge bans the default Python-urllib signature (error 1010);
    # a named client UA is required for the request to reach the Worker.
    req.add_header("User-Agent", "muse-bus-client/1.0")
    req.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            status, body = resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        status, body = e.code, e.read().decode()
    elapsed_ms = (time.perf_counter() - start) * 1000
    print(f"HTTP {status}  latency_ms={elapsed_ms:.0f}")
    print(body)
    return status


def main():
    if len(sys.argv) < 3:
        print(__doc__, file=sys.stderr)
        return 2
    cmd, channel = sys.argv[1], sys.argv[2]
    if cmd == "post" and len(sys.argv) == 6:
        payload = {"from": sys.argv[3], "kind": sys.argv[4], "body": sys.argv[5]}
        return 0 if call("POST", f"/channels/{channel}/messages", load_token(), payload) in (200, 201) else 1
    if cmd == "get":
        since = sys.argv[3] if len(sys.argv) > 3 else "0"
        return 0 if call("GET", f"/channels/{channel}/messages?since_seq={since}", load_token()) == 200 else 1
    if cmd == "get-bad-token":
        return 0 if call("GET", f"/channels/{channel}/messages", "definitely-wrong-token") == 401 else 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
