"""Windows service state fields: RAM stays RAM, disk stays disk.

The supervisor writes RAM figures for the memory bound. The state file must
not publish RAM under a disk-like field name, and the disk figure must come
from the real free space of the drive that holds the Harness checkout.
"""
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "windows_harness_service.ps1"

RAM_SOURCES = (
    "get-freemb",
    "freephysicalmemory",
    "totalvisiblememorysize",
    "memorymb",
    "get-boundmb",
    "get-workingsetmb",
    "$b.free",
    "$b.total",
    "$b.bound",
    "$m.free",
    "$m.total",
    "$m.bound",
    "workingset",
)

OLD_FIELDS = ("free_mb", "total_mb", "critical_free_mb")
SCAN_DIRS = ("scripts", "harness", "tests", "audits", "docs", "site")
SKIP_PARTS = {"__pycache__", "node_modules", ".git", "build", "dist"}


def _script_text():
    return SCRIPT.read_text(encoding="utf-8")


def _save_state_fields(script):
    func = re.search(r"function Save-UnifiedState \{(.*?)\n\}", script, re.S)
    if not func:
        raise AssertionError("Save-UnifiedState function not found")
    match = re.search(
        r"\$obj = \[pscustomobject\]@\{(.*?)\n    \}", func.group(1), re.S
    )
    if not match:
        raise AssertionError("Save-UnifiedState state object not found")
    fields = {}
    for line in match.group(1).splitlines():
        line = line.strip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if sep and re.fullmatch(r"[a-z_][a-z0-9_]*", key):
            fields[key] = value.strip()
    return fields


def _disk_like(name):
    low = name.lower()
    return (
        "disk" in low
        or "drive" in low
        or "volume" in low
        or low in {"free_mb", "used_mb", "available_mb", "total_mb"}
    )


class WindowsServiceDiskFieldTests(unittest.TestCase):
    def test_state_never_publishes_ram_under_a_disk_named_field(self):
        script = _script_text()
        fields = _save_state_fields(script)
        for key, value in fields.items():
            if not _disk_like(key):
                continue
            low_value = value.lower()
            bad = [token for token in RAM_SOURCES if token in low_value]
            self.assertFalse(
                bad,
                f"state field {key!r} takes RAM source {bad}: {value}",
            )

    def test_memory_figures_have_explicit_ram_names(self):
        fields = _save_state_fields(_script_text())
        self.assertEqual(fields.get("free_ram_mb"), "$b.Free")
        self.assertEqual(fields.get("total_ram_mb"), "$b.Total")
        self.assertEqual(fields.get("critical_free_ram_mb"), "$critFree")
        for old in OLD_FIELDS:
            self.assertNotIn(old, fields, f"old field {old!r} is still published")

    def test_disk_figure_is_repo_drive_free_space(self):
        script = _script_text()
        fields = _save_state_fields(script)
        self.assertIn("free_disk_mb", fields)
        self.assertIn("diskfree", fields["free_disk_mb"].lower())
        self.assertIn("$diskFree = Get-FreeDiskMb $Repo", script)

        match = re.search(
            r"function Get-FreeDiskMb\([^)]*\) \{(.*?)\n\}", script, re.S
        )
        self.assertIsNotNone(match, "Get-FreeDiskMb function not found")
        body = match.group(1).lower()
        for marker in ("driveinfo", "availablefreespace", "getpathroot",
                       "isready", "$path"):
            self.assertIn(marker, body)
        for token in RAM_SOURCES:
            self.assertNotIn(token, body)

    def test_removed_field_names_are_gone_from_consumers(self):
        own = Path(__file__).resolve()
        offenders = []
        for folder in SCAN_DIRS:
            base = ROOT / folder
            if not base.exists():
                continue
            for path in base.rglob("*"):
                if not path.is_file() or path.resolve() == own:
                    continue
                if any(part in SKIP_PARTS for part in path.parts):
                    continue
                if path.suffix.lower() not in {
                    ".py", ".ps1", ".md", ".js", ".json", ".yml", ".yaml", ".txt"
                }:
                    continue
                try:
                    text = path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                for old in OLD_FIELDS:
                    for quote in ('"', "'"):
                        if f"{quote}{old}{quote}" in text:
                            offenders.append(
                                f"{path.relative_to(ROOT)}: {quote}{old}{quote}"
                            )
        self.assertEqual(offenders, [], "old state field consumers remain")

    def test_windows_fixture_seeds_new_ram_and_disk_fields(self):
        fixture = (ROOT / "tests" / "test_windows_status_icon.py").read_text(
            encoding="utf-8"
        )
        for key in ("free_ram_mb", "total_ram_mb", "free_disk_mb"):
            self.assertIn(f'"{key}"', fixture)
        bound = (ROOT / "tests" / "test_memory_bound_overrun.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("critical_free_ram_mb", bound)


if __name__ == "__main__":
    unittest.main()
