#!/usr/bin/env python3
"""decision.py — record or replace one-line decisions in the project hub.

Rule-based: no model call, no network. Run it only when the user asks.

  decision.py add "chose X because Y" [--src COMMIT] [--project P] [--dry-run]
  decision.py supersede D1 "chose Z because W" [--src COMMIT] [--project P] [--dry-run]

Each decision is one line under "## Key decisions" in
~/RavenVault/projects/<project>.md, newest first:

  - D3 · 2026-12-14 · chose X because Y · src: <commit> · replaces D1

A replaced decision is struck through and kept, never deleted:

  - ~~D1 · 2026-12-10 · chose A because B~~ · replaced by D3

The memory card hides struck lines. The card refreshes at the next Stop.

Exit codes: 0 ok, 1 write failed (nothing changed), 2 bad input.
"""
from __future__ import annotations

import argparse
import datetime
import os
import pathlib
import re
import sys
from typing import Optional

_HERE = pathlib.Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import vault_common as vc  # noqa: E402

MAX_TEXT = 300
_HEADING_RE = re.compile(r"^##[ \t]+Key decisions[ \t]*$", re.M | re.I)
_NEXT_HEADING_RE = re.compile(r"^##\s+", re.M)
_RECENT_RE = re.compile(r"^## Recent sessions", re.M)
_ID_RE = re.compile(r"^-\s+(~~)?D(\d+) · ")
_SRC_RE = re.compile(r"^[0-9A-Za-z._/-]{1,64}$")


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


_STRUCK_RE = re.compile(r"^~~(.*)~~(?: · replaced by D(\d+))?\s*$")


def parse_decisions(hub_text: str) -> list[dict]:
    """Read the lines under '## Key decisions'. Read-only; skips lines it cannot parse.

    Each row: id, date, text, src, replaces, struck, replaced_by. Order follows the hub
    (newest first).
    """
    m = _HEADING_RE.search(hub_text or "")
    if m is None:
        return []
    nxt = _NEXT_HEADING_RE.search(hub_text, m.end())
    body = hub_text[m.end(): nxt.start() if nxt else len(hub_text)]
    rows: list[dict] = []
    for raw in body.split("\n"):
        line = raw.strip()
        if not line.startswith("- "):
            continue
        rest = line[2:].strip()
        struck, replaced_by = False, None
        sm = _STRUCK_RE.match(rest)
        if sm:
            struck, rest = True, sm.group(1)
            replaced_by = int(sm.group(2)) if sm.group(2) else None
        parts = [p.strip() for p in rest.split(" · ")]
        idm = re.fullmatch(r"D(\d+)", parts[0]) if parts else None
        if not idm or len(parts) < 3:
            continue
        src, replaces, text_parts = None, None, []
        for p in parts[2:]:
            rm = re.fullmatch(r"replaces D(\d+)", p)
            if p.startswith("src: "):
                src = p[5:].strip()
            elif rm:
                replaces = int(rm.group(1))
            else:
                text_parts.append(p)
        rows.append({
            "id": int(idm.group(1)),
            "date": parts[1],
            "text": " · ".join(text_parts),
            "src": src,
            "replaces": replaces,
            "struck": struck,
            "replaced_by": replaced_by,
        })
    return rows


