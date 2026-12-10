"""Read-only dump of OpenCode session metadata for Harness audit context."""
import sqlite3
import json
from pathlib import Path

db = Path(r"C:\Users\SCM\.local\share\opencode\opencode.db")
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
cur = con.cursor()
cur.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
tables = [r[0] for r in cur.fetchall()]
print("TABLES:", tables)
for t in tables:
    cur.execute(f"PRAGMA table_info({t})")
    cols = [(r[1], r[2]) for r in cur.fetchall()]
    cur.execute(f"SELECT COUNT(*) FROM {t}")
    n = cur.fetchone()[0]
    print(f"\n== {t} ({n} rows) ==")
    print("cols:", [c[0] for c in cols])

# Prefer session-like tables
for t in tables:
    low = t.lower()
    if "session" in low or "message" in low or "part" in low or "project" in low:
        cur.execute(f"SELECT * FROM {t} LIMIT 3")
        rows = cur.fetchall()
        print(f"\nSAMPLE {t}:")
        for row in rows:
            s = repr(row)
            print(s[:500])

# Try common opencode schemas
for q, label in [
    (
        "SELECT id, title, directory, time_created, time_updated FROM session ORDER BY time_updated DESC LIMIT 20",
        "sessions",
    ),
    (
        "SELECT id, project_id, title, directory FROM session LIMIT 20",
        "sessions-alt",
    ),
]:
    try:
        cur.execute(q)
        print(f"\nQUERY {label}:")
        for r in cur.fetchall():
            print(r)
    except Exception as e:
        print(f"query failed {label}: {e}")

con.close()
