#!/usr/bin/env python3
"""Shared RavenVault helpers — hub ensure, project name, index hygiene."""
from __future__ import annotations

import datetime
import importlib.util
import json
import locale
import os
import pathlib
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Optional

VAULT = pathlib.Path.home() / "RavenVault"
SESSIONS = VAULT / "sessions"
PROJECTS = VAULT / "projects"
CONCEPTS = VAULT / "concepts"
DECISIONS = VAULT / "decisions"
GRAPH_DIR = VAULT / "graph"
INDEX = VAULT / "index" / "README.md"
RAW_SESSIONS = VAULT / "sessions" / "raw"
DASHBOARD_HTML = VAULT / "dashboard.html"


def dashboard_path() -> pathlib.Path:
    """Canonical human dashboard (tokenomics + knowledge graph)."""
    return DASHBOARD_HTML


def dashboard_uri() -> str:
    """file:// URI for opening in a browser."""
    p = dashboard_path()
    try:
        if p.exists():
            return p.resolve().as_uri()
        return p.expanduser().absolute().as_uri()
    except Exception:
        return f"file://{p}"


def dashboard_link_lines(prefix: str = "📊", when: str = "") -> list[str]:
    """Short lines every Raven surface should show (session start / end / PR).

    Always points at ~/RavenVault/dashboard.html — rebuild with:
      python3 scripts/dashboard.py --html --open
    """
    path = dashboard_path()
    uri = dashboard_uri()
    when_bit = f" ({when})" if when else ""
    exists = path.exists()
    lines = [
        f"{prefix} Raven dashboard{when_bit}:",
        f"   {path}",
        f"   Open: {uri}",
    ]
    if not exists:
        lines.append(
            "   (not built yet — run: python3 scripts/dashboard.py --html --open)"
        )
    else:
        lines.append(
            "   Rebuild anytime: python3 scripts/dashboard.py --html --open"
        )
    return lines


def project_dashboard_uri(project: str) -> str:
    """file:// URI for THE dashboard (one file, no per-project builds),
    hash-scoped to one project.

    Every project gets the SAME dashboard/index.html with a #{project}
    filter — never a separate per-project file (2026-08-21 consolidation,
    see ~/RavenVault/decisions/dashboard-consolidation.md). dashboard.html
    is a meta-refresh redirect stub and does not carry the #hash fragment
    through the redirect, so this points directly at dashboard/index.html,
    which reads location.hash on load and switches to that project's
    Code-XRay tree via openCodeTree().
    """
    real = DASHBOARD_HTML.parent / "dashboard" / "index.html"
    try:
        base = real.resolve().as_uri() if real.exists() else real.expanduser().absolute().as_uri()
    except Exception:
        base = f"file://{real}"
    return f"{base}#{project}"


def dashboard_link_oneline(when: str = "") -> str:
    """Single-line toaster-friendly dashboard pointer."""
    when_bit = f" · {when}" if when else ""
    return f"📊 Dashboard{when_bit}: {dashboard_path()}  ·  open {dashboard_uri()}"


def write_project_dashboard_link(project_root: pathlib.Path, project: str) -> pathlib.Path:
    """Write .raven/dashboard-link.md in the project's own repo — a pointer
    to the shared vault dashboard, scoped to this project via --current-project.

    The dashboard itself is one shared file (rebuilt on demand, not per-project
    output) — this just gives each repo a fixed place to find "its" view.
    """
    raven_dir = project_root / ".raven"
    raven_dir.mkdir(parents=True, exist_ok=True)
    link_path = raven_dir / "dashboard-link.md"
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    scoped_uri = project_dashboard_uri(project)
    link_path.write_text(
        f"""# Raven Dashboard — {project}

Generated: {now}

Shared vault dashboard: `{dashboard_path()}`
Open (this project): {scoped_uri}

The dashboard is one shared file — the `#{project}` hash pre-selects this
project's slice on load, so no per-project rebuild is needed for viewing.

To regenerate the dashboard itself (data refresh, not per-project):

    python3 scripts/dashboard.py --current-project --html --open

(Run from this repo. `--current-project` resolves the project from
`.raven/manifest.json` or the git remote — no need to pass `--project` by hand.)
"""
    )
    return link_path


