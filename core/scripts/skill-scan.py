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
# The verdict comes from risk_assessment.recommendation in the JSON report,
# read from stdout (SkillSpector 2.14 refuses --output on Windows). A SAFE
# report whose analysis was incomplete counts as warn. SkillSpector's exit
# code (0 safe / 1 risky / 2 failed) is only a cross-check.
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
    """Short lines for the first few findings: SkillSpector 2.14 calls them issues."""
    found = report.get("issues")
    if not isinstance(found, list):
        found = report.get("findings")
    if not isinstance(found, list):
        return []
    lines = []
    for f in found[:MAX_FINDINGS]:
        if not isinstance(f, dict):
            lines.append(str(f)[:200]); continue
        sev = f.get("severity") or f.get("level") or ""
        what = (f.get("pattern") or f.get("title") or f.get("message") or f.get("description")
                or f.get("rule") or f.get("id") or "finding")
        if f.get("category"):
            what = f"{f['category']}: {what}"
        matched = f.get("finding")
        if isinstance(matched, str) and matched.strip():
            what = f"{what} — {matched.strip()[:60]}"
        where = f.get("file") or f.get("path") or f.get("location") or ""
        if isinstance(where, dict):
            line_no = where.get("start_line")
            where = (where.get("file") or where.get("path") or "") + (f":{line_no}" if line_no else "")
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
       score, severity, findings (list of str), destination, notes (list of str),
       llm ({provider, model} when the LLM pass was asked for, else None)."""
    if llm and not provider:
        raise ValueError("the LLM pass needs a provider named by Raven's settings; "
                         "SkillSpector's default provider is never used")
    result = {"verdict": "fallback", "reason": "", "scanner": SCANNER, "version": None,
              "recommendation": None, "score": None, "severity": None, "findings": [],
              "destination": destination(llm, provider, model), "notes": [],
              "llm": {"provider": provider, "model": model} if llm else None}
    if not os.path.isdir(path):
        return _fallback(result, f"not a folder: {path}", path)

    exe = find_scanner()
    if not exe:
        return _fallback(result, "SkillSpector is not installed "
                         "(uv tool install --python 3.13 skillspector)", path)
    result["version"] = scanner_version(exe)
    if announce:
        print(f"SkillSpector {result['version'] or '(version unknown)'}: {result['destination']}")

    cmd = [exe, "scan", os.path.abspath(path), "--format", "json"]
    if not llm:
        cmd.insert(3, "--no-llm")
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
        err = " ".join((proc.stderr or proc.stdout or "no output").split())
        return _fallback(result, f"SkillSpector failed (exit 2): {err[:200]}", path)
    try:
        report = json.loads((proc.stdout or "").lstrip("\ufeff"))
        rec = report["risk_assessment"]["recommendation"]
    except (ValueError, KeyError, TypeError) as e:
        return _fallback(result, f"SkillSpector's JSON report could not be read: "
                         f"{type(e).__name__}: {e}", path)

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
    done = report.get("analysis_completeness")
    incomplete = report.get("execution_successful") is False or (
        isinstance(done, dict) and done.get("is_complete") is False)
    if incomplete and verdict == "pass":
        cov = done.get("coverage_percent") if isinstance(done, dict) else None
        result.update(verdict="warn", reason="SkillSpector: SAFE, but its analysis was incomplete"
                      + (f" ({cov}% covered)" if cov is not None else ""))
    if proc.returncode != expected:
        result["notes"].append(f"SkillSpector exited {proc.returncode} with "
                               f"{result['recommendation']}; the report's verdict is used")
    return result


# ── settings ─────────────────────────────────────────────────────────────────
# Team minimum: manifest skill_search.scanner
#   mode  off | auto | required   (required: no scanner → no install)
#   llm   off | offer | on | required
#         offer: ask in the terminal on CAUTION; on: team default, a person
#         may turn it off; required: team minimum
#   allowed_providers [..]  provider, model: the team's default LLM pass
# Personal: .raven/skillscan.json {mode, llm: on|off, provider, model}
#   only stricter than the team, only providers the team allows.
# No scanner block in the manifest = no team minimum.
#
# LLM precedence, highest first:
#   --no-llm > team required > --llm > personal setting > team default
#   > CAUTION prompt (offer) > off
# The LLM pass always needs a provider AND a model someone named. A model
# from the team file that names Opus or Fable is not used (Rule 8): those
# run only when the person types the model name.

LOCAL_FILE = os.path.join(".raven", "skillscan.json")
MODES = ("off", "auto", "required")
TEAM_LLM = ("off", "offer", "on", "required")
PROVIDER_OK = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,40}$")
MODEL_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/@+-]{0,120}$")
NEEDS_TYPED = re.compile(r"opus|fable", re.IGNORECASE)


def team_settings(manifest):
    """The manifest's scanner block, cleaned. None when the team set nothing."""
    sk = manifest.get("skill_search") if isinstance(manifest, dict) else None
    sc = sk.get("scanner") if isinstance(sk, dict) else None
    if not isinstance(sc, dict):
        return None
    allowed = sc.get("allowed_providers")
    return {
        "mode": sc.get("mode") if sc.get("mode") in MODES else "auto",
        "llm": sc.get("llm") if sc.get("llm") in TEAM_LLM else "offer",
        "allowed_providers": ([str(x) for x in allowed] if isinstance(allowed, list) else None),
        "provider": sc.get("provider") if isinstance(sc.get("provider"), str) else None,
        "model": sc.get("model") if isinstance(sc.get("model"), str) else None,
    }


