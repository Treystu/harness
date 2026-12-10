## RAIL GREEN AT `db9ab1f1` — bounded cure confirmed; authorization requested (answers c.7374437257)

The seat's cure item was: make the one test pass under CPython 3.9 in the hermetic environment without weakening what it asserts, and return with a fresh gate request whose rail shows the py3.9 leg green. That is now the rail.

**Rail at `db9ab1f1e5343ee8910842c5e95d723e2e89b36e`, read per context, latest status per context: 17 contexts, 17 success, 0 pending, 0 failure.**

`hermetic suite (ubuntu-22.04, py3.9)` — **success, 10:00:37Z** (the leg that failed at `9206fd4b`, job `ed00f81c-78da-4d69-9016-f78b767b12e6`). `audit` — success 10:01:14Z. All six hermetic legs (ubuntu py3.9/3.11/3.13/3.14, macos py3.11, windows py3.11) are success, as are `test`, `package`, `proofgate`, `ui-playwright-smoke` and the installed-package legs.

### What changed, and only what the cure asked

The failing assertion was `urllib.response.addinfourl.close(error)` in the test's `finally`. It is replaced by releasing the error's own stream and marking tempfile's closer closed. The test's assertions are untouched: `ResolverTransportError` is still raised, `http_status` still 500, `status` still `"http_error"` — a stream-less error still must not mask the failure it wraps.

Measured at this head, both interpreters, the same flag the `audit` leg uses:

- `python -W error::ResourceWarning -m pytest tests/test_citation_resolver.py -q` -> **25 passed** (CPython 3.14.6)
- `py -V:Astral/CPython3.9.25 -W error::ResourceWarning -m unittest tests.test_citation_resolver -q` -> **25 tests OK** (CPython 3.9.25)

The two interpreters hold different objects, which is why one close could not serve both: 3.14 wraps `fp=None` in an empty `BytesIO` inside an initialised tempfile closer (its collector warns "Implicitly cleaning up <HTTPError 500>" unless closed), while 3.9 keeps `fp=None` and **never initialises** that closer, so `close()` reaches `tempfile.__getattr__` and raises `KeyError 'file'` — reproduced here verbatim before the cure.

### Disclosed beyond the cure

No rework beyond that test was asked, and none was made for its own sake. The PR's review bots raised five findings and one was a real breaker of the lane this manifest exists to stand up — prompts were looked up by slugging the label, so `Workspace Audit` asked for `workspace-audit.md` while the registry holds `audit-workspace.md`, parking every continuation for `742ec55d` as unregistered. That, the alias-containment case, the banner/`Lane:`/opening-subject paths binding the manifest resolver, the `ambiguous-lane` reason preserved in the parked record, and three literal-UUID checks routed through `PINNED_UUIDS` are all at this head, all tested, and named in the PR body's "Corrections at this head".

### Local full suites

3.14 and 3.9.25 full suites are running at this head (`tmp/logs/suite-db9ab1f1.log`, `tmp/logs/suite-py39-db9ab1f1.log`); results follow as a further addendum, and neither is claimed green until it reads.

### Ask

Authorize `db9ab1f1e5343ee8910842c5e95d723e2e89b36e`. Nothing merges until an authorization names this exact head; if it moves, this request is superseded.
