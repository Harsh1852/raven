#!/usr/bin/env python3
"""memory-search.py — keyword search over one project's memory notes.

Read-only, rule-based: no index, no model call, no network, no writes.
Run it only when the user asks to look something up.

  memory-search.py "<words>" [--limit N] [--any] [--project P] [--all-projects]
  memory-search.py --related <path|topic> [--about "<words>"] [--project P] [--all] [--limit N]

Searches, for the project (default: from .raven/manifest.json or git):
  - the hub              ~/RavenVault/projects/<project>.md
  - session notes        ~/RavenVault/sessions/<date>-<project>.md
  - concept and decision notes in concepts/ and decisions/ whose front matter
    says `project: <project>` or that the hub links to
Never searched: sessions/raw/, projects/.history/.

A line matches when it holds every word (case-insensitive); --any means at
least one. When no line holds every word (and --any was not given), the search
is retried once with any of the words, common and short words left out
(RETRY_STOP_WORDS, under 3 characters); that output says so and shows how many
of the words each line holds. Results come back best first: live decisions, other hub lines,
decision notes, concept notes, session notes; newer before older; replaced
decisions last and marked. Printed lines are passed through the secret masker.

--related answers "what is recorded about this file or area?": the live decisions
and open proposals whose `topics:` field names the topic, its concept note and the
sessions that wrote files of that topic. Read-only too; see related().

Exit codes: 0 results printed, 1 searched, nothing matched, 2 bad input,
3 search unavailable (nothing was searched, or it could not be done safely).
Exit 3 also prints "could not check: …" on stdout: it is not "no decisions".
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
RETRY_MIN_LEN = 3
RETRY_STOP_WORDS = frozenset("""
    the a an is are was were be been being how what which who whom why when where should
    would could can do does did we our us you your i me my in of to for and or not no it its
    this that these those with on at by from as about into than then there here has have had
    will shall may might must any all some project projects""".split())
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


def retry_terms(query: str) -> list[str]:
    """Words worth an any-word retry: no stop words, none under RETRY_MIN_LEN characters."""
    words = list(dict.fromkeys(query.lower().split()))
    return [w for w in words if len(w.strip(".,;:!?\"'()")) >= RETRY_MIN_LEN
            and w.strip(".,;:!?\"'()") not in RETRY_STOP_WORDS]


def _could_not_check(out, err, exc) -> int:
    """Exit 3: one clear line on stdout (where an agent reads), the detail on stderr."""
    print(f"memory-search: could not check: {exc} (this is not the same as \"no decisions\")", file=out)
    print(f"memory-search: UNAVAILABLE — {exc}", file=err)
    return 3


def _mask(text: str) -> str:
    res = vc.redact_text_checked(text)
    if res is None:  # checked in search(); never print unmasked
        raise Unavailable("secret masking is unavailable, so nothing is printed")
    return res[0]


# --- --related: what is recorded about a file or a topic (Stage H2) ---------------------------
RELATED_DECISIONS = 40  # one line each; old decisions must not be cut (A/B study 2026-12-24)
RELATED_PROPOSALS = 3
RELATED_SESSIONS = 5
_ENTRY_RE = re.compile(r"^## Session Entry", re.M)
_TOP_FILES_RE = re.compile(r"^### Top files[ \t]*$", re.M)
_NEXT_SECTION_RE = re.compile(r"^(?:#{2,3} |---\s*$)", re.M)
_FILE_LINE_RE = re.compile(r"^- `([^`]+)`\s*$")
_DEC_SECTION_RE = re.compile(r"^##[ \t]+Key decisions[ \t]*$", re.M | re.I)


def _read_note(path: pathlib.Path) -> Optional[str]:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        return _decode(path.read_bytes()).replace("\r\n", "\n")
    except OSError:
        return None


def _known_topics(project: str, hub_text: str, dec_mod, topics_mod) -> set[str]:
    """Topic names this lookup accepts: any on this project's D or P lines, any with a
    concept note for the project, and every name topics.py gives."""
    known = {t for _, t in topics_mod.KEYWORD_TOPICS} | set(topics_mod.TOPIC_ICONS)
    for row in dec_mod.hub_decisions(hub_text) + dec_mod.hub_proposals(hub_text):
        known.update(row.get("topics") or [])
    prefix = f"{project}-"
    for p in _list_md(vc.CONCEPTS):
        if p.stem.startswith(prefix):
            known.add(p.stem[len(prefix):])
    return known


def _hand_typed_live(hub_text: str) -> int:
    """Live bullets under Key decisions that are not D<n> lines (hand-typed): no topic."""
    m = _DEC_SECTION_RE.search(hub_text)
    if m is None:
        return 0
    nxt = re.search(r"^##\s+", hub_text[m.end():], re.M)
    block = hub_text[m.end(): m.end() + nxt.start() if nxt else len(hub_text)]
    n = 0
    for ln in block.splitlines():
        s = ln.strip()
        if not s.startswith("- "):
            continue
        body = s[2:].strip()
        if (re.match(r"^(~~)?D\d+ · \d{4}-", body) or body.startswith("~~")
                or vc._is_placeholder(body) or "superseded" in body.lower()):
            continue
        n += 1
    return n


def _session_dates(project: str, topic: str, root: pathlib.Path, topics_mod) -> list[str]:
    """Dates of this project's session notes that list a written file of `topic`, newest first."""
    dates = []
    for p in _list_md(vc.SESSIONS):
        m = _SESSION_RE.match(p.name)
        if not m or m.group(2) != project:
            continue
        text = _read_note(p)
        if not text:
            continue
        hit = False
        for tm in _TOP_FILES_RE.finditer(text):
            nxt = _NEXT_SECTION_RE.search(text, tm.end())
            for line in text[tm.end(): nxt.start() if nxt else len(text)].splitlines():
                fm = _FILE_LINE_RE.match(line.strip())
                rel = topics_mod.relative_path(fm.group(1), str(root), project) if fm else None
                if rel and topics_mod.topic_for(rel) == topic:
                    hit = True
                    break
            if hit:
                break
        if hit:
            dates.append(m.group(1))
    return sorted(set(dates), reverse=True)


