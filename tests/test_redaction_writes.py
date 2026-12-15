#!/usr/bin/env python3
"""Secret redaction before memory writes: hub line, card, session note, decision text."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "memory"))
sys.path.insert(0, str(ROOT / "tests"))

import vault_common as vc  # noqa: E402
from test_decision_log import DecisionBase, PROJECT, TODAY  # noqa: E402

SECRET = "sk-" + "A" * 24
TOKEN = "ghp_" + "B" * 36


def capture_stderr():
    return contextlib.redirect_stderr(io.StringIO())


class TestRedactForWrite(unittest.TestCase):
    def test_clean_text_is_unchanged_and_silent(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(vc.redact_for_write("plain note\n", "session note"), "plain note\n")
        self.assertEqual(err.getvalue(), "")

    def test_masks_and_prints_labels_and_counts_only(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            out = vc.redact_for_write(f"a {SECRET} b {TOKEN} c {SECRET}\n", "session note")
        self.assertEqual(
            out,
            "a [REDACTED:OpenAI API Key] b [REDACTED:GitHub Personal Token] c [REDACTED:OpenAI API Key]\n",
        )
        line = err.getvalue()
        self.assertIn("session note: masked 3 value(s) (OpenAI API Key x2, GitHub Personal Token x1)", line)
        self.assertNotIn(SECRET, line)
        self.assertNotIn(TOKEN, line)

    def test_unavailable_redactor_returns_none_with_a_visible_line(self):
        err = io.StringIO()
        with mock.patch.object(vc, "_load_redactor", return_value=None), contextlib.redirect_stderr(err):
            self.assertIsNone(vc.redact_for_write("x", "session note"))
        self.assertIn("session note: NOT written", err.getvalue())

    def test_real_module_loads_from_the_guards_folder(self):
        self.assertTrue(vc._SECRET_PATTERNS_PATH.is_file())
        self.assertIsNotNone(vc._load_redactor())


class RedactionBase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        self.projects = self.tmp / "projects"
        self.projects.mkdir()
        self.root = self.tmp / "repo"
        (self.root / ".raven").mkdir(parents=True)
        (self.root / ".raven" / "manifest.json").write_text(f'{{"project": "{PROJECT}"}}')
        self.hub = self.projects / f"{PROJECT}.md"
        for p in (
            mock.patch.object(vc, "PROJECTS", self.projects),
            mock.patch.object(vc, "ensure_dirs"),  # never touch the real ~/RavenVault
        ):
            p.start()
            self.addCleanup(p.stop)


class TestHubLine(RedactionBase):
    def test_summary_line_is_masked_in_the_hub(self):
        vc.ensure_project_hub(PROJECT)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            status = vc.update_hub_recent_session(PROJECT, "sessions/x", f"key {SECRET}")
        self.assertEqual(status, "written")
        text = self.hub.read_text()
        self.assertIn("[REDACTED:OpenAI API Key]", text)
        self.assertNotIn(SECRET, text)
        self.assertIn("hub recent-sessions line: masked 1 value(s)", err.getvalue())
        self.assertNotIn(SECRET, err.getvalue())

    def test_no_redactor_means_no_hub_write(self):
        vc.ensure_project_hub(PROJECT)
        before = self.hub.read_text()
        with mock.patch.object(vc, "_load_redactor", return_value=None), capture_stderr():
            status = vc.update_hub_recent_session(PROJECT, "sessions/x", "t")
        self.assertEqual(status, "skipped-no-redactor")
        self.assertEqual(self.hub.read_text(), before)


class TestCard(RedactionBase):
    def clean_card(self):
        self.hub.write_text("## Open questions\n- [ ] ship it?\n## Key decisions\n- D1 · ok\n")
        return vc.write_memory_card(self.root)

    def test_secret_in_hub_blocks_the_card_and_keeps_the_old_one(self):
        card = self.clean_card()
        old = card.read_bytes()
        self.hub.write_text(f"## Open questions\n- [ ] rotate {SECRET} now\n## Key decisions\n- D1 · ok\n")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(vc.CardWriteBlocked) as cm:
            vc.write_memory_card(self.root)
        self.assertEqual(card.read_bytes(), old)
        self.assertFalse(card.with_name("CARD.md.tmp").exists())
        msg = err.getvalue()
        self.assertIn("memory card NOT written", msg)
        self.assertIn("OpenAI API Key x1", msg)
        self.assertIn(str(self.hub), msg)
        self.assertNotIn(SECRET, msg)
        self.assertNotIn(SECRET, str(cm.exception))

    def test_secret_in_decision_line_blocks_the_card_too(self):
        self.hub.write_text(f"## Key decisions\n- D1 · use {TOKEN}\n")
        with capture_stderr(), self.assertRaises(vc.CardWriteBlocked):
            vc.write_memory_card(self.root)
        self.assertFalse(vc.memory_card_path(self.root).exists())

    def test_clean_hub_still_writes_and_is_silent(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            card = self.clean_card()
        self.assertTrue(card.is_file())
        self.assertEqual(err.getvalue(), "")

    def test_no_redactor_means_no_card(self):
        self.hub.write_text("## Open questions\n- [ ] q\n")
        with mock.patch.object(vc, "_load_redactor", return_value=None), capture_stderr():
            with self.assertRaises(vc.CardWriteBlocked):
                vc.write_memory_card(self.root)
        self.assertFalse(vc.memory_card_path(self.root).exists())


def load_obsidian_log():
    path = ROOT / "scripts" / "memory" / "obsidian-log.py"
    spec = importlib.util.spec_from_file_location("obsidian_log_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestSessionNote(RedactionBase):
    def run_main(self, redactor_missing=False):
        mod = load_obsidian_log()
        sessions = self.tmp / "sessions"
        sessions.mkdir()

        def fake_run(cmd, **kw):
            return f"abc1234 rotate {TOKEN}" if cmd[:2] == ["git", "log"] else ""

        patches = [
            mock.patch.object(mod, "SESSIONS", sessions),
            mock.patch.object(mod, "RAW_SESSIONS", self.tmp / "raw"),
            mock.patch.object(mod, "get_project", return_value=PROJECT),
            mock.patch.object(mod, "run", side_effect=fake_run),
            mock.patch.object(mod, "ai_summary", return_value=f"• leaked {SECRET} in a log"),
            mock.patch.object(mod, "ensure_dirs"),
            mock.patch.object(mod, "ensure_project_hub"),
            mock.patch.object(mod, "update_hub_recent_session"),
            mock.patch.object(mod, "rebuild_index"),
            mock.patch.object(mod, "write_memory_card"),
            mock.patch.object(mod, "maybe_rotate_sessions"),
            mock.patch.object(mod.subprocess, "Popen"),
            mock.patch.object(sys, "stdin", io.StringIO("{}")),
        ]
        if redactor_missing:
            patches.append(mock.patch.object(vc, "_load_redactor", return_value=None))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            mod.main()
        return sessions, out.getvalue(), err.getvalue()

    def test_note_is_written_with_secrets_masked(self):
        sessions, out, err = self.run_main()
        notes = list(sessions.glob("*.md"))
        self.assertEqual(len(notes), 1)
        text = notes[0].read_text()
        self.assertIn("[REDACTED:OpenAI API Key]", text)
        self.assertIn("[REDACTED:GitHub Personal Token]", text)
        self.assertNotIn(SECRET, text)
        self.assertNotIn(TOKEN, text)
        self.assertIn("### AI Summary", text)  # the rest of the note is intact
        self.assertIn("session note: masked 2 value(s)", err)
        self.assertNotIn(SECRET, err + out)
        self.assertNotIn(TOKEN, err + out)
        self.assertIn("Session logged", out)

    def test_no_redactor_means_no_note(self):
        sessions, out, err = self.run_main(redactor_missing=True)
        self.assertEqual(list(sessions.glob("*.md")), [])
        self.assertIn("session note: NOT written", err)
        self.assertIn("Session note NOT written", out)
        self.assertNotIn("Session logged", out)


class TestDecisionText(DecisionBase):
    def test_secret_in_decision_is_masked_everywhere(self):
        self.seed_template_hub()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc, out, derr = self.d("add", f"use {SECRET} for staging")
        self.assertEqual(rc, 0)
        self.assertEqual(
            self.decisions(),
            [f"D1 · {TODAY} · use [REDACTED:OpenAI API Key] for staging"],
        )
        self.assertNotIn(SECRET, self.hub.read_text())
        self.assertIn("[REDACTED:OpenAI API Key]", out)
        for stream in (out, derr, err.getvalue()):
            self.assertNotIn(SECRET, stream)
        self.assertIn("decision text: masked 1 value(s) (OpenAI API Key x1)", err.getvalue())

    def test_supersede_text_is_masked_too(self):
        self.seed_template_hub()
        self.d("add", "first")
        with capture_stderr():
            rc, _, _ = self.d("supersede", "D1", f"now {TOKEN}")
        self.assertEqual(rc, 0)
        self.assertNotIn(TOKEN, self.hub.read_text())
        self.assertIn("[REDACTED:GitHub Personal Token]", self.hub.read_text())

    def test_dry_run_shows_masked_text(self):
        self.seed_template_hub()
        with capture_stderr():
            rc, out, _ = self.d("add", f"x {SECRET}", "--dry-run")
        self.assertEqual(rc, 0)
        self.assertNotIn(SECRET, out)
        self.assertIn("[REDACTED:OpenAI API Key]", out)

    def test_no_redactor_means_exit_1_and_no_write(self):
        self.seed_template_hub()
        before = self.hub.read_text()
        with mock.patch.object(vc, "_load_redactor", return_value=None), capture_stderr():
            rc, _, err = self.d("add", "anything")
        self.assertEqual(rc, 1)
        self.assertIn("nothing written", err)
        self.assertEqual(self.hub.read_text(), before)


if __name__ == "__main__":
    unittest.main()
