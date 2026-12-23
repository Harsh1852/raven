"""The sync manifest ships the memory scripts, and they run from a synced copy.

raven-sync copies each `dashboard_files` entry to the same relative path in a
registered project. These tests copy the same files into a temp project (as
raven-sync does) and run the two memory scripts there, with HOME pointed at a
temp folder so the real ~/RavenVault is never touched.
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
MANIFEST = REPO / "raven-core" / "registry" / "sync-manifest.json"


def _dashboard_files():
    return json.loads(MANIFEST.read_text(encoding="utf-8"))["dashboard_files"]


class ManifestListing(unittest.TestCase):
    def test_every_listed_file_exists_in_the_repo(self):
        for rel in _dashboard_files():
            self.assertTrue((REPO / rel).is_file(), f"{rel} is listed but missing")

    def test_memory_scripts_are_listed(self):
        files = _dashboard_files()
        for rel in ("scripts/memory/decision.py",
                    "scripts/memory/memory-search.py",
                    "scripts/memory/vault_common.py",
                    "scripts/memory/topics.py",
                    "scripts/guards/secret_patterns.py"):
            self.assertIn(rel, files)

    def test_no_duplicate_entries(self):
        files = _dashboard_files()
        self.assertEqual(len(files), len(set(files)))


class RunsFromSyncedCopy(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.proj = self.tmp / "syncproj"
        self.home = self.tmp / "home"
        self.home.mkdir()
        for rel in _dashboard_files():          # same copy raven-sync does
            dest = self.proj / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / rel, dest)
        # CLAUDE_PROJECT_DIR picks the project name; pin it so a value leaked
        # from the caller's environment cannot point the scripts elsewhere.
        self.env = dict(os.environ, HOME=str(self.home),
                        USERPROFILE=str(self.home), PYTHONUTF8="1",
                        CLAUDE_PROJECT_DIR=str(self.proj))

    def _run(self, script, *args):
        return subprocess.run(
            [sys.executable, str(self.proj / "scripts" / "memory" / script), *args],
            cwd=self.proj, env=self.env, capture_output=True, text=True,
            encoding="utf-8", errors="replace")

    def test_add_then_search_from_synced_project(self):
        add = self._run("decision.py", "add", "chose sqlite because simple")
        self.assertEqual(add.returncode, 0, add.stdout + add.stderr)
        found = self._run("memory-search.py", "sqlite")
        self.assertEqual(found.returncode, 0, found.stdout + found.stderr)
        self.assertIn("sqlite", found.stdout)
        missed = self._run("memory-search.py", "zzznope")
        self.assertEqual(missed.returncode, 1)

    def test_secret_is_masked_from_synced_project(self):
        fake_key = "AKIA" + "IOSFODNN7EXAMPLE"      # built in parts: not a literal key
        add = self._run("decision.py", "add", f"key {fake_key} here")
        self.assertEqual(add.returncode, 0, add.stdout + add.stderr)
        hub = (self.home / "RavenVault" / "projects" / "syncproj.md").read_text(
            encoding="utf-8", errors="replace")
        self.assertNotIn(fake_key, hub)
        self.assertIn("REDACTED", hub)

    def test_add_with_files_gets_topics_in_synced_project(self):
        # decision.py imports topics.py: it must be synced, and --files must work from the copy
        add = self._run("decision.py", "add", "round per line",
                        "--files", str(self.proj / "src" / "orders" / "totals.py"), "--topic", "api")
        self.assertEqual(add.returncode, 0, add.stdout + add.stderr)
        hub = (self.home / "RavenVault" / "projects" / "syncproj.md").read_text(encoding="utf-8")
        self.assertIn("round per line · topics: api, orders", hub)
        note = (self.home / "RavenVault" / "decisions" / "syncproj-D1.md").read_text(encoding="utf-8")
        self.assertIn("[[concepts/syncproj-orders]]", note)

    def test_related_runs_from_synced_copy_by_absolute_path(self):
        # the card names the scripts by absolute path; --related must work run that way
        add = self._run("decision.py", "add", "round per line", "--topic", "orders")
        self.assertEqual(add.returncode, 0, add.stdout + add.stderr)
        rel = subprocess.run(
            [sys.executable, str((self.proj / "scripts" / "memory" / "memory-search.py").resolve()),
             "--related", str(self.proj / "src" / "orders" / "totals.py")],
            cwd=self.tmp, env=self.env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(rel.returncode, 0, rel.stdout + rel.stderr)
        self.assertIn("topic: orders  (from src/orders/totals.py)", rel.stdout)
        self.assertIn("round per line", rel.stdout)


if __name__ == "__main__":
    unittest.main()
