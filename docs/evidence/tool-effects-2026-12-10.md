# Tool effect inventory — 2026-12-10

Every action the MCP boundary can reach, classified by **actual effect**, not by
name. Source: `harness/mcp_schemas.py` (33 declared tools) and the dispatch in
`harness/mcp.py` (`McpServer._invoke`).

**The approved 12-tool connector list is unchanged by this document.** A wheel
that lists 33 tools is discovery, not permission. Nothing here adds, removes or
renames a tool.

## Classes

| class | meaning |
| --- | --- |
| `read-only` | No accepted argument set writes a file, the ledger, config or installed state, and starts no process that changes the host. |
| `ledger-changing` | The tool's persistent effect is one or more ledger rows. It does not write project files or host state. |
| `work-changing` | The tool writes project files, work state or work artifacts (edits, reports, cards, mission docs, campaign ledgers), or runs the work lane that does. |
| `host-changing` | The tool executes caller-supplied code, writes operator config, or changes the installed host. |

A tool is placed in the class of its **highest reachable effect**: a preview
default does not make a tool read-only when an accepted argument writes.

## Table

| tool | class | evidence (deciding call) |
| --- | --- | --- |
| `ask` | ledger-changing | `harness/mcp.py:710` runs the metered agent lane; its model rows are appended at `harness/panel.py:151` (`model_result`). No file write on the path. |
| `site_check` | ledger-changing | `harness/mcp.py:726`; same metered lane, rows at `harness/panel.py:118` (judge) / `:151`. |
| `panel_verify` | ledger-changing | `harness/mcp.py:768` `_service_run_verify` with the session ledger; rows at `harness/panel.py:371,399`. |
| `apply_edit` | work-changing | `harness/mcp.py:882` `self.engine.apply_batch(...)` writes the target files. |
| `offer_work` | ledger-changing | `harness/mcp.py:1046` `probe_consent(..., ledger=self.ledger)`; the offer row is appended at `harness/consent.py:217`. |
| `defer_work` | ledger-changing | `harness/mcp.py:1058` `self.ledger.append("defer_midtask", ...)`. |
| `ledger_status` | read-only | `harness/mcp.py:1276-1279`: `ledger.verify()`, `tail()`, `chain_status()` (`harness/ledger.py:661,633,718`) only. Proven: 0 writes, 0 processes. |
| `participation_report` | read-only | `harness/mcp.py:1282-1284`: `ledger.participation_report()` + `trust_policy.trust_status()` read the ledger. Proven: 0 writes, 0 processes. |
| `spend_status` | read-only | `harness/mcp.py:1286-1311`: `governor.key_status()` (`harness/spend.py:254`) + `ledger.cost_report()`. With the key identity already cached there is no network call; uncached it makes one provider GET (`spend.py:211`), a read. Proven: 0 writes. |
| `trust_status` | read-only | `harness/mcp.py:1314-1317`: reads `participation_report()` and computes a score. Proven: 0 writes, 0 processes. |
| `plan_and_execute` | work-changing | `harness/mcp.py:1466` `plan_exec.execute(dag)` dispatches node writes through `engine.apply_batch`. |
| `issue_sort` | ledger-changing | `harness/mcp.py:1081` `jev_policy.evaluate_issue_sort`; one `jev_eval`/`model_result` row per call (`harness/jev_policy.py:866,942`). |
| `source_audit` | work-changing | `harness/mcp.py:1698` `run_source_audit(state_path=...)` writes resume state; `:1708` `write_report(...)` writes the report. |
| `route_query` | ledger-changing | `harness/mcp.py:1117` `jev_policy.evaluate_model_route`; rows at `harness/jev_policy.py:866,942`. |
| `mission_status` | work-changing | `harness/mcp.py:1178-1179` `mr.write_status(pack)` / `mr.write_index(pack)` rewrite `STATUS.md` and `INDEX.md` (`harness/mission_record.py:1022,1173`). |
| `continue_work` | work-changing | `harness/mcp.py:952` `self.engine.apply_batch([None], ... continuation=...)`. |
| `script_run` | host-changing | `harness/mcp.py:1021` `_script.run_script(...)` executes caller-supplied Python in this host. |
| `log_judgment` | ledger-changing | `harness/mcp.py:1155` `analyze_log` → `policy.evaluate_log_item`; rows at `harness/jev_policy.py:866`. |
| `lucas_gate_v2` | read-only | `harness/mcp.py:1185` → `harness/lucas_gate.py:112` `run_typed_track`: validation and arithmetic only; returns `model_called: false`. Proven: 0 writes, 0 processes. |
| `jev_phase` | read-only | `harness/mcp.py:1195-1209` → `harness/jev_completion.py:1581` `dogfood_phase` / `score_all_phases`; `collect_phase_evidence` reads the repo. Proven: 0 writes, 0 processes. |
| `jev_freeze` | host-changing | `harness/mcp.py:1235` `freeze_jev_settings(..., persist=...)`; with `persist=true` it writes the operator config through `update_config` (`harness/config.py:1638`). Preview by default does not. |
| `dogfood` | work-changing | `harness/mcp.py:1533` `_service_run_dogfood(...)` applies edits to the target file. |
| `generate_brief` | read-only | `harness/mcp.py:1548-1569`: `build_brief(goal, files)` reads the named files. Proven: 0 writes, 0 processes. |
| `driver_step` | work-changing | `harness/mcp.py:1602` → `harness/perception_client.py:198` `step(...)` POSTs to the driver, which performs the step. |
| `driver_health` | read-only | `harness/mcp.py:1605` → `harness/perception_client.py:183` GET `/health`. Proven: GET only, 0 writes. |
| `driver_vocabulary` | read-only | `harness/mcp.py:1607` → `harness/perception_client.py:190` GET `/vocabulary`. Proven: GET only, 0 writes. |
| `driver_verify` | read-only | `harness/mcp.py:1609` → `harness/perception_client.py:194` GET `/verify`. It is also in `GATED_TOOLS`, so an unpinned runtime refuses it (`driver_core/runtime_identity.py:58`); the gate itself runs `git rev-parse HEAD`. Proven: GET only, 0 writes. |
| `host_provision_probe` | read-only | `harness/mcp.py:1611` → `harness/provision.py:204` `probe_host`: fixed `--version` argv in a private temp dir it creates and removes (`provision.py:232,236`). Proven: no write outside that temp dir, read-only probes only. |
| `host_provision_plan` | read-only | `harness/mcp.py:1614-1623` `probe_host` + `plan_provision`/`render_plan` (pure). Proven: no write outside the probe temp dir. |
| `repo_cards` | work-changing | `harness/mcp.py:1651` `rc.generate(...)` writes the card files; `check=true` (the default) only compares. |
| `jev_calibration` | read-only | `harness/mcp.py:1711-1715`: `ledger.tail()` + `harness/jev_calibration.py:205` `analyze_judgments` (pure). Proven: 0 writes, 0 processes. |
| `economics_report` | read-only | `harness/mcp.py:1716-1749`: `ledger.entries()`, `cost_report()`, `check_tier_snapshot_freshness()` (reads `packs/tiers.snapshot.json`), pure rotation math. Proven: 0 writes, 0 processes. |
| `flush_run` | work-changing | `harness/mcp.py:1268` `run_campaign_file(...)` runs the campaign and writes its event ledger (`harness/flush_loop.py:1181`). |

