#!/usr/bin/env python3
"""Raven secret patterns — importable, no side effects, no git, no argparse.

PATTERNS is the single list used by secret-scan.py (commit gate) and by the
memory writers (redaction before a vault or card write). Same 11 patterns, same
order, as secret-scan.py v2.1.

redact_text() never returns or logs a secret value, only labels.
"""
import re

# ── Secret patterns ────────────────────────────────────────────────────────────
PATTERNS = [
    (r'AKIA[0-9A-Z]{16}',                                                    "AWS Access Key"),
    (r'(?i)aws.{0,20}secret.{0,20}["\'][A-Za-z0-9+/]{40}["\']',             "AWS Secret Key"),
    (r'sk-[A-Za-z0-9]{20,}',                                                 "OpenAI API Key"),
    (r'(?i)(api[_-]?key|api[_-]?secret)\s*=\s*["\'][A-Za-z0-9+/._-]{16,}',  "API Key"),
    (r'(?i)password\s*=\s*["\'][^"\']{8,}["\']',                             "Hardcoded Password"),
    (r'-----BEGIN (RSA|EC|OPENSSH|DSA) PRIVATE KEY-----',                     "Private Key"),
    (r'(?i)bearer\s+[A-Za-z0-9\-._~+/]{20,}',                               "Bearer Token"),
    (r'(?i)(secret_key|private_key)\s*=\s*["\'][^"\']{8,}["\']',            "Secret Key"),
    (r'AIza[0-9A-Za-z\-_]{35}',                                              "Google API Key"),
    (r'ghp_[A-Za-z0-9]{36}',                                                 "GitHub Personal Token"),
    (r'xoxb-[0-9]{11}-[0-9]{11}-[A-Za-z0-9]{24}',                          "Slack Bot Token"),
]

_COMPILED = [(re.compile(p), label) for p, label in PATTERNS]


def redact_text(text):
    """Mask every match with [REDACTED:<label>], line by line.

    Returns (masked_text, labels) where labels has one entry per masked value,
    in match order. Unlike secret-scan.py this does NOT skip lines that start
    with '#': a Markdown heading in a note can start with '#' and still leak.
    """
    out = []
    labels = []
    for line in text.splitlines(keepends=True):
        for rx, label in _COMPILED:
            line, n = rx.subn(f"[REDACTED:{label}]", line)
            labels.extend([label] * n)
        out.append(line)
    return "".join(out), labels
