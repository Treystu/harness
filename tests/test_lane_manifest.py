"""One manifest, two consumers, and #960's close test as executable evidence.

The issue closes with "an origin/main-to-manifest-to-parser bijection,
round-trip launch fixtures, and hashes in the same dispatch receipt". This file
is the bijection and the round trip:

* every row round-trips manifest -> dispatcher table -> watch resolution -> back
  to its own thread, so a lane cannot be addressable on one surface and unknown
  on the other;
* every registry file on ``main`` is either bound to exactly one row or named in
  ``UNBOUND_REGISTRY_FILES``, so "this prompt has no dispatch binding" is a
  recorded decision and an orphaned or doubled file fails the suite;
* a lookup refuses ambiguity, a prefix and an unknown name with its own reason
  instead of guessing, which is ask (2).
"""
import re
import unittest
from pathlib import Path

from scripts import lane_manifest as manifest
from scripts import windows_freebuff_dispatch as dispatch
from scripts import windows_freebuff_watch as watch

REGISTRY = (Path(__file__).resolve().parents[1] / "dispatch" / "laptop-driver"
            / "standing-prompts")


class ManifestRoundTripTests(unittest.TestCase):
    """Each row, through both consumers and back to itself."""

    def test_every_row_round_trips_through_the_dispatcher(self):
        self.assertEqual(len(manifest.LANES), 13)
        for lane in manifest.LANES:
            with self.subTest(lane=lane.key):
                self.assertEqual(dispatch.SESSIONS[lane.thread][0], lane.label)
                self.assertEqual(dispatch.SESSIONS[lane.thread][1], dispatch.CONTINUATION)
                self.assertEqual(dispatch.PROJECT_OF[lane.thread], lane.project)
                if lane.uuid:
                    self.assertEqual(dispatch.PINNED_UUIDS[lane.thread], lane.uuid)
                else:
                    self.assertNotIn(lane.thread, dispatch.PINNED_UUIDS)
                if lane.app_title:
                    self.assertEqual(dispatch.SESSION_TITLES[lane.thread], lane.app_title)
                if lane.markers:
                    self.assertEqual(dispatch.LANE_MARKERS[lane.thread], lane.markers)
                self.assertEqual(dispatch.BURN_SESSIONS.get(lane.thread) is not None,
                                 lane.burn)

    def test_every_row_round_trips_through_the_watch_tables(self):
        aliases = dict(watch.LANE_ALIASES)
        stems = dict(watch.REGISTRY_STEMS)
        for lane in manifest.LANES:
            with self.subTest(lane=lane.key):
                if lane.alias:
                    self.assertEqual(aliases[lane.alias], lane.thread)
                if lane.stem:
                    self.assertEqual(stems[lane.stem], lane.thread)

    def test_the_derived_tables_keep_their_published_shape(self):
        # The shape the pre-refactor tables had, line for line, so the change is
        # a derivation and not a redefinition.
        self.assertEqual(len(dispatch.SESSIONS), 13)
        self.assertEqual(len(dispatch.PROJECT_OF), 13)
        self.assertEqual(len(dispatch.PINNED_UUIDS), 10)
        self.assertEqual(len(dispatch.BURN_SESSIONS), 7)
        self.assertEqual(dispatch.SESSION_TITLES,
                         {"9ecc3453": "Carrier Census Verification Mission"})
        self.assertEqual(dispatch.LANE_MARKERS, {"0d7e2f37": ("466", "467")})
        self.assertEqual(list(dict(watch.REGISTRY_STEMS)),
                         ["lane-1", "scm-lane-a", "driver-manager-unification", "lane-2",
                          "audit-workspace"])
        self.assertEqual([alias for alias, _ in watch.LANE_ALIASES],
                         ["scmessenger audit", "scmessenger", "lane 1", "lane 2",
                          "disk audit", "vision driver standup", "bigenergyco",
                          "harness audit", "kalshi", "civicscope", "agensi",
                          "workspace audit"])

    def test_rows_are_distinct_in_every_column_that_binds(self):
        for attr in ("key", "thread", "uuid", "stem", "alias", "label"):
            values = [getattr(lane, attr) for lane in manifest.LANES if getattr(lane, attr)]
            with self.subTest(column=attr):
                self.assertEqual(len(values), len(set(values)),
                                 f"two rows share a {attr}")


