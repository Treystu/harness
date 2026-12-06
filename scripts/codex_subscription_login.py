"""One-time ChatGPT subscription sign-in for the Codex backend.

Runs the OAuth 2.0 Authorization Code + PKCE flow the Codex CLI uses
(public client id ``app_EMoamEEZ73f0CkXaXp7hrann`` against
auth.openai.com), listening on 127.0.0.1:1455 for the callback, then
writes the token bundle to the Harness slot
(``~/.config/harness/codex-subscription.json``, mode 0600), where
``harness/codex_subscription.py`` reads it (the Codex CLI's own
``~/.codex/auth.json`` is honored as an alternative source and is never
written by Harness).

Usage (interactive, by the operator -- this is the ONE manual step):

    python scripts/codex_subscription_login.py

The script prints the authorize URL (and tries to open it in a
browser). Sign in with the ChatGPT account whose subscription should
back Harness; the browser returns to the local listener, the code is
exchanged, and the bundle is saved. Nothing is printed that contains a
token value -- only the account id's presence is confirmed.
"""
import base64
import hashlib
import http.server
import os
import secrets
import sys
import time
import urllib.parse
import webbrowser

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                os.pardir))

from harness.codex_subscription import (  # noqa: E402
    OAUTH_AUTHORIZE_URL,
    OAUTH_CLIENT_ID,
    OAUTH_REDIRECT_URI,
    OAUTH_SCOPES,
    OAUTH_TOKEN_URL,
    account_id_for,
    bundle_from_token_response,
    post_form,
    save_bundle,
)
from harness.config import CODEX_SUBSCRIPTION_SLOT_FILE  # noqa: E402
from harness.errors import HarnessError  # noqa: E402

CALLBACK_HOST = "127.0.0.1"
CALLBACK_PORT = 1455
CALLBACK_PATH = "/auth/callback"


def generate_pkce():
    """A (code_verifier, S256 code_challenge) pair for one flow."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)) \
        .decode("ascii").rstrip("=")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def build_authorize_url(state, code_challenge):
    """The auth.openai.com authorize URL for the Codex PKCE flow."""
    query = urllib.parse.urlencode({
        "response_type": "code",
        "client_id": OAUTH_CLIENT_ID,
        "redirect_uri": OAUTH_REDIRECT_URI,
        "scope": OAUTH_SCOPES,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    })
    return f"{OAUTH_AUTHORIZE_URL}?{query}"


def exchange_code(code, code_verifier, *, post_form_fn=None):
    """Exchange an authorization code for a token bundle."""
    post_form_fn = post_form_fn or post_form
    status, data = post_form_fn(OAUTH_TOKEN_URL, {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": OAUTH_REDIRECT_URI,
        "client_id": OAUTH_CLIENT_ID,
        "code_verifier": code_verifier,
    })
    if status != 200 or not isinstance(data, dict) \
            or not data.get("access_token"):
        raise HarnessError(
            f"Codex sign-in token exchange failed (HTTP {status}): "
            f"{data.get('error') if isinstance(data, dict) else data}")
    bundle = bundle_from_token_response(data)
    if not bundle.get("refresh_token"):
        raise HarnessError(
            "Codex sign-in returned no refresh token; without one the "
            "bundle dies with the access token and cannot refresh "
            "automatically. No bundle was saved.")
    if not account_id_for(bundle):
        raise HarnessError(
            "Codex sign-in returned no account id; the subscription "
            "backend cannot route without one. No bundle was saved.")
    return bundle


def wait_for_callback(expected_state, *, host=CALLBACK_HOST,
                      port=CALLBACK_PORT, timeout=600):
    """Serve one OAuth callback on the local listener; return the code.

    Raises HarnessError on a state mismatch, an OAuth error response,
    or timeout -- a callback that cannot be tied to this flow's state
    is never exchanged.
    """
    result = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            params = urllib.parse.parse_qs(parsed.query)
            if parsed.path != CALLBACK_PATH:
                self.send_response(404)
                self.end_headers()
                return
            result.update({k: v[0] for k, v in params.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                b"<html><body><h1>Sign-in received.</h1>"
                b"<p>You can close this tab and return to the terminal."
                b"</p></body></html>")

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer((host, port), Handler)
    try:
        # Keep serving until the callback itself arrives or the
        # deadline passes: a stray request (a browser's /favicon.ico
        # probe, a port scanner) is answered 404 by the handler and
        # must not end the wait and report a false timeout.
        deadline = time.monotonic() + timeout
        while not result:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            server.timeout = remaining
            server.handle_request()
    finally:
        server.server_close()
    if not result:
        raise HarnessError(
            f"Codex sign-in timed out after {timeout}s waiting for the "
            f"browser callback on {host}:{port}.")
    if result.get("state") != expected_state:
        raise HarnessError(
            "Codex sign-in callback state mismatch; refusing to exchange "
            "a code that is not tied to this sign-in attempt.")
    if result.get("error"):
        raise HarnessError(
            f"Codex sign-in was refused by the provider: "
            f"{result['error']} {result.get('error_description', '')}".strip())
    code = result.get("code")
    if not code:
        raise HarnessError("Codex sign-in callback carried no code.")
    return code


def main(argv=None):
    verifier, challenge = generate_pkce()
    state = secrets.token_urlsafe(24)
    url = build_authorize_url(state, challenge)
    print("Open this URL and sign in with your ChatGPT account:")
    print()
    print(f"  {url}")
    print()
    print(f"Waiting for the callback on {CALLBACK_HOST}:{CALLBACK_PORT} ...")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    code = wait_for_callback(state)
    bundle = exchange_code(code, verifier)
    save_bundle(bundle)
    print("Signed in. Token bundle saved to the Harness slot "
          f"({CODEX_SUBSCRIPTION_SLOT_FILE}, mode 0600); "
          "account id confirmed present. Harness's codex-subscription "
          "backend is now armed; tokens refresh automatically.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