def _looks_like_path(target: str, root: pathlib.Path) -> bool:
    if any(c in target for c in "/\\."):
        return True
    try:
        return (root / target).is_file()
    except OSError:
        return False


def _about_words(about: str) -> list[str]:
    """Words of the request worth matching: 3+ characters, not a stop word, lower case, unique."""
    out: list[str] = []
    for w in re.findall(r"[a-z0-9]+", (about or "").lower()):
        if len(w) >= 3 and w not in RETRY_STOP_WORDS and w not in out:
            out.append(w)
    return out


def _same_word(a: str, b: str) -> bool:
    """refund ~ refunds ~ refunded: equal, or a shared stem of 5+ characters."""
    if a == b:
        return True
    n = min(len(a), len(b))
    return n >= 5 and a[:5] == b[:5] and abs(len(a) - len(b)) <= 3


def _matches(text: str, words: list[str]) -> list[str]:
    tokens = set(re.findall(r"[a-z0-9]+", text.lower()))
    return [w for w in words if any(_same_word(w, t) for t in tokens)]


def related(target: str, *, project: str, root: pathlib.Path, limit: int = RELATED_DECISIONS,
            show_all: bool = False, about: str = "") -> tuple[int, list[str]]:
    """(exit code, output lines) for --related. Lines are not masked yet: run() masks them."""
    import decision as dec_mod  # noqa: E402 — same folder; imported here so plain search never needs it
    import topics as topics_mod  # noqa: E402

    target = target.strip()
    hub = vc.PROJECTS / f"{project}.md"
    hub_text = (_read_note(hub) or "") if hub.is_file() else ""
    if not hub.is_file() and not any(
            _SESSION_RE.match(p.name) and _SESSION_RE.match(p.name).group(2) == project
            for p in _list_md(vc.SESSIONS)):
        raise Unavailable(f"no memory notes found for project '{project}' in {vc.VAULT}; nothing was "
                          f"searched (check --project)")

    source = ""
    if _looks_like_path(target, root) or (pathlib.Path.cwd() / target).is_file():
        rel = topics_mod.relative_path(vc.from_shell(target, root), str(root), project)
        if rel is None:
            return 1, [f"memory-search: {target} is outside project '{project}' ({root}); "
                       f"no topic to look up"]
        topic = topics_mod.topic_for(rel)
        if not topic:
            name = rel.rsplit("/", 1)[-1]
            return 1, [f"memory-search: {rel} has no topic (tool, docs-less or unclear file); "
                       f"try a keyword search: memory-search.py \"{name}\""]
        source = f"  (from {rel})"
    else:
        topic = topics_mod.slug(target)
        known = _known_topics(project, hub_text, dec_mod, topics_mod)
        if topic not in known:
            mine = sorted({t for row in dec_mod.hub_decisions(hub_text) + dec_mod.hub_proposals(hub_text)
                           for t in row.get("topics") or []})
            hint = f"; this project's topics: {', '.join(mine)}" if mine else ""
            return 1, [f"memory-search: unknown topic '{target}'{hint}. "
                       f"For a file, give its path; for words, run memory-search.py \"<words>\""]

    rows = dec_mod.hub_decisions(hub_text)
    live = [r for r in rows if not r["struck"]]
    mine = [r for r in rows if topic in (r.get("topics") or []) and (show_all or not r["struck"])]
    words = _about_words(about)
    hits = {id(r): _matches(r["text"], words) for r in mine} if words else {}
    # live first; with --about, most matching words first; then newest first
    mine.sort(key=lambda r: (not r["struck"], len(hits.get(id(r), [])), r["date"], r["id"]), reverse=True)
    props = [r for r in dec_mod.hub_proposals(hub_text)
             if r["state"] == "proposed" and topic in (r.get("topics") or [])]
    props.sort(key=lambda r: (r["date"], r["id"]), reverse=True)
    no_topic = sum(1 for r in live if not r.get("topics")) + _hand_typed_live(hub_text)

    out = [f"topic: {topic}{source}"]
    found = False
    label = "decisions (live and replaced)" if show_all else "decisions (live)"
    if mine:
        found = True
        out.append(label)
        for r in mine[:limit]:
            text = _clip(r["text"])
            if r["struck"]:
                by = f" (replaced by D{r['replaced_by']})" if r.get("replaced_by") else " (replaced)"
                out.append(f"  ~~D{r['id']}~~  {r['date']}  {text}{by}")
            else:
                why = hits.get(id(r))
                tag = f"  [matches: {', '.join(why)}]" if why else ""
                out.append(f"  D{r['id']}  {r['date']}  {text}{tag}")
        if len(mine) > limit:
            out.append(f"  (+{len(mine) - limit} more; use --limit)")
    else:
        out.append(f"{label}: none with this topic")
    if props:
        found = True
        out.append("unconfirmed")
        for r in props[:RELATED_PROPOSALS]:
            out.append(f"  P{r['id']}  {r['date']}  {_clip(r['text'])}")
        if len(props) > RELATED_PROPOSALS:
            out.append(f"  (+{len(props) - RELATED_PROPOSALS} more)")
    cpath = vc.CONCEPTS / f"{project}-{topic}.md"
    ctext = _read_note(cpath) if cpath.is_file() else None
    if ctext is not None:
        found = True
        meta, _ = _front_matter(ctext.split("\n"))
        bits = []
        if meta.get("files"):
            bits.append(f"{meta['files']} files")
        if meta.get("last_seen"):
            bits.append(f"last {meta['last_seen']}")
        out.append(f"concept   concepts/{cpath.name}" + (f"  ({', '.join(bits)})" if bits else ""))
    else:
        out.append("concept   none yet (written once 2 files of this topic were written)")
    dates = _session_dates(project, topic, root, topics_mod)
    if dates:
        found = True
        more = f" (+{len(dates) - RELATED_SESSIONS} more)" if len(dates) > RELATED_SESSIONS else ""
        out.append(f"sessions  {', '.join(dates[:RELATED_SESSIONS])}{more}  (wrote files in {topic})")
    else:
        out.append("sessions  none wrote files in this topic")
    if no_topic:
        noun = "decision has" if no_topic == 1 else "decisions have"
        out.append(f"note: {no_topic} live {noun} no topic; use a keyword search for those")
    return (0 if found else 1), out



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
    ap.add_argument("query", nargs="?", default=None, help="words to look for")
    ap.add_argument("--related", metavar="PATH|TOPIC",
                    help="what is recorded about a file or a topic (decisions, proposals, concept, sessions)")
    ap.add_argument("--about", metavar="WORDS", default="",
                    help="with --related: rank the topic's decisions by these words (the request), then by date")
    ap.add_argument("--all", action="store_true", dest="show_all",
                    help="with --related: also list replaced decisions, struck")
    ap.add_argument("--limit", type=_parse_limit, default=DEFAULT_LIMIT, help="most results to show")
    ap.add_argument("--any", action="store_true", dest="any_mode", help="match lines with any word")
    ap.add_argument("--project", help="project name (default: from .raven/manifest.json or git)")
    ap.add_argument("--all-projects", action="store_true", help="search every project's notes")
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    root = pathlib.Path(root).resolve() if root else vc.project_root()
    if args.related is not None:
        if args.query is not None or args.any_mode or args.all_projects:
            print("memory-search: --related takes no words, --any or --all-projects", file=err)
            return 2
        if not args.related.strip():
            print("memory-search: --related needs a path or a topic", file=err)
            return 2
        project = args.project or vc.manifest_project_name(root)
        limit = args.limit if "--limit" in argv or any(a.startswith("--limit=") for a in argv) \
            else RELATED_DECISIONS
        try:
            if vc.redact_text_checked("") is None:
                raise Unavailable("secret masking is unavailable, so nothing is printed")
            code, lines = related(args.related, project=project, root=root, limit=limit,
                                  show_all=args.show_all, about=args.about)
            masked = [_mask(ln) for ln in lines]
        except Unavailable as exc:
            return _could_not_check(out, err, exc)
        for ln in masked:
            print(ln, file=out)
        return code
    if args.about:
        print("memory-search: --about goes with --related", file=err)
        return 2
    if args.show_all:
        print("memory-search: --all goes with --related", file=err)
        return 2
    if args.query is None or not args.query.split():
        print("memory-search: the query is empty", file=err)
        return 2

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
        all_words = list(dict.fromkeys(args.query.lower().split()))
        retry: list[str] = []
        if total == 0 and not args.any_mode and len(all_words) > 1:
            retry = retry_terms(args.query)
            if retry:
                hits, total, stats, notes = search(
                    " ".join(retry), project=project, limit=args.limit, any_mode=True,
                    all_projects=args.all_projects,
                )
        if total == 0:
            tried = f" (also tried any of: {_clip(_mask(' '.join(retry)), QUERY_ECHO_MAX)})" if retry else ""
            print(f"memory-search: no results for '{shown_query}' in {scope}{tried} (searched {files})",
                  file=out)
            for n in notes:
                print(f"note: {n}", file=out)
            return 1
        lines = []
        for i, h in enumerate(hits, 1):
            label = _LABELS.get(h.kind, h.kind)
            count = f"  ({h.terms} of {len(retry)} words)" if retry else ""
            lines.append(f"[{i}] {label} {h.rel}:{h.line_no}  {_clip(_mask(h.text))}{count}")
    except Unavailable as exc:
        return _could_not_check(out, err, exc)

    noun = "result" if total == 1 else "results"
    if retry:
        skipped = [w for w in all_words if w not in retry]
        skip_note = f" (skipped common or short words: {', '.join(skipped)})" if skipped else ""
        print(f"memory-search: no line has all {len(all_words)} words; showing lines with any of "
              f"'{_clip(_mask(' '.join(retry)), QUERY_ECHO_MAX)}'{_mask(skip_note)}", file=out)
        print(f"memory-search: {total} {noun} with any of those words in {scope} (searched {files})", file=out)
    else:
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
