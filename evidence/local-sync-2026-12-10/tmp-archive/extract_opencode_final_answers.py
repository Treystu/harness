"""Extract final text answers from OpenCode Harness audit sessions."""
import json
import sqlite3
from pathlib import Path

db = Path(r"C:\Users\SCM\.local\share\opencode\opencode.db")
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
cur = con.cursor()

sessions = [
    "ses_f8fb2b9aaffeQpPhphW0UBCL7t",  # Project audit ranked improvements
    "ses_f769e3697ffebeEka9yPXYIJNz",  # Triage cubic review
    "ses_f7b6df968fferwG7NhmGFHEead",  # Audit spend governor
    "ses_f7b6df916ffeMfuHPEgSvqnyVs",  # Audit execution boundary
    "ses_f7b6df8edffeemF7rtRIpT4sdX",  # Audit ledger consent
    "ses_f7b6df8f7ffeeHm6hafnmGErgY",  # Audit MCP CLI
]

for sid in sessions:
    print("\n" + "=" * 80)
    print("SESSION", sid)
    cur.execute(
        "SELECT id, title, time_updated FROM session WHERE id=?", (sid,)
    )
    row = cur.fetchone()
    print(row)
    # Last assistant message texts
    cur.execute(
        """
        SELECT m.id, m.time_created, m.data
        FROM message m
        WHERE m.session_id=?
        ORDER BY m.time_created DESC
        LIMIT 8
        """,
        (sid,),
    )
    msgs = list(cur.fetchall())
    for mid, ts, data in reversed(msgs):
        try:
            d = json.loads(data)
        except Exception:
            continue
        role = d.get("role")
        if role != "assistant":
            continue
        cur.execute(
            "SELECT data FROM part WHERE message_id=? AND json_extract(data,'$.type')='text' ORDER BY time_created",
            (mid,),
        )
        texts = []
        for (pdata,) in cur.fetchall():
            try:
                pd = json.loads(pdata)
            except Exception:
                continue
            if pd.get("type") == "text":
                texts.append(pd.get("text") or "")
        if texts:
            blob = "\n".join(texts)
            print(f"\n--- assistant {mid} ({len(blob)} chars) ---")
            print(blob[:12000])
            if len(blob) > 12000:
                print("\n...[truncated]...\n")
                print(blob[-4000:])

con.close()
