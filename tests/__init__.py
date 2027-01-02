"""Test package — and the suite's ledger isolation switch.

The unit suite deliberately exercises ledger-writing paths (`jev_eval`,
`plan_verdict`, `brief_built`, cost events). Without an explicit
``HARNESS_LEDGER`` those writes land in whatever ledger the ambient
environment resolves to, which on an operator machine is the *real*
``~/.config/harness/ledger.jsonl`` — the evidence store the suite must never
touch. The live ledger had collected tens of thousands of zero-cost fallback
``jev_eval`` events that way, and because the chain is append-only they cannot
be removed without rewriting it.

So the suite pins one fresh temporary path for the whole process, before any
test constructs a ledger. This module is imported as soon as any test module
does ``from tests._fake import ...`` (the parent package is imported first),
which happens during discovery, i.e. before the first test runs.

An ambient ``HARNESS_LEDGER`` is deliberately *overridden* rather than
respected: a private ledger is the right default for a live lane run, and
exactly the wrong outcome for a test run pointed at it. A test that needs a
specific ledger sets ``HARNESS_LEDGER`` for its own duration (see
``tests/test_cost_cli.py``).
"""

import os
import socket as _socket
import sys
import tempfile
import unittest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

#: Directory holding the suite's ledger. Created once per process.
LEDGER_ISOLATION_DIR = tempfile.mkdtemp(prefix="harness-test-ledger-")

#: The path every test in this run resolves unless it says otherwise.
LEDGER_ISOLATION_PATH = os.path.join(LEDGER_ISOLATION_DIR, "ledger.jsonl")

os.environ["HARNESS_LEDGER"] = LEDGER_ISOLATION_PATH

#: The suite must never move the operator's foreground. Measured 2026-12-02
#: 20:28:55Z: a watch-suite run called ``foreground_blocker``, which called
#: ``SetForegroundWindow`` on the real FreeBuff window while the owner was typing
#: in ChatGPT (focus-requests.jsonl: caller=windows_freebuff_watch.py:1190,
#: granted=true, control.json enabled=false since 19:50:39Z). The activation path
#: now refuses while this flag is set, so a test that forgets its desktop seam
#: fails to move focus instead of taking it. Focus traces go to a temp file for
#: the same reason the ledger does.
FOCUS_ISOLATION_DIR = tempfile.mkdtemp(prefix="harness-test-focus-")
os.environ["HARNESS_DRIVER_NO_DESKTOP_ACTIVATION"] = "1"
os.environ["HARNESS_DRIVER_FOCUS_TRACE"] = os.path.join(
    FOCUS_ISOLATION_DIR, "focus-requests.jsonl")

#: The live control record is an owner artifact: on this laptop it has said
#: enabled=false since 19:50:39Z, and a suite that reads it treats every wait as
#: stopped. Pin an enabled control for the process so the stop gate is exercised
#: only by tests that set their own record.
CONTROL_ISOLATION_PATH = os.path.join(FOCUS_ISOLATION_DIR, "driver-control.json")
with open(CONTROL_ISOLATION_PATH, "w", encoding="utf-8") as _control_handle:
    _control_handle.write('{"enabled": true, "paused": false, "updated_by": "tests"}')
os.environ["HARNESS_DRIVER_CONTROL_FILE"] = CONTROL_ISOLATION_PATH

#: Operator home and state directory (#656). A test that forgets its own
#: isolation must still not be able to write the live operator tree, so both
#: anchors are pinned per process, for the same reason as the ledger path:
#: ``History`` saves turns and ``remember_turn`` projects them into
#: ``$HARNESS_CONFIG_DIR/chat_history/conversation_memory.json``, while
#: ``serve_log.default_log_path()`` resolves under ``$HARNESS_HOME``. Before
#: this guard the suite appended test fixtures to the operator's real memory:
#: 434 of its 1163 facts carried fixture temp paths. An ambient
#: ``HARNESS_CONFIG_DIR`` is deliberately *overridden*, not respected -- a test
#: run pointed at a live lane's state is the failure, not the intent.
HOME_ISOLATION_DIR = tempfile.mkdtemp(prefix="harness-test-home-")
CONFIG_ISOLATION_DIR = os.path.join(HOME_ISOLATION_DIR, "config")

