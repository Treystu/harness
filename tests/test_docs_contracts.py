"""Doc-contract tests for Slice 3G (#416, #424, #553, #557, #565).

Pins factual alignment across UI acceptance docs, System One claim status,
measured audit-triage durations + progress output, local ledger inspection
instructions, and canon register mirror arithmetic.
"""
import contextlib
import io
import json
import os
import re
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def _read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


class GuiAcceptanceDocsTests(unittest.TestCase):
    """#416: GUI first-use acceptance checklist and serve/auth doc truth."""

    def test_ui_acceptance_doc_covers_ports_auth_pairing_and_recovery(self):
        doc = _read("docs/ui-acceptance.md")
        self.assertIn("127.0.0.1:8765", doc)
        self.assertNotIn("127.0.0.1:8767", doc)
        self.assertIn("8800", doc)
        self.assertIn("401", doc)
        self.assertIn("200", doc)
        for required in (
            "/api/status",
            "/api/auth/pair/create",
            "/api/auth/pair/redeem",
            "gui-open.url",
            "gui-auth-handoff.txt",
            "harness serve --open",
        ):
            self.assertIn(required, doc, required)

    def test_ui_acceptance_port_map_keeps_role_and_address_together(self):
        """#566: more than one loopback number is legitimate, so the role must
        ride with the address -- a bare-number assertion passes with the roles
        reversed.
        """
        doc = _read("docs/ui-acceptance.md")
        rows = [line for line in doc.splitlines() if line.startswith("|")]
        serve = next(r for r in rows if "`harness serve`" in r)
        media = next(r for r in rows if "media serve" in r)
        desktop = next(r for r in rows if "`harness desktop`" in r)
        self.assertIn("127.0.0.1:8765", serve)
        self.assertNotIn("127.0.0.1:8767", serve)
        self.assertIn("127.0.0.1:8769", media)
        self.assertNotIn("127.0.0.1:8765", media)
        self.assertNotIn("127.0.0.1:8767", media)
        # #655: desktop runs the same server, so it takes the same port.
        self.assertIn("127.0.0.1:8765", desktop)
        self.assertNotIn("8766", doc)

    def test_media_doc_states_the_port_map_and_the_ui_mismatch(self):
        doc = _read("docs/media.md")
        self.assertIn("127.0.0.1:8769", doc)
        self.assertNotIn("127.0.0.1:8767", doc)
        self.assertIn("MediaEndpointMismatch", doc)

    def test_releasing_doc_separates_static_assets_from_auth_api(self):
        releasing = _read("docs/releasing.md")
        self.assertIn("`401` unauthenticated and `200` with `X-Harness-Auth`", releasing)
        self.assertNotIn("/api/status`, `/api/settings`, `/api/capabilities` all 200", releasing)

    def test_ui_docs_cross_link_acceptance_doc_and_ports(self):
        self.assertIn("ui-acceptance.md", _read("docs/security.md"))
        self.assertIn("ui-acceptance.md", _read("docs/ui-readiness.md"))
        self.assertIn("docs/ui-acceptance.md", _read("README.md"))


class LoopbackUiPortTests(unittest.TestCase):
    """#655: one owner for the harness UI port, and no stale third default."""

    def test_default_and_override_live_in_one_place(self):
        from harness import config

        # The owner's saved URL and the live service on Adam both use 8765;
        # this equality is what fails if the default drifts back to 8767.
        self.assertEqual(config.DEFAULT_UI_PORT, 8765)
        self.assertNotEqual(config.DEFAULT_UI_PORT, 8767)
        stripped = {k: v for k, v in os.environ.items()
                    if k != "HARNESS_UI_PORT"}
        with mock.patch.dict(os.environ, stripped, clear=True):
            self.assertEqual(config.ui_port(), 8765)
        with mock.patch.dict(os.environ, {"HARNESS_UI_PORT": "8899"}):
            self.assertEqual(config.ui_port(), 8899)
        for bad in ("", "not-a-port", "0", "70000"):
            with mock.patch.dict(os.environ, {"HARNESS_UI_PORT": bad}):
                self.assertEqual(config.ui_port(), 8765)

    def test_make_server_takes_the_one_owner_when_no_port_is_given(self):
        from harness import server

        with mock.patch.dict(os.environ, {"HARNESS_UI_PORT": "8897"}), \
                mock.patch.object(server, "UiServer") as httpd, \
                mock.patch.object(server, "UiState"), \
                mock.patch.object(server, "BackendMonitor"), \
                mock.patch.object(server, "serve_identity",
                                  return_value={"version": "t", "commit": "t"}):
            server.make_server()
        address = httpd.call_args[0][0]
        self.assertEqual(address[1], 8897)

    def test_doctor_reads_the_owner_for_its_gui_port(self):
        from harness import cli_parser

        with mock.patch.dict(os.environ, {"HARNESS_UI_PORT": "8898"}):
            parser = cli_parser.build_parser()
            self.assertEqual(parser.parse_args(["doctor"]).gui_port, 8898)

    def test_serve_and_desktop_carry_no_literal_default(self):
        for rel in ("harness/server.py", "harness/ui.py"):
            source = _read(rel)
            self.assertIn("default=ui_port()", source, rel)
            self.assertNotIn("default=876", source, rel)

    def test_no_doc_claims_a_separate_desktop_port(self):
        for rel in ("README.md", "docs/ui-acceptance.md", "docs/security.md",
                    "docs/ui-readiness.md", "docs/media.md"):
            self.assertNotIn("8766", _read(rel), rel)