def run(cmd: list, **kw) -> str:
    try:
        return subprocess.check_output(
            cmd, stderr=subprocess.DEVNULL, text=True, **kw
        ).strip()
    except Exception:
        return ""


def get_project(cwd: Optional[pathlib.Path] = None) -> str:
    remote = run(["git", "remote", "get-url", "origin"])
    if remote:
        return remote.rstrip("/").split("/")[-1].replace(".git", "")
    return (cwd or pathlib.Path.cwd()).name


def ensure_dirs() -> None:
    for d in (SESSIONS, PROJECTS, CONCEPTS, DECISIONS, GRAPH_DIR, INDEX.parent, RAW_SESSIONS):
        d.mkdir(parents=True, exist_ok=True)


def _read_manifest_stack() -> str:
    man = pathlib.Path(".raven") / "manifest.json"
    if not man.exists():
        man = pathlib.Path.cwd() / ".raven" / "manifest.json"
    if not man.exists():
        return "unknown"
    try:
        m = json.loads(man.read_text())
        stack = m.get("stack") or {}
        langs = stack.get("language") or []
        if isinstance(langs, list):
            return ", ".join(str(x) for x in langs) or "unknown"
        return str(langs)
    except Exception:
        return "unknown"


def ensure_project_hub(project: str) -> pathlib.Path:
    """Create projects/{name}.md if missing. Returns path."""
    ensure_dirs()
    path = PROJECTS / f"{project}.md"
    if path.exists():
        return path
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    stack = _read_manifest_stack()
    path.write_text(
        f"""---
type: project
name: {project}
stack: {stack}
updated: {now}
tags: [project, raven]
---
# {project}

## Stack
- {stack}

## Current state
- Initialized by Raven vault writer.

## Open questions
- [ ] (none yet)

## Key decisions
- (none yet)

## Concepts
- (none yet)

## Recent sessions
- (none yet)
"""
    )
    return path


# ── Hub safety net: snapshot before a lossy rewrite, refuse a big shrink ──────
# update_hub_recent_session keeps only "- [[sessions/" lines under
# "## Recent sessions" and drops anything else there. Stop fires every turn, so
# snapshots are taken only when something would be lost (plus one baseline per
# UTC day) — otherwise the last-N copies would all be near-identical.
HUB_HISTORY_DIRNAME = ".history"
HUB_HISTORY_KEEP_DEFAULT = 10
HUB_SHRINK_RATIO = 0.75       # new text under 75% of the old size ...
HUB_SHRINK_MIN_BYTES = 200    # ... and at least this many bytes smaller
_SNAP_STAMP_RE = re.compile(r"^(\d{8})T\d{12}Z\.md$")


def hub_history_dir() -> pathlib.Path:
    return PROJECTS / HUB_HISTORY_DIRNAME


def _history_keep() -> int:
    try:
        return max(1, int(os.environ.get("RAVEN_HUB_HISTORY_KEEP", HUB_HISTORY_KEEP_DEFAULT)))
    except ValueError:
        return HUB_HISTORY_KEEP_DEFAULT


def list_hub_snapshots(project: str) -> list[pathlib.Path]:
    """Snapshots of one project's hub, oldest first. Exact-name match, so
    project "a" never picks up the snapshots of project "a.b"."""
    hist = hub_history_dir()
    prefix = f"{project}."
    out: list[pathlib.Path] = []
    try:
        for p in hist.iterdir():
            if p.name.startswith(prefix) and _SNAP_STAMP_RE.match(p.name[len(prefix):]):
                out.append(p)
    except OSError:
        return []
    return sorted(out, key=lambda p: p.name)


def _snapshot_today(project: str) -> bool:
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d")
    prefix = f"{project}."
    for p in list_hub_snapshots(project):
        m = _SNAP_STAMP_RE.match(p.name[len(prefix):])
        if m and m.group(1) == today:
            return True
    return False


def _snapshot_hub(hub: pathlib.Path, project: str) -> Optional[pathlib.Path]:
    """Byte-exact copy of the hub into projects/.history/. None on failure."""
    now = datetime.datetime.now(datetime.timezone.utc)
    dest = hub_history_dir() / f"{project}.{now.strftime('%Y%m%dT%H%M%S')}{now.microsecond:06d}Z.md"
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(hub, dest)
    except OSError:
        return None
    return dest


