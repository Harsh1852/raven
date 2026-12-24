#!/usr/bin/env python3
"""decision.py — record or replace one-line decisions in the project hub.

Rule-based: no model call, no network. Run it only when the user asks.

  decision.py add "chose X because Y" [--src COMMIT] [--project P] [--dry-run]
  decision.py supersede D1[,D2] "chose Z because W" [--src COMMIT] [--project P] [--dry-run]
  decision.py question "<an open question>"            (under ## Open questions, as Q<n>)
  decision.py answer Q2 [--decision "<the answer>"]    (marks it answered; --decision records a D too)
  decision.py export [--project P | --all-projects] [--dry-run]
  decision.py show D3 [D1 ...] | --all [--project P]   (read-only)

Each decision is one line under "## Key decisions" in
~/RavenVault/projects/<project>.md, newest first:

  - D3 · 2026-12-14 · chose X because Y · src: <commit> · replaces D1

A replaced decision is struck through and kept, never deleted:

  - ~~D1 · 2026-12-10 · chose A because B~~ · replaced by D3

The memory card hides struck lines. The card refreshes at the next Stop.

The hub line is the record. After every add / supersede, each numbered line
is also written as a note, ~/RavenVault/decisions/<project>-D<n>.md, which
the vault graph shows as a decision node. `export` rewrites those notes from
the hub (use it to backfill, or after editing hub lines by hand). Notes whose
hub line is gone are reported and left alone, never deleted.

`show` prints full hub lines (replaced ones too), secrets masked, and writes
nothing: the memory card shortens long decisions and lists older ones by id.

Exit codes: 0 ok, 1 write failed (nothing changed), 2 bad input. If the hub
line was written but a note was not, the exit code is 0 and stderr says to
run `export`.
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

import vault_common as vc  # noqa: E402

try:  # an older synced copy may not have topics.py: then decisions simply get no topics
    import topics as _topics  # noqa: E402
except ImportError:  # pragma: no cover
    _topics = None

MAX_TEXT = 300
MAX_TOPICS = 3
_TOPIC_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_HEADING_RE = re.compile(r"^##[ \t]+Key decisions[ \t]*$", re.M | re.I)
_NEXT_HEADING_RE = re.compile(r"^##\s+", re.M)
_RECENT_RE = re.compile(r"^## Recent sessions", re.M)
_ID_RE = re.compile(r"^-\s+(~~)?D(\d+) · ")
_SRC_RE = re.compile(r"^[0-9A-Za-z._/-]{1,64}$")
# Lines in the format this script writes; hand-typed bullets do not match and get no note.
_LIVE_LINE_RE = re.compile(r"^-\s+D(\d+) · (\d{4}-\d{2}-\d{2}) · (.+)$")
_STRUCK_LINE_RE = re.compile(r"^-\s+~~D(\d+) · (\d{4}-\d{2}-\d{2}) · (.+)~~(?: · replaced by D(\d+))?\s*$")
NOTE_SOURCE = "hub-key-decisions"  # front-matter marker: this note is generated from a hub line
LABEL_CHARS = 60

# Proposed decisions: spotted automatically (decision_capture.py), not settled until confirmed.
#   - P3 · 2026-12-23 · <the decision> · via: agent|words [· session: <id>] [· asked: <date>]
#   - ~~P2 · 2026-12-20 · <text> · session: <id>~~ · confirmed as D7 | rejected | expired
_P_HEADING_RE = re.compile(r"^##[ \t]+Proposed decisions[ \t]*$", re.M | re.I)
P_HEADING = "## Proposed decisions"
_P_ID_RE = re.compile(r"^-\s+(~~)?P(\d+) · ")
_P_OPEN_RE = re.compile(r"^-\s+P(\d+) · (\d{4}-\d{2}-\d{2}) · (.+)$")
_P_CLOSED_RE = re.compile(
    r"^-\s+~~P(\d+) · (\d{4}-\d{2}-\d{2}) · (.+)~~ · (confirmed as D(\d+)|rejected|expired)\s*$"
)
_SESSION_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
DEFAULT_EXPIRE_DAYS = 14


class DecisionError(Exception):
    """Bad input or an unusable hub. Exit code 2."""


def clean_text(raw: str) -> str:
    """One line, no field separators, no strike markers."""
    s = " ".join((raw or "").split())
    s = s.replace("·", ";").replace("~~", "~")
    if not s:
        raise DecisionError("decision text is empty")
    if len(s) > MAX_TEXT:
        raise DecisionError(f"decision text is {len(s)} characters; the limit is {MAX_TEXT}")
    return s


def parse_id(raw: str) -> int:
    m = re.fullmatch(r"[Dd](\d+)", (raw or "").strip())
    if not m:
        raise DecisionError(f"'{raw}' is not a decision id (expected D1, D2, ...)")
    return int(m.group(1))


def parse_ids(raw: str) -> list[int]:
    """'D1', 'D1,D2' or 'D1, d2' → [1, 2] (duplicates dropped, order kept)."""
    parts = [x for x in re.split(r"[,\s]+", (raw or "").strip()) if x]
    if not parts:
        raise DecisionError(f"'{raw}' is not a decision id (expected D1, or D1,D2)")
    return list(dict.fromkeys(parse_id(x) for x in parts))


def parse_pid(raw: str) -> int:
    m = re.fullmatch(r"[Pp](\d+)", (raw or "").strip())
    if not m:
        raise DecisionError(f"'{raw}' is not a proposal id (expected P1, P2, ...)")
    return int(m.group(1))


# --- topics ---------------------------------------------------------------------------------
# A decision can name up to MAX_TOPICS topics (the names concepts use: orders, auth, ...).
# They come from --topic, from the files a decision is about (--files, a --src commit, the
# files a turn wrote), never from the wording. Stored on the hub line after the text:
#   - D7 · 2026-12-23 · Round order totals per line · topics: orders, api · src: 1a2b3c4


def clean_topics(raw) -> list[str]:
    """Topic names from strings like 'orders' / 'orders, API' (lists allowed): slugged,
    no duplicates, at most MAX_TOPICS, in the order given."""
    out: list[str] = []
    items = [raw] if isinstance(raw, str) else list(raw or [])
    for item in items:
        for piece in str(item).split(","):
            name = _topics.slug(piece) if _topics else re.sub(r"[^a-z0-9]+", "-", piece.lower()).strip("-")[:40]
            if name and _TOPIC_NAME_RE.match(name) and name not in out:
                out.append(name)
    return out[:MAX_TOPICS]


PADDING_TOPICS = ("docs", "tests")  # the names topics.py gives docs and test files


def _drop_padding(found: list[str]) -> list[str]:
    """docs/tests are padding when their files are at most half of the files that map to
    a topic: then they are left out, unless they are the only topics."""
    real = [t for t in found if t not in PADDING_TOPICS]
    if real and (len(found) - len(real)) * 2 <= len(found):
        return real
    return found


def rank_topics(found: list[str]) -> list[str]:
    """One topic per file (files with no topic left out) → the decision's topics: padding
    dropped, the topic with most files first (ties in file order), at most MAX_TOPICS."""
    found = _drop_padding(list(found))
    return clean_topics(sorted(dict.fromkeys(found), key=lambda t: -found.count(t)))


def turn_topic(found: list[str]) -> list[str]:
    """Topics for a proposal from the files a turn wrote (one topic per file): the single
    topic they agree on once padding is dropped, else none. A turn that touched two areas
    says nothing about which one a decision is about."""
    distinct = set(_drop_padding(list(found)))
    return clean_topics(sorted(distinct)) if len(distinct) == 1 else []


def topics_for_files(paths, root: Optional[pathlib.Path], project: str = "") -> list[str]:
    """Topics of the files (absolute or project-relative, Windows paths too), ranked by
    rank_topics. Files outside the project or with no topic add nothing."""
    if _topics is None:
        return []
    found: list[str] = []
    for raw in paths or []:
        raw = vc.from_shell(str(raw), root)
        rel = _topics.relative_path(raw, str(root) if root else None, project)
        topic = _topics.topic_for(rel) if rel else None
        if topic:
            found.append(topic)
    return rank_topics(found)


def topics_for_commit(src: Optional[str], root: Optional[pathlib.Path], project: str = "") -> list[str]:
    """Topics of the files a commit changed (git show --name-only). No git, a bad
    commit or no topics gives []: never an error."""
    if not src or not _SRC_RE.match(src) or src.startswith("-"):
        return []
    cmd = ["git", "-C", str(root or "."), "show", "--name-only", "--pretty=format:", src, "--"]
    names = [ln.strip() for ln in vc.run(cmd).splitlines() if ln.strip()]
    return topics_for_files(names, None, project)


def _parse_topics(part: str) -> Optional[list[str]]:
    """['orders', 'api'] for a 'topics: orders, api' field, else None."""
    if not part.startswith("topics: "):
        return None
    return [t.strip() for t in part[8:].split(",") if t.strip()]


def _topics_field(topics) -> str:
    return f" · topics: {', '.join(topics)}" if topics else ""


def apply_decision(
    hub_text: str,
    text: str,
    *,
    date: str,
    src: Optional[str] = None,
    supersedes=None,
    from_proposal: Optional[int] = None,
    topics: Optional[list[str]] = None,
    fallback_topics: Optional[list[str]] = None,
) -> tuple[str, str, Optional[str]]:
    """Pure edit. Returns (new_hub_text, new_line, struck_lines_or_None); several struck
    lines are joined with newlines. `supersedes` is one id or a list: every one is struck
    with 'replaced by D<new>' in this one edit, and the new line says 'replaces D1, D2'.
    Topics: `topics` when given; else, on a supersede, the replaced decisions' topics;
    else `fallback_topics` (from a --src commit)."""
    if isinstance(supersedes, int):
        supersedes = [supersedes]
    supersedes = list(dict.fromkeys(supersedes or [])) or None
    text = clean_text(text)
    given = None if topics is None else clean_topics(topics)
    fallback = clean_topics(fallback_topics)
    if src is not None and not _SRC_RE.match(src):
        raise DecisionError(f"--src '{src}' must be a commit or ref (letters, digits, . _ / -)")

    m = _HEADING_RE.search(hub_text)
    if m is None:
        if supersedes:
            raise DecisionError(f"D{supersedes[0]} not found: the hub has no 'Key decisions' section")
        new_line = _format_line(1, date, text, src, None, from_proposal, given or fallback)
        rm = _RECENT_RE.search(hub_text)
        if rm:  # never after Recent sessions: that section is rewritten every Stop
            head, tail = hub_text[: rm.start()], hub_text[rm.start():]
            return f"{head}## Key decisions\n{new_line}\n\n{tail}", new_line, None
        return hub_text.rstrip() + f"\n\n## Key decisions\n{new_line}\n", new_line, None

    body_start = m.end()
    nxt = _NEXT_HEADING_RE.search(hub_text, body_start)
    body_end = nxt.start() if nxt else len(hub_text)
    has_next = nxt is not None

    kept = [
        ln for ln in hub_text[body_start:body_end].split("\n")
        if not (ln.strip().startswith("- ") and vc._is_placeholder(ln.strip()[2:]))
    ]
    while kept and not kept[0].strip():
        kept.pop(0)
    while kept and not kept[-1].strip():
        kept.pop()

    ids = [int(im.group(2)) for ln in kept if (im := _ID_RE.match(ln.strip()))]
    new_id = max(ids, default=0) + 1

    struck_lines: list[str] = []
    inherited: list[str] = []
    for old_id in supersedes or []:
        for i, ln in enumerate(kept):
            im = _ID_RE.match(ln.strip())
            if not im or int(im.group(2)) != old_id:
                continue
            if im.group(1):
                raise DecisionError(f"D{old_id} is already replaced")
            old = next((r for r in hub_decisions(f"## Key decisions\n{ln.strip()}\n")), None)
            inherited += (old["topics"] if old else [])
            kept[i] = f"- ~~{ln.strip()[2:]}~~ · replaced by D{new_id}"
            struck_lines.append(kept[i])
            break
        else:
            raise DecisionError(f"D{old_id} not found in 'Key decisions'")
    if given is None and inherited:  # keep the area of the decisions it replaces
        given = clean_topics(inherited)
    struck = "\n".join(struck_lines) or None

    new_line = _format_line(new_id, date, text, src, supersedes, from_proposal, given or fallback)
    body = "\n" + "\n".join([new_line] + kept) + "\n" + ("\n" if has_next else "")
    return hub_text[:body_start] + body + hub_text[body_end:], new_line, struck


def _format_line(
    n: int, date: str, text: str, src: Optional[str], replaces,
    from_proposal: Optional[int] = None, topics: Optional[list[str]] = None,
) -> str:
    if isinstance(replaces, int):
        replaces = [replaces]
    line = f"- D{n} · {date} · {text}{_topics_field(topics)}"
    if src:
        line += f" · src: {src}"
    if replaces:
        line += " · replaces " + ", ".join(f"D{r}" for r in replaces)
    if from_proposal is not None:
        line += f" · from P{from_proposal}"
    return line


# --- proposed decisions (pure edits) -----------------------------------------------------


def _edit_proposals(hub_text: str, fn) -> str:
    """Hub text with the lines of '## Proposed decisions' replaced by fn(lines).

    A missing section is created right after 'Key decisions' (else before
    'Recent sessions', which is rewritten every Stop, else at the end).
    """
    m = _P_HEADING_RE.search(hub_text)
    if m is None:
        lines = fn([])
        block = P_HEADING + "\n" + "\n".join(lines) + "\n\n"
        km = _HEADING_RE.search(hub_text)
        anchor = _NEXT_HEADING_RE.search(hub_text, km.end()) if km else _RECENT_RE.search(hub_text)
        if anchor is None:
            return hub_text.rstrip() + "\n\n" + block.rstrip() + "\n"
        return hub_text[: anchor.start()] + block + hub_text[anchor.start():]
    start = m.end()
    nxt = _NEXT_HEADING_RE.search(hub_text, start)
    end = nxt.start() if nxt else len(hub_text)
    kept = [
        ln for ln in hub_text[start:end].split("\n")
        if not (ln.strip().startswith("- ") and vc._is_placeholder(ln.strip()[2:]))
    ]
    while kept and not kept[0].strip():
        kept.pop(0)
    while kept and not kept[-1].strip():
        kept.pop()
    new = fn(kept)
    body = "\n" + "\n".join(new) + "\n" + ("\n" if nxt else "")
    return hub_text[:start] + body + hub_text[end:]


def hub_proposals(hub_text: str) -> list[dict]:
    """Lines under '## Proposed decisions'. Read-only.
    Each row: id, date, text, session, via, asked, state (proposed|confirmed|rejected|expired),
    confirmed_as."""
    m = _P_HEADING_RE.search(hub_text or "")
    if m is None:
        return []
    nxt = _NEXT_HEADING_RE.search(hub_text, m.end())
    rows = []
    for raw in hub_text[m.end(): nxt.start() if nxt else len(hub_text)].split("\n"):
        line = raw.strip()
        closed = _P_CLOSED_RE.match(line)
        hit = closed or _P_OPEN_RE.match(line)
        if hit is None:
            continue
        session, via, asked, topics, parts = None, None, None, [], []
        for part in hit.group(3).split(" · "):
            if _parse_topics(part) is not None:
                topics = _parse_topics(part)
            elif part.startswith("session: "):
                session = part[9:].strip()
            elif part.startswith("via: "):
                via = part[5:].strip()
            elif part.startswith("asked: "):
                asked = part[7:].strip()
            else:
                parts.append(part.strip())
        state = "proposed"
        if closed:
            state = "confirmed" if closed.group(4).startswith("confirmed") else closed.group(4)
        rows.append({
            "id": int(hit.group(1)),
            "date": hit.group(2),
            "text": " · ".join(parts),
            "session": session,
            "via": via,
            "asked": asked,
            "topics": topics,
            "state": state,
            "confirmed_as": int(closed.group(5)) if closed and closed.group(5) else None,
        })
    return rows


VIA = ("agent", "words")  # agent: the agent proposed it (any wording); words: the phrase rules


def apply_proposal(
    hub_text: str, text: str, *, date: str, session: Optional[str] = None,
    via: str = "words", asked: Optional[str] = None, topics: Optional[list[str]] = None,
) -> tuple[str, str]:
    """Pure edit: add an open P line on top of '## Proposed decisions'. Returns (new_text, line)."""
    text = clean_text(text)
    topics = clean_topics(topics)
    if session is not None and not _SESSION_RE.match(session):
        session = None
    via = via if via in VIA else "words"
    added = {}

    def fn(kept):
        ids = [int(im.group(2)) for ln in kept if (im := _P_ID_RE.match(ln.strip()))]
        line = f"- P{max(ids, default=0) + 1} · {date} · {text}{_topics_field(topics)} · via: {via}"
        if session:
            line += f" · session: {session}"
        if asked:
            line += f" · asked: {asked}"
        added["line"] = line
        return [line] + kept

    new = _edit_proposals(hub_text, fn)
    return new, added["line"]


def close_proposal(hub_text: str, pid: int, outcome: str, *, reopen_expired: bool = False) -> tuple[str, str]:
    """Pure edit: strike open P<pid> with ' · <outcome>'. Returns (new_text, struck_line).
    With reopen_expired, an expired P<pid> gets the new outcome in place of 'expired'."""
    if _P_HEADING_RE.search(hub_text) is None:
        raise DecisionError(f"P{pid} not found: the hub has no 'Proposed decisions' section")
    done = {}

    def fn(kept):
        for i, ln in enumerate(kept):
            im = _P_ID_RE.match(ln.strip())
            if not im or int(im.group(2)) != pid:
                continue
            if im.group(1):
                body = ln.strip()
                if reopen_expired and body.endswith(" · expired"):
                    kept[i] = done["line"] = body[: -len("expired")] + outcome
                    return kept
                raise DecisionError(f"P{pid} is already closed")
            kept[i] = done["line"] = f"- ~~{ln.strip()[2:]}~~ · {outcome}"
            return kept
        raise DecisionError(f"P{pid} not found in 'Proposed decisions'")

    new = _edit_proposals(hub_text, fn)
    return new, done["line"]


def confirm_proposal(
    hub_text: str, pid: int, *, date: str, text: Optional[str] = None,
    src: Optional[str] = None, supersedes: Optional[int] = None, topics: Optional[list[str]] = None,
    fallback_topics: Optional[list[str]] = None,
) -> tuple[str, str, Optional[str], str]:
    """Pure edit: P<pid> becomes a D decision in one change. The proposal's topics carry
    over unless `topics` is given (then those replace them).
    Returns (new_text, decision_line, struck_decision_or_None, struck_proposal)."""
    row = next((r for r in hub_proposals(hub_text) if r["id"] == pid), None)
    if row is None:
        raise DecisionError(f"P{pid} not found in 'Proposed decisions'")
    if row["state"] not in ("proposed", "expired"):  # an expired one can still be confirmed
        raise DecisionError(f"P{pid} is already {row['state']}")
    keep = topics if topics is not None else (row["topics"] or None)
    new, d_line, struck = apply_decision(
        hub_text, text or row["text"], date=date, src=src, supersedes=supersedes, from_proposal=pid,
        topics=keep, fallback_topics=fallback_topics,
    )
    did = int(re.match(r"-\s+D(\d+)", d_line).group(1))
    new, p_line = close_proposal(new, pid, f"confirmed as D{did}", reopen_expired=True)
    return new, d_line, struck, p_line


def expire_proposals(hub_text: str, *, today: str, days: int = DEFAULT_EXPIRE_DAYS) -> tuple[str, list[int]]:
    """Pure edit: open proposals older than `days` are struck as expired. Never deleted."""
    cutoff = (datetime.date.fromisoformat(today) - datetime.timedelta(days=days)).isoformat()
    old = [r["id"] for r in hub_proposals(hub_text) if r["state"] == "proposed" and r["date"] < cutoff]
    for pid in old:
        hub_text, _ = close_proposal(hub_text, pid, "expired")
    return hub_text, old


# --- open questions (pure edits) ---------------------------------------------------------
# Under '## Open questions' (the card shows them; answered [x] ones are hidden):
#   - [ ] Q3 · 2026-12-23 · Do refunds go to store credit or the card?
#   - [x] Q2 · 2026-12-20 · Which carrier for EU? · answered 2026-12-22 · D9
# Hand-typed '- [ ] …' lines without a Q id stay as they are; `answer` only takes Q ids.
_Q_HEADING_RE = re.compile(r"^##[ \t]+Open questions[ \t]*$", re.M | re.I)
Q_HEADING = "## Open questions"
_Q_LINE_RE = re.compile(r"^-\s+\[([ xX])\]\s+Q(\d+) · (\d{4}-\d{2}-\d{2}) · (.+)$")
_KEY_HEADING_ANY_RE = re.compile(r"^##[ \t]+(Key decisions|Decisions)[ \t]*$", re.M | re.I)


def parse_qid(raw: str) -> int:
    m = re.fullmatch(r"[Qq](\d+)", (raw or "").strip())
    if not m:
        raise DecisionError(f"'{raw}' is not a question id (expected Q1, Q2, ...)")
    return int(m.group(1))


def _edit_questions(hub_text: str, fn) -> str:
    """Hub text with the lines of '## Open questions' replaced by fn(lines). A missing
    section is created before 'Key decisions' (else before 'Recent sessions', else at the end)."""
    m = _Q_HEADING_RE.search(hub_text)
    if m is None:
        block = Q_HEADING + "\n" + "\n".join(fn([])) + "\n\n"
        anchor = _KEY_HEADING_ANY_RE.search(hub_text) or _RECENT_RE.search(hub_text)
        if anchor is None:
            return hub_text.rstrip() + ("\n\n" if hub_text.strip() else "") + block.rstrip() + "\n"
        return hub_text[: anchor.start()] + block + hub_text[anchor.start():]
    start = m.end()
    nxt = _NEXT_HEADING_RE.search(hub_text, start)
    end = nxt.start() if nxt else len(hub_text)
    kept = [
        ln for ln in hub_text[start:end].split("\n")
        if not (ln.strip().startswith("- ") and vc._is_placeholder(ln.strip()[2:]))
    ]
    while kept and not kept[0].strip():
        kept.pop(0)
    while kept and not kept[-1].strip():
        kept.pop()
    body = "\n" + "\n".join(fn(kept)) + "\n" + ("\n" if nxt else "")
    return hub_text[:start] + body + hub_text[end:]


def hub_questions(hub_text: str) -> list[dict]:
    """Q lines under '## Open questions', in hub order. Read-only.
    Each row: id, date, text, answered, answered_on, decision (D id or None)."""
    m = _Q_HEADING_RE.search(hub_text or "")
    if m is None:
        return []
    nxt = _NEXT_HEADING_RE.search(hub_text, m.end())
    rows = []
    for raw in hub_text[m.end(): nxt.start() if nxt else len(hub_text)].split("\n"):
        qm = _Q_LINE_RE.match(raw.strip())
        if qm is None:
            continue
        parts, answered_on, decision = [], None, None
        for part in qm.group(4).split(" · "):
            am = re.fullmatch(r"answered (\d{4}-\d{2}-\d{2})", part.strip())
            dm = re.fullmatch(r"D(\d+)", part.strip())
            if am:
                answered_on = am.group(1)
            elif dm and answered_on:
                decision = int(dm.group(1))
            else:
                parts.append(part.strip())
        rows.append({"id": int(qm.group(2)), "date": qm.group(3), "text": " · ".join(parts),
                     "answered": qm.group(1) != " ", "answered_on": answered_on, "decision": decision})
    return rows


def apply_question(hub_text: str, text: str, *, date: str) -> tuple[str, str]:
    """Pure edit: add '- [ ] Q<n> · <date> · <text>' at the end of '## Open questions'.
    Returns (new_text, line). An open question with the same text is not added twice."""
    text = clean_text(text)
    for r in hub_questions(hub_text):
        if not r["answered"] and norm(r["text"]) == norm(text):
            raise DecisionError(f"already open as Q{r['id']}")
    ids = [r["id"] for r in hub_questions(hub_text)]
    line = f"- [ ] Q{max(ids, default=0) + 1} · {date} · {text}"
    return _edit_questions(hub_text, lambda kept: kept + [line]), line


def answer_question(
    hub_text: str, qid: int, *, date: str, decision_text: Optional[str] = None,
    src: Optional[str] = None, topics: Optional[list[str]] = None,
    fallback_topics: Optional[list[str]] = None,
) -> tuple[str, list[str]]:
    """Pure edit: Q<qid> becomes '[x] … · answered <date>'; with decision_text the answer
    is also recorded as the next D in the same edit ('· D<n>' on the question line).
    Returns (new_text, changed lines)."""
    row = next((r for r in hub_questions(hub_text) if r["id"] == qid), None)
    if row is None:
        raise DecisionError(f"Q{qid} not found in 'Open questions'")
    if row["answered"]:
        raise DecisionError(f"Q{qid} is already answered")
    lines: list[str] = []
    did = None
    if decision_text:
        hub_text, d_line, _ = apply_decision(hub_text, decision_text, date=date, src=src,
                                             topics=topics, fallback_topics=fallback_topics)
        did = int(re.match(r"-\s+D(\d+)", d_line).group(1))
        lines.append(d_line)
    done = {}

    def fn(kept):
        for i, ln in enumerate(kept):
            qm = _Q_LINE_RE.match(ln.strip())
            if qm and int(qm.group(2)) == qid:
                body = ln.strip()[len("- [ ] "):]
                kept[i] = done["line"] = (f"- [x] {body} · answered {date}" + (f" · D{did}" if did else ""))
                return kept
        raise DecisionError(f"Q{qid} not found in 'Open questions'")

    hub_text = _edit_questions(hub_text, fn)
    return hub_text, [done["line"]] + lines


def norm(text: str) -> str:
    """For duplicate checks: lower case, letters and digits only."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split())


