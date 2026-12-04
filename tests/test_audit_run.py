#!/usr/bin/env python3
"""audit_run.py — settings precedence, org caps, marker lifecycle, validator wrapper."""
from __future__ import annotations

import io
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "security" / "audit_run.py"


def _load():
    spec = importlib.util.spec_from_file_location("audit_run_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class AuditRunCase(unittest.TestCase):
    def setUp(self):
        self.ar = _load()
        self.td = tempfile.TemporaryDirectory()
        base = Path(self.td.name).resolve()
        self.proj = base / "proj"
        self.out_base = base / "out"
        (self.proj / "src").mkdir(parents=True)
        (self.proj / "docs").mkdir()
        (self.proj / "core").mkdir()
        (self.proj / "src" / "app.py").write_text("print('x')\n", encoding="utf-8")
        (self.proj / "docs" / "a.md").write_text("# a\n", encoding="utf-8")
        (self.proj / "core" / "copy.py").write_text("x = 1\n", encoding="utf-8")
        (self.proj / "README.md").write_text("# r\n", encoding="utf-8")
        (self.proj / "main.py").write_text("x = 2\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(self.proj)], check=True)
        subprocess.run(["git", "-C", str(self.proj), "add", "-A"], check=True)
        self.env = mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.proj)})
        self.env.start()
        os.environ.pop("RAVEN_ORG_MANIFEST", None)
        self.ar.ORG_PATHS = (Path(".raven") / "manifest.org.json",)  # never read the host's org file

    def tearDown(self):
        self.env.stop()
        self.td.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = self.ar.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def out(self, n=1):
        return str(self.out_base / f"run-{n}")

    def marker(self):
        return json.loads((self.proj / ".raven" / "state" / "audit-run.json").read_text(encoding="utf-8"))


