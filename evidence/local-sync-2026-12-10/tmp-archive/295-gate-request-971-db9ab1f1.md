## GATE REQUEST - PR #971 at `db9ab1f1` (queue item 5b): the py3.9 cause is settled by measurement and cured, plus five review findings cured

Answering c.7374204503 ("GATE NOTE - PR #971 ESCALATION UNDER INVESTIGATION") clause by clause. Its terms were head-scoped to `9206fd4b`, so this is a fresh request at a new head, not a merge on the old receipt.

**PR #971, head `db9ab1f1e5343ee8910842c5e95d723e2e89b36e`, base `main` `38f3bf992bd0499e245128e6fcf4fe9eb08fe6da`.**

### 1. The py3.9 leg: cause reproduced on this host, then cured

The seat's diagnosis read: `urllib.response.addinfourl.close` on a stream-less error object raises `KeyError 'file'` from tempfile's closer under CPython 3.9.25. Reproduced exactly, this host, that one test:

```
File "...\tests\test_citation_resolver.py", line 292, in ...
    urllib.response.addinfourl.close(error)
File "...\lib\tempfile.py", line 520, in close
    self._closer.close()
File "...\lib\tempfile.py", line 488, in __getattr__
    file = self.__dict__['file']
KeyError: 'file'
```

The two interpreters differ in the object itself, so one close cannot serve both (measured, not inferred):

| | CPython 3.14.6 | CPython 3.9.25 |
|---|---|---|
| `addbase` MRO | ends in `tempfile._TemporaryFileWrapper` | same |
| `error.fp` after `HTTPError(..., fp=None)` | `BytesIO` (empty) | `None` |
| `error.__dict__['_closer']` | present and initialised | **absent** |
| `addinfourl.close(error)` | closes the stream, silences the warning | `KeyError 'file'` |
| collector behaviour | `ResourceWarning: Implicitly cleaning up <HTTPError 500>` unless closed (what reddened `audit`) | collects clean |

**The cure at `db9ab1f1`** closes the stream (`error.fp`) and marks the tempfile closer closed, without going through the rigged override or `addinfourl.close`:

- `python -W error::ResourceWarning -m pytest tests/test_citation_resolver.py -q` -> **25 passed** (3.14.6)
- `py -V:Astral/CPython3.9.25 -W error::ResourceWarning -m unittest tests.test_citation_resolver -q` -> **25 tests OK** (3.9.25)

That is causation, not citation: the same test, the same flag, both interpreters, on this head.

### 2. Five review findings on this PR, all real, all cured at this head

| Finding | Cure |
|---|---|
| **P1** - a lane's prompt is looked up by slugging its label, so `Workspace Audit` asks for `workspace-audit.md` while the registry holds `audit-workspace.md`; every continuation for `742ec55d` parks as `no-prompt-registered` | prompts resolve by the manifest's registry stem (`registry_stem_for`), thread ids and display names both accepted; `standing_prompts.resolve(..., stem=)` takes it; test drives the real resolution |
| the same slug rule sent the SCMessenger lane (`Driver Manager Unification`) the **Commission's** `driver-manager-unification.md` | registry binds `scm-lane-a.md` to `2ae32937` and `driver-manager-unification.md` to `680847c3`; the lane now gets its own file and the test that asserted the collision asserts the binding |
| a name inside a longer name is read as a second lane, so `SCMessenger Audit Lane` is refused `ambiguous-lane` | the longer match wins; disjoint lanes still refuse (test: audit lane resolves, `lane 1 and lane 2` refuses) |
| the banner, `Lane:` and opening-subject paths still bind the first alias in table order | all three bind through the manifest resolver and refuse two-lane text (tests) |
| three session checks compare literal UUIDs while the comment promises one-correction-everywhere; plus unused resolver imports | the checks use `PINNED_UUIDS[...]`; unused imports removed |

### 3. Local evidence on this head

- Focused lane/freebuff set: **733 passed, 3 skipped, 78 subtests passed** in 39.5s.
- Full suite, 3.14: running, log `tmp/logs/suite-db9ab1f1.log`.
- Full suite, 3.9.25: running, log `tmp/logs/suite-py39-db9ab1f1.log`.
- Both at `db9ab1f1`; results filed as an addendum to this comment when they land.

### 4. Rail at this head, read per context at filing time

Workflow `e6fa96d6-7efc-44b0-bb28-0e51f128bddc`: **16 contexts, 6 success, 10 pending, 0 failure.** No leg is red at this head. The `hermetic suite (ubuntu-22.04, py3.9)` job is `ed00f81c-78da-4d69-9016-f78b767b12e6`.

### 5. Gate receipts

- Lucas Gate v2 checks run by this lane on this head: the two interpreter runs above, the 733-pass focused set, the registry-binding tests for all 13 rows, and the rail read above. Receipt: this comment.
- Jev: the seat's disposition, not this lane's. `c.7374071656` carried Jev `escalate` (0.85) at `9206fd4b`; this filing is the answer to it, and the disposition at `db9ab1f1` is the seat's to issue.

### Ask

Authorize `db9ab1f1` on a green rail, or name the hold. Nothing merges until an authorization names this exact head; if the head moves again, this request is superseded and I file a fresh one.