def known_texts(hub_text: str) -> set[str]:
    """Normalised text of every decision and proposal in the hub, live or closed."""
    return {norm(r["text"]) for r in hub_decisions(hub_text) + hub_proposals(hub_text)}


def find_known(hub_text: str, text: str) -> Optional[str]:
    """'D2', 'P3 (rejected)' ... when the hub already holds this text; else None."""
    key = norm(text)
    for r in hub_decisions(hub_text):
        if norm(r["text"]) == key:
            return f"D{r['id']}" + (" (replaced)" if r["struck"] else "")
    for r in hub_proposals(hub_text):
        if norm(r["text"]) == key:
            return f"P{r['id']}" + ("" if r["state"] == "proposed" else f" ({r['state']})")
    return None


def unasked(hub_text: str) -> list[dict]:
    """Open proposals nobody has asked the user about yet."""
    return [r for r in hub_proposals(hub_text) if r["state"] == "proposed" and not r["asked"]]


def mark_asked(hub_text: str, ids: list[int], *, date: str) -> str:
    """Pure edit: add ' · asked: <date>' to the open P lines in ids that lack it."""
    want = set(ids)

    def fn(kept):
        out = []
        for ln in kept:
            m = _P_OPEN_RE.match(ln.strip())
            if m and int(m.group(1)) in want and " · asked: " not in ln:
                ln = ln.rstrip() + f" · asked: {date}"
            out.append(ln)
        return out

    return _edit_proposals(hub_text, fn) if want and _P_HEADING_RE.search(hub_text) else hub_text


