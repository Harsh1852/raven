#!/usr/bin/env python3
"""
Raven — Triage Router (v5.0)

Deterministic routing: Andie is not the default. A plain prompt stays silent.

Precedence (mutually exclusive with architect-router — no double-fire):
  1. Force overrides: /andie, /andie-jr always win (T3.1)
  2. Data-only question (explicit keywords, no code change) → direct answer
  3. Architecture-class prompt (decision intent, no symptom) → SILENT here;
     architect-router owns it and routes to Andie
  4. Symptom language (broken/failing/error...) → Andie-jr
  5. Change-to-existing-code verb (fix/update/modify...) + brownfield → Andie-jr
  6. Everything else (plain prompt, no symptom) → silent. Andie is not force-loaded.

Full security audit / pen test / threat model asks add a visible audit hint
(never silent, never a force): on their own, or appended to an Andie offer.

Prompt intent is the signal for 4-6 — repo state only qualifies rule 5.
Mid-session escalation to Andie when a bug turns out architectural is
Andie-jr's skill-level handoff contract.

Local-only. No telemetry.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional

# Trivial bounded edits — no debug panel needed (matches docs/ROUTING.md
# "rename this variable → neither"). Symptom language still overrides.
_TRIVIAL = re.compile(
    r"^\s*(?:rename|fix\s+(?:a\s+)?typo|typo|reformat|re-?indent|sort\s+imports?|"
    r"bump\s+(?:the\s+)?version|add\s+a\s+comment)\b", re.IGNORECASE)

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from router_common import (
        force_intent, semantic_fallback, log_overhead,
        record_user_choice, save_andie_offer, is_andie_reply,
        pending_offer_skill,
    )
except Exception:  # fail-soft: routing still works without the shared helper
    def force_intent(_p): return None
    def semantic_fallback(_p, _k): return False
    def log_overhead(_s, _t): return None
    def record_user_choice(_p): return None
    def save_andie_offer(_s, _r): return None
    def is_andie_reply(_p): return False
    def pending_offer_skill(): return "andie"


def is_brownfield() -> bool:
    """Return True if repo has git history (existing codebase)."""
    try:
        result = subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=".", capture_output=True, timeout=1, text=True
        )
        if result.returncode == 0:
            count = int(result.stdout.strip())
            return count > 1  # more than one commit = brownfield
    except Exception:
        pass
    return False


def is_data_question(prompt: str) -> bool:
    """Return True if this is a pure data/question (no code change expected).

    Keywords: read, explain, show, count, list, how does, what is, find, grep, etc.
    Must NOT mention: build, create, write, fix, change, refactor, implement, deploy.
    """
    if not prompt or len(prompt) < 10:
        return False

    data_keywords = {
        "read", "explain", "show", "count", "list", "what", "where", "when",
        "how does", "find", "grep", "search", "query", "describe", "summarize",
        "tell me", "give me", "what is", "why", "how do i", "can you", "help me understand"
    }
    change_keywords = {
        "build", "create", "write", "fix", "change", "refactor", "implement",
        "deploy", "add", "remove", "delete", "update", "modify", "rewrite"
    }

    prompt_lower = prompt.lower()
    has_data_keyword = any(kw in prompt_lower for kw in data_keywords)
    has_change_keyword = any(kw in prompt_lower for kw in change_keywords)

    return has_data_keyword and not has_change_keyword


_ARCHITECT_MOD = None


def _architect_mod():
    """Load architect-router.py once so its decision/symptom regexes have ONE
    source of truth. Fail-soft: any load error → None (triage keeps its
    repo-state default; worst case is the pre-v4.2 double-fire, never a missed
    route)."""
    global _ARCHITECT_MOD
    if _ARCHITECT_MOD is None:
        try:
            import importlib.util
            path = Path(__file__).resolve().parent / "architect-router.py"
            spec = importlib.util.spec_from_file_location("_architect_router", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _ARCHITECT_MOD = mod
        except Exception:
            _ARCHITECT_MOD = False
    return _ARCHITECT_MOD or None


def is_symptom(prompt: str) -> bool:
    """True if the prompt carries symptom language (broken/failing/timeout...)."""
    mod = _architect_mod()
    return bool(mod and mod.SYMPTOM_NEGATE.search(prompt))


def is_architecture_class(prompt: str) -> bool:
    """True if architect-router would claim this prompt (decision intent, no
    symptom language)."""
    mod = _architect_mod()
    return bool(mod and mod.classify(prompt))


# Change-to-existing-code verbs — with git history present these mean
# "work on what exists", not ideation. Symptom language is the stronger
# andie-jr signal and is checked first.
# Explicit ideation language — always Andie territory, even when the prompt
# also contains question words that would otherwise read as data-only.
_IDEATION = re.compile(
    r"\b(?:brainstorm|idea(?:s|te|tion)?|what\s+if|imagine|"
    r"explore\s+(?:options|ideas|approaches)|concept|ideat\w*)\b",
    re.IGNORECASE)

_EXISTING_CODE_CHANGE = re.compile(
    r"\b(?:fix|debug|patch|update|modify|remove|delete|clean\s*up|"
    r"troubleshoot|investigate)\b", re.IGNORECASE)


# Full-audit intent: the three security skills overlap, so triage names which
# one owns a full audit instead of leaving the choice unstated (Rule 6).
_AUDIT_INTENT = re.compile(
    r"\b(?:security\s+audit\w*|pen-?\s?test\w*|threat[\s-]+model\w*|"
    r"(?:find|hunt|list)\s+(?:\w+\s+){0,2}vulnerabilit(?:y|ies)|"
    r"(?:full|comprehensive|end-to-end|complete)\s+(?:security\s+)?(?:review|audit)|"
    r"audit\s+(?:the\s+|this\s+|my\s+|our\s+)?(?:whole\s+|entire\s+)?"
    r"(?:codebase|code\s*base|repo|repository|project|app|service|code))\b",
    re.IGNORECASE)


def is_audit_request(prompt: str) -> bool:
    """True for a full security audit / pen test / threat model ask."""
    return bool(prompt and _AUDIT_INTENT.search(prompt))


def classify(prompt: str) -> Optional[str]:
    """Return 'andie-jr' for issue/existing-code prompts, 'andie' for
    ideation/planning prompts, None when triage should stay silent
    (data-only, trivial, or architect-router owns it)."""
    symptom = is_symptom(prompt)

    if not symptom and _TRIVIAL.match(prompt) and len(prompt.split()) <= 8:
        return None  # trivial bounded edit — no panel needed

    ideation = bool(_IDEATION.search(prompt))

    if is_data_question(prompt) and not symptom and not ideation:
        return None  # direct answer — but symptom/ideation language overrides

    if is_architecture_class(prompt):
        return None  # decision/architecture intent → architect-router routes to Andie

    if ideation and not symptom:
        return "andie"  # explicit ideation language wins over change verbs

    if symptom:
        return "andie-jr"  # issue/bug language = debug mode

    if is_brownfield() and _EXISTING_CODE_CHANGE.search(prompt):
        return "andie-jr"  # change to existing code = debug/fix mode

    return None  # plain prompt is not an Andie force — HITL if the model skips Andie


def main() -> None:
    """Route based on repo state (brownfield → Andie-jr, greenfield → Andie).

    Order: explicit force (T3.1) → repo state classify → opt-in semantic fallback (T3.2).
    """
    prompt = os.environ.get("PROMPT", "")
    if not prompt:
        try:
            prompt = sys.stdin.read()
        except Exception:
            return

    skill = pending_offer_skill()
    choice = record_user_choice(prompt)
    if is_andie_reply(prompt):
        if choice == 1:
            _emit_load_now(skill)
        return

    # T3.1: explicit force always wins
    forced = force_intent(prompt)
    if forced == "andie":
        return  # architect-router owns the andie force path
    if forced == "andie-jr":
        _emit_andie_jr(reason="forced via /andie-jr")
        return

    # Deterministic routing by repo state
    routed_to = classify(prompt)
    audit = is_audit_request(prompt)
    if routed_to == "andie-jr":
        _emit_andie_jr(audit=audit)
    elif routed_to == "andie":
        _emit_andie(audit=audit)
    elif audit:
        _emit_audit_hint()
    # else: None → data question, or architect-router owns it (no emission)


AUDIT_HINT = (
    "[RAVEN AUDIT HINT] Full security audit / pen test asked. The full six-phase "
    "workflow belongs to the `security-audit` skill (vendored, Cloudflare, MIT); "
    "`raven-security` is the quick PR/file review and `security-specialist` the Q&A "
    "persona. Load `security-audit` in full audit mode only for an explicit full-audit "
    "ask; it costs real money, so state depth and budget and wait for go ahead.\n"
)
AUDIT_TOAST = "🪶 Raven → security-audit · full audit asked · ask depth + budget before starting"


def _emit_audit_hint() -> None:
    """Audit ask with no Andie route: visible hint only (no offer, no force)."""
    _emit(AUDIT_HINT, AUDIT_TOAST)
    log_overhead("triage-router", AUDIT_HINT)


def _emit_andie_jr(reason: str = "issue/existing-code prompt detected", audit: bool = False) -> None:
    """Emit [ANDIE-JR REQUIRED] injection + user-visible toaster."""
    emission = (
        "[ANDIE-JR RECOMMENDED] Issue or existing-code work detected. Load "
        "`andie-jr` before diagnosis. Andie is not force-loaded. If you do not "
        "load it, stop and offer `andie 1` to load Andie-jr, or `andie 2` to "
        "continue without it. Wait. Do not pick. A bare 1 or 2 is not a choice.\n"
    )
    save_andie_offer("andie-jr", reason)
    toast = f"🪶 Raven → andie-jr · {reason} · debug flow: triage → root cause → fix"
    if audit:
        emission, toast = emission + AUDIT_HINT, toast + " | " + AUDIT_TOAST
    _emit(emission, toast)
    log_overhead("triage-router", emission)


def _emit_load_now(skill: str = "andie") -> None:
    """User already chose andie 1. Do not open another offer."""
    emission = (
        f"[ANDIE LOAD] User replied andie 1. Load `{skill}` now. "
        "Do not offer andie 1 / andie 2 again.\n"
    )
    _emit(emission, "load andie now")
    log_overhead("triage-router", emission)


def _emit_andie(reason: str = "ideation/planning prompt detected", audit: bool = False) -> None:
    """Emit [ANDIE REQUIRED] injection + user-visible toaster."""
    emission = (
        "[ANDIE RECOMMENDED] Ideation/planning prompt detected. Andie is not "
        "force-loaded. Load `andie` for the plan, or stop and offer `andie 1` "
        "to load Andie, or `andie 2` to continue without Andie. Wait. Do not pick. "
        "A bare 1 or 2 is not a choice.\n"
    )
    save_andie_offer("andie", reason)
    toast = f"🪶 Raven → andie · {reason} · planning flow: problem → angles → plan"
    if audit:
        emission, toast = emission + AUDIT_HINT, toast + " | " + AUDIT_TOAST
    _emit(emission, toast)
    log_overhead("triage-router", emission)


def _emit(context: str, toast: str) -> None:
    """Write hook JSON: additionalContext for the model + systemMessage toaster
    the user actually sees. The toaster is the visibility contract — Raven never
    routes silently."""
    sys.stdout.write(json.dumps({
        "systemMessage": toast,
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": context,
        },
    }) + "\n")


if __name__ == "__main__":
    main()
