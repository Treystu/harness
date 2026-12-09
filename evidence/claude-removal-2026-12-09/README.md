# Claude removal evidence — Adam (SCM), 2026-12-09

Frozen record of the Claude Code removal on Lucas's laptop Adam (Windows 11, user SCM).
Commission: "I want claude deleted from the local workstation." Lane: harness #1064.

## Hashes (byte-for-byte, blob-verified on GitHub)

| File | sha256 | Bytes |
|---|---|---|
| MANIFEST.md | C2F32559AFC1FDE70B355585FD02466AB15329EB78EBA371E730B748F5F97BA2 | 3,368 |
| MANIFEST-part2.md | EB0818C793FED5BA89F2665B84FC74AFA61FFAED9F4E9F089B32B910B30C46A0 | 1,016 |

Copies of these two hashes also sit in `MANIFEST.sha256.txt`.

## Totals

- MANIFEST.md: 6 targets, 6,127 files, 1,033,524,593 B frozen before deletion.
- MANIFEST-part2.md: 3 stray `.claude.json` copies.
- Deleted this pass: 9 paths, 6,130 files, **1,033,705,420 B**.
- First pass (2026-12-08): 7 `claude.exe` copies, 1,843,898,976 B.
- Combined: **2,877,604,396 B**.

## What the manifests hold

Each removed path has a JSON manifest in `manifests/` with path, size, sha256, timestamps and a restore vector.
`delete_log.txt` and `delete_log_longpath.txt` hold the per-path DELETED/FAILED lines and the robocopy purges used where the 260-character limit blocked `Remove-Item`.

## Proof after deletion

- `drive_scan.txt`: whole-drive pre-scan, 432 `claude*` files, 0 `.exe`.
- `drive_scan_after.txt`: whole-drive post-scan, 423 `claude*` files, 0 `.exe`.
- `readback_t0.txt` (16:44) and `readback_t5.txt` (16:47): `where claude` and `where claude.exe` exit 1; `claude --version` exit 1; no Claude process, service, scheduled task, Run key or startup shortcut.

## Scripts

`census.ps1`, `make_manifest.ps1`, `make_manifest2.ps1`, `delete.ps1`, `purge_long.ps1`, `readback.ps1` (takes `-Tag`), `scan.ps1`, `scan2.ps1`. All rerunnable.

## What was left, and why

- `claude-preservation/` in `Temp\dUV-check` and `Desktop\DUV-clone`: committed content of the DUV audit repo (head df0e901), not a Claude installation.
- `C:\Users\SCM\Claude`: empty folders only.
- Freebuff and third-party code that mentions Claude: not a Claude install.

## The switch that keeps it gone

Use only the **Freebuff** agent. Never select **Claude Code** in the Freebuff agent picker, and never press its **Install** or **Connect**.
The runtime installed by that path is `runtimes\claude\2.1.300\win32-x64\claude.exe` (92,145,199 B compressed, 257,010,848 B expanded).