# --- decision notes in ~/RavenVault/decisions/ -------------------------------------------


def hub_decisions(hub_text: str) -> list[dict]:
    """Numbered lines under '## Key decisions', in hub order. Read-only.

    Each row: id, date, text, src, replaces, struck, replaced_by. Hand-typed
    bullets that are not in the D<n> · <date> · <text> format are skipped.
    """
    m = _HEADING_RE.search(hub_text or "")
    if m is None:
        return []
    nxt = _NEXT_HEADING_RE.search(hub_text, m.end())
    rows: list[dict] = []
    for raw in hub_text[m.end(): nxt.start() if nxt else len(hub_text)].split("\n"):
        line = raw.strip()
        struck_m = _STRUCK_LINE_RE.match(line)
        live_m = None if struck_m else _LIVE_LINE_RE.match(line)
        hit = struck_m or live_m
        if hit is None:
            continue
        src, replaces, from_p, topics, text_parts = None, None, None, [], []
        replaces_all: list[int] = []
        for part in hit.group(3).split(" · "):
            rep = re.fullmatch(r"replaces (D\d+(?:,\s*D\d+)*)", part.strip())
            frm = re.fullmatch(r"from P(\d+)", part.strip())
            if _parse_topics(part) is not None:
                topics = _parse_topics(part)
            elif part.startswith("src: "):
                src = part[5:].strip()
            elif rep:
                replaces_all = [int(x) for x in re.findall(r"D(\d+)", rep.group(1))]
                replaces = replaces_all[0]
            elif frm:
                from_p = int(frm.group(1))
            else:
                text_parts.append(part.strip())
        rows.append({
            "id": int(hit.group(1)),
            "date": hit.group(2),
            "text": " · ".join(text_parts),
            "src": src,
            "replaces": replaces,          # the first one (older readers use this)
            "replaces_all": replaces_all,  # every decision this line replaces
            "struck": struck_m is not None,
            "replaced_by": int(struck_m.group(4)) if struck_m and struck_m.group(4) else None,
            "from_proposal": from_p,
            "topics": topics,
        })
    return rows