def apply_decision(
    hub_text: str,
    text: str,
    *,
    date: str,
    src: Optional[str] = None,
    supersedes: Optional[int] = None,
) -> tuple[str, str, Optional[str]]:
    """Pure edit. Returns (new_hub_text, new_line, struck_line_or_None)."""
    text = clean_text(text)
    if src is not None and not _SRC_RE.match(src):
        raise DecisionError(f"--src '{src}' must be a commit or ref (letters, digits, . _ / -)")

    m = _HEADING_RE.search(hub_text)
    if m is None:
        if supersedes is not None:
            raise DecisionError(f"D{supersedes} not found: the hub has no 'Key decisions' section")
        new_line = _format_line(1, date, text, src, None)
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

    struck: Optional[str] = None
    if supersedes is not None:
        for i, ln in enumerate(kept):
            im = _ID_RE.match(ln.strip())
            if not im or int(im.group(2)) != supersedes:
                continue
            if im.group(1):
                raise DecisionError(f"D{supersedes} is already replaced")
            struck = f"- ~~{ln.strip()[2:]}~~ · replaced by D{new_id}"
            kept[i] = struck
            break
        else:
            raise DecisionError(f"D{supersedes} not found in 'Key decisions'")

    new_line = _format_line(new_id, date, text, src, supersedes)
    body = "\n" + "\n".join([new_line] + kept) + "\n" + ("\n" if has_next else "")
    return hub_text[:body_start] + body + hub_text[body_end:], new_line, struck


def _format_line(n: int, date: str, text: str, src: Optional[str], replaces: Optional[int]) -> str:
    line = f"- D{n} · {date} · {text}"
    if src:
        line += f" · src: {src}"
    if replaces is not None:
        line += f" · replaces D{replaces}"
    return line


def _write_atomic(hub: pathlib.Path, text: str) -> None:
    """Encode and write to a temp file first, so a failure never truncates the hub."""
    tmp = hub.with_name(hub.name + ".tmp")
    try:
        tmp.write_text(text)  # same default encoding the other hub writers use
        os.replace(tmp, hub)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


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
    for name in ("add", "supersede"):
        p = sub.add_parser(name)
        if name == "supersede":
            p.add_argument("old_id", help="id to replace, e.g. D1")
        p.add_argument("text", help="the decision, one line, max 300 characters")
        p.add_argument("--src", help="commit or ref this decision came from (optional)")
        p.add_argument("--project", help="hub name (default: from .raven/manifest.json or git)")
        p.add_argument("--dry-run", action="store_true", help="show the line, write nothing")
    args = ap.parse_args(argv)

    root = pathlib.Path(root or os.environ.get("CLAUDE_PROJECT_DIR") or ".").resolve()
    project = args.project or vc.manifest_project_name(root)
    date = today or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    hub = vc.PROJECTS / f"{project}.md"

    # Mask secrets before the text goes anywhere (stderr line if anything was masked).
    safe_text = vc.redact_for_write(args.text, "decision text")
    if safe_text is None:
        print("decision: secret redaction unavailable; nothing written", file=err)
        return 1
    args.text = safe_text

    try:
        supersedes = parse_id(args.old_id) if args.cmd == "supersede" else None
        if hub.exists() or not args.dry_run:
            hub = vc.ensure_project_hub(project)
            hub_text = hub.read_text()
        else:
            hub_text = ""
        new_text, new_line, struck = apply_decision(
            hub_text, args.text, date=date, src=args.src, supersedes=supersedes
        )
    except DecisionError as exc:
        print(f"decision: {exc}", file=err)
        return 2
    except OSError as exc:
        print(f"decision: cannot read the hub ({exc}); nothing written", file=err)
        return 1

    if args.dry_run:
        print(f"decision (dry run, nothing written) for {hub}:", file=out)
        print(f"  {new_line}", file=out)
        if struck:
            print(f"  {struck}", file=out)
        return 0

    snap = vc.snapshot_hub(hub, project)
    if snap is None:
        print(
            f"decision: could not back up the hub into {vc.hub_history_dir()}; nothing written",
            file=err,
        )
        return 1
    try:
        _write_atomic(hub, new_text)
    except (OSError, UnicodeError) as exc:
        print(f"decision: write failed ({exc}); hub unchanged. Backup: {snap}", file=err)
        return 1

    print(f"decision recorded in {hub}:", file=out)
    print(f"  {new_line}", file=out)
    if struck:
        print(f"  {struck}", file=out)
    print(f"  backup: {snap}", file=out)
    print("  The memory card refreshes at the next Stop.", file=out)
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    return run(list(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    raise SystemExit(main())
