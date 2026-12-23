#!/usr/bin/env python3
"""decision_capture.py — spot decisions in what the user wrote and propose them.

Called at the end of each turn by memory-card-hook.py (--event exit), before the
memory card is rebuilt. Rule-based: no model call, no network.

  1. Reads the transcript the Stop hook names, and only the user's own prompts
     that have not been read before (a per-session count in
     .raven/memory/capture-state.json). Tool results, injected <system-reminder>
     and command blocks, pasted content, quotes and code are not the user's words
     and are skipped.
  2. Splits them into sentences and keeps clear decision wording ("we decided to",
     "let's go with", "use X instead of Y", "decision: ..."). Questions and
     undecided wording ("haven't decided", "should we", "if we decide") are not.
  3. Skips anything the hub already holds as a decision or proposal (any state,
     so a rejected one is never proposed again).
  4. Mode, from .raven/decisions.json {"auto": ..., "expire_days": 14}:
       propose (default): add P lines under "## Proposed decisions" (+ notes).
                          Nothing becomes a decision until the user confirms it.
       record:            write D lines straight into "## Key decisions" (opt-in).
       off:               do nothing.
     Open proposals older than expire_days are struck as expired.
One hub write per turn, backed up first, in the hub's own encoding.
"""
from __future__ import annotations

import datetime
import json
import pathlib
import re
import sys
from typing import Optional

_HERE = pathlib.Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import decision as dec  # noqa: E402
import vault_common as vc  # noqa: E402

MODES = ("propose", "record", "off")
MAX_PER_TURN = 3          # proposals from one turn, at most
MIN_CHARS, MAX_CHARS = 12, dec.MAX_TEXT
STATE_KEEP = 50           # sessions remembered in capture-state.json

# --- the user's own words ------------------------------------------------------------------

# Blocks that are in a user message but were not typed by the user.
_INJECTED_RE = re.compile(
    r"<(system-reminder|command-name|command-message|command-args|local-command-stdout|"
    r"local-command-stderr|user-prompt-submit-hook|bash-input|bash-stdout|bash-stderr|"
    r"pasted_content[^>]*)>.*?</\1\s*>|<pasted_content[^>]*>.*?</pasted_content[^>]*>",
    re.S | re.I,
)
_TAG_ONLY_RE = re.compile(r"<[^>\n]{1,80}>")
_FENCE_RE = re.compile(r"```.*?(```|$)", re.S)


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"
        )
    return ""


# A decision command the agent ran (decision.py, or a shell helper around it in the same session).
_DECISION_CMD_RE = re.compile(r"\b(propose|confirm|supersede|reject|add)\b")
_DECISION_HINT_RE = re.compile(r"decision\.py|--asked|\bP\d+\b")


def _ran_decision_command(block: dict) -> bool:
    if block.get("type") != "tool_use":
        return False
    cmd = (block.get("input") or {}).get("command")
    return (isinstance(cmd, str) and bool(_DECISION_CMD_RE.search(cmd))
            and bool(_DECISION_HINT_RE.search(cmd)))


def prompt_turns(transcript: pathlib.Path) -> list[tuple[str, bool]]:
    """(prompt, handled) for the user's prompts in order. handled: after that prompt and
    before the next one, the agent ran a decision command (it proposed, recorded or
    dropped something), so the phrase rules leave that prompt alone. Its own wording
    of the decision would otherwise get a near-duplicate proposal from the user's words.
    Tool results and meta entries are not prompts."""
    out: list[list] = []
    try:
        handle = transcript.open(encoding="utf-8", errors="replace")
    except OSError:
        return []
    with handle:
        for line in handle:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            msg = e.get("message")
            if not isinstance(msg, dict):
                continue
            if msg.get("role") == "assistant":
                blocks = msg.get("content") if isinstance(msg.get("content"), list) else []
                if out and any(isinstance(b, dict) and _ran_decision_command(b) for b in blocks):
                    out[-1][1] = True
                continue
            if e.get("type") != "user" or e.get("isMeta") or msg.get("role") != "user":
                continue
            content = msg.get("content")
            if isinstance(content, list) and any(
                isinstance(b, dict) and b.get("type") == "tool_result" for b in content
            ):
                continue
            text = _text_of(content)
            if text.strip():
                out.append([text, False])
    return [(text, handled) for text, handled in out]