def note_path(project: str, n: int, kind: str = "D") -> pathlib.Path:
    return vc.DECISIONS / f"{project}-{kind}{n}.md"


def render_note(project: str, row: dict) -> str:
    """The note for one hub line. Same input, same bytes, so export can skip unchanged notes."""
    n, text = row["id"], row["text"]
    label = text if len(text) <= LABEL_CHARS else text[:LABEL_CHARS].rstrip() + "…"
    q = lambda s: json.dumps(s, ensure_ascii=False)  # noqa: E731 — quoted so ': ' in text stays valid YAML
    meta = [
        "type: decision",
        f"name: {q(f'D{n} · {label}')}",
        f"title: {q(text)}",
        f"project: {project}",
        f"id: D{n}",
        f"date: {row['date']}",
        f"status: {'replaced' if row['struck'] else 'live'}",
    ]
    if row["src"]:
        meta.append(f"src: {row['src']}")
    olds = row.get("replaces_all") or ([row["replaces"]] if row["replaces"] is not None else [])
    if olds:
        meta.append("replaces: " + ", ".join(f"D{r}" for r in olds))
    if row["replaced_by"] is not None:
        meta.append(f"replaced_by: D{row['replaced_by']}")
    if row.get("from_proposal") is not None:
        meta.append(f"confirmed_from: P{row['from_proposal']}")
    if row.get("topics"):
        meta.append(f"topics: [{', '.join(row['topics'])}]")
    meta += [f"source: {NOTE_SOURCE}", "tags: [decision, raven]"]
    body = [f"# D{n} · {text}", "", f"[[projects/{project}]]"]
    # One link per topic: the vault graph draws decision → concept from it. The concept
    # note may not exist yet (knowledge-extract makes it once 2 files of the topic were written).
    body += [f"Topic: [[concepts/{project}-{t}]]" for t in row.get("topics") or []]
    for r in olds:  # one link, so one graph edge, per replaced decision
        body.append(f"Replaces [[decisions/{project}-D{r}]]")
    if row["replaced_by"] is not None:
        body.append(f"Replaced by D{row['replaced_by']}")
    if row.get("from_proposal") is not None:
        body.append(f"Confirmed from proposal P{row['from_proposal']}")
    body += [
        "",
        f"Generated by decision.py from the 'Key decisions' line in projects/{project}.md.",
        "Edit the hub line, not this note: `decision.py export` rewrites it.",
    ]
    return "---\n" + "\n".join(meta) + "\n---\n" + "\n".join(body) + "\n"