class RegistryBijectionTests(unittest.TestCase):
    """origin/main -> manifest -> parser, with nothing orphaned on either side."""

    def test_every_registry_file_is_bound_or_named_unbound(self):
        files = sorted(path.stem for path in REGISTRY.glob("*.md")
                       if path.is_file())
        self.assertTrue(files, f"no registry prompts found under {REGISTRY}")
        bound = set(watch.REGISTRY_STEMS)
        unbound = set(manifest.UNBOUND_REGISTRY_FILES)
        with self.subTest(side="both"):
            self.assertEqual(bound & unbound, set())
        for name in files:
            with self.subTest(file=name):
                self.assertTrue(name in bound or name in unbound,
                                f"{name}.md is in the registry but unaccounted for")

    def test_every_bound_stem_names_a_registry_file_and_one_row(self):
        stems = dict(watch.REGISTRY_STEMS)
        for stem, thread in stems.items():
            with self.subTest(stem=stem):
                self.assertTrue((REGISTRY / f"{stem}.md").is_file(),
                                f"{stem}.md is bound but absent from the registry")
                self.assertEqual(manifest.lane_for_thread(thread).stem, stem)

    def test_the_unbound_list_carries_no_stale_or_shadowing_name(self):
        files = {path.stem for path in REGISTRY.glob("*.md") if path.is_file()}
        for name in manifest.UNBOUND_REGISTRY_FILES:
            with self.subTest(file=name):
                self.assertIn(name, files)
                # An unbound file may still be NAMED by its lane's alias; what it
                # must never do is bind a stem or introduce a second row.
                self.assertNotIn(name, watch.REGISTRY_STEMS)

    def test_the_duplicate_bigenergyco_prompts_name_one_lane(self):
        # #960 c.7358436739: both top-level files identify BigEnergyCo Full
        # Burndown, so both enter the loader. Recorded here as one lane with two
        # files - the collapse to one file is an owner naming decision.
        first = manifest.resolve("bigenergyco.md")
        second = manifest.resolve("bigenergyco-full-burndown.md")
        self.assertIsNotNone(first)
        self.assertIs(first, second)
        self.assertEqual(first.thread, "0d7e2f37")
        self.assertEqual(first.stem, "")


