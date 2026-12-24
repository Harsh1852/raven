#!/usr/bin/env python3
"""knowledge-extract.py + topics.py: concepts from the files any session wrote. Throwaway vault only."""
from __future__ import annotations

import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "memory"))

import topics  # noqa: E402
import vault_common as vc  # noqa: E402

_spec = importlib.util.spec_from_file_location("knowledge_extract", ROOT / "scripts" / "memory" / "knowledge-extract.py")
kx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(kx)

PROJECT = "shop-api"
REPO = "/work/shop-api"


def entry(*files, extra=""):
    lines = ["", "---", "## Session Entry — 10:00", "**Tools:** 9", ""]
    if files:
        lines += ["### Top files"] + [f"- `{f}`" for f in files] + [""]
    return "\n".join(lines) + extra + "\n"


class TestTopics(unittest.TestCase):
    def rel(self, raw, root=REPO, project=PROJECT):
        return topics.relative_path(raw, root, project)

    def test_absolute_posix_and_windows_paths_become_relative(self):
        self.assertEqual(self.rel("/work/shop-api/src/auth/login.py"), "src/auth/login.py")
        win_root = r"C:\Users\me\Documents\shop-api"
        self.assertEqual(
            self.rel(r"c:\users\ME\documents\Shop-Api\src\db\models.py", root=win_root), "src/db/models.py"
        )

    def test_folders_above_the_project_never_count(self):
        self.assertIsNone(self.rel("/home/me/other-repo/src/auth/login.py"))
        # a different root, but the path still sits under a folder named like the project
        self.assertEqual(self.rel("/elsewhere/shop-api/src/orders/x.py", root="/nope"), "src/orders/x.py")
        self.assertIsNone(self.rel("/work/shop-api", root=REPO))

    def test_keywords_and_folder_fallback(self):
        cases = {
            "src/auth/oauth_callback.py": "auth",
            "src/db/migrations/0042_orders_view.sql": "database",
            "src/api/routes/orders.py": "api",
            "web/src/pages/CheckoutPage.tsx": "ui",
            "src/billing/StripeWebhook.ts": "payments",
            ".github/workflows/ci.yml": "ci",
            "docker-compose.yml": "deploy",
            "tests/test_login.py": "auth",
            "tests/test_totals.py": "tests",
            "src/orders/totals.py": "orders",
            "src/main/java/com/acme/Inventory.java": "acme",
            "README.md": "docs",
        }
        for rel, topic in cases.items():
            self.assertEqual(topics.topic_for(rel), topic, rel)

    def test_tool_files_and_unclear_files_get_no_topic(self):
        for rel in (".raven/manifest.json", ".claude/settings.json", "CLAUDE.md", "package-lock.json",
                    "node_modules/x/index.js", "dist/app.min.js", "setup.py", "src/utils/strings.py"):
            self.assertIsNone(topics.topic_for(rel), rel)

    def test_keywords_are_whole_tokens(self):
        self.assertIsNone(topics.topic_for("processor.py"))       # 'sso' inside a word
        self.assertEqual(topics.topic_for("src/payment_processor.py"), "payments")


class ExtractBase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        v = Path(self._td.name)
        self.sessions, self.concepts, self.projects = v / "sessions", v / "concepts", v / "projects"
        for d in (self.sessions, self.projects):
            d.mkdir()
        for name, val in (("SESSIONS", self.sessions), ("CONCEPTS", self.concepts), ("PROJECTS", self.projects),
                          ("DECISIONS", v / "decisions")):  # knowledge-extract also syncs decision notes
            p = mock.patch.object(vc, name, val)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(vc, "ensure_dirs")  # never touch the real ~/RavenVault
        p.start()
        self.addCleanup(p.stop)

    def session(self, date, *entries_text, project=PROJECT):
        path = self.sessions / f"{date}-{project}.md"
        path.write_text("---\ntype: session\n---\n" + "".join(entries_text), encoding="utf-8")
        return path

    def run_kx(self, project=PROJECT, root=REPO, dry_run=False):
        out = io.StringIO()
        n = kx.run(project, root, dry_run=dry_run, out=out)
        return n, out.getvalue()

    def concept(self, topic, project=PROJECT):
        return self.concepts / f"{project}-{topic}.md"

    def hub(self, project=PROJECT):
        return self.projects / f"{project}.md"


