import json, collections, sys

path = r"C:\Users\SCM\Documents\GitHub\process-watch-work\spawn-log.jsonl"
execs = {}   # pid -> cmdline
auth = {}
sess = {}
first = None
last = None
bad = 0
for line in open(path, encoding='utf-8', errors='replace'):
    line = line.strip()
    if not line:
        continue
    try:
        r = json.loads(line)
    except Exception:
        bad += 1
        continue
    if r.get('parent_image', '').lower() == 'claude.exe':
        pid = r.get('parent_pid')
        cmd = r.get('parent_cmdline') or ''
        ts = r.get('ts')
        if pid is not None:
            execs[pid] = cmd
            if 'auth status' in cmd:
                auth[pid] = ts
            elif 'stream-json' in cmd:
                sess[pid] = ts
            if first is None or (ts and ts < first):
                first = ts
            if last is None or (ts and ts > last):
                last = ts

print("source:", path)
print("distinct claude.exe executions (distinct pid):", len(execs))
print("of which auth-status probes:", len(auth))
print("of which agent sessions (stream-json):", len(sess))
print("other:", len(execs) - len(auth) - len(sess))
print("first seen:", first)
print("last seen :", last)
print("total rows:", sum(1 for _ in open(path, encoding='utf-8', errors='replace')))
print("unparsed rows:", bad)
print("--- sample distinct cmdlines ---")
for c, n in collections.Counter(execs.values()).most_common(8):
    print(n, "|", c[:120])
