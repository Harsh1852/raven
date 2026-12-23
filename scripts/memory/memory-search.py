#!/usr/bin/env python3
"""memory-search.py — keyword search over one project's memory notes.

Read-only, rule-based: no index, no model call, no network, no writes.
Run it only when the user asks to look something up.

  memory-search.py "<words>" [--limit N] [--any] [--project P] [--all-projects]

Searches, for the project (default: from .raven/manifest.json or git):
  - the hub              ~/RavenVault/projects/<project>.md
  - session notes        ~/RavenVault/sessions/<date>-<project>.md
  - concept and decision notes in concepts/ and decisions/ whose front matter
    says `project: <project>` or that the hub links to
Never searched: sessions/raw/, projects/.history/.

A line matches when it holds every word (case-insensitive); --any means at
least one. Results come back best first: live decisions, other hub lines,
decision notes, concept notes, session notes; newer before older; replaced
decisions last and marked. Printed lines are passed through the secret masker.

Exit codes: 0 results printed, 1 searched, nothing matched, 2 bad input,
3 search unavailable (nothing was searched, or it could not be done safely).
"""
from __future__ import annotations

import argparse
import os
import pathlib
import re
import sys
from typing import NamedTuple, Optional

_HERE = pathlib.Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import vault_common as vc  # noqa: E402

DEFAULT_LIMIT = 8
LINE_MAX = 200
QUERY_ECHO_MAX = 60
MAX_FILE_BYTES = 512 * 1024
MAX_FILES = 2000

_SESSION_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-(.+)\.md$")
_HEAD_RE = re.compile(r"^##\s+(.*?)\s*$")
_LIVE_DEC_RE = re.compile(r"^-\s+D\d+ · (\d{4}-\d{2}-\d{2})")
_STRUCK_DEC_RE = re.compile(r"^-\s+~~D\d+ · (\d{4}-\d{2}-\d{2})")
# Proposed decisions (decision_capture.py): open ones rank after decisions; closed ones last.
_OPEN_P_RE = re.compile(r"^-\s+P\d+ · (\d{4}-\d{2}-\d{2})")
_CLOSED_P_RE = re.compile(r"^-\s+~~P\d+ · (\d{4}-\d{2}-\d{2})")
_LINK_RE = re.compile(r"\[\[(concepts|decisions)/([^\]|#]+)")
_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")

# Front-matter `source:` of notes decision.py generates from hub lines (decision.NOTE_SOURCE).
_GENERATED_NOTE = "hub-key-decisions"

# Lower number = shown first.
_RANK = {"decision": 0, "proposed": 1, "hub": 2, "decision-note": 3, "concept": 4, "session": 5,
         "replaced": 6, "closed-proposal": 7}
_LABELS = {"replaced": "decision (replaced)", "proposed": "decision (proposed)",
           "closed-proposal": "proposal (closed)"}


class Hit(NamedTuple):
    kind: str
    rel: str
    line_no: int
    text: str
    terms: int
    date: int  # YYYYMMDD, 0 when unknown


class Unavailable(Exception):
    """The search could not be done (or not safely). Exit code 3."""


class _Source(NamedTuple):
    kind: str  # hub | session | concept | decision-note
    path: pathlib.Path
    rel: str
    date: int


def _date_int(s: str) -> int:
    m = _DATE_RE.search(s or "")
    return int("".join(m.groups())) if m else 0


def _decode(raw: bytes) -> str:
    # UTF-8, else Windows-1252 (what hubs get from the Windows default encoding).
    # Not the locale encoding: in Python's UTF-8 mode it is UTF-8 again, so every
    # '·' in a 1252 hub became '?' and decision lines were no longer recognised.
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _front_matter(lines: list[str]) -> tuple[dict[str, str], int]:
    """({key: value}, number of lines the front matter takes). (None-safe: {}, 0)."""
    if not lines or lines[0].strip() != "---":
        return {}, 0
    meta: dict[str, str] = {}
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return meta, i + 1
        if ":" in lines[i]:
            k, _, v = lines[i].partition(":")
            meta[k.strip().lower()] = v.strip()
    return {}, 0  # never closed: treat as plain text


def _clip(text: str, limit: int = LINE_MAX) -> str:
    s = " ".join(text.split())
    return s if len(s) <= limit else s[: limit - 3].rstrip() + "..."


def _list_md(folder: pathlib.Path) -> list[pathlib.Path]:
    """Direct *.md children only (so sessions/raw and projects/.history are never searched)."""
    try:
        return sorted(p for p in folder.iterdir() if p.suffix == ".md" and p.is_file())
    except OSError:
        return []


