#!/usr/bin/env python3
"""
audit_run.py — run engine for /raven-audit (Cloudflare security-audit skill, vendored).

Stdlib only. Resolves the settings of one full audit, writes the audit-run
marker the gates recognise, and prints the Educate briefing.

  start [quick|standard|deep] [--repo | --path P... | --pr [--base B] | --commit SHA]
        [--budget N|lean|default|thorough] [--model sonnet|opus|fable]
        [--out DIR] [--preflight ok|skipped] [--dry-run] [--json]
                            opus / fable (Rule 8) need the user's typed OK: a
                            message starting `use opus` / `use fable` (recorded by
                            push-approve.py in .raven/state/model-ok.json, 10 min,
                            used up by start)
                            --preflight: what the command's one-call model
                            check found (ok) or that it could not run (skipped).
                            Recorded in the marker and the ingested row only;
                            the engine cannot verify it and never gates on it
                            --pr / --commit: the changed files (minus mirrors and
                            docs) plus files that import or call them; partial;
                            reuses the latest complete full run's recon
  options [same settings]   JSON: the questions still to ask (valid choices only)
  set key=value… [--unset K] save project defaults in .raven/audit.json
  status | last [--json]    the active run / counts from the latest run folder
  ingest --run DIR | --pending
                            one .raven/audit row (counts only), emit-violation +
                            notify per confirmed critical/high, a security_log.md
                            entry for /raven-harden; --pending is the Stop hook
  stop                      end the active run (marker → ended)
  node-check                one line for setup: direct | wrapper | missing (Node)
  grant opus|fable          the same OK, typed by the user in their own terminal
                            (hosts without Raven's hooks; push-gate denies it to
                            the model on Claude Code)
  validate findings|ledger FILE
                            run the vendored validator read-only; on hosts
                            whose Node lacks O_NOFOLLOW (Windows) Raven does
                            the safe-open checks in Python and calls the
                            validator's exported functions.

Settings precedence: options → .raven/audit.json → org caps
(manifest.org.json) → defaults. Org caps are limits: a value above a cap is
an error, never silently lowered.

The marker (.raven/state/audit-run.json) lets route-gate accept the run in
place of the 600 s router stamp and lets push-gate allow writes inside the
run folder only. It expires after 4 hours. Repo writes still need go ahead.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

RAVEN_HOME = Path(__file__).resolve().parents[2]
SKILL_DIR = RAVEN_HOME / "skills" / "security-audit"
MARKER_REL = Path(".raven") / "state" / "audit-run.json"
PROJECT_CFG_REL = Path(".raven") / "audit.json"
MARKER_TTL_SEC = 4 * 3600

DEPTHS = ("quick", "standard", "deep")
MODELS = ("sonnet", "opus", "fable")
GATED_MODELS = ("opus", "fable")  # Rule 8: never auto-selected, typed OK per run
MODEL_OK_REL = Path(".raven") / "state" / "model-ok.json"
MODEL_OK_TTL_SEC = 600
DEFAULT_BUDGET = {"quick": 15, "standard": 50, "deep": 120}
# Skill rule: 4 reconnaissance calls + critic reserve + at least one verifier.
MIN_BUDGET = {"quick": 4 + 1 + 1, "standard": 4 + 2 + 1, "deep": 4 + 2 + 1}
DEFAULT_DEPTH = "standard"  # the skill's own default profile
# Budget presets, as a share of the depth's default (never below the reserve,
# never above an org cap — the cap is shown in the option, not applied silently).
BUDGET_PRESETS = {"lean": 0.6, "default": 1.0, "thorough": 1.6}
SMALL_TARGET_FILES = 15  # at or below: recommend quick
DEFAULT_MODEL = "sonnet"
# Mirrors and docs: copies of the engine, generated editions and prose.
DEFAULT_EXCLUDES = (
    "core/", "plugin/", "raven-core/", ".claude/scripts/", ".claude/skills/", "directory/", "docs/",
    ".git/", ".raven/", "node_modules/",
)
ORG_PATHS = (
    Path(".raven") / "manifest.org.json",
    Path("/usr/local/raven/manifest.org.json"),
    Path("C:/Program Files/Raven/manifest.org.json"),
)
# Per agent invocation, estimate only (not billed). Measured 2026-12-04:
# quick/15 agents on Sonnet 5.5 = $4.66 in 11 min (8 files); standard on Opus
# 5.5 ≈ $105 / ~68 agents in ~86 min (~60 files). See docs/SECURITY-AUDIT.md.
# sonnet / opus measured (docs/SECURITY-AUDIT.md); fable = 2x opus by list price
# ($8/$40 vs $4/$20 per MTok), time not measured (opus figure used).
USD_PER_AGENT = {"sonnet": 0.35, "opus": 1.60, "fable": 3.20}
MIN_PER_AGENT = {"sonnet": 0.75, "opus": 1.30, "fable": 1.30}


class SettingsError(ValueError):
    """A requested setting is invalid or above an org cap."""


# ── paths ────────────────────────────────────────────────────────────────────

def project_root() -> Path:
    env = os.environ.get("CLAUDE_PROJECT_DIR")
    if env:
        return Path(env).resolve()
    try:
        out = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True,
                             text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            return Path(out.stdout.strip()).resolve()
    except (OSError, subprocess.SubprocessError):
        pass
    return Path.cwd().resolve()


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ── settings ─────────────────────────────────────────────────────────────────

def org_caps(root: Path) -> dict:
    """security_audit block of the org manifest: max_budget, depths, allow_opus, allow_fable."""
    candidates = []
    env = os.environ.get("RAVEN_ORG_MANIFEST", "")
    if env and "://" not in env:
        candidates.append(Path(env))
    candidates += [root / p if not p.is_absolute() else p for p in ORG_PATHS]
    for p in candidates:
        data = _read_json(p)
        if isinstance(data, dict) and isinstance(data.get("security_audit"), dict):
            caps = dict(data["security_audit"])
            caps["_source"] = str(p)
            return caps
    return {}


def project_cfg(root: Path) -> dict:
    data = _read_json(root / PROJECT_CFG_REL)
    return data if isinstance(data, dict) else {}


def repo_name(root: Path) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "-", root.name) or "repo"


def default_out(root: Path) -> Path:
    base = Path.home() / "security-audit-skill" / repo_name(root)
    n = 1
    while (base / f"run-{n}").exists():
        n += 1
    return base / f"run-{n}"


def default_scope(root: Path, excludes=DEFAULT_EXCLUDES) -> list:
    """Top-level tracked entries minus mirrors and docs (dirs end with '/')."""
    names = set()
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files"], capture_output=True,
                             text=True, timeout=20)
        files = out.stdout.splitlines() if out.returncode == 0 else []
    except (OSError, subprocess.SubprocessError):
        files = []
    if not files:
        files = [p.name + ("/x" if p.is_dir() else "") for p in root.iterdir()]
    for f in files:
        head, sep, _ = f.partition("/")
        names.add(head + "/" if sep else head)
    keep = []
    for n in sorted(names):
        if any(n == e or n.startswith(e) or (e.endswith("/") and (n + "/").startswith(e)) for e in excludes):
            continue
        if not n.endswith("/") and n.lower().endswith(".md"):
            continue  # top-level prose (README, CHANGELOG, …) is docs
        keep.append(n)
    # nested mirror (.claude/scripts/) is excluded below the .claude/ entry
    return keep


# ── diff scope (--pr / --commit) ─────────────────────────────────────────────

SOURCE_EXT = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".rb", ".java", ".kt",
              ".rs", ".php", ".sh", ".bash", ".ps1", ".cs", ".swift", ".c", ".h", ".cc", ".cpp",
              ".scala", ".lua", ".pl"}
MAX_IMPORTERS = 40
MAX_SCAN_BYTES = 512 * 1024
_IMPORT_LINE = re.compile(r"\b(import|from|require|include|source|load|use|using)\b")


def _git(root: Path, *argv) -> list | None:
    try:
        out = subprocess.run(["git", "-C", str(root), *argv], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.splitlines() if out.returncode == 0 else None


def _excluded(f: str, excludes=DEFAULT_EXCLUDES) -> bool:
    return any(f.startswith(e) for e in excludes) or ("/" not in f and f.lower().endswith(".md"))


def default_base(root: Path) -> str:
    head = _git(root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if head and head[0].startswith("origin/"):
        return head[0][len("origin/"):]
    for b in ("main", "master"):
        if _git(root, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{b}"):
            return b
    return "main"


def diff_scope(root: Path, kind: str, base: str | None = None, sha: str | None = None) -> tuple:
    """(changed files that still exist, minus mirrors/docs; a ref label). Raise SettingsError."""
    if kind == "pr":
        base = base or default_base(root)
        if not re.fullmatch(r"[A-Za-z0-9._/-]+", base) or base.startswith("-"):
            raise SettingsError(f"--base {base!r} is not a branch name")
        if not _git(root, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{base}"):
            raise SettingsError(f"no origin/{base} here: `git fetch origin {base}` or pass --base")
        files = _git(root, "diff", "--name-only", f"origin/{base}...HEAD")
        ref = f"origin/{base}...HEAD"
    else:
        sha = sha or "HEAD"
        if not re.fullmatch(r"[A-Za-z0-9._/~^-]+", sha) or sha.startswith("-"):
            raise SettingsError(f"--commit {sha!r} is not a commit")
        full = _git(root, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}")
        if not full:
            raise SettingsError(f"--commit {sha!r} is not a commit in this repo")
        files = _git(root, "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", full[0])
        ref = full[0][:12]
    if files is None:
        raise SettingsError(f"git diff failed for {ref}")
    keep = sorted({f for f in files if f and not _excluded(f) and (root / f).is_file()})
    return keep, ref


def importers(root: Path, changed: list, candidates: list) -> list:
    """In-scope source files that import a changed module or call a changed file by path."""
    stems, paths = set(), set()
    for f in changed:
        p = Path(f)
        if p.suffix.lower() not in SOURCE_EXT:
            continue
        stem = p.parent.name if p.stem in ("__init__", "index", "mod", "main") else p.stem
        if len(stem) >= 3:
            stems.add(stem)
        paths.add(f)
    if not stems and not paths:
        return []
    word = re.compile(r"(?<![A-Za-z0-9_])(" + "|".join(sorted(map(re.escape, stems))) + r")(?![A-Za-z0-9_])") if stems else None
    out, done = [], set(changed)
    for f in candidates:
        if f in done or Path(f).suffix.lower() not in SOURCE_EXT:
            continue
        fp = root / f
        try:
            if fp.stat().st_size > MAX_SCAN_BYTES:
                continue
            text = fp.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        hit = any(p in text for p in paths) or (word is not None and any(
            _IMPORT_LINE.search(line) and word.search(line) for line in text.splitlines()))
        if hit:
            out.append(f)
            if len(out) >= MAX_IMPORTERS:
                break
    return sorted(out)


def latest_baseline(root: Path) -> str | None:
    """The latest ingested complete, non-partial run that still has its recon files."""
    for d in reversed(_ingested(root)):
        if d.get("partial") is False and d.get("run_status") in ("complete", "completed"):
            run = Path(str(d.get("run_dir", "")))
            if (run / "architecture.md").is_file() and (run / "coverage-ledger.json").is_file():
                return str(run)
    return None


def resolve(args, root: Path) -> dict:
    """Merge options → project config → org caps → defaults. Raise SettingsError."""
    cfg, caps = project_cfg(root), org_caps(root)
    src = {}

    def pick(key, cli_val, default):
        if cli_val is not None:
            src[key] = "option"
            return cli_val
        if cfg.get(key) is not None:
            src[key] = ".raven/audit.json"
            return cfg[key]
        src[key] = "default"
        return default

    depth = pick("depth", getattr(args, "depth", None), DEFAULT_DEPTH)
    if depth not in DEPTHS:
        raise SettingsError(f"depth must be one of {', '.join(DEPTHS)} (got {depth!r})")
    if depth not in allowed_depths(caps):
        raise SettingsError(f"depth {depth!r} is not allowed by org caps ({caps.get('_source')})")

    budget = pick("budget", getattr(args, "budget", None), DEFAULT_BUDGET[depth])
    cap = caps.get("max_budget") if isinstance(caps.get("max_budget"), int) else None
    if isinstance(budget, str) and budget in BUDGET_PRESETS:
        budget = preset_budget(depth, budget, cap)
    try:
        budget = int(budget)
    except (TypeError, ValueError):
        raise SettingsError(f"budget must be an integer or one of {', '.join(BUDGET_PRESETS)} (got {budget!r})")
    if budget < MIN_BUDGET[depth]:
        raise SettingsError(
            f"budget {budget} cannot fund {depth}: the skill reserves {MIN_BUDGET[depth]} agents "
            f"(4 reconnaissance, critics, 1 verifier)")
    if cap is not None and budget > cap:
        raise SettingsError(f"budget {budget} is above the org cap {cap} ({caps.get('_source')})")

    model = pick("model", getattr(args, "model", None), DEFAULT_MODEL)
    if model not in MODELS:
        raise SettingsError(f"model must be one of {', '.join(MODELS)} (got {model!r})")
    model_ok = None
    if model in GATED_MODELS:
        if src["model"] != "option":
            raise SettingsError(f"{model} cannot come from a saved default (Rule 8: never auto-"
                                f"{model.capitalize()}); pass --model {model} per run")
        if caps.get(f"allow_{model}") is False:
            raise SettingsError(f"{model} is not allowed by org caps ({caps.get('_source')})")
        model_ok = read_model_ok(root, model)
        if not model_ok:
            raise SettingsError(f"{model} needs the user's typed OK (Rule 8): ask them to send a message "
                                f"that starts with `use {model}`, then run this again "
                                f"(the OK lasts 10 min and covers one run)")

    out = getattr(args, "out", None)
    if out:
        src["out"] = "option"
        run_dir = Path(os.path.expanduser(out)).resolve()
    elif cfg.get("out_base"):
        src["out"] = ".raven/audit.json"
        base = Path(os.path.expanduser(str(cfg["out_base"]))).resolve() / repo_name(root)
        n = 1
        while (base / f"run-{n}").exists():
            n += 1
        run_dir = base / f"run-{n}"
    else:
        src["out"] = "default"
        run_dir = default_out(root)
    check_run_dir(run_dir, root)

    paths = getattr(args, "path", None) or []
    pr, commit, base = getattr(args, "pr", False), getattr(args, "commit", None), getattr(args, "base", None)
    given = [n for n, v in (("--repo", getattr(args, "repo", False)), ("--path", paths),
                            ("--pr", pr), ("--commit", commit)) if v]
    if len(given) > 1:
        raise SettingsError(f"{' and '.join(given)} are different scopes; pick one")
    if base and not pr:
        raise SettingsError("--base only applies to --pr")
    diff, baseline = None, None
    if pr or commit:
        src["scope"] = "option"
        kind = "pr" if pr else "commit"
        changed, ref = diff_scope(root, kind, base=base, sha=commit)
        if not changed:
            raise SettingsError(f"no auditable changed files in {ref} (mirrors, docs and deleted files are skipped)")
        extra = importers(root, changed, _scope_files(root))
        scope, scope_kind = changed + extra, kind
        baseline = latest_baseline(root)
        diff = {"ref": ref, "base": (base or default_base(root)) if pr else None,
                "changed": len(changed), "importers": len(extra),
                "importers_capped": len(extra) >= MAX_IMPORTERS}
    elif paths:
        src["scope"] = "option"
        scope = []
        for p in paths:
            ap = (root / p).resolve()
            if not _inside(ap, root) or not ap.exists():
                raise SettingsError(f"--path {p!r} is not an existing path inside {root}")
            rel = ap.relative_to(root.resolve()).as_posix() or "."
            scope.append(rel + "/" if ap.is_dir() and rel != "." else rel)
        scope_kind = "paths"
    else:
        src["scope"] = "option" if getattr(args, "repo", False) else "default"
        scope = default_scope(root)
        scope_kind = "repo"

    return {
        "depth": depth, "budget": budget, "model": model, "run_dir": str(run_dir),
        "scope_kind": scope_kind, "scope_paths": scope,
        "excluded_paths": list(DEFAULT_EXCLUDES) if scope_kind == "repo" else [],
        "partial": scope_kind != "repo" or depth == "quick",
        "diff": diff, "baseline": baseline, "base": (diff or {}).get("ref"), "model_ok": model_ok,
        "sources": src, "org_caps": {k: v for k, v in caps.items() if k != "_source"},
        "org_caps_source": caps.get("_source"),
    }


def preset_budget(depth: str, preset: str, cap=None) -> int:
    n = max(MIN_BUDGET[depth], round(DEFAULT_BUDGET[depth] * BUDGET_PRESETS[preset]))
    return min(n, cap) if cap is not None else n


def allowed_depths(caps: dict) -> list:
    allowed = caps.get("depths")
    depths = [d for d in DEPTHS if not isinstance(allowed, list) or d in allowed]
    cap = caps.get("max_budget")
    if isinstance(cap, int):
        depths = [d for d in depths if MIN_BUDGET[d] <= cap]  # cannot be funded at all
    return depths


def allowed_models(caps: dict) -> list:
    return [m for m in MODELS if m not in GATED_MODELS or caps.get(f"allow_{m}") is not False]


def read_model_ok(root: Path, model: str) -> dict | None:
    """The user's Rule 8 OK for this model, if fresh: {at, expires, source}."""
    data = _read_json(root / MODEL_OK_REL)
    grants = data.get("grants") if isinstance(data, dict) else None
    g = grants.get(model) if isinstance(grants, dict) else None
    if not isinstance(g, dict):
        return None
    try:
        at, exp = float(g["at"]), float(g["expires"])
    except (KeyError, TypeError, ValueError):
        return None
    now = time.time()
    if not (at - 5 <= now < exp) or exp - at > MODEL_OK_TTL_SEC + 5:
        return None
    return {"model": model, "at": int(at), "expires": int(exp), "source": str(g.get("source") or "")}


