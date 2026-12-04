#!/usr/bin/env python3
"""
check-vendor-pins.py — raven-vendor-pins-check (CI + local).

Vendored third-party content is copied unedited and pinned in an UPSTREAM.json
beside it. This check fails if any pinned file is missing, extra, or differs
from its recorded sha256. Two pin shapes are supported:

  single file                   {"path": ..., "sha256": ..., "slice": {...}}
  file set     (security-audit) {"files": {"<name>": {"sha256": ...}}}

Hashes are over the LF form of the text when the pin says "eol": "lf", so a
Windows checkout with core.autocrlf=true still verifies.

Exit 0 = every pin verifies. Exit 1 = any mismatch, each listed.
"""
import hashlib
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# Every vendored tree Raven ships. A new vendored copy must be listed here.
PINNED_DIRS = [
    REPO / "skills" / "security-audit",
    REPO / "core" / "skills" / "security-audit",
]
# Distribution copies: each must carry the same pin as its canonical tree, so
# both copies are the same upstream bytes (core/skills feeds the installers).
MIRRORED_PINS = {
    REPO / "core" / "skills" / "security-audit": REPO / "skills" / "security-audit",
}
# Files Raven adds beside the upstream copy; not part of the upstream set.
RAVEN_FILES = {"UPSTREAM.json"}


def _bytes(path: Path, eol: str) -> bytes:
    data = path.read_bytes()
    if eol == "lf":
        data = data.replace(b"\r\n", b"\n")
    return data


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _check_single(d: Path, pin: dict, eol: str) -> list:
    failures = []
    name = Path(pin.get("path", "")).name
    f = d / name
    if not f.is_file():
        return [f"MISSING pinned file: {f.relative_to(REPO)}"]
    data = _bytes(f, eol)
    if _sha(data) != pin.get("sha256"):
        failures.append(f"HASH MISMATCH: {f.relative_to(REPO)} != pin sha256")
    sl = pin.get("slice")
    if sl:
        text = data.decode("utf-8", errors="replace")
        start, end = text.find(sl.get("start", "")), text.find(sl.get("end", ""))
        if start < 0 or end < 0 or end <= start:
            failures.append(f"SLICE markers not found in {f.relative_to(REPO)}")
        elif _sha(text[start:end].strip().encode("utf-8")) != sl.get("sha256"):
            failures.append(f"SLICE HASH MISMATCH in {f.relative_to(REPO)}")
    return failures


def _check_set(d: Path, pin: dict, eol: str) -> list:
    failures = []
    files = pin.get("files") or {}
    if not files:
        return [f"EMPTY file set in {(d / 'UPSTREAM.json').relative_to(REPO)}"]
    for name, meta in sorted(files.items()):
        f = d / name
        if not f.is_file():
            failures.append(f"MISSING pinned file: {f.relative_to(REPO)}")
        elif _sha(_bytes(f, eol)) != (meta or {}).get("sha256"):
            failures.append(f"HASH MISMATCH: {f.relative_to(REPO)} != pin sha256 (vendored copies are never edited)")
    for f in sorted(p for p in d.rglob("*") if p.is_file()):
        rel = f.relative_to(d).as_posix()
        if rel not in files and rel not in RAVEN_FILES:
            failures.append(f"UNPINNED extra file in vendored tree: {f.relative_to(REPO)}")
    return failures


def check_dir(d: Path) -> list:
    pin_file = d / "UPSTREAM.json"
    if not pin_file.is_file():
        return [f"MISSING UPSTREAM.json in {d.relative_to(REPO)}"]
    try:
        pin = json.loads(pin_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"UNPARSEABLE {pin_file.relative_to(REPO)}: {exc}"]
    failures = []
    for key in ("repo", "commit", "license"):
        if not pin.get(key):
            failures.append(f"{pin_file.relative_to(REPO)} lacks '{key}'")
    lic = pin.get("license_file")
    if lic and not (d / lic).is_file():
        failures.append(f"MISSING license file {lic} in {d.relative_to(REPO)}")
    eol = pin.get("eol", "")
    if "files" in pin:
        failures += _check_set(d, pin, eol)
    else:
        failures += _check_single(d, pin, eol)
    return failures


def main() -> int:
    failures, checked = [], 0
    for d in PINNED_DIRS:
        if not d.is_dir():
            failures.append(f"MISSING vendored dir: {d.relative_to(REPO)}")
            continue
        checked += 1
        failures += check_dir(d)
    for copy, canon in MIRRORED_PINS.items():
        a, b = copy / "UPSTREAM.json", canon / "UPSTREAM.json"
        if a.is_file() and b.is_file() and _bytes(a, "lf") != _bytes(b, "lf"):
            failures.append(f"PIN DRIFT: {a.relative_to(REPO)} != {b.relative_to(REPO)}")
    if failures:
        print("raven-vendor-pins-check: FAIL")
        for f in failures:
            print(f"  {f}")
        return 1
    print(f"raven-vendor-pins-check: PASS — {checked} vendored trees match their UPSTREAM.json pins")
    return 0


if __name__ == "__main__":
    sys.exit(main())
