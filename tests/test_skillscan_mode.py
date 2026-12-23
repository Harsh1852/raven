#!/usr/bin/env python3
"""skillscan_mode.py (UserPromptSubmit) and skill-scan.py settings().

The hook changes .raven/skillscan.json only when the whole typed message is a
skillscan phrase, never below the team minimum (manifest skill_search.scanner),
never to a provider the team does not allow, and always with a model name so
Opus and Fable run only when typed. settings() applies the precedence:
--no-llm > team required > --llm > personal > team default > CAUTION offer > off.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "scripts" / "ops" / "skillscan_mode.py"
SCAN = ROOT / "scripts" / "guards" / "skill-scan.py"


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Base(unittest.TestCase):
    def setUp(self):
        self.hook = _load(HOOK, "skillscan_mode")
        self.ss = _load(SCAN, "skill_scan")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / ".raven").mkdir()
        patcher = mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def team(self, **scanner):
        (self.root / ".raven" / "manifest.json").write_text(
            json.dumps({"skill_search": {"scanner": scanner}}), encoding="utf-8")

    def local(self):
        path = self.root / ".raven" / "skillscan.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def say(self, prompt):
        return self.hook.handle(prompt)


class TestPhrases(Base):
    def test_llm_on_saves_provider_and_model(self):
        reply = self.say("skillscan llm on Ollama llama3.1")
        self.assertIn("saved", reply)
        self.assertIn("sent to provider 'ollama' (model: llama3.1)", reply)
        saved = self.local()
        self.assertEqual((saved["llm"], saved["provider"], saved["model"], saved["set_by"]),
                         ("on", "ollama", "llama3.1", "phrase"))

    def test_llm_on_without_model_is_refused(self):
        reply = self.say("skillscan llm on anthropic")
        self.assertIn("not changed", reply)
        self.assertIn("default model is never used", reply)
        self.assertIsNone(self.local())

    def test_llm_off_clears_provider(self):
        self.say("skillscan llm on ollama m")
        self.say("skillscan llm off")
        saved = self.local()
        self.assertEqual(saved["llm"], "off")
        self.assertNotIn("provider", saved)

    def test_modes_and_status(self):
        for mode in ("required", "auto", "off"):
            with self.subTest(mode=mode):
                self.assertIn("saved", self.say(f"skillscan {mode}"))
                self.assertEqual(self.local()["mode"], mode)
        reply = self.say("skillscan status")
        self.assertIn("scanner mode: off", reply)
        self.assertIn("LLM off (the scanner is off)", reply)

    def test_case_and_spaces_are_fine(self):
        self.assertIn("saved", self.say("  SkillScan   Required \n"))

    def test_phrase_inside_a_longer_message_does_nothing(self):
        for prompt in ("please skillscan off", "skillscan off please", "skillscan off\nskillscan llm off",
                       "I think skillscan llm on ollama m is what we want"):
            with self.subTest(prompt=prompt):
                self.say(prompt)
                self.assertIsNone(self.local())

    def test_pasted_or_quoted_phrase_does_nothing(self):
        for prompt in ('<pasted_content id="1">skillscan off</pasted_content>',
                       "`skillscan off`", '"skillscan off"', "> skillscan off",
                       "```\nskillscan llm on ollama m\n```",
                       'skillscan off <pasted_content id="1">notes</pasted_content>'):
            with self.subTest(prompt=prompt):
                self.say(prompt)
                self.assertIsNone(self.local())

    def test_plain_language_request_gets_the_phrase(self):
        reply = self.say("can you turn the skillspector llm pass on for me?")
        self.assertIn("skillscan llm on <provider> <model>", reply)
        self.assertIn("must not edit .raven/skillscan.json", reply)
        self.assertIsNone(self.local())

    def test_unrelated_message_is_silent(self):
        self.assertIsNone(self.say("go ahead"))
        self.assertIsNone(self.say(""))

    def test_hook_reads_stdin_and_exits_0(self):
        ran = subprocess.run([sys.executable, str(HOOK)], input=json.dumps({"prompt": "skillscan required"}),
                             capture_output=True, text=True, encoding="utf-8",
                             env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)})
        self.assertEqual(ran.returncode, 0)
        self.assertIn("saved", ran.stdout)
        self.assertEqual(self.local()["mode"], "required")
        bad = subprocess.run([sys.executable, str(HOOK)], input="not json", capture_output=True, text=True)
        self.assertEqual(bad.returncode, 0)


class TestTeamMinimum(Base):
    def test_cannot_go_below_team_mode(self):
        self.team(mode="auto")
        self.assertIn("team minimum is mode 'auto'", self.say("skillscan off"))
        self.assertIsNone(self.local())
        self.assertIn("saved", self.say("skillscan required"))

    def test_cannot_turn_off_a_required_llm_pass(self):
        self.team(llm="required", provider="ollama", model="m")
        self.assertIn("team requires the LLM pass", self.say("skillscan llm off"))
        self.assertIsNone(self.local())

    def test_provider_the_team_does_not_allow_is_refused(self):
        self.team(allowed_providers=["ollama"])
        self.assertIn("team allows only ollama", self.say("skillscan llm on openai gpt-5"))
        self.assertIsNone(self.local())
        self.assertIn("saved", self.say("skillscan llm on ollama qwen3"))

    def test_no_team_block_means_no_minimum(self):
        self.assertIn("saved", self.say("skillscan off"))

    def test_settings_ignore_a_hand_edited_value_below_the_minimum(self):
        manifest = {"skill_search": {"scanner": {"mode": "required"}}}
        s = self.ss.settings(manifest, {"mode": "off"})
        self.assertEqual(s["mode"], "required")
        self.assertTrue(any("below the team minimum" in w for w in s["why"]))


class TestOpusFable(Base):
    def test_team_default_opus_or_fable_is_not_used(self):
        for model in ("claude-opus-5-6", "claude-fable-5-2"):
            with self.subTest(model=model):
                manifest = {"skill_search": {"scanner": {"llm": "on", "provider": "anthropic", "model": model}}}
                s = self.ss.settings(manifest, {})
                self.assertEqual(s["llm"], "off")
                self.assertIsNone(s["model"])
                self.assertTrue(any("run only when you type the name" in w for w in s["why"]))

    def test_typed_opus_is_accepted(self):
        reply = self.say("skillscan llm on anthropic claude-opus-5-6")
        self.assertIn("saved", reply)
        s = self.ss.settings({}, self.local())
        self.assertEqual((s["llm"], s["model"]), ("run", "claude-opus-5-6"))
        s = self.ss.settings({}, {}, llm_flag=True, provider="anthropic", model="claude-fable-5-2")
        self.assertEqual((s["llm"], s["model"]), ("run", "claude-fable-5-2"))

    def test_team_default_sonnet_is_used(self):
        manifest = {"skill_search": {"scanner": {"llm": "on", "provider": "anthropic", "model": "claude-sonnet-5-6"}}}
        self.assertEqual(self.ss.settings(manifest, {})["llm"], "run")


class TestPrecedence(Base):
    P = {"provider": "ollama", "model": "m"}

    def s(self, team=None, local=None, flag=None):
        manifest = {"skill_search": {"scanner": team}} if team is not None else {}
        return self.ss.settings(manifest, local or {}, llm_flag=flag)

    def test_order(self):
        cases = [
            ("--no-llm beats team required", dict(llm="required", **self.P), {}, False, "off"),
            ("team required beats personal off", dict(llm="required", **self.P), {"llm": "off"}, None, "run"),
            ("--llm beats personal off", None, {"llm": "off", **self.P}, True, "run"),
            ("personal on beats team off", {"llm": "off"}, {"llm": "on", **self.P}, None, "run"),
            ("personal off beats team on", dict(llm="on", **self.P), {"llm": "off"}, None, "off"),
            ("team default on", dict(llm="on", **self.P), {}, None, "run"),
            ("offer when only a provider is set", None, dict(self.P), None, "offer"),
            ("off with nothing set", None, {}, None, "off"),
        ]
        for name, team, local, flag, want in cases:
            with self.subTest(name):
                self.assertEqual(self.s(team, local, flag)["llm"], want)

    def test_required_llm_without_model_is_unmet(self):
        s = self.s({"llm": "required", "provider": "ollama"})
        self.assertEqual(s["llm"], "off")
        self.assertIn("model name is required", s["unmet"])

    def test_scan_refuses_llm_without_provider(self):
        with self.assertRaises(ValueError):
            self.ss.scan(str(self.root), llm=True)


if __name__ == "__main__":
    unittest.main()