def consume_model_ok(root: Path, model: str) -> None:
    """One OK, one run: drop this model's grant once the run has started."""
    path = root / MODEL_OK_REL
    data = _read_json(path)
    if not isinstance(data, dict) or not isinstance(data.get("grants"), dict):
        return
    data["grants"].pop(model, None)
    if data["grants"]:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    else:
        path.unlink(missing_ok=True)


def check_run_dir(run_dir: Path, root: Path) -> None:
    """Skill rule: a new directory outside the target. Never the home dir or an ancestor."""
    if _inside(run_dir, root):
        raise SettingsError(f"output {run_dir} is inside the target; pick a path outside {root}")
    if _inside(root, run_dir):
        raise SettingsError(f"output {run_dir} contains the target")
    home = Path.home().resolve()
    if run_dir.resolve() == home or len(run_dir.resolve().parts) < 3:
        raise SettingsError(f"output {run_dir} is too broad; use a run folder")
    if run_dir.exists() and any(run_dir.iterdir()):
        raise SettingsError(f"output {run_dir} already has files; the skill needs a new folder")


def estimate(settings: dict) -> dict:
    agents = settings["budget"]
    usd = agents * USD_PER_AGENT[settings["model"]]
    minutes = agents * MIN_PER_AGENT[settings["model"]]
    return {"usd_low": round(usd * 0.6, 2), "usd_high": round(usd * 1.5, 2),
            "minutes_low": max(1, int(minutes * 0.6)), "minutes_high": max(2, int(minutes * 1.5)),
            "basis": f"{agents} agents × ${USD_PER_AGENT[settings['model']]:.2f}/agent ({settings['model']}) "
                     f"+ 1 model-check call (cents); estimate, not billed"}


