#!/usr/bin/env python3
"""PreCompact: token-guard handler, hook wiring, and the docs-vs-reality row."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import locale
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / "scripts" / "guards" / "token-guard.py"
HOOK_RUN = ROOT / "scripts" / "ops" / "hook-run.py"

_spec = importlib.util.spec_from_file_location("token_guard", GUARD)
tg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tg)


class GuardRun(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.cwd = Path(self._td.name)

    def run_guard(self, stdin: str, *, env_extra=None, via_hook_run=False):
        env = dict(os.environ, PYTHONUTF8="1")
        env.pop("CLAUDE_HOOK_EVENT", None)
        env.update(env_extra or {})
        if via_hook_run:
            env["CLAUDE_PLUGIN_ROOT"] = str(ROOT)
            cmd = [sys.executable, str(HOOK_RUN), "scripts/guards/token-guard.py"]
        else:
            cmd = [sys.executable, str(GUARD)]
        return subprocess.run(cmd, input=stdin.encode("utf-8"), capture_output=True, cwd=self.cwd, env=env)

    def state(self):
        return json.loads((self.cwd / ".raven" / ".cache" / "token-guard-state.json").read_text(encoding="utf-8"))


class TestHandler(GuardRun):
    def test_prints_fixed_note_exits_0_and_records_state(self):
        for trigger in ("auto", "manual"):
            res = self.run_guard(json.dumps({"hook_event_name": "PreCompact", "trigger": trigger}))
            self.assertEqual(res.returncode, 0, trigger)
            self.assertEqual(res.stdout.decode("utf-8").strip(), tg.PRECOMPACT_NOTE)
            self.assertEqual(self.state()["last_trigger"], trigger)
            self.assertTrue(self.state()["last_compact"])

    def test_note_is_short_plain_and_points_at_the_card_and_search(self):
        note = tg.PRECOMPACT_NOTE
        self.assertLess(len(note), 500)
        self.assertIn(".raven/memory/CARD.md", note)
        self.assertIn('memory-search.py "<words>"', note)
        self.assertIn("${CLAUDE_PLUGIN_ROOT}/scripts/memory/memory-search.py", note)
        self.assertNotIn("raven-mem", note)
        self.assertFalse(note.lstrip().startswith("{"))  # plain text, not JSON

    def test_output_has_no_json_and_no_raven_mem_anywhere(self):
        res = self.run_guard(json.dumps({"hook_event_name": "PreCompact", "trigger": "auto"}))
        out = res.stdout.decode("utf-8") + res.stderr.decode("utf-8")
        self.assertNotIn("raven-mem", out)
        self.assertNotIn("additionalContext", out)
        self.assertNotIn("systemMessage", out)

    def test_never_blocks_and_writes_no_backup_file(self):
        for payload in (
            json.dumps({"hook_event_name": "PreCompact", "trigger": "auto", "custom_instructions": None}),
            json.dumps({"hook_event_name": "PreCompact", "trigger": "manual", "custom_instructions": "keep X"}),
        ):
            res = self.run_guard(payload)
            self.assertNotEqual(res.returncode, 2)
            self.assertEqual(res.returncode, 0)
        self.assertFalse((self.cwd / ".raven" / "session-backups").exists())

    def test_custom_instructions_are_not_echoed(self):
        res = self.run_guard(json.dumps({"hook_event_name": "PreCompact", "trigger": "manual",
                                         "custom_instructions": "SECRET-ish text"}))
        self.assertNotIn("SECRET-ish", res.stdout.decode("utf-8"))

    def test_bad_stdin_still_exits_0(self):
        for stdin in ("", "not json", "[1, 2]", "null", '"text"'):
            res = self.run_guard(stdin, env_extra={"CLAUDE_HOOK_EVENT": "PreCompact"})
            self.assertEqual(res.returncode, 0, repr(stdin))
            self.assertEqual(res.stdout.decode("utf-8").strip(), tg.PRECOMPACT_NOTE, repr(stdin))
            self.assertEqual(self.state()["last_trigger"], "unknown", repr(stdin))

    def test_unwritable_state_file_does_not_fail_the_hook(self):
        (self.cwd / ".raven").write_text("a file where a folder should be", encoding="utf-8")
        res = self.run_guard(json.dumps({"hook_event_name": "PreCompact", "trigger": "auto"}))
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout.decode("utf-8").strip(), tg.PRECOMPACT_NOTE)

    def test_stop_event_reports_last_compact_on_stderr_only(self):
        self.run_guard(json.dumps({"hook_event_name": "PreCompact", "trigger": "auto"}))
        res = self.run_guard(json.dumps({"hook_event_name": "Stop"}))
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout, b"")
        self.assertIn("Last compact:", res.stderr.decode("utf-8"))
        self.assertIn("(auto)", res.stderr.decode("utf-8"))
        self.assertNotIn("Backup at", res.stderr.decode("utf-8"))

    def test_runs_through_hook_run_wrapper(self):
        res = self.run_guard(json.dumps({"hook_event_name": "PreCompact", "trigger": "auto"}), via_hook_run=True)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout.decode("utf-8").strip(), tg.PRECOMPACT_NOTE)


class TestWiring(unittest.TestCase):
    def _hooks(self, rel):
        return json.loads((ROOT / rel).read_text(encoding="utf-8"))["hooks"]

    def test_precompact_entry_in_canonical_and_every_generated_config(self):
        for rel in (".claude/settings.json", "hooks/hooks.json", "plugin/settings.json", "core/hooks/settings.json"):
            groups = self._hooks(rel)["PreCompact"]
            self.assertEqual(len(groups), 1, rel)
            self.assertEqual(groups[0]["matcher"], "*", rel)
            (hook,) = groups[0]["hooks"]
            self.assertIn("scripts/guards/token-guard.py", hook["command"], rel)
            self.assertIn("hook-run.py", hook["command"], rel)
            self.assertIs(hook["async"], False, rel)  # an async hook cannot steer the summary
            self.assertEqual(hook["timeout"], 10, rel)

    def test_token_guard_still_runs_on_stop(self):
        stop = json.dumps(self._hooks(".claude/settings.json")["Stop"])
        self.assertIn("token-guard.py", stop)

    def test_core_copy_of_token_guard_is_identical(self):
        self.assertEqual(GUARD.read_bytes(), (ROOT / "core" / "scripts" / "token-guard.py").read_bytes())

    def test_generated_configs_match_canonical(self):
        env = dict(os.environ, PYTHONUTF8="1")
        res = subprocess.run([sys.executable, str(ROOT / "scripts" / "ops" / "export-hook-configs.py"), "--check"],
                             capture_output=True, env=env, cwd=ROOT)
        self.assertEqual(res.returncode, 0, res.stdout.decode("utf-8", "replace"))


class TestDocsVsReality(unittest.TestCase):
    def _module(self):
        spec = importlib.util.spec_from_file_location("docs_check", ROOT / "scripts" / "ops" / "check-docs-vs-reality.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_precompact_is_a_checked_event(self):
        self.assertIn("PreCompact", self._module().HOOK_EVENTS)

    def test_real_repo_passes(self):
        env = dict(os.environ, PYTHONUTF8="1")
        res = subprocess.run([sys.executable, str(ROOT / "scripts" / "ops" / "check-docs-vs-reality.py")],
                             capture_output=True, env=env, cwd=ROOT)
        self.assertEqual(res.returncode, 0, res.stdout.decode("utf-8", "replace"))
        self.assertIn("PASS", res.stdout.decode("utf-8"))

    def test_missing_claude_md_row_is_caught(self):
        text = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
        kept = [ln for ln in text.splitlines() if not ln.startswith("| `PreCompact`")]
        self.assertEqual(len(kept), len(text.splitlines()) - 1)  # the row exists today
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td) / "CLAUDE.md"
            enc = locale.getpreferredencoding(False) or "utf-8"
            tmp.write_bytes("\n".join(kept).encode(enc, errors="replace"))
            mod = self._module()
            mod.CLAUDE_MD = tmp
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = mod.main()
        self.assertEqual(rc, 1)
        self.assertIn("PreCompact: wired in settings.json but absent from CLAUDE.md table", out.getvalue())


if __name__ == "__main__":
    unittest.main()
