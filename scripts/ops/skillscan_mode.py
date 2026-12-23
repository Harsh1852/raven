#!/usr/bin/env python3
"""skillscan_mode.py — UserPromptSubmit: personal SkillSpector settings for /raven-search.

Acts only when the whole message, typed by the user, is one of:

  skillscan llm on <provider> <model>   LLM pass on, with that provider and model
  skillscan llm off                     LLM pass off
  skillscan off | auto | required       scanner off / run if installed / must run
  skillscan status                      show what applies and why

Writes .raven/skillscan.json and says what changed and where files will go.
Refuses changes below the team minimum (manifest skill_search.scanner) and
providers the team does not allow. A model name is always required, so Opus
and Fable run only when the user types them (Rule 8).

The agent never changes this setting. When a message asks for a change in
other words, this hook replies with the phrase to type. Fail-soft: exit 0.
"""

import importlib.util
import json
import os
import re
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
GUARDS = os.path.join(HERE, "..", "guards")

LLM_ON = re.compile(r"skillscan\s+llm\s+on(?:\s+(\S+))?(?:\s+(\S+))?", re.IGNORECASE)
LLM_OFF = re.compile(r"skillscan\s+llm\s+off", re.IGNORECASE)
MODE = re.compile(r"skillscan\s+(off|auto|required)", re.IGNORECASE)
STATUS = re.compile(r"skillscan\s+status", re.IGNORECASE)
# a request in other words: name the phrase, change nothing
ASKS = re.compile(r"(skill\s?scan|skillspector)", re.IGNORECASE)
CHANGE_WORDS = re.compile(r"\b(on|off|enable|disable|turn|switch|required?|use|set)\b",
                          re.IGNORECASE)
PHRASES = ("skillscan llm on <provider> <model>", "skillscan llm off",
           "skillscan off", "skillscan auto", "skillscan required", "skillscan status")


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(GUARDS, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def own_words(prompt):
    """push-approve.py's stripping of pasted blocks, code, quotes and blockquotes."""
    try:
        return _load("raven_push_approve", "push-approve.py").own_words(prompt)
    except Exception:
        return prompt.strip()


def root():
    return os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()


def load_manifest():
    try:
        with open(os.path.join(root(), ".raven", "manifest.json"), encoding="utf-8-sig") as f:
            m = json.load(f)
        return m if isinstance(m, dict) else {}
    except (OSError, ValueError):
        return {}


def status_lines(ss, manifest, local):
    s = ss.settings(manifest, local)
    team = ss.team_settings(manifest)
    out = [f"scanner mode: {s['mode']}; LLM pass: {s['llm']}"]
    out += [f"  - {w}" for w in s["why"]]
    out.append("  team minimum: " + (json.dumps(team) if team else
               "none (manifest has no skill_search.scanner)"))
    if s["mode"] != "off":
        out.append("  " + ss.destination(s["llm"] == "run", s["provider"], s["model"]))
        if s["llm"] == "offer":
            out.append("  (the LLM pass would be offered in your terminal on a CAUTION result)")
    return out


def handle(prompt):
    """The reply text, or None when the message is not for this hook."""
    raw = (prompt or "").strip()
    text = own_words(raw)
    if not text:
        return None
    exact = text == raw  # nothing pasted, quoted or fenced
    match = next(((kind, m) for kind, rx in (("llm_on", LLM_ON), ("llm_off", LLM_OFF),
                                             ("mode", MODE), ("status", STATUS))
                  for m in [rx.fullmatch(text)] if m), None) if exact else None
    if not match:
        if ASKS.search(text) and CHANGE_WORDS.search(text):
            return ("🔎 SKILLSCAN: settings change only when the user types one of these "
                    "as the whole message: " + " | ".join(PHRASES) + ". The agent must not "
                    "edit .raven/skillscan.json or the manifest scanner block itself; "
                    "tell the user which phrase to type.")
        return None

    ss = _load("raven_skill_scan", "skill-scan.py")
    manifest = load_manifest()
    team = ss.team_settings(manifest)
    path = os.path.join(root(), ss.LOCAL_FILE)
    local = ss.load_local(path)
    kind, m = match

    if kind == "status":
        return "🔎 SKILLSCAN status\n" + "\n".join(status_lines(ss, manifest, local))
    if kind == "llm_on":
        provider, model = m.group(1), m.group(2)
        if not provider or not model:
            return ("🔎 SKILLSCAN: not changed. Type the provider and the model: "
                    "skillscan llm on <provider> <model> (for example: skillscan llm on "
                    "ollama llama3.1). A provider's default model is never used.")
        change = {"llm": "on", "provider": provider.lower(), "model": model}
    elif kind == "llm_off":
        change = {"llm": "off"}
    else:
        change = {"mode": m.group(1).lower()}

    refusal = ss.local_change_refusal(team, change)
    if refusal:
        return f"🔎 SKILLSCAN: not changed — {refusal}."
    if change.get("llm") == "off":
        local.pop("provider", None); local.pop("model", None)
    local.update(change)
    local["set_by"] = "phrase"
    local["ts"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    ss.save_local(local, path)
    return (f"🔎 SKILLSCAN: saved {ss.LOCAL_FILE}: "
            + ", ".join(f"{k} {v}" for k, v in change.items()) + "\n"
            + "\n".join(status_lines(ss, manifest, local)))


def main():
    payload = json.load(sys.stdin)
    reply = handle(payload.get("prompt", "") or "")
    if reply:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        print(reply)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