# ── marker ───────────────────────────────────────────────────────────────────

def read_marker(root: Path) -> dict | None:
    """The active marker, or None (missing, unreadable, ended or expired)."""
    data = _read_json(root / MARKER_REL)
    if not isinstance(data, dict) or data.get("status") != "active":
        return None
    try:
        if float(data.get("expires_at", 0)) <= time.time():
            return None
    except (TypeError, ValueError):
        return None
    return data


def write_marker(root: Path, marker: dict) -> None:
    path = root / MARKER_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def skill_commit() -> str:
    pin = _read_json(SKILL_DIR / "UPSTREAM.json") or {}
    return str(pin.get("commit", ""))[:12]


def briefing(settings: dict, root: Path, started: bool, marker: dict | None = None) -> str:
    est = estimate(settings)
    scope = settings["scope_paths"]
    shown = ", ".join(scope[:6]) + (f" (+{len(scope) - 6} more)" if len(scope) > 6 else "")
    lines = [
        "🪶 Raven audit — Educate briefing",
        f"- WHAT: full security audit of {repo_name(root)} with the vendored Cloudflare "
        f"security-audit skill ({skill_commit() or 'unpinned'}, MIT). depth={settings['depth']}, "
        f"model={settings['model']}, budget={settings['budget']} agents.",
        f"- SCOPE ({settings['scope_kind']}"
        + (f" {settings['diff']['ref']}: {settings['diff']['changed']} changed + "
           f"{settings['diff']['importers']} importing"
           + (" (capped)" if settings['diff'].get('importers_capped') else "") if settings.get("diff") else "")
        + f"): {shown or '—'}"
        + (" · partial coverage" if settings["partial"] else ""),
        f"- COST: ≈ ${est['usd_low']}–{est['usd_high']}, ≈ {est['minutes_low']}–{est['minutes_high']} min "
        f"({est['basis']}).",
        *([f"- BASELINE: reuses architecture.md and coverage-ledger.json from {settings['baseline']} "
            "(the latest complete full run) as prior recon."] if settings.get("baseline") else
          ["- BASELINE: no complete full run ingested yet; recon starts fresh."] if settings.get("diff") else []),
        *([f"- MODEL OK (Rule 8): {settings['model']}, typed by the user at "
            f"{time.strftime('%H:%M', time.localtime(settings['model_ok']['at']))}; "
            + ("used up by this run." if started else
               f"valid until {time.strftime('%H:%M', time.localtime(settings['model_ok']['expires']))}, "
               "used up when the run starts.")] if settings.get("model_ok") else []),
        (f"- MODEL CHECK: {settings.get('preflight') or 'not recorded'} "
         f"(one tiny {settings['model']} agent call before start)."
         if started else
         f"- MODEL CHECK: after your go-ahead and before start, one tiny {settings['model']} agent call "
         "checks this account can use the model (a few cents). If it fails, nothing starts and you pick again."),
        "- HOW: six phases (recon → hunting → validation → findings.json → re-verify → reports). "
        "Source is read only; code is never edited. Target code runs only in an OS sandbox; "
        "without one the run is source-only and execution-dependent claims become needs_validation.",
        f"- FILES: writes only {settings['run_dir']} (outside the repo)"
        + (f" and {MARKER_REL.as_posix()} (expires {time.strftime('%H:%M', time.localtime(marker['expires_at']))})."
           if started and marker else f" and the marker {MARKER_REL.as_posix()} (4 h)."),
        "- GATES: while the marker is active the router stamp is not needed, and writes are "
        "allowed inside the run folder only. Repo writes still need your go-ahead.",
    ]
    if started:
        lines.append("- STATUS: marker written. Load the security-audit skill in full audit mode with these settings.")
    else:
        lines.append("- NEXT: nothing written yet. Reply `go ahead` to start, or change a setting.")
    return "\n".join(lines)