class TypedRefusalTests(unittest.TestCase):
    """Ask (2): ambiguous or missing ids are refusals with their own reason."""

    def test_a_prefix_is_not_an_identity(self):
        with self.assertRaises(manifest.LaneIdentityError) as caught:
            manifest.lane_for_thread("30cf97")
        self.assertEqual(caught.exception.reason, "unknown-lane")

    def test_an_unknown_thread_and_an_empty_one_refuse_separately(self):
        with self.assertRaises(manifest.LaneIdentityError) as caught:
            manifest.lane_for_thread("deadbeef")
        self.assertEqual(caught.exception.reason, "unknown-lane")
        with self.assertRaises(manifest.LaneIdentityError) as caught:
            manifest.lane_for_thread("")
        self.assertEqual(caught.exception.reason, "no-thread")

    def test_an_unknown_name_refuses(self):
        with self.assertRaises(manifest.LaneIdentityError) as caught:
            manifest.lane_for_name("disk audit quarterly")
        self.assertEqual(caught.exception.reason, "unknown-lane")

    def test_the_workspace_audit_cure_is_recorded(self):
        # #295 c.7360793126 parked that stand-up because the dispatch pin pointed
        # at Disk Audit; the cure is this row binding the console session.
        lane = manifest.lane_for_name("workspace audit")
        self.assertEqual(lane.thread, "742ec55d")
        self.assertEqual(lane.uuid, "742ec55d-e098-4dcc-952b-36f1a8573013")
        self.assertEqual(lane.stem, "audit-workspace")
        self.assertEqual(watch.REGISTRY_STEMS["audit-workspace"], "742ec55d")
        self.assertNotEqual(watch.REGISTRY_STEMS["audit-workspace"], dispatch.DISK_THREAD)

    def test_no_name_collides_between_rows(self):
        # Exact-name lookup is only unambiguous while no two rows share a name.
        # This is the property that keeps ``lane_for_name`` total, and it fails
        # here the day a row is added carelessly.
        owners = {}
        for lane in manifest.LANES:
            for value in (lane.key, lane.stem, lane.alias, lane.label, lane.app_title):
                if value:
                    owners.setdefault(value.lower(), set()).add(lane.key)
        collisions = {name: sorted(keys) for name, keys in owners.items()
                      if len(keys) > 1}
        self.assertEqual(collisions, {},
                         "two rows share a name; lane_for_name would be ambiguous")

    def test_a_line_naming_two_rows_refuses_as_ambiguous(self):
        with self.assertRaises(manifest.LaneIdentityError) as caught:
            manifest.resolve("deliver to Lane 1 (lane-1.md) and Lane 2 (lane-2.md)")
        self.assertEqual(caught.exception.reason, "ambiguous-lane")

    def test_a_single_named_lane_resolves_and_an_unnamed_body_does_not(self):
        self.assertEqual(manifest.resolve("deliver to Lane 1 (lane-1.md)").thread,
                         dispatch.THREAD)
        self.assertEqual(manifest.resolve("deliver to the Commission "
                                          "(driver-manager-unification.md)").thread,
                         dispatch.COMMISSION_THREAD)
        self.assertIsNone(manifest.resolve("deliver the weekly summary"))

    def test_a_name_inside_a_longer_name_is_not_a_second_lane(self):
        # "SCMessenger Audit Lane" contains both "scmessenger audit" and
        # "scmessenger". The longer name is the lane that was named (#971
        # review): reading the fragment as a second lane made the duty
        # unclaimable instead of ambiguous.
        resolved = manifest.resolve("deliver to SCMessenger Audit Lane, verbatim")
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.key, "scmessenger-audit")
        self.assertEqual(manifest.resolve("deliver to scmessenger").key, "scm-lane-a")

    def test_the_registry_stem_is_the_file_not_the_slugged_label(self):
        # The registry file is named by the manifest's stem. Slugging the label
        # parked lanes whose file has a different name (#971 review, P1).
        self.assertEqual(manifest.registry_stem_for("Workspace Audit"), "audit-workspace")
        self.assertEqual(manifest.registry_stem_for("742ec55d"), "audit-workspace")
        self.assertEqual(manifest.registry_stem_for("Driver Manager Unification Commission"),
                         "driver-manager-unification")
        self.assertEqual(manifest.registry_stem_for("Carrier Census Verification Mission"),
                         "lane-2")
        self.assertEqual(manifest.registry_stem_for("nobody"), "")

    def test_a_prompt_resolves_by_its_registered_stem(self):
        import tempfile
        from scripts import standing_prompts

        with tempfile.TemporaryDirectory() as home:
            root = Path(home) / "registry" / "standing-prompts"
            root.mkdir(parents=True)
            (root / "audit-workspace.md").write_bytes(b"audit the workspace\n")
            # Without the stem, the label slugs to workspace-audit.md, which is
            # not registered - the P1 the review caught.
            with self.assertRaises(standing_prompts.PromptMissing):
                standing_prompts.resolve(Path(home), "Workspace Audit")
            got = standing_prompts.resolve(Path(home), "Workspace Audit",
                                           stem=manifest.registry_stem_for("Workspace Audit"))
            self.assertEqual(got["slug"], "audit-workspace")
            self.assertEqual(got["text"], "audit the workspace\n")

    def test_the_body_paths_refuse_an_ambiguous_banner(self):
        # The banner/``Lane:`` path must not bind the earliest alias either.
        # U2: the alias is a canonical dispatch token, and the full UUID is now
        # an equally exact handle; neither is a painted row title.
        self.assertEqual(watch._lane_thread_from_dispatch("Lane: scmessenger audit"),
                         "0319b9f6")
        self.assertEqual(
            watch._lane_thread_from_dispatch(
                "Lane: 0319b9f6-d5da-4327-9632-296f7ab42adf"),
            "0319b9f6")
        self.assertIsNone(watch._lane_thread_from_dispatch(
            "Lane: lane 1 and lane 2"))

    def test_the_watch_refuses_an_ambiguous_instruction_line(self):
        # The duty parser must park a two-lane line, not deliver to the first row
        # its tables happen to contain.
        ambiguous = "INSTRUCTION: deliver to Lane 1 (lane-1.md) and Lane 2 (lane-2.md)"
        single = "INSTRUCTION: deliver to Lane 1 (lane-1.md)"
        self.assertIsNone(watch._launch_duty_lane(
            ambiguous, re.search("INSTRUCTION:", ambiguous)))
        self.assertEqual(watch._launch_duty_lane(
            single, re.search("INSTRUCTION:", single)), dispatch.THREAD)


