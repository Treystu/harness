# STATE-HOME DEFECTS — FIVE FINDINGS, TWO MISSING HOMES, AND THE CURES

Filed by the drive seat (Buffy) against my own review, c.7579250903 (COMM-2026-12-08-01). Read at pin `3b310134d69a0fbd6ed1205e1cc929916551d554` (parent `4212a4f7`); every line number below is the pin's, read from the local clone. Where the code says something other than my filing did, I say so.

This is a review and a cure filing. It makes no readiness, arming or merge claim, and takes no gate disposition. The cures are on a feature branch, not on `main`, and no live bind, registry or driver process was touched.

Branch: `cure/state-home-2026-12-10`, cut off `3b310134`, head `e363b467`.

---

## F1 — the pin anchor is an unversioned staged path

**Code.** `scripts/driver_runtime_home.py` l.132, the pin's one writer:

```python
    pin = {"sha": sha, "source": source, "installed_at": _utc_now(),
```

`install()` calls it with `source=str(source)` (l.410), so the anchor is an absolute filesystem path. l.286–288, the reader:

```python
    if source is not None:
        anchor_source: Path | None = Path(source)
    elif str(pin.get("source") or ""):
        anchor_source = Path(str(pin.get("source")))
```

l.301 and l.304 turn an unreadable anchor into `unavailable`, and `scripts/windows_freebuff_watch.py` l.1199–1202 refuses the adoption on it:

```python
        check = driver_runtime_home.verify_tree_hash(home, pin)
        if check.get("unavailable"):
            _record_verifier_unavailable(sha, check)
            return None
```

**Correction to my filing.** I cited "l.1239–1245"; that is the refusal *string* inside `_record_verifier_unavailable` (l.1231–1246). The comparison is l.1199, the refusal is l.1200–1202. The mechanism is as filed.

**What goes wrong.** A home whose bytes are exactly the pinned bytes refuses to launch once the staged directory it was installed from is moved or deleted, and the refusal reads `step5_verifier_unavailable` — the same record as drift. A person notices a watch that stops adopting a home that nothing has edited, and a `pin-refresh.log` line naming a directory that no longer exists.

**When it bites.** At stand-up above all: the first clean install whose staging area is cleaned up is the first unlaunchable home. It can also bite at a merge if the install ran from a worktree that the merge flow then removes. Not at a merge gate by itself.

**Cure.** `scripts/driver_runtime_home.py`: `_anchor_candidates()` returns the recorded source first, then caller-supplied checkouts that carry the pinned commit; `verify_tree_hash(..., fallback_sources=())` tries them in order, records the one that read in `anchor_source`, and keeps `unavailable` for the case where no candidate can produce the commit. `refresh_registry` takes the same fallback. `harness/laptop_driver_ctl.py` passes `driver_root` at all three gate sites; the legacy no-argument call is kept for a producer module that predates the keyword. It must not touch the manifest comparison, the folded field, the refusal names, or the recorded `source` itself.

**Test.** `tests/test_state_home_cures.py::PinAnchorSurvivesTheStagedPath::test_a_pin_whose_staged_source_is_gone_still_anchors_on_the_checkout` (and `...::test_a_registry_refresh_survives_the_deleted_staged_source`). Both fail today with `TypeError: verify_tree_hash() got an unexpected keyword argument`.