def _rel(path: pathlib.Path) -> str:
    return f"{path.parent.name}/{path.name}"


def _collect_sources(project: str, all_projects: bool, notes: list[str]) -> list[_Source]:
    """Candidate files for this search (existence only; contents are read later)."""
    sources: list[_Source] = []
    hub_text = ""
    if all_projects:
        for p in _list_md(vc.PROJECTS):
            sources.append(_Source("hub", p, _rel(p), 0))
    else:
        hub = vc.PROJECTS / f"{project}.md"
        if hub.is_file():
            sources.append(_Source("hub", hub, _rel(hub), 0))
            try:
                if hub.stat().st_size <= MAX_FILE_BYTES:
                    hub_text = _decode(hub.read_bytes())
            except OSError:
                pass
    for p in _list_md(vc.SESSIONS):
        m = _SESSION_RE.match(p.name)
        if m and (all_projects or m.group(2) == project):
            sources.append(_Source("session", p, _rel(p), _date_int(m.group(1))))
    linked = {(kind, slug.strip()) for kind, slug in _LINK_RE.findall(hub_text)}
    for folder, kind, link_kind in (
        (vc.CONCEPTS, "concept", "concepts"),
        (vc.DECISIONS, "decision-note", "decisions"),
    ):
        for p in _list_md(folder):
            # Scope is decided after the front matter is read (see _scan); here only
            # the hub-link shortcut is known.
            sources.append(
                _Source(kind + ("?" if (link_kind, p.stem) not in linked else ""), p, _rel(p), 0)
            )
    if len(sources) > MAX_FILES:
        def mtime(s: _Source) -> float:
            try:
                return s.path.stat().st_mtime
            except OSError:
                return 0.0

        sources = sorted(sources, key=mtime, reverse=True)[:MAX_FILES]
        notes.append(f"only the newest {MAX_FILES} files were searched")
    return sources


def _scan(
    src: _Source,
    terms: list[str],
    any_mode: bool,
    project: str,
    all_projects: bool,
    stats: dict,
) -> list[Hit]:
    try:
        size = src.path.stat().st_size
        if size > MAX_FILE_BYTES:
            stats["too_big"] += 1
            return []
        text = _decode(src.path.read_bytes())
    except OSError:
        stats["unreadable"] += 1
        return []

    lines = text.splitlines()
    meta, skip = _front_matter(lines)
    kind = src.kind
    if kind.endswith("?"):  # concept/decision note not linked from the hub
        if not all_projects and meta.get("project", "") != project:
            return []
        kind = kind[:-1]
    if kind == "decision-note" and meta.get("source") == _GENERATED_NOTE:
        # decision.py copies each hub line into a note; the hub line is searched already.
        return []
    stats["searched"] += 1

    file_date = src.date or _date_int(meta.get("updated", ""))
    hits: list[Hit] = []
    section = ""
    for i, raw in enumerate(lines):
        if i < skip:
            continue
        stripped = raw.strip()
        head = _HEAD_RE.match(stripped)
        if head:
            section = head.group(1).lower()
        if not stripped:
            continue
        if stripped.startswith("- ") and vc._is_placeholder(stripped[2:].strip()):
            continue
        low = stripped.lower()
        found = sum(1 for t in terms if t in low)
        if found == 0 or (not any_mode and found < len(terms)):
            continue
        k, d = kind, file_date
        if kind == "hub" and section == "key decisions":
            live, struck = _LIVE_DEC_RE.match(stripped), _STRUCK_DEC_RE.match(stripped)
            if live:
                k, d = "decision", _date_int(live.group(1))
            elif struck:
                k, d = "replaced", _date_int(struck.group(1))
        elif kind == "hub" and section == "proposed decisions":
            open_p, closed_p = _OPEN_P_RE.match(stripped), _CLOSED_P_RE.match(stripped)
            if open_p:
                k, d = "proposed", _date_int(open_p.group(1))
            elif closed_p:
                k, d = "closed-proposal", _date_int(closed_p.group(1))
        hits.append(Hit(k, src.rel, i + 1, stripped, found, d))
    return hits


def _sort_key(h: Hit):
    return (h.kind in ("replaced", "closed-proposal"), -h.terms, _RANK.get(h.kind, 9), -h.date, h.rel, h.line_no)


