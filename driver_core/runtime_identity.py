"""Launch-boundary runtime identity gate.

One question, machine-enforced and fail-closed: **are the bytes the next
driver/worker act will run the pinned bytes?** A caller that presents an
unknown, unreadable or mismatched runtime is refused by name, and no act runs.

What the gate checks, in this order, each with a named refusal:

``NO_PIN``            no pin is declared (``HARNESS_RUNTIME_PIN`` unset/empty)
``PIN_UNREADABLE``    the declared pin file is missing, not JSON, or incomplete
``RUNTIME_UNREADABLE`` the code root is missing or carries no code dirs
``ROOT_MISMATCH``     the pin names a ``code_root`` that is not this one
``SOURCE_UNREADABLE`` a git checkout whose HEAD cannot be read
``SOURCE_UNKNOWN``    a wheel with no build receipt, so its commit is a guess
``SHA_MISMATCH``      a HEAD, or a receipt, that is not the pinned commit
``RECEIPT_MISMATCH``  a receipt whose digest is not the installed bytes
``MANIFEST_MISMATCH`` the installed bytes do not hash to the pinned digest
``PACKAGE_MISMATCH``  the installed distribution is not the pinned package
``VERSION_MISMATCH``  the installed distribution is not the pinned version
``INSTANCE_UNKNOWN``  a handoff names an owner but there is no live owner
``INSTANCE_CHANGED``  the live process identity is not the handoff's

What it does NOT establish: the tool set, the transport probe, the handoff's
authenticity, or readiness. Those stay separate checks with separate owners.
A passing receipt says "these bytes came from that pin and this process is the
one the handoff named" -- nothing more.

Provenance has two honest modes. A checkout proves the source by HEAD
(``source_verified_by="git-head"``). A wheel install has no git, so it must
carry a build receipt (``<dist-info>/RUNTIME-BUILD.json``) that names the commit
and the digest it was built from; the gate refuses if the receipt is missing,
if its commit is not the pin, or if its digest is not the bytes on disk
(``source_verified_by="build-receipt"``). A digest alone cannot name a commit:
that would let a pin with a wrong SHA pass, so a wheel without a receipt is an
unknown and refuses. A git checkout whose HEAD cannot be read refuses too --
a broken checkout is an unknown, not a wheel.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

#: Code directories the manifest covers. ``registry`` is intentionally out of
#: scope here: this gate binds executable identity, not prompt content.
CODE_PATHS = ("harness", "driver_core", "scripts")

#: The one arming point. Absent or empty means "unpinned", which refuses acts.
PIN_ENV = "HARNESS_RUNTIME_PIN"

#: Tools that perform a driver or worker act. They are refused when the runtime
#: is not the pinned one. Read-only and decision tools are not on this list by
#: design: this gate guards execution, not inspection.
GATED_TOOLS = frozenset({
    "apply_edit",
    "plan_and_execute",
    "script_run",
    "driver_step",
    "driver_verify",
    "continue_work",
})

#: Build receipt a wheel carries, so its commit is a record, not a guess.
RECEIPT_NAME = "RUNTIME-BUILD.json"

#: Returned by a HEAD reader that found a git checkout but could not read it.
UNREADABLE = object()

_UNSET = object()

#: JSON-RPC error code the MCP boundary returns for a refusal.
REFUSAL_RPC_CODE = -32010


class IdentityRefused(RuntimeError):
    """A named, fail-closed refusal."""

    def __init__(self, code, detail=""):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


@dataclass(frozen=True)
class Pin:
    """The declared truth: a commit, the digest of its code, and its identity."""

    sha: str
    manifest_digest: str
    package: str
    version: str
    code_root: str = ""


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest(code_root):
    """``{relative path: sha256}`` for the code under ``code_root``."""
    root = Path(code_root)
    entries = {}
    for name in CODE_PATHS:
        base = root / name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            rel = path.relative_to(root).as_posix()
            entries[rel] = _sha256_file(path)
    return entries


def digest_of(entries):
    """A stable digest over a manifest: ``sha256`` of sorted ``rel\\0hex`` lines."""
    folded = hashlib.sha256()
    for rel in sorted(entries):
        folded.update(rel.encode("utf-8"))
        folded.update(b"\0")
        folded.update(entries[rel].encode("ascii"))
        folded.update(b"\n")
    return folded.hexdigest()


def manifest_digest(code_root):
    return digest_of(manifest(code_root))


def _dist_versions(code_root):
    """``{distribution name (lower): version}`` from installed metadata."""
    found = {}
    for dist in Path(code_root).glob("*.dist-info"):
        meta = dist / "METADATA"
        if not meta.is_file():
            continue
        try:
            text = meta.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        name = version = ""
        for line in text.splitlines():
            if not line.strip():
                break
            if line.lower().startswith("name:"):
                name = line.split(":", 1)[1].strip()
            elif line.lower().startswith("version:"):
                version = line.split(":", 1)[1].strip()
        if name:
            found[name.lower()] = version
    return found


def build_receipt_path(code_root):
    """Where a wheel records the commit it was built from."""
    root = Path(code_root)
    for dist in sorted(root.glob("*.dist-info")):
        candidate = dist / RECEIPT_NAME
        if candidate.is_file():
            return candidate
    direct = root / RECEIPT_NAME
    return direct if direct.is_file() else None


def _read_receipt(code_root):
    path = build_receipt_path(code_root)
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _installed_versions(code_root, package):
    """Versions from metadata beside the code, else from the live install.

    A checkout has no ``.dist-info`` of its own -- the editable install's
    metadata lives in the interpreter's site-packages -- so the fallback asks
    the running interpreter for the distribution. The digest already binds the
    bytes; this check only refuses a runtime whose declared identity is not the
    one it is installed as.
    """
    versions = _dist_versions(code_root)
    if versions:
        return versions
    try:
        from importlib.metadata import version

        return {package.lower(): version(package)}
    except Exception:
        return {}


def _git_head(code_root):
    """The checkout's HEAD, ``None`` when there is no checkout, or UNREADABLE."""
    root = Path(code_root)
    if not (root / ".git").exists():
        return None
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(root),
            capture_output=True, text=True, timeout=10, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return UNREADABLE
    head = (result.stdout or "").strip()
    if result.returncode != 0 or not head:
        return UNREADABLE
    return head


