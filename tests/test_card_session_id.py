#!/usr/bin/env python3
"""The card keeps the real session id: the card hook reads it from the hook payload."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CARD_HOOK = ROOT / "scripts" / "memory" / "memory-card-hook.py"
HOOK_RUN = ROOT / "scripts" / "ops" / "hook-run.py"


class CardSessionIdTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        base = Path(self._td.name)
        self.proj = base / "proj"
        self.home = base / "home"
        (self.proj / ".raven").mkdir(parents=True)
        self.home.mkdir()
        (self.proj / ".raven" / "manifest.json").write_text(
            '{"project": "sid-test"}', encoding="utf-8")
        self.env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                        CLAUDE_PROJECT_DIR=str(self.proj), PYTHONUTF8="1")
        self.env.pop("RAVEN_HOOK_RUN", None)
        self.card = self.proj / ".raven" / "memory" / "CARD.md"

    def _session_line(self) -> str:
        for line in self.card.read_text(encoding="utf-8").splitlines():
            if line.startswith("session_id:"):
                return line
        self.fail("no session_id line in the card")

    def _run_as_hook(self, payload, event="exit"):
        env = dict(self.env, RAVEN_HOOK_RUN=CARD_HOOK.name)
        ran = subprocess.run(
            [sys.executable, str(CARD_HOOK), "--event", event], cwd=self.proj, env=env,
            input=payload, capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)

    def test_real_id_from_the_hook_payload_lands_on_the_card(self):
        self._run_as_hook(json.dumps({"session_id": "cc149d92-5d05-4a79", "hook_event_name": "Stop"}))
        self.assertEqual(self._session_line(), "session_id: cc149d92-5d05-4a79")

    def test_a_later_write_with_the_same_id_keeps_it(self):
        payload = json.dumps({"session_id": "abc-123"})
        self._run_as_hook(payload, event="exit")
        self._run_as_hook(payload, event="exit")
        self.assertEqual(self._session_line(), "session_id: abc-123")

    def test_a_new_session_replaces_the_old_id(self):
        self._run_as_hook(json.dumps({"session_id": "first-session"}))
        self._run_as_hook(json.dumps({"session_id": "second-session"}))
        self.assertEqual(self._session_line(), "session_id: second-session")

    def test_odd_payloads_give_none_not_a_made_up_value(self):
        for payload in ("", "not json", "[]", '{"session_id": 7}', '{"session_id": ""}',
                        '{"session_id": "../../etc/passwd"}', '{"session_id": "' + "a" * 200 + '"}',
                        '{"other": "x"}'):
            with self.subTest(payload=payload[:30]):
                self._run_as_hook(payload)
                self.assertEqual(self._session_line(), "session_id: (none)")

    def test_a_caller_that_is_not_a_hook_never_waits_on_stdin(self):
        # stdin is an open pipe that is never closed: reading it would hang forever.
        proc = subprocess.Popen(
            [sys.executable, str(CARD_HOOK), "--event", "exit"], cwd=self.proj, env=self.env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            proc.wait(timeout=60)
        finally:
            proc.stdin.close()
            proc.stdout.close()
            proc.stderr.close()
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(self._session_line(), "session_id: (none)")

    def test_hook_run_marks_the_script_as_started_by_a_hook(self):
        out = self.proj / "seen.txt"
        probe = self.proj / "probe-hook.py"
        probe.write_text(
            "import os, pathlib\n"
            f"pathlib.Path({str(out)!r}).write_text(os.environ.get('RAVEN_HOOK_RUN', 'unset'))\n",
            encoding="utf-8")
        subprocess.run([sys.executable, str(HOOK_RUN), str(probe)], cwd=self.proj, env=self.env,
                       input="{}", capture_output=True, text=True, timeout=60)
        for _ in range(100):               # on Windows hook-run can return before the script ends
            if out.exists() and out.read_text(encoding="utf-8"):
                break
            time.sleep(0.1)
        self.assertEqual(out.read_text(encoding="utf-8"), "probe-hook.py")

    def test_through_hook_run_the_id_reaches_the_card(self):
        ran = subprocess.run(
            [sys.executable, str(HOOK_RUN), str(CARD_HOOK), "--event", "exit"], cwd=self.proj,
            env=self.env, input=json.dumps({"session_id": "via-hook-run-1"}),
            capture_output=True, text=True, timeout=60)
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        for _ in range(150):               # on Windows hook-run can return before the script ends
            if self.card.exists():
                break
            time.sleep(0.1)
        self.assertEqual(self._session_line(), "session_id: via-hook-run-1")


if __name__ == "__main__":
    unittest.main()
