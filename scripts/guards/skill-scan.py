#!/usr/bin/env python3

# =============================================================================
# Raven — Skill Scan v1.0
# Runs NVIDIA SkillSpector (Apache 2.0) on a skill folder and turns its report
# into one verdict. skill-search.py imports this module; it also runs alone.
#
# Usage:
#   python3 skill-scan.py <skill-folder>
#   python3 skill-scan.py <skill-folder> --llm --provider anthropic --model <model>
#
# Verdict (exit code when run alone):
#   pass     0   SkillSpector says SAFE
#   warn     1   SkillSpector says CAUTION
#   block    2   SkillSpector says DO_NOT_INSTALL
#   fallback 3   SkillSpector missing, failed, timed out or wrote bad JSON:
#                the caller runs Raven's own patterns instead. Never a pass.
#
# The verdict comes from risk_assessment.recommendation in the JSON report.
# SkillSpector's exit code (0 ok / 1 risky / 2 failed) is only a cross-check.
#
# Where data goes:
#   - The LLM pass is off unless asked for, and then only with a provider
#     named here. SkillSpector's own default provider is never used.
#   - Even with --no-llm, SkillSpector looks package names up on OSV.dev
#     unless SKILLSPECTOR_OSV_DB_PATH points at a local database.
# =============================================================================

import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

SCANNER = "skillspector"
TIMEOUT = 300  # seconds; a full LLM pass on a big skill can be slow
RECOMMENDATION = {"DO_NOT_INSTALL": "block", "CAUTION": "warn", "SAFE": "pass"}
EXIT_FOR = {"pass": 0, "warn": 1, "block": 2, "fallback": 3}
MAX_FINDINGS = 10


def find_scanner():
    """Path to the skillspector executable, or None."""
    return shutil.which(SCANNER)


def scanner_version(exe):
    """'1.2.3' from `skillspector --version`, or None."""
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"\d+(?:\.\d+)+\S*", (out.stdout or "") + (out.stderr or ""))
    return m.group(0) if m else None


def destination(llm, provider=None, model=None):
    """One line saying where the skill's contents and package names will go."""
    osv = os.environ.get("SKILLSPECTOR_OSV_DB_PATH")
    names = (f"package names checked against the local OSV database at {osv}" if osv
             else "package names are looked up on OSV.dev")
    if not llm:
        return f"LLM pass off: file contents stay on this machine; {names}."
    m = model or f"{provider}'s default model in SkillSpector"
    return (f"LLM pass on: file contents are sent to provider '{provider}' (model: {m}); "
            f"{names}.")


def write_audit(event, detail, path):
    """One JSON line in .raven/audit/YYYY-MM-DD.log. Never raises."""
    try:
        audit_dir = pathlib.Path(".raven/audit")
        audit_dir.mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc)
        entry = json.dumps({
            "ts":      now.isoformat(),
            "event":   event,
            "guard":   "skill-scan",
            "path":    str(path),
            "detail":  str(detail)[:300],
            "action":  "fallback_to_patterns",
            "dev":     os.environ.get("GIT_AUTHOR_EMAIL", os.environ.get("USER", "unknown")),
            "session": os.environ.get("CLAUDE_SESSION_ID", ""),
            "project": os.path.basename(os.getcwd()),
        })
        with open(audit_dir / f"{now.strftime('%Y-%m-%d')}.log", "a", encoding="utf-8") as f:
            f.write(entry + "\n")
    except Exception:
        pass


def child_env(llm, provider, model):
    """The scanner's environment. Provider and model are set here, never inherited."""
    env = dict(os.environ)
    env.pop("SKILLSPECTOR_PROVIDER", None)
    env.pop("SKILLSPECTOR_MODEL", None)
    if llm:
        env["SKILLSPECTOR_PROVIDER"] = provider
        if model:
            env["SKILLSPECTOR_MODEL"] = model
    return env


def summarize_findings(report):
    """Short lines for the first few findings, whatever field names the report uses."""
    found = report.get("findings")
    if not isinstance(found, list):
        return []
    lines = []
    for f in found[:MAX_FINDINGS]:
        if not isinstance(f, dict):
            lines.append(str(f)[:200]); continue
        sev = f.get("severity") or f.get("level") or ""
        what = (f.get("title") or f.get("message") or f.get("description")
                or f.get("rule") or f.get("id") or "finding")
        where = f.get("file") or f.get("path") or f.get("location") or ""
        if isinstance(where, dict):
            where = where.get("file") or where.get("path") or ""
        line = f"[{sev}] {what}" if sev else str(what)
        lines.append((f"{line} ({where})" if where else line)[:200])
    if len(found) > MAX_FINDINGS:
        lines.append(f"... and {len(found) - MAX_FINDINGS} more")
    return lines


