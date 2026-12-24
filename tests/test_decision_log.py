#!/usr/bin/env python3
"""decision.py: add / supersede one-line decisions in the hub's Key decisions."""
from __future__ import annotations

import contextlib
import io
import os
import shutil
import subprocess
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


GIT = shutil.which("git")


class TestTopicsH1(DecisionBase):
    """H1: '· topics: a, b' on hub lines, from --topic / --files / --src, never the wording."""

    def line(self, n):
        return next(r for r in dec.hub_decisions(vc.read_text_exact(self.hub)[0]) if r["id"] == n)

    def git_repo(self):
        if not GIT:
            self.skipTest("git not installed")
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t",
                   GIT_COMMITTER_EMAIL="t@e")
        run = lambda *a: subprocess.run([GIT, "-C", str(self.root), *a], check=True, env=env,  # noqa: E731
                                        capture_output=True, text=True)
        run("init", "-q")
        (self.root / "src" / "billing").mkdir(parents=True)
        (self.root / "src" / "billing" / "invoice.py").write_text("x = 1\n")
        (self.root / "src" / "orders").mkdir(parents=True)
        (self.root / "src" / "orders" / "totals.py").write_text("y = 1\n")
        run("add", "-A")
        run("commit", "-q", "-m", "c1")
        return run("rev-parse", "--short", "HEAD").stdout.strip()

    def test_topic_option_writes_the_field_after_the_text(self):
        self.seed_template_hub()
        rc, _, err = self.d("add", "round per line", "--topic", "Orders", "--topic", "api,orders",
                            "--src", "ff00aa")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.decisions()[0], f"D1 · {TODAY} · round per line · topics: orders, api · src: ff00aa")
        row = self.line(1)
        self.assertEqual((row["text"], row["topics"], row["src"]), ("round per line", ["orders", "api"], "ff00aa"))

    def test_more_than_three_topics_are_cut_to_three(self):
        self.seed_template_hub()
        self.d("add", "x", "--topic", "a,b,c,d", "--topic", "e")
        self.assertEqual(self.line(1)["topics"], ["a", "b", "c"])

    def test_files_give_topics_windows_and_relative_paths(self):
        self.seed_template_hub()
        win = str(self.root / "src" / "orders" / "totals.py").replace("/", "\\\\")
        rc, _, err = self.d("add", "x", "--files", win, "src/auth/login.py", "Makefile",
                            "C:\\\\elsewhere\\\\billing\\\\x.py")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.line(1)["topics"], ["orders", "auth"])  # outside file and Makefile: none

    def test_a_file_with_no_topic_adds_none(self):
        self.seed_template_hub()
        self.d("add", "x", "--files", "Makefile", "setup.cfg")
        self.assertEqual(self.line(1)["topics"], [])
        self.assertNotIn("topics:", vc.read_text_exact(self.hub)[0])

    def test_no_topic_line_parses_as_before(self):
        self.seed_template_hub()
        self.d("add", "plain", "--src", "zz9")
        self.assertEqual(self.decisions()[0], f"D1 · {TODAY} · plain · src: zz9")
        self.assertEqual(self.line(1)["topics"], [])

    # ── which file topics count (docs/tests are padding when they are a minority) ──
    def test_rank_topics_examples(self):
        R = dec.rank_topics
        self.assertEqual(R(["orders"] * 5 + ["tests", "docs"]), ["orders"])
        self.assertEqual(R(["orders"] + ["docs"] * 4 + ["tests"] * 3), ["docs", "tests", "orders"])
        self.assertEqual(R(["docs"]), ["docs"])
        self.assertEqual(R(["tests", "tests"]), ["tests"])
        self.assertEqual(R(["orders", "docs"]), ["orders"])            # exactly half: dropped
        self.assertEqual(R(["orders", "docs", "docs"]), ["docs", "orders"])  # more than half: kept

    def test_turn_topic_examples(self):
        T = dec.turn_topic
        self.assertEqual(T(["orders", "orders"]), ["orders"])
        self.assertEqual(T(["orders", "auth", "deploy"]), [])
        self.assertEqual(T(["orders", "docs"]), ["orders"])
        self.assertEqual(T(["docs"]), ["docs"])
        self.assertEqual(T(["docs", "tests"]), [])
        self.assertEqual(T(["orders"] + ["docs"] * 3), [])                # docs majority: two areas
        self.assertEqual(T([]), [])

    def test_files_drop_minority_docs_and_tests_but_explicit_topic_stays(self):
        self.seed_template_hub()
        files = ["src/orders/a.py", "src/orders/b.py", "src/orders/c.py", "README.md", "tests/test_a.py"]
        self.d("add", "x", "--files", *files)
        self.assertEqual(self.line(1)["topics"], ["orders"])
        self.d("add", "y", "--topic", "docs", "--files", *files)
        self.assertEqual(self.line(2)["topics"], ["docs", "orders"])
        self.d("add", "z", "--files", "README.md", "docs/guide.md")
        self.assertEqual(self.line(3)["topics"], ["docs"])

    def test_src_commit_gives_topics(self):
        sha = self.git_repo()
        self.seed_template_hub()
        rc, _, err = self.d("add", "bill monthly", "--src", sha)
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.line(1)["topics"], ["payments", "orders"])

    def test_src_commit_drops_minority_docs_and_tests(self):
        self.git_repo()
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t",
                   GIT_COMMITTER_EMAIL="t@e")
        for rel in ("src/orders/a.py", "src/orders/b.py", "src/orders/c.py", "README.md", "tests/test_a.py"):
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text("z\n")
        subprocess.run([GIT, "-C", str(self.root), "add", "-A"], check=True, env=env)
        subprocess.run([GIT, "-C", str(self.root), "commit", "-q", "-m", "c2"], check=True, env=env)
        self.assertEqual(dec.topics_for_commit("HEAD", self.root), ["orders"])

    def test_bad_commit_or_no_git_gives_no_topic_and_no_failure(self):
        self.seed_template_hub()
        rc, _, err = self.d("add", "x", "--src", "deadbeef")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.line(1)["topics"], [])
        with mock.patch.object(vc, "run", return_value=""):
            self.assertEqual(dec.topics_for_commit("abc123", self.root), [])
        self.assertEqual(dec.topics_for_commit("--all", self.root), [])

    def test_explicit_topic_wins_over_src(self):
        sha = self.git_repo()
        self.seed_template_hub()
        self.d("add", "x", "--src", sha, "--topic", "auth")
        self.assertEqual(self.line(1)["topics"], ["auth"])

    def test_supersede_keeps_old_topics_unless_new_ones_are_given(self):
        self.seed_template_hub()
        self.d("add", "A", "--topic", "orders")
        self.d("supersede", "D1", "B")
        self.assertEqual(self.line(2)["topics"], ["orders"])
        struck = self.line(1)
        self.assertTrue(struck["struck"])
        self.assertEqual(struck["topics"], ["orders"])  # the struck line keeps its field
        self.d("supersede", "D2", "C", "--topic", "billing")
        self.assertEqual(self.line(3)["topics"], ["billing"])

    def test_proposal_topics_carry_over_and_confirm_topic_replaces_them(self):
        self.seed_template_hub()
        self.d("propose", "keep cents", "--topic", "orders")
        self.d("propose", "use oauth", "--files", "src/auth/login.py")
        rows = {r["id"]: r for r in dec.hub_proposals(vc.read_text_exact(self.hub)[0])}
        self.assertEqual((rows[1]["topics"], rows[2]["topics"]), (["orders"], ["auth"]))
        self.assertIn("keep cents · topics: orders · via: agent", vc.read_text_exact(self.hub)[0])
        self.d("confirm", "P1")
        self.assertEqual(self.line(1)["topics"], ["orders"])
        self.d("confirm", "P2", "--topic", "security")
        self.assertEqual(self.line(2)["topics"], ["security"])

    def test_note_has_topics_and_a_concept_link_per_topic(self):
        self.seed_template_hub()
        self.d("add", "round per line", "--topic", "orders,api")
        note = (self.notes / f"{PROJECT}-D1.md").read_text(encoding="utf-8")
        self.assertIn("\ntopics: [orders, api]\n", note)
        self.assertIn(f"Topic: [[concepts/{PROJECT}-orders]]", note)
        self.assertIn(f"Topic: [[concepts/{PROJECT}-api]]", note)
        self.d("add", "no topic")
        self.assertNotIn("topics", (self.notes / f"{PROJECT}-D2.md").read_text(encoding="utf-8"))

    def test_infer_topics_dry_run_then_write_never_overwriting(self):
        sha = self.git_repo()
        self.hub.write_text(
            "## Key decisions\n"
            f"- D4 · 2026-01-04 · has topic · topics: auth · src: {sha}\n"
            f"- D3 · 2026-01-03 · needs topic · src: {sha} · replaces D1\n"
            "- D2 · 2026-01-02 · no src\n"
            f"- ~~D1 · 2026-01-01 · old one · src: {sha}~~ · replaced by D3\n"
            "- hand typed\n\n## Recent sessions\n- s\n", encoding="utf-8")
        before = self.hub.read_bytes()
        rc, out, err = self.d("export", "--infer-topics", "--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertIn("2 line(s) get topics", out)
        self.assertIn(f"+ - D3 · 2026-01-03 · needs topic · topics: payments, orders · src: {sha} · replaces D1", out)
        self.assertIn(f"+ - ~~D1 · 2026-01-01 · old one · topics: payments, orders · src: {sha}~~ · replaced by D3", out)
        self.assertEqual(self.hub.read_bytes(), before)
        rc, out, err = self.d("export", "--infer-topics")
        self.assertEqual(rc, 0, err)
        rows = {r["id"]: r for r in dec.hub_decisions(vc.read_text_exact(self.hub)[0])}
        self.assertEqual(rows[4]["topics"], ["auth"])               # never overwritten
        self.assertEqual(rows[3]["topics"], ["payments", "orders"])
        self.assertEqual(rows[2]["topics"], [])                     # no src: left alone
        self.assertEqual((rows[3]["replaces"], rows[1]["replaced_by"]), (1, 3))
        self.assertIn("- hand typed", vc.read_text_exact(self.hub)[0])
        self.assertIn("topics: [payments, orders]", (self.notes / f"{PROJECT}-D3.md").read_text(encoding="utf-8"))
        rc, out, _ = self.d("export", "--infer-topics")            # again: nothing to do
        self.assertIn("0 line(s) get topics", out)

    def test_infer_topics_refuses_all_projects(self):
        out, err = io.StringIO(), io.StringIO()
        rc = dec.run(["export", "--infer-topics", "--all-projects"], root=self.root, out=out, err=err)
        self.assertEqual(rc, 2)
        self.assertIn("one project", err.getvalue())

class TestQuestions(DecisionBase):
    """decision.py question / answer: open questions under '## Open questions'."""

    def text(self):
        return vc.read_text_exact(self.hub)[0]

    def test_question_is_added_under_open_questions(self):
        self.seed_template_hub()
        rc, out, err = self.d("question", "Do refunds go to store credit or the card?")
        self.assertEqual(rc, 0, err)
        self.assertEqual(vc.section_bullets(self.text(), "Open questions", 10),
                         [f"[ ] Q1 · {TODAY} · Do refunds go to store credit or the card?"])
        self.d("question", "Which carrier for EU?")
        self.assertEqual([r["id"] for r in dec.hub_questions(self.text())], [1, 2])

    def test_same_open_question_is_not_added_twice(self):
        self.seed_template_hub()
        self.d("question", "Which carrier for EU?")
        rc, out, _ = self.d("question", "which carrier, for EU")
        self.assertEqual(rc, 0)
        self.assertIn("already open as Q1", out)
        self.assertEqual(len(dec.hub_questions(self.text())), 1)

    def test_hand_typed_questions_stay_and_ids_continue(self):
        self.hub.write_text("## Open questions\n- [ ] hand typed one?\n- [x] Q4 · 2026-01-01 · old? · answered 2026-01-02\n\n"
                            "## Key decisions\n- (none yet)\n", encoding="utf-8")
        self.d("question", "new one?")
        bullets = vc.section_bullets(self.text(), "Open questions", 10)
        self.assertEqual(bullets[0], "[ ] hand typed one?")
        self.assertEqual(bullets[-1], f"[ ] Q5 · {TODAY} · new one?")

    def test_missing_section_is_created_before_key_decisions(self):
        self.hub.write_text("# hub\n\n## Key decisions\n- D1 · 2026-01-01 · a\n", encoding="utf-8")
        self.d("question", "why?")
        t = self.text()
        self.assertLess(t.index("## Open questions"), t.index("## Key decisions"))

    def test_answer_marks_it_answered_and_the_card_hides_it(self):
        self.seed_template_hub()
        self.d("question", "Which carrier for EU?")
        rc, out, err = self.d("answer", "Q1")
        self.assertEqual(rc, 0, err)
        self.assertIn(f"- [x] Q1 · {TODAY} · Which carrier for EU? · answered {TODAY}", self.text())
        row = dec.hub_questions(self.text())[0]
        self.assertEqual((row["answered"], row["answered_on"], row["decision"]), (True, TODAY, None))
        card = vc.write_memory_card(self.root).read_text(encoding="utf-8")
        self.assertNotIn("Which carrier", card)

    def test_answer_with_decision_records_both_in_one_write(self):
        self.seed_template_hub()
        self.d("question", "Do refunds go to store credit or the card?")
        before = len(vc.list_hub_snapshots(PROJECT))
        rc, out, err = self.d("answer", "Q1", "--decision", "Refunds go back to the card", "--topic", "payments")
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(vc.list_hub_snapshots(PROJECT)) - before, 1)   # one hub write
        t = self.text()
        self.assertIn(f"· answered {TODAY} · D1", t)
        self.assertIn(f"- D1 · {TODAY} · Refunds go back to the card · topics: payments", t)
        self.assertEqual(dec.hub_questions(t)[0]["decision"], 1)
        self.assertTrue((self.notes / f"{PROJECT}-D1.md").is_file())

    def test_answer_errors(self):
        self.seed_template_hub()
        self.d("question", "q?")
        self.d("answer", "Q1")
        for argv in (("answer", "Q1"), ("answer", "Q9"), ("answer", "P1")):
            rc, _, err = self.d(*argv)
            self.assertEqual(rc, 2, argv)

    def test_question_text_is_masked(self):
        self.seed_template_hub()
        self.d("question", "rotate AKIAABCDEFGHIJKLMNOP now?")
        self.assertNotIn("AKIAABCDEFGHIJKLMNOP", self.text())
        self.assertIn("[REDACTED", self.text())

    def test_card_shows_open_q_lines(self):
        self.seed_template_hub()
        self.d("question", "Which carrier for EU?")
        card = vc.write_memory_card(self.root).read_text(encoding="utf-8")
        self.assertIn(f"- [ ] Q1 · {TODAY} · Which carrier for EU?", card)
        self.assertIn('decision.py question "<text>"', card)
        self.assertIn('answer Q<n> [--decision "<text>"]', card)