def _prune_hub_snapshots(project: str) -> None:
    snaps = list_hub_snapshots(project)
    for old in snaps[: max(0, len(snaps) - _history_keep())]:
        try:
            old.unlink()
        except OSError:
            pass


def snapshot_hub(hub: pathlib.Path, project: str) -> Optional[pathlib.Path]:
    """Snapshot the hub into projects/.history/ and prune old copies.
    Shared by update_hub_recent_session and decision.py. None on failure."""
    snap = _snapshot_hub(hub, project)
    if snap is not None:
        _prune_hub_snapshots(project)
    return snap


def _recent_sessions_dropped(rest: str) -> list[str]:
    """Lines under '## Recent sessions' that the rewrite would discard for good.
    Older session links beyond the cap are by design and not counted here."""
    return [
        ln for ln in rest.splitlines()
        if ln.strip()
        and not ln.strip().startswith("- [[sessions/")
        and ln.strip() != "- (none yet)"
    ]


def _warn(msg: str) -> None:
    print(f"   [raven] {msg}", file=sys.stderr)


# ── Redaction before memory writes ────────────────────────────────────────────
# Uses the same 11 patterns as the commit gate (scripts/guards/secret_patterns.py).
# Rules: session note / hub line / decision text → mask in place; memory card →
# do not write. If the pattern module cannot be loaded, nothing is written
# unscanned. stderr lines name labels and counts, never a secret value.
_SECRET_PATTERNS_PATH = (
    pathlib.Path(__file__).resolve().parent.parent / "guards" / "secret_patterns.py"
)
_redactor_cache: list = []  # [module-or-None] once tried


class CardWriteBlocked(RuntimeError):
    """The memory card was not written (secret match, or redaction unavailable)."""


def _load_redactor():
    if not _redactor_cache:
        try:
            spec = importlib.util.spec_from_file_location(
                "raven_secret_patterns", _SECRET_PATTERNS_PATH
            )
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _redactor_cache.append(mod)
        except Exception:
            _redactor_cache.append(None)
    return _redactor_cache[0]


def _label_summary(labels: list[str]) -> str:
    counts: dict[str, int] = {}
    for lb in labels:
        counts[lb] = counts.get(lb, 0) + 1
    return ", ".join(f"{lb} x{n}" for lb, n in counts.items())


def redact_text_checked(text: str) -> Optional[tuple[str, list[str]]]:
    """(masked_text, labels), or None when the pattern module is unavailable."""
    mod = _load_redactor()
    if mod is None:
        return None
    return mod.redact_text(text)


def redact_for_write(text: str, what: str) -> Optional[str]:
    """Mask secrets in text about to be written to the vault.

    Returns the masked text (one stderr line if anything was masked), or None
    if redaction is unavailable — then the caller must not write.
    """
    res = redact_text_checked(text)
    if res is None:
        _warn(f"{what}: NOT written — secret redaction unavailable ({_SECRET_PATTERNS_PATH})")
        return None
    masked, labels = res
    if labels:
        _warn(f"{what}: masked {len(labels)} value(s) ({_label_summary(labels)})")
    return masked


def update_hub_recent_session(project: str, session_link: str, summary_line: str = "") -> str:
    """Add a session link to the hub's Recent sessions list.

    Returns "written", "skipped-shrink", "skipped-no-backup",
    "skipped-no-redactor", "skipped-locked" or "no-hub".
    Before a rewrite that would lose content, the hub is copied to
    projects/.history/. A rewrite that shrinks the hub a lot is skipped unless
    RAVEN_HUB_ALLOW_SHRINK=1. The new line is secret-masked first.
    Runs under hub_lock: other Stop hooks rewrite the same hub in parallel.
    """
    hub = ensure_project_hub(project)
    try:
        with hub_lock(hub):
            return _update_hub_recent_session(hub, project, session_link, summary_line)
    except HubLocked:
        _warn(f"hub {hub.name}: recent-sessions update skipped this turn (another writer held the lock)")
        return "skipped-locked"