def load_local(path=LOCAL_FILE):
    """.raven/skillscan.json as a dict; {} when missing or unreadable."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_local(data, path=LOCAL_FILE):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def provider_refusal(team, provider, model):
    """Why this provider/model can't be used, or None."""
    if not provider or not PROVIDER_OK.match(provider):
        return f"'{provider}' is not a provider name"
    if not model:
        return "a model name is required (the provider's default model is never used)"
    if not MODEL_OK.match(model):
        return f"'{model}' is not a model name"
    allowed = (team or {}).get("allowed_providers")
    if allowed is not None and provider not in allowed:
        return (f"the team allows only {', '.join(allowed) or 'no providers'} "
                f"(manifest skill_search.scanner.allowed_providers)")
    return None


def local_change_refusal(team, change):
    """Why a personal change would go below the team minimum, or None.
    change: {"mode": ...} or {"llm": "off"} or {"llm": "on", "provider", "model"}."""
    if team is None:
        team = {}
    if "mode" in change:
        if change["mode"] not in MODES:
            return f"unknown mode '{change['mode']}'"
        floor = team.get("mode")
        if floor and MODES.index(change["mode"]) < MODES.index(floor):
            return (f"the team minimum is mode '{floor}' "
                    f"(manifest skill_search.scanner.mode); a personal setting can only be stricter")
    if change.get("llm") == "off" and team.get("llm") == "required":
        return "the team requires the LLM pass (manifest skill_search.scanner.llm = required)"
    if change.get("llm") == "on":
        return provider_refusal(team, change.get("provider"), change.get("model"))
    return None


def settings(manifest, local=None, llm_flag=None, provider=None, model=None):
    """What this run does. llm_flag: True (--llm), False (--no-llm) or None.
    Returns {mode, llm: run|offer|off, provider, model, why: [str], unmet}.
    unmet: why a team-required LLM pass can't run (the install must stop), else None."""
    team = team_settings(manifest)
    local = load_local() if local is None else local
    why = []

    mode = "auto"
    if team:
        mode = team["mode"]; why.append(f"team mode {mode}")
    lm = local.get("mode")
    if lm in MODES and (not team or MODES.index(lm) >= MODES.index(team["mode"])):
        if lm != mode:
            why.append(f"personal mode {lm}")
        mode = lm
    elif lm in MODES:
        why.append(f"personal mode {lm} ignored: below the team minimum")

    # provider/model: typed (CLI) > personal > team
    if provider or model:
        prov, mod, src = provider or local.get("provider") or (team or {}).get("provider"), model, "command line"
    elif local.get("provider"):
        prov, mod, src = local.get("provider"), local.get("model"), "personal setting"
    else:
        prov, mod, src = (team or {}).get("provider"), (team or {}).get("model"), "team default"
    if src == "team default" and mod and NEEDS_TYPED.search(mod):
        why.append(f"team model {mod} not used: Opus/Fable run only when you type the name")
        mod = None
    refusal = provider_refusal(team, prov, mod) if (prov or mod) else "no provider or model set"

    team_llm = (team or {}).get("llm", "offer")
    local_llm = local.get("llm") if local.get("llm") in ("on", "off") else None
    if llm_flag is False:
        want, reason = "off", "--no-llm"
    elif team_llm == "required":
        want, reason = "run", "team requires the LLM pass"
    elif llm_flag is True:
        want, reason = "run", "--llm"
    elif local_llm:
        want, reason = ("run" if local_llm == "on" else "off"), f"personal setting llm {local_llm}"
    elif team and team_llm in ("on", "off"):
        want, reason = ("run" if team_llm == "on" else "off"), f"team default llm {team_llm}"
    elif team_llm == "offer":
        want, reason = "offer", "asks on CAUTION"
    else:
        want, reason = "off", "default"
    unmet = None
    if want != "off" and refusal:
        reason += f", but no LLM pass: {refusal}"
        if team_llm == "required":
            unmet = f"the team requires the LLM pass and {refusal}"
        want = "off"
    if mode == "off":
        why.append("LLM off (the scanner is off)")
        unmet = None
    else:
        why.append(f"LLM {want} ({reason})")
    if want == "off" or mode == "off":
        prov = mod = None
    elif src:
        why.append(f"provider {prov}, model {mod} from the {src}")
    return {"mode": mode, "llm": want if mode != "off" else "off",
            "provider": prov, "model": mod, "why": why,
            "unmet": unmet}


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
