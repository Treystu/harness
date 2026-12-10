import collections
import json
import os
import sys

path = sys.argv[1] if len(sys.argv) > 1 else "tmp/pyright.json"
data = json.load(open(path, encoding="utf-8"))
print(data["summary"])
root = os.path.abspath(".")
counts = collections.Counter()
for item in data["generalDiagnostics"]:
    name = os.path.relpath(item["file"], root).replace("\\", "/")
    counts[name] += 1
for name, count in counts.most_common():
    print(f"{count:3} {name}")
