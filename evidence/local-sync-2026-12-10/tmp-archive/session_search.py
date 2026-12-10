"""Widen the session search: every store the app actually keeps, not one path.

The first census read only ``Local Storage/leveldb`` and
``IndexedDB/https_freebuff.com_0.indexeddb.leveldb`` and found 257 UUIDs with
neither target among them. That is one lookup path, so this walk reads every
file under the app's own data roots - sqlite/db files, WAL/SHM sidecars,
index/metadata caches, window-state and preference JSON, logs, blobs - and
reports the exact files that carry each id, plus what the roots contain at all.
Read-only: opens for reading, never writes.
"""
import collections
import os
import sys
from pathlib import Path

TARGETS = (b"2ae32937", b"f90f01e9")
ROOTS = (
    Path(os.environ.get("APPDATA", "")) / "Freebuff",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Freebuff",
    Path.home() / ".freebuff",
    Path.home() / ".harness" / "driver-watch",
)
MAX_BYTES = 300 * 1024 * 1024


def main():
    hits = collections.defaultdict(list)
    suffixes = collections.Counter()
    files = 0
    bytes_read = 0
    skipped = []
    for root in ROOTS:
        if not root.is_dir():
            print("missing root:", root)
            continue
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                path = Path(dirpath) / name
                suffixes[path.suffix.lower() or "<none>"] += 1
                try:
                    size = path.stat().st_size
                except OSError:
                    continue
                if size > MAX_BYTES:
                    skipped.append((str(path), size))
                    continue
                files += 1
                try:
                    data = path.read_bytes()
                except OSError as error:
                    skipped.append((str(path), str(error)))
                    continue
                bytes_read += len(data)
                for target in TARGETS:
                    offset = data.find(target)
                    while offset >= 0:
                        hits[target.decode()].append((str(path), offset))
                        offset = data.find(target, offset + 1)
    print(f"files scanned: {files}  bytes: {bytes_read}")
    print("suffixes:", dict(suffixes.most_common(20)))
    for target in TARGETS:
        found = hits.get(target.decode(), [])
        print(f"{target.decode()}: {len(found)} hit(s)")
        for path, offset in found[:10]:
            print(f"   {path} @ {offset}")
    if skipped:
        print("skipped:", len(skipped))
        for item in skipped[:5]:
            print("   ", item)
    return 0


if __name__ == "__main__":
    sys.exit(main())