class TestExtract(ExtractBase):
    def test_app_session_gives_concepts_for_its_areas_only(self):
        self.session("2026-12-22", entry(
            f"{REPO}/src/auth/login.py", f"{REPO}/src/auth/oauth_callback.py",
            f"{REPO}/src/db/migrations/0042_orders.sql", f"{REPO}/src/db/schema.sql",
            f"{REPO}/src/api/routes/orders.py", f"{REPO}/src/api/routes/users.py",
            f"{REPO}/web/src/pages/Checkout.tsx", f"{REPO}/web/src/components/Cart.tsx",
            f"{REPO}/.raven/manifest.json", f"{REPO}/CLAUDE.md",
        ))
        n, out = self.run_kx()
        self.assertEqual(n, 4, out)
        self.assertEqual(
            sorted(p.name for p in self.concepts.iterdir()),
            [f"{PROJECT}-{t}.md" for t in ("api", "auth", "database", "ui")],
        )
        meta = vc.parse_frontmatter(self.concept("auth").read_text(encoding="utf-8"))[0]
        self.assertEqual((meta["topic"], meta["icon"], meta["files"]), ("auth", "login", "2"))
        self.assertEqual(meta["source"], kx.NOTE_SOURCE)
        text = self.concept("auth").read_text(encoding="utf-8")
        self.assertIn("- `src/auth/login.py` — 2026-12-22", text)
        self.assertIn(f"[[projects/{PROJECT}]]", text)
        self.assertNotIn("/work/", text)

    def test_status_block_commit_line_and_skills_are_not_read(self):
        extra = (
            "### Skills\n`security-review`, `db-guard`\n\n"
            "### Commit tip\n- `a1b2c3d touch src/payments/a.py and src/payments/b.py`\n\n"
            "### Uncommitted (capped)\n```\n M src/payments/c.py\n?? .raven/manifest.json\n```\n"
        )
        self.session("2026-12-22", entry(f"{REPO}/src/orders/a.py", extra=extra))
        n, out = self.run_kx()
        self.assertEqual(n, 0)
        self.assertFalse(self.concepts.exists())
        self.assertIn("orders: 1 file(s) so far, needs 2", out)

    def test_one_file_waits_and_a_second_creates_counting_older_sessions(self):
        self.session("2026-12-20", entry(f"{REPO}/src/orders/a.py"))
        self.session("2026-12-22", entry(f"{REPO}/src/orders/a.py"))
        n, _ = self.run_kx()
        self.assertEqual(n, 0)
        self.session("2026-12-23", entry(f"{REPO}/src/orders/b.py"))
        n, _ = self.run_kx()
        self.assertEqual(n, 1)
        meta = vc.parse_frontmatter(self.concept("orders").read_text(encoding="utf-8"))[0]
        self.assertEqual((meta["first_seen"], meta["last_seen"]), ("2026-12-20", "2026-12-23"))

    def test_only_the_newest_entry_brings_new_topics(self):
        self.session("2026-12-22",
                     entry(f"{REPO}/src/auth/a.py", f"{REPO}/src/auth/b.py"),
                     entry(f"{REPO}/src/orders/a.py"))
        self.run_kx()
        self.assertFalse(self.concept("auth").exists())

    def test_rerun_changes_nothing_and_existing_note_grows_with_new_files(self):
        self.session("2026-12-22", entry(f"{REPO}/src/auth/a.py", f"{REPO}/src/auth/b.py"))
        self.run_kx()
        before = self.concept("auth").read_text(encoding="utf-8")
        n, _ = self.run_kx()
        self.assertEqual(n, 0)
        self.assertEqual(self.concept("auth").read_text(encoding="utf-8"), before)
        self.session("2026-12-23", entry(f"{REPO}/src/auth/c.py"))
        n, out = self.run_kx()
        self.assertEqual(n, 1)
        self.assertIn("updated", out)
        self.assertIn("files: 3", self.concept("auth").read_text(encoding="utf-8"))

    def test_file_list_is_capped_newest_first(self):
        files = [f"{REPO}/src/orders/f{i:02d}.py" for i in range(kx.MAX_FILES_LISTED + 5)]
        self.session("2026-12-22", entry(*files))
        self.run_kx()
        text = self.concept("orders").read_text(encoding="utf-8")
        self.assertIn(f"files: {kx.MAX_FILES_LISTED}", text)
        self.assertEqual(text.count("- `src/orders/"), kx.MAX_FILES_LISTED)

    def test_your_notes_are_kept_and_hand_written_notes_untouched(self):
        self.session("2026-12-22", entry(f"{REPO}/src/auth/a.py", f"{REPO}/src/auth/b.py"))
        self.run_kx()
        p = self.concept("auth")
        p.write_text(p.read_text(encoding="utf-8") + "- remember: tokens expire after 1h\n- `not/a/file.py` — 2020-01-01\n",
                     encoding="utf-8")
        self.session("2026-12-23", entry(f"{REPO}/src/auth/c.py"))
        self.run_kx()
        text = p.read_text(encoding="utf-8")
        self.assertIn("- remember: tokens expire after 1h", text)
        self.assertIn("files: 3", text)  # the Notes line was not counted as a file
        self.concepts.joinpath(f"{PROJECT}-orders.md").write_text("---\ntype: concept\n---\nmine\n", encoding="utf-8")
        self.session("2026-12-24", entry(f"{REPO}/src/orders/a.py", f"{REPO}/src/orders/b.py"))
        _, out = self.run_kx()
        self.assertIn("not written by knowledge-extract; left alone", out)
        self.assertEqual(self.concept("orders").read_text(encoding="utf-8"), "---\ntype: concept\n---\nmine\n")

    def test_projects_get_separate_notes_and_exact_session_names(self):
        self.session("2026-12-22", entry("/work/wardrobe-app/src/auth/a.py", "/work/wardrobe-app/src/auth/b.py"),
                     project="wardrobe-app")
        n, out = self.run_kx(project="app", root="/work/app")
        self.assertEqual(n, 0)
        self.assertIn("no session notes yet for app", out)
        self.session("2026-12-22", entry("/work/app/src/auth/a.py", "/work/app/src/auth/b.py"), project="app")
        self.run_kx(project="app", root="/work/app")
        self.run_kx(project="wardrobe-app", root="/work/wardrobe-app")
        self.assertTrue(self.concept("auth", "app").exists())
        self.assertTrue(self.concept("auth", "wardrobe-app").exists())

    def test_hook_reads_this_turns_files_from_the_transcript(self):
        # The Stop hooks run in parallel: obsidian-log may not have written this turn's
        # session entry yet, so the hook reads the files from the transcript itself.
        import json

        tx = self.sessions.parent / "t.jsonl"
        root = self.sessions.parent / "repo"
        (root / ".raven").mkdir(parents=True)

        def write(*paths):
            with tx.open("a", encoding="utf-8") as f:
                for fp in paths:
                    f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                        {"type": "tool_use", "name": "Edit", "input": {"file_path": fp}}]}}) + "\n")

        write(f"{root}/src/auth/login.py", f"{root}/src/auth/oauth.py")
        payload = {"session_id": "s1", "transcript_path": str(tx)}
        n, _ = kx.turn(PROJECT, str(root), payload=payload, out=io.StringIO())
        self.assertEqual(n, 1)
        self.assertTrue(self.concept("auth").exists())
        self.assertTrue((root / ".raven" / "memory" / "capture-state.json").is_file())
        out = io.StringIO()
        n, _ = kx.turn(PROJECT, str(root), payload=payload, out=out)
        self.assertEqual(n, 0)
        self.assertIn("no project files written this turn", out.getvalue())

    def test_concepts_report_one_topic_per_file(self):
        self.session("2026-12-20", "## 10:00\n### Top files\n- `/work/shop-api/src/auth/login.py`\n"
                     "- `/work/shop-api/src/orders/a.py`\n- `/work/shop-api/src/orders/b.py`\n")
        found = []
        kx.concepts(PROJECT, REPO, out=io.StringIO(), topics_out=found)
        self.assertEqual(sorted(found), ["auth", "orders", "orders"])

    def test_crlf_session_note_is_read(self):
        path = self.sessions / f"2026-12-22-{PROJECT}.md"
        text = entry(f"{REPO}/src/auth/a.py", f"{REPO}/src/auth/b.py")
        path.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))  # what text mode writes on Windows
        n, out = self.run_kx()
        self.assertEqual(n, 1, out)

    def test_dry_run_writes_nothing(self):
        self.session("2026-12-22", entry(f"{REPO}/src/auth/a.py", f"{REPO}/src/auth/b.py"))
        n, out = self.run_kx(dry_run=True)
        self.assertEqual(n, 1)
        self.assertIn("would write", out)
        self.assertFalse(self.concepts.exists())
        self.assertFalse(self.hub().exists())

    def test_secret_in_a_path_is_masked_and_no_masker_means_no_write(self):
        self.session("2026-12-22", entry(f"{REPO}/src/auth/AKIAABCDEFGHIJKLMNOP.py", f"{REPO}/src/auth/b.py"))
        with mock.patch.object(vc, "redact_for_write", return_value=None):
            self.run_kx()
        self.assertFalse(self.concepts.exists())
        self.run_kx()
        text = self.concept("auth").read_text(encoding="utf-8")
        self.assertNotIn("AKIAABCDEFGHIJKLMNOP", text)