def user_prompts(transcript: pathlib.Path) -> list[str]:
    """The user's prompts in order."""
    return [text for text, _ in prompt_turns(transcript)]


def own_words(prompt: str) -> str:
    """Drop injected blocks, pasted content, code and quoted lines."""
    text = _INJECTED_RE.sub(" ", prompt)
    text = _FENCE_RE.sub(" ", text)
    text = _TAG_ONLY_RE.sub(" ", text)
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith(">"))


# --- decision wording ----------------------------------------------------------------------

_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_DECIDE = [
    r"\b(?:we|i)(?:'ve| have)? decided\b",
    r"\b(?:we|i)(?:'ve| have)? agreed (?:to|on|that)\b",
    r"\b(?:we|i)(?:'ve| have)? settled on\b",
    r"\blet'?s go with\b",
    r"\b(?:we|i)(?:'ll| will| are going to|'re going to) go with\b",
    r"\bgo(?:ing)? with \S+(?: \S+){0,3} (?:instead of|over|rather than)\b",
    r"\b(?:use|switch to|move to|stick with) \S+(?: \S+){0,3} (?:instead of|rather than)\b",
    r"\b(?:we|i)(?:'re| are) (?:switching|moving) (?:to|from)\b",
    r"^\s*(?:decision|decided)\s*[:\-–]\s*\S",
    r"\bthe decision is\b",
    r"\bfrom now on,? (?:we|always|never|use|don'?t)\b",
]
_NOT = [
    r"\?\s*$",
    r"\b(?:haven'?t|have not|not yet|didn'?t|did not|never) (?:yet )?(?:decided|agreed|settled)\b",
    r"\b(?:undecided|decide whether|deciding|to decide|still decide)\b",
    r"\b(?:if|when|once|unless) (?:we|i|you) (?:decide|agree|go with)\b",
    r"\b(?:should|could|would|can|shall) (?:we|i) (?:go|use|switch|decide)\b",
    r"\b(?:you|they|he|she|someone) decided\b",
    r"\b(?:maybe|perhaps|might|considering|thinking about|what if)\b",
]
_DECIDE_RE = [re.compile(p, re.I) for p in _DECIDE]
_NOT_RE = [re.compile(p, re.I) for p in _NOT]


def is_decision(sentence: str) -> bool:
    s = sentence.strip()
    if not (MIN_CHARS <= len(s) <= MAX_CHARS):
        return False
    if any(rx.search(s) for rx in _NOT_RE):
        return False
    return any(rx.search(s) for rx in _DECIDE_RE)


def decisions_in(prompt: str) -> list[str]:
    """Decision sentences in one prompt, cleaned to one line."""
    found = []
    for sentence in _SPLIT_RE.split(own_words(prompt)):
        s = " ".join(sentence.split()).strip(" -*•")
        if is_decision(s):
            found.append(s)
    return found


# --- settings and state --------------------------------------------------------------------


ASK = ("now", "card")