# ── validate ─────────────────────────────────────────────────────────────────

VALIDATORS = {"findings": "validate-findings.cjs", "ledger": "validate-coverage-ledger.cjs"}
MAX_INPUT_BYTES = 5 * 1024 * 1024  # validators LIMITS.inputBytes
_NODE_SHIM = r"""
const v = require(process.argv[1]);
const kind = process.argv[2];
let text = ""; process.stdin.setEncoding("utf8");
process.stdin.on("data", c => { text += c; });
process.stdin.on("end", () => {
  let doc;
  try {
    if (typeof v.preflightJsonText === "function") v.preflightJsonText(text);
    doc = JSON.parse(text);
  } catch (e) { console.error("FAIL: invalid JSON: " + String(e && e.message || e).slice(0, 200)); process.exit(1); }
  let errors;
  if (kind === "findings") {
    const schema = JSON.parse(require("fs").readFileSync(require("path").join(require("path").dirname(process.argv[1]), "report-schema.json"), "utf8"));
    errors = v.validateDocument(doc, schema);
  } else {
    errors = v.validateDocument(doc);
  }
  for (const m of errors) console.error("ERROR:", String(m).slice(0, 500));
  if (errors.length) { console.error(`FAIL: ${errors.length} validation error(s)`); process.exit(1); }
  console.log(`PASS: ${kind} valid (Raven safe-open wrapper; validator code unchanged)`);
});
"""


def _node() -> str | None:
    return shutil.which("node")


def node_has_safe_open(node: str) -> bool:
    try:
        out = subprocess.run([node, "-e", "const c=require('fs').constants;"
                              "process.exit(Number.isInteger(c.O_NOFOLLOW)&&c.O_NOFOLLOW!==0&&"
                              "Number.isInteger(c.O_NONBLOCK)&&c.O_NONBLOCK!==0?0:1)"],
                             capture_output=True, timeout=10)
        return out.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def node_status() -> tuple:
    """(status, version, message): direct | wrapper | missing. ASCII only: setup
    scripts capture it through pipes that may not be UTF-8 (PowerShell 5.1)."""
    node = _node()
    if not node:
        return ("missing", "none", "/raven-audit needs Node.js for its validators (https://nodejs.org); "
                                "the rest of Raven does not")
    try:
        ver = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=10).stdout.strip() or "?"
    except (OSError, subprocess.SubprocessError):
        ver = "?"
    if node_has_safe_open(node):
        return ("direct", ver, "/raven-audit validators run directly")
    return ("wrapper", ver, "this Node has no O_NOFOLLOW/O_NONBLOCK (Windows); /raven-audit validates "
                            "through audit_run.py validate (same validator code)")


def cmd_grant(args) -> int:
    """For hosts without Raven's hooks: the user types this in their own terminal.
    On Claude Code push-gate denies it to the model (Rule 8)."""
    root = project_root()
    path = root / MODEL_OK_REL
    data = _read_json(path)
    grants = data.get("grants") if isinstance(data, dict) and isinstance(data.get("grants"), dict) else {}
    now = int(time.time())
    grants[args.model] = {"at": now, "expires": now + MODEL_OK_TTL_SEC, "source": "terminal"}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"schema": 1, "grants": grants}, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    print(f"raven-audit: {args.model} OK recorded (Rule 8): one run, valid 10 min")
    return 0


def cmd_node_check(_args) -> int:
    """Informational for setup: never fails."""
    status, ver, msg = node_status()
    print(f"{status} {ver} - {msg}")
    return 0


def safe_read(path: Path) -> bytes:
    """No symlink, regular file, one link, size bound; re-check after reading."""
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise SettingsError("input must be a regular file, not a symlink")
    if st.st_nlink != 1:
        raise SettingsError("input must have exactly one link")
    if st.st_size > MAX_INPUT_BYTES:
        raise SettingsError(f"input exceeds {MAX_INPUT_BYTES} bytes")
    with open(path, "rb") as fh:
        data = fh.read(MAX_INPUT_BYTES + 1)
        st2 = os.fstat(fh.fileno())
    if len(data) > MAX_INPUT_BYTES or (st2.st_ino, st2.st_size) != (st.st_ino, st.st_size):
        raise SettingsError("input changed while it was read")
    return data


