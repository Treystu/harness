# Claude Code removal evidence bundle - Adam

- Bundle: `C:\Users\SCM\evidence\claude-removal-2026-12-08`
- Request: FB-REQ 21 item A6, Treystu/harness#1064
- Host: ADAM (Windows 11), user SCM
- Authorisation: Lucas, 2026-12-08 12:34 HST
- Evidence captured: 2026-12-08 12:35 - 12:50 HST
- Manifest written: 2026-12-08T12:48:49.6816694-10:00

## What is in this bundle

| File | What it holds |
|---|---|
| 00_collect.log | Full collection log (UTF-16), all sections |
| 00_collect.utf8.log | Same log in UTF-8 |
| 01_exec_counts.txt | Distinct claude.exe executions from the live watcher log |
| 02_PATH_export.txt | Machine and user PATH, entry by entry, plus the raw registry value |
| 03_autostart_dump.txt | Run keys, RunOnce, Startup folders, 230 scheduled tasks, services, shell profiles |
| 04_artifact_table.json | Every claude.exe copy: path, size, sha256, timestamps, on PATH, sibling files |
| 05_spawner_excerpt.txt | Resolver and spawn code from the Freebuff Desktop orchestrator |
| 06_runtime_state.txt | Freebuff state path, managed runtime check, claude.exe under AppData |
| 07_config_metadata.txt | Config and credential files: path, size, timestamps only. No secret values |
| 08_CLAUDE-AUDIT-2026-12-04.md | Prior audit, source of the earlier figures |
| 09_spawn_records_sample.jsonl | Three live spawn records with the full parent chain |
| collect.ps1, count_execs.py, build_bundle.ps1, build_bundle2.ps1, check_state.ps1, make_manifest.ps1 | The scripts that made this bundle, so it can be reproduced |

## Headline findings, verified on this machine

1. Four copies of claude.exe were found, not three. Total 1,070,422,144 bytes, not 1,044,340,352.
2. The spawner is the Freebuff Desktop Claude Code provider. The orchestrator (bun.exe, child of Freebuff.exe) resolves claude.exe and spawns it through the Claude Agent SDK. Probe `claude.exe auth status --json` ran on a 30-90 s cadence. The last one before removal was 2026-12-08T12:43:57 HST.
3. No Run key, Startup item, scheduled task or service references claude. There was no autostart surface to remove.
4. The single PATH entry is `C:\Users\SCM\.local\bin`, a directory that holds 14 other tools. Removing the entry would break them, so the entry stays and only claude.exe was removed from it.
5. The credential is dead: `expiresAt: 0`, accessToken and refreshToken are empty strings. Nothing live to revoke.

## File hashes

| File | Bytes | SHA256 |
|---|---|---|
| 00_collect.log | 2840058 | 96BE8A2A80246C4E6335246F73913C91495542AC4EEF2F7C98DF29747D075E2A |
| 00_collect.utf8.log | 1420031 | 5020D47958CE63BEF0093B086F19F96813F2E98FF6B056D8FE77D3F6B22DA453 |
| 01_exec_counts.txt | 770 | D5F2F961B4F8D092811CF4D52EA49E28D3BA5778F3B627148FCB90861CA57CCB |
| 02_PATH_export.txt | 3423 | 70C2488A10154D42629A2B5DB091D99C0C6CF9F6251D9C0F75E621386405CAD4 |
| 03_autostart_dump.txt | 3100 | 532AF91BB8EC443AF059A1A24C4C34E1614CC8205F6833362D3BA8F7A4DC6452 |
| 04_artifact_table.json | 2673 | 57B30584D3FBE4AB3963CF1499DAF4B5D75FDDA4BFF095F280043B900C23552E |
| 05_spawner_excerpt.txt | 3179 | 71364A075099286EDEBE1CDA51FA3ED1025B8AF54F8F18B593C5A7B9630518F4 |
| 06_runtime_state.txt | 648 | CD4BE19805583125EB32FBE5503F1492FD993E2435187102D4E3A39DDF62D963 |
| 07_config_metadata.txt | 3200 | 70D63075CCA11B9DF14083725AC872BDDB7DD5D20EC6D6B013C1B5A1B6B9F1D6 |
| 08_CLAUDE-AUDIT-2026-12-04.md | 10212 | 23BF13A627B9F276354D2FB51488103264EA0808D916B0B2B114DA7800B04E5B |
| 09_spawn_records_sample.jsonl | 3338 | 77A342AD31BABCD1D0DF6DE326072A64BB44317AB96BE77F9B7E6558C38A27A8 |
| build_bundle.ps1 | 5702 | 0402F25930E00A299558A4E706AFC16B221DAAE6380FCF0A667AD8C9684C4AFA |
| build_bundle2.ps1 | 4023 | 22BD664BD7E17BBE1515C7AC92EDAE37966D067D1297B83859E1AC5C275B75E7 |
| check_state.ps1 | 1096 | 2EF998844E09C4E2DDB433E1C1E62575113F711B33D5C0E64921C489CEA8C26F |
| collect.ps1 | 6984 | 9EA2D0E8E5A421355DD8724E1AB3C9283F8545F30AEF5D7C13325DF9ECDE9827 |
| count_execs.py | 1468 | 1546AEDDC518C0A1368E45AA180D3DF18430C193B10093D03C0CCA3DE9B3AF5C |
| make_manifest.ps1 | 3499 | 2E68DDC1B146B1D42F8B021091F088B87CEF975049C8B68B7FE735076AC56C14 |
