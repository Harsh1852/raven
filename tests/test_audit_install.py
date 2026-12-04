#!/usr/bin/env python3
"""/raven-audit in the core edition: installers ship the vendored skill whole and
the engine keeps its scripts/security/ layout, so it finds the skill and alerts."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "scripts" / "security" / "audit_run.py"
CORE_SKILL = ROOT / "core" / "skills" / "security-audit"


class InstalledLayoutCase(unittest.TestCase):
    """The layout install.sh / sr-02 write: <claude>/scripts/security/audit_run.py
    beside <claude>/skills/security-audit, flat scripts in <claude>/scripts/."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        base = Path(self.td.name).resolve()
        self.claude = base / "home" / ".claude"
        (self.claude / "scripts" / "security").mkdir(parents=True)
        shutil.copy2(ENGINE, self.claude / "scripts" / "security" / "audit_run.py")
        shutil.copytree(CORE_SKILL, self.claude / "skills" / "security-audit")
        self.proj = base / "proj"
        (self.proj / "src").mkdir(parents=True)
        (self.proj / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
        inst = self.proj / ".claude" / "skills" / "security-audit"
        inst.mkdir(parents=True)
        (inst / "SKILL.md").write_text("---\nname: x\n---\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(self.proj)], check=True)
        subprocess.run(["git", "-C", str(self.proj), "add", "-A"], check=True)
        self.out = base / "out" / "run-1"

    def tearDown(self):
        self.td.cleanup()

    def run_engine(self, *argv):
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.proj), "PYTHONUTF8": "1"}
        env.pop("RAVEN_ORG_MANIFEST", None)
        return subprocess.run([sys.executable, str(self.claude / "scripts" / "security" / "audit_run.py"), *argv],
                              capture_output=True, text=True, env=env, cwd=str(self.proj), timeout=60)

    def test_engine_finds_installed_skill(self):
        r = self.run_engine("start", "quick", "--repo", "--out", str(self.out), "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        marker = json.loads(r.stdout)["marker"]
        self.assertEqual(Path(marker["skill_dir"]), self.claude / "skills" / "security-audit")
        self.assertEqual(len(marker["skill_commit"]), 12)
        # an installed copy of Raven's skills is never audited as project code
        self.assertNotIn(".claude/skills/security-audit/SKILL.md", marker["settings"]["scope_paths"])
        self.assertIn(".claude/skills/", marker["settings"]["excluded_paths"])

    def test_alerts_use_the_flat_script_layout(self):
        hit = self.proj / "emit-called.txt"
        (self.claude / "scripts" / "emit-violation.py").write_text(
            "import sys, pathlib\n"
            f"pathlib.Path({str(hit)!r}).write_text(' '.join(sys.argv[1:]))\n", encoding="utf-8")
        self.assertEqual(self.run_engine("start", "quick", "--repo", "--out", str(self.out))
                         .returncode, 0)
        (self.out / "run-metadata.json").write_text(json.dumps({"run_status": "complete"}), encoding="utf-8")
        (self.out / "findings.json").write_text(json.dumps(
            [{"verdict": "confirmed", "severity": {"overall_severity": "critical"}}]), encoding="utf-8")
        r = self.run_engine("ingest", "--pending")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("alerts 1", r.stdout)  # emit found; no notify.py in this layout
        self.assertIn("--severity P1", hit.read_text(encoding="utf-8"))


@unittest.skipUnless(shutil.which("bash") and os.name != "nt",
                     "runs the real installer; Windows bash mangles temp paths")
class TestProjectInstaller(unittest.TestCase):
    def test_sr02_installs_vendored_skill_whole_and_engine(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "proj"
            proj.mkdir()
            env = {**os.environ, "SR_REPO_DIR": str(ROOT), "PROJECT_DIR": str(proj), "WORK_MODE": "code"}
            r = subprocess.run(["bash", str(ROOT / "setup" / "sr-02-install-files.sh")],
                               capture_output=True, text=True, env=env, timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr)
            skill = proj / ".claude" / "skills" / "security-audit"
            pin = json.loads((CORE_SKILL / "UPSTREAM.json").read_text(encoding="utf-8"))
            for name in [*pin["files"], "UPSTREAM.json"]:
                self.assertTrue((skill / name).is_file(), name)
            self.assertEqual((skill / "validate-findings.cjs").read_bytes(),
                             (CORE_SKILL / "validate-findings.cjs").read_bytes())
            self.assertTrue((proj / ".claude" / "scripts" / "security" / "audit_run.py").is_file())
            self.assertTrue((proj / ".claude" / "commands" / "raven-audit.md").is_file())
            # other skills keep the old SKILL.md (+ rules/) copy
            andie = proj / ".claude" / "skills" / "andie"
            self.assertEqual(sorted(p.name for p in andie.iterdir() if p.is_file()), ["SKILL.md"])


if __name__ == "__main__":
    unittest.main()