## Counts

| class | tools |
| --- | --- |
| read-only | 14 |
| ledger-changing | 8 |
| work-changing | 9 |
| host-changing | 2 |
| **total** | **33** |

## The read-only proof

`tests/test_tool_effects.py` runs each read-only tool through the real
`McpServer._call_tool_impl` with `builtins.open`, `os.replace/remove/unlink/
rename/makedirs/rmdir/mkdir`, `Path.write_text/write_bytes/mkdir/unlink/touch/
rename/replace/rmdir` and `subprocess.run/Popen` recorded. Each tool asserts:
no write, no process other than a named read-only query, and a ledger file
whose bytes are unchanged.

Two allowances, both named and narrow:

* `host_provision_probe` and `host_provision_plan` may create and remove one
  directory directly under the OS temp dir whose name starts with
  `provision-probe-` (`harness/provision.py:232`).
* `driver_verify` may run `git rev-parse HEAD`: that is the identity gate's own
  read, not the tool's effect.

Both probes and `driver_verify` were checked on this host on 2026-12-10: the
probe processes were `choco --version`, `pip --version`, `npm --version` and the
Windows `ver` query; `driver_verify` made no request that was not a GET.

## What this document does not claim

It does not change the approved connector list, does not claim readiness, and
does not say the read-only class is safe to expose to an untrusted caller: a
read can still leak. It says only that the read-only class cannot write.