def _fallback(result, reason, path):
    result.update(verdict="fallback", reason=reason)
    write_audit("skill_scan_fallback", reason, path)
    return result


def scan(path, llm=False, provider=None, model=None, timeout=TIMEOUT, announce=True):
    """Scans one skill folder. Returns a dict:
       verdict (pass|warn|block|fallback), reason, scanner, version, recommendation,
       score, severity, findings (list of str), destination, notes (list of str)."""
    if llm and not provider:
        raise ValueError("the LLM pass needs a provider named by Raven's settings; "
                         "SkillSpector's default provider is never used")
    result = {"verdict": "fallback", "reason": "", "scanner": SCANNER, "version": None,
              "recommendation": None, "score": None, "severity": None, "findings": [],
              "destination": destination(llm, provider, model), "notes": []}
    if not os.path.isdir(path):
        return _fallback(result, f"not a folder: {path}", path)

    exe = find_scanner()
    if not exe:
        return _fallback(result, "SkillSpector is not installed "
                         "(uv tool install --python 3.13 skillspector)", path)
    result["version"] = scanner_version(exe)
    if announce:
        print(f"SkillSpector {result['version'] or '(version unknown)'}: {result['destination']}")

    work = tempfile.mkdtemp(prefix="raven-skillscan-")
    out = os.path.join(work, "report.json")
    cmd = [exe, "scan", os.path.abspath(path), "--format", "json", "--output", out]
    if not llm:
        cmd.insert(3, "--no-llm")
    try:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=timeout,
                                  env=child_env(llm, provider, model))
        except subprocess.TimeoutExpired:
            return _fallback(result, f"SkillSpector took longer than {timeout}s", path)
        except OSError as e:
            # e.g. Windows WDAC blocking yara-python / ormsgpack
            return _fallback(result, f"SkillSpector could not start: {e}", path)

        if proc.returncode == 2:
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or ["no output"]
            return _fallback(result, f"SkillSpector failed (exit 2): {tail[0][:200]}", path)
        try:
            with open(out, encoding="utf-8-sig") as f:
                report = json.load(f)
            rec = report["risk_assessment"]["recommendation"]
        except (OSError, ValueError, KeyError, TypeError) as e:
            return _fallback(result, f"SkillSpector's JSON report could not be read: "
                             f"{type(e).__name__}: {e}", path)
    finally:
        shutil.rmtree(work, ignore_errors=True)

    verdict = RECOMMENDATION.get(str(rec).strip().upper())
    if verdict is None:
        return _fallback(result, f"unknown recommendation {rec!r}", path)
    risk = report.get("risk_assessment") or {}
    result.update(verdict=verdict, recommendation=str(rec).strip().upper(),
                  score=risk.get("score"), severity=risk.get("severity"),
                  findings=summarize_findings(report),
                  reason=f"SkillSpector: {str(rec).strip().upper()}")
    # exit code is secondary: note a mismatch, keep the JSON's verdict
    expected = 0 if verdict == "pass" else 1
    if proc.returncode != expected:
        result["notes"].append(f"SkillSpector exited {proc.returncode} with "
                               f"{result['recommendation']}; the report's verdict is used")
    return result


def main():
    p = argparse.ArgumentParser(description="Scan a skill folder with NVIDIA SkillSpector.")
    p.add_argument("path", help="skill folder")
    p.add_argument("--llm", action="store_true", help="run the LLM pass (needs --provider)")
    p.add_argument("--provider", help="SKILLSPECTOR_PROVIDER for the LLM pass")
    p.add_argument("--model", help="SKILLSPECTOR_MODEL for the LLM pass")
    p.add_argument("--json", action="store_true", help="print the result as JSON")
    a = p.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        r = scan(a.path, llm=a.llm, provider=a.provider, model=a.model, announce=not a.json)
    except ValueError as e:
        print(f"ERROR: {e}"); sys.exit(4)
    if a.json:
        print(json.dumps(r, indent=2))
    else:
        print(f"{r['verdict'].upper()}: {r['reason']}")
        for line in r["findings"] + r["notes"]:
            print(f"  {line}")
        if r["verdict"] == "fallback":
            print("  Raven's own patterns will be used instead.")
    sys.exit(EXIT_FOR[r["verdict"]])


if __name__ == "__main__":
    main()
