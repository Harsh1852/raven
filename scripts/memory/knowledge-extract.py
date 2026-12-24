#!/usr/bin/env python3
"""
knowledge-extract.py — what happened this turn: topic areas worked in, decisions stated.

Runs from the Stop hook (all Stop hooks run in parallel). Rule-based: no model call.

  1. Concepts: the newest entry's "### Top files" (the files the session wrote) are
     made relative to the project root and mapped to topics (topics.py). A topic with
     at least MIN_FILES files becomes concepts/<project>-<topic>.md; lines under
     "## Notes" in it are kept.
  2. Proposed decisions: the user's new prompts in the hook's transcript are checked
     with the phrase rules (decision_capture.py); matches become P lines under
     "## Proposed decisions" (via: words). The agent also proposes decisions in any
     wording itself (decision.py propose; the card's rule).
  3. One hub write under vault_common.hub_lock: concept links under "## Concepts",
     new proposals, and "asked:" on open proposals nobody was asked about yet. The
     hub is backed up first and keeps its encoding and line ends.
  4. If it marked proposals as asked (and stop_hook_active is not set, and
     .raven/decisions.json does not say ask=card), it exits 2 with the question on
     stderr: Claude Code continues the turn and the agent asks the user once.

Usage:
  python3 knowledge-extract.py [--project P] [--quiet] [--dry-run]
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import re
import sys
from typing import Optional

_HERE = pathlib.Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import decision as dec  # noqa: E402
import decision_capture as cap  # noqa: E402
import topics  # noqa: E402
import vault_common as vc  # noqa: E402

MIN_FILES = 2          # different files of one topic before it becomes a concept
MAX_FILES_LISTED = 30  # newest files kept in a concept note
MAX_HISTORY_NOTES = 60  # session notes read when counting files for a new topic
NOTE_SOURCE = "knowledge-extract"

_ENTRY_RE = re.compile(r"^## Session Entry", re.M)
_TOP_FILES_RE = re.compile(r"^### Top files[ \t]*$", re.M)
_NEXT_SECTION_RE = re.compile(r"^(?:#{2,3} |---\s*$)", re.M)
_FILE_LINE_RE = re.compile(r"^- `([^`]+)`\s*$")
_NOTE_FILE_RE = re.compile(r"^- `([^`]+)` — (\d{4}-\d{2}-\d{2})\s*$")
_CONCEPTS_HEAD_RE = re.compile(r"^##[ \t]+Concepts[ \t]*$", re.M)
_NEXT_HEAD_RE = re.compile(r"^##\s+", re.M)
_RECENT_RE = re.compile(r"^## Recent sessions", re.M)


# --- reading session notes -------------------------------------------------------------


def session_notes(project: str) -> list[pathlib.Path]:
    """This project's session notes, newest date first. The name must be exactly
    <date>-<project>.md, so a project called 'app' does not read 'wardrobe-app'."""
    own = re.compile(rf"(\d{{4}}-\d{{2}}-\d{{2}})-{re.escape(project)}\.md")
    if not vc.SESSIONS.is_dir():
        return []
    found = [(m.group(1), p) for p in vc.SESSIONS.glob("*.md") if (m := own.fullmatch(p.name))]
    return [p for _, p in sorted(found, key=lambda t: t[0], reverse=True)]


def note_date(path: pathlib.Path) -> str:
    return path.name[:10]


def top_files(entry: str) -> list[str]:
    """The paths under '### Top files' in one session entry."""
    m = _TOP_FILES_RE.search(entry)
    if m is None:
        return []
    nxt = _NEXT_SECTION_RE.search(entry, m.end())
    out = []
    for line in entry[m.end(): nxt.start() if nxt else len(entry)].splitlines():
        fm = _FILE_LINE_RE.match(line.strip())
        if fm:
            out.append(fm.group(1))
    return out


def entries(text: str) -> list[str]:
    """Session entries in file order (obsidian-log appends, so the last is the newest)."""
    starts = [m.start() for m in _ENTRY_RE.finditer(text)]
    if not starts:
        return [text] if text.strip() else []
    return [text[a:b] for a, b in zip(starts, starts[1:] + [len(text)])]


def _read(path: pathlib.Path) -> str:
    """Text with \\n line ends, in whichever encoding the note was written."""
    try:
        return vc.read_text_exact(path)[0]
    except UnicodeDecodeError:
        return path.read_bytes().decode("cp1252", errors="replace").replace("\r\n", "\n")


def topic_files(paths: list[str], root: Optional[str], project: str, date: str) -> dict[str, dict[str, str]]:
    """{topic: {relative path: date}} for raw paths from one note."""
    out: dict[str, dict[str, str]] = {}
    for raw in paths:
        rel = topics.relative_path(raw, root, project)
        topic = topics.topic_for(rel) if rel else None
        if topic:
            out.setdefault(topic, {})[rel] = date
    return out


def _merge(into: dict[str, dict[str, str]], more: dict[str, dict[str, str]]) -> None:
    for topic, files in more.items():
        bucket = into.setdefault(topic, {})
        for rel, date in files.items():
            if date > bucket.get(rel, ""):
                bucket[rel] = date


def history(project: str, root: Optional[str], wanted: set[str]) -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    """For `wanted` topics, across the newest session notes (every entry):
    ({topic: {file: last date written}}, {topic: first date seen})."""
    out: dict[str, dict[str, str]] = {}
    first: dict[str, str] = {}
    for path in session_notes(project)[:MAX_HISTORY_NOTES]:
        try:
            text = _read(path)
        except OSError:
            continue
        for entry in entries(text):
            found = topic_files(top_files(entry), root, project, note_date(path))
            found = {t: f for t, f in found.items() if t in wanted}
            _merge(out, found)
            for t in found:
                first[t] = min(first.get(t, note_date(path)), note_date(path))
    return out, first


# --- concept notes -----------------------------------------------------------------------


def concept_path(project: str, topic: str) -> pathlib.Path:
    return vc.CONCEPTS / f"{project}-{topic}.md"


def read_concept(path: pathlib.Path) -> Optional[dict]:
    """Existing note: {'meta', 'files', 'notes_tail'}, or None if missing.
    Raises ValueError for a note this script did not write (it is never touched)."""
    try:
        text = _read(path)
    except FileNotFoundError:
        return None
    meta, body = vc.parse_frontmatter(text)
    if meta.get("source") != NOTE_SOURCE:
        raise ValueError(f"{path.name} was not written by knowledge-extract; left alone")
    m = re.search(r"^## Notes[ \t]*$", body, re.M)
    generated, tail = (body[: m.start()], body[m.end():].strip("\n")) if m else (body, "")
    files = {}
    for line in generated.splitlines():  # only the generated part: your Notes are not file lines
        fm = _NOTE_FILE_RE.match(line.strip())
        if fm:
            files[fm.group(1)] = fm.group(2)
    return {"meta": meta, "files": files, "notes_tail": tail}


def render_concept(project: str, topic: str, files: dict[str, str], first_seen: str, notes_tail: str) -> str:
    listed = sorted(files.items(), key=lambda kv: (kv[1], kv[0]), reverse=True)[:MAX_FILES_LISTED]
    last_seen = max(d for _, d in listed)
    name = f"{topic} ({project})"
    lines = [
        "---",
        "type: concept",
        f'name: "{name}"',
        f"project: {project}",
        f"topic: {topic}",
        f"icon: {topics.icon_for(topic)}",
        f"first_seen: {first_seen}",
        f"last_seen: {last_seen}",
        f"files: {len(listed)}",
        f"source: {NOTE_SOURCE}",
        "tags: [concept, raven]",
        "---",
        f"# {name}",
        "",
        f"[[projects/{project}]]",
        "",
        "## Files",
        *[f"- `{rel}` — {date}" for rel, date in listed],
        "",
        "Written by knowledge-extract.py from the files sessions wrote. "
        "The list above is rewritten; lines under Notes are kept.",
        "",
        "## Notes",
    ]
    if notes_tail:
        lines.append(notes_tail)
    return "\n".join(lines) + "\n"


def plan_concepts(
    project: str, root: Optional[str], entry_files: dict[str, dict[str, str]],
    session_project: Optional[str] = None,
) -> list[dict]:
    """What to write for the topics of the newest entry. Pure apart from reads.
    `project` names the hub and the notes; `session_project` the session notes (if different)."""
    plans, new_topics, existing = [], set(), {}
    for topic in sorted(entry_files):
        path = concept_path(project, topic)
        try:
            current = read_concept(path)
        except ValueError as exc:
            plans.append({"topic": topic, "path": path, "skip": str(exc)})
            continue
        if current is None:
            new_topics.add(topic)
        else:
            existing[topic] = current
    seen, firsts = history(session_project or project, root, new_topics) if new_topics else ({}, {})
    for topic in sorted(entry_files):
        path = concept_path(project, topic)
        if topic in existing:
            cur = existing[topic]
            files = dict(cur["files"])
            _merge({topic: files}, {topic: entry_files[topic]})
            first = cur["meta"].get("first_seen") or min(files.values())
            text = render_concept(project, topic, files, first, cur["notes_tail"])
            plans.append({"topic": topic, "path": path, "text": text, "new": False, "files": len(files)})
        elif topic in new_topics:
            files = dict(seen.get(topic, {}))
            _merge({topic: files}, {topic: entry_files[topic]})
            if len(files) < MIN_FILES:
                plans.append({"topic": topic, "path": path, "wait": len(files)})
                continue
            first = min([firsts.get(topic, "9999")] + list(files.values()))
            text = render_concept(project, topic, files, first, "")
            plans.append({"topic": topic, "path": path, "text": text, "new": True, "files": len(files)})
    return plans


# --- hub ## Concepts list ----------------------------------------------------------------


def add_hub_links(hub_text: str, links: list[str]) -> str:
    """Hub text with each link listed once under '## Concepts'. Pure."""
    missing = [ln for ln in links if ln not in hub_text]
    if not missing:
        return hub_text
    bullets = [f"- {ln}" for ln in missing]
    m = _CONCEPTS_HEAD_RE.search(hub_text)
    if m is None:
        block = "## Concepts\n" + "\n".join(bullets) + "\n\n"
        rm = _RECENT_RE.search(hub_text)
        if rm:  # never after Recent sessions: that section is rewritten every Stop
            return hub_text[: rm.start()] + block + hub_text[rm.start():]
        return hub_text.rstrip() + "\n\n" + block.rstrip() + "\n"
    start = m.end()
    nxt = _NEXT_HEAD_RE.search(hub_text, start)
    end = nxt.start() if nxt else len(hub_text)
    kept = [
        ln for ln in hub_text[start:end].split("\n")
        if not (ln.strip().startswith("- ") and vc._is_placeholder(ln.strip()[2:]))
    ]
    while kept and not kept[0].strip():
        kept.pop(0)
    while kept and not kept[-1].strip():
        kept.pop()
    body = "\n" + "\n".join(kept + bullets) + "\n" + ("\n" if nxt else "")
    return hub_text[:start] + body + hub_text[end:]


def update_hub(
    project: str, root: Optional[str], links: list[str], payload: dict, *,
    dry_run: bool = False, out=None, turn_topics: Optional[list[str]] = None,
) -> list[dict]:
    """The one hub write of the turn, under hub_lock: concept links, proposed decisions
    from what the user said (decision_capture), and marking which proposals get asked now.
    Returns the proposals the agent must ask about before the turn ends ([] = do not block).

    The hub keeps its encoding and line ends, so bytes nobody changed stay the same.
    """
    out = out or sys.stdout
    rootp = pathlib.Path(root or ".")
    cfg = cap.settings(rootp)
    session_id = payload.get("session_id") if isinstance(payload.get("session_id"), str) else ""
    transcript = payload.get("transcript_path")
    transcript = pathlib.Path(transcript) if isinstance(transcript, str) and transcript else None
    sentences, state, key = ([], {}, "")
    if cfg["auto"] != "off" and transcript:
        sentences, state, key = cap.new_sentences(rootp, session_id, transcript)
    ask_now = (cfg["auto"] == "propose" and cfg["ask"] == "now" and bool(payload)
               and not payload.get("stop_hook_active"))
    # Proposals get a topic from the files this turn wrote only when they agree on one
    # (dec.turn_topic): phrase-rule proposals here, and the agent's own proposals from this
    # turn that have none (tagged below).
    turn_topics = dec.turn_topic(list(turn_topics or []))
    pstate = state if key else cap._load_state(rootp)
    since = (pstate.get(cap.PMAX_KEY) or {}).get("p")
    hub = vc.PROJECTS / f"{project}.md"
    if not links and not sentences and not hub.exists():
        if key and not dry_run:
            cap._save_state(rootp, state)
        return []
    if dry_run:
        print(f"knowledge-extract: would list {len(links)} concept(s) under ## Concepts", file=out)
        if sentences:
            print(f"knowledge-extract: would propose {len(sentences)} decision(s) from what the user said", file=out)
        return []
    hub = vc.ensure_project_hub(project)
    date = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    ask: list[dict] = []
    try:
        with vc.hub_lock(hub):
            try:
                text, encoding, newline = vc.read_text_exact(hub)
            except UnicodeDecodeError:
                print("knowledge-extract: hub encoding not recognised; hub not changed", file=out)
                return []
            new = add_hub_links(text, links)
            lines: list[str] = []
            new, tagged = cap.tag_new_proposals(new, turn_topics or [], since)
            lines += [f"P{i}: topics from this turn's files" for i in tagged]
            if cfg["auto"] != "off":
                try:
                    new, more, added, expired = cap.apply_capture(
                        new, sentences, mode=cfg["auto"], date=date, session_id=session_id,
                        expire_days=cfg["expire_days"], topics=turn_topics or [],
                    )
                    lines += more
                except RuntimeError as exc:
                    print(f"knowledge-extract: {exc}; hub not changed", file=out)
                    return []
            if ask_now:
                ask = dec.unasked(new)
                new = dec.mark_asked(new, [r["id"] for r in ask], date=date)
            pstate[cap.PMAX_KEY] = {"p": cap.max_proposal_id(new), "at": date}
            if new != text:
                if vc.snapshot_hub(hub, project) is None:
                    print(f"knowledge-extract: could not back up the hub into {vc.hub_history_dir()}; "
                          "hub not changed", file=out)
                    return []
                vc.write_text_exact(hub, new, encoding, newline)
                added_links = [ln for ln in links if ln not in text]
                if added_links:
                    print(f"knowledge-extract: hub: added {len(added_links)} link(s)", file=out)
                for line in lines:
                    print(f"knowledge-extract: {line}", file=out)
                try:
                    dec.sync_notes(project, new)
                except (dec.DecisionError, OSError, UnicodeError) as exc:
                    print(f"knowledge-extract: decision notes not updated ({exc})", file=out)
            elif links:
                print("knowledge-extract: hub already lists them", file=out)
    except vc.HubLocked as exc:
        # Nothing written; the prompts are read again next turn (state not saved).
        print(f"knowledge-extract: {exc}; hub not changed this turn", file=out)
        return []
    except UnicodeEncodeError:
        print("knowledge-extract: text the hub's encoding cannot hold; hub not changed", file=out)
        return []
    if key or cap.PMAX_KEY in pstate:
        try:
            cap._save_state(rootp, pstate)
        except OSError as exc:
            print(f"knowledge-extract: could not save capture state ({exc})", file=out)
    return ask


# --- main --------------------------------------------------------------------------------


def project_root() -> str:
    return str(vc.project_root())


WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")


def written_files(transcript: pathlib.Path) -> list[str]:
    """file_path of every write the assistant made, in order (as obsidian-log reads them)."""
    out: list[str] = []
    try:
        handle = transcript.open(encoding="utf-8", errors="replace")
    except OSError:
        return out
    with handle:
        for line in handle:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            msg = e.get("message") if isinstance(e, dict) else None
            if not isinstance(msg, dict) or msg.get("role") != "assistant":
                continue
            for block in msg.get("content") or []:
                if (isinstance(block, dict) and block.get("type") == "tool_use"
                        and block.get("name") in WRITE_TOOLS):
                    fp = (block.get("input") or {}).get("file_path") or (block.get("input") or {}).get("notebook_path")
                    if isinstance(fp, str) and fp:
                        out.append(fp)
    return out


GIT_FILES_MAX = 2000  # a working tree with more changed paths than this is not tracked per turn


def session_start_ns(transcript: pathlib.Path) -> int:
    """When the session began: the first transcript entry's timestamp, else the file's
    birth time (where the OS has one), else 0 (then dirty files all count once)."""
    try:
        with transcript.open(encoding="utf-8", errors="replace") as fh:
            for _ in range(20):
                line = fh.readline()
                if not line:
                    break
                try:
                    ts = json.loads(line).get("timestamp")
                except (ValueError, AttributeError):
                    continue
                if isinstance(ts, str) and ts:
                    dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
                    return int(dt.timestamp() * 1_000_000_000)
    except (OSError, ValueError):
        pass
    try:
        return int(transcript.stat().st_birthtime * 1_000_000_000)
    except (OSError, AttributeError):
        return 0


def git_changed_files(root: pathlib.Path, seen: dict, since_ns: int) -> tuple[list[str], dict]:
    """Files git sees as changed since the last end of turn: committed since the HEAD
    recorded then, and working-tree changes (porcelain, untracked included) whose
    modification time is new. The agent may edit through Bash, which Write/Edit tool
    calls do not show. Returns (absolute paths, new state). No git: ([], seen)."""
    top = vc.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"])
    if not top:
        return [], seen
    top_p = pathlib.Path(top)
    head = vc.run(["git", "-C", top, "rev-parse", "HEAD"])
    out: list[str] = []
    last_head = seen.get("head")
    if head and last_head and last_head != head:
        diff = vc.run(["git", "-C", top, "diff", "--name-only", last_head, head])
        out += [str(top_p / ln) for ln in diff.splitlines() if ln.strip()]
    raw = vc.run(["git", "-C", top, "status", "--porcelain=v1", "-z", "--untracked-files=all"])
    entries = raw.split("\0") if raw else []
    if len(entries) > GIT_FILES_MAX:
        entries = []  # too many to follow; Write/Edit files still count
    old = seen.get("mtimes") or {}
    mtimes: dict[str, int] = {}
    i = 0
    while i < len(entries):
        e = entries[i]
        i += 1
        if len(e) < 4:
            continue
        status, rel = e[:2], e[3:]
        if status[0] in "RC":
            i += 1  # the next entry is the old name of a rename/copy
        path = top_p / rel
        try:
            mt = path.stat().st_mtime_ns
        except OSError:
            mt = 0  # deleted
        mtimes[rel] = mt
        if old.get(rel) == mt:
            continue  # unchanged since the last end of turn: counted then
        if rel not in old and mt and mt < since_ns:
            continue  # dirty before this session started
        out.append(str(path))
    return list(dict.fromkeys(out)), {"head": head or last_head, "mtimes": mtimes}


def _turn_files(root: Optional[str], payload: dict, sp: str, out) -> Optional[tuple[list[str], str]]:
    """(files written since the last Stop, today) from the hook's transcript, or None
    when there is no transcript (a manual run: then the session note is used).

    The Stop hooks run in parallel, so obsidian-log has usually not appended this turn's
    entry yet; reading the session note would skip a turn's files."""
    transcript = payload.get("transcript_path")
    if not isinstance(transcript, str) or not transcript:
        return None
    rootp = pathlib.Path(root or ".")
    key = payload.get("session_id") if isinstance(payload.get("session_id"), str) else transcript
    state = cap._load_state(rootp)
    files = written_files(pathlib.Path(transcript))
    done = state.get(key, {}).get("files", 0)
    if done > len(files):  # transcript replaced (a rewind): start over
        done = 0
    entry = state.get(key, {})
    # first turn of a session: dirty files older than the session are not its work
    since = int(entry.get("since") or session_start_ns(pathlib.Path(transcript)))
    try:
        git_files, git_state = git_changed_files(rootp, entry.get("git") or {}, since)
    except Exception:  # fail-soft: git problems never stop the turn
        git_files, git_state = [], entry.get("git") or {}
    state[key] = {**entry, "files": len(files), "git": git_state, "since": since}
    try:
        cap._save_state(rootp, state)
    except OSError as exc:
        print(f"knowledge-extract: could not save capture state ({exc})", file=out)
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    return list(dict.fromkeys(files[done:] + git_files)), today