class LaneOneRebindTests(unittest.TestCase):
    """A7: Lane 1 binds the canon session of record; the retired id is gone.

    #295 item 4 is the defect this pins: the v2 run executed against the
    retired session because a lane's identity was a static map. The rebind is
    only correct if every surface reads one row, if the retired id cannot be
    addressed as a lane, and if no second copy of a pinned UUID exists to go
    stale the next time a session is replaced.
    """

    CANON_THREAD = "30cf9748"
    CANON_UUID = "30cf9748-cf02-4a43-8639-76d5d4d02d3e"
    RETIRED_UUID = "315608d2-1531-456b-918a-f7e97db56496"

    def test_lane_one_binds_the_canon_session_of_record(self):
        lane = manifest.LANE_BY_KEY["lane-1"]
        self.assertEqual(lane.thread, self.CANON_THREAD)
        self.assertEqual(lane.uuid, self.CANON_UUID)
        # The constants the consumers have always used are the row, not copies.
        self.assertEqual(dispatch.THREAD, self.CANON_THREAD)
        self.assertEqual(dispatch.PINNED_UUIDS[self.CANON_THREAD], self.CANON_UUID)
        self.assertIs(manifest.LANE_BY_THREAD[self.CANON_THREAD], lane)
        # The goal text is derived, so it cannot name a retired session again.
        self.assertIn(self.CANON_THREAD, dispatch.GOAL)
        self.assertNotIn("315608d2", dispatch.GOAL)

    def test_the_retired_session_is_not_addressable_as_a_lane(self):
        # A duty naming the retired session must refuse by name, never bind to
        # whichever row still carries it.
        with self.assertRaises(manifest.LaneIdentityError) as caught:
            manifest.lane_for_thread("315608d2")
        self.assertEqual(caught.exception.reason, "unknown-lane")
        self.assertNotIn(self.RETIRED_UUID, manifest.pinned_uuids().values())

    def test_the_retirement_table_is_the_one_home(self):
        # A bind path asks this table, so the retired id and its replacement
        # live in exactly one place and a row can never be pinned to a retired
        # session in the first place.
        self.assertEqual(manifest.retired_session(self.RETIRED_UUID), self.CANON_UUID)
        self.assertEqual(manifest.retired_session(self.RETIRED_UUID.upper()), self.CANON_UUID)
        self.assertEqual(manifest.retired_session(self.CANON_UUID), "")
        self.assertEqual(manifest.retired_session(""), "")
        for lane in manifest.LANES:
            with self.subTest(lane=lane.key):
                self.assertEqual(manifest.retired_session(lane.uuid), "")
        # Every retirement names a replacement that a live row actually carries.
        live = {lane.uuid for lane in manifest.LANES}
        for retired, replacement in manifest.RETIRED_SESSIONS.items():
            with self.subTest(retired=retired[:8]):
                self.assertIn(replacement, live)
                self.assertNotEqual(retired, replacement)

    def test_every_pinned_uuid_starts_with_its_thread(self):
        # The bijection the census reads: a thread id is its UUID's first eight
        # characters, so a row can never be pinned into another lane's session.
        for lane in manifest.LANES:
            if lane.uuid:
                with self.subTest(lane=lane.key):
                    self.assertTrue(lane.uuid.startswith(lane.thread),
                                    f"{lane.key}: {lane.uuid} is not {lane.thread}'s box")

    def test_no_script_restates_a_pinned_uuid(self):
        # The table is the one place a session UUID is written. A copy anywhere
        # else is a second binding that no round trip keeps true - exactly how
        # this rebind came to be needed.
        root = Path(__file__).resolve().parents[1]
        pattern = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-"
                             r"[0-9a-f]{4}-[0-9a-f]{12}")
        known = set(manifest.pinned_uuids().values()) | {self.RETIRED_UUID}
        offenders = []
        for path in (root / "scripts").glob("*.py"):
            if path.name == "lane_manifest.py":
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                offenders += [f"scripts/{path.name}:{number}: {hit}"
                              for hit in pattern.findall(line) if hit in known]
        self.assertEqual(offenders, [])

    def test_no_test_addresses_a_retired_session_by_uuid(self):
        # A7's census read scripts/ but not tests/, so one stale probe survived
        # in tests/test_launch_project_session.py: it asserted a refusal of
        # 315608d2-0000-... that the moved pin no longer gives, and it passed
        # only because this laptop's FreeBuff store still holds 315608d2. Every
        # hermetic leg read "LaunchRefused not raised" (#988 at fd679b2c). A
        # retired session may appear by UUID in a test only where retirement is
        # the subject.
        root = Path(__file__).resolve().parents[1]
        retired = [re.compile(rf"\b{uuid[:8]}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-"
                              rf"[0-9a-f]{{4}}-[0-9a-f]{{12}}\b")
                   for uuid in manifest.RETIRED_SESSIONS]
        allowed = {"test_lane_manifest.py", "test_freebuff_restart_reliability.py"}
        offenders = []
        for path in (root / "tests").rglob("*.py"):
            if path.name in allowed:
                continue
            text = path.read_text(encoding="utf-8")
            offenders += [f"{path.relative_to(root).as_posix()}: {hit}"
                          for pattern in retired for hit in pattern.findall(text)]
        self.assertEqual(offenders, [])


