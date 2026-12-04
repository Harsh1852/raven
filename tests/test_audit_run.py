#!/usr/bin/env python3
"""audit_run.py — settings precedence, org caps, marker lifecycle, ingest, diff scope, validator wrapper."""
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

    def ok_file(self):
        return self.proj / ".raven" / "state" / "model-ok.json"

    def grant(self, model, source="prompt", age=0):
        """What push-approve.py writes when the user types `use <model>`."""
        path = self.ok_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"schema": 1, "grants": {}}
        now = int(time.time()) - age
        data["grants"][model] = {"at": now, "expires": now + 600, "source": source}
        path.write_text(json.dumps(data), encoding="utf-8")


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
        self.grant("opus")
        code, _, err = self.run_cli("start", "quick", "--model", "opus", "--out", self.out(), "--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("opus is not allowed", err)
        code, _, _ = self.run_cli("start", "quick", "--out", self.out(), "--dry-run")
        self.assertEqual(code, 0)

    def test_budget_below_skill_reserve_refused(self):
        code, _, err = self.run_cli("start", "quick", "--budget", "5", "--out", self.out(), "--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("cannot fund quick", err)

    def test_opus_and_fable_need_the_users_typed_ok(self):
        for model in ("opus", "fable"):
            code, _, err = self.run_cli("start", "quick", "--model", model, "--out", self.out(), "--dry-run")
            self.assertEqual(code, 2, model)
            self.assertIn("Rule 8", err)
            self.assertIn(f"use {model}", err)
        self.grant("opus")
        code, out, err = self.run_cli("start", "quick", "--model", "opus", "--out", self.out(), "--dry-run", "--json")
        self.assertEqual(code, 0, err)
        s = json.loads(out)["settings"]
        self.assertEqual(s["model"], "opus")
        self.assertEqual(s["model_ok"]["source"], "prompt")
        self.assertTrue(self.ok_file().is_file(), "a dry run must not use up the OK")
        code, _, err = self.run_cli("start", "quick", "--model", "fable", "--out", self.out(), "--dry-run")
        self.assertEqual(code, 2, "an Opus OK does not cover Fable")

    def test_preflight_is_recorded_not_gated(self):
        code, out, err = self.run_cli("start", "quick", "--out", self.out(1), "--dry-run", "--json")
        self.assertEqual(code, 0, err)
        self.assertIsNone(json.loads(out)["settings"]["preflight"])
        self.assertFalse(Path(self.out(1)).exists(), "dry run writes nothing")
        self.assertIn("model-check call", json.loads(out)["estimate"]["basis"])
        code, out, _ = self.run_cli("start", "quick", "--out", self.out(1), "--dry-run")
        self.assertIn("MODEL CHECK: after your go-ahead", out)
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                self.run_cli("start", "quick", "--preflight", "maybe", "--out", self.out(1))
        self.assertEqual(cm.exception.code, 2)
        code, out, err = self.run_cli("start", "quick", "--preflight", "ok", "--out", self.out(1))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.marker()["settings"]["preflight"], "ok")
        self.assertIn("MODEL CHECK: ok", out)
        self.run_cli("stop")
        code, _, err = self.run_cli("start", "quick", "--out", self.out(2))  # no preflight: still starts
        self.assertEqual(code, 0, err)
        self.assertIsNone(self.marker()["settings"]["preflight"])

    def test_sonnet_needs_no_ok(self):
        code, out, err = self.run_cli("start", "quick", "--model", "sonnet", "--out", self.out(), "--dry-run", "--json")
        self.assertEqual(code, 0, err)
        self.assertIsNone(json.loads(out)["settings"]["model_ok"])

    def test_ok_is_used_up_by_one_real_start(self):
        self.grant("opus")
        self.grant("fable")
        code, _, err = self.run_cli("start", "quick", "--model", "fable", "--repo", "--out", self.out(1))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.marker()["settings"]["model_ok"]["model"], "fable")
        grants = json.loads(self.ok_file().read_text(encoding="utf-8"))["grants"]
        self.assertEqual(list(grants), ["opus"])  # the other model's OK is kept
        self.run_cli("stop")
        code, _, _ = self.run_cli("start", "quick", "--model", "fable", "--repo", "--out", self.out(2), "--dry-run")
        self.assertEqual(code, 2)
        self.run_cli("start", "quick", "--model", "opus", "--repo", "--out", self.out(3))
        self.assertFalse(self.ok_file().exists(), "file removed once no OK is left")

    def test_stale_or_forged_ok_is_refused(self):
        now = time.time()
        for g in ({"at": now - 700, "expires": now - 100},          # expired
                  {"at": now - 10, "expires": now + 7 * 86400},     # longer than 10 min
                  {"at": now + 600, "expires": now + 1000},         # from the future
                  {"at": "x", "expires": now + 60},
                  "yes"):
            with self.subTest(g=g):
                self.ok_file().parent.mkdir(parents=True, exist_ok=True)
                self.ok_file().write_text(json.dumps({"schema": 1, "grants": {"opus": g}}), encoding="utf-8")
                code, _, _ = self.run_cli("start", "quick", "--model", "opus", "--out", self.out(), "--dry-run")
                self.assertEqual(code, 2)

    def test_grant_command_writes_a_terminal_ok(self):
        code, out, _ = self.run_cli("grant", "fable")
        self.assertEqual(code, 0)
        self.assertIn("fable OK recorded", out)
        self.assertEqual(self.ar.read_model_ok(self.proj, "fable")["source"], "terminal")
        self.assertIsNone(self.ar.read_model_ok(self.proj, "opus"))
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                self.run_cli("grant", "sonnet")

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
        self.assertIn("Fable", " ".join(self.labels(data, "model")))
        self.caps(depths=["quick", "standard"], allow_opus=False, allow_fable=False, max_budget=30)
        data = self.options()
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
        for argv in (("deep",), ("standard", "--budget", "31"), ("quick", "--model", "opus"), ("quick", "--model", "fable"),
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
        self.assertEqual(self.run_cli("set", "model=fable")[0], 2)
        self.assertEqual(self.run_cli("set", "depth=huge")[0], 2)
        self.assertEqual(self.run_cli("set", "budget=2")[0], 2)
        self.assertEqual(self.run_cli("set", "color=red")[0], 2)
        self.assertEqual(self.run_cli("set", "budget=thorough")[0], 0)

    def test_opus_from_saved_config_is_refused(self):
        cfg = self.proj / ".raven" / "audit.json"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps({"model": "opus"}), encoding="utf-8")
        self.grant("opus")  # even with an OK, a saved default never picks Opus
        code, _, err = self.run_cli("start", "quick", "--repo", "--out", self.out(), "--dry-run")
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