def _update_hub_recent_session(hub: pathlib.Path, project: str, session_link: str, summary_line: str) -> str:
    try:
        old_text, encoding, newline = read_text_exact(hub)
    except (OSError, UnicodeDecodeError):
        return "no-hub"
    text = old_text
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    text = re.sub(r"^updated:.*$", f"updated: {now}", text, count=1, flags=re.M)
    line = f"- [[{session_link}]]" + (f" — {summary_line}" if summary_line else "")
    masked_line = redact_for_write(line, "hub recent-sessions line")
    if masked_line is None:
        return "skipped-no-redactor"
    line = masked_line
    marker = "## Recent sessions"
    dropped: list[str] = []
    if marker in text:
        before, after = text.split(marker, 1)
        rest = after.split("\n", 1)[1] if "\n" in after else ""
        dropped = _recent_sessions_dropped(rest)
        # Keep last ~15 session lines
        lines = [ln for ln in rest.splitlines() if ln.strip().startswith("- [[sessions/")]
        lines = [line] + lines[:14]
        # preserve trailing sections after blank line following list
        tail = ""
        if "\n## " in rest:
            # drop old list; keep nothing after for simplicity under Recent sessions
            pass
        new_rest = "\n".join(lines) + "\n"
        text = f"{before}{marker}\n{new_rest}"
    else:
        text = text.rstrip() + f"\n\n{marker}\n{line}\n"

    old_bytes = len(old_text.encode("utf-8"))
    new_bytes = len(text.encode("utf-8"))
    allow_shrink = os.environ.get("RAVEN_HUB_ALLOW_SHRINK") == "1"
    shrinks = (
        new_bytes < old_bytes * HUB_SHRINK_RATIO
        and old_bytes - new_bytes >= HUB_SHRINK_MIN_BYTES
    )

    # Snapshot when something would be lost, when the write may be refused as a
    # shrink, or once per UTC day as a baseline. Failure here is never fatal for
    # a harmless write.
    snap: Optional[pathlib.Path] = None
    if dropped or shrinks or not _snapshot_today(project):
        snap = snapshot_hub(hub, project)
    if dropped and snap is None:
        _warn(
            f"hub {hub.name}: update skipped — it would drop {len(dropped)} line(s) "
            f"and the backup into {hub_history_dir()} failed."
        )
        return "skipped-no-backup"
    if shrinks and not allow_shrink:
        _warn(
            f"hub {hub.name}: update skipped — new text is {new_bytes} bytes vs "
            f"{old_bytes} now. Backup: {snap or '(backup failed)'}. "
            "Set RAVEN_HUB_ALLOW_SHRINK=1 to write anyway."
        )
        return "skipped-shrink"
    try:
        write_text_exact(hub, text, encoding, newline)
    except UnicodeEncodeError:  # e.g. a summary character the hub's 1252 cannot hold
        write_text_exact(hub, text.encode(encoding, "replace").decode(encoding), encoding, newline)
    return "written"


def rebuild_index(last_session: Optional[str] = None, timestamp: Optional[str] = None) -> None:
    """Rewrite index/README.md from projects/*.md — strips corruption."""
    ensure_dirs()
    hubs = sorted(PROJECTS.glob("*.md"))
    active = []
    for h in hubs:
        name = h.stem
        active.append(f"- [[projects/{name}]]")
    last = last_session or "_(none)_"
    if timestamp and last_session:
        last = f"[[sessions/{last_session}]] — {timestamp}"
    elif last_session and not last_session.startswith("_"):
        last = f"[[sessions/{last_session}]]"
    body = f"""# RavenVault — Index

Central knowledge base for all Raven-assisted projects.
Canonical vault: `~/RavenVault`. Written by obsidian-log / knowledge-extract / mem.

## Structure

| Folder | Purpose |
|---|---|
| `sessions/` | Short session summaries + wikilinks (not full git dumps) |
| `projects/` | One hub note per repo |
| `concepts/` | Topic areas each project works in (`<project>-<topic>.md`, from the files sessions wrote) |
| `decisions/` | ADRs |
| `graph/` | `knowledge-graph.json` export for dashboard |
| `index/` | This file |

## Active Projects

{chr(10).join(active) if active else "- _(none yet)_"}

## Last Session
{last}

<!-- Updated by Raven vault writers -->
"""
    INDEX.write_text(body)


def parse_frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    meta: dict = {}
    for line in parts[1].strip().splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        meta[k.strip()] = v.strip().strip("\"'")
    return meta, parts[2]


def extract_wikilinks(text: str) -> list[str]:
    return re.findall(r"\[\[([^\]]+)\]\]", text)


