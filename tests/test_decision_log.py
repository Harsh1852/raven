#!/usr/bin/env python3
"""decision.py: add / supersede one-line decisions in the hub's Key decisions."""
from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "memory"))

import decision as dec  # noqa: E402
import vault_common as vc  # noqa: E402

PROJECT = "dec-test"
TODAY = "2026-12-15"


class DecisionBase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name) / "repo"
        (self.root / ".raven").mkdir(parents=True)
        (self.root / ".raven" / "manifest.json").write_text(f'{{"project": "{PROJECT}"}}')
        self.projects = Path(self._td.name) / "projects"
        self.projects.mkdir()
        self.hub = self.projects / f"{PROJECT}.md"
        for p in (
            mock.patch.object(vc, "PROJECTS", self.projects),
            mock.patch.object(vc, "ensure_dirs"),  # never touch the real ~/RavenVault
        ):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("RAVEN_HUB_ALLOW_SHRINK", None)

    def seed_template_hub(self):
        vc.ensure_project_hub(PROJECT)

    def d(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        rc = dec.run(list(argv) + ["--project", PROJECT],
                     root=self.root, today=TODAY, out=out, err=err)
        return rc, out.getvalue(), err.getvalue()

    def decisions(self):
        return vc.section_bullets(self.hub.read_text(), "Key decisions", 50)


class TestAddSupersede(DecisionBase):
    def test_add_replaces_placeholder_with_exact_line(self):
        self.seed_template_hub()
        rc, out, _ = self.d("add", "chose X because Y")
        self.assertEqual(rc, 0)
        self.assertEqual(self.decisions(), [f"D1 · {TODAY} · chose X because Y"])
        text = self.hub.read_text()
        self.assertIn("## Key decisions\n- D1 ", text)
        self.assertIn("\n\n## Concepts", text)  # section spacing kept
        self.assertIn("- (none yet)", text.split("## Concepts")[1])  # other sections untouched
        self.assertIn("D1", out)

    def test_second_add_goes_on_top_and_ids_count_struck_lines(self):
        self.seed_template_hub()
        self.d("add", "A")
        self.d("add", "B", "--src", "abc123")
        self.assertEqual(self.decisions()[0], f"D2 · {TODAY} · B · src: abc123")
        self.d("supersede", "D1", "C")  # D3, strikes D1
        rc, _, _ = self.d("add", "D")
        self.assertEqual(rc, 0)
        self.assertTrue(self.decisions()[0].startswith("D4 · "))

    def test_supersede_strikes_old_and_links_new_in_one_write(self):
        self.seed_template_hub()
        self.d("add", "chose A because B")
        rc, out, _ = self.d("supersede", "D1", "chose C because D", "--src", "ff00aa")
        self.assertEqual(rc, 0)
        self.assertEqual(
            self.decisions(),
            [
                f"D2 · {TODAY} · chose C because D · src: ff00aa · replaces D1",
                f"~~D1 · {TODAY} · chose A because B~~ · replaced by D2",
            ],
        )
        snaps = vc.list_hub_snapshots(PROJECT)
        self.assertGreaterEqual(len(snaps), 2)
        before = snaps[-1].read_text()  # snapshot taken just before the supersede
        self.assertIn(f"- D1 · {TODAY} · chose A because B", before)
        self.assertNotIn("~~", before)
        self.assertIn("backup:", out)

    def test_supersede_errors_leave_hub_unchanged(self):
        self.seed_template_hub()
        self.d("add", "A")
        before = self.hub.read_text()
        rc, _, err = self.d("supersede", "D9", "X")
        self.assertEqual(rc, 2)
        self.assertIn("not found", err)
        rc, _, err = self.d("supersede", "x1", "X")
        self.assertEqual(rc, 2)
        self.assertEqual(self.hub.read_text(), before)
        self.d("supersede", "D1", "B")
        before = self.hub.read_text()
        rc, _, err = self.d("supersede", "D1", "again")
        self.assertEqual(rc, 2)
        self.assertIn("already replaced", err)
        self.assertEqual(self.hub.read_text(), before)

    def test_dry_run_writes_nothing(self):
        self.seed_template_hub()
        before = self.hub.read_bytes()
        rc, out, _ = self.d("add", "maybe", "--dry-run")
        self.assertEqual(rc, 0)
        self.assertIn("dry run", out)
        self.assertIn(f"D1 · {TODAY} · maybe", out)
        self.assertEqual(self.hub.read_bytes(), before)
        self.assertFalse((self.projects / ".history").exists())

    def test_dry_run_on_missing_hub_does_not_create_it(self):
        rc, out, _ = self.d("add", "maybe", "--dry-run")
        self.assertEqual(rc, 0)
        self.assertFalse(self.hub.exists())

    def test_input_is_cleaned_and_validated(self):
        self.seed_template_hub()
        self.assertEqual(self.d("add", "   ")[0], 2)
        self.assertEqual(self.d("add", "x" * 301)[0], 2)
        self.assertEqual(self.d("add", "ok", "--src", "a b")[0], 2)
        self.assertEqual(self.d("add", "line one\nline  two · with ~~strike~~")[0], 0)
        self.assertEqual(
            self.decisions(), [f"D1 · {TODAY} · line one line two ; with ~strike~"]
        )
        self.assertEqual(self.d("add", "x" * 300)[0], 0)  # the limit itself is allowed

    def test_missing_section_is_inserted_before_recent_sessions_and_survives_stop(self):
        self.hub.write_text(
            "# p\n\n## Open questions\n- [ ] q\n\n## Recent sessions\n- [[sessions/a]] — t\n"
        )
        rc, _, _ = self.d("add", "first")
        self.assertEqual(rc, 0)
        text = self.hub.read_text()
        self.assertLess(text.index("## Key decisions"), text.index("## Recent sessions"))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(vc.update_hub_recent_session(PROJECT, "sessions/b", "t2"), "written")
        self.assertEqual(self.decisions(), [f"D1 · {TODAY} · first"])

    def test_missing_section_without_recent_sessions_appends(self):
        self.hub.write_text("# p\n\n## Open questions\n- [ ] q\n")
        self.assertEqual(self.d("add", "first")[0], 0)
        self.assertEqual(self.decisions(), [f"D1 · {TODAY} · first"])

    def test_supersede_with_no_section_is_an_error(self):
        self.hub.write_text("# p\n")
        rc, _, err = self.d("supersede", "D1", "x")
        self.assertEqual(rc, 2)
        self.assertEqual(self.hub.read_text(), "# p\n")

    def test_backup_failure_writes_nothing(self):
        self.seed_template_hub()
        before = self.hub.read_text()
        (self.projects / ".history").write_text("not a dir")
        rc, _, err = self.d("add", "A")
        self.assertEqual(rc, 1)
        self.assertIn("back up", err)
        self.assertIn("nothing written", err)
        self.assertEqual(self.hub.read_text(), before)

    def test_write_failure_leaves_hub_and_no_temp_file(self):
        self.seed_template_hub()
        before = self.hub.read_text()
        with mock.patch.object(dec.os, "replace", side_effect=OSError("boom")):
            rc, _, err = self.d("add", "A")
        self.assertEqual(rc, 1)
        self.assertIn("hub unchanged", err)
        self.assertEqual(self.hub.read_text(), before)
        self.assertEqual([p.name for p in self.projects.glob("*.tmp")], [])

    def test_other_hub_content_is_preserved(self):
        self.hub.write_text(
            "---\nname: p\n---\n# p\n\n## Key decisions\n- hand typed decision\n\n"
            "## Concepts\n- c1\n\n## Recent sessions\n- [[sessions/a]] — t\n"
        )
        self.d("add", "new one")
        text = self.hub.read_text()
        self.assertIn("- hand typed decision", text)
        self.assertIn("## Concepts\n- c1", text)
        self.assertEqual(self.decisions()[0], f"D1 · {TODAY} · new one")


class TestCardIntegration(DecisionBase):
    def card_text(self):
        return vc.write_memory_card(self.root, session_id="s").read_text(encoding="utf-8")

    def test_card_shows_newest_live_decisions_and_hides_replaced(self):
        self.seed_template_hub()
        for t in ("A", "B", "C", "D"):
            self.d("add", t)  # D1..D4
        self.d("supersede", "D2", "E")  # D5 replaces D2
        text = self.card_text()
        self.assertIn("schema: 1", text)
        self.assertIn(f"- D5 · {TODAY} · E · replaces D2", text)
        # Stage D: a character budget decides, not "3". All four live ones fit,
        # newest first (same day -> higher id first); the replaced D2 is hidden.
        order = [text.index(f"- D{n} · ") for n in (5, 4, 3, 1)]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("D2 · ", text)
        self.assertNotIn("more not shown", text)
        self.assertNotIn("~~", text)
        self.assertNotIn("replaced by", text)
        self.assertNotIn("superseded", text)
        self.assertIn("Do not read ~/RavenVault or knowledge-graph.json unless asked.", text)
        self.assertIn("scripts/memory/memory-search.py", text)


if __name__ == "__main__":
    unittest.main()