class PortMapCanonTests(unittest.TestCase):
    """docs/PORT_MAP.md states the Harness ports and keeps host detail out."""

    def _rows(self):
        doc = _read("docs/PORT_MAP.md")
        return doc, [line for line in doc.splitlines()
                     if line.startswith("| ")]

    def test_the_map_binds_the_harness_gui_to_the_code_default(self):
        from harness import config

        doc, rows = self._rows()
        gui = next(r for r in rows if "Harness GUI" in r)
        self.assertIn(str(config.DEFAULT_UI_PORT), gui)
        self.assertIn("`harness/config.py:39`", gui)
        self.assertNotIn("| 8767 tcp |", doc)

    def test_the_map_gives_media_its_own_number(self):
        _doc, rows = self._rows()
        media = next(r for r in rows if "Media service" in r)
        self.assertTrue(media.startswith("| 8769 tcp |"), media)
        self.assertIn("`harness/media_client.py:49`", media)

    def test_the_map_names_only_the_three_harness_ports(self):
        _doc, rows = self._rows()
        ports = [r.split("|")[1].strip() for r in rows
                 if r.split("|")[1].strip().endswith(" tcp")]
        self.assertEqual(ports, ["8765 tcp", "8769 tcp", "8791 tcp"])


class PublicDocPrivacyTests(unittest.TestCase):
    """The public docs carry no host path, user name, pid or machine name."""

    DOCS = ("docs/PORT_MAP.md", "docs/LANE_CONTEXT.md")
    FORBIDDEN = ("SCM", "Treystu", "Adam", "C:\\", "C:/", "Users\\",
                 "AppData", "kalshi-runs", "Harness-install", ".harness",
                 "pid ")

    def test_the_public_docs_carry_no_host_detail(self):
        for name in self.DOCS:
            text = _read(name)
            for token in self.FORBIDDEN:
                self.assertNotIn(token, text, f"{name} carries {token!r}")


class SystemOneClaimAlignmentTests(unittest.TestCase):
    """#424: README and System One integration doc agree on shipped vs deferred."""

    def test_readme_marks_jury_deferred_and_states_group_calibration(self):
        readme = _read("README.md")
        self.assertIn("JEV-P2-jury", readme)
        self.assertIn("deferred", readme.lower())
        self.assertIn("group level", readme.lower())
        self.assertNotIn("and sub-second machine-native\n   jury panels", readme)

    def test_integration_doc_marks_pillar3_and_section33_deferred(self):
        doc = _read("docs/system-one-integration.md")
        self.assertIn("### Pillar 3: Ultra-Lean Machine-Native Jury Panels (Deferred / Not Shipped)", doc)
        self.assertIn("### 3.3 Fast Jury Panel Protocol (Enum-Constrained Consensus — Deferred)", doc)
        self.assertIn("does not guarantee correctness on any single individual answer", doc)