def section_bullets(text: str, heading: str, limit: int = 10) -> list[str]:
    """Pull checklist/bullets under ## heading."""
    pat = re.compile(
        rf"^##\s+{re.escape(heading)}\s*$", re.M | re.I
    )
    m = pat.search(text)
    if not m:
        return []
    rest = text[m.end() :]
    nxt = re.search(r"^##\s+", rest, re.M)
    block = rest[: nxt.start()] if nxt else rest
    out = []
    for ln in block.splitlines():
        ln = ln.strip()
        if ln.startswith("- "):
            out.append(ln[2:].strip())
        if len(out) >= limit:
            break
    return out


# ── Per-repo agent memory card (session start; not the vault digest) ──────────
CARD_SCHEMA = 1
CARD_STALE_AFTER_HOURS = 24
CARD_RELPATH = pathlib.Path(".raven") / "memory" / "CARD.md"
_NONE_MARKERS = ("(none yet)", "(none)", "n/a")
DECISION_READ_LIMIT = 40
QUESTION_READ_LIMIT = 40
# Card size: rank, then fill a character budget (not a fixed item count).
CARD_MAX_CHARS = 2000          # whole card file, normal case
CARD_DECISION_SHARE = 0.6      # of the room left after the fixed parts
CARD_ITEM_MAX_CHARS = 240      # one pasted paragraph must not eat the budget
CARD_MAX_ITEMS = 8             # per section, sanity ceiling
CARD_MIN_LIST_ROOM = 240       # floor when the fixed parts alone reach the cap
CARD_PROPOSALS_SHOWN = 3       # unconfirmed decisions on the card, newest first
_MORE_RESERVE = len("- (+99 more not shown)\n")


def manifest_project_name(cwd: Optional[pathlib.Path] = None) -> str:
    """Project stamp for the card: .raven/manifest.json then git remote."""
    root = cwd or pathlib.Path.cwd()
    man = root / ".raven" / "manifest.json"
    try:
        name = json.loads(man.read_text()).get("project")
        if name:
            return str(name)
    except (OSError, json.JSONDecodeError, TypeError):
        pass
    return get_project(root)


_CHECKBOX_RE = re.compile(r"^\[[ xX]\]\s*")


def _is_placeholder(bullet: str) -> bool:
    """True only when the WHOLE bullet is a none-marker ("- [ ] (none yet)",
    "(none)", "n/a"). A real bullet that merely mentions one stays."""
    core = _CHECKBOX_RE.sub("", bullet.strip()).strip().rstrip(".").strip().lower()
    return core in _NONE_MARKERS


def _usable_bullets(items: list[str], limit: int, *, decisions: bool = False) -> list[str]:
    out: list[str] = []
    for raw in items:
        s = raw.strip()
        low = s.lower()
        if not s or _is_placeholder(s):
            continue
        if decisions and ("superseded" in low or s.startswith("~~")):
            continue
        out.append(s)
        if len(out) >= limit:
            break
    return out


_DECISION_HEAD_RE = re.compile(r"^D(\d+) · (\d{4}-\d{2}-\d{2})")


def _decision_sort_key(item: str) -> tuple[int, int, int]:
    """Newest first by (date, id). Lines without 'D<n> · <date>' (hand-typed)
    sort after the dated ones; sorted() is stable, so they keep file order."""
    m = _DECISION_HEAD_RE.match(item)
    if not m:
        return (1, 0, 0)
    return (0, -int(m.group(2).replace("-", "")), -int(m.group(1)))


def _rank_decisions(items: list[str]) -> list[str]:
    return sorted(items, key=_decision_sort_key)


def _rank_questions(items: list[str]) -> list[str]:
    """Open questions in file order; checked '[x]' ones are answered, so hidden."""
    return [i for i in items if not re.match(r"^\[[xX]\]", i.strip())]


def _clip(item: str, limit: int = CARD_ITEM_MAX_CHARS) -> str:
    if len(item) <= limit:
        return item
    return item[: max(1, limit - 1)].rstrip() + "…"


