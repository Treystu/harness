"""Extract recent OpenCode Harness sessions and SCMessenger v0.4.0 sessions."""
import json
import sqlite3
from pathlib import Path

db = Path(r"C:\Users\SCM\.local\share\opencode\opencode.db")
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
cur = con.cursor()

# Harness project id from earlier: look up by directory
cur.execute(
    "SELECT id, worktree, name FROM project"
)
projects = cur.fetchall()
print("PROJECTS:")
for p in projects:
    print(p)

harness_dirs = [
    "C:/Users/SCM/Documents/GitHub/Harness",
    "C:\\Users\\SCM\\Documents\\GitHub\\Harness",
]
cur.execute(
    """
    SELECT id, title, directory, time_created, time_updated, cost, agent, model
    FROM session
    WHERE directory LIKE '%Harness%'
    ORDER BY time_updated DESC
    LIMIT 25
    """
)
sessions = cur.fetchall()
print("\nHARNESS SESSIONS:")
for s in sessions:
    print(
        {
            "id": s[0],
            "title": s[1],
            "dir": s[2],
            "updated": s[4],
            "cost": s[5],
            "agent": s[6],
            "model": s[7],
        }
    )

# Focus on the main audit session
focus_ids = [s[0] for s in sessions[:6]]
# Also grab SCMessenger recent
cur.execute(
    """
    SELECT id, title, directory, time_updated, cost
    FROM session
    WHERE directory LIKE '%SCMessenger%'
    ORDER BY time_updated DESC
    LIMIT 15
    """
)
scm_sessions = cur.fetchall()
print("\nSCMESSENGER SESSIONS:")
for s in scm_sessions:
    print({"id": s[0], "title": s[1], "updated": s[3], "cost": s[4]})

# Dump todos for Harness sessions
for sid in [s[0] for s in sessions[:5]]:
    cur.execute(
        "SELECT content, status, priority FROM todo WHERE session_id=? ORDER BY position LIMIT 20",
        (sid,),
    )
    todos = cur.fetchall()
    if todos:
        print(f"\nTODOS {sid}:")
        for t in todos:
            print(" -", t)

# Dump user/assistant text snippets for the top audit session
top = sessions[0][0] if sessions else None
if top:
    print(f"\n=== MESSAGES in {top} ===")
    cur.execute(
        """
        SELECT m.id, m.time_created, m.data
        FROM message m
        WHERE m.session_id=?
        ORDER BY m.time_created
        LIMIT 40
        """,
        (top,),
    )
    for mid, ts, data in cur.fetchall():
        try:
            d = json.loads(data)
        except Exception:
            print(mid, "unparseable")
            continue
        role = d.get("role")
        print(f"\n-- {role} {mid} --")
        # For assistant, show summary of tool use if any
        summary = d.get("summary")
        if summary:
            print("summary keys", summary.keys() if isinstance(summary, dict) else type(summary))
        # pull text parts
        cur.execute(
            "SELECT data FROM part WHERE message_id=? ORDER BY time_created LIMIT 8",
            (mid,),
        )
        for (pdata,) in cur.fetchall():
            try:
                pd = json.loads(pdata)
            except Exception:
                continue
            ptype = pd.get("type")
            if ptype == "text":
                text = (pd.get("text") or "")[:800]
                print(f"[text] {text}")
            elif ptype == "reasoning":
                text = (pd.get("text") or "")[:300]
                print(f"[reasoning] {text}")
            elif ptype == "tool":
                print(f"[tool] {pd.get('tool')} state={str(pd.get('state'))[:120]}")
            else:
                print(f"[{ptype}] {str(pd)[:160]}")

con.close()