def load_pin(path=None):
    """Read the declared pin. Refuses rather than returning a guess."""
    if path is None:
        raw = (PIN_ENV and __import__("os").environ.get(PIN_ENV, "").strip()) or ""
        if not raw:
            raise IdentityRefused("NO_PIN", f"{PIN_ENV} is not set")
        path = raw
    pin_path = Path(path)
    try:
        data = json.loads(pin_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise IdentityRefused("PIN_UNREADABLE", f"{pin_path}: {error}")
    if not isinstance(data, dict):
        raise IdentityRefused("PIN_UNREADABLE", f"{pin_path}: not an object")
    missing = [key for key in ("sha", "manifest_digest", "package", "version")
               if not str(data.get(key) or "").strip()]
    if missing:
        raise IdentityRefused("PIN_UNREADABLE",
                              f"{pin_path}: missing {', '.join(missing)}")
    return Pin(sha=str(data["sha"]).strip(),
               manifest_digest=str(data["manifest_digest"]).strip(),
               package=str(data["package"]).strip(),
               version=str(data["version"]).strip(),
               code_root=str(data.get("code_root") or "").strip())


def require_runtime_identity(code_root, pin, *, git_head=_UNSET,
                             expected_identity=None, live_identity=None,
                             now=None):
    """Check the runtime and return a receipt, or raise ``IdentityRefused``."""
    root = Path(code_root)
    if not root.is_dir():
        raise IdentityRefused("RUNTIME_UNREADABLE", f"{root} is not a directory")
    entries = manifest(root)
    if not any(rel.startswith("harness/") for rel in entries):
        raise IdentityRefused("RUNTIME_UNREADABLE",
                              f"{root} carries no harness/ code")
    if pin.code_root and Path(pin.code_root).resolve() != root.resolve():
        raise IdentityRefused(
            "ROOT_MISMATCH",
            f"pin names {pin.code_root}, this runtime is {root}")

    head = _git_head(root) if git_head is _UNSET else git_head
    if head is UNREADABLE:
        raise IdentityRefused("SOURCE_UNREADABLE",
                              f"the checkout at {root} has no readable HEAD")
    if isinstance(head, str) and head.strip():
        if head.strip() != pin.sha:
            raise IdentityRefused(
                "SHA_MISMATCH",
                f"HEAD {head.strip()[:12]} is not the pin {pin.sha[:12]}")
        verified_by = "git-head"
    else:
        verified_by = "build-receipt"

    actual = digest_of(entries)
    if actual != pin.manifest_digest:
        raise IdentityRefused(
            "MANIFEST_MISMATCH",
            f"installed code hashes to {actual[:12]}, the pin is "
            f"{pin.manifest_digest[:12]}")

    if verified_by == "build-receipt":
        receipt = _read_receipt(root)
        if receipt is None:
            raise IdentityRefused(
                "SOURCE_UNKNOWN",
                f"{root} has no {RECEIPT_NAME}: a wheel cannot name its commit, "
                "and a digest alone would accept a pin with any SHA")
        receipt_sha = str(receipt.get("sha") or "").strip()
        receipt_digest = str(receipt.get("manifest_digest") or "").strip()
        if receipt_sha != pin.sha:
            raise IdentityRefused(
                "SHA_MISMATCH",
                f"the receipt says {receipt_sha[:12] or '(none)'}, the pin is "
                f"{pin.sha[:12]}")
        if receipt_digest != actual:
            raise IdentityRefused(
                "RECEIPT_MISMATCH",
                f"the receipt says digest {receipt_digest[:12] or '(none)'}, "
                f"the bytes hash to {actual[:12]}")

    versions = _installed_versions(root, pin.package)
    if pin.package.lower() not in versions:
        raise IdentityRefused(
            "PACKAGE_MISMATCH",
            f"{root} does not install {pin.package}"
            + (f" (found {', '.join(sorted(versions))})" if versions else ""))
    found_version = versions[pin.package.lower()]
    if found_version != pin.version:
        raise IdentityRefused(
            "VERSION_MISMATCH",
            f"{pin.package} is {found_version}, the pin is {pin.version}")

    if expected_identity is not None:
        if not isinstance(live_identity, dict) or not live_identity:
            raise IdentityRefused("INSTANCE_UNKNOWN",
                                  "the handoff names an owner but no live "
                                  "process was presented")
        wanted = (expected_identity.get("instance"),
                  expected_identity.get("process_identity"))
        have = (live_identity.get("instance"),
                live_identity.get("process_identity"))
        if wanted != have:
            raise IdentityRefused(
                "INSTANCE_CHANGED",
                f"handoff {wanted[0]}/{wanted[1]} is not the live "
                f"{have[0]}/{have[1]}")

    stamp = now or datetime.now(timezone.utc)
    return {
        "ok": True,
        "sha": pin.sha,
        "source_verified_by": verified_by,
        "manifest_digest": actual,
        "package": pin.package,
        "version": found_version,
        "code_root": str(root),
        "instance": (live_identity or {}).get("instance", ""),
        "checked_at": stamp.isoformat(),
    }


def default_code_root():
    """The directory that holds the running package (install root or venv)."""
    return Path(__file__).resolve().parent.parent


def refusal(pin_path=None):
    """``""`` when an act may run, else ``"CODE: detail"``.

    The MCP boundary calls this before dispatching a gated tool, so a refusal
    happens with the caller's request untouched -- same request, refused.
    """
    try:
        pin = load_pin(pin_path)
        require_runtime_identity(pin.code_root or default_code_root(), pin)
    except IdentityRefused as refused:
        return str(refused)
    except Exception as error:  # an unreadable anything is never a pass
        return f"IDENTITY_UNAVAILABLE: {error}"
    return ""
