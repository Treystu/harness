# Install and package verification — 0.6.0 at 366064b9

- Head built: `366064b9d1cdc840ff3ee40f2c8a17ee2f8eb174`
- Build source: clean `git archive HEAD` in a temporary directory; repository path was not on `sys.path`.
- No product code changed.

## Artifacts

| Kind | File | Size (bytes) | SHA256 |
| --- | --- | ---: | --- |
| wheel | `sovereign_harness-0.6.0-py3-none-any.whl` | 1,848,297 | `b53a4e81c2a0ec754745d9c073af96e1adb79a17c477e939aef2642c7e0d3419` |
| sdist | `sovereign_harness-0.6.0.tar.gz` | 3,700,773 | `9351fe4e12d10e9b5945049dd9bdc676db6e24a0f311aa3fca38e75acf9cbb19` |

`twine check --strict` passed on both artifacts.

## Wheel comparison with the earlier 40deb74d wheel

Earlier wheel: `c90430ae8ee385bd7313e428f544491189171d963c2ceff0328d8b821cc49043`, 1,848,297 bytes.

The wheels do **not** match raw byte for byte. No packaged file differs in content:

- Added members: none.
- Removed members: none.
- Members with changed payload bytes: none.
- ZIP entry timestamp changed on all 286 existing members (`2026-12-31 22:56:58` to `2026-12-31 23:38:16`); compression type, attributes, system and flags are unchanged.

The exact 286 member names are listed in `install-verification.json` under `wheel_comparison_with_40deb74d.zip_timestamp_changed_members`. Every one of them is an existing member with identical bytes.

## Install proof (clean Python 3.11.18 venv)

- Install: `pip install --no-deps --no-index dist/sovereign_harness-0.6.0-py3-none-any.whl` -> `Successfully installed sovereign-harness-0.6.0`.
- Import: `harness` came from `<temp>/venv-wheel/lib/python3.11/site-packages/harness/__init__.py`; version `0.6.0`.
- `pip check`: `No broken requirements found.` (exit 0).
- `pip show sovereign-harness`: `Name: sovereign-harness`, `Version: 0.6.0`.
- Console entry point: `harness --version` -> `harness 0.6.0` (exit 0).
- Documented CLI command: `harness ledger verify` with `HARNESS_CONFIG_DIR`, `HARNESS_LEDGER` and `HOME` pointed at temporary directories -> `"verified": true`, `"chain": {"ok": true, ...}`, exit 0; no network write. No state files were created outside the temporary area.

## Installed test suite

Not feasible from the installed wheel. The wheel contains zero `tests/` entries. Running `python -I -m unittest discover -s tests -t .` from the temporary directory exits 1 with `ImportError: Start directory is not importable: 'tests'`. The suite needs the source tree; the sdist carries 450 `tests/` entries but no `audits/` or `scripts/` assets (0 each).

## Skip inventory

Clean source full-suite run: `Ran 10715 tests in 488.081s`, `OK (skipped=113)`.

- Windows platform blockers: 71
- Missing dependency or fixture: 40 (33 `train-time deps (numpy+onnx+onnxruntime) required`; 7 `optional deps/audit corpus fixture absent (environment)`)
- Live network or API-key gates: 2

Every skipped test id and its reason is in `skip-inventory.md` and `skip-inventory.json`.