class RegistryFallbackRatificationTests(unittest.TestCase):
    """A4: the registry fallback confirms the canon row and never designates.

    Ratified in ``lane_manifest.registry_may_stand`` and filed on the tracker
    (c.7424924328). Each case below is one fence: the fallback acts only when
    the live route is unreadable, the lane is a row, the row is pinned, the
    recorded value IS that pin, and the pin is not retired.
    """

    LANE = "30cf9748"
    CANON = "30cf9748-cf02-4a43-8639-76d5d4d02d3e"

    def test_it_stands_when_it_confirms_the_canonical_session(self):
        may, reason = manifest.registry_may_stand(self.LANE, self.CANON)
        self.assertTrue(may, reason)
        self.assertIn("confirms", reason)

    def test_an_empty_record_designates_nothing(self):
        may, reason = manifest.registry_may_stand(self.LANE, "")
        self.assertFalse(may)
        self.assertIn("no session of record", reason)

    def test_a_live_read_that_disagrees_holds_as_rotation(self):
        may, reason = manifest.registry_may_stand(
            self.LANE, self.CANON, live="30cf9748-9999-4999-8999-999999999999")
        self.assertFalse(may)
        self.assertIn("rotation", reason)

    def test_an_unknown_lane_has_nothing_the_registry_may_designate(self):
        may, reason = manifest.registry_may_stand("deadbeef", "deadbeef-0000-4000-8000-000000000000")
        self.assertFalse(may)
        self.assertIn("not a row", reason)

    def test_an_unpinned_lane_refuses_because_there_is_no_canon_to_confirm(self):
        unpinned = next(lane for lane in manifest.LANES if not lane.uuid)
        may, reason = manifest.registry_may_stand(
            unpinned.thread, f"{unpinned.thread}-0000-4000-8000-000000000000")
        self.assertFalse(may)
        self.assertIn("no pinned UUID", reason)

    def test_a_recorded_value_that_is_not_the_pin_is_a_second_designation(self):
        may, reason = manifest.registry_may_stand(
            self.LANE, "30cf9748-0000-4000-8000-000000000000")
        self.assertFalse(may)
        self.assertIn("not the canonical session", reason)

    def test_a_retired_value_is_refused_by_name(self):
        retired = next(iter(manifest.RETIRED_SESSIONS))
        may, reason = manifest.registry_may_stand(retired[:8], retired)
        self.assertFalse(may)
        self.assertIn("retired", reason)

    def test_the_dispatch_reads_the_rule_instead_of_its_own_comparison(self):
        from unittest import mock
        with mock.patch.object(dispatch, "recorded_session_uuid",
                               return_value="30cf9748-0000-4000-8000-000000000000"):
            uuid, reason = dispatch.registry_identity(self.LANE)
        self.assertEqual(uuid, "")
        self.assertIn("not the canonical session", reason)
        with mock.patch.object(dispatch, "recorded_session_uuid", return_value=self.CANON):
            uuid, reason = dispatch.registry_identity(self.LANE)
        self.assertEqual(uuid, self.CANON)