def concepts(
    project: str, root: Optional[str], *, session_project: Optional[str] = None,
    dry_run: bool = False, out=None, payload: Optional[dict] = None,
    topics_out: Optional[list] = None,
) -> tuple[int, list[str]]:
    """Concept notes for the files this turn wrote. Returns (notes written, hub links).
    When topics_out is given, the topic of each such file is appended to it (one entry
    per file; files with no topic are not in entry_files)."""
    out = out or sys.stdout
    sp = session_project or project
    from_transcript = None if dry_run else _turn_files(root, payload or {}, sp, out)
    if from_transcript is not None:
        files, today = from_transcript
        entry_files = topic_files(files, root, sp, today)
        if not entry_files:
            print("knowledge-extract: no project files written this turn", file=out)
            return 0, []
    else:
        notes = session_notes(sp)
        if not notes:
            print(f"knowledge-extract: no session notes yet for {sp}", file=out)
            return 0, []
        newest = notes[0]
        found = entries(_read(newest))
        entry = found[-1] if found else ""
        entry_files = topic_files(top_files(entry), root, sp, note_date(newest))
        if not entry_files:
            print(f"knowledge-extract: no project files in the newest entry of {newest.name}", file=out)
            return 0, []

    if topics_out is not None:
        topics_out.extend(t for t, files in entry_files.items() for _ in files)
    written, links = 0, []
    for plan in plan_concepts(project, root, entry_files, session_project=sp):
        topic, path = plan["topic"], plan["path"]
        if "skip" in plan:
            print(f"knowledge-extract: {plan['skip']}", file=out)
            continue
        if "wait" in plan:
            print(f"knowledge-extract: {topic}: {plan['wait']} file(s) so far, needs {MIN_FILES}", file=out)
            continue
        links.append(f"[[concepts/{path.stem}]]")
        # Mask first, then compare, so a masked value does not cause a rewrite every turn.
        safe = vc.redact_for_write(plan["text"], f"concept note {path.name}")
        if safe is None:
            print("knowledge-extract: secret redaction unavailable; nothing written", file=out)
            return written, []
        try:
            unchanged = path.read_text(encoding="utf-8") == safe
        except (OSError, UnicodeError):
            unchanged = False
        if unchanged:
            continue
        verb = "would write" if dry_run else ("created" if plan["new"] else "updated")
        if not dry_run:
            path.parent.mkdir(parents=True, exist_ok=True)
            vc._atomic_write_text(path, safe)
        written += 1
        print(f"knowledge-extract: {verb} {path.name} ({plan['files']} file(s))", file=out)
    return written, links


