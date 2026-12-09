# MANIFEST - Claude artifacts removed 2026-12-08 (HST)

Host: ADAM  User: SCM  Written: 2026-12-08T16:39:43.2215105-10:00
Frozen BEFORE deletion. Every sha256 below was computed from the live file.

## user-claude-dir

- Path: `C:\Users\SCM\.claude`
- Kind at census: DIR
- Created: 2026-07-01T10:09:45.1960696-10:00
- Modified: 2026-11-07T17:40:35.7857065-10:00
- Files: 4059
- Total bytes: 759684169
- Aggregate sha256 of the per-file record list: `0c2664bfef81ecf1b7d371a827e279b3f0bbfa48f5f51cd8407104b48355d0e9`
- Per-file manifest: `manifests/user-claude-dir.json`
- Restore vector: Claude Code CLI recreates it on first run (settings, history, credentials). No installer present; recreatable only by re-running an installer or reverting this deletion.

## user-claude-json

- Path: `C:\Users\SCM\.claude.json`
- Kind at census: FILE
- Created: 2026-10-22T06:58:14.7008479-10:00
- Modified: 2026-10-22T06:58:14.7028610-10:00
- Files: 1
- Total bytes: 90209
- Aggregate sha256 of the per-file record list: `93bb28d55d7091c60b5be16a61229705406aab5e2a76b35b8703cf4518d8d4e3`
- Per-file manifest: `manifests/user-claude-json.json`
- Restore vector: Claude Code CLI writes it on first run.

## claude-data

- Path: `C:\Users\SCM\AppData\Local\Claude-Data`
- Kind at census: DIR
- Created: 2026-08-18T14:26:11.8925688-10:00
- Modified: 2026-10-20T18:00:16.6505225-10:00
- Files: 1827
- Total bytes: 227334714
- Aggregate sha256 of the per-file record list: `aaa87ab427d67afa03d476b26bdaf7c54988e415d1c2e932aaaccbc63ba23dc2`
- Per-file manifest: `manifests/claude-data.json`
- Restore vector: Written by Claude Code / Claude desktop runtime; recreated on next run of any Claude binary.

## claude-desktop-logs

- Path: `C:\Users\SCM\AppData\Local\Claude`
- Kind at census: DIR
- Created: 2026-08-21T21:22:36.2795212-10:00
- Modified: 2026-08-21T21:22:36.2795212-10:00
- Files: 14
- Total bytes: 45984560
- Aggregate sha256 of the per-file record list: `6079273d766d58430040248618005b1ac999b9dc0a31697db83c1f72c6b75ff4`
- Per-file manifest: `manifests/claude-desktop-logs.json`
- Restore vector: Claude desktop app log folder; recreated when the Claude desktop app starts.

## claude-3p

- Path: `C:\Users\SCM\AppData\Local\Claude-3p`
- Kind at census: DIR
- Created: 2026-07-01T10:08:19.4861281-10:00
- Modified: 2026-07-01T10:08:19.4861281-10:00
- Files: 0
- Total bytes: 0
- Aggregate sha256 of the per-file record list: `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`
- Per-file manifest: `manifests/claude-3p.json`
- Restore vector: Empty shell of a Claude third-party profile; recreated when a Claude client starts.

## claude-cli-nodejs

- Path: `C:\Users\SCM\AppData\Local\claude-cli-nodejs`
- Kind at census: DIR
- Created: 2026-07-05T12:26:39.2630716-10:00
- Modified: 2026-07-05T12:26:39.2630716-10:00
- Files: 226
- Total bytes: 430941
- Aggregate sha256 of the per-file record list: `7cdfd2523a471d9fd04d918cec30f52a7ab7f1cc865833175547a770010e7816`
- Per-file manifest: `manifests/claude-cli-nodejs.json`
- Restore vector: Node CLI cache for claude, recreated by the npm claude launcher on next run.

## Totals

- Targets: 6
- Files total: 6127
- Bytes total: 1033524593

No credential value is recorded here. Only path, size, timestamps and sha256.