class TestSupersedeSeveral(DecisionBase):
    """One decision can replace several in one hub write."""

    def rows(self):
        return {r["id"]: r for r in dec.hub_decisions(vc.read_text_exact(self.hub)[0])}

    def seed(self):
        self.seed_template_hub()
        self.d("add", "prices in integer cents", "--topic", "orders")
        self.d("add", "round per line", "--topic", "orders,api")
        self.d("add", "unrelated")

    def test_supersede_two_at_once(self):
        self.seed()
        before = len(vc.list_hub_snapshots(PROJECT))
        rc, out, err = self.d("supersede", "D1,D2", "float dollars, round once")
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(vc.list_hub_snapshots(PROJECT)) - before, 1)
        rows = self.rows()
        self.assertEqual(rows[4]["replaces_all"], [1, 2])
        self.assertEqual(rows[4]["replaces"], 1)
        self.assertEqual(rows[4]["topics"], ["orders", "api"])      # union of the old topics
        self.assertEqual((rows[1]["replaced_by"], rows[2]["replaced_by"]), (4, 4))
        self.assertFalse(rows[3]["struck"])
        self.assertIn(f"- D4 · {TODAY} · float dollars, round once · topics: orders, api · replaces D1, D2",
                      vc.read_text_exact(self.hub)[0])
        self.assertIn("~~D1 · ", out)
        self.assertIn("~~D2 · ", out)
        note = (self.notes / f"{PROJECT}-D4.md").read_text(encoding="utf-8")
        self.assertIn("replaces: D1, D2", note)
        self.assertIn(f"Replaces [[decisions/{PROJECT}-D1]]", note)
        self.assertIn(f"Replaces [[decisions/{PROJECT}-D2]]", note)

    def test_confirm_supersedes_two(self):
        self.seed()
        self.d("propose", "one rule for money")
        rc, _, err = self.d("confirm", "P1", "--supersedes", "D1, D2")
        self.assertEqual(rc, 0, err)
        rows = self.rows()
        self.assertEqual(rows[4]["replaces_all"], [1, 2])
        self.assertTrue(rows[1]["struck"] and rows[2]["struck"])

    def test_one_bad_id_changes_nothing(self):
        self.seed()
        self.d("supersede", "D3", "x")                    # D3 replaced by D4
        before = self.hub.read_bytes()
        for ids in ("D1,D3", "D1,D9", "D1,P2", ""):
            rc, _, _ = self.d("supersede", ids, "y")
            self.assertEqual(rc, 2, ids)
        self.assertEqual(self.hub.read_bytes(), before)

    def test_single_id_line_is_unchanged(self):
        self.seed()
        self.d("supersede", "D2", "z")
        self.assertIn(f"· replaces D2", vc.read_text_exact(self.hub)[0])
        self.assertEqual(self.rows()[4]["replaces_all"], [2])


if __name__ == "__main__":
    unittest.main()
