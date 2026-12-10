"""One lane-identity table for the driver, imported by both of its consumers.

#960 asks for one checked table of project, exact full thread UUID, display
name, registry filename and prompt hash, and for dispatch parsing, session
resolution, replacement binding and runtime installation to route through it.
This module is that table. The dispatcher's five identity tables and the watch's
two are DERIVED here, never restated: a row added or corrected in ``LANES`` is
what both scripts see, so the two surfaces cannot drift apart.

The prompt hash is deliberately not a column. The bytes of a standing prompt are
hashed at delivery by ``scripts.standing_prompts`` and that digest travels with
the delivery as its evidence; a digest copied into this table would be a second,
silently stale copy of the same fact. The registry filename - the registration
that makes a lane continuable at all - is ``Lane.stem``, and a row without one
is a lane the driver can address but not continue.

Three distinctions the old tables encoded only in comments are fields here:

* ``app_title`` - the title the APP paints, where it differs from the label the
  receipts use (Lane 2's row reads "Carrier Census Verifica-").
* ``markers`` - transcript strings that identify a row whose painted name cannot
  (BigEnergyCo keeps five sessions that all open with its name).
* ``burn`` - the lane is one of the burn-down sessions the dispatcher's label map
  carried.

Ask (2) of #960 is the refusal: a lookup never guesses. ``lane_for_thread``
rejects a thread that matches no row or only a prefix of one, and
``lane_for_name`` rejects a name that matches more than one row. Ambiguity is a
typed ``LaneIdentityError`` carrying its own reason, so a caller parks the duty
by name instead of binding it to whichever row happened to sort first.

U2 (identity unification, c.7424924328) narrows which lookups the DELIVERY path
may use. A delivery resolves a lane through ``lane_for_uuid`` or
``lane_for_handle`` - a full session UUID, its 8-character thread, or a registry
stem - and never through a painted sidebar title or display name
(``lane_for_name``/``resolve`` remain for registry administration and the
prompt/stem grammar). The app's row label is navigation, not identity: the
owner has retitled sessions before (2ae32937 became the Driver Manager work),
and a lane whose identity moved with its label would be re-addressed by whoever
renamed it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re

#: The continuation text every dispatch in this vocabulary delivers.
CONTINUATION = "continue in full"


class LaneIdentityError(RuntimeError):
    """A lane reference that does not resolve to exactly one row.

    ``reason`` is the name a caller parks or refuses with - ``unknown-lane``,
    ``ambiguous-lane``, ``no-thread`` - so the failure is reportable without
    parsing a message.
    """

    def __init__(self, reason, detail=""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


@dataclass(frozen=True)
class Lane:
    """One lane, as identity (never as liveness)."""

    key: str
    thread: str
    project: str
    label: str
    uuid: str = ""
    app_title: str = ""
    stem: str = ""
    alias: str = ""
    alias_rank: int = 0
    markers: tuple = field(default_factory=tuple)
    burn: bool = False


#: The table. Order is the order the dispatcher's SESSIONS has always listed
#: lanes in: the named sessions first, then the burn-down sessions; merging and
#: display both preserve it.
LANES: tuple[Lane, ...] = (
    # A7 (gate ruling 2026-12-04, #295 c.7411579648): Lane 1 is the canon session
    # of record, 30cf9748. This row bound 315608d2 - the retired session the v2
    # run executed against (#295 item 4) - until the rebind. The retired id is
    # not a lane here and must never be re-entered as one: a duty naming it has
    # to refuse, not bind to whichever row still carries it.
    Lane(key="lane-1", thread="30cf9748", project="Harness", label="Lane 1",
         uuid="30cf9748-cf02-4a43-8639-76d5d4d02d3e", stem="lane-1",
         alias="lane 1", alias_rank=3),
    Lane(key="disk-audit", thread="f90f01e9", project="GitHub", label="Disk Audit",
         uuid="f90f01e9-128f-497b-b64f-2662ee4051e0", alias="disk audit", alias_rank=5),
    # F-LANE-IDENTITY-01: the owner retitled 2ae32937's session to the Driver
    # Manager work under DriverUnificationVerification. The title here is the
    # owner-confirmed reading of that row; the picker still proves the app's own
    # selection before prepare. It is NOT the Commission's session (next row).
    Lane(key="scm-lane-a", thread="2ae32937", project="DriverUnificationVerification",
         label="Driver Manager Unification", uuid="2ae32937-c991-4c33-87d4-68b8c956ba98",
         stem="scm-lane-a", alias="scmessenger", alias_rank=2),
    # Console title, measured 2026-12-02 (#295 c.7357126120). 2ae32937 resolves to
    # SCMessenger's session, so the two rows must never share an entry.
    Lane(key="driver-manager-unification", thread="680847c3",
         project="DriverUnificationVerification",
         label="Driver Manager Unification Commission",
         uuid="680847c3-a620-41a4-8b91-da15bada8171", stem="driver-manager-unification"),
    Lane(key="vision-driver", thread="6d39cf4f", project="GitHub",
         label="Vision Driver Standup and Audit",
         uuid="6d39cf4f-2469-4f47-8cf0-3948309f5f2b", alias="vision driver standup",
         alias_rank=6),
    # U2 (c.7424924328): the owner-supplied canon set pins this row's full UUID.
    # Before it, BigEnergyCo had no pinned UUID at all, so the registry fallback
    # could stand any recorded value as its identity (A4).
    Lane(key="bigenergyco", thread="0d7e2f37", project="BigEnergyCo",
         label="BigEnergyCo Full Burndown",
         uuid="0d7e2f37-066e-47ad-bdb8-052b10ba65c1",
         alias="bigenergyco", alias_rank=7,
         markers=("466", "467"), burn=True),
    Lane(key="kalshi", thread="7d4a9b14", project="Kalshi-Trader",
         label="Kalshi Paper Burndown", alias="kalshi", alias_rank=9, burn=True),
    # The app titled this row itself and there is no rename control, so a census
    # can never find it by the dispatch's name: measure 2026-11-27 read it as
    # "Carrier Census Verifica-" under the Harness heading. The label stays the
    # name the dispatch and the receipts use.
    Lane(key="lane-2", thread="9ecc3453", project="Harness", label="Lane 2",
         app_title="Carrier Census Verification Mission", stem="lane-2",
         alias="lane 2", alias_rank=4, burn=True),
    # U2 (c.7424924328): pinned from the owner-supplied canon set, so the audit
    # lane's identity no longer depends on its title or on an unpinned registry
    # entry standing in for it.
    Lane(key="harness-audit", thread="918dad1a", project="Harness",
         label="Harness Audit Lane", uuid="918dad1a-1ff0-4059-b827-c9e4da76748d",
         alias="harness audit", alias_rank=8, burn=True),
    Lane(key="scmessenger-audit", thread="0319b9f6", project="SCMessenger",
         label="SCMessenger Audit Lane",
         uuid="0319b9f6-d5da-4327-9632-296f7ab42adf",
         alias="scmessenger audit", alias_rank=1, burn=True),
    # Pinned 2026-11-24 23:38 HST by the read-only local lookup, after the
    # corrected fleet order found CivicScope had no addressable identity at all.
    Lane(key="civicscope", thread="46472fcc", project="civicscope(cloud)",
         label="CivicScope", uuid="46472fcc-ca7e-469b-806a-1e05e5bb8d00",
         alias="civicscope", alias_rank=10, burn=True),
    Lane(key="agensi", thread="26646448", project="Agensi Skills Local",
         label="Agensi Lane Queue Executi", alias="agensi", alias_rank=11, burn=True),
    # The Workspace Audit lane, bound from the console read that PARKED its
    # stand-up (#295 c.7360793126): the row opens 742ec55d-e098-4dcc-952b-36f1a8573013
    # (a 42-turn oversight-lane audit session under the GitHub heading), which is
    # NOT the dispatch record's f90f01e9 - that pin is Disk Audit, a different
    # lane. The park's cure is this row: identity of record for audit-workspace.md
    # is 742ec55d, and a second same-titled 5-turn recovery session (7c1ff2a7)
    # exists, so the title alone still binds nothing - the UUID does.
    Lane(key="workspace-audit", thread="742ec55d", project="GitHub",
         label="Workspace Audit", uuid="742ec55d-e098-4dcc-952b-36f1a8573013",
         stem="audit-workspace", alias="workspace audit", alias_rank=12),
)

LANE_BY_KEY: dict[str, Lane] = {lane.key: lane for lane in LANES}
LANE_BY_THREAD: dict[str, Lane] = {lane.thread: lane for lane in LANES}
LANE_BY_UUID: dict[str, Lane] = {lane.uuid: lane for lane in LANES if lane.uuid}

#: Sessions that must never be bound again, mapped to what replaced them. The
#: lane table says which session a lane IS; this says which one it no longer is,
#: so a bind path asks one home instead of each caller carrying its own list. A
#: stale registry entry survives a rebind - the on-disk session-of-record for
#: Lane 1 still named 315608d2 when the row moved - so a bind that trusts the
#: registry alone would re-adopt the very session that was retired.
RETIRED_SESSIONS: dict[str, str] = {
    "315608d2-1531-456b-918a-f7e97db56496": "30cf9748-cf02-4a43-8639-76d5d4d02d3e",
}


def retired_session(uuid):
    """The session that replaced a retired ``uuid``, or "" if it is not retired.

    A bind time check, not a lookup: the caller already holds a UUID from some
    evidence and asks whether it may be used at all.
    """
    return RETIRED_SESSIONS.get(str(uuid or "").strip().lower(), "")


def registry_may_stand(thread, recorded, *, live=""):
    """A4: may the registry's session of record stand as this lane's identity?

    RATIFICATION (identity unification, c.7424924328). The session registry is a
    CONFIRMATION channel, never a designation channel. It may act only when all
    of these fences hold:

    1. ``live`` is empty - the app's own route could not be read. A live read
       that disagrees is rotation evidence, and rotation holds the duty.
    2. ``thread`` names exactly one row of this table.
    3. that row carries a pinned UUID. An unpinned lane has no canon for the
       registry to confirm, so a recorded value could only be an invention.
    4. ``recorded`` is exactly that pinned UUID. A differing entry is a second
       designation: a rotation is a manifest act (the row moves), not drift in a
       runtime file that no review reads.
    5. ``recorded`` is not a retired session.

    Returns ``(may_stand, reason)``. The reason is the audit field a refusal or
    a fallback carries, so the decision is readable without the registry.
    """
    value = str(recorded or "").strip().lower()
    route = str(live or "").strip().lower()
    if not value:
        return False, "registry-fallback: no session of record is filed for this lane"
    if route and route != value:
        return False, (f"registry-fallback: the live read names {route[:8]}, not the "
                       f"recorded {value[:8]}; rotation holds the duty")
    replacement = retired_session(value) or retired_session(thread)
    if replacement:
        return False, (f"registry-fallback: the recorded session {value[:8]} is retired "
                       f"(replaced by {replacement[:8]})")
    try:
        row = lane_for_uuid(thread)
    except LaneIdentityError:
        return False, (f"registry-fallback: {thread!r} is not a row of the identity "
                       "table, so no registry entry can designate it")
    if not row.uuid:
        return False, (f"registry-fallback: {row.key} carries no pinned UUID; there is "
                       "nothing for the registry to confirm")
    if value != row.uuid:
        return False, (f"registry-fallback: the recorded {value[:8]} is not the canonical "
                       f"session {row.uuid[:8]} for {row.key}; a rotation is a table act, "
                       "not drift in a runtime file")
    return True, f"registry-fallback: {value[:8]} confirms the canonical session of {row.key}"


def retired_ids_in(text):
    """The retired session ids a string carries, in table order."""
    lowered = str(text or "").lower()
    return [uuid for uuid in RETIRED_SESSIONS if uuid in lowered]


def clear_retired_ids(directory):
    """Rewrite retired session ids in a registry directory, in place.

    F3 (#1061 c.7579250903): ``registry_may_stand`` refuses a retired id but
    nothing clears it, so the refusal carries the same name as a rotation hold
    and the operator learns which one it is only by reading the file. This is
    the clearing act: every ``*.md`` under ``directory`` is read, each retired
    uuid is replaced by the session that replaced it, and only a file that
    changed is written. It is idempotent, it creates no file, and it touches no
    byte but the ids it names - a prompt's text and its lane binding are
    otherwise untouched.

    Returns ``[(filename, count), ...]`` for the files it rewrote.
    """
    directory = Path(directory)
    if not directory.is_dir():
        raise RuntimeError(f"registry directory not found: {directory}")
    changed = []
    for path in sorted(directory.glob("*.md")):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        count = 0
        for uuid, replacement in RETIRED_SESSIONS.items():
            text, found = re.subn(re.escape(uuid), replacement, text,
                                  flags=re.IGNORECASE)
            count += found
        if count:
            path.write_text(text, encoding="utf-8")
            changed.append((path.name, count))
    return changed

#: Registry files on ``main`` that carry no dispatch binding. They are listed
#: rather than left implicit so that "not bound" is a decision a reviewer can
#: read: a duty naming one of these resolves through filed session evidence, not
#: through a stem, and an unregistered lane is still parked by name.
#:
#: Two of them, ``bigenergyco`` and ``bigenergyco-full-burndown``, both name the
#: single lane ``0d7e2f37`` - the duplicate recorded at #960 c.7358436739. They
#: are one lane with two prompt files, not two lanes: neither carries a stem, so
#: neither binds a registry entry, and both resolve through the lane's alias to
#: the same row. Collapsing them to one file is an owner naming decision and is
#: carried as a named residual, never settled by deleting text here.
UNBOUND_REGISTRY_FILES: tuple[str, ...] = (
    "bigenergyco-full-burndown",
    "bigenergyco",
    "driver-fixes-verify",
    "harness-audit",
    "scm-lane-b",
)


def lane_for_thread(thread):
    """The row whose short thread id is exactly ``thread``, or a refusal.

    A prefix is not an identity: ``30cf97`` is not Lane 1, and accepting it would
    let a typo bind a duty to a lane nobody named.
    """
    short = str(thread or "").strip().strip("`").lower()
    if not short:
        raise LaneIdentityError("no-thread", "the lane reference carries no thread id")
    row = LANE_BY_THREAD.get(short)
    if row is not None:
        return row
    if re.fullmatch(r"[0-9a-f]{1,7}", short):
        raise LaneIdentityError("unknown-lane", f"{short!r} is a prefix, not a pinned thread")
    raise LaneIdentityError("unknown-lane", f"no row carries thread {short!r}")


def lane_for_uuid(reference):
    """The row a session UUID names, or a typed refusal.

    Accepts the full session UUID or its 8-character thread (which is the
    UUID's own first eight hex digits, pinned by ``test_every_pinned_uuid_starts_
    with_its_thread``). A prefix of either, a retired UUID and an unknown UUID
    are refusals: identity is exact.
    """
    text = str(reference or "").strip().strip("`").lower()
    if not text:
        raise LaneIdentityError("no-thread", "the lane reference carries no session id")
    row = LANE_BY_UUID.get(text)
    if row is not None:
        return row
    if retired_session(text):
        raise LaneIdentityError(
            "unknown-lane", f"{text!r} is the retired session {retired_session(text)[:8]} replaced")
    if text in LANE_BY_THREAD:
        return LANE_BY_THREAD[text]
    if re.fullmatch(r"[0-9a-f]{1,7}", text):
        raise LaneIdentityError("unknown-lane", f"{text!r} is a prefix, not a pinned session")
    raise LaneIdentityError("unknown-lane", f"no row carries session {text!r}")


def lane_for_handle(reference):
    """The one row a canonical handle names, or a typed refusal.

    This is the DELIVERY path's lookup. A handle is a full session UUID, its
    thread, a registry stem (``lane-1`` / ``lane-1.md``), or a dispatch alias
    (``scm-lane-a``'s ``scmessenger``); the text may carry other words around
    one handle (``deliver to Lane 1 (lane-1.md)``), and every handle in it must
    name the same row. The painted title and display label are deliberately not
    handles: the app's own row text is navigation, and a renamed sidebar row
    must not change which lane a delivery resolves to.
    """
    text = str(reference or "").strip().strip("`")
    if not text:
        raise LaneIdentityError("no-thread", "the lane reference carries no handle")
    whole = text.casefold()
    if whole in LANE_BY_UUID:
        return LANE_BY_UUID[whole]
    if whole in LANE_BY_THREAD:
        return LANE_BY_THREAD[whole]
    for lane in LANES:
        if lane.stem and whole in (lane.stem.casefold(), f"{lane.stem.casefold()}.md"):
            return lane
    hits = _handle_hits(text)
    if not hits:
        raise LaneIdentityError(
            "unknown-lane",
            f"{text!r} carries no session UUID, pinned thread or registry stem")
    if len(hits) > 1:
        raise LaneIdentityError(
            "ambiguous-lane",
            "names more than one lane: " + ", ".join(lane.key for lane in hits))
    return hits[0]


def _handle_hits(text):
    """Distinct rows whose canonical handle appears as a token in ``text``.

    Same containment rule as ``lanes_named``: where one handle lies wholly
    inside another - ``scmessenger`` inside ``scmessenger audit`` - only the
    longer one counts, because the shorter is part of the longer lane's own
    name and reading it as a second lane made a single-lane duty ambiguous.
    """
    spans = []
    for lane in LANES:
        patterns = [rf"\b{re.escape(lane.thread)}\b"]
        if lane.uuid:
            patterns.append(rf"\b{re.escape(lane.uuid)}\b")
        if lane.stem:
            patterns.append(rf"\b{re.escape(lane.stem)}\.md\b")
        if lane.alias:
            patterns.append(rf"\b{re.escape(lane.alias)}\b")
        for pattern in patterns:
            for match in re.finditer(pattern, text, re.I):
                spans.append((match.start(), match.end(), lane))
    found, seen = [], set()
    for start, end, lane in spans:
        contained = any(other[0] <= start and end <= other[1]
                        and (other[1] - other[0]) > (end - start)
                        for other in spans)
        if contained or lane.key in seen:
            continue
        seen.add(lane.key)
        found.append(lane)
    return found


def lane_for_name(name):
    """The single row a lane name/stem/alias/title refers to, or a refusal.

    Registry administration only (filings, prompt registration). The delivery
    path uses ``lane_for_uuid``/``lane_for_handle``: a display name is not an
    identity to deliver work to (U2).
    """
    wanted = str(name or "").strip().strip("`").lower()
    if not wanted:
        raise LaneIdentityError("unknown-lane", "the lane reference carries no name")
    matches = [lane for lane in LANES
               if wanted in (lane.key.lower(), lane.stem.lower(), lane.alias.lower(),
                             lane.label.lower(), lane.app_title.lower())]
    if not matches:
        raise LaneIdentityError("unknown-lane", f"no row is named {name!r}")
    if len(matches) > 1:
        raise LaneIdentityError(
            "ambiguous-lane",
            f"{name!r} names {len(matches)} rows: "
            + ", ".join(lane.key for lane in matches))
    return matches[0]


def lanes_named(text):
    """Every distinct row a body names, in order of first appearance.

    Stems are matched as ``<stem>.md`` and aliases as whole words, which is the
    same shape the watch has always used for both. Where one name lies wholly
    inside another - "scmessenger" inside "scmessenger audit" - only the longer
    name counts: the shorter one is part of the longer lane's own name, not a
    second lane, and reading it as one made a single-lane duty look ambiguous.
    """
    body = str(text or "")
    spans = []
    for lane in LANES:
        if lane.stem:
            match = re.search(rf"\b{re.escape(lane.stem)}\.md\b", body, re.I)
            if match:
                spans.append((match.start(), match.end(), lane))
        if lane.alias:
            match = re.search(rf"\b{re.escape(lane.alias)}\b", body, re.I)
            if match:
                spans.append((match.start(), match.end(), lane))
    found = []
    for start, end, lane in spans:
        contained = any(other[0] <= start and end <= other[1]
                        and (other[1] - other[0]) > (end - start)
                        for other in spans)
        if not contained:
            found.append((start, lane))
    found.sort(key=lambda item: item[0])
    seen, ordered = set(), []
    for _, lane in found:
        if lane.key not in seen:
            seen.add(lane.key)
            ordered.append(lane)
    return tuple(ordered)


def registry_stem_for(reference):
    """The registry filename stem a lane reference resolves to, or "".

    A thread id and a lane name are both accepted, because the runtime asks for
    a prompt with whichever of the two it holds. The stem is what the registry
    file is called, and it is NOT always the name slugged: "Workspace Audit"
    registers as ``audit-workspace.md``, and "Driver Manager Unification
    Commission" as ``driver-manager-unification.md``. Sluqging the display name
    instead made those lanes park as no-prompt-registered while their prompts
    sat in the registry.
    """
    text = str(reference or "").strip().strip("`")
    if not text:
        return ""
    for lookup in (lane_for_thread, lane_for_uuid, lane_for_name):
        try:
            row = lookup(text)
        except LaneIdentityError:
            continue
        return row.stem
    return ""


def resolve(text):
    """The one row ``text`` names, ``None`` if it names none, refusal if several."""
    named = lanes_named(text)
    if not named:
        return None
    if len(named) > 1:
        raise LaneIdentityError(
            "ambiguous-lane",
            "names more than one lane: " + ", ".join(lane.key for lane in named))
    return named[0]


# -- The derived tables. Each consumer imports what it always imported; the
# -- values are computed from LANES so no row is written twice.

def pinned_uuids():
    return {lane.thread: lane.uuid for lane in LANES if lane.uuid}


def project_of():
    return {lane.thread: lane.project for lane in LANES if lane.project}


def sessions():
    return {lane.thread: (lane.label, CONTINUATION) for lane in LANES if lane.label}


def session_titles():
    return {lane.thread: lane.app_title for lane in LANES if lane.app_title}


def lane_markers():
    return {lane.thread: lane.markers for lane in LANES if lane.markers}


def burn_sessions():
    return {lane.thread: lane.label for lane in LANES if lane.burn}


def registry_stems():
    return {lane.stem: lane.thread for lane in LANES if lane.stem}


def lane_aliases():
    """``(alias, thread)`` in the order the watch has always tried them."""
    return tuple((lane.alias, lane.thread)
                 for lane in sorted(LANES, key=lambda row: row.alias_rank) if lane.alias)
