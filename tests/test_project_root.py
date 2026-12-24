#!/usr/bin/env python3
"""The project root is found from any subfolder (an agent's shell is often in src/).

Seen in live runs: decision.py run from src/ filed a proposal under a new project "src",
`confirm P7` failed with "not found", and Raven's runtime files appeared in src/.raven/.
"""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "memory"))

import vault_common as vc  # noqa: E402

GIT = shutil.which("git")


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class RootBase(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.proj = self.tmp / "shop"
        (self.proj / "src" / "orders").mkdir(parents=True)
        self.sub = self.proj / "src" / "orders"
        self.old_cwd = os.getcwd()
        self.addCleanup(os.chdir, self.old_cwd)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CLAUDE_PROJECT_DIR", None)

    def manifest(self, name="shop-app"):
        (self.proj / ".raven").mkdir(exist_ok=True)
        (self.proj / ".raven" / "manifest.json").write_text(json.dumps({"project": name}), encoding="utf-8")

    def git_init(self):
        if not GIT:
            self.skipTest("git not installed")
        subprocess.run([GIT, "-C", str(self.proj), "init", "-q"], check=True)


class TestProjectRoot(RootBase):
    def test_manifest_above_the_shell_folder(self):
        self.manifest()
        os.chdir(self.sub)
        self.assertEqual(vc.project_root(), self.proj)
        self.assertEqual(vc.manifest_project_name(), "shop-app")

    def test_git_top_folder_wins_and_names_the_project(self):
        self.git_init()
        os.chdir(self.sub)
        self.assertEqual(vc.project_root(), self.proj)
        self.assertEqual(vc.get_project(), "shop")          # no remote: the root folder's name
        self.assertEqual(vc.manifest_project_name(), "shop")

    def test_claude_project_dir_wins(self):
        self.manifest()
        other = self.tmp / "elsewhere"
        other.mkdir()
        os.environ["CLAUDE_PROJECT_DIR"] = str(other)
        os.chdir(self.sub)
        self.assertEqual(vc.project_root(), other)

    def test_nothing_found_is_the_current_folder(self):
        os.chdir(self.sub)
        self.assertEqual(vc.project_root(), self.sub)

    def test_explicit_cwd_is_still_used_as_given(self):
        self.manifest()
        self.assertEqual(vc.manifest_project_name(self.proj), "shop-app")


class TestScriptsFromASubfolder(RootBase):
    """The scripts themselves, run the way an agent runs them: from src/orders."""

    def run_script(self, script, *args):
        env = dict(os.environ, HOME=str(self.tmp / "home"), USERPROFILE=str(self.tmp / "home"),
                   PYTHONUTF8="1")
        env.pop("CLAUDE_PROJECT_DIR", None)
        return subprocess.run([sys.executable, str(ROOT / "scripts" / "memory" / script), *args],
                              cwd=self.sub, env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace")

    def test_decision_files_under_the_project_not_src(self):
        self.manifest()
        (self.tmp / "home").mkdir()
        r = self.run_script("decision.py", "propose", "Orders keep cents")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        projects = self.tmp / "home" / "RavenVault" / "projects"
        self.assertTrue((projects / "shop-app.md").is_file())
        self.assertFalse((projects / "orders.md").exists())
        self.assertFalse((projects / "src.md").exists())
        r = self.run_script("decision.py", "confirm", "P1")     # "P7 not found" in the live run
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("D1 · ", (projects / "shop-app.md").read_text(encoding="utf-8"))

    def test_search_finds_the_project_from_src(self):
        self.manifest()
        (self.tmp / "home").mkdir()
        self.run_script("decision.py", "add", "round totals per line", "--topic", "orders")
        r = self.run_script("memory-search.py", "round totals")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("project 'shop-app'", r.stdout)
        r = self.run_script("memory-search.py", "--related", "helpers.py")
        self.assertIn("topic: orders  (from src/orders/helpers.py)", r.stdout)


class TestRuntimeFilesNotInSrc(RootBase):
    """Non-memory scripts that write .raven/ files: router, session start, token meter."""

    def test_model_router_root(self):
        self.manifest()
        mr = _load("model_router_root", "scripts/routing/model-router.py")
        os.chdir(self.sub)
        self.assertEqual(mr._find_project_root().resolve(), self.proj)

    def test_session_start_root(self):
        self.git_init()
        ss = _load("session_start_root", "scripts/session/session-start.py")
        os.chdir(self.sub)
        self.assertEqual(ss.find_project_root().resolve(), self.proj)

    def test_token_meter_root(self):
        self.manifest()
        os.chdir(self.sub)
        tm = _load("token_meter_root", "scripts/session/token-meter-write.py")
        self.assertEqual(tm._project_root(), self.proj)
        self.assertEqual(tm._ROOT, self.proj)


if __name__ == "__main__":
    unittest.main()