def cmd_validate(args) -> int:
    validator = SKILL_DIR / VALIDATORS[args.kind]
    node = _node()
    if not node:
        print("FAIL: node is not installed; the validators need Node.js", file=sys.stderr)
        return 1
    target = Path(args.file)
    if node_has_safe_open(node):
        return subprocess.run([node, str(validator), str(target)]).returncode
    try:
        data = safe_read(target)
    except (OSError, SettingsError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    return subprocess.run([node, "-e", _NODE_SHIM, str(validator), args.kind], input=data).returncode


# ── commands ─────────────────────────────────────────────────────────────────

def cmd_start(args) -> int:
    root = project_root()
    if not (SKILL_DIR / "SKILL.md").is_file():
        print(f"security-audit skill not found at {SKILL_DIR}", file=sys.stderr)
        return 1
    try:
        settings = resolve(args, root)
    except SettingsError as exc:
        print(f"✋ raven-audit: {exc}", file=sys.stderr)
        return 2
    settings["preflight"] = args.preflight  # informational: the engine cannot check it
    active = read_marker(root)
    if active and not args.dry_run:
        print(f"✋ raven-audit: a run is already active ({active.get('run_dir')}). "
              f"Finish it or run `audit_run.py stop`.", file=sys.stderr)
        return 2
    marker = None
    if not args.dry_run:
        now = time.time()
        run_dir = Path(settings["run_dir"])
        run_dir.mkdir(parents=True, exist_ok=False)
        marker = {
            "schema": 1, "status": "active", "run_id": f"{repo_name(root)}-{run_dir.name}",
            "repo": repo_name(root), "target": str(root), "run_dir": str(run_dir),
            "skill_dir": str(SKILL_DIR), "skill_commit": skill_commit(),
            "settings": {k: settings[k] for k in ("depth", "budget", "model", "scope_kind",
                                                  "scope_paths", "excluded_paths", "partial",
                                                  "diff", "baseline", "base", "model_ok",
                                                  "preflight")},
            "sources": settings["sources"], "estimate": estimate(settings),
            "started_at": int(now), "expires_at": int(now + MARKER_TTL_SEC),
        }
        write_marker(root, marker)
        if settings["model"] in GATED_MODELS:
            consume_model_ok(root, settings["model"])
    if args.json:
        print(json.dumps({"settings": settings, "estimate": estimate(settings),
                          "marker": marker, "dry_run": args.dry_run}, indent=2))
    else:
        print(briefing(settings, root, started=not args.dry_run, marker=marker))
    return 0


def cmd_stop(_args) -> int:
    root = project_root()
    data = _read_json(root / MARKER_REL)
    if not isinstance(data, dict) or data.get("status") != "active":
        print("raven-audit: no active run")
        return 0
    data["status"] = "ended"
    data["ended_at"] = int(time.time())
    write_marker(root, data)
    print(f"raven-audit: run {data.get('run_id')} ended; gates back to normal")
    return 0


def _scope_files(root: Path, excludes=DEFAULT_EXCLUDES) -> list:
    """Tracked files the default repo scope covers."""
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files"], capture_output=True, text=True, timeout=20)
        files = out.stdout.splitlines() if out.returncode == 0 else []
    except (OSError, subprocess.SubprocessError):
        files = []
    return [f for f in files if not _excluded(f, excludes)]


def _usd(depth: str, budget: int, model: str) -> str:
    e = estimate({"depth": depth, "budget": budget, "model": model})
    return f"≈ ${e['usd_low']:.0f}–{e['usd_high']:.0f}, {e['minutes_low']}–{e['minutes_high']} min"


def _opt(label: str, description: str, args: list, recommended: bool = False) -> dict:
    return {"label": label + (" (Recommended)" if recommended else ""), "description": description, "args": args}


def build_options(args, root: Path) -> dict:
    """The questions /raven-audit still has to ask, with only valid choices.

    A setting given as an option or saved in .raven/audit.json is not asked.
    A question left with fewer than 2 valid choices is resolved, not asked.
    """
    cfg, caps = project_cfg(root), org_caps(root)
    cap = caps.get("max_budget") if isinstance(caps.get("max_budget"), int) else None
    depths, models = allowed_depths(caps), allowed_models(caps)
    files = _scope_files(root)
    diff_files = None
    if getattr(args, "pr", False) or getattr(args, "commit", None):
        diff_files, _ = diff_scope(root, "pr" if args.pr else "commit", base=getattr(args, "base", None),
                                   sha=getattr(args, "commit", None))
        diff_files += importers(root, diff_files, files)
    given = {
        "scope": bool(getattr(args, "path", None) or getattr(args, "repo", False) or diff_files is not None),
        "depth": getattr(args, "depth", None) or cfg.get("depth"),
        "budget": getattr(args, "budget", None) or cfg.get("budget"),
        "model": getattr(args, "model", None) or cfg.get("model"),
    }
    model = given["model"] if given["model"] in models else "sonnet"
    target_n = len(diff_files) if diff_files is not None else len(files)
    rec_depth = "quick" if target_n <= SMALL_TARGET_FILES else DEFAULT_DEPTH
    if rec_depth not in depths and depths:
        rec_depth = depths[0]
    depth = given["depth"] if given["depth"] in depths else rec_depth
    ask, auto, notes = [], {}, []

    if not given["scope"]:
        counts = {}
        for f in files:
            if "/" in f:
                counts[f.split("/", 1)[0] + "/"] = counts.get(f.split("/", 1)[0] + "/", 0) + 1
        top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:2]
        opts = [_opt("Whole repo", f"{len(files)} tracked files, minus mirrors and docs. Full coverage claim.",
                     ["--repo"], recommended=True)]
        baseline = latest_baseline(root)
        reuse = "reuses the last full run's recon" if baseline else "no full run yet, so recon starts fresh"
        for label, kind, extra_args, what in (("This PR", "pr", ["--pr"], "changed on this branch vs origin/{base}"),
                                              ("Last commit", "commit", ["--commit", "HEAD"], "changed in {ref}")):
            try:
                changed, ref = diff_scope(root, kind)
            except SettingsError:
                continue
            if not changed:
                continue  # no diff: hidden
            imp = importers(root, changed, files)
            n = len(changed) + len(imp)
            d = "quick" if n <= SMALL_TARGET_FILES else DEFAULT_DEPTH
            d = d if d in depths else (depths[0] if depths else d)
            b = preset_budget(d, "default", cap) if depths else 0
            opts.append(_opt(label, f"{len(changed)} files {what.format(base=default_base(root), ref=ref)} + "
                             f"{len(imp)} that import them. Partial; {reuse}. {_usd(d, b, model)} at {d}.",
                             extra_args))
        for folder, n in top:
            opts.append(_opt(f"Folder {folder}", f"{n} files under {folder} only. Partial coverage. "
                             "Type another folder with Other.", ["--path", folder.rstrip("/")]))
        opts = opts[:4]  # AskUserQuestion takes 2–4 options
        if len(opts) >= 2:
            ask.append({"key": "scope", "header": "Scope", "multiSelect": False,
                        "question": f"Which part of {repo_name(root)} should the security audit cover?",
                        "options": opts})
        else:
            auto["scope"] = "--repo"

    if not given["depth"]:
        desc = {"quick": "One hunter wave, one critic; fast first look. Partial coverage.",
                "standard": "The skill's default workflow: hunter waves plus critics.",
                "deep": "Per-subsystem units, critic waves to a clean pass, separate verifiers. High stakes."}
        opts = [_opt(d.capitalize(), f"{desc[d]} {DEFAULT_BUDGET[d] if cap is None else min(cap, DEFAULT_BUDGET[d])} "
                     f"agents, {_usd(d, DEFAULT_BUDGET[d] if cap is None else min(cap, DEFAULT_BUDGET[d]), model)} on {model}.",
                     [d], recommended=(d == rec_depth)) for d in depths]
        opts.sort(key=lambda o: not o["label"].endswith("(Recommended)"))
        if len(opts) >= 2:
            ask.append({"key": "depth", "header": "Depth", "multiSelect": False,
                        "question": "How deep should the audit go?", "options": opts})
        elif opts:
            auto["depth"] = opts[0]["args"][0]
            notes.append(f"depth fixed to {auto['depth']} by org caps")
        depth_for_budget = None  # chosen in the same round: show every allowed depth
    else:
        depth_for_budget = depth

    if not given["budget"]:
        opts = []
        for name, label, blurb in (("default", "Depth default", "the profile as designed"),
                                   ("lean", "Lean", "fewer hunters and verifiers; candidates may stay unvalidated"),
                                   ("thorough", "Thorough", "room to validate every candidate")):
            show = [depth_for_budget] if depth_for_budget else depths
            nums = {d: preset_budget(d, name, cap) for d in show}
            if name != "default" and all(nums[d] == preset_budget(d, "default", cap) for d in show):
                continue  # identical to the default under the cap
            per = " · ".join(f"{d} {n}" for d, n in nums.items())
            est = _usd(depth_for_budget or rec_depth, nums.get(depth_for_budget or rec_depth,
                       preset_budget(rec_depth, name, cap)), model)
            capped = f" (org cap {cap})" if cap is not None and any(
                round(DEFAULT_BUDGET[d] * BUDGET_PRESETS[name]) > cap for d in show) else ""
            opts.append(_opt(label, f"{blurb}: {per} agents{capped}; {est}.", ["--budget", name],
                             recommended=(name == "default")))
        if len(opts) >= 2:
            ask.append({"key": "budget", "header": "Budget", "multiSelect": False,
                        "question": "What agent budget (max agent invocations) should the audit have?",
                        "options": opts})
        else:
            auto["budget"] = "default"

    if not given["model"]:
        opts = [_opt("Sonnet", f"Default tier. {_usd(depth, preset_budget(depth, 'default', cap), 'sonnet')} "
                     f"at {depth}.", ["--model", "sonnet"], recommended=True)]
        for m, blurb in (("opus", "About 4-5x the cost"), ("fable", "Most capable; about 9x the cost")):
            if m in models:
                opts.append(_opt(m.capitalize(), f"{blurb}: {_usd(depth, preset_budget(depth, 'default', cap), m)} "
                                 f"at {depth}. Rule 8: picking it here is not the OK; you will be asked "
                                 f"to type `use {m}`.", ["--model", m]))
        if len(opts) >= 2:
            ask.append({"key": "model", "header": "Model", "multiSelect": False,
                        "question": "Which model should run the audit agents?", "options": opts})
        else:
            auto["model"] = "sonnet"
            notes.append("opus and fable are not allowed by org caps; sonnet is used")

    start_args = []
    for key, val in auto.items():
        start_args += {"scope": ["--repo"], "depth": [val], "budget": ["--budget", val],
                       "model": ["--model", val]}[key]
    return {"ask": ask[:4], "auto": auto, "notes": notes, "start_args": start_args,
            "files_in_repo_scope": len(files),
            "files_in_diff_scope": len(diff_files) if diff_files is not None else None, "org_caps": {k: v for k, v in caps.items() if k != "_source"},
            "how": "Ask each question as given (AskUserQuestion: header, question, options). Append the "
                   "chosen option's args to start_args and to the user's own arguments, then run "
                   "`start <args> --dry-run`. An `Other` answer to scope is a folder: --path <it>. "
                   "This PR / Last commit are partial runs on the diff plus its importers."}