def render_proposal_note(project: str, row: dict) -> str:
    """The note for one '## Proposed decisions' line. Graph and Obsidian see it; it is not settled."""
    n, text, state = row["id"], row["text"], row["state"]
    label = text if len(text) <= LABEL_CHARS else text[:LABEL_CHARS].rstrip() + "…"
    q = lambda s: json.dumps(s, ensure_ascii=False)  # noqa: E731
    meta = [
        "type: decision",
        f"name: {q(f'P{n} ({state}) · {label}')}",
        f"title: {q(text)}",
        f"project: {project}",
        f"id: P{n}",
        f"date: {row['date']}",
        f"status: {state}",
    ]
    if row["confirmed_as"] is not None:
        meta.append(f"confirmed_as: D{row['confirmed_as']}")
    if row.get("via"):
        meta.append(f"via: {row['via']}")
    if row["session"]:
        meta.append(f"session: {row['session']}")
    if row.get("asked"):
        meta.append(f"asked: {row['asked']}")
    meta += [f"source: {NOTE_SOURCE}", "tags: [decision, proposal, raven]"]
    body = [f"# P{n} ({state}) · {text}", "", f"[[projects/{project}]]"]
    if row["confirmed_as"] is not None:
        body.append(f"Confirmed as [[decisions/{project}-D{row['confirmed_as']}]]")
    body += [
        "",
        ("Proposed by the agent from what the user said." if row.get("via") == "agent"
         else "Spotted automatically in what the user wrote.")
        + " Not a decision until the user confirms it:",
        f"`decision.py confirm P{n}` or `decision.py reject P{n}`.",
        f"Generated by decision.py from the 'Proposed decisions' line in projects/{project}.md.",
    ]
    return "---\n" + "\n".join(meta) + "\n---\n" + "\n".join(body) + "\n"