class UuidDeliveryResolutionTests(unittest.TestCase):
    """U2: deliveries resolve by session UUID, whatever the sidebar label says.

    The owner has retitled a session before (2ae32937 became the Driver Manager
    work), and a delivery whose identity moved with the painted row would be
    re-addressed by whoever renamed it. The cure under test is that resolution
    reads the manifest's UUID/thread/stem only: display names, aliases and app
    titles are navigation, so renaming or blanking them changes nothing.
    """

    #: The six canon UUIDs named in the identity-unification ruling (c.7424924328).
    CANON = {
        "30cf9748-cf02-4a43-8639-76d5d4d02d3e": "lane-1",
        "2ae32937-c991-4c33-87d4-68b8c956ba98": "scm-lane-a",
        "0d7e2f37-066e-47ad-bdb8-052b10ba65c1": "bigenergyco",
        "742ec55d-e098-4dcc-952b-36f1a8573013": "workspace-audit",
        "918dad1a-1ff0-4059-b827-c9e4da76748d": "harness-audit",
        "680847c3-a620-41a4-8b91-da15bada8171": "driver-manager-unification",
    }

    def test_every_canon_uuid_resolves_to_its_row(self):
        for uuid, key in self.CANON.items():
            with self.subTest(uuid=uuid):
                row = manifest.lane_for_uuid(uuid)
                self.assertEqual(row.key, key)
                self.assertEqual(row.uuid, uuid)
                self.assertTrue(row.uuid.startswith(row.thread))
                self.assertIs(manifest.LANE_BY_THREAD[row.thread], row)

    def test_a_uuid_is_also_its_thread_and_a_canonical_handle(self):
        for uuid in self.CANON:
            row = manifest.lane_for_uuid(uuid)
            with self.subTest(uuid=uuid):
                self.assertIs(manifest.lane_for_uuid(row.thread), row)
                self.assertIs(manifest.lane_for_handle(uuid), row)
                self.assertIs(manifest.lane_for_handle(row.thread), row)

    def test_a_retired_or_prefixed_uuid_refuses(self):
        retired = next(iter(manifest.RETIRED_SESSIONS))
        with self.assertRaises(manifest.LaneIdentityError) as caught:
            manifest.lane_for_uuid(retired)
        self.assertEqual(caught.exception.reason, "unknown-lane")
        with self.assertRaises(manifest.LaneIdentityError) as caught:
            manifest.lane_for_uuid("30cf97")
        self.assertEqual(caught.exception.reason, "unknown-lane")

    def _renamed_rows(self):
        import dataclasses
        return tuple(dataclasses.replace(lane, label="renamed row", app_title="",
                                         alias="") for lane in manifest.LANES)

    def test_resolution_by_uuid_survives_renamed_or_absent_sidebar_labels(self):
        from unittest import mock
        rows = self._renamed_rows()
        by_uuid = {lane.uuid: lane for lane in rows if lane.uuid}
        by_thread = {lane.thread: lane for lane in rows}
        with mock.patch.object(manifest, "LANES", rows), \
                mock.patch.object(manifest, "LANE_BY_UUID", by_uuid), \
                mock.patch.object(manifest, "LANE_BY_THREAD", by_thread):
            for uuid, key in self.CANON.items():
                with self.subTest(uuid=uuid):
                    self.assertEqual(manifest.lane_for_uuid(uuid).key, key)
                    self.assertEqual(
                        manifest.lane_for_handle(f"deliver to {uuid}").key, key)
                    self.assertEqual(
                        watch._lane_thread_from_dispatch(f"Lane: {uuid}"),
                        manifest.lane_for_uuid(uuid).thread)

    def test_a_delivery_addressed_only_by_its_painted_title_is_refused(self):
        # The app painted Lane 2's row as "Carrier Census Verifica-" and later
        # gave it this title; neither is a handle. A duty naming only the title
        # parks instead of binding to whichever row the title resembles.
        self.assertIsNone(watch._lane_thread_from_dispatch(
            "Lane: Carrier Census Verification Mission"))
        line = "INSTRUCTION: deliver to Carrier Census Verification Mission"
        self.assertIsNone(watch._launch_duty_lane(line, re.search("INSTRUCTION:", line)))

    def test_a_registry_stem_still_addresses_its_lane(self):
        # The stem is the registration that makes a lane continuable; it is a
        # canonical handle, not a display name.
        self.assertEqual(manifest.lane_for_handle("lane-1").thread, "30cf9748")
        self.assertEqual(manifest.lane_for_handle("lane-1.md").thread, "30cf9748")
        self.assertEqual(manifest.registry_stem_for(
            "0d7e2f37-066e-47ad-bdb8-052b10ba65c1"), "")
        self.assertEqual(manifest.registry_stem_for(
            "30cf9748-cf02-4a43-8639-76d5d4d02d3e"), "lane-1")

    def test_every_uuid_the_mission_names_is_pinned_in_the_one_table(self):
        pinned = set(manifest.pinned_uuids().values())
        self.assertTrue(set(self.CANON) <= pinned,
                        f"unpinned: {sorted(set(self.CANON) - pinned)}")


if __name__ == "__main__":
    unittest.main()