os.environ["HARNESS_HOME"] = os.path.join(HOME_ISOLATION_DIR, "home")
os.environ["HARNESS_CONFIG_DIR"] = CONFIG_ISOLATION_DIR

#: Hermetic user home for the whole process. Key resolvers read
#: ``~/.config/scmorc/*.env`` through ``expanduser`` and the server instance
#: lock lives under ``~/.harness``; if HOME/USERPROFILE point at the operator's
#: real profile, the suite sees the live install and real key files and its
#: results depend on the machine. Point both at an empty temp home so running
#: tests never touches or inherits the operator tree.
TEST_USER_HOME = os.path.join(HOME_ISOLATION_DIR, "user-home")
os.makedirs(TEST_USER_HOME, exist_ok=True)
os.environ["HOME"] = TEST_USER_HOME
os.environ["USERPROFILE"] = TEST_USER_HOME

#: The server-start catalog refresh (catalog_refresh) must not fire inside
#: a test: key resolvers legitimately find the operator's real keys (env
#: vars, ``~/.config`` files HOME still points at), so a server start in a
#: test would make real catalog GETs -- the network guard below records
#: exactly that. Pin the refresh's own opt-out for the process, the same
#: pattern as the desktop-activation refusal above; the manual
#: ``harness economics --refresh-catalogs`` path is not gated and the
#: refresh tests drive ``refresh_catalogs`` directly with fixtures.
os.environ["HARNESS_CATALOG_REFRESH_DISABLE"] = "1"
# The provider reachability probe is an intentional live TCP check in
# production; the hermetic suite injects its probe explicitly or disables it.
os.environ.setdefault("HARNESS_PROVIDER_PROBE", "0")

#: The driver's C1 store is live operator state. Under the traced coverage
#: battery argv is not unittest, so the watch's test-run temp store does not
#: engage and the claim path resolved the real store; an empty hermetic home
#: then made eight claim tests fail on a missing pin. Pin a temp store and its
#: stamp for every run, so the store the suite exercises is never the live one
#: and never depends on how the suite was started.
STATE_ISOLATION_DIR = tempfile.mkdtemp(prefix="harness-test-driver-state-")
os.environ["HARNESS_DRIVER_STATE_DIR"] = STATE_ISOLATION_DIR
os.environ["HARNESS_DRIVER_SHA"] = "0" * 40

#: Provider availability is real cross-run state (harness/availability.py).
#: Two rules keep the suite hermetic: never resolve the operator's
#: ~/.config/harness/availability.json, and never let one test's HTTP 402
#: reorder a later test's ladder. The TTL is pinned to 0 so a recorded verdict
#: expires on arrival; a test that needs live exclusion constructs its own
#: ``AvailabilityLedger`` with a real TTL.
AVAILABILITY_ISOLATION_DIR = tempfile.mkdtemp(
    prefix="harness-test-availability-")
os.environ["HARNESS_AVAILABILITY_PATH"] = os.path.join(
    AVAILABILITY_ISOLATION_DIR, "availability.json")
os.environ["HARNESS_AVAILABILITY_TTL"] = "0"

#: The tiers snapshot's freshness window is a wall-clock verdict on a
#: committed file (GD-1, #1110): priced against the real clock, every
#: hermetic suite that prices through the snapshot starts refusing the
#: day the committed capture ages past max_age_days -- a calendar bomb
#: in the fixtures, not a product signal (Codex patrol, PR #1115). The
#: suite pins the freshness reference clock one day after the committed
#: snapshot's 2026-12-28 capture. Tests that exercise staleness pass an
#: explicit ``now`` or patch the checker, both of which outrank the pin.
os.environ["HARNESS_SNAPSHOT_NOW"] = "2026-12-29T00:00:00+00:00"