def sync_notes(project: str, hub_text: str, *, dry_run: bool = False) -> dict:
    """Write one note per numbered hub line; skip notes that are already identical.

    Returns {"written": [paths], "unchanged": int, "orphans": [paths]}. Orphans are
    notes for this project whose hub line is gone: reported, never deleted.
    Raises OSError / UnicodeError on a failed write (notes written before it stay)
    and DecisionError when secret masking is unavailable (then nothing is written).
    """
    rows = hub_decisions(hub_text)
    proposals = hub_proposals(hub_text)
    planned: list[tuple[pathlib.Path, str]] = []
    for kind, items, render in (("D", rows, render_note), ("P", proposals, render_proposal_note)):
        for row in items:
            safe = vc.redact_for_write(row["text"], f"decision note {kind}{row['id']}")
            if safe is None:
                raise DecisionError("secret redaction unavailable; no decision notes written")
            planned.append((note_path(project, row["id"], kind), render(project, {**row, "text": safe})))

    result = {"written": [], "unchanged": 0, "orphans": []}
    for path, content in planned:
        try:
            # Notes are UTF-8 (what Obsidian reads); one in another encoding is rewritten.
            # Line ends are compared loosely: text mode writes \r\n on Windows.
            if path.read_bytes().decode("utf-8").replace("\r\n", "\n") == content:
                result["unchanged"] += 1
                continue
        except (OSError, UnicodeDecodeError):
            pass  # missing, unreadable or not UTF-8: (re)write it
        if not dry_run:
            path.parent.mkdir(parents=True, exist_ok=True)
            vc._atomic_write_text(path, content)  # UTF-8, temp file + rename
        result["written"].append(path)

    ids = {("D", row["id"]) for row in rows} | {("P", row["id"]) for row in proposals}
    own = re.compile(rf"{re.escape(project)}-([DP])(\d+)")  # 'app' must not claim 'app-branch-D1'
    if vc.DECISIONS.is_dir():
        for p in sorted(vc.DECISIONS.glob(f"{project}-*.md")):
            m = own.fullmatch(p.stem)
            if m and (m.group(1), int(m.group(2))) not in ids:
                result["orphans"].append(p)
    return result


def _report_sync(result: dict, out, *, dry_run: bool, indent: str = "  ") -> None:
    verb = "would write" if dry_run else "wrote"
    print(f"{indent}decision notes: {verb} {len(result['written'])}, unchanged {result['unchanged']}", file=out)
    for p in result["written"]:
        print(f"{indent}  {p}", file=out)
    if result["orphans"]:
        print(
            f"{indent}{len(result['orphans'])} note(s) have no line in the hub (left as is):",
            file=out,
        )
        for p in result["orphans"]:
            print(f"{indent}  {p}", file=out)


def _read_hub(hub: pathlib.Path) -> str:
    """Hub text for export (read only). UTF-8, else Windows-1252, never the locale
    encoding: in UTF-8 mode that would turn every '·' of a 1252 hub into '?'."""
    try:
        return vc.read_text_exact(hub)[0]
    except UnicodeDecodeError:
        return hub.read_bytes().decode("cp1252", errors="replace").replace("\r\n", "\n")


def with_topics(line: str, topics: list[str]) -> str:
    """The D or P hub line with ' · topics: …' right after its text (live or struck)."""
    m = re.match(r"^(-\s+(?:~~)?[DP]\d+ · \d{4}-\d{2}-\d{2} · )", line)
    if m is None or not topics:
        return line
    rest = line[m.end():]
    cut = len(rest)
    for mark in (" · ", "~~"):
        i = rest.find(mark)
        if i != -1:
            cut = min(cut, i)
    return line[:m.end()] + rest[:cut] + _topics_field(topics) + rest[cut:]


def infer_topics(hub_text: str, root: Optional[pathlib.Path], project: str) -> tuple[str, list[tuple[str, str]]]:
    """Pure apart from git: topics from each line's src: commit, for lines with a src:
    and no topics. Returns (new_hub_text, [(old_line, new_line), ...])."""
    m = _HEADING_RE.search(hub_text or "")
    if m is None:
        return hub_text, []
    nxt = _NEXT_HEADING_RE.search(hub_text, m.end())
    end = nxt.start() if nxt else len(hub_text)
    lines = hub_text[m.end():end].split("\n")
    changes = []
    for i, raw in enumerate(lines):
        row = next(iter(hub_decisions(f"## Key decisions\n{raw.strip()}\n")), None)
        if row is None or row["topics"] or not row["src"]:
            continue
        found = topics_for_commit(row["src"], root, project)
        if not found:
            continue
        lead = raw[: len(raw) - len(raw.lstrip())]
        new = lead + with_topics(raw.strip(), found)
        changes.append((raw.strip(), new.strip()))
        lines[i] = new
    return hub_text[: m.end()] + "\n".join(lines) + hub_text[end:], changes


def _infer(args, root: pathlib.Path, out, err) -> int:
    """export --infer-topics: backfill topics from src: commits, then the notes."""
    if args.all_projects:
        print("decision: --infer-topics works on one project (its commits are in this repo)", file=err)
        return 2
    project = args.project or vc.manifest_project_name(root)
    hub = vc.PROJECTS / f"{project}.md"
    if not hub.is_file():
        print(f"decision: no hub at {hub}; nothing exported", file=err)
        return 2

    def plan():
        text, encoding, newline = vc.read_text_exact(hub)
        new, changes = infer_topics(text, root, project)
        return new, changes, encoding, newline

    def report(changes, verb):
        print(f"decision{verb}: {len(changes)} line(s) get topics", file=out)
        for old, line in changes:
            print(f"  - {old}\n  + {line}", file=out)

    try:
        if args.dry_run:
            _, changes, _, _ = plan()
            report(changes, " (dry run, nothing written)")
            return 0
        with vc.hub_lock(hub):
            new, changes, encoding, newline = plan()
            report(changes, "")
            if not changes:
                return 0
            return commit_hub(project, hub, new, encoding, newline, [], out=out, err=err,
                              verb="topics added in")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"decision: cannot read the hub ({exc}); nothing written", file=err)
        return 1
    except vc.HubLocked as exc:
        print(f"decision: {exc}; nothing written, try again", file=err)
        return 1


