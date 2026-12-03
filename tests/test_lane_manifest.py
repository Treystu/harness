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
        self.assertEqual(len(dispatch.PINNED_UUIDS), 8)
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
            manifest.lane_for_thread("315608")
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
        self.assertEqual(watch._lane_thread_from_dispatch("Lane: scmessenger audit"),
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


if __name__ == "__main__":
    unittest.main()