def settings(root: pathlib.Path) -> dict:
    """{"auto", "ask", "expire_days"} from .raven/decisions.json.
    Missing or bad values: auto=propose, ask=now, expire_days=14."""
    out = {"auto": "propose", "ask": "now", "expire_days": dec.DEFAULT_EXPIRE_DAYS}
    try:
        data = json.loads((root / ".raven" / "decisions.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    if isinstance(data, dict):
        if data.get("auto") in MODES:
            out["auto"] = data["auto"]
        if data.get("ask") in ASK:
            out["ask"] = data["ask"]
        if isinstance(data.get("expire_days"), int) and data["expire_days"] > 0:
            out["expire_days"] = data["expire_days"]
    return out


def _state_path(root: pathlib.Path) -> pathlib.Path:
    return root / ".raven" / "memory" / "capture-state.json"


def _load_state(root: pathlib.Path) -> dict:
    try:
        data = json.loads(_state_path(root).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(root: pathlib.Path, state: dict) -> None:
    if len(state) > STATE_KEEP:  # keep the most recently updated sessions
        state = dict(sorted(state.items(), key=lambda kv: kv[1].get("at", ""))[-STATE_KEEP:])
    path = _state_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    vc._atomic_write_text(path, json.dumps(state, indent=1, sort_keys=True) + "\n")


# --- capture -------------------------------------------------------------------------------


def new_sentences(root: pathlib.Path, session_id: str, transcript: Optional[pathlib.Path]) -> tuple[list[str], dict, str]:
    """Decision sentences in prompts not read before: (sentences, updated state, state key).
    The state is not saved here: save it after the hub write, so a failed turn is read again."""
    state = _load_state(root)
    key = session_id or (str(transcript) if transcript else "")
    found: list[str] = []
    if transcript and key:
        prompts = prompt_turns(transcript)
        done = state.get(key, {}).get("prompts", 0)
        if done > len(prompts):  # transcript was replaced (e.g. a rewind): start over
            done = 0
        for prompt, handled in prompts[done:]:
            if not handled:  # the agent already proposed/recorded what this prompt decided
                found += decisions_in(prompt)
        state[key] = {**state.get(key, {}), "prompts": len(prompts), "at": datetime.date.today().isoformat()}
    return found, state, key


PMAX_KEY = "_proposals"  # capture-state entry: the highest P id seen at the last end of turn


def tag_new_proposals(text: str, topics: list[str], since: Optional[int]) -> tuple[str, list[int]]:
    """Pure: give open proposals newer than P<since> that have no topics this turn's
    topics (the agent proposes mid-turn, before the turn's files are known).
    since=None (no earlier end of turn recorded) tags nothing."""
    topics = dec.clean_topics(topics)
    if since is None or not topics:
        return text, []
    ids = [r["id"] for r in dec.hub_proposals(text)
           if r["state"] == "proposed" and r["id"] > since and not r["topics"]]
    if not ids:
        return text, []

    def fn(kept):
        for i, ln in enumerate(kept):
            im = dec._P_ID_RE.match(ln.strip())
            if im and not im.group(1) and int(im.group(2)) in ids:
                kept[i] = dec.with_topics(ln.strip(), topics)
        return kept

    return dec._edit_proposals(text, fn), ids


def max_proposal_id(text: str) -> int:
    return max((r["id"] for r in dec.hub_proposals(text)), default=0)


def apply_capture(
    text: str, sentences: list[str], *, mode: str, date: str, session_id: str, expire_days: int,
    topics: Optional[list[str]] = None,
) -> tuple[str, list[str], int, list[int]]:
    """Pure apart from secret masking: (new hub text, log lines, added, expired ids).
    Raises RuntimeError when masking is unavailable (then nothing may be written)."""
    known = dec.known_texts(text)
    lines: list[str] = []
    for sentence in sentences:
        if len(lines) >= MAX_PER_TURN or dec.norm(sentence) in known:
            continue
        safe = vc.redact_for_write(sentence, "proposed decision")
        if safe is None:
            raise RuntimeError("secret redaction unavailable")
        try:
            if mode == "record":
                text, line, _ = dec.apply_decision(text, safe, date=date, topics=topics or None)
            else:
                text, line = dec.apply_proposal(text, safe, date=date, session=session_id or None,
                                                via="words", topics=topics)
        except dec.DecisionError:
            continue
        known.add(dec.norm(safe))
        lines.append(line)
    added = len(lines)
    text, expired = dec.expire_proposals(text, today=date, days=expire_days)
    lines += [f"P{i} expired (no answer in {expire_days} days)" for i in expired]
    return text, lines, added, expired


def ask_instruction(rows: list[dict]) -> str:
    """What the Stop hook tells the agent when it blocks the end of the turn. Each item's
    options show its topics (they come from the turn's files and can be wrong), so the
    user can correct them; a proposal without topics shows none."""
    def options(r: dict) -> str:
        topics = f" (topics: {', '.join(r['topics'])})" if r.get("topics") else ""
        return f"Record as decision{topics} / Change wording / Drop it"

    items = "\n".join(f'- P{r["id"]}: "{r["text"]}" → {options(r)}' for r in rows)
    has_topics = any(r.get("topics") for r in rows)
    return (
        "Raven noticed a decision in what the user said, not yet confirmed:\n"
        f"{items}\n"
        "Before ending this turn, ask the user once, briefly (in Claude Code, as a multiple-choice "
        f"question): {options(rows[0]) if len(rows) == 1 else 'the options shown for each'}. "
        + ("Change wording also covers the topic (\"topic: logging\" → --topic logging). " if has_topics else "")
        + "If it conflicts with a live decision "
        "(see the card's Open decisions), say which one and offer: Record, replacing D<n>. "
        "Do not record it until they answer. "
        "Then run decision.py confirm P<n> [--text \"<their words>\"] [--topic <topic>] [--supersedes D<n>] or "
        "decision.py reject P<n>."
    )


def capture(
    root: pathlib.Path,
    *,
    project: str,
    session_id: str,
    transcript: Optional[pathlib.Path],
    today: Optional[str] = None,
) -> str:
    """Stand-alone capture (one locked hub write). The Stop hook uses knowledge-extract,
    which folds the same steps into its own write. Returns one line for a log."""
    cfg = settings(root)
    if cfg["auto"] == "off":
        return "capture: off"
    date = today or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    sentences, state, key = new_sentences(root, session_id, transcript)
    hub = vc.PROJECTS / f"{project}.md"
    if not hub.exists() and not sentences:
        if key:
            _save_state(root, state)
        return "capture: nothing new"
    hub = vc.ensure_project_hub(project)
    try:
        with vc.hub_lock(hub):
            try:
                text, encoding, newline = vc.read_text_exact(hub)
            except UnicodeDecodeError:
                return "capture: hub encoding not recognised; nothing written"
            try:
                new, lines, added, expired = apply_capture(
                    text, sentences, mode=cfg["auto"], date=date, session_id=session_id,
                    expire_days=cfg["expire_days"],
                )
            except RuntimeError as exc:
                return f"capture: {exc}; nothing written"
            if new != text:
                import io

                sink = io.StringIO()
                rc = dec.commit_hub(project, hub, new, encoding, newline, lines, out=sink, err=sink,
                                    verb="decision capture wrote to")
                if rc != 0:
                    return "capture: " + sink.getvalue().strip().splitlines()[0]
    except vc.HubLocked as exc:
        return f"capture: {exc}; will read these prompts again next turn"
    if key:
        _save_state(root, state)
    if not lines:
        return "capture: nothing new"
    kind = "decision(s) recorded" if cfg["auto"] == "record" else "proposal(s) added"
    return f"capture: {added} {kind}, {len(expired)} expired"


def main(argv: Optional[list[str]] = None) -> int:
    """Manual run: decision_capture.py <transcript.jsonl> [--project P] [--session S]."""
    import argparse
    import os

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("transcript")
    ap.add_argument("--project")
    ap.add_argument("--session", default="manual")
    args = ap.parse_args(argv)
    root = pathlib.Path(os.environ.get("CLAUDE_PROJECT_DIR") or ".").resolve()
    project = args.project or vc.manifest_project_name(root)
    print(capture(root, project=project, session_id=args.session, transcript=pathlib.Path(args.transcript)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