def _fit_to_budget(items: list[str], budget: int) -> tuple[list[str], int]:
    """Take ranked items in order while they fit `budget` characters.

    Returns (shown, omitted_count). Items are clipped first. The top item is
    always shown (clipped harder if it alone exceeds the budget). When anything
    is left out, room is reserved for the '(+N more not shown)' line.
    """
    clipped = [_clip(i) for i in items]
    cost = lambda s: len(s) + 3  # "- " + text + "\n"  # noqa: E731
    head = clipped[:CARD_MAX_ITEMS]
    if len(head) == len(clipped) and sum(cost(s) for s in head) <= budget:
        return head, 0
    avail = budget - _MORE_RESERVE
    shown: list[str] = []
    used = 0
    for s in head:
        if shown and used + cost(s) > avail:
            break
        if not shown and cost(s) > avail:
            s = _clip(s, max(20, avail - 3))
        shown.append(s)
        used += cost(s)
    return shown, len(clipped) - len(shown)


def _list_lines(shown: list[str], omitted: int) -> str:
    lines = [f"- {s}" for s in shown]
    if omitted:
        lines.append(f"- (+{omitted} more not shown)")
    return "\n".join(lines) or "- (none)"


def _block_card_on_secret(text: str, hub: pathlib.Path) -> None:
    """Raise CardWriteBlocked (and print one stderr line) if the text matches a
    secret pattern, or if the pattern module cannot be loaded."""
    scanned = redact_text_checked(text)
    if scanned is None:
        _warn(f"memory card NOT written — secret redaction unavailable ({_SECRET_PATTERNS_PATH})")
        raise CardWriteBlocked("redaction unavailable")
    if scanned[1]:
        found = _label_summary(scanned[1])
        _warn(f"memory card NOT written — hub text matches secret pattern(s): {found}. "
              f"Remove it from {hub} and the card rebuilds.")
        raise CardWriteBlocked(f"secret pattern(s) in hub text: {found}")


class HubLocked(Exception):
    """Another writer held the hub lock for longer than the wait."""


HUB_LOCK_WAIT_SEC = 5.0
HUB_LOCK_STALE_SEC = 60.0


def hub_lock_path(hub: pathlib.Path) -> pathlib.Path:
    return hub.parent / ".locks" / f"{hub.name}.lock"


class hub_lock:
    """Exclusive lock around a hub's read-change-write.

    The Stop hooks run in parallel and three of them rewrite the same hub
    (obsidian-log, knowledge-extract, decision.py). Without a lock the last
    writer silently drops the others' change. A lock file in projects/.locks/,
    created with O_EXCL: works on Windows and POSIX without fcntl. Waits up to
    `wait` seconds, then raises HubLocked (callers skip their write this turn).
    A lock older than HUB_LOCK_STALE_SEC is from a crashed writer and is taken over.
    Re-entrant within one process, so a helper may lock what its caller locked.
    """

    _held: dict[str, int] = {}

    def __init__(self, hub: pathlib.Path, wait: float = HUB_LOCK_WAIT_SEC):
        self.path = hub_lock_path(pathlib.Path(hub))
        self.wait = wait
        self.key = f"{threading.get_ident()}:{self.path}"  # re-entrant per thread, not per process

    def __enter__(self):
        if hub_lock._held.get(self.key):
            hub_lock._held[self.key] += 1
            return self
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.wait
        while True:
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"{os.getpid()}\n".encode())
                os.close(fd)
                hub_lock._held[self.key] = 1
                return self
            except (FileExistsError, PermissionError):
                # PermissionError: on Windows, creating a file that another process is
                # deleting at that moment fails this way. Busy, like FileExistsError.
                try:
                    if time.time() - self.path.stat().st_mtime > HUB_LOCK_STALE_SEC:
                        self.path.unlink()
                        continue
                except OSError:
                    continue  # released between our checks: try again
                if time.monotonic() >= deadline:
                    raise HubLocked(f"{self.path.name} is held by another writer")
                time.sleep(0.02)

    def __exit__(self, *exc):
        hub_lock._held[self.key] -= 1
        if hub_lock._held[self.key] == 0:
            del hub_lock._held[self.key]
            try:
                self.path.unlink()
            except OSError:
                pass
        return False


