"""harness — cost-bounded multi-model verification & coding, with AI sovereignty.

Pure Python stdlib, zero runtime dependencies; development and packaging are
managed by uv. Exposes a library core, a back-compatible CLI, and a native MCP
server (stdio).
"""
import re
from pathlib import Path

# Only used when neither pyproject.toml nor installed-dist metadata is
# reachable (should not happen in practice).
_FALLBACK_VERSION = "0.6.0"


def _detect_version() -> str:
    # 1) Source checkout: pyproject.toml next to the package is the single
    #    source of truth. Check it before installed metadata so a stale
    #    dist-info elsewhere on sys.path (for example a user-site install)
    #    cannot override the tree that is actually being imported and tested.
    try:
        pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
        if pyproject.is_file():
            match = re.search(
                r'^version\s*=\s*"([^"]+)"', pyproject.read_text(encoding="utf-8"), re.M
            )
            if match:
                return match.group(1)
    except Exception:
        pass
    # 2) Installed distribution metadata (wheel or sdist without a checkout).
    #    This is the value once the package is installed outside a source tree.
    try:
        from importlib.metadata import version

        detected = version("sovereign-harness")
        if detected:
            return detected
    except Exception:
        pass
    return _FALLBACK_VERSION


__version__ = _detect_version()