def search(
    query: str,
    *,
    project: str,
    limit: int = DEFAULT_LIMIT,
    any_mode: bool = False,
    all_projects: bool = False,
) -> tuple[list[Hit], int, dict, list[str]]:
    """(top hits, total matches, stats, notes). Raises Unavailable."""
    terms = list(dict.fromkeys(query.lower().split()))
    if not any(d.exists() for d in (vc.PROJECTS, vc.SESSIONS, vc.CONCEPTS, vc.DECISIONS)):
        raise Unavailable(f"vault not found (looked for {vc.PROJECTS.parent}); nothing was searched")
    if vc.redact_text_checked("x") is None:
        raise Unavailable("secret masking is unavailable, so nothing is printed (nothing was searched)")

    notes: list[str] = []
    sources = _collect_sources(project, all_projects, notes)
    stats = {"searched": 0, "unreadable": 0, "too_big": 0}
    hits: list[Hit] = []
    for src in sources:
        hits.extend(_scan(src, terms, any_mode, project, all_projects, stats))

    if stats["searched"] == 0:
        if stats["unreadable"]:
            raise Unavailable(
                f"all {stats['unreadable']} candidate file(s) could not be read; nothing was searched"
            )
        if stats["too_big"]:
            raise Unavailable(
                f"every candidate file is over {MAX_FILE_BYTES // 1024} KB; nothing was searched"
            )
        scope = "any project" if all_projects else f"project '{project}'"
        raise Unavailable(
            f"no memory notes found for {scope} in {vc.PROJECTS.parent}; "
            "nothing was searched (check --project)"
        )
    if stats["unreadable"]:
        notes.append(f"{stats['unreadable']} file(s) could not be read")
    if stats["too_big"]:
        notes.append(f"{stats['too_big']} file(s) over {MAX_FILE_BYTES // 1024} KB were skipped")
    hits.sort(key=_sort_key)
    return hits[:limit], len(hits), stats, notes


def _mask(text: str) -> str:
    res = vc.redact_text_checked(text)
    if res is None:  # checked in search(); never print unmasked
        raise Unavailable("secret masking is unavailable, so nothing is printed")
    return res[0]


def _parse_limit(raw: str) -> int:
    try:
        n = int(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(f"--limit must be a whole number (got '{raw}')")
    if n < 1:
        raise argparse.ArgumentTypeError(f"--limit must be at least 1 (got {n})")
    return n


def run(argv: list[str], *, root: Optional[pathlib.Path] = None, out=None, err=None) -> int:
    out = out or sys.stdout
    err = err or sys.stderr
    ap = argparse.ArgumentParser(prog="memory-search.py", description=__doc__.split("\n")[0])
    ap.add_argument("query", help="words to look for")
    ap.add_argument("--limit", type=_parse_limit, default=DEFAULT_LIMIT, help="most results to show")
    ap.add_argument("--any", action="store_true", dest="any_mode", help="match lines with any word")
    ap.add_argument("--project", help="project name (default: from .raven/manifest.json or git)")
    ap.add_argument("--all-projects", action="store_true", help="search every project's notes")
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    if not args.query.split():
        print("memory-search: the query is empty", file=err)
        return 2

    root = pathlib.Path(root or os.environ.get("CLAUDE_PROJECT_DIR") or ".").resolve()
    project = args.project or vc.manifest_project_name(root)
    scope = "all projects" if args.all_projects else f"project '{project}'"
    try:
        hits, total, stats, notes = search(
            args.query,
            project=project,
            limit=args.limit,
            any_mode=args.any_mode,
            all_projects=args.all_projects,
        )
        shown_query = _clip(_mask(args.query), QUERY_ECHO_MAX)
        files = f"{stats['searched']} file{'s' if stats['searched'] != 1 else ''}"
        if total == 0:
            print(f"memory-search: no results for '{shown_query}' in {scope} (searched {files})", file=out)
            for n in notes:
                print(f"note: {n}", file=out)
            return 1
        lines = []
        for i, h in enumerate(hits, 1):
            label = _LABELS.get(h.kind, h.kind)
            lines.append(f"[{i}] {label} {h.rel}:{h.line_no}  {_clip(_mask(h.text))}")
    except Unavailable as exc:
        print(f"memory-search: UNAVAILABLE — {exc}", file=err)
        return 3

    noun = "result" if total == 1 else "results"
    print(f"memory-search: {total} {noun} for '{shown_query}' in {scope} (searched {files})", file=out)
    for ln in lines:
        print(ln, file=out)
    if total > len(hits):
        print(f"(+{total - len(hits)} more matches not shown; use --limit)", file=out)
    for n in notes:
        print(f"note: {n}", file=out)
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # a cp1252 console must not crash on a symbol
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    return run(list(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    raise SystemExit(main())