def turn(
    project: str, root: Optional[str], *, payload: Optional[dict] = None,
    session_project: Optional[str] = None, dry_run: bool = False, out=None,
) -> tuple[int, list[dict]]:
    """End of a turn: concepts, then the one hub write. Returns (concept notes written,
    proposals to ask about now)."""
    turn_topics: list[str] = []
    written, links = concepts(project, root, session_project=session_project, dry_run=dry_run, out=out,
                              payload=payload, topics_out=turn_topics)
    ask = update_hub(project, root, links, payload or {}, dry_run=dry_run, out=out,
                     turn_topics=turn_topics)
    return written, ask


def run(project: str, root: Optional[str], *, dry_run: bool = False, out=None) -> int:
    """Concepts and the hub write, without a hook payload. Returns concept notes written."""
    return turn(project, root, dry_run=dry_run, out=out)[0]


def hook_payload() -> dict:
    """The Stop hook's JSON on stdin; only read when hook-run.py started this script."""
    if os.environ.get("RAVEN_HOOK_RUN") != pathlib.Path(__file__).name:
        return {}
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def main(argv: Optional[list[str]] = None) -> int:
    """Exit 2 (with the instruction on stderr) makes Claude Code continue the turn and ask
    the user about new proposals; every other outcome exits 0."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--project", default=None)
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="print what would change, write nothing")
    args = ap.parse_args(argv)
    root = project_root()
    payload = hook_payload()
    project = args.project or vc.manifest_project_name(pathlib.Path(root))
    session_project = args.project or vc.get_project(pathlib.Path(root))
    out = open(os.devnull, "w") if args.quiet else sys.stdout
    try:
        if not args.dry_run:
            vc.ensure_dirs()
        _, ask = turn(project, root, payload=payload, session_project=session_project,
                      dry_run=args.dry_run, out=out)
    finally:
        if args.quiet:
            out.close()
    if ask:
        print(cap.ask_instruction(ask), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception as e:
        print(f"knowledge-extract fail-soft: {e}", file=sys.stderr)
        code = 0
    sys.exit(code)
