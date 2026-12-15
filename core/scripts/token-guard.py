#!/usr/bin/env python3
# Raven — Token Guard v2.1
# Based on what Claude Code hooks can actually do.
#
# Hook events do NOT receive token usage data.
# This script handles TWO triggers:
#   1. PreCompact event — Claude Code is about to compact the context.
#      Records the compaction and prints a short fixed instruction on stdout.
#      Claude Code uses a PreCompact hook's stdout as instructions for the
#      compaction summary (it is not injected as context). Never blocks.
#   2. Notification event — surface warnings as macOS notifications
#
# Called by:
#   PreCompact hook    → steers the compaction summary, records last_compact
#   Notification hook  → shows desktop toaster warnings
#   Stop hook          → no event handler; prints the last compaction, if any

import json, os, sys, subprocess
from datetime import datetime, timezone
from pathlib import Path

STATE_FILE  = ".raven/.cache/token-guard-state.json"

def safe(fn):
    try: return fn()
    except: return None

def notify_macos(title: str, msg: str, subtitle: str = "Raven"):
    """Fire a macOS notification toaster."""
    safe(lambda: subprocess.run([
        "osascript", "-e",
        f'display notification "{msg}" with title "{title}" subtitle "{subtitle}"'
    ], timeout=3, capture_output=True))

def save_state(state: dict):
    safe(lambda: (
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True),
        open(STATE_FILE, "w").write(json.dumps(state, indent=2))
    ))

def load_state() -> dict:
    return safe(lambda: json.load(open(STATE_FILE))) or {}

PRECOMPACT_NOTE = (
    "When you write the compaction summary, keep: the task in progress, the files "
    "changed, and any open questions or decisions. Project memory is in "
    ".raven/memory/CARD.md (open questions, live decisions): read it after "
    "compaction before continuing. Search older notes only if the user asks: "
    'python3 scripts/memory/memory-search.py "<words>" '
    '(plugin-only project: python3 "${CLAUDE_PLUGIN_ROOT}/scripts/memory/memory-search.py" "<words>").'
)


def handle_precompact(data: dict):
    """
    PreCompact fires when Claude Code is about to compact the context.
    Record it and print a fixed instruction for the compaction summary.
    Fixed text only: nothing from the vault or the session goes in. Never blocks
    (the caller exits 0; exit 2 would stop the compaction).
    """
    trigger = str(data.get("trigger") or "unknown")[:16]
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d-%H%M")
    state = load_state()
    state["last_compact"] = ts
    state["last_trigger"] = trigger
    save_state(state)
    print(PRECOMPACT_NOTE)


def handle_notification(data: dict):
    """
    Notification hook — fire macOS toaster for important alerts.
    """
    msg = data.get("message", "")
    if not msg:
        sys.exit(0)

    # Only surface important ones
    keywords = ["error", "fail", "blocked", "denied", "warning", "critical"]
    if any(k in msg.lower() for k in keywords):
        notify_macos("Raven Alert", msg[:100])

    sys.exit(0)

def main():
    data  = safe(lambda: json.load(sys.stdin)) or {}
    if not isinstance(data, dict):
        data = {}
    event = data.get("hook_event_name", os.environ.get("CLAUDE_HOOK_EVENT", ""))

    if event == "PreCompact":
        handle_precompact(data)
    elif event == "Notification":
        handle_notification(data)
    else:
        # Called directly — check state and advise
        state = load_state()
        if state.get("last_compact"):
            print(f"Last compact: {state['last_compact']} ({state.get('last_trigger', 'unknown')})", file=sys.stderr)
        sys.exit(0)

if __name__ == "__main__":
    main()