def read_text_exact(path: pathlib.Path) -> tuple[str, str, str]:
    """(text with \\n line ends, encoding, newline) for a vault note.

    Notes are written by processes with different default encodings: UTF-8, or
    Windows-1252 on Windows outside Python's UTF-8 mode (em dash 0x97, middle dot
    0xB7), and some files mix both. UTF-8 first; else cp1252, which re-encodes
    every byte it decodes to the same byte. Use write_text_exact with the returned
    encoding and newline so the bytes you did not change stay the same.
    Raises UnicodeDecodeError if neither fits (then do not rewrite the file).
    """
    raw = path.read_bytes()
    if raw.isascii():
        # No hint in the bytes: use the default the other vault writers use
        # (obsidian-log, the hub template), so the file does not end up mixed.
        text, enc = raw.decode("ascii"), (locale.getpreferredencoding(False) or "utf-8")
    else:
        try:
            text, enc = raw.decode("utf-8"), "utf-8"
        except UnicodeDecodeError:
            text, enc = raw.decode("cp1252"), "cp1252"
    newline = "\r\n" if "\r\n" in text else "\n"
    return text.replace("\r\n", "\n"), enc, newline


def write_text_exact(path: pathlib.Path, text: str, encoding: str, newline: str = "\n") -> None:
    """Write through a per-process temp file in `encoding` with `newline` line ends.
    UnicodeEncodeError (e.g. an emoji into a cp1252 hub) leaves the file unchanged."""
    data = text.replace("\r\n", "\n").replace("\n", newline).encode(encoding)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(data)
        # On Windows the rename fails while another process has the target open
        # (a reader, a sync client): retry briefly, as _atomic_write_text does.
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _atomic_write_text(dest: pathlib.Path, body: str, attempts: int = 5) -> None:
    """Write dest through a temp file that only this process uses.

    The card is written by several hooks that can run at the same moment. A
    shared temp name let them overwrite each other, and on Windows the final
    rename can fail while another program (a sync client, another hook) has
    the target open. So: a per-process temp name, a short retry on the
    rename, and the temp file is always removed. The last error is raised if
    every attempt fails, as before.
    """
    tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(body, encoding="utf-8")
        for attempt in range(attempts):
            try:
                os.replace(tmp, dest)
                return
            except OSError:
                if attempt == attempts - 1:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def memory_card_path(project_root: pathlib.Path) -> pathlib.Path:
    return project_root / CARD_RELPATH


