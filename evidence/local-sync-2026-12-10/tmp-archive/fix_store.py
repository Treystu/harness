from pathlib import Path

path = Path("scripts/driver_state_store.py")
lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
start = next(i for i, line in enumerate(lines)
             if line.startswith("#: The pin record's name, taken from its one writer"))
end = next(i for i, line in enumerate(lines)
           if line.startswith('    PIN_NAME = ".runtime-pin.json"'))
replacement = (
    "#: The pin record's name and nothing else: taken from its one writer when\n"
    "#: this module is imported as a package, restated only when it is loaded by\n"
    "#: path (the ctl's producer load), where a package import is not available.\n"
    "try:  # pragma: no cover - the package import is the normal path\n"
    "    from .driver_runtime_home import PIN_NAME\n"
    "except Exception:  # pragma: no cover\n"
    '    PIN_NAME = ".runtime-pin.json"\n'
)
lines[start:end + 1] = [replacement]
path.write_text("".join(lines), encoding="utf-8")
print("replaced lines", start + 1, "to", end + 1)
