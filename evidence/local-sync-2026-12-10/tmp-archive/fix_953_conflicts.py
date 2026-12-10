"""Resolve PR #953's two conflicts by keeping both sides' work.

#953 extracts the selection proof into ``_selection_proof`` and adds a live
re-read refusal; #951 records the proof-time reading and its formatter. Both
are kept: the proof records ``_selection_reading`` from the census it read, the
refusal names the live re-read and the recorded proof reading.
"""
from pathlib import Path
import sys

ROOT = Path(sys.argv[1])
DISPATCH = ROOT / "scripts" / "windows_freebuff_dispatch.py"
TESTS = ROOT / "tests" / "test_freebuff_navigation.py"

EDITS = []
EDITS.append((DISPATCH, """        row = self.highlighted_row(frame, rows)
        if row is None:
            return None, "no highlighted row in this census"
        exacts = [candidate for candidate in rows
                  if (self.exact_session_title(candidate["text"], self.session_name)
                      or self.clipped_row(candidate["text"], self.session_name))
                  and self.project_of_row(rows, candidate) == self.project]
        # A project heading and one chat can share a name (SCMessenger); the""",
"""        row = self.highlighted_row(frame, rows)
        exacts = [candidate for candidate in rows
                  if (self.exact_session_title(candidate["text"], self.session_name)
                      or self.clipped_row(candidate["text"], self.session_name))
                  and self.project_of_row(rows, candidate) == self.project]
        # Keep the census that decided this proof: a parked deliver phase
        # leaves no audit file, so the receipt's detail is the only channel
        # (measured 2026-12-02 10:56:14Z, dispatch 7270029324, which parked
        # on "could not be bound" with no reading to tell an unread sidebar
        # from a missing highlight).
        self._selection_reading = {
            "highlighted": row["text"] if row else None,
            "lane_rows": [candidate["text"] for candidate in exacts][:4],
            "headings": sorted({self.project_of_row(rows, candidate) or "<none>"
                                for candidate in rows})[:4],
            "census": len(rows),
            "at": datetime.now(timezone.utc).isoformat(),
        }
        if row is None:
            return None, "no highlighted row in this census"
        # A project heading and one chat can share a name (SCMessenger); the"""))

EDITS.append((DISPATCH, """                if time.monotonic() >= deadline:
<<<<<<< HEAD
                    break
                time.sleep(1.2)
                continue
            row, why = self._selection_proof(frame, rows)
            if row is not None:
=======
                    self._selection_reading = {"census": "unreadable",
                                               "detail": str(error)[:160],
                                               "at": datetime.now(timezone.utc).isoformat()}
                    return False
                time.sleep(1.2)
                continue
            row = self.highlighted_row(frame, rows)
            # A project heading and one chat can share a name (SCMessenger); the
            # chat is always the lower of the two rows, so the selection must be
            # the lowest exact title in this project, never the heading.
            exacts = [candidate for candidate in rows
                      if (self.exact_session_title(candidate["text"], self.session_name)
                          or self.clipped_row(candidate["text"], self.session_name))
                      and self.project_of_row(rows, candidate) == self.project]
            # Keep the census that decided this proof: a parked deliver phase
            # leaves no audit file, so the receipt's detail is the only channel
            # (measured 2026-12-02 10:56:14Z, dispatch 7270029324, which parked
            # on "could not be bound" with no reading to tell an unread sidebar
            # from a missing highlight).
            self._selection_reading = {
                "highlighted": row["text"] if row else None,
                "lane_rows": [candidate["text"] for candidate in exacts][:4],
                "headings": sorted({self.project_of_row(rows, candidate) or "<none>"
                                    for candidate in rows})[:4],
                "census": len(rows),
                "at": datetime.now(timezone.utc).isoformat(),
            }
            lowest = max(exacts, key=lambda candidate: candidate["y"]) if exacts else None
            if row is not None and lowest is not None and row["y"] == lowest["y"]:
>>>>>>> origin/main
                self.audit.append("verification", step_id="selected-exact-session",""",
"""                if time.monotonic() >= deadline:
                    self._selection_reading = {"census": "unreadable",
                                               "detail": str(error)[:160],
                                               "at": datetime.now(timezone.utc).isoformat()}
                    break
                time.sleep(1.2)
                continue
            row, why = self._selection_proof(frame, rows)
            if row is not None:
                self.audit.append("verification", step_id="selected-exact-session","""))

EDITS.append((DISPATCH, """<<<<<<< HEAD
                    + self.disk_bind_reading())
=======
                    + self.selection_reading())
>>>>>>> origin/main""",
"""                    + self.disk_bind_reading()
                    + "; proof reading: " + self.selection_reading())"""))

EDITS.append((TESTS, """<<<<<<< HEAD
    def disk_bind_dispatch(self, rows, highlighted, walked=None):""",
"""    def disk_bind_dispatch(self, rows, highlighted, walked=None):"""))

EDITS.append((TESTS, """=======
    def test_the_selection_refusal_names_the_census_it_read(self):""",
"""
    def test_the_selection_refusal_names_the_census_it_read(self):"""))

EDITS.append((TESTS, """        self.assertIn("census=unreadable", dispatch.selection_reading())
>>>>>>> origin/main""",
"""        self.assertIn("census=unreadable", dispatch.selection_reading())"""))

changed = {}
for path, old, new in EDITS:
    text = path.read_text(encoding="utf-8")
    if old not in text:
        raise SystemExit(f"NOT FOUND in {path.name}: {old[:70]!r}")
    if text.count(old) != 1:
        raise SystemExit(f"AMBIGUOUS in {path.name}: {old[:70]!r} x{text.count(old)}")
    path.write_text(text.replace(old, new), encoding="utf-8")
    changed[path.name] = changed.get(path.name, 0) + 1

for name, count in changed.items():
    print(f"{name}: {count} resolutions applied")

for path in (DISPATCH, TESTS):
    text = path.read_text(encoding="utf-8")
    for marker in ("<<<<<<< ", "=======", ">>>>>>> "):
        if marker in text:
            raise SystemExit(f"marker {marker!r} still present in {path.name}")
print("no conflict markers remain")