class TestIngest(AuditRunCase):
    """ingest: one counts-only .raven/audit row, P1 alerts, a security_log.md entry, once."""

    FINDINGS = [
        {"verdict": "confirmed", "severity": {"overall_severity": "critical"},
         "title": "SECRET TITLE", "fingerprint": "fp-crit-1", "trace": "EXPLOIT TRACE"},
        {"verdict": "confirmed", "severity": {"overall_severity": "high"}, "fingerprint": "fp-high-2"},
        {"verdict": "confirmed", "severity": {"overall_severity": "medium"}, "fingerprint": "fp-med-3"},
        {"verdict": "confirmed", "severity": {"overall_severity": "low"}},
        {"verdict": "needs_validation"},
        {"verdict": "rejected"},
    ]

    def setUp(self):
        super().setUp()
        self.calls = []
        real_run = subprocess.run
        def fake_run(cmd, **kw):
            if len(cmd) > 1 and str(cmd[1]).endswith(("emit-violation.py", "notify.py")):
                self.calls.append((list(cmd), kw.get("cwd")))
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            return real_run(cmd, **kw)  # git calls made by start
        self.patch = mock.patch.object(self.ar.subprocess, "run", side_effect=fake_run)

    def start_run(self, status="complete", findings=None):
        self.assertEqual(self.run_cli("start", "quick", "--repo", "--preflight", "ok", "--out", self.out())[0], 0)
        run = Path(self.out())
        (run / "run-metadata.json").write_text(json.dumps({
            "run_status": status, "agents_spent": 14, "profile": "quick", "budget": 15,
            "source_ref": {"commit": "abc123", "dirty": False}}), encoding="utf-8")
        (run / "findings.json").write_text(json.dumps(self.FINDINGS if findings is None else findings),
                                           encoding="utf-8")
        return run

    def rows(self):
        out = []
        for f in sorted((self.proj / ".raven" / "audit").glob("*.log")):
            out += [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
        return [r for r in out if r.get("event") == "security_audit_run"]

    def test_pending_is_a_noop_without_a_marker_or_while_running(self):
        with self.patch:
            self.assertEqual(self.run_cli("ingest", "--pending")[0], 0)
            self.assertFalse((self.proj / ".raven" / "audit").exists())
            self.start_run(status="in_progress")
            self.assertEqual(self.run_cli("ingest", "--pending"), (0, "", ""))
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.marker()["status"], "active")
        self.assertEqual(self.calls, [])

    def test_finished_run_is_ingested_once_with_counts_only(self):
        with self.patch:
            self.start_run()
            code, out, _ = self.run_cli("ingest", "--pending")
            self.assertEqual(code, 0)
            self.assertIn("P1 2", out)
            self.assertEqual(self.run_cli("ingest", "--pending"), (0, "", ""))  # once
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r["by_verdict"], {"confirmed": 4, "needs_validation": 1, "rejected": 1})
        self.assertEqual(r["p_levels"], {"P1": 2, "P2": 1, "P3": 1})
        self.assertEqual(r["confirmed_by_severity"], {"critical": 1, "high": 1, "medium": 1, "low": 1})
        self.assertEqual((r["run_status"], r["abandoned"], r["agents_spent"]), ("complete", False, 14))
        self.assertEqual(r["settings"]["depth"], "quick")
        self.assertEqual(r["settings"]["model"], "sonnet")
        self.assertEqual(r["settings"]["preflight"], "ok")
        self.assertTrue(r["partial"])  # quick is partial
        self.assertEqual(r["source_commit"], "abc123")
        self.assertIsNotNone(r["duration_sec"])
        blob = json.dumps(r)
        for secret in ("SECRET TITLE", "EXPLOIT TRACE", "fp-crit-1", str(self.proj)):
            self.assertNotIn(secret, blob)
        m = self.marker()
        self.assertEqual(m["status"], "ended")
        self.assertIn("ingested_at", m)

    def test_alerts_only_for_confirmed_critical_and_high(self):
        with self.patch:
            self.start_run()
            self.run_cli("ingest", "--pending")
        emits = [c for c, _ in self.calls if c[1].endswith("emit-violation.py")]
        notes = [c for c, _ in self.calls if c[1].endswith("notify.py")]
        self.assertEqual((len(emits), len(notes)), (2, 2))
        self.assertIn("--severity", emits[0])
        self.assertEqual(emits[0][emits[0].index("--severity") + 1], "P1")
        self.assertIn("--event=incident", notes[0])
        self.assertTrue(all(cwd == str(self.proj) for _, cwd in self.calls))
        for c, _ in self.calls:
            self.assertNotIn("SECRET TITLE", " ".join(c))
            self.assertNotIn("EXPLOIT TRACE", " ".join(c))

    def test_alerts_are_capped(self):
        many = [{"verdict": "confirmed", "severity": {"overall_severity": "high"}}] * 13
        with self.patch:
            self.start_run(findings=many)
            self.run_cli("ingest", "--pending")
        emits = [c for c, _ in self.calls if c[1].endswith("emit-violation.py")]
        self.assertEqual(len(emits), self.ar.MAX_ALERTS)
        self.assertIn("+3 more", emits[-1][emits[-1].index("--detail") + 1])

    def test_no_alert_without_confirmed_high(self):
        with self.patch:
            self.start_run(findings=[{"verdict": "needs_validation"}])
            self.run_cli("ingest", "--pending")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.rows()[0]["p_levels"], {"P1": 0, "P2": 0, "P3": 0})

    def test_observation_entry_for_raven_harden(self):
        with self.patch:
            self.start_run()
            self.run_cli("ingest", "--pending")
        log = (self.proj / "docs" / "observations" / "security_log.md").read_text(encoding="utf-8")
        self.assertIn("— security-audit (vulnerability)", log)
        self.assertIn("**Status:** open", log)
        self.assertIn("`fp-crit-1` (critical)", log)
        self.assertNotIn("SECRET TITLE", log)
        self.assertNotIn("EXPLOIT TRACE", log)

    def test_expired_or_stopped_run_is_ingested_as_abandoned(self):
        with self.patch:
            self.start_run(status="in_progress")
            self.run_cli("stop")
            self.run_cli("ingest", "--pending")
        r = self.rows()[0]
        self.assertTrue(r["abandoned"])
        self.assertTrue(r["partial"])

    def test_ingest_run_dir_by_hand(self):
        with self.patch:
            run = self.start_run(findings=[])
            self.run_cli("stop")
            m = self.marker(); m.pop("ingested_at", None)
            code, _, err = self.run_cli("ingest")
            self.assertEqual(code, 2)
            self.assertIn("--run DIR", err)
            self.assertEqual(self.run_cli("ingest", "--run", str(run))[0], 0)
            self.assertIn("already ingested", self.run_cli("ingest", "--run", str(run))[1])
            self.assertEqual(self.run_cli("ingest", "--run", str(run), "--force")[0], 0)
            self.assertEqual(self.run_cli("ingest", "--run", str(self.out_base))[0], 2)
        self.assertEqual(len(self.rows()), 2)
        # the marker-based Stop hook does not ingest it a third time
        with self.patch:
            self.assertEqual(self.run_cli("ingest", "--pending"), (0, "", ""))
        self.assertEqual(len(self.rows()), 2)


