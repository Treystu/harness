# Lost #95 patch reassembly record and SHA256 hashes

All files below were decoded from `Treystu/slow-lane-ledger` issue #95 comments.
Each comment body held fenced base64 text blocks. Concatenate the base64 chunks in numerical order with no whitespace, base64-decode, then gzip-decompress.
Raw byte length and SHA256 were checked before review. All nine matched.

| Patch | Source comments | Base64 chunks | Raw file | Bytes | SHA256 |
|---|---|---|---|---:|---|
| 01-billing-lane | c.8263337091 | 01.b64 | `01-billing-lane.raw` | 32692 | `4d3109be7adb332f4cf4f0610a466031e4f932b9e535d359224f49da1c774179` |
| 02-billing-ambiguity | c.8263337357 + c.8263337555 | 02a.b64 02b.b64 | `02-billing-ambiguity.raw` | 39080 | `1d75c7f24246a5888e81bb4eec377216c98a1e23d2cc4e1259599877df16f169` |
| 03-billing-specialized | c.8263337767 + c.8263337997 | 03a.b64 03b.b64 | `03-billing-specialized.raw` | 64873 | `839c0bfc1c31dcf803760be411da6b26ec293ce88c4e0bafd6d62f5285bd8d04` |
| 04-billing-integration | c.8263338235 | 04.b64 | `04-billing-integration.raw` | 7464 | `9b292bea313769940e0c6b6e1979274cc197c1d7f69c4c09758f296c7bcb311c` |
| 05-event-summary | c.8263338451 | 05.b64 | `05-event-summary.raw` | 14168 | `44ed9b02517d3ff239de21d56ab6b416a276dea1b20acf18a37c92e90b43691e` |
| 06-native-state-marker | c.8263338714 + c.8263338981 | 06a.b64 06b.b64 | `06-native-state-marker.raw` | 48760 | `056fccfcbe023f219db08bd580ee8eb1084914fcaf87610e8a974ce53a6911e1` |
| 07-native-control | c.8263339201 | 07.b64 | `07-native-control.raw` | 21960 | `d9f7a817c0fa8e78d287d0cc6d757e72c9319ab106673bf6e332804f0f13a84c` |
| 08-github-merge-guard | c.8263339416 + c.8263339640 | 08a.b64 08b.b64 | `08-github-merge-guard.raw` | 44619 | `a334db5dd015eddac1a1f608de99328c1ea2abfc22fd498505c8223178724d08` |
| 09-optional-task-scope | c.8263339854 + c.8263340099 | 09a.b64 09b.b64 | `09-optional-task-scope.raw` | 39309 | `4c53618cfc8234fdd31e26ea5e80a53c6114a9a0a963a926702221ce9b7caa8c` |

## Reassembly commands

Run from `audits/self/lost_patches/`:

```bash
# single chunk
base64 -d <(cat 01.b64) | gzip -dc > 01-billing-lane.raw
base64 -d <(cat 04.b64) | gzip -dc > 04-billing-integration.raw
base64 -d <(cat 05.b64) | gzip -dc > 05-event-summary.raw
base64 -d <(cat 07.b64) | gzip -dc > 07-native-control.raw
# two chunks, in comment order
base64 -d <(cat 02a.b64 02b.b64) | gzip -dc > 02-billing-ambiguity.raw
base64 -d <(cat 03a.b64 03b.b64) | gzip -dc > 03-billing-specialized.raw
base64 -d <(cat 06a.b64 06b.b64) | gzip -dc > 06-native-state-marker.raw
base64 -d <(cat 08a.b64 08b.b64) | gzip -dc > 08-github-merge-guard.raw
base64 -d <(cat 09a.b64 09b.b64) | gzip -dc > 09-optional-task-scope.raw
wc -c *.raw
sha256sum *.raw
```

Canonical index comment: c.8263345295.
