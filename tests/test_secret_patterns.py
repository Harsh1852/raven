#!/usr/bin/env python3
"""secret_patterns.py: the shared 11 patterns, redact_text, and the secret-scan.py fallback."""
from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUARDS = ROOT / "scripts" / "guards"
sys.path.insert(0, str(GUARDS))
sys.path.insert(0, str(ROOT / "tests"))

import secret_patterns as sp  # noqa: E402
from test_secret_scan import GITIGNORE, PASS_LINE, SAMPLES  # noqa: E402

EXPECTED_LABELS = [
    "AWS Access Key", "AWS Secret Key", "OpenAI API Key", "API Key",
    "Hardcoded Password", "Private Key", "Bearer Token", "Secret Key",
    "Google API Key", "GitHub Personal Token", "Slack Bot Token",
]


def fallback_patterns_from_secret_scan():
    """The frozen PATTERNS list inside secret-scan.py's except-branch."""
    tree = ast.parse((GUARDS / "secret-scan.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            for stmt in node.body:
                if (
                    isinstance(stmt, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "PATTERNS" for t in stmt.targets)
                ):
                    return ast.literal_eval(stmt.value)
    raise AssertionError("no fallback PATTERNS found in secret-scan.py")


class TestPatterns(unittest.TestCase):
    def test_eleven_patterns_in_the_original_order(self):
        self.assertEqual([label for _, label in sp.PATTERNS], EXPECTED_LABELS)

    def test_secret_scan_fallback_matches_module_exactly(self):
        self.assertEqual(fallback_patterns_from_secret_scan(), sp.PATTERNS)

    def test_importing_has_no_side_effects(self):
        # no git, no argparse, no exit: a plain import in a clean interpreter
        r = subprocess.run(
            [sys.executable, "-c", f"import sys; sys.path.insert(0, r'{GUARDS}'); import secret_patterns"],
            capture_output=True, text=True, cwd=tempfile.gettempdir(), timeout=30,
        )
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_samples_cover_every_pattern(self):
        self.assertEqual([label for label, _ in SAMPLES], EXPECTED_LABELS)


class TestRedactText(unittest.TestCase):
    def test_every_sample_is_masked_and_value_never_returned(self):
        for label, secret in SAMPLES:
            with self.subTest(label=label):
                masked, labels = sp.redact_text(f"before\n{secret}\nafter\n")
                self.assertIn(f"[REDACTED:{label}]", masked)
                self.assertIn(label, labels)
                self.assertNotIn(secret, masked)
                self.assertTrue(masked.startswith("before\n") and masked.endswith("\nafter\n"))
                self.assertTrue(all(isinstance(x, str) and secret not in x for x in labels))

    def test_clean_text_is_returned_unchanged(self):
        text = "just a note\r\nwith keys like api_key in prose\r\nno secret here"
        self.assertEqual(sp.redact_text(text), (text, []))

    def test_comment_style_lines_are_masked_unlike_the_scanner(self):
        secret = "sk-" + "A" * 24
        masked, labels = sp.redact_text(f"# heading {secret}\n   # {secret}\n")
        self.assertNotIn(secret, masked)
        self.assertEqual(labels, ["OpenAI API Key", "OpenAI API Key"])

    def test_two_values_on_one_line_and_line_endings_kept(self):
        a, b = "sk-" + "A" * 24, "ghp_" + "B" * 36
        masked, labels = sp.redact_text(f"x {a} y {b}\r\nnext\n")
        self.assertEqual(masked, "x [REDACTED:OpenAI API Key] y [REDACTED:GitHub Personal Token]\r\nnext\n")
        self.assertEqual(labels, ["OpenAI API Key", "GitHub Personal Token"])

    def test_empty_text(self):
        self.assertEqual(sp.redact_text(""), ("", []))


class TestSecretScanStandalone(unittest.TestCase):
    """raven-sync copies secret-scan.py alone: it must behave the same without the module."""

    def run_scan(self, script_dir: Path, work: Path):
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        out = {}
        for name, text in (("ok.txt", "fine\n"), ("bad.txt", "a\n" + "sk-" + "A" * 24 + "\n")):
            (work / name).write_text(text)
            r = subprocess.run(
                [sys.executable, str(script_dir / "secret-scan.py"), "--file", name],
                cwd=work, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
            )
            out[name] = (r.returncode, r.stdout)
        return out

    def test_copy_without_module_matches_the_original(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td = Path(td)
            alone = td / "alone"
            alone.mkdir()
            shutil.copy(GUARDS / "secret-scan.py", alone / "secret-scan.py")
            self.assertFalse((alone / "secret_patterns.py").exists())
            work = td / "work"
            work.mkdir()
            (work / ".gitignore").write_text(GITIGNORE)
            with_module = self.run_scan(GUARDS, work)
            standalone = self.run_scan(alone, work)
            self.assertEqual(with_module, standalone)
            self.assertEqual(standalone["ok.txt"], (0, PASS_LINE))
            self.assertEqual(standalone["bad.txt"][0], 1)

    def test_broken_module_still_falls_back(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td = Path(td)
            broken = td / "broken"
            broken.mkdir()
            shutil.copy(GUARDS / "secret-scan.py", broken / "secret-scan.py")
            (broken / "secret_patterns.py").write_text("raise RuntimeError('boom')\n")
            work = td / "work"
            work.mkdir()
            (work / ".gitignore").write_text(GITIGNORE)
            res = self.run_scan(broken, work)
            self.assertEqual(res["ok.txt"], (0, PASS_LINE))
            self.assertEqual(res["bad.txt"][0], 1)


if __name__ == "__main__":
    unittest.main()
