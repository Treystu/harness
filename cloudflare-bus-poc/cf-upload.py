#!/usr/bin/env python3
"""cf-upload.py — sibling of cf-api for non-JSON Cloudflare calls.

cf-api is JSON-only; Worker script upload is multipart/form-data. This
script reuses the same dynamic_credentials surrogate as cf-api: the real
Cloudflare API token never enters this process.

Usage:
  cf-upload.py upload <account_id> <script_name> <worker.js> <kv_namespace_id>
  cf-upload.py secret <account_id> <script_name> <secret_name> <token_file>

The `secret` subcommand reads the secret value from <token_file> and sends
it as a Worker secret_text binding. The value is never printed.
"""
import json
import sys
import urllib.error
import urllib.request
import uuid

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import add_surrogate_to_request, read_json_response

API = "https://api.cloudflare.com/client/v4"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")


def call(method, path, data, content_type):
    request = urllib.request.Request(API + path, data=data, method=method)
    request.add_header("Content-Type", content_type)
    add_surrogate_to_request(
        request, "custom.cloudflare", allowed_hosts=["api.cloudflare.com"]
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(
            request, timeout=60
        ) as response:
            return response.status, read_json_response(response)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:4000]


def multipart(parts):
    """parts: list of (name, filename_or_None, content_type, bytes)."""
    boundary = "----musebuspoc" + uuid.uuid4().hex
    out = b""
    for name, filename, ctype, blob in parts:
        out += f"--{boundary}\r\n".encode()
        disp = f'Content-Disposition: form-data; name="{name}"'
        if filename:
            disp += f'; filename="{filename}"'
        out += (disp + "\r\n").encode()
        out += f"Content-Type: {ctype}\r\n\r\n".encode()
        out += blob + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return out, f"multipart/form-data; boundary={boundary}"


def do_upload(account_id, script_name, worker_path, kv_id):
    with open(worker_path, "rb") as f:
        module = f.read()
    metadata = {
        "main_module": "worker.js",
        "bindings": [
            {"type": "kv_namespace", "name": "BUS_KV", "namespace_id": kv_id}
        ],
    }
    body, ctype = multipart(
        [
            ("metadata", None, "application/json", json.dumps(metadata).encode()),
            ("worker.js", "worker.js", "application/javascript+module", module),
        ]
    )
    status, resp = call(
        "PUT", f"/accounts/{account_id}/workers/scripts/{script_name}", body, ctype
    )
    print(f"HTTP {status}")
    print(json.dumps(resp) if not isinstance(resp, str) else resp)
    return 0 if status == 200 else 1


def do_secret(account_id, script_name, secret_name, token_file):
    with open(token_file) as f:
        value = f.read().strip()
    payload = {"name": secret_name, "text": value, "type": "secret_text"}
    status, resp = call(
        "PUT",
        f"/accounts/{account_id}/workers/scripts/{script_name}/secrets",
        json.dumps(payload).encode(),
        "application/json",
    )
    print(f"HTTP {status}")
    print(json.dumps(resp) if not isinstance(resp, str) else resp)
    return 0 if status == 200 else 1


def main():
    if len(sys.argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    cmd = sys.argv[1]
    if cmd == "upload" and len(sys.argv) == 6:
        return do_upload(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5])
    if cmd == "secret" and len(sys.argv) == 6:
        return do_secret(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