def _export(args, root: pathlib.Path, out, err) -> int:
    if getattr(args, "infer_topics", False):
        return _infer(args, root, out, err)
    if args.all_projects:
        if args.project:
            print("decision: use --project or --all-projects, not both", file=err)
            return 2
        hubs = sorted(p for p in vc.PROJECTS.glob("*.md") if p.is_file()) if vc.PROJECTS.is_dir() else []
    else:
        project = args.project or vc.manifest_project_name(root)
        hub = vc.PROJECTS / f"{project}.md"
        if not hub.is_file():
            print(f"decision: no hub at {hub}; nothing exported", file=err)
            return 2
        hubs = [hub]
    failed = False
    for hub in hubs:
        try:
            hub_text = _read_hub(hub)
        except OSError as exc:
            print(f"decision: {hub.stem}: cannot read the hub ({exc})", file=err)
            failed = True
            continue
        try:
            result = sync_notes(hub.stem, hub_text, dry_run=args.dry_run)
        except DecisionError as exc:
            print(f"decision: {exc}", file=err)
            return 1
        except (OSError, UnicodeError) as exc:
            print(f"decision: {hub.stem}: note write failed ({exc})", file=err)
            failed = True
            continue
        if result["written"] or result["unchanged"] or result["orphans"]:
            print(f"{hub.stem}:", file=out)
            _report_sync(result, out, dry_run=args.dry_run)
    return 1 if failed else 0


_SHOW_HEADING_RE = re.compile(r"^##[ \t]+(Key decisions|Decisions)[ \t]*$", re.M | re.I)


def section_lines(hub_text: str) -> list[str]:
    """Every bullet under '## Key decisions' (else '## Decisions'), as written."""
    found = {m.group(1).lower(): m for m in _SHOW_HEADING_RE.finditer(hub_text or "")}
    m = found.get("key decisions") or found.get("decisions")
    if m is None:
        return []
    nxt = _NEXT_HEADING_RE.search(hub_text, m.end())
    body = hub_text[m.end(): nxt.start() if nxt else len(hub_text)]
    return [ln.strip() for ln in body.split("\n") if ln.strip().startswith("- ")]


def _show(args, root: pathlib.Path, out, err) -> int:
    """Read-only: print full decision lines from the hub, masked."""
    if bool(args.all) == bool(args.ids):
        print("decision: show needs D<n> ids or --all (not both)", file=err)
        return 2
    try:
        wanted = [parse_id(x) for x in args.ids]
    except DecisionError as exc:
        print(f"decision: {exc}", file=err)
        return 2
    project = args.project or vc.manifest_project_name(root)
    hub = vc.PROJECTS / f"{project}.md"
    if not hub.is_file():
        print(f"decision: no hub at {hub}", file=err)
        return 2
    try:
        lines = section_lines(_read_hub(hub))
    except OSError as exc:
        print(f"decision: cannot read the hub ({exc})", file=err)
        return 1
    if args.all:
        picked = lines
    else:
        by_id: dict[int, str] = {}
        for ln in lines:
            m = _ID_RE.match(ln)
            if m:
                by_id.setdefault(int(m.group(2)), ln)
        picked = [by_id[i] for i in wanted if i in by_id]
        missing = [f"D{i}" for i in wanted if i not in by_id]
    masked = vc.redact_text_checked("\n".join(picked))
    if masked is None:
        print("decision: secret redaction unavailable; nothing printed", file=err)
        return 1
    text = masked[0]
    if text:
        print(text, file=out)
    elif args.all:
        print("(no decisions in the hub)", file=out)
    if not args.all and missing:
        print(f"decision: unknown id(s) in {hub.name}: {', '.join(missing)}", file=err)
        return 2
    return 0


def commit_hub(
    project: str, hub: pathlib.Path, new_text: str, encoding: str, newline: str,
    lines: list[str], *, out, err, verb: str = "decision recorded in",
) -> int:
    """Back up the hub, write new_text in its own encoding and line ends, then the notes.
    0 when the hub was written (a note failure only warns), 1 when nothing was written."""
    snap = vc.snapshot_hub(hub, project)
    if snap is None:
        print(
            f"decision: could not back up the hub into {vc.hub_history_dir()}; nothing written",
            file=err,
        )
        return 1
    try:
        vc.write_text_exact(hub, new_text, encoding, newline)
    except (OSError, UnicodeError) as exc:
        print(f"decision: write failed ({exc}); hub unchanged. Backup: {snap}", file=err)
        return 1
    print(f"{verb} {hub}:", file=out)
    for line in lines:
        print(f"  {line}", file=out)
    print(f"  backup: {snap}", file=out)
    # The hub is written; the notes follow it. A note failure does not undo the hub.
    try:
        _report_sync(sync_notes(project, new_text), out, dry_run=False)
    except (DecisionError, OSError, UnicodeError) as exc:
        print(
            f"decision: hub updated, but decision notes were not ({exc}). "
            f"Run: decision.py export --project {project}",
            file=err,
        )
    print("  The memory card refreshes at the next Stop.", file=out)
    return 0