class TestSettings(AuditRunCase):
    def test_defaults_and_scope_skip_mirrors_and_docs(self):
        code, out, _ = self.run_cli("start", "--out", self.out(), "--dry-run", "--json")
        self.assertEqual(code, 0)
        s = json.loads(out)["settings"]
        self.assertEqual((s["depth"], s["budget"], s["model"]), ("standard", 50, "sonnet"))
        self.assertIn("src/", s["scope_paths"])
        self.assertIn("main.py", s["scope_paths"])
        for gone in ("docs/", "core/", "README.md"):
            self.assertNotIn(gone, s["scope_paths"])
        self.assertFalse(s["partial"])

    def test_option_beats_project_config(self):
        cfg = self.proj / ".raven" / "audit.json"
        cfg.parent.mkdir(parents=True)
        cfg.write_text(json.dumps({"depth": "deep", "budget": 90}), encoding="utf-8")
        _, out, _ = self.run_cli("start", "--out", self.out(), "--dry-run", "--json")
        s = json.loads(out)["settings"]
        self.assertEqual((s["depth"], s["budget"]), ("deep", 90))
        self.assertEqual(s["sources"]["depth"], ".raven/audit.json")
        _, out, _ = self.run_cli("start", "quick", "--budget", "20", "--out", self.out(), "--dry-run", "--json")
        s = json.loads(out)["settings"]
        self.assertEqual((s["depth"], s["budget"], s["sources"]["budget"]), ("quick", 20, "option"))

    def test_depth_default_budget(self):
        for depth, budget in (("quick", 15), ("standard", 50), ("deep", 120)):
            _, out, _ = self.run_cli("start", depth, "--out", self.out(), "--dry-run", "--json")
            self.assertEqual(json.loads(out)["settings"]["budget"], budget)

    def test_org_caps_refuse_not_lower(self):
        org = self.proj / ".raven" / "manifest.org.json"
        org.parent.mkdir(parents=True)
        org.write_text(json.dumps({"security_audit": {"max_budget": 30, "depths": ["quick", "standard"],
                                                      "allow_opus": False}}), encoding="utf-8")
        code, _, err = self.run_cli("start", "standard", "--out", self.out(), "--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("org cap 30", err)
        code, _, err = self.run_cli("start", "deep", "--budget", "20", "--out", self.out(), "--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("not allowed by org caps", err)
        code, _, err = self.run_cli("start", "quick", "--model", "opus", "--confirm-opus", "--out", self.out(), "--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("opus is not allowed", err)
        code, _, _ = self.run_cli("start", "quick", "--out", self.out(), "--dry-run")
        self.assertEqual(code, 0)

    def test_budget_below_skill_reserve_refused(self):
        code, _, err = self.run_cli("start", "quick", "--budget", "5", "--out", self.out(), "--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("cannot fund quick", err)

    def test_opus_needs_explicit_confirmation(self):
        code, _, err = self.run_cli("start", "quick", "--model", "opus", "--out", self.out(), "--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("Rule 8", err)
        code, out, _ = self.run_cli("start", "quick", "--model", "opus", "--confirm-opus",
                                    "--out", self.out(), "--dry-run", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["settings"]["model"], "opus")

    def test_out_inside_repo_or_used_refused(self):
        code, _, err = self.run_cli("start", "--out", str(self.proj / "audit"), "--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("inside the target", err)
        used = Path(self.out(7))
        used.mkdir(parents=True)
        (used / "x").write_text("x", encoding="utf-8")
        code, _, err = self.run_cli("start", "--out", str(used), "--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("already has files", err)

    def test_path_scope_is_partial_and_checked(self):
        _, out, _ = self.run_cli("start", "quick", "--path", "src", "--out", self.out(), "--dry-run", "--json")
        s = json.loads(out)["settings"]
        self.assertEqual((s["scope_kind"], s["scope_paths"], s["partial"]), ("paths", ["src/"], True))
        code, _, err = self.run_cli("start", "--path", "../elsewhere", "--out", self.out(), "--dry-run")
        self.assertEqual(code, 2)


class TestMarker(AuditRunCase):
    def test_dry_run_writes_nothing(self):
        code, out, _ = self.run_cli("start", "quick", "--out", self.out(), "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("Educate briefing", out)
        self.assertIn("go ahead", out)
        self.assertFalse((self.proj / ".raven").exists())
        self.assertFalse(Path(self.out()).exists())

    def test_start_writes_marker_and_run_dir_then_stop(self):
        code, out, _ = self.run_cli("start", "quick", "--out", self.out(), "--json")
        self.assertEqual(code, 0)
        m = self.marker()
        self.assertEqual(m["status"], "active")
        self.assertEqual(Path(m["run_dir"]), Path(self.out()).resolve())
        self.assertTrue(Path(self.out()).is_dir())
        self.assertAlmostEqual(m["expires_at"] - m["started_at"], 4 * 3600, delta=2)
        self.assertEqual(m["settings"]["budget"], 15)
        self.assertTrue(m["skill_dir"].endswith(os.path.join("skills", "security-audit")))
        self.assertIsNotNone(self.ar.read_marker(self.proj))
        # a second start while active is refused
        code, _, err = self.run_cli("start", "quick", "--out", self.out(2))
        self.assertEqual(code, 2)
        self.assertIn("already active", err)
        code, out, _ = self.run_cli("stop")
        self.assertEqual(code, 0)
        self.assertEqual(self.marker()["status"], "ended")
        self.assertIsNone(self.ar.read_marker(self.proj))

    def test_expired_marker_is_inactive(self):
        self.run_cli("start", "quick", "--out", self.out())
        m = self.marker()
        m["expires_at"] = time.time() - 1
        (self.proj / ".raven" / "state" / "audit-run.json").write_text(json.dumps(m), encoding="utf-8")
        self.assertIsNone(self.ar.read_marker(self.proj))


class TestOptions(AuditRunCase):
    def options(self, *argv):
        code, out, err = self.run_cli("options", *argv)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def caps(self, **caps):
        org = self.proj / ".raven" / "manifest.org.json"
        org.parent.mkdir(parents=True, exist_ok=True)
        org.write_text(json.dumps({"security_audit": caps}), encoding="utf-8")

    @staticmethod
    def labels(data, key):
        q = next((q for q in data["ask"] if q["key"] == key), None)
        return [o["label"] for o in q["options"]] if q else None

    def test_bare_command_asks_four_questions_shaped_for_ask_user_question(self):
        data = self.options()
        self.assertEqual([q["key"] for q in data["ask"]], ["scope", "depth", "budget", "model"])
        for q in data["ask"]:
            self.assertLessEqual(len(q["header"]), 12)
            self.assertTrue(q["question"].endswith("?"))
            self.assertTrue(2 <= len(q["options"]) <= 4, q)
            self.assertTrue(q["options"][0]["label"].endswith("(Recommended)"), q)
            for o in q["options"]:
                self.assertTrue(o["description"])
                self.assertIsInstance(o["args"], list)
        self.assertIn("$", " ".join(o["description"] for o in data["ask"][1]["options"]))

    def test_fully_specified_command_asks_nothing(self):
        data = self.options("quick", "--repo", "--budget", "default", "--model", "sonnet")
        self.assertEqual(data["ask"], [])
        data = self.options("deep", "--path", "src", "--budget", "40", "--model", "opus")
        self.assertEqual(data["ask"], [])

    def test_saved_defaults_are_not_asked(self):
        self.assertEqual(self.run_cli("set", "depth=quick", "budget=lean")[0], 0)
        keys = [q["key"] for q in self.options()["ask"]]
        self.assertEqual(keys, ["scope", "model"])

    def test_org_caps_hide_choices(self):
        self.caps(depths=["quick", "standard"], allow_opus=False, max_budget=30)
        data = self.options()
        self.assertNotIn("Deep", " ".join(self.labels(data, "depth")))
        self.assertIsNone(self.labels(data, "model"))  # only sonnet left → not asked
        self.assertEqual(data["auto"]["model"], "sonnet")
        for o in next(q for q in data["ask"] if q["key"] == "budget")["options"]:
            nums = [int(n) for n in re.findall(r"(?:quick|standard|deep) (\d+)", o["description"])]
            self.assertTrue(nums and max(nums) <= 30, o)

    def test_single_allowed_depth_is_resolved_not_asked(self):
        self.caps(depths=["quick"])
        data = self.options()
        self.assertIsNone(self.labels(data, "depth"))
        self.assertIn("quick", data["start_args"])

    def test_start_rejects_what_options_does_not_offer(self):
        self.caps(depths=["quick", "standard"], allow_opus=False, max_budget=30)
        for argv in (("deep",), ("standard", "--budget", "31"), ("quick", "--model", "opus", "--confirm-opus"),
                     ("quick", "--budget", "4")):
            code, _, err = self.run_cli("start", *argv, "--repo", "--out", self.out(), "--dry-run")
            self.assertEqual(code, 2, (argv, err))
        code, out, _ = self.run_cli("start", "standard", "--budget", "thorough", "--repo",
                                    "--out", self.out(), "--dry-run", "--json")
        self.assertEqual((code, json.loads(out)["settings"]["budget"]), (0, 30))  # capped preset, shown in options

    def test_chosen_args_start_cleanly(self):
        data = self.options()
        argv = list(data["start_args"])
        for q in data["ask"]:
            argv += q["options"][0]["args"]  # the recommended pick for every question
        code, out, err = self.run_cli("start", *argv, "--out", self.out(), "--dry-run", "--json")
        self.assertEqual(code, 0, err)

    def test_set_refuses_opus_and_bad_values(self):
        self.assertEqual(self.run_cli("set", "model=opus")[0], 2)
        self.assertEqual(self.run_cli("set", "depth=huge")[0], 2)
        self.assertEqual(self.run_cli("set", "budget=2")[0], 2)
        self.assertEqual(self.run_cli("set", "color=red")[0], 2)
        self.assertEqual(self.run_cli("set", "budget=thorough")[0], 0)

    def test_opus_from_saved_config_is_refused(self):
        cfg = self.proj / ".raven" / "audit.json"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps({"model": "opus"}), encoding="utf-8")
        code, _, err = self.run_cli("start", "quick", "--repo", "--confirm-opus", "--out", self.out(), "--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("saved default", err)

    def test_status_and_last(self):
        self.assertIn("no active run", self.run_cli("status")[1])
        self.run_cli("start", "quick", "--repo", "--out", self.out())
        self.assertTrue(json.loads(self.run_cli("status", "--json")[1])["active"])
        run = Path(self.out())
        (run / "run-metadata.json").write_text(json.dumps({"run_status": "incomplete",
                                                           "incomplete_reason": "validation_budget_exhausted"}),
                                               encoding="utf-8")
        (run / "findings.json").write_text(json.dumps([
            {"verdict": "confirmed", "severity": {"overall_severity": "critical"}, "title": "SECRET TITLE"},
            {"verdict": "needs_validation"}]), encoding="utf-8")
        last = json.loads(self.run_cli("last", "--json")[1])
        self.assertEqual(last["by_verdict"], {"confirmed": 1, "needs_validation": 1})
        self.assertEqual(last["confirmed_by_severity"], {"critical": 1})
        self.assertNotIn("SECRET TITLE", json.dumps(last))  # counts only


class TestRouteGate(AuditRunCase):
    GATE = ROOT / "scripts" / "routing" / "route-gate.py"

    def gate(self):
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "mkdir -p x"}})
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(self.proj))
        out = subprocess.run([shutil.which("python3") or "python", str(self.GATE)], input=payload,
                             capture_output=True, text=True, env=env, timeout=10)
        return "deny" if "deny" in out.stdout else "allow"

    def test_marker_stands_in_for_stale_stamp(self):
        self.assertEqual(self.gate(), "deny")  # no stamp, no marker
        self.run_cli("start", "quick", "--out", self.out())
        self.assertEqual(self.gate(), "allow")
        self.run_cli("stop")
        self.assertEqual(self.gate(), "deny")

    def test_overlong_marker_is_ignored(self):
        self.run_cli("start", "quick", "--out", self.out())
        m = self.marker()
        m["expires_at"] = m["started_at"] + 9 * 3600
        (self.proj / ".raven" / "state" / "audit-run.json").write_text(json.dumps(m), encoding="utf-8")
        self.assertEqual(self.gate(), "deny")


@unittest.skipUnless(shutil.which("node"), "node not installed")
class TestValidateWrapper(AuditRunCase):
    def test_valid_and_invalid_findings(self):
        good = self.out_base / "findings.json"
        good.parent.mkdir(parents=True)
        good.write_text("[]", encoding="utf-8")
        code = subprocess.run(["python3" if shutil.which("python3") else "python", str(SCRIPT),
                               "validate", "findings", str(good)], capture_output=True, text=True).returncode
        self.assertEqual(code, 0)
        bad = self.out_base / "bad.json"
        bad.write_text('[{"verdict": "confirmed"}]', encoding="utf-8")
        out = subprocess.run(["python3" if shutil.which("python3") else "python", str(SCRIPT),
                              "validate", "findings", str(bad)], capture_output=True, text=True)
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn("FAIL", out.stderr)

    def test_safe_read_refuses_hardlinks(self):
        f = self.out_base / "f.json"
        f.parent.mkdir(parents=True)
        f.write_text("[]", encoding="utf-8")
        try:
            os.link(f, self.out_base / "g.json")
        except OSError:
            self.skipTest("hard links unsupported here")
        with self.assertRaises(self.ar.SettingsError):
            self.ar.safe_read(f)


if __name__ == "__main__":
    unittest.main()
