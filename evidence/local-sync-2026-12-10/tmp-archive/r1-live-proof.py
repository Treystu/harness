"""Read-only live proof of R1: same frame, old region vs anchored band.

No input is sent and nothing is clicked: one isolated capture of the FreeBuff
window, then the old stored rectangle and the new anchored band are read from
that same frame. Run from the deployed runtime home so the proof executes the
pinned bytes:

    cd ~/.harness/driver-watch/runtime/<sha>
    PYTHONPATH=. python <this file> <output dir>
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.environ.get("HARNESS_DRIVER_RUNTIME_ROOT") or ".")

from scripts import windows_freebuff_dispatch as dispatch  # noqa: E402

OLD_REGION = (650, 930, 1520, 1050)  # the stored rectangle R1 replaces


def main(argv):
    out = Path(argv[1] if len(argv) > 1 else "tmp/r1-live").resolve()
    out.mkdir(parents=True, exist_ok=True)
    driver = dispatch.Dispatch(out, "proof-only", thread=dispatch.THREAD)
    frame = driver.frame("r1-live-frame")

    old_lines = driver.read_lines("r1-old-region", frame, OLD_REGION)
    old_reading = dispatch.surface_reading(frame, " ".join(old_lines))

    band, source = driver.locate_input_band(frame, "r1-live")
    new_lines = driver.read_lines("r1-new-band", frame, band)
    new_reading = dispatch.surface_reading(frame, " ".join(new_lines))

    measured = driver.measure_surface(frame)
    status = json.loads((Path.home() / ".harness" / "driver-watch" / "status.json").read_text())
    executed_home = Path(dispatch.__file__).resolve().parent.parent
    try:
        from scripts import driver_runtime_home
        home_pin = driver_runtime_home.read_pin(executed_home)
    except Exception:  # pragma: no cover - provenance only
        home_pin = None
    proof = {
        # Provenance is the bytes that ran, not what the watch happened to say.
        "executed_home": str(executed_home),
        "home_pin": (home_pin or {}).get("sha") if isinstance(home_pin, dict) else home_pin,
        "watch_pin": status.get("head_sha"),
        "runtime_home": status.get("runtime_home"),
        "window": list(frame.size),
        "old_region": list(OLD_REGION),
        "old_lines": old_lines,
        "old_composer": old_reading["composer"],
        "old_ad": old_reading["ad"],
        "old_pane": old_reading["pane"],
        "band": list(band),
        "band_source": source,
        "new_lines": new_lines,
        "new_composer": new_reading["composer"],
        "new_ad": new_reading["ad"],
        "measure": {key: measured.get(key) for key in
                    ("composer", "ad", "band", "band_source", "input_located", "control")},
    }
    (out / "r1-live-proof.json").write_text(json.dumps(proof, indent=2), encoding="utf-8")
    print(json.dumps(proof, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
