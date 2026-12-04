"""Pure admission for the existing authenticated control plane and watch owner.

Callers own bounded passive probes and the shared control transaction. Recheck
before desktop effects; a successful observation is not a persistent lease.
This module never reads credentials, starts a service, or changes a task.
"""
import os


def _same_path(left, right):
    if not isinstance(left, str) or not left or not isinstance(right, str) or not right:
        return False
    return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right))


def assess_readiness(health, inventory, *, expected_control_file, canonical_task,
                     classify_task):
    """Return fail-closed evidence without copying observations or credentials.

    ``classify_task`` uses the controller's declared identities/actions and
    returns canonical, competing, unrelated, or unknown (a suspected owner).
    The caller supplies canonicalized state paths; no symlink is followed here.
    A browser tab need not be open when the authenticated local API is ready.
    """
    refusals, tasks = [], []
    if not isinstance(health, dict) or health.get("authenticated") is not True:
        refusals.append("control-api-unavailable-or-unauthenticated")
    elif health.get("state") != "ready":
        refusals.append("control-api-not-ready")
    elif not _same_path(health.get("control_file"), expected_control_file):
        refusals.append("control-api-state-identity-mismatch")

    if (not isinstance(inventory, dict) or inventory.get("complete") is not True
            or not isinstance(inventory.get("tasks"), list)):
        refusals.append("watch-task-inventory-unavailable")
        return {"ready": False, "refusals": refusals, "tasks": tasks}

    canonical_count = 0
    names = set()
    for row in inventory["tasks"]:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str) or not row["name"]:
            refusals.append("watch-task-inventory-malformed")
            continue
        name = row["name"]
        if name in names:
            refusals.append("watch-task-inventory-duplicate")
        names.add(name)
        try:
            role = classify_task(row)
        except Exception:
            # A classifier failure cannot establish that a suspected owner is safe.
            role = "unknown"
        if role not in {"canonical", "competing", "unrelated", "unknown"}:
            role = "unknown"
        enabled = row.get("enabled")
        if role == "canonical":
            canonical_count += 1
            if name != canonical_task:
                refusals.append("canonical-watch-identity-mismatch")
        if role != "unrelated" and not isinstance(enabled, bool):
            refusals.append("watch-task-enabled-state-unreadable")
        if role in {"competing", "unknown"} and enabled is not False:
            refusals.append("competing-watch-owner: " + name)
        tasks.append({"name": name, "role": role,
                      "enabled": enabled if isinstance(enabled, bool) else None})
    if canonical_count != 1:
        refusals.append("canonical-watch-owner-not-unique")
    return {"ready": not refusals, "refusals": refusals, "tasks": tasks}