class TestHubConcepts(ExtractBase):
    def seed(self):
        self.session("2026-12-22", entry(f"{REPO}/src/auth/a.py", f"{REPO}/src/auth/b.py"))

    def test_link_replaces_placeholder_with_a_backup(self):
        vc.ensure_project_hub(PROJECT)
        self.seed()
        self.run_kx()
        self.assertEqual(vc.section_bullets(self.hub().read_text(encoding="utf-8"), "Concepts", 10),
                         [f"[[concepts/{PROJECT}-auth]]"])
        self.assertEqual(len(vc.list_hub_snapshots(PROJECT)), 1)
        self.run_kx()
        self.assertEqual(self.hub().read_text(encoding="utf-8").count(f"[[concepts/{PROJECT}-auth]]"), 1)

    def test_existing_links_and_other_sections_are_kept(self):
        self.hub().write_text(
            "# p\n\n## Concepts\n- [[concepts/raven-vault]]\n\n## Key decisions\n- D1 · 2026-12-01 · x\n\n"
            "## Recent sessions\n- [[sessions/a]]\n", encoding="utf-8")
        self.seed()
        self.run_kx()
        text = self.hub().read_text(encoding="utf-8")
        self.assertIn("## Concepts\n- [[concepts/raven-vault]]\n- [[concepts/shop-api-auth]]\n\n## Key decisions", text)
        self.assertIn("- D1 · 2026-12-01 · x", text)

    def test_missing_section_goes_before_recent_sessions(self):
        self.hub().write_text("# p\n\n## Recent sessions\n- [[sessions/a]]\n", encoding="utf-8")
        self.seed()
        self.run_kx()
        text = self.hub().read_text(encoding="utf-8")
        self.assertLess(text.index("## Concepts"), text.index("## Recent sessions"))

    def test_windows_1252_hub_keeps_every_byte_and_gets_the_link(self):
        # what decision.py / obsidian-log write with the Windows default encoding, CRLF line ends
        raw = (b"# p \x97 old dash\r\n\r\n## Key decisions\r\n- D1 \xb7 2026-12-01 \xb7 x\r\n\r\n"
               b"## Concepts\r\n- (none yet)\r\n\r\n## Recent sessions\r\n- [[sessions/a]] \x97 10:00\r\n")
        self.hub().write_bytes(raw)
        self.seed()
        _, out = self.run_kx()
        self.assertIn("hub: added 1 link(s)", out)
        expected = raw.replace(b"- (none yet)", f"- [[concepts/{PROJECT}-auth]]".encode())
        self.assertEqual(self.hub().read_bytes(), expected)

    def test_mixed_utf8_and_1252_hub_round_trips_exactly(self):
        raw = "# p · utf8 dot\n".encode("utf-8") + b"\x97 1252 dash\n\n## Concepts\n- (none yet)\n"
        self.hub().write_bytes(raw)
        self.seed()
        self.run_kx()
        self.assertEqual(
            self.hub().read_bytes(), raw.replace(b"- (none yet)", f"- [[concepts/{PROJECT}-auth]]".encode())
        )

    def test_unrecognised_hub_bytes_are_left_alone_but_the_note_is_written(self):
        raw = b"# p \x81\x8d not cp1252 either\n\n## Concepts\n- (none yet)\n"
        self.hub().write_bytes(raw)
        self.seed()
        _, out = self.run_kx()
        self.assertIn("hub encoding not recognised; hub not changed", out)
        self.assertEqual(self.hub().read_bytes(), raw)
        self.assertTrue(self.concept("auth").exists())

    def test_backup_failure_leaves_the_hub_unchanged(self):
        vc.ensure_project_hub(PROJECT)
        before = self.hub().read_text(encoding="utf-8")
        self.seed()
        with mock.patch.object(vc, "snapshot_hub", return_value=None):
            _, out = self.run_kx()
        self.assertIn("could not back up the hub", out)
        self.assertEqual(self.hub().read_text(encoding="utf-8"), before)


