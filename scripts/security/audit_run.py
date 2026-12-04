#!/usr/bin/env python3
"""
audit_run.py — run engine for /raven-audit (Cloudflare security-audit skill, vendored).

Stdlib only. Resolves the settings of one full audit, writes the audit-run
marker the gates recognise, and prints the Educate briefing.

  start [quick|standard|deep] [--repo | --path P...] [--budget N|lean|default|thorough]
        [--model sonnet|opus] [--confirm-opus] [--out DIR] [--dry-run] [--json]
  options [same settings]   JSON: the questions still to ask (valid choices only)
  set key=value… [--unset K] save project defaults in .raven/audit.json
  status | last [--json]    the active run / counts from the latest run folder
  stop                      end the active run (marker → ended)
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
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

RAVEN_HOME = Path(__file__).resolve().parents[2]
SKILL_DIR = RAVEN_HOME / "skills" / "security-audit"
MARKER_REL = Path(".raven") / "state" / "audit-run.json"
PROJECT_CFG_REL = Path(".raven") / "audit.json"
MARKER_TTL_SEC = 4 * 3600

DEPTHS = ("quick", "standard", "deep")
MODELS = ("sonnet", "opus")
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
    "core/", "plugin/", "raven-core/", ".claude/scripts/", "directory/", "docs/",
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
USD_PER_AGENT = {"sonnet": 0.35, "opus": 1.60}
MIN_PER_AGENT = {"sonnet": 0.75, "opus": 1.30}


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
    """security_audit block of the org manifest: max_budget, depths, allow_opus."""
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
    if model == "opus":
        if src["model"] != "option":
            raise SettingsError("opus cannot come from a saved default (Rule 8: never auto-Opus); "
                                "pass --model opus after the user picks it")
        if caps.get("allow_opus") is False:
            raise SettingsError(f"opus is not allowed by org caps ({caps.get('_source')})")
        if not getattr(args, "confirm_opus", False):
            raise SettingsError("opus needs the user's explicit OK this turn (Rule 8): "
                                "ask, then pass --confirm-opus")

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
    if paths and getattr(args, "repo", False):
        raise SettingsError("--repo and --path are different scopes; pick one")
    if paths:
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
    return [m for m in MODELS if m != "opus" or caps.get("allow_opus") is not False]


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
            "basis": f"{agents} agents × ${USD_PER_AGENT[settings['model']]:.2f}/agent ({settings['model']}); estimate, not billed"}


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
        f"- SCOPE ({settings['scope_kind']}): {shown or '—'}"
        + (" · partial coverage" if settings["partial"] else ""),
        f"- COST: ≈ ${est['usd_low']}–{est['usd_high']}, ≈ {est['minutes_low']}–{est['minutes_high']} min "
        f"({est['basis']}).",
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
                                                  "scope_paths", "excluded_paths", "partial")},
            "sources": settings["sources"], "estimate": estimate(settings),
            "started_at": int(now), "expires_at": int(now + MARKER_TTL_SEC),
        }
        write_marker(root, marker)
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
    keep = []
    for f in files:
        if any(f.startswith(e) for e in excludes):
            continue
        if "/" not in f and f.lower().endswith(".md"):
            continue
        keep.append(f)
    return keep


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
    given = {
        "scope": bool(getattr(args, "path", None) or getattr(args, "repo", False)),
        "depth": getattr(args, "depth", None) or cfg.get("depth"),
        "budget": getattr(args, "budget", None) or cfg.get("budget"),
        "model": getattr(args, "model", None) or cfg.get("model"),
    }
    model = given["model"] if given["model"] in models else "sonnet"
    rec_depth = "quick" if len(files) <= SMALL_TARGET_FILES else DEFAULT_DEPTH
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
        for folder, n in top:
            opts.append(_opt(f"Folder {folder}", f"{n} files under {folder} only. Partial coverage. "
                             "Type another folder with Other.", ["--path", folder.rstrip("/")]))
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
        if "opus" in models:
            opts.append(_opt("Opus", f"About 4-5x the cost: {_usd(depth, preset_budget(depth, 'default', cap), 'opus')} "
                             f"at {depth}. Picking it here is your explicit OK (Rule 8).",
                             ["--model", "opus", "--confirm-opus"]))
        if len(opts) >= 2:
            ask.append({"key": "model", "header": "Model", "multiSelect": False,
                        "question": "Which model should run the audit agents?", "options": opts})
        else:
            auto["model"] = "sonnet"
            notes.append("opus is not allowed by org caps; sonnet is used")

    start_args = []
    for key, val in auto.items():
        start_args += {"scope": ["--repo"], "depth": [val], "budget": ["--budget", val],
                       "model": ["--model", val]}[key]
    return {"ask": ask[:4], "auto": auto, "notes": notes, "start_args": start_args,
            "files_in_repo_scope": len(files), "org_caps": {k: v for k, v in caps.items() if k != "_source"},
            "how": "Ask each question as given (AskUserQuestion: header, question, options). Append the "
                   "chosen option's args to start_args and to the user's own arguments, then run "
                   "`start <args> --dry-run`. An `Other` answer to scope is a folder: --path <it>."}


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
            if val == "opus":
                print("✋ raven-audit: opus is never a saved default (Rule 8); pass --model opus per run",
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
    sp.add_argument("--budget", type=_budget_arg, help="max agent invocations, or lean|default|thorough")
    sp.add_argument("--model", choices=MODELS)
    sp.add_argument("--confirm-opus", action="store_true", help="the user explicitly OK'd opus this turn")
    sp.add_argument("--out", help="run folder outside the repo")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="audit_run.py", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start", help="resolve settings, write the marker, print the briefing")
    _settings_args(s)
    s.add_argument("--dry-run", action="store_true", help="print the briefing; write nothing")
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
    st = sub.add_parser("stop", help="end the active run")
    st.set_defaults(func=cmd_stop)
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
