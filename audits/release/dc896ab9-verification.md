# Verification and cure at dc896ab9 — PR #1245

Tested head: `dc896ab95364361aff8641998099edeb806c4b66` (parent `366064b9`). Base `main`: `3f24019ae0b339fc4027812d1ba4ea5f8fe95b57`.

The evidence commit changes config, lock and evidence only, not product code: it adds the `tomli` Python < 3.11 marker to the `dev` extra (`pyproject.toml`, `uv.lock`), adds a `.circleci/config.yml` install step for the stale user-site `tomli`, refreshes `audits/self/round2_scores.json`, and adds the verification and skip-inventory evidence files. It does not commit the audit-run fixture; see the fixture section.

## Required checks on `dc896ab9`

13 required contexts; 12 success and 1 failure. The audit job succeeded; the failing required check was the Python 3.9 hermetic suite.

| Required check | State | Conclusion URL |
|---|---|---|
| `ci/circleci: Checkout hygiene` | success | https://app.circleci.com/workflow/5810e1d5-d98a-409d-a062-dc5de9607577/job/da624d4e-1ad3-43fb-9002-98f6ee3d5ee1 |
| `ci/circleci: audit` | success | https://app.circleci.com/workflow/5810e1d5-d98a-409d-a062-dc5de9607577/job/075a3490-eb6b-4177-b440-cd45b455a65c |
| `ci/circleci: hermetic suite (macos-latest, py3.11)` | success | https://app.circleci.com/workflow/5810e1d5-d98a-409d-a062-dc5de9607577/job/1a59161d-a9d6-476e-bdda-1aa2b2e9ecec |
| `ci/circleci: hermetic suite (ubuntu-22.04, py3.9)` | failure | https://app.circleci.com/workflow/5810e1d5-d98a-409d-a062-dc5de9607577/job/17db7f64-eeae-4ddb-b2d1-e0928fd4eaec |
| `ci/circleci: hermetic suite (ubuntu-latest, py3.11)` | success | https://app.circleci.com/workflow/5810e1d5-d98a-409d-a062-dc5de9607577/job/7efd3ffe-1993-45ee-b6ca-f5194d0b48bf |
| `ci/circleci: hermetic suite (ubuntu-latest, py3.13)` | success | https://app.circleci.com/workflow/5810e1d5-d98a-409d-a062-dc5de9607577/job/d8231389-bfea-4435-b62b-89555ef3708e |
| `ci/circleci: hermetic suite (windows-latest, py3.11)` | success | https://app.circleci.com/workflow/5810e1d5-d98a-409d-a062-dc5de9607577/job/58dbe228-d321-4e01-bdd7-83f356c35914 |
| `ci/circleci: installed package (macos-latest)` | success | https://app.circleci.com/workflow/5810e1d5-d98a-409d-a062-dc5de9607577/job/8ed87216-f9d5-491b-a73c-b003dde30cda |
| `ci/circleci: installed package (ubuntu-latest)` | success | https://app.circleci.com/workflow/5810e1d5-d98a-409d-a062-dc5de9607577/job/638af919-63c4-47f1-bbe7-840e710b1dde |
| `ci/circleci: installed package (windows-latest)` | success | https://app.circleci.com/workflow/5810e1d5-d98a-409d-a062-dc5de9607577/job/0729ee2d-b4b3-4459-ad24-ef914679179d |
| `ci/circleci: package` | success | https://app.circleci.com/workflow/5810e1d5-d98a-409d-a062-dc5de9607577/job/d7f8c922-a8eb-4ab3-8d88-e631a457af42 |
| `ci/circleci: driving-hygiene` | success | https://app.circleci.com/workflow/5810e1d5-d98a-409d-a062-dc5de9607577/job/7b46d96e-62b1-42ff-8aee-48bb8048a76c |
| `ci/circleci: proofgate` | success | https://app.circleci.com/workflow/5810e1d5-d98a-409d-a062-dc5de9607577/job/41e4e275-45ac-4199-bf8a-0462f97b59cd |

Non-required checks also ran: `hermetic suite (ubuntu-latest, py3.14)`, `local fit (optional train/export)`, `test`, and `ui-playwright-smoke` all succeeded. GitHub Actions check-runs still fail from the billing lock and are not a required signal.

## Failing check root cause and cure