class TestGitChangedFiles(ExtractBase):
    """Files the agent changed through Bash (no Write/Edit tool call) count too, once."""

    def setUp(self):
        super().setUp()
        import shutil, subprocess
        self.git = shutil.which("git")
        if not self.git:
            self.skipTest("git not installed")
        self.root = self.sessions.parent / "repo"
        (self.root / ".raven").mkdir(parents=True)
        self.sp = subprocess
        self.env = dict(__import__("os").environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@e")
        self.g("init", "-q")
        (self.root / ".gitignore").write_text(".raven/\n")
        self.g("add", "-A")
        self.g("commit", "-q", "-m", "init")
        self.tx = self.sessions.parent / "t.jsonl"
        self.tx.write_text('{"type":"user","timestamp":"2000-01-01T00:00:00Z","message":{"role":"user","content":"x"}}\n',
                           encoding="utf-8")
        self.payload = {"session_id": "s1", "transcript_path": str(self.tx)}

    def g(self, *a):
        return self.sp.run([self.git, "-C", str(self.root), *a], check=True, env=self.env,
                           capture_output=True, text=True)

    def write(self, rel, text="x\n"):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def turn_files(self):
        got = kx._turn_files(str(self.root), self.payload, PROJECT, io.StringIO())
        return sorted(topics.relative_path(f, str(self.root), PROJECT) for f in got[0])

    def test_bash_written_files_count_once(self):
        self.write("src/orders/a.py")
        self.write("src/orders/b.py")
        self.assertEqual(self.turn_files(), ["src/orders/a.py", "src/orders/b.py"])
        self.assertEqual(self.turn_files(), [])                       # same state: not again
        import time
        time.sleep(0.05)
        self.write("src/orders/a.py", "changed\n")                    # changed again: counts again
        self.assertEqual(self.turn_files(), ["src/orders/a.py"])

    def test_files_committed_during_the_turn_count(self):
        self.turn_files()                                             # records HEAD
        self.write("src/auth/login.py")
        self.g("add", "-A")
        self.g("commit", "-q", "-m", "c")
        self.assertEqual(self.turn_files(), ["src/auth/login.py"])

    def test_ignored_tool_files_do_not_become_topics(self):
        self.write("node_modules/x/index.js")
        self.write("src/orders/a.py")
        found = []
        n, _ = kx.concepts(PROJECT, str(self.root), out=io.StringIO(), payload=self.payload, topics_out=found)
        self.assertEqual(found, ["orders"])

    def test_dirty_before_the_session_is_not_this_sessions_work(self):
        self.write("src/old/legacy.py")
        import os
        os.utime(self.root / "src/old/legacy.py", (946684000, 946684000))   # before the session
        self.tx.write_text('{"timestamp":"2020-01-01T00:00:00Z"}\n', encoding="utf-8")
        self.assertEqual(self.turn_files(), [])

    def test_no_git_is_fine(self):
        with mock.patch.object(vc, "run", return_value=""):
            self.write("src/orders/a.py")
            self.assertEqual(self.turn_files(), [])


if __name__ == "__main__":
    unittest.main()