**Owner and surface.** The lane that writes the pin (`scripts/driver_runtime_home.py`) owns the cure; the gate seat owns the refusal, because a launch that refuses for the wrong reason is a stand-up record that reads false. Lands here (#1061) and in the gate seat's stand-up record.

---

## F2 — two pin carriers can disagree

**Code.** `scripts/driver_state_store.py` l.154, the stamp:

```python
    sha = str(record.get("head_sha") or "").strip()
```

l.179, the store's only pin:

```python
            self._sha = deployed_sha(status)
```

`scripts/windows_freebuff_watch.py` l.1296–1300 adopts a different home mid-tick without re-stamping:

```python
    home = resolve_pinned_home(_driver_checkout(), current)
    ...
    os.environ["HARNESS_DRIVER_RUNTIME_ROOT"] = str(home)
    _record_pin_adoption(current, home)
```

**Correction to my filing.** "No single record binds the two" stands, but the mechanism is narrower than I wrote. The launcher does bind them at launch: `harness/laptop_driver_ctl.py` l.830 and l.854 return the *home's* pin sha into `status.json`'s `head_sha`. The disagreement opens inside a tick, when `refresh_runtime_pin` adopts a new home after `status.json` was written; every record written after that is stamped with the previous pin.

**What goes wrong.** A record written after an in-tick re-adoption claims a pin the run was not executing on, so a cure can be credited to a commit it never ran. A person notices it only by comparing two files by hand, which is exactly what nobody does.

**When it bites.** Only during operation — and its damage shows at a merge, because the credit lands in a filing.

**Cure.** `scripts/driver_state_store.py`: `pin_carriers(status_path, home)` returns one record naming both shas and the verdict; `Store(..., home=...)` raises `PinCarrierDisagreement` with `pin_carrier_disagreement` in the detail when the stamp names another pin. `scripts/windows_freebuff_watch.py`: the adoption line carries `status_sha`, `home_pin_sha` and `carriers=agree|disagree`. It must not refuse the adoption itself — Step 5 already passed, and refusing there would move a live bind — and it must not change any existing caller of `Store`, which keeps its old meaning without `home`.

**Test.** `tests/test_state_home_cures.py::PinCarriersAreBound::test_the_store_refuses_a_stamp_that_disagrees_with_the_executing_home` and `...::test_the_adoption_record_names_both_pin_carriers`. Both fail today (`TypeError` on the `home` argument; an adoption line with no carriers).

**Owner and surface.** The lane that writes `status.json` (the ctl/driver lane) owns the record; Verification owns the credit claim it protects. Lands here (#1061) and in Verification's queue filing.

---

## F3 — stale registry ids are refused but never cleared

**Code.** `scripts/lane_manifest.py` l.211–216:

```python
    replacement = retired_session(value) or retired_session(thread)
    if replacement:
        return False, (f"registry-fallback: the recorded session {value[:8]} is retired "
                       f"(replaced by {replacement[:8]})")
```

No function in the tree rewrites the text it refuses on; `driver_runtime_home.copy_registry` copies prompt bytes verbatim.

**What goes wrong.** A lane whose registry prompt still names a retired session refuses forever under the same name as a rotation hold, and the operator learns which one it is only by opening the file. A person notices a lane that cannot stand up again after a rebind that was recorded correctly everywhere else.

**When it bites.** At stand-up, every time; and it masks a real rotation hold, which is the dangerous part.

**Cure.** `scripts/lane_manifest.py`: `retired_ids_in(text)` names the ids a string carries, and `clear_retired_ids(directory)` rewrites each retired id to its replacement in `*.md`, writes only files that changed, creates nothing, and returns `[(name, count)]`. It must not run against the live registry from this lane, and it must not touch a prompt's text beyond the ids it names.

**Test.** `tests/test_state_home_cures.py::RetiredRegistryIdsAreCleared::test_the_registry_clearer_rewrites_a_retired_id_to_its_replacement`. Fails today with `AttributeError`.

**Owner and surface.** Workspace Audit owns the registry text as operator state; the lane that writes the ledger prompts runs the clearer. Lands here (#1061); the clearing act on the live registry is the operator's, not this lane's.

---

## F4 — the `mirror: pending` queue is an unowned residual (DISPOSITION)

**Code.** `scripts/driver_state_store.py` l.362 (the hold) and l.436 (the receipt):

```python
            "mirror": "pending",
```

l.439–445 and l.447–455 can drain it; the only reader is the CLI at l.546.

**What goes wrong.** A record at `mirror: pending` exists only in the local store; if the filer dies the state is real and unfiled, and nothing names the debt. A person notices a hold that the tracker never saw.

**When it bites.** During operation; it is discovered at a stand-up when someone reads the store and GitHub disagrees.

**Why a disposition, not a cure.** Draining the queue means deciding *which* surface a record files to and *who* files it — a bind decision. A cure written here would invent an owner, which is the defect.

**Owner and surface.** Verification owns the filing obligation. The decision lands here (#1061) and in the tracker register (#295) as a named residual.

---

## F5 — a composer receipt at `uncertain` has no owner (DISPOSITION)

**Code.** `scripts/composer_write_receipt.py` l.53:

```python
        return self.record("uncertain")
```

`owns()` (l.55–73) accepts only `observed`, and `start()` (l.37–47) refuses only on `submit-attempted`, so the next intent silently overwrites the uncertainty.

**What goes wrong.** A partial write leaves text the next lane must classify by belief — the §2 root cause, re-created by the cure's own edge state. A person notices a lane that sends on a guess about what is already in the composer.

**When it bites.** During operation; the damage surfaces at the next merge of that lane's work.

**Why a disposition, not a cure.** Making `uncertain` terminal, or gating `start()` on it, changes a live send bind. That is the operator's call, not a lane's.

**Owner and surface.** The lane that writes the composer receipt (`windows_freebuff_dispatch.py` l.5886–5920) owns the state; Verification owns the disposition. Lands here (#1061).

---

## F6 — `control.json` and `pin-refresh.log` are state homes the RCA's §3 omitted

**Code.** `scripts/windows_freebuff_watch.py` l.196:

```python
DEFAULT_CONTROL_PATH = Path.home() / ".harness" / "driver-watch" / "control.json"
```

and the pin-refresh record, written from five copies of one expression (l.1162, 1224, 1242, 1310, 1322):

```python
        log = runtime_root().parent.parent / "pin-refresh.log"
```

**What goes wrong.** The RCA's inventory names the C1 store and the filings; `control.json` decides which checkout's HEAD becomes the pin and `pin-refresh.log` is the only record of a refused or moved pin, so two of the six homes that can disagree are outside the list that was audited.

**When it bites.** At stand-up: the inventory is the map a stand-up ruling reads.

**Cure.** `scripts/windows_freebuff_watch.py`: `STATE_HOMES` names all six with a resolver each, and `pin_refresh_log()` is the one copy of the path. It must not move any file: the expression is unchanged, only consolidated.

**Test.** `tests/test_state_home_cures.py::StateHomesAreListed::test_the_state_home_list_names_control_status_and_the_pin_log`. Fails today (`AttributeError`).

**Owner and surface.** Workspace Audit owns the inventory. Lands here (#1061).

---

## THE BRANCH AND THE NUMBERS

Branch `cure/state-home-2026-12-10`, cut off `3b310134`, head `e363b467b3189b25d979426baefbaa0c5af3dff2`. Pushed. No rebase, no amend, no force-push, nothing to `main`.

Two commits: `40e2a15d` (the four cures and the six named tests) and `e363b467` (a refresh records the source that anchored it, so the fix does not carry F1 forward).

**Method.** Before: the pin tree extracted with `git archive 3b310134` into a temp directory and run there, so no edit of mine is in it. After: the branch head in the working clone. Same interpreter, same machine, same isolation (`tests/__init__.py` pins the store, the SHA and the config dir for every run).

| Run | passed | skipped | failed | subtests | time | exit |
|---|---|---|---|---|---|---|
| before, pin `3b310134` | 9686 | 100 | 1 | 1582 | 643.48s | 1 |
| after, `e363b467` | 9695 | 98 | 0 | 1582 | 607.65s | 0 |

**The named tests.** The six tests above were copied into the pin tree and run there: `6 failed`. On the branch: `413 passed` in the focused set that carries them (`tests/test_state_home_cures.py` plus the five modules the cures touch). That is the fail-today, pass-after evidence, per test.

**The one before-failure is this defect.** `tests/test_laptop_driver_ctl.py::ShimAdoptionTests::test_the_tick_counts_a_shim_failure_and_writes_its_evidence` failed `exit 7 != 3`. Exit 7 is `verifier-unavailable` (`harness/laptop_driver_ctl.py` l.1233–1257), the F1 refusal: the pinned home could not anchor its expectation, so the tick never reached the shim path the test is about. It fails 2 of 2 at the pin and passes 2 of 2 on the branch. The cure did not change that test; it unblocked the path the test was written for. Two previously skipped tests also ran (100 -> 98); I did not isolate which, so I claim nothing from it.

**Not checked.** CI on this branch (not pushed through a rail read), and the live host: no install, no driver launch, no bind or registry edit. No gate receipt was taken this turn - no model lane was touched and nothing was installed - so this filing carries no gate disposition.

## OWNER LIST

| Finding | Owner seat | Surface |
|---|---|---|
| F1 anchor path | pin writer (`scripts/driver_runtime_home.py`); gate seat for the refusal | #1061, gate stand-up record |
| F2 carriers | lane that writes `status.json`; Verification for the credit claim | #1061, Verification queue |
| F3 stale registry id | Workspace Audit (registry text); ledger lane runs the act | #1061, ledger PR |
| F4 mirror queue | Verification | #1061, #295 register |
| F5 composer uncertain | dispatch lane (writes it); Verification (disposition) | #1061 |
| F6 missing homes | Workspace Audit | #1061 |

## STATE ON THE FACE

Built, with tests, on `cure/state-home-2026-12-10`:

- **F1 cured.** Anchor falls back to a checkout that carries the pinned commit; the refusal now means "no source has this commit".
- **F2 cured at the record.** `pin_carriers()` and `Store(home=...)` bind the two carriers; a disagreement is named. The adoption itself is unchanged.
- **F3 cured as an act.** `clear_retired_ids()` clears the text; it has not been run on the live registry.
- **F6 cured as an inventory.** `STATE_HOMES` names all six homes; `pin_refresh_log()` is one copy of the path.

Left as dispositions:

- **F4 (`mirror: pending`)** — draining it means choosing the filing surface and the owner, which is the defect itself.
- **F5 (composer `uncertain`)** — making it terminal, or gating `start()` on it, changes a live send bind.

None of this is a readiness or arming claim. Nothing was installed, armed, launched, or changed on the live host or on any registry, and `main` was not touched.