#: The dispatch bus (U1, identity unification). ``scripts.freebuff_queue`` no
#: longer carries a default issue number: a tick with no readable record refuses
#: by name. That is right for the driver and wrong for a test that exercises
#: posting without designating a bus - and the failures it caused were invisible
#: on an operator machine that happened to hold a live ``queue.json``, so they
#: surfaced only in CI. The suite therefore designates its OWN bus, in a temp
#: directory, whatever the ambient environment says (the same override rule as
#: the ledger above). The number is synthetic (900001) and is not a claim about
#: any real issue; a test that needs a particular record patches
#: ``HARNESS_FREEBUFF_QUEUE_STATE`` for its own duration.
QUEUE_ISOLATION_DIR = tempfile.mkdtemp(prefix="harness-test-queue-")
QUEUE_ISOLATION_PATH = os.path.join(QUEUE_ISOLATION_DIR, "queue.json")
with open(QUEUE_ISOLATION_PATH, "w", encoding="utf-8") as _queue_handle:
    # History names the buses this repository's fixtures are actually filed on
    # (#684, #843, #844): a receipt or dispatch fixture keeps resolving, which
    # is the same history rule the driver applies. The current bus stays
    # synthetic so no test can read the suite's record as a real designation.
    _queue_handle.write('{"current": 900001, "history": [900000, 844, 843, 684]}')
os.environ["HARNESS_FREEBUFF_QUEUE_STATE"] = QUEUE_ISOLATION_PATH

#: Driver watch control file (#656-class ambient state). The watch reads
#: ``$HARNESS_DRIVER_CONTROL_FILE`` (defaulting to the operator's real
#: ``~/.harness/driver-watch/control.json``), so a test that forgets to pin
#: it can read a live lane's paused/stopped control state and silently
#: short-circuit. Pin one nonexistent path per process, matching the ledger /
#: home isolation above; tests that need a specific control file set the env
#: var (or patch ``local_control_state``) for their own duration.
CONTROL_ISOLATION_DIR = tempfile.mkdtemp(prefix="harness-test-control-")
os.environ["HARNESS_DRIVER_CONTROL_FILE"] = os.path.join(
    CONTROL_ISOLATION_DIR, "control.json")


# ---------------------------------------------------------------------------
# Network guard: the suite is hermetic, so it may talk to loopback and nothing
# else. Every test either patches its network seam or runs a local server; a
# test that forgets (a new auto-fetch behind an old test's patch, say) would
# otherwise reach the real internet, pass on a machine with a network and
# leak a ResourceWarning on the one that has none. Names are resolved and
# connections are made through the two guarded functions below; a non-loopback
# attempt is recorded in ``NETWORK_VIOLATIONS`` and refused with an OSError,
# and ``tests/test_zz_network_guard.py`` (last in discovery order) fails the
# run if anything was recorded -- even when the code under test swallowed the
# error. Set ``HARNESS_TEST_ALLOW_NETWORK=1`` to disable it (live probes).
# ---------------------------------------------------------------------------
NETWORK_VIOLATIONS = []
_LOOPBACK_NAMES = {"localhost", "0.0.0.0", ""}


def _is_loopback_host(host):
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if host is None:
        return True
    host = str(host).strip().lower().strip("[]")
    if host in _LOOPBACK_NAMES or host.endswith(".localhost"):
        return True
    # Only a real IP literal is loopback by address: a *name* that merely
    # starts with "127." (127.evil.example) resolves wherever its owner says.
    import ipaddress
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return (mapped or ip).is_loopback


def _refuse(kind, target):
    NETWORK_VIOLATIONS.append(f"{kind} {target!r}")
    raise OSError(f"tests are hermetic: refused real network {kind} {target!r}")