- Failing check: `ci/circleci: hermetic suite (ubuntu-22.04, py3.9)` — https://app.circleci.com/workflow/5810e1d5-d98a-409d-a062-dc5de9607577/job/17db7f64-eeae-4ddb-b2d1-e0928fd4eaec
- Failing test: `tests.test_packaging.PyPIPackagingTests.test_built_wheel_and_sdist_include_windows_service_wrapper`.
- Error: `ModuleNotFoundError: No module named 'tomli'` at `build/_compat/tomllib.py:12`, from `from tomli import TOMLDecodeError, load, loads`. Suite result: `Ran 10715 tests in 485.124s`, `FAILED (failures=1, skipped=137)`.
- Root cause: the `dev` extra omitted `tomli` for Python < 3.11, and the cimg/python 3.9 image has a stale `tomli` in `~/.local` that pip treats as satisfying the extra while the test interpreter cannot import it. The intermediate run at `96def58c` showed both: install output `Requirement already satisfied: tomli in /home/circleci/.local/lib/python3.9/site-packages (2.3.0)`, then the same `ModuleNotFoundError`. This is our package/CI config, not a CircleCI billing block, missing context, or missing token.
- Cure: add `tomli; python_version < '3.11'` to `[project.optional-dependencies].dev`, sync `uv.lock`, and add a `.circleci/config.yml` `install_tooling` step that installs `tomli` into the interpreter purelib on Python < 3.11 (the image user-site copy is not importable in the hermetic test subprocess).
- Proof: Python 3.9.25 throwaway venv target test: `Ran 1 test in 16.291s`, `OK`, exit 0. `uv lock --check --offline` exit 0. Dependency-surface tests: `Ran 6 tests in 0.277s`, `OK`. Fixture-guard test: `Ran 7 tests in 0.527s`, `OK`.

## Audit reproduction

- CI job: `audit` (#36500) — https://app.circleci.com/workflow/5810e1d5-d98a-409d-a062-dc5de9607577/job/075a3490-eb6b-4177-b440-cd45b455a65c — success; all dimensions 10.00; JEV gate PASS; bar met.
- Local command: `/workspace/chats/ffc7f49eb0ce8b8f265e3dd3/venv/bin/python audits/self/audit.py`
- Config path: `.circleci/config.yml`, job `audit`. Target: changed harness lines vs merge-base `3f24019ae0` plus Playwright UI coverage.
- Environment: `HARNESS_D12_BASE=3f24019ae0b339fc4027812d1ba4ea5f8fe95b57`, `HARNESS_D12_UI_COVERAGE=tests/ui/ui-coverage.json`.
- Exit code: 0. Result: A/R/SM/SD 10.00; D12 pass (933.1s, 1299/1362 = 95.37%, bar 95%); D13 pass; verdict: all evaluated dimensions >= 9.5 (JEV 95%+ true gate met) — bar met.

## Full suite totals — release-proof environment

- Environment: workspace venv, Python 3.12.3. Command: `python -m unittest discover -s tests -t .` (cwd: repo root).
- Result: Ran 10715 tests in 434.888s, `OK (skipped=113)`, exit 0.
- Totals: 10715 run, PLACEHOLDER_PASSED passed, 0 failed, 113 skipped.
- Skip breakdown: 71 Windows platform blockers for the Adam job, 2 live network/API-key gates, 7 missing-fixture environment skips, 33 train-time dependency skips.

## Train-time dependencies and the 33 tests

- Throwaway venv `/tmp/harness-train-venv`, Python 3.11.18, numpy 2.4.6, onnx 1.24.0, onnxruntime 1.32.0.
- Command: `PYTHONPATH=. python -W error::ResourceWarning -m unittest -v $(cat /tmp/train-33-ids.txt)`.
- Result: `Ran 33 tests in 0.302s`, `OK`, exit 0. All 33 now run and pass. None still skip. In the release-proof environment those 33 still skip because the train extras are not installed; remaining expected skips with those extras are 80 (71 Windows + 2 live + 7 fixture).

## Fixture and environment skips

- The 7 missing-fixture skips remain environment skips and are not committed. Restoring `audits/scmessenger/_runs/v4` (19 files) from `13ab5760^` locally made all 7 pass (`Ran 7 tests in 0.050s`, `OK`, exit 0).
- Exact need: an untracked local `audits/scmessenger/_runs/v4` fixture (19 files from `13ab5760^`) on the machine that runs the 7 old sweep tests. `tests.test_local_fit_optional_ci_311.ContractTests.test_the_audit_fixture_the_old_suites_read_is_not_committed` requires `git ls-files audits/scmessenger/_runs` to be empty. The intermediate commit `96def58c` committed the fixture; all required hermetic suites failed that guard, and `audit` was still running. The fixture was removed from the evidence commit.
- Remaining 2 live-network/API-key skips need a live API key and `HARNESS_TEST_ALLOW_NETWORK=1`. The 71 Windows skips stay listed in `audits/release/skip-inventory-dc896ab9.md` for the Adam job.

## Merge rehearsal

See `audits/release/merge-rehearsal.md`: PRs 1207/1206/1203 are already ancestors of `main`; the cure branch merge is clean with 0 conflicts and no untested hunks; the merged tree equals `27b2c840`; pin1 ran 10562 tests with 112 skips; pin2 ran 10715 tests with 113 skips; D12 was 1299/1362 = 95.37%.

## Owner step that opens the release

Only Lucas merges PR #1245, using the evidence head: `gh pr merge 1245 --repo Treystu/harness --merge --match-head-commit "$CURE_HEAD"`. No merge, tag, publish, PyPI credential read, or Adam install was done here.
