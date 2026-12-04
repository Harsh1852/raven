#!/usr/bin/env python3
"""
audit_run.py — run engine for /raven-audit (Cloudflare security-audit skill, vendored).

Stdlib only. Resolves the settings of one full audit, writes the audit-run
marker the gates recognise, and prints the Educate briefing.

  start [quick|standard|deep] [--path P]... [--budget N] [--model sonnet|opus]
        [--confirm-opus] [--out DIR] [--dry-run] [--json]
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
    allowed_depths = caps.get("depths")
    if isinstance(allowed_depths, list) and depth not in allowed_depths:
        raise SettingsError(f"depth {depth!r} is not allowed by org caps ({caps.get('_source')})")

    budget = pick("budget", getattr(args, "budget", None), DEFAULT_BUDGET[depth])
    try:
        budget = int(budget)
    except (TypeError, ValueError):
        raise SettingsError(f"budget must be an integer (got {budget!r})")
    if budget < MIN_BUDGET[depth]:
        raise SettingsError(
            f"budget {budget} cannot fund {depth}: the skill reserves {MIN_BUDGET[depth]} agents "
            f"(4 reconnaissance, critics, 1 verifier)")
    cap = caps.get("max_budget")
    if isinstance(cap, int) and budget > cap:
        raise SettingsError(f"budget {budget} is above the org cap {cap} ({caps.get('_source')})")

    model = pick("model", getattr(args, "model", None), DEFAULT_MODEL)
    if model not in MODELS:
        raise SettingsError(f"model must be one of {', '.join(MODELS)} (got {model!r})")
    if model == "opus":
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
        src["scope"] = "default"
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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="audit_run.py", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start", help="resolve settings, write the marker, print the briefing")
    s.add_argument("depth", nargs="?", choices=DEPTHS)
    s.add_argument("--path", action="append", help="scope path inside the repo (repeatable)")
    s.add_argument("--budget", type=int, help="max agent invocations (the skill's budget)")
    s.add_argument("--model", choices=MODELS)
    s.add_argument("--confirm-opus", action="store_true", help="the user explicitly OK'd opus this turn")
    s.add_argument("--out", help="run folder outside the repo")
    s.add_argument("--dry-run", action="store_true", help="print the briefing; write nothing")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_start)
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