def write_memory_card(
    project_root: pathlib.Path,
    *,
    session_id: str = "",
    project: Optional[str] = None,
) -> pathlib.Path:
    """Atomically write .raven/memory/CARD.md from this repo's hub projection.

    Does not read or embed knowledge-graph.json. Rotation of vault sessions
    is maybe_rotate_sessions() — never call that inside this function.
    """
    root = pathlib.Path(project_root)
    name = project or manifest_project_name(root)
    hub = PROJECTS / f"{name}.md"
    hub_text = ""
    try:
        hub_text = read_text_exact(hub)[0]  # a Windows-1252 hub keeps its '·' readable
    except UnicodeDecodeError:
        hub_text = hub.read_bytes().decode("cp1252", errors="replace")
    except OSError:
        pass
    # Read wide, filter, rank, then fit a character budget. Replaced decisions
    # and answered questions must not crowd live ones out of a short window.
    questions = _rank_questions(
        _usable_bullets(section_bullets(hub_text, "Open questions", QUESTION_READ_LIMIT),
                        QUESTION_READ_LIMIT)
    )
    decisions = _rank_decisions(
        _usable_bullets(section_bullets(hub_text, "Key decisions", DECISION_READ_LIMIT),
                        DECISION_READ_LIMIT, decisions=True)
    )
    if not decisions:
        decisions = _rank_decisions(
            _usable_bullets(section_bullets(hub_text, "Decisions", DECISION_READ_LIMIT),
                            DECISION_READ_LIMIT, decisions=True)
        )
    # Never write a card that carries a secret into the repo folder. Scan the
    # FULL ranked text first: clipping could cut a secret in half and hide it.
    # Keep the old card as it is; the hook retries each turn until the hub is clean.
    # Proposed decisions (decision_capture.py): open ones only, newest first, a few.
    proposals = [
        b for b in section_bullets(hub_text, "Proposed decisions", 50)
        if re.match(r"P\d+ · ", b)
    ][:CARD_PROPOSALS_SHOWN]
    _block_card_on_secret("\n".join(questions + decisions + proposals), hub)

    now = datetime.datetime.now(datetime.timezone.utc)
    written = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    status = "FRESH" if questions or decisions or hub_text else "NONE"
    dash = str(dashboard_path())

    proposal_block = proposal_rule = ""
    if proposals:
        shown = "\n".join(f"- {_clip(p)}" for p in proposals)
        proposal_block = (
            "## Unconfirmed decisions (spotted in what the user wrote; not settled)\n"
            f"{shown}\n\n"
        )
        proposal_rule = (
            "- Unconfirmed decisions are not settled: do not act on them. Each is asked about once "
            "(at the end of the turn it was spotted); if the user leaves it, do not ask again.\n"
        )

    decision_rule = _card_decision_rule(root)

    def build(q_lines: str, d_lines: str) -> str:
        return (
            f"schema: {CARD_SCHEMA}\n"
            f"status: {status}\n"
            f"written_at: {written}\n"
            f"stale_after_hours: {CARD_STALE_AFTER_HOURS}\n"
            f"project: {name}\n"
            f"session_id: {session_id or '(none)'}\n"
            f"dashboard: {dash}\n"
            f"\n"
            f"## Open questions\n{q_lines}\n"
            f"\n"
            f"## Open decisions\n{d_lines}\n"
            f"\n"
            f"{proposal_block}"
            f"## Agent rules\n"
            f"- If schema is not {CARD_SCHEMA}: MEMORY: INVALID — do not invent.\n"
            f"- If written_at older than stale_after_hours: STALE — do not treat as current.\n"
            f"- Do not read ~/RavenVault or knowledge-graph.json unless asked. "
            f"To search past notes when asked: "
            f"python3 scripts/memory/memory-search.py \"<words>\" "
            f"(read-only; plugin-only project: use ${{CLAUDE_PLUGIN_ROOT}}/scripts/memory/memory-search.py; "
            f"see docs/MEMORY-VERBS.md).\n"
            f"{decision_rule}"
            f"{proposal_rule}"
        )

    # Room for the two lists = cap minus everything else on the card.
    placeholder = "- (none)"
    fixed = len(build(placeholder, placeholder)) - 2 * (len(placeholder) + 1)
    room = max(CARD_MIN_LIST_ROOM, CARD_MAX_CHARS - fixed)
    d_budget = int(room * CARD_DECISION_SHARE)
    q_shown, q_more = _fit_to_budget(questions, room - d_budget)
    d_shown, d_more = _fit_to_budget(decisions, d_budget)
    body = build(_list_lines(q_shown, q_more), _list_lines(d_shown, d_more))
    # Final check on what is actually written (header, markers, rules too).
    _block_card_on_secret(body, hub)
    dest = memory_card_path(root)
    dest.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(dest, body)
    return dest


def _card_decision_rule(root: pathlib.Path) -> str:
    """The card's decision rule. With .raven/decisions.json auto=off: record only on request.
    Otherwise the agent proposes any decision it hears and asks in the same reply."""
    tool = "python3 scripts/memory/decision.py"
    where = ("(plugin-only project: use ${CLAUDE_PLUGIN_ROOT}/scripts/memory/decision.py; "
             "see docs/MEMORY-VERBS.md)")
    try:
        auto = json.loads((root / ".raven" / "decisions.json").read_text(encoding="utf-8")).get("auto")
    except (OSError, ValueError, AttributeError):
        auto = None
    if auto == "off":
        return (f"- Record a decision only if the user asks, or after you list it and they say yes; "
                f"never silently: {tool} add \"<text>\" | supersede D<n> \"<text>\" {where}.\n")
    return (
        f"- Decisions: when the user states or agrees to a decision in any wording (also picking an "
        f"option you offered), run {tool} propose \"<the decision as one plain sentence>\" --asked and "
        f"ask in the same reply: Record as decision / Change wording / Drop it. Then {tool} confirm "
        f"P<n> [--text \"<words>\"] [--supersedes D<n>] or reject P<n>. If it conflicts with a live "
        f"decision on the card, say which and offer instead: Record, replacing D<n> (confirm P<n> "
        f"--supersedes D<n>). Counts: how the product or "
        f"code should be, lasting rules. Not: one-off actions (commit, push, run tests) or questions. "
        f"Never record a decision without the user's yes; add/supersede only when they ask directly "
        f"{where}.\n"
    )


def maybe_rotate_sessions() -> None:
    """Vault session archival. Separate from write_memory_card. No-op for now."""
    return None
