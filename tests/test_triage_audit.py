#!/usr/bin/env python3
"""Triage names the owner of a full security audit instead of staying silent (Rule 6)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRIAGE = ROOT / "scripts" / "routing" / "triage-router.py"


class TestTriageAuditHint(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)

    def tearDown(self):
        self.td.cleanup()

    def _run(self, prompt: str):
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(self.root), PROMPT=prompt, PYTHONUTF8="1")
        out = subprocess.run([sys.executable, str(TRIAGE)], cwd=self.root, env=env,
                             capture_output=True, text=True, timeout=15)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout) if out.stdout.strip() else None

    def test_audit_asks_get_a_visible_hint(self):
        for prompt in ("security audit this codebase", "audit this repo", "pen test the login api",
                       "threat model the uploader", "run a full security review"):
            body = self._run(prompt)
            self.assertIsNotNone(body, prompt)
            self.assertIn("security-audit", body["systemMessage"], prompt)
            self.assertIn("RAVEN AUDIT HINT", body["hookSpecificOutput"]["additionalContext"], prompt)

    def test_hint_rides_along_with_an_andie_offer(self):
        body = self._run("the push gate is broken, then audit this repo")
        self.assertIn("andie-jr", body["systemMessage"])
        self.assertIn("security-audit", body["systemMessage"])

    def test_non_audit_prompts_stay_silent(self):
        for prompt in ("show me the audit log", "explain the push gate", "what is in the audit trail"):
            self.assertIsNone(self._run(prompt), prompt)


if __name__ == "__main__":
    unittest.main()
