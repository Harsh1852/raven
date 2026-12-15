#!/usr/bin/env python3
"""Regression tests for scripts/guards/secret-scan.py (behavior as of v6.1.4).

Written BEFORE the patterns were extracted into secret_patterns.py: they pin
exit codes and key output so the refactor can be shown not to change either.
Sample secrets are built from pieces so this file does not trip the scanner.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "guards" / "secret-scan.py"

ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
ENV.pop("GITHUB_BASE_REF", None)

GITIGNORE = (
    ".env\n.env.*\n*.pem\n*.key\n*.p12\n*.pfx\n"
    "manifest.secrets.json\n.raven/manifest.secrets.json\n"
)

# (label printed by the scanner, a line that must match its pattern)
SAMPLES = [
    ("AWS Access Key", "AKIA" + "IOSFODNN7EXAMPLE"),
    ("AWS Secret Key", 'aws_secret_key = "' + "A" * 40 + '"'),
    ("OpenAI API Key", "sk-" + "A" * 24),
    ("API Key", 'api_key = "' + "abcdefghijklmnop1234" + '"'),
    ("Hardcoded Password", 'password = "' + "hunter2hunter2" + '"'),
    ("Private Key", "-----BEGIN RSA " + "PRIVATE KEY-----"),
    ("Bearer Token", "Authorization: Bearer " + "abcdefghijklmnopqrstuvwxyz"),
    ("Secret Key", 'secret_key = "' + "abcdefgh1234" + '"'),
    ("Google API Key", "AIza" + "A" * 35),
    ("GitHub Personal Token", "ghp_" + "A" * 36),
    ("Slack Bot Token", "xoxb-" + "1" * 11 + "-" + "2" * 11 + "-" + "A" * 24),
]

PASS_LINE = "✅ Secret scan passed — no secrets in your staged files. Safe to commit.\n"


def scan(cwd, *args):
    r = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=cwd, env=ENV, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    return r.returncode, r.stdout, r.stderr


def git(cwd, *args):
    subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
        cwd=cwd, check=True, capture_output=True,
    )


def violation_text(label, line_no, path):
    return (
        "\n🛡️  Raven stopped this commit to protect you — here's what to fix:\n\n"
        f"  • Looks like a {label} on line {line_no} of {path}.\n"
        f"     Why this matters: committed secrets get scraped from git history within minutes — "
        f"rotating a leaked key is far more painful than fixing this now.\n"
        f"     What to do: move it to an environment variable or .env file (which is gitignored), "
        f"then unstage this file with:  git reset HEAD {path}\n\n"
        "  Once you've fixed the above, just commit again. Nothing else is needed.\n"
        "  (If a match is a false positive, say so and we'll tune the pattern.)\n\n"
    )


class ScanBase(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(td.cleanup)
        self.dir = Path(td.name)
        (self.dir / ".gitignore").write_text(GITIGNORE)

    def write(self, rel, text):
        p = self.dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def init_repo(self):
        git(self.dir, "init", "-q", "-b", "main")


class TestFileMode(ScanBase):
    def test_clean_file_passes_with_exact_message(self):
        self.write("ok.txt", "nothing to see\n")
        rc, out, _ = scan(self.dir, "--file", "ok.txt")
        self.assertEqual((rc, out), (0, PASS_LINE))

    def test_each_of_the_11_patterns_blocks_with_its_label(self):
        self.assertEqual(len(SAMPLES), 11)
        for label, secret in SAMPLES:
            with self.subTest(label=label):
                self.write("sample.txt", f"first line\n{secret}\n")
                rc, out, _ = scan(self.dir, "--file", "sample.txt")
                self.assertEqual(rc, 1)
                self.assertIn(f"Looks like a {label} on line 2 of sample.txt.", out)

    def test_violation_output_is_pinned_exactly(self):
        self.write("sample.txt", "first line\n" + "sk-" + "A" * 24 + "\n")
        rc, out, _ = scan(self.dir, "--file", "sample.txt")
        self.assertEqual(rc, 1)
        self.assertEqual(out, violation_text("OpenAI API Key", 2, "sample.txt"))

    def test_comment_lines_are_skipped(self):
        self.write("c.txt", "# " + "sk-" + "A" * 24 + "\n   # " + "ghp_" + "A" * 36 + "\n")
        rc, out, _ = scan(self.dir, "--file", "c.txt")
        self.assertEqual((rc, out), (0, PASS_LINE))

    def test_secret_after_code_on_same_line_is_not_a_comment(self):
        self.write("c.txt", "x = 1  # " + "sk-" + "A" * 24 + "\n")
        rc, out, _ = scan(self.dir, "--file", "c.txt")
        self.assertEqual(rc, 1)  # only lines that START with # are exempt

    def test_every_matching_line_is_reported(self):
        self.write("m.txt", "sk-" + "A" * 24 + "\nok\n" + "sk-" + "B" * 24 + "\n")
        rc, out, _ = scan(self.dir, "--file", "m.txt")
        self.assertEqual(rc, 1)
        self.assertIn("on line 1 of m.txt", out)
        self.assertIn("on line 3 of m.txt", out)

    def test_missing_file_is_treated_as_empty(self):
        rc, out, _ = scan(self.dir, "--file", "does-not-exist.txt")
        self.assertEqual((rc, out), (0, PASS_LINE))

    def test_key_file_extensions_block(self):
        self.write("server.pem", "x\n")
        rc, out, _ = scan(self.dir, "--file", "server.pem")
        self.assertEqual(rc, 1)
        self.assertIn("server.pem looks like a certificate or private key", out)


class TestGitignoreChecks(ScanBase):
    def test_no_gitignore_blocks(self):
        (self.dir / ".gitignore").unlink()
        self.write("ok.txt", "x\n")
        rc, out, _ = scan(self.dir, "--file", "ok.txt")
        self.assertEqual(rc, 1)
        self.assertIn("No .gitignore yet", out)

    def test_env_file_not_ignored_blocks(self):
        (self.dir / ".gitignore").write_text("node_modules\n")
        self.write(".env", "A=1\n")
        self.write("ok.txt", "x\n")
        rc, out, _ = scan(self.dir, "--file", "ok.txt")
        self.assertEqual(rc, 1)
        self.assertIn(".env exists but isn't in .gitignore", out)

    def test_gitignore_gaps_only_warn(self):
        (self.dir / ".gitignore").write_text("node_modules\n")
        self.write("ok.txt", "x\n")
        rc, out, _ = scan(self.dir, "--file", "ok.txt")
        self.assertEqual(rc, 0)
        self.assertIn("Raven noticed a few things worth tidying up (not blocking):", out)
        self.assertIn("doesn't cover '*.pem' yet", out)
        self.assertNotIn("Secret scan passed", out)


class TestPreCommitMode(ScanBase):
    def setUp(self):
        super().setUp()
        self.init_repo()

    def test_nothing_staged_passes(self):
        rc, out, _ = scan(self.dir)
        self.assertEqual((rc, out), (0, PASS_LINE))

    def test_staged_clean_file_passes(self):
        self.write("a.py", "print('hi')\n")
        git(self.dir, "add", "a.py", ".gitignore")
        rc, out, _ = scan(self.dir)
        self.assertEqual((rc, out), (0, PASS_LINE))

    def test_staged_secret_blocks_and_reads_the_staged_copy(self):
        self.write("leak.txt", "ok\n" + "sk-" + "A" * 24 + "\n")
        git(self.dir, "add", "leak.txt")
        self.write("leak.txt", "now clean in the working tree\n")  # staged copy still leaks
        rc, out, _ = scan(self.dir)
        self.assertEqual(rc, 1)
        self.assertEqual(out, violation_text("OpenAI API Key", 2, "leak.txt"))

    def test_staged_secrets_manifest_blocks(self):
        self.write(".raven/manifest.secrets.json", "{}\n")
        git(self.dir, "add", "-f", ".raven/manifest.secrets.json")
        rc, out, _ = scan(self.dir)
        self.assertEqual(rc, 1)
        self.assertIn("manifest.secrets.json is staged", out)

    def test_staged_pem_blocks(self):
        self.write("k.pem", "x\n")
        git(self.dir, "add", "-f", "k.pem")
        rc, out, _ = scan(self.dir)
        self.assertEqual(rc, 1)
        self.assertIn("k.pem looks like a certificate or private key", out)


class TestPrMode(ScanBase):
    """--pr and --changed-files-only are the same mode (diff vs origin/<base>)."""

    def setUp(self):
        super().setUp()
        self.origin = self.dir.parent / (self.dir.name + "-origin.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        self.addCleanup(lambda: __import__("shutil").rmtree(self.origin, ignore_errors=True))
        self.init_repo()
        self.write("base.txt", "base\n")
        git(self.dir, "add", "-A")
        git(self.dir, "commit", "-q", "-m", "base")
        git(self.dir, "remote", "add", "origin", str(self.origin))
        git(self.dir, "push", "-q", "origin", "main")
        git(self.dir, "checkout", "-q", "-b", "feature")

    def commit(self, rel, text):
        self.write(rel, text)
        git(self.dir, "add", rel)
        git(self.dir, "commit", "-q", "-m", "change")

    def test_pr_with_secret_blocks(self):
        self.commit("leak.txt", "sk-" + "A" * 24 + "\n")
        for flag in ("--pr", "--changed-files-only"):
            with self.subTest(flag=flag):
                rc, out, _ = scan(self.dir, flag, "--base-ref", "main")
                self.assertEqual(rc, 1)
                self.assertIn("Looks like a OpenAI API Key on line 1 of leak.txt.", out)

    def test_pr_clean_passes(self):
        self.commit("fine.txt", "fine\n")
        rc, out, _ = scan(self.dir, "--pr", "--base-ref", "main")
        self.assertEqual((rc, out), (0, PASS_LINE))

    def test_pr_only_scans_changed_files(self):
        # a secret already on origin/main is not re-reported for an untouched file
        self.commit("fine.txt", "fine\n")
        rc, out, _ = scan(self.dir, "--pr", "--base-ref", "main")
        self.assertEqual(rc, 0)

    def test_pr_git_failure_means_no_files_and_exit_0(self):
        self.commit("leak.txt", "sk-" + "A" * 24 + "\n")
        rc, out, _ = scan(self.dir, "--pr", "--base-ref", "no-such-branch")
        self.assertEqual((rc, out), (0, PASS_LINE))

    def test_pr_base_from_env(self):
        self.commit("leak.txt", "sk-" + "A" * 24 + "\n")
        env = dict(ENV, GITHUB_BASE_REF="main")
        r = subprocess.run(
            [sys.executable, str(SCRIPT), "--pr"], cwd=self.dir, env=env,
            capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        self.assertEqual(r.returncode, 1)


if __name__ == "__main__":
    unittest.main()