class TestDiffScope(AuditRunCase):
    """--pr / --commit / --base on a fixture repo with an origin/main ref."""

    GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}

    def git(self, *argv):
        env = {**os.environ, **self.GIT_ENV}
        return subprocess.run(["git", "-C", str(self.proj), "-c", "commit.gpgsign=false", *argv],
                              check=True, capture_output=True, text=True, env=env).stdout.strip()

    def write(self, rel, text):
        f = self.proj / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")

    def setUp(self):
        super().setUp()
        self.write("src/auth.py", "def check(token):\n    return token == 'x'\n")
        self.write("src/views.py", "from auth import check\n\ndef view(t):\n    return check(t)\n")
        self.write("src/unrelated.py", "print('auth is a word here, not an import')\n")
        self.write("tools/run.sh", "python3 src/util.py\n")
        self.write("src/util.py", "x = 0\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.git("branch", "-M", "main")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("checkout", "-q", "-b", "feature")
        self.write("src/auth.py", "def check(token):\n    return token in ('x', 'y')\n")
        self.write("src/util.py", "x = 1\n")
        self.write("docs/a.md", "# changed doc\n")
        self.write("core/copy.py", "x = 3\n")  # mirror
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "feature work")
        self.write("main.py", "x = 9\n")
        self.git("rm", "-q", "src/unrelated.py")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "last")

    def settings(self, *argv):
        code, out, err = self.run_cli("start", *argv, "--out", self.out(), "--dry-run", "--json")
        self.assertEqual(code, 0, err)
        return json.loads(out)["settings"]

    def test_pr_scope_is_diff_plus_importers_minus_mirrors_and_docs(self):
        s = self.settings("--pr")
        self.assertEqual(s["scope_kind"], "pr")
        self.assertTrue(s["partial"])
        self.assertEqual(s["diff"]["ref"], "origin/main...HEAD")
        self.assertEqual(s["diff"]["base"], "main")
        # changed: auth.py, util.py, main.py (unrelated.py deleted; docs + core skipped)
        self.assertEqual(s["diff"]["changed"], 3)
        self.assertIn("src/views.py", s["scope_paths"])   # imports auth
        self.assertIn("tools/run.sh", s["scope_paths"])   # calls src/util.py by path
        for skipped in ("docs/a.md", "core/copy.py", "src/unrelated.py"):
            self.assertNotIn(skipped, s["scope_paths"])
        self.assertEqual(s["diff"]["importers"], 2)
        self.assertIsNone(s["baseline"])

    def test_commit_scope_is_that_commit_only(self):
        s = self.settings("--commit", "HEAD")
        self.assertEqual(s["scope_kind"], "commit")
        self.assertEqual(s["scope_paths"], ["main.py"])
        self.assertEqual(s["diff"]["ref"], self.git("rev-parse", "HEAD")[:12])
        s = self.settings("--commit", "HEAD~1")
        self.assertIn("src/auth.py", s["scope_paths"])
        self.assertIn("src/views.py", s["scope_paths"])

    def test_scope_errors(self):
        for argv, msg in ((["--pr", "--path", "src"], "different scopes"),
                          (["--pr", "--commit", "HEAD"], "different scopes"),
                          (["--base", "main"], "only applies to --pr"),
                          (["--pr", "--base", "nope"], "no origin/nope"),
                          (["--pr", "--base", "a..b;x"], "not a branch name"),
                          (["--commit", "deadbeef00"], "not a commit"),
                          (["--commit", "HEAD;rm"], "not a commit")):
            code, _, err = self.run_cli("start", *argv, "--out", self.out(), "--dry-run")
            self.assertEqual(code, 2, argv)
            self.assertIn(msg, err, argv)

    def test_no_diff_is_refused(self):
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        code, _, err = self.run_cli("start", "--pr", "--out", self.out(), "--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("no auditable changed files", err)

    def test_options_offer_this_pr_and_last_commit_with_counts(self):
        d = json.loads(self.run_cli("options")[1])
        scope = next(q for q in d["ask"] if q["key"] == "scope")
        by = {o["label"]: o for o in scope["options"]}
        self.assertLessEqual(len(scope["options"]), 4)
        self.assertEqual(by["This PR"]["args"], ["--pr"])
        self.assertEqual(by["Last commit"]["args"], ["--commit", "HEAD"])
        self.assertRegex(by["This PR"]["description"], r"^3 files .* \+ 2 that import them\. .*≈ \$")
        self.assertRegex(by["Last commit"]["description"], r"^1 files ")
        # chosen args start cleanly
        code, _, err = self.run_cli("start", *d["start_args"], *by["This PR"]["args"],
                                    "--out", self.out(), "--dry-run")
        self.assertEqual(code, 0, err)

    def test_options_hide_empty_diffs(self):
        self.write("docs/b.md", "# only docs\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "docs only")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        d = json.loads(self.run_cli("options")[1])
        labels = [o["label"] for q in d["ask"] if q["key"] == "scope" for o in q["options"]]
        self.assertNotIn("This PR", labels)
        self.assertNotIn("Last commit", labels)

    def test_options_with_pr_given_ask_no_scope(self):
        d = json.loads(self.run_cli("options", "--pr")[1])
        self.assertNotIn("scope", [q["key"] for q in d["ask"]])
        self.assertEqual(d["files_in_diff_scope"], 5)
        depth = next(q for q in d["ask"] if q["key"] == "depth")
        self.assertTrue(depth["options"][0]["label"].startswith("Quick"))  # small diff → quick

    def test_baseline_is_latest_complete_full_run(self):
        full = self.out_base / "full-1"
        full.mkdir(parents=True)
        (full / "architecture.md").write_text("# arch\n", encoding="utf-8")
        (full / "coverage-ledger.json").write_text("{}", encoding="utf-8")
        part = self.out_base / "part-2"
        part.mkdir()
        (part / "architecture.md").write_text("# arch\n", encoding="utf-8")
        (part / "coverage-ledger.json").write_text("{}", encoding="utf-8")
        state = self.proj / ".raven" / "state"
        state.mkdir(parents=True, exist_ok=True)
        (state / "audit-ingested.json").write_text(json.dumps([
            {"run_dir": str(full), "partial": False, "run_status": "complete"},
            {"run_dir": str(part), "partial": True, "run_status": "complete"}]), encoding="utf-8")
        s = self.settings("--pr")
        self.assertEqual(Path(s["baseline"]), full)
        code, out, _ = self.run_cli("start", "--pr", "--out", self.out(), "--dry-run")
        self.assertIn("- BASELINE: reuses architecture.md and coverage-ledger.json from", out)
        # start --json records it in the marker
        self.run_cli("start", "quick", "--pr", "--out", self.out(), "--json")
        m = self.marker()["settings"]
        self.assertEqual(Path(m["baseline"]), full)
        self.assertEqual(m["diff"]["changed"], 3)
        self.assertTrue(m["partial"])

    def test_briefing_says_when_recon_starts_fresh(self):
        _, out, _ = self.run_cli("start", "--pr", "--out", self.out(), "--dry-run")
        self.assertIn("SCOPE (pr origin/main...HEAD: 3 changed + 2 importing)", out)
        self.assertIn("recon starts fresh", out)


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
