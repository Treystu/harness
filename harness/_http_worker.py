"""Reapable child worker for cancellable :class:`HttpTransport` calls.

The parent owns retries and accounting. This process only owns one urllib
socket at a time, returning the raw HTTP body and retry-after header over
stdout. Credentials and the request body arrive on stdin, never in process
arguments.

A one-shot child reads one JSON request from stdin until EOF.  A persistent
child (``HARNESS_HTTP_WORKER_PERSISTENT=1``, set by the transport's worker
pool) reads newline-delimited requests from the same pipe and stays warm
across a question's calls; the parent still kills and reaps it on cancel.
"""
import json
import base64
import os
import sys
import urllib.error
import urllib.request


def handle_request(request):
    method = request.get("method", "POST")
    data = request.get("data_b64")
    data = base64.b64decode(data) if data is not None else None
    req = urllib.request.Request(
        request["url"],
        data=data,
        headers=request.get("headers", {}),
        method=method,
    )
    try:
        try:
            opener = (urllib.request.build_opener(_NoRedirect)
                      if request.get("no_redirect") else urllib.request.build_opener())
            response = opener.open(req, timeout=request["timeout"])
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            max_bytes = request.get("max_bytes")
            body = response.read(max_bytes) if max_bytes else response.read()
            result = {
                "status": response.getcode(),
                "body_b64": base64.b64encode(body).decode("ascii"),
                "retry_after": response.headers.get("Retry-After")
                if response.headers else None,
                "final_url": response.geturl(),
            }
    except BaseException as exc:
        result = {"exception": {"type": type(exc).__name__,
                                "message": str(exc)}}
    return result


def main():
    if os.environ.get("HARNESS_HTTP_WORKER_PERSISTENT") == "1":
        for line in sys.stdin.buffer:
            if not line.strip():
                continue
            try:
                request = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                result = {"exception": {"type": type(exc).__name__,
                                        "message": str(exc)}}
            else:
                result = handle_request(request)
            sys.stdout.write(json.dumps(result) + "\n")
            sys.stdout.flush()
        return
    request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    result = handle_request(request)
    sys.stdout.write(json.dumps(result))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


if __name__ == "__main__":
    main()