def run(
    argv: list[str],
    *,
    root: Optional[pathlib.Path] = None,
    today: Optional[str] = None,
    out=None,
    err=None,
) -> int:
    out = out or sys.stdout
    err = err or sys.stderr
    ap = argparse.ArgumentParser(prog="decision.py", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, dry_help="show the change, write nothing"):
        p.add_argument("--project", help="hub name (default: from .raven/manifest.json or git)")
        p.add_argument("--dry-run", action="store_true", help=dry_help)

    def topic_opts(p):
        p.add_argument("--topic", action="append", default=[], metavar="T",
                       help="topic this decision is about (repeat, or a comma list; at most 3)")
        p.add_argument("--files", nargs="+", default=[], metavar="PATH",
                       help="files this decision is about; their topics are added")

    for name in ("add", "supersede"):
        p = sub.add_parser(name)
        if name == "supersede":
            p.add_argument("old_id", help="id(s) to replace, e.g. D1 or D1,D2")
        p.add_argument("text", help="the decision, one line, max 300 characters")
        p.add_argument("--src", help="commit or ref this decision came from (optional)")
        topic_opts(p)
        common(p, "show the line, write nothing")
    p = sub.add_parser("propose", help="add an unconfirmed decision for the user to confirm or reject")
    p.add_argument("text", help="the decision as one plain sentence")
    p.add_argument("--via", choices=VIA, default="agent",
                   help="agent: you heard it in any wording (default); words: the phrase rules")
    p.add_argument("--asked", action="store_true",
                   help="you are asking the user in this reply, so the end-of-turn step does not ask again")
    p.add_argument("--session", help="session id it was seen in (optional)")
    topic_opts(p)
    common(p)
    p = sub.add_parser("confirm", help="turn proposal P<n> into a decision")
    p.add_argument("pid", help="proposal id, e.g. P1")
    p.add_argument("--text", help="record it in these words instead")
    p.add_argument("--supersedes", help="decision(s) this one replaces, e.g. D3 or D3,D5")
    p.add_argument("--src", help="commit or ref (optional)")
    topic_opts(p)
    common(p)
    p = sub.add_parser("question", help="add an open question (the card shows it until it is answered)")
    p.add_argument("text", help="the question, one line")
    common(p)
    p = sub.add_parser("answer", help="mark Q<n> answered; --decision also records the answer as a decision")
    p.add_argument("qid", help="question id, e.g. Q2")
    p.add_argument("--decision", help="record this as the decision that answers it (same hub write)")
    p.add_argument("--src", help="commit or ref (optional, with --decision)")
    topic_opts(p)
    common(p)
    p = sub.add_parser("reject", help="close proposal P<n>; it is kept, struck through, never proposed again")
    p.add_argument("pid")
    common(p)
    p = sub.add_parser("expire", help="close open proposals older than --days")
    p.add_argument("--days", type=int, default=DEFAULT_EXPIRE_DAYS)
    common(p)
    p = sub.add_parser("export", help="write decisions/<project>-D<n>.md / -P<n>.md notes from the hub lines")
    p.add_argument("--project", help="hub name (default: from .raven/manifest.json or git)")
    p.add_argument("--all-projects", action="store_true", help="every hub in projects/")
    p.add_argument("--dry-run", action="store_true", help="list the notes that would change, write nothing")
    p.add_argument("--infer-topics", action="store_true",
                   help="add topics from the src: commit to lines that have none (one project; "
                        "never overwrites topics; prints each line it changes)")
    p = sub.add_parser("show", help="print full decision lines from the hub (read-only, masked)")
    p.add_argument("ids", nargs="*", help="decision ids, e.g. D3 D7")
    p.add_argument("--all", action="store_true", help="every line in the decisions section")
    p.add_argument("--project", help="hub name (default: from .raven/manifest.json or git)")
    args = ap.parse_args(argv)

    root = pathlib.Path(root).resolve() if root else vc.project_root()
    if args.cmd == "export":
        return _export(args, root, out, err)
    if args.cmd == "show":
        return _show(args, root, out, err)
    project = args.project or vc.manifest_project_name(root)
    date = today or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    hub = vc.PROJECTS / f"{project}.md"

    # Mask secrets before any text goes anywhere (stderr line if anything was masked).
    for field in ("text", "decision"):
        raw = getattr(args, field, None)
        if raw:
            safe_text = vc.redact_for_write(raw, "decision text")
            if safe_text is None:
                print("decision: secret redaction unavailable; nothing written", file=err)
                return 1
            setattr(args, field, safe_text)

    # Topics from --topic / --files (explicit), else from the --src commit's files.
    args.topics = None
    if getattr(args, "topic", None) or getattr(args, "files", None):
        args.topics = clean_topics(list(args.topic) + topics_for_files(args.files, root, project))
    args.src_topics = topics_for_commit(getattr(args, "src", None), root, project) \
        if args.topics is None and getattr(args, "src", None) else []

    if args.dry_run:
        return _apply(args, project, hub, date, out, err)
    try:
        with vc.hub_lock(hub):  # other Stop hooks rewrite this hub in parallel
            return _apply(args, project, hub, date, out, err)
    except vc.HubLocked as exc:
        print(f"decision: {exc}; nothing written, try again", file=err)
        return 1


def _apply(args, project: str, hub: pathlib.Path, date: str, out, err) -> int:
    """Read the hub, make the one edit the command asks for, write it (or show it)."""
    try:
        encoding, newline = "utf-8", "\n"
        if hub.exists() or (not args.dry_run and args.cmd in ("add", "supersede", "propose", "question")):
            hub = vc.ensure_project_hub(project)
            # Kept as found: a Windows-1252 hub stays Windows-1252, CRLF stays CRLF.
            hub_text, encoding, newline = vc.read_text_exact(hub)
        elif args.cmd in ("add", "supersede", "propose", "question"):
            hub_text = ""
        else:
            raise DecisionError(f"no hub at {hub}")
        lines: list[str] = []
        if args.cmd in ("add", "supersede"):
            supersedes = parse_ids(args.old_id) if args.cmd == "supersede" else None
            new_text, new_line, struck = apply_decision(
                hub_text, args.text, date=date, src=args.src, supersedes=supersedes,
                topics=args.topics, fallback_topics=args.src_topics,
            )
            lines = [new_line] + (struck.split("\n") if struck else [])
        elif args.cmd == "propose":
            known = find_known(hub_text, args.text)
            if known:  # one proposal per decision; a rejected one is never proposed again
                state = "already decided as" if known.startswith("D") else "already proposed as"
                print(f"decision: {state} {known}; nothing written", file=out)
                return 0
            new_text, new_line = apply_proposal(
                hub_text, args.text, date=date, session=args.session,
                via=args.via, asked=date if args.asked else None, topics=args.topics,
            )
            lines = [new_line]
        elif args.cmd == "confirm":
            supersedes = parse_ids(args.supersedes) if args.supersedes else None
            new_text, d_line, struck, p_line = confirm_proposal(
                hub_text, parse_pid(args.pid), date=date, text=args.text, src=args.src, supersedes=supersedes,
                topics=args.topics, fallback_topics=args.src_topics,
            )
            lines = [d_line] + (struck.split("\n") if struck else []) + [p_line]
        elif args.cmd == "question":
            try:
                new_text, line = apply_question(hub_text, args.text, date=date)
            except DecisionError as exc:
                if str(exc).startswith("already open"):
                    print(f"decision: {exc}; nothing written", file=out)
                    return 0
                raise
            lines = [line]
        elif args.cmd == "answer":
            new_text, lines = answer_question(
                hub_text, parse_qid(args.qid), date=date, decision_text=args.decision, src=args.src,
                topics=args.topics, fallback_topics=args.src_topics,
            )
        elif args.cmd == "reject":
            new_text, p_line = close_proposal(hub_text, parse_pid(args.pid), "rejected")
            lines = [p_line]
        else:  # expire
            new_text, ids = expire_proposals(hub_text, today=date, days=args.days)
            if not ids:
                print(f"decision: no open proposals older than {args.days} days", file=out)
                return 0
            lines = [f"P{i} expired" for i in ids]
    except DecisionError as exc:
        print(f"decision: {exc}", file=err)
        return 2
    except (OSError, UnicodeDecodeError) as exc:
        print(f"decision: cannot read the hub ({exc}); nothing written", file=err)
        return 1

    if args.dry_run:
        print(f"decision (dry run, nothing written) for {hub}:", file=out)
        for line in lines:
            print(f"  {line}", file=out)
        try:
            _report_sync(sync_notes(project, new_text, dry_run=True), out, dry_run=True)
        except DecisionError as exc:
            print(f"  decision notes: {exc}", file=out)
        return 0

    verb = {"propose": "proposal recorded in", "reject": "proposal rejected in",
            "question": "question recorded in", "answer": "question answered in",
            "expire": "proposals expired in"}.get(args.cmd, "decision recorded in")
    return commit_hub(project, hub, new_text, encoding, newline, lines, out=out, err=err, verb=verb)


def main(argv: Optional[list[str]] = None) -> int:
    return run(list(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    raise SystemExit(main())
