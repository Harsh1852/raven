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
        self.notes = Path(self._td.name) / "decisions"
        for p in (
            mock.patch.object(vc, "PROJECTS", self.projects),
            mock.patch.object(vc, "DECISIONS", self.notes),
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


class TestHubEncoding(DecisionBase):
    """Hubs written with the Windows default encoding (1252, CRLF) are kept that way."""

    RAW = (b"# p \x97 notes\r\n\r\n## Key decisions\r\n- (none yet)\r\n\r\n"
           b"## Recent sessions\r\n- [[sessions/a]] \x97 10:00\r\n")

    def test_add_keeps_1252_and_crlf_and_every_other_byte(self):
        self.hub.write_bytes(self.RAW)
        rc, _, err = self.d("add", "use postgres")
        self.assertEqual(rc, 0, err)
        expected = self.RAW.replace(b"- (none yet)", b"- D1 \xb7 " + TODAY.encode() + b" \xb7 use postgres")
        self.assertEqual(self.hub.read_bytes(), expected)

    def test_text_the_1252_hub_cannot_hold_leaves_it_unchanged(self):
        self.hub.write_bytes(self.RAW)
        rc, _, err = self.d("add", "ship it \u2705")
        self.assertEqual(rc, 1)
        self.assertIn("hub unchanged", err)
        self.assertEqual(self.hub.read_bytes(), self.RAW)

    def test_utf8_hub_stays_utf8(self):
        self.hub.write_bytes("# p · dot\n\n## Key decisions\n- (none yet)\n".encode("utf-8"))
        self.d("add", "café")
        self.assertIn(f"- D1 · {TODAY} · café".encode("utf-8"), self.hub.read_bytes())


class TestDecisionNotes(DecisionBase):
    """Every numbered hub line also lands as decisions/<project>-D<n>.md."""

    def note(self, n, project=PROJECT):
        return self.notes / f"{project}-D{n}.md"

    def meta(self, n, project=PROJECT):
        return vc.parse_frontmatter(self.note(n, project).read_text(encoding="utf-8"))[0]

    def test_add_writes_a_live_note_linked_to_the_hub(self):
        self.seed_template_hub()
        rc, out, err = self.d("add", "chose X because Y", "--src", "abc123")
        self.assertEqual(rc, 0, err)
        meta = self.meta(1)
        self.assertEqual(meta["type"], "decision")
        self.assertEqual(meta["id"], "D1")
        self.assertEqual(meta["status"], "live")
        self.assertEqual(meta["project"], PROJECT)
        self.assertEqual(meta["src"], "abc123")
        self.assertEqual(meta["title"], "chose X because Y")
        self.assertEqual(meta["source"], dec.NOTE_SOURCE)
        self.assertIn(f"[[projects/{PROJECT}]]", self.note(1).read_text(encoding="utf-8"))
        self.assertIn("decision notes: wrote 1", out)

    def test_supersede_links_new_to_old_and_marks_old_replaced(self):
        self.seed_template_hub()
        self.d("add", "chose redis")
        rc, _, err = self.d("supersede", "D1", "chose sqlite")
        self.assertEqual(rc, 0, err)
        new, old = self.meta(2), self.meta(1)
        self.assertEqual((new["status"], new["replaces"]), ("live", "D1"))
        self.assertEqual((old["status"], old["replaced_by"]), ("replaced", "D2"))
        self.assertIn(f"Replaces [[decisions/{PROJECT}-D1]]", self.note(2).read_text(encoding="utf-8"))
        # only the newer note links, so the graph draws one edge per replacement
        self.assertNotIn("[[decisions/", self.note(1).read_text(encoding="utf-8"))

    def test_dry_run_writes_no_notes(self):
        self.seed_template_hub()
        rc, out, _ = self.d("add", "A", "--dry-run")
        self.assertEqual(rc, 0)
        self.assertIn("decision notes: would write 1", out)
        self.assertFalse(self.notes.exists())

    def test_text_with_colons_and_quotes_round_trips(self):
        self.seed_template_hub()
        self.d("add", "cron runs at 02:00 UTC: nightly job")
        text = self.note(1).read_text(encoding="utf-8")
        # quoted, so the ': ' inside stays valid YAML for Obsidian
        self.assertIn('title: "cron runs at 02:00 UTC: nightly job"', text)
        meta = self.meta(1)
        self.assertEqual(meta["title"], "cron runs at 02:00 UTC: nightly job")
        self.assertEqual(meta["name"], "D1 · cron runs at 02:00 UTC: nightly job")

    def test_note_failure_keeps_hub_and_says_to_export(self):
        self.seed_template_hub()
        with mock.patch.object(dec, "sync_notes", side_effect=OSError("disk full")):
            rc, _, err = self.d("add", "A")
        self.assertEqual(rc, 0)
        self.assertEqual(self.decisions()[0], f"D1 · {TODAY} · A")
        self.assertIn("hub updated, but decision notes were not", err)
        self.assertIn(f"decision.py export --project {PROJECT}", err)

    def test_export_backfills_and_is_idempotent(self):
        self.hub.write_text(
            "# p\n\n## Key decisions\n"
            f"- D2 · {TODAY} · B · replaces D1\n"
            f"- ~~D1 · {TODAY} · A~~ · replaced by D2\n"
            "- hand typed decision\n\n## Concepts\n"
        )
        rc, out, _ = self.d("export")
        self.assertEqual(rc, 0)
        self.assertIn("wrote 2, unchanged 0", out)
        self.assertEqual(sorted(p.name for p in self.notes.iterdir()), [f"{PROJECT}-D1.md", f"{PROJECT}-D2.md"])
        rc, out, _ = self.d("export")
        self.assertIn("wrote 0, unchanged 2", out)

    def test_export_reports_orphans_and_never_deletes_them(self):
        self.hub.write_text(f"# p\n\n## Key decisions\n- D1 · {TODAY} · A\n")
        self.notes.mkdir()
        (self.notes / f"{PROJECT}-D9.md").write_text("old")
        (self.notes / f"{PROJECT}-extra-D5.md").write_text("another project's note")
        _, out, _ = self.d("export")
        self.assertIn("1 note(s) have no line in the hub", out)
        self.assertIn(f"{PROJECT}-D9.md", out)
        self.assertNotIn(f"{PROJECT}-extra-D5.md", out)
        self.assertTrue((self.notes / f"{PROJECT}-D9.md").exists())

    def test_export_all_projects_and_missing_hub(self):
        (self.projects / "a.md").write_text(f"# a\n\n## Key decisions\n- D1 · {TODAY} · A\n")
        (self.projects / "b.md").write_text("# b\n")
        out, err = io.StringIO(), io.StringIO()
        rc = dec.run(["export", "--all-projects"], root=self.root, out=out, err=err)
        self.assertEqual(rc, 0, err.getvalue())
        self.assertTrue((self.notes / "a-D1.md").exists())
        rc = dec.run(["export", "--project", "nope"], root=self.root, out=out, err=err)
        self.assertEqual(rc, 2)

    def test_export_reads_a_hub_with_windows_1252_bytes(self):
        self.hub.write_bytes(
            b"# p \x97 old dash\n\n## Key decisions\n- D1 \xc2\xb7 " + TODAY.encode() + b" \xc2\xb7 A\n"
        )
        rc, out, err = self.d("export")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("cannot read", err)

    def test_notes_are_utf8_even_from_a_windows_1252_hub_and_rerun_is_unchanged(self):
        self.hub.write_bytes(b"# p\r\n\r\n## Key decisions\r\n- D1 \xb7 " + TODAY.encode() + b" \xb7 caf\xe9 menu\r\n")
        rc, out, err = self.d("export")
        self.assertEqual(rc, 0, err)
        raw = self.note(1).read_bytes()
        self.assertIn("name: \"D1 · café menu\"".encode("utf-8"), raw)
        _, out, _ = self.d("export")
        self.assertIn("wrote 0, unchanged 1", out)

    def test_note_text_is_secret_masked(self):
        self.hub.write_text(
            f"# p\n\n## Key decisions\n- D1 · {TODAY} · key is AKIAABCDEFGHIJKLMNOP for the bucket\n"
        )
        self.d("export")
        text = self.note(1).read_text(encoding="utf-8")
        self.assertNotIn("AKIAABCDEFGHIJKLMNOP", text)
        self.assertIn("[REDACTED", text)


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
        # H0: everything fits, so all four live ones are shown in full,
        # newest first (same day -> higher id first); the replaced D2 is hidden.
        order = [text.index(f"- D{n} · ") for n in (5, 4, 3, 1)]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("D2 · ", text)
        self.assertNotIn("more not shown", text)
        self.assertNotIn("~~", text)
        self.assertNotIn("replaced by", text)
        self.assertNotIn("superseded", text)
        self.assertIn("Do not read ~/RavenVault or knowledge-graph.json unless asked.", text)
        self.assertIn('decision.py show D<n> (or memory-search.py "<words>")', text)
        self.assertIn(f'"{vc._card_scripts_dir()}/<script>"', text)
        self.assertIn("4 live, all in full", text)


class TestShow(DecisionBase):
    """H0: `show` prints full hub lines, read-only and masked."""

    def seed(self):
        self.seed_template_hub()
        for t in ("first choice", "second choice", "third choice"):
            self.d("add", t)                      # D1..D3
        self.d("supersede", "D1", "replacement")  # D4 replaces D1

    def test_show_one_and_several_ids_in_the_order_asked(self):
        self.seed()
        before = self.hub.read_bytes()
        rc, out, err = self.d("show", "D3", "D4")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.splitlines(), [
            f"- D3 · {TODAY} · third choice",
            f"- D4 · {TODAY} · replacement · replaces D1",
        ])
        self.assertEqual(self.hub.read_bytes(), before)  # read-only

    def test_show_works_for_a_replaced_id(self):
        self.seed()
        rc, out, _ = self.d("show", "d1")
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), f"- ~~D1 · {TODAY} · first choice~~ · replaced by D4")

    def test_show_all_prints_every_line_with_hand_typed_ones(self):
        self.seed()
        self.hub.write_text(self.hub.read_text().replace(
            "## Key decisions\n", "## Key decisions\n- hand typed rule\n"))
        rc, out, _ = self.d("show", "--all")
        self.assertEqual(rc, 0)
        lines = out.splitlines()
        self.assertEqual(len(lines), 5)
        self.assertIn("- hand typed rule", lines)
        self.assertIn(f"- ~~D1 · {TODAY} · first choice~~ · replaced by D4", lines)

    def test_show_masks_secrets(self):
        self.hub.write_text("## Key decisions\n- D1 · 2026-01-01 · use AKIAABCDEFGHIJKLMNOP for uploads\n")
        rc, out, _ = self.d("show", "D1")
        self.assertEqual(rc, 0)
        self.assertNotIn("AKIAABCDEFGHIJKLMNOP", out)
        self.assertIn("[REDACTED", out)

    def test_show_without_redactor_prints_nothing(self):
        self.seed()
        with mock.patch.object(vc, "_load_redactor", return_value=None):
            rc, out, err = self.d("show", "D2")
        self.assertEqual(rc, 1)
        self.assertEqual(out, "")
        self.assertIn("redaction unavailable", err)

    def test_unknown_id_exits_2_and_still_prints_the_known_ones(self):
        self.seed()
        rc, out, err = self.d("show", "D2", "D99")
        self.assertEqual(rc, 2)
        self.assertIn("D2 · ", out)
        self.assertIn("D99", err)

    def test_bad_input_exits_2(self):
        self.seed()
        for argv in (("show",), ("show", "P1"), ("show", "D1", "--all")):
            rc, _, _ = self.d(*argv)
            self.assertEqual(rc, 2, argv)

    def test_no_hub_exits_2(self):
        rc, _, err = self.d("show", "D1")
        self.assertEqual(rc, 2)
        self.assertIn("no hub", err)

    def test_older_decisions_heading(self):
        self.hub.write_text("## Decisions\n- D2 · 2026-01-02 · newer\n- D1 · 2026-01-01 · older\n")
        rc, out, _ = self.d("show", "D1")
        self.assertEqual((rc, out.strip()), (0, "- D1 · 2026-01-01 · older"))

    def test_card_points_at_show_for_shortened_decisions(self):
        self.seed_template_hub()
        long = "keep " + "the audit trail for every export " * 3
        for i in range(60):
            self.d("add", f"{long.strip()} {i}"[:300])
        card = vc.write_memory_card(self.root).read_text(encoding="utf-8")
        self.assertIn("(full text: decision.py show D<n>)", card)


if __name__ == "__main__":
    unittest.main()