def cmd_options(args) -> int:
    root = project_root()
    try:
        data = build_options(args, root)
    except SettingsError as exc:
        print(f"✋ raven-audit: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(data, indent=2, ensure_ascii=False))
    return 0


SET_KEYS = {"depth", "budget", "model", "out_base"}


def cmd_set(args) -> int:
    """Save project defaults in .raven/audit.json (key=value …, or --unset key)."""
    root = project_root()
    path = root / PROJECT_CFG_REL
    cfg = project_cfg(root)
    for pair in args.pairs:
        key, sep, val = pair.partition("=")
        if not sep or key not in SET_KEYS:
            print(f"✋ raven-audit: use key=value with key in {', '.join(sorted(SET_KEYS))}", file=sys.stderr)
            return 2
        if key == "depth" and val not in DEPTHS:
            print(f"✋ raven-audit: depth must be one of {', '.join(DEPTHS)}", file=sys.stderr)
            return 2
        if key == "model":
            if val in GATED_MODELS:
                print(f"✋ raven-audit: {val} is never a saved default (Rule 8); pass --model {val} per run",
                      file=sys.stderr)
                return 2
            if val not in MODELS:
                print(f"✋ raven-audit: model must be one of {', '.join(MODELS)}", file=sys.stderr)
                return 2
        if key == "budget":
            if val not in BUDGET_PRESETS:
                if not val.isdigit() or int(val) < min(MIN_BUDGET.values()):
                    print(f"✋ raven-audit: budget must be ≥ {min(MIN_BUDGET.values())} or a preset "
                          f"({', '.join(BUDGET_PRESETS)})", file=sys.stderr)
                    return 2
                val = int(val)
        cfg[key] = val
    for key in args.unset or []:
        cfg.pop(key, None)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    print(f"raven-audit: saved {PROJECT_CFG_REL.as_posix()} = {json.dumps(cfg)}")
    return 0


def summarize_run(run_dir: Path) -> dict:
    """Counts only — never titles, traces or exploit detail."""
    meta = _read_json(run_dir / "run-metadata.json")
    meta = meta if isinstance(meta, dict) else {}
    findings = _read_json(run_dir / "findings.json")
    by_verdict, by_sev = {}, {}
    ok = isinstance(findings, list)
    for r in findings if ok else []:
        if not isinstance(r, dict):
            continue
        v = str(r.get("verdict") or "unknown")
        by_verdict[v] = by_verdict.get(v, 0) + 1
        if v == "confirmed":
            sev = (r.get("severity") or {}).get("overall_severity") if isinstance(r.get("severity"), dict) else None
            sev = str(sev or "unknown")
            by_sev[sev] = by_sev.get(sev, 0) + 1
    return {"run_dir": str(run_dir), "run_status": meta.get("run_status"),
            "incomplete_reason": meta.get("incomplete_reason"), "profile": meta.get("profile"),
            "budget": meta.get("budget"), "agents_spent": meta.get("agents_spent"),
            "findings_readable": ok, "by_verdict": by_verdict, "confirmed_by_severity": by_sev,
            "reports": sorted(p.name for p in run_dir.glob("*.md")) if run_dir.is_dir() else []}


def _latest_run_dir(root: Path) -> Path | None:
    data = _read_json(root / MARKER_REL)
    if isinstance(data, dict) and data.get("run_dir"):
        return Path(data["run_dir"])
    base = Path.home() / "security-audit-skill" / repo_name(root)
    runs = [p for p in base.glob("run-*") if p.is_dir() and p.name[4:].isdigit()]
    return max(runs, key=lambda p: int(p.name[4:])) if runs else None


def cmd_status(args) -> int:
    root = project_root()
    m = read_marker(root)
    if not m:
        out = {"active": False}
        print(json.dumps(out) if args.json else "raven-audit: no active run")
        return 0
    left = int(m["expires_at"] - time.time())
    out = {"active": True, "run_id": m.get("run_id"), "run_dir": m.get("run_dir"),
           "settings": m.get("settings"), "expires_in_min": left // 60}
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        s = m.get("settings") or {}
        print(f"raven-audit: active run {m.get('run_id')} · {s.get('depth')} · budget {s.get('budget')} · "
              f"{s.get('model')} · {m.get('run_dir')} · marker expires in {left // 60} min")
    return 0


def cmd_last(args) -> int:
    root = project_root()
    run_dir = _latest_run_dir(root)
    if not run_dir or not run_dir.is_dir():
        print(json.dumps({"run": None}) if args.json else "raven-audit: no run found")
        return 0
    s = summarize_run(run_dir)
    if args.json:
        print(json.dumps(s, indent=2))
    else:
        v = ", ".join(f"{k} {n}" for k, n in sorted(s["by_verdict"].items())) or "no findings.json"
        sev = ", ".join(f"{k} {n}" for k, n in sorted(s["confirmed_by_severity"].items()))
        print(f"raven-audit: last run {run_dir} · {s['run_status'] or 'unknown'}"
              + (f" ({s['incomplete_reason']})" if s["incomplete_reason"] else "")
              + f" · {v}" + (f" · confirmed by severity: {sev}" if sev else ""))
    return 0


# ── ingest (results → Raven) ─────────────────────────────────────────────────

AUDIT_DIR_REL = Path(".raven") / "audit"
INGESTED_REL = Path(".raven") / "state" / "audit-ingested.json"
OBSERVATIONS_REL = Path("docs") / "observations" / "security_log.md"
P_LEVEL = {"critical": "P1", "high": "P1", "medium": "P2", "low": "P3", "informational": "P3"}
MAX_ALERTS = 10
TERMINAL_STATES = {"complete", "completed", "incomplete"}


def _home_rel(path: Path) -> str:
    """~/… form, so a committed audit row never carries the user's home path."""
    try:
        return "~/" + Path(path).resolve().relative_to(Path.home().resolve()).as_posix()
    except ValueError:
        return Path(path).name


def _raven_version() -> str:
    try:
        return (RAVEN_HOME / "raven-core" / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _ingested(root: Path) -> list:
    data = _read_json(root / INGESTED_REL)
    return data if isinstance(data, list) else []


def build_row(root: Path, run_dir: Path, marker: dict | None, abandoned: bool) -> dict:
    """One .raven/audit row: settings + counts. No titles, traces, paths or exploit detail."""
    s = summarize_run(run_dir)
    meta = _read_json(run_dir / "run-metadata.json")
    meta = meta if isinstance(meta, dict) else {}
    settings = dict((marker or {}).get("settings") or {})
    p_levels = {"P1": 0, "P2": 0, "P3": 0}
    for sev, n in s["confirmed_by_severity"].items():
        if sev in P_LEVEL:
            p_levels[P_LEVEL[sev]] += n
    started = (marker or {}).get("started_at")
    now = int(time.time())
    validators = meta.get("validators") if isinstance(meta.get("validators"), dict) else None
    src = meta.get("source_ref") if isinstance(meta.get("source_ref"), dict) else {}
    return {
        "ts": datetime.now(timezone.utc).isoformat(), "event": "security_audit_run",
        "source": "audit_run", "guard": "security-audit", "project": root.name,
        "repo": repo_name(root), "run_id": (marker or {}).get("run_id") or f"{repo_name(root)}-{run_dir.name}",
        "run_dir": _home_rel(run_dir),
        "settings": {
            "depth": settings.get("depth") or meta.get("profile"), "budget": settings.get("budget") or meta.get("budget"),
            "model": settings.get("model"), "scope_kind": settings.get("scope_kind"),
            "scope_count": len(settings.get("scope_paths") or meta.get("scope_paths") or []),
            "base": settings.get("base"), "diff": settings.get("diff"),
            "baseline": _home_rel(Path(settings["baseline"])) if settings.get("baseline") else None,
            "sources": (marker or {}).get("sources"), "preflight": settings.get("preflight"),
        },
        "partial": bool(settings.get("partial", True)) or s["run_status"] != "complete",
        "run_status": s["run_status"] or "unknown", "incomplete_reason": s["incomplete_reason"],
        "abandoned": abandoned, "agents_spent": s["agents_spent"],
        "by_verdict": s["by_verdict"], "confirmed_by_severity": s["confirmed_by_severity"],
        "p_levels": p_levels, "findings_readable": s["findings_readable"], "validators": validators,
        "source_commit": src.get("commit"), "source_dirty": src.get("dirty", src.get("worktree_dirty")),
        "skill": {"name": "security-audit", "upstream": "cloudflare/security-audit-skill",
                  "commit": (marker or {}).get("skill_commit") or skill_commit()},
        "raven_version": _raven_version(), "arms": {"raven": True, "cloudflare": True},
        "host_os": platform.system(), "started_at": started, "ended_at": now,
        "duration_sec": (now - int(started)) if started else None,
        "estimate": (marker or {}).get("estimate"),
    }


def write_audit_row(root: Path, row: dict) -> Path:
    """Direct JSONL append (as tool-guard.py): the emit-violation local fallback
    writes fallback-*.log, which the dashboard does not read."""
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    path = root / AUDIT_DIR_REL / f"{day}.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    return path


def _confirmed_high(run_dir: Path) -> list:
    findings = _read_json(run_dir / "findings.json")
    out = []
    for r in findings if isinstance(findings, list) else []:
        if isinstance(r, dict) and r.get("verdict") == "confirmed":
            sev = (r.get("severity") or {}).get("overall_severity") if isinstance(r.get("severity"), dict) else None
            if sev in ("critical", "high"):
                out.append({"severity": sev, "fingerprint": str(r.get("fingerprint") or "")[:120]})
    return out


def alert(root: Path, row: dict, highs: list) -> int:
    """emit-violation + notify (incident) per confirmed critical/high. Never raises."""
    # repo / plugin layout first, then the flat layout the installers write (.claude/scripts/)
    emit = next((p for p in (RAVEN_HOME / "scripts" / "guards" / "emit-violation.py",
                             RAVEN_HOME / "scripts" / "emit-violation.py") if p.is_file()), None)
    notify = next((p for p in (RAVEN_HOME / "scripts" / "ops" / "notify.py",
                               RAVEN_HOME / "scripts" / "notify.py") if p.is_file()), None)
    sent = 0
    batch = highs[:MAX_ALERTS]
    rest = len(highs) - len(batch)
    for i, h in enumerate(batch, 1):
        detail = (f"security-audit run {row['run_id']}: confirmed {h['severity']} finding {i}/{len(highs)}"
                  + (f" (+{rest} more in the report)" if rest and i == len(batch) else "")
                  + f"; report {row['run_dir']}/REPORT.md")
        for script, extra in ((emit, ["--type", "security_audit_finding", "--severity", "P1", "--detail", detail]),
                              (notify, ["--event=incident", f"--detail={detail}", f"--project={root.name}"])):
            if script is None:
                continue
            cmd = [sys.executable, str(script), *extra]
            try:
                subprocess.run(cmd, cwd=str(root), capture_output=True, timeout=30)
                sent += 1
            except (OSError, subprocess.SubprocessError):
                pass
    return sent


def append_observation(root: Path, row: dict, highs: list) -> Path:
    """One open entry for /raven-harden (docs/observations/security_log.md, gitignored)."""
    path = root / OBSERVATIONS_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    v, p = row["by_verdict"], row["p_levels"]
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    fps = ", ".join(f"`{h['fingerprint']}` ({h['severity']})" for h in highs if h["fingerprint"]) or "none"
    entry = (
        f"\n### [{day}] — security-audit ({'vulnerability' if p['P1'] else 'finding'})\n\n"
        f"**Issue:** /raven-audit run `{row['run_id']}` ({row['settings']['depth']}, "
        f"{row['run_status']}{', partial' if row['partial'] else ''}): confirmed {v.get('confirmed', 0)} "
        f"(P1 {p['P1']} · P2 {p['P2']} · P3 {p['P3']}), needs_validation {v.get('needs_validation', 0)}, "
        f"rejected {v.get('rejected', 0)}. Confirmed critical/high: {fps}.\n"
        f"**Suggested Improvement:** read `{row['run_dir']}/REPORT.md` and `NEEDS-VALIDATION.md`; fix P1 "
        f"first with the smallest source change the report names; re-run `/raven-audit` on the changed files.\n"
        f"**Principle:** a confirmed boundary violation is fixed at the last trusted decision point.\n"
        f"**Platform:** security-audit (Cloudflare, vendored) via /raven-audit\n"
        f"**Expert used:** security-audit\n"
        f"**Search used:** no\n"
        f"**Status:** open\n"
    )
    with path.open("a", encoding="utf-8") as fh:
        fh.write(entry)
    return path


def ingest(root: Path, run_dir: Path, marker: dict | None, abandoned: bool = False) -> dict:
    row = build_row(root, run_dir, marker, abandoned)
    write_audit_row(root, row)
    highs = _confirmed_high(run_dir)
    row_alerts = alert(root, row, highs) if highs else 0
    append_observation(root, row, highs)
    done = _ingested(root)
    done.append({"run_dir": str(run_dir.resolve()), "ts": int(time.time()),
                 "partial": row["partial"], "run_status": row["run_status"]})
    p = root / INGESTED_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(done[-200:], indent=1) + "\n", encoding="utf-8")
    if marker and (root / MARKER_REL).is_file():
        m = _read_json(root / MARKER_REL)
        if isinstance(m, dict) and m.get("run_dir") == marker.get("run_dir"):
            m["status"] = "ended" if m.get("status") == "active" else m.get("status")
            m.setdefault("ended_at", int(time.time()))
            m["ingested_at"] = int(time.time())
            write_marker(root, m)
    return {"row": row, "alerts_sent": row_alerts}


def cmd_ingest(args) -> int:
    root = project_root()
    if args.pending:
        m = _read_json(root / MARKER_REL)
        if not isinstance(m, dict) or not m.get("run_dir") or m.get("ingested_at"):
            return 0  # fast path for the Stop hook: nothing to do
        run_dir = Path(m["run_dir"])
        meta = _read_json(run_dir / "run-metadata.json")
        status = meta.get("run_status") if isinstance(meta, dict) else None
        live = m.get("status") == "active" and float(m.get("expires_at", 0)) > time.time()
        if status not in TERMINAL_STATES and live:
            return 0  # still running
        if any(d.get("run_dir") == str(run_dir.resolve()) for d in _ingested(root)):
            return 0
        res = ingest(root, run_dir, m, abandoned=status not in TERMINAL_STATES)
    else:
        if not args.run:
            print("✋ raven-audit: ingest needs --run DIR or --pending", file=sys.stderr)
            return 2
        run_dir = Path(os.path.expanduser(args.run)).resolve()
        if not (run_dir / "run-metadata.json").is_file():
            print(f"✋ raven-audit: {run_dir} has no run-metadata.json", file=sys.stderr)
            return 2
        if any(d.get("run_dir") == str(run_dir) for d in _ingested(root)) and not args.force:
            print(f"raven-audit: {run_dir} was already ingested (--force to repeat)")
            return 0
        m = _read_json(root / MARKER_REL)
        m = m if isinstance(m, dict) and Path(str(m.get("run_dir", ""))).resolve() == run_dir else None
        res = ingest(root, run_dir, m)
    r = res["row"]
    print(f"🪶 raven-audit: ingested {r['run_id']} · {r['run_status']} · "
          f"P1 {r['p_levels']['P1']} · P2 {r['p_levels']['P2']} · P3 {r['p_levels']['P3']} · "
          f"needs_validation {r['by_verdict'].get('needs_validation', 0)} · alerts {res['alerts_sent']} "
          f"→ .raven/audit, docs/observations/security_log.md")
    return 0


def _budget_arg(value: str):
    if value in BUDGET_PRESETS:
        return value
    try:
        return int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"an integer or one of {', '.join(BUDGET_PRESETS)}")


def _settings_args(sp) -> None:
    sp.add_argument("depth", nargs="?", choices=DEPTHS)
    sp.add_argument("--repo", action="store_true", help="whole repo minus mirrors and docs")
    sp.add_argument("--path", action="append", help="scope path inside the repo (repeatable)")
    sp.add_argument("--pr", action="store_true", help="files changed vs origin/<base> plus their importers (partial)")
    sp.add_argument("--commit", metavar="SHA", help="files changed in one commit plus their importers (partial)")
    sp.add_argument("--base", help="base branch for --pr (default: origin/HEAD, else main/master)")
    sp.add_argument("--budget", type=_budget_arg, help="max agent invocations, or lean|default|thorough")
    sp.add_argument("--model", choices=MODELS)
    sp.add_argument("--out", help="run folder outside the repo")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="audit_run.py", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start", help="resolve settings, write the marker, print the briefing")
    _settings_args(s)
    s.add_argument("--dry-run", action="store_true", help="print the briefing; write nothing")
    s.add_argument("--preflight", choices=("ok", "skipped"),
                   help="informational: the command's model check result (not verified here)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_start)
    o = sub.add_parser("options", help="JSON: the questions still to ask, valid choices only")
    _settings_args(o)
    o.set_defaults(func=cmd_options)
    se = sub.add_parser("set", help="save project defaults in .raven/audit.json")
    se.add_argument("pairs", nargs="*", help="key=value (depth, budget, model, out_base)")
    se.add_argument("--unset", action="append")
    se.set_defaults(func=cmd_set)
    for name, fn, hlp in (("status", cmd_status, "the active run, if any"),
                          ("last", cmd_last, "counts from the latest run folder")):
        x = sub.add_parser(name, help=hlp)
        x.add_argument("--json", action="store_true")
        x.set_defaults(func=fn)
    ig = sub.add_parser("ingest", help="feed a finished run into .raven/audit, notify, security_log.md")
    ig.add_argument("--run", help="run folder to ingest")
    ig.add_argument("--pending", action="store_true", help="Stop hook: the marker's run, once, when finished or expired")
    ig.add_argument("--force", action="store_true", help="ingest a run folder again")
    ig.set_defaults(func=cmd_ingest)
    st = sub.add_parser("stop", help="end the active run")
    st.set_defaults(func=cmd_stop)
    gr = sub.add_parser("grant", help="the user's own Rule 8 OK, typed in their terminal")
    gr.add_argument("model", choices=GATED_MODELS)
    gr.set_defaults(func=cmd_grant)
    nc = sub.add_parser("node-check", help="setup: is Node there, and do the validators run directly?")
    nc.set_defaults(func=cmd_node_check)
    v = sub.add_parser("validate", help="run a vendored validator read-only")
    v.add_argument("kind", choices=sorted(VALIDATORS))
    v.add_argument("file")
    v.set_defaults(func=cmd_validate)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