class AuditTriageTimingTests(unittest.TestCase):
    """#553: measured audit runtime, separation of D12, and elapsed progress."""

    def test_stale_two_to_five_minute_claim_removed(self):
        triage_doc = _read("docs/audit-triage.md")
        refresh_py = _read("audits/self/refresh_coverage_baseline.py")
        self.assertNotIn("two to five minutes", triage_doc)
        self.assertNotIn("two to five minutes", refresh_py)
        self.assertNotIn("2-4 min", refresh_py)
        self.assertIn("12m 25s", triage_doc)
        self.assertIn("11m 55s", triage_doc)
        self.assertIn("25 minutes", triage_doc)

    def test_audit_main_streams_elapsed_progress_and_stays_clean(self):
        import audits.self.audit as audit_mod

        with mock.patch.object(audit_mod, "CHECKS", {
            "A": [("A1", "synthetic check", lambda: (1.0, "ok"))]
        }), mock.patch.object(audit_mod, "_compose_audit_jev_policy") as jmock, \
                mock.patch.object(audit_mod.sys, "argv", ["audit.py", "--dim", "A"]):
            jmock.return_value.evaluate_audit_dimensions.return_value = {
                "dimensions": {"A": {"name": "Security", "level": "ok"}},
                "scores": {"A": 10.0},
                "bar_95_pass": True,
                "is_fallback": False,
                "model": "test",
            }
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = audit_mod.main()
        self.assertEqual(rc, 0)
        text = buf.getvalue()
        self.assertIn("[audit] A/A1: synthetic check...", text)
        self.assertRegex(text, r"\[audit\] A/A1: pass \(\d+\.\ds, total \d+\.\ds\)")


class LedgerDocContractTests(unittest.TestCase):
    """#557: docs/ledger.md defines local-only semantics without false repo claims."""

    def test_ledger_doc_contract_for_d_ids(self):
        doc = _read("docs/ledger.md")
        lower = doc.lower()
        export_exists = (ROOT / "docs" / "ledger-export.jsonl").is_file()
        self.assertFalse(
            "readable from the repo" in lower and not export_exists,
            "docs/ledger.md must not claim ledger entries are repo-readable when no export exists",
        )
        self.assertIn("not stored in or", doc)
        self.assertIn("python -m harness.cli ledger tail", doc)
        self.assertIn("D-YYYY-MM-DD-nnn", doc)
        self.assertIn("park", lower)


class RegisterMirrorParityTests(unittest.TestCase):
    """#565: canon mirror wave counts and open/closed arithmetic stay internally consistent."""

    def test_register_mirror_arithmetic_reconciles(self):
        roadmap = _read("docs/jev-roadmap.md")
        start = roadmap.index("<!-- BEGIN REGISTER_MIRROR -->")
        end = roadmap.index("<!-- END REGISTER_MIRROR -->")
        mirror = roadmap[start:end]
        census_m = re.search(
            r"\*\*(\d+)\*\* tracked issue rows appear:\s*\*\*(\d+)\*\* `OPEN` and \*\*(\d+)\*\* `CLOSED`",
            mirror,
        )
        self.assertIsNotNone(census_m)
        total_c, open_c, closed_c = (int(census_m.group(i)) for i in (1, 2, 3))
        self.assertEqual(total_c - closed_c, open_c)

        wave_rows = re.findall(r"^\|\s*(W\d+)\s*-[^|]+\|\s*(\d+)\s*\|\s*(\d+)\s*\|$", mirror, re.M)
        self.assertEqual(len(wave_rows), 11)
        self.assertEqual(sum(int(r[1]) for r in wave_rows), total_c)
        self.assertEqual(sum(int(r[2]) for r in wave_rows), open_c)

        # Every W-section header matches its row count of OPEN entries.
        sections = re.split(r"^### (W\d+) - .* - (\d+) open$", mirror, flags=re.M)
        # sections[1::3] are W0..W10, [2::3] declared opens, [3::3] body
        self.assertEqual(len(sections[1::3]), 11)
        actual_open_total = 0
        actual_row_total = 0
        for wave, decl_open, body in zip(sections[1::3], sections[2::3], sections[3::3]):
            rows = re.findall(r"^\|\s*\[#\d+\][^|]+\|\s*(OPEN|CLOSED)\s*\|", body, re.M)
            opens = sum(1 for st in rows if st == "OPEN")
            self.assertEqual(opens, int(decl_open), f"{wave} header vs row mismatch")
            actual_open_total += opens
            actual_row_total += len(rows)
        self.assertEqual(actual_row_total, total_c)
        self.assertEqual(actual_open_total, open_c)