def _report_violations_at_exit():
    # A single-module run (``python -m unittest tests.test_x``) never reaches
    # tests/test_zz_network_guard.py; surface what was recorded anyway.
    if NETWORK_VIOLATIONS:
        sys.stderr.write("NETWORK_VIOLATIONS (tests reached the real network): "
                         + "; ".join(NETWORK_VIOLATIONS) + "\n")


if os.environ.get("HARNESS_TEST_ALLOW_NETWORK") != "1":
    import atexit
    atexit.register(_report_violations_at_exit)
    _real_connect = _socket.socket.connect
    _real_connect_ex = _socket.socket.connect_ex
    _real_getaddrinfo = _socket.getaddrinfo
    _real_gethostbyname = _socket.gethostbyname
    _real_gethostbyname_ex = _socket.gethostbyname_ex
    _real_gethostbyaddr = _socket.gethostbyaddr

    def _guarded_connect(self, address):
        if (isinstance(address, tuple) and address
                and not _is_loopback_host(address[0])):
            _refuse("connect", address[:2])
        return _real_connect(self, address)

    def _guarded_connect_ex(self, address):
        if (isinstance(address, tuple) and address
                and not _is_loopback_host(address[0])):
            _refuse("connect", address[:2])
        return _real_connect_ex(self, address)

    def _guarded_getaddrinfo(host, *args, **kwargs):
        if not _is_loopback_host(host):
            try:
                import ipaddress
                ipaddress.ip_address(str(host).strip("[]"))
            except ValueError:
                _refuse("resolve", host)
        return _real_getaddrinfo(host, *args, **kwargs)

    def _guarded_gethostbyname(host):
        if not _is_loopback_host(host):
            _refuse("resolve", host)
        return _real_gethostbyname(host)

    def _guarded_gethostbyname_ex(host):
        if not _is_loopback_host(host):
            _refuse("resolve", host)
        return _real_gethostbyname_ex(host)

    def _guarded_gethostbyaddr(host):
        # A reverse lookup of a non-loopback address is a real DNS query.
        if not _is_loopback_host(host):
            _refuse("reverse-resolve", host)
        return _real_gethostbyaddr(host)

    _socket.socket.connect = _guarded_connect
    _socket.socket.connect_ex = _guarded_connect_ex
    _socket.getaddrinfo = _guarded_getaddrinfo
    _socket.gethostbyname = _guarded_gethostbyname
    _socket.gethostbyname_ex = _guarded_gethostbyname_ex
    _socket.gethostbyaddr = _guarded_gethostbyaddr


# ---------------------------------------------------------------------------
# Process-wide learned state. harness.chat remembers that a model rejected
# the reasoning parameter so later calls skip the doomed first attempt. That
# memory is correct in production and is contamination in a test run: one test
# that provokes a rejection would silently change the behaviour an unrelated
# test later asserts, and the failure appears in whichever module happens to be
# discovered second. Cleared before every test, for the same reason the ledger
# path and the network guard are pinned per process.
# ---------------------------------------------------------------------------
try:
    from harness.chat import reset_reasoning_param_memory
except Exception:  # pragma: no cover - must never break discovery
    reset_reasoning_param_memory = None


if reset_reasoning_param_memory is not None:
    _testcase_setUp = unittest.TestCase.setUp
    import time as _time


    def _setUp_clearing_reasoning_memory(self, *args, **kwargs):
        reset_reasoning_param_memory()
        # The watch's tick envelope is real elapsed time since module import.
        # A long full-suite process would otherwise hand later watch tests an
        # already-spent tick and make them defer claims they expect to run.
        watch_module = sys.modules.get("scripts.windows_freebuff_watch")
        if watch_module is not None:
            watch_module.TICK_STARTED = _time.monotonic()
            try:
                watch_module.TICK_STEP_MARKS.clear()
            except Exception:
                pass
        return _testcase_setUp(self, *args, **kwargs)


    unittest.TestCase.setUp = _setUp_clearing_reasoning_memory
