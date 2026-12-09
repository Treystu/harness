# Claude Code removal - Adam - final evidence bundle

| | |
|---|---|
| Request | FB-REQ 21, A6 of the commission I was given (the #1064 body numbers the claude.exe receipts **A8**) |
| Surfaces | Treystu/harness#1064 (filing), #1060 (claude removal + disarm commissions), #1056 (oversight seat) |
| Host | Adam, Windows 11, user SCM |
| Authorisation | Lucas, 2026-12-08 12:34 HST: 'claude code remove asap, full authorization' |
| Capture window | 2026-12-08 12:35 HST to end of the 10-minute read-back |
| Bundle | `C:\Users\SCM\evidence\claude-removal-2026-12-08` |
| Manifest (pre-deletion, frozen) | MANIFEST.md, sha256 86CD797364CCB4D161477CEDB70EB79F4914DFD3C55EDB296F2A92EC7E34D31A |

## Copies of claude.exe found and removed (7 files, 1,843,898,976 bytes)

| # | Path | Bytes | SHA256 | On PATH | Read-back |
|---|---|---|---|---|---|
| 1 | C:\Users\SCM\.local\bin\claude.exe | 270,863,520 | 56810A111C01DCD218B42727C23FD8763BE42320038B1ADCAC93CF599FAC2DE2 | yes | gone, Test-Path False, 'File Not Found' |
| 2 | ...\Claude-Data\claude_pzs8sxrjxfjjc\claude-code\2.1.299\f0584be0fbaf\claude.exe | 269,231,264 | 295B49EC092F31A7DE9C6FF286D9D8F120A4F029B9AD9A5AC0B12C35CBF4DF2B | no | gone, 'File Not Found' |
| 3 | ...\Claude-Data\claude_pzs8sxrjxfjjc\claude-code\2.1.304\aed62990b91e\claude.exe | 293,227,168 | 019E5174D5D954585EDB1A946FE280E44A973050B4897034ADF0E16306F85FDD | no | gone, 'File Not Found' |
| 4 | C:\Users\SCM\.config\freebuff-desktop\runtimes\claude\2.1.280\win32-x64\claude.exe | 237,100,192 | 0E4195524B73EB77EFBDF3E2B36DE5322A29F0CA575DFD2D9B4F946B1D425469 | no | gone, 'system cannot find the path' |
| 5 | C:\Users\SCM\.local\share\claude\versions\2.1.289 | 249,522,848 | BCC6D9117AEC30AD9414490302A25414359C871F5647E32E49B055C92BF84E0B | no | gone |
| 6 | C:\Users\SCM\.local\share\claude\versions\2.1.290 | 253,090,464 | 467D3DFF9D6BBB26AB765284490A200DD713EE5778C55662007240E7E86386B2 | no | gone |
| 7 | C:\Users\SCM\.local\share\claude\versions\2.1.300 | 270,863,520 | 56810A111C01DCD218B42727C23FD8763BE42320038B1ADCAC93CF599FAC2DE2 | no | gone |

Copies 5-7 are extensionless files in Claude Code's native version store. An inventory filtered on 'claude*' and '*.exe' misses them; the #1064 A8 receipt named the store, and it was checked again on that pointer.

## Directories removed because they held nothing else

- `.config\freebuff-desktop\runtimes\claude` and all of its version subdirectories
- `.local\share\claude\versions`, then `.local\share\claude`
- Kept, because they hold sidecar files and not only the binary: `Claude-Data\...\claude-code\2.1.299\f0584be0fbaf` and `...\2.1.304\aed62990b91e` each still hold `.payload` and `.verified`; `.local\bin` still holds 14 other tools.

## The spawner, named

**Freebuff Desktop's Claude Code provider.** The orchestrator process (`bun.exe ... orchestrator-loader.mjs`, child of `Freebuff.exe`) resolves a claude executable and launches it through the Claude Agent SDK's `spawnClaudeCodeProcess` with `pathToClaudeCodeExecutable` set. Resolution order: `FREEBUFF_CLAUDE_PATH`, then the Freebuff-managed runtime (`.config\freebuff-desktop\runtimes\claude\2.1.300\win32-x64\claude.exe`, absent), then PATH and `~/.local/bin` filtered to version 2.1.300. The provider gate is `status.claudeCode`, credentials from `POST /claude-code/access`. This is a product setting in the Freebuff Desktop app, not a file I can edit on Lucas's behalf.

## What was NOT deleted, and why

- `~/.claude` (4,059 files, 759,684,169 B), `~/.claude.json`, `.credentials.json`, `Claude-Data`, `claude-cli-nodejs`: configuration and history, not program copies. The deletion list in the commission did not include them. Already preserved to the evidence lane by the 2026-12-04 audit.
- The credential is dead: `expiresAt: 0`, `accessToken` and `refreshToken` are zero-length strings. Nothing live to revoke.
- `.local\bin` stays on PATH: it holds gh, jq, python3, entire, agy and other tools. Removing the entry would break them. Only claude.exe was removed from it.

## Files in this bundle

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
| 12_version_store.json | 1465 | 81E7013505582ADA9CACFF64DE5108E1CE36CB09CA59B916309D2B0D65082CBB |
| build_bundle.ps1 | 5702 | 0402F25930E00A299558A4E706AFC16B221DAAE6380FCF0A667AD8C9684C4AFA |
| build_bundle2.ps1 | 4023 | 22BD664BD7E17BBE1515C7AC92EDAE37966D067D1297B83859E1AC5C275B75E7 |
| check_state.ps1 | 1096 | 2EF998844E09C4E2DDB433E1C1E62575113F711B33D5C0E64921C489CEA8C26F |
| collect.ps1 | 6984 | 9EA2D0E8E5A421355DD8724E1AB3C9283F8545F30AEF5D7C13325DF9ECDE9827 |
| count_execs.py | 1468 | 1546AEDDC518C0A1368E45AA180D3DF18430C193B10093D03C0CCA3DE9B3AF5C |
| delete_claude.ps1 | 3858 | D784467BACEFB8AB78E8E7634C7309A3186428535901A5DA097AB05FBAFC8B2A |
| delete_version_store.ps1 | 3007 | 1DA18EB218F97D274B06202A5D525C3C1DECBEF15D6DEF5ED42A8389AFDC484B |
| make_manifest.ps1 | 3499 | 2E68DDC1B146B1D42F8B021091F088B87CEF975049C8B68B7FE735076AC56C14 |
| make_manifest2.ps1 | 5245 | E46E9FAD9D121185CB3AC4DCDBF158CDD881A44C2F317121FF831101062582D9 |
| MANIFEST.md | 4181 | 86CD797364CCB4D161477CEDB70EB79F4914DFD3C55EDB296F2A92EC7E34D31A |
| MANIFEST.sha256.txt | 69 | 8C8CAE994F643954B0ABD6925E7C797F567AA22638DA2421505F7AAE74577076 |
| readback.ps1 | 6723 | 8297438CB532A81DEDE4CBDA3B3705FD6140821975986BFD00F9243746A1F25B |
| readback\10_delete_log.txt | 4620 | 384D0646FDC0E11F081AB9DF8A2ADEAD7C5CC3EE1F40DF6329D66AF82A89E873 |
| readback\11_readback_t0.txt | 2647 | 7B78AE11AF2084D4EC4661CCC81952D1B589FDBCC42AF6625BA2CFD08B6A01F0 |
| readback\11_readback_t0b.txt | 3414 | 4F1C0B993A284908FCC941D24D7A26BA5E07CDB8A76C1E96BD8A128FC49F7D04 |
| readback\11_readback_t10.txt | 6039 | EBD680B9CFC9873CCD0F24EBE7432CDBE12B5D27EF6FA771BF98A174844F4D1C |
| readback\12_version_store_amend.txt | 4114 | 40B1B0F9CAA9EF23133CA1BD296AC68D643C3720BF5A85F667C0BE72D793D798 |
| readback\13_respawn_window.txt | 1112 | BC04D8BE0490B2E1D2CF83B795AE9BF32DB60581193344DE185925B60B65B560 |