class RegisterCensusParityTests(unittest.TestCase):
    """#754: the mirror, the register and the AGENTS pointer state one census."""

    def test_mirror_does_not_claim_to_be_the_live_register(self):
        roadmap = _read("docs/jev-roadmap.md")
        start = roadmap.index("<!-- BEGIN REGISTER_MIRROR -->")
        end = roadmap.index("<!-- END REGISTER_MIRROR -->")
        mirror = roadmap[start:end]
        self.assertNotIn(
            "not the dated filings below, is the live count and order", mirror,
            "the mirror may not claim to be the live order: the canonical register owns placement",
        )
        self.assertIn("Canonical burndown register", mirror)

    def test_open_set_is_enumerated_at_its_declared_length(self):
        roadmap = _read("docs/jev-roadmap.md")
        line = next(row for row in roadmap.splitlines() if row.startswith("Open set ("))
        declared = int(re.search(r"Open set \((\d+)\)", line).group(1))
        numbers = re.findall(r"\d+", line.split(":", 1)[1])
        self.assertEqual(len(numbers), declared, "the enumerated open set must match its declared count")
        self.assertEqual(len(set(numbers)), declared, "a row may not be counted twice")

    def test_unplaced_set_agrees_between_mirror_and_register(self):
        roadmap = _read("docs/jev-roadmap.md")
        start = roadmap.index("<!-- BEGIN REGISTER_MIRROR -->")
        end = roadmap.index("<!-- END REGISTER_MIRROR -->")
        mirror = roadmap[start:end]
        census = next(row for row in mirror.splitlines()
                      if "open issues are filed but not yet placed" in row)
        declared = int(re.search(r"\*\*(\d+) open issues are filed", census).group(1))
        listed = mirror[mirror.index(census):mirror.index("With them,", mirror.index(census))]
        mirror_unplaced = set(re.findall(r"#(\d+)", listed))
        self.assertEqual(len(mirror_unplaced), declared,
                         "the mirror must enumerate exactly the unplaced rows it declares")
        register = roadmap[roadmap.index("naming them as unplaced is not a placement:"):]
        register_unplaced = set(re.findall(r"#(\d+)", register.split(".", 1)[0]))
        self.assertEqual(mirror_unplaced, register_unplaced,
                         "the mirror and the canonical register must name the same unplaced set")

    def test_register_placement_arithmetic_and_agents_pointer_agree(self):
        roadmap = _read("docs/jev-roadmap.md")
        line = next(row for row in roadmap.splitlines() if row.startswith("Open set ("))
        declared = int(re.search(r"Open set \((\d+)\)", line).group(1))
        placed = int(re.search(r"the tables below place \*\*(\d+)\*\* of the (\d+) open rows", roadmap).group(1))
        unplaced = int(re.search(r"The other \*\*(\d+)\*\* were filed after", roadmap).group(1))
        self.assertEqual(placed + unplaced, declared)

        agents = _read("AGENTS.md")
        total_a, placed_a, unplaced_a = (
            int(g) for g in re.search(
                r"\*\*(\d+) open issues\*\*.*?\*\*(\d+) are placed\*\*.*?\*\*(\d+) are\s+filed but not yet placed\*\*",
                agents, re.S,
            ).groups()
        )
        self.assertEqual((total_a, placed_a, unplaced_a), (declared, placed, unplaced),
                         "AGENTS.md must regenerate to the register's census, not a stale one")


class WorldwideModelsDocsTests(unittest.TestCase):
    """#407: the disclosure, the future-only rule and the floor are pinned."""

    @staticmethod
    def _squash(text):
        return re.sub(r"\s+", " ", text)

    def test_disclosure_is_pinned_word_for_word(self):
        from harness import public_share

        doc = self._squash(_read("docs/worldwide-models.md"))
        self.assertIn(self._squash(public_share.DISCLOSURE), doc)
        self.assertIn("pinned in `tests/test_docs_contracts.py`", doc)

    def test_doc_states_revocation_floor_receipts_and_limits(self):
        doc = self._squash(_read("docs/worldwide-models.md"))
        for required in (
            "Revocation is future-only",
            "discards unsent work",
            "new consent period",
            "does not authorize",
            "Ten distinct verified operators",
            "No verified data",
            "stays published after one operator turns sharing off",
            "does **not** establish",
        ):
            self.assertIn(required, doc, required)

    def test_the_site_page_is_separate_and_states_the_rules(self):
        page = self._squash(_read("site/public/models/index.html"))
        self.assertIn("Worldwide model statistics", page)
        self.assertIn("No verified data", page)
        self.assertIn("10 distinct verified operators", page)
        self.assertIn("pip install sovereign-harness", page)
        self.assertIn("0.23 cents", page)
        self.assertIn("It did not assess", page)
        self.assertNotIn("site-bundle-v1", page)

    def test_the_demo_roster_publishes_no_figures(self):
        roster = json.loads(_read("site/public/models/models.json"))
        self.assertEqual(roster["figures"], [])
        self.assertEqual(roster["no_data_text"], "No verified data")
        self.assertEqual(roster["floor"], 10)
        self.assertIn("not deployed", roster["deployment"])


if __name__ == "__main__":
    unittest.main()
