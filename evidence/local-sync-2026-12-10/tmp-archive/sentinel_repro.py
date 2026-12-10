import sys, os, tempfile, importlib.util
from pathlib import Path

worktree = "C:/Users/SCM/Harness-install/merge-22132f80/tree"
if worktree not in sys.path:
    sys.path.insert(0, worktree)
import harness.laptop_driver_ctl as mod

def make_checkout(root, kind):
    # root: Path to checkout dir
    scripts = root / "scripts"; scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "driver_scheduler.py").write_text("x = 1\n", encoding="utf-8")
    dc = root / "driver_core"
    if kind == "complete":
        dc.mkdir(parents=True, exist_ok=True)
        (dc / "__init__.py").write_text("", encoding="utf-8")
    elif kind == "partial":
        dc.mkdir(parents=True, exist_ok=True)  # no __init__.py
    # absent: no driver_core at all

# decoy driver_core on an ambient path
decoy_dir = Path(tempfile.mkdtemp()) / "decoy"
decoy_dir.mkdir(parents=True, exist_ok=True)
(decoy_dir / "driver_core").mkdir()
(decoy_dir / "driver_core" / "__init__.py").write_text("# decoy\n", encoding="utf-8")
sys.path.insert(0, str(decoy_dir))

results = {}
for kind in ("complete", "absent", "partial"):
    base = Path(tempfile.mkdtemp())
    make_checkout(base, kind)
    before_modules = set(sys.modules)
    saved_path_before = list(sys.path)
    m = mod._scheduler_module(str(base))
    path_restored = (sys.path == saved_path_before)
    decoy_imported = "driver_core" in sys.modules and sys.modules.get("driver_core", None) is not None and getattr(sys.modules.get("driver_core"), "__file__", "").replace("\\","/").startswith(str(decoy_dir).replace("\\","/"))
    # For partial case, ensure decoy driver_core not imported
    results[kind] = {
        "returned_module": m is not None,
        "path_restored": path_restored,
        "decoy_imported": decoy_imported,
    }
    print(f"{kind}: LOADED={m is not None} path_restored={path_restored} decoy_imported={decoy_imported}")

# Summary assertions
assert results["complete"]["returned_module"] is True, "complete should LOADED"
assert results["absent"]["returned_module"] is False, "absent should REFUSED"
assert results["partial"]["returned_module"] is False, "partial should REFUSED"
assert results["partial"]["decoy_imported"] is False, "decoy must never be imported in partial case"
for k in results:
    assert results[k]["path_restored"] is True, f"sys.path not restored for {k}"
print("ALL SENTINEL ASSERTIONS PASSED")
