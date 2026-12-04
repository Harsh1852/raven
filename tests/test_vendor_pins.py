#!/usr/bin/env python3
"""check-vendor-pins.py: vendored copies stay byte-identical to their UPSTREAM.json pins."""
from __future__ import annotations

import importlib.util
import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "scripts" / "ops" / "check-vendor-pins.py"
SKILL = ROOT / "skills" / "security-audit"


def _load():
    spec = importlib.util.spec_from_file_location("check_vendor_pins", CHECK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestVendorPins(unittest.TestCase):
    def setUp(self):
        self.mod = _load()
        self.td = tempfile.TemporaryDirectory()
        self.repo = Path(self.td.name)
        self.copy = self.repo / "skills" / "security-audit"
        shutil.copytree(SKILL, self.copy)
        self.mod.REPO = self.repo

    def tearDown(self):
        self.td.cleanup()

    def _check(self):
        return self.mod.check_dir(self.copy)

    def test_repo_pins_pass(self):
        mod = _load()
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(mod.main(), 0, out.getvalue())

    def test_pin_covers_all_upstream_files(self):
        pin = json.loads((SKILL / "UPSTREAM.json").read_text(encoding="utf-8"))
        names = set(pin["files"])
        self.assertEqual(len(names), 21)  # 20 upstream skill files + LICENSE
        for must in ("SKILL.md", "report-schema.json", "validate-findings.cjs",
                     "validate-coverage-ledger.cjs", "LICENSE"):
            self.assertIn(must, names)
        self.assertEqual(pin["license"], "MIT")
        self.assertEqual(len(pin["commit"]), 40)

    def test_copy_passes(self):
        self.assertEqual(self._check(), [])

    def test_crlf_checkout_still_passes(self):
        f = self.copy / "SKILL.md"
        f.write_bytes(f.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        self.assertEqual(self._check(), [])

    def test_edit_is_caught(self):
        f = self.copy / "validate-findings.cjs"
        f.write_bytes(f.read_bytes() + b"\n// local edit\n")
        self.assertTrue(any("HASH MISMATCH" in x for x in self._check()))

    def test_core_copy_is_pinned_and_identical(self):
        core = ROOT / "core" / "skills" / "security-audit"
        self.assertIn(core, _load().PINNED_DIRS)
        self.assertEqual(_load()._bytes(core / "UPSTREAM.json", "lf"),
                         _load()._bytes(SKILL / "UPSTREAM.json", "lf"))

    def test_pin_drift_between_copies_is_caught(self):
        core = self.repo / "core" / "skills" / "security-audit"
        shutil.copytree(SKILL, core)
        mod = self.mod
        mod.PINNED_DIRS = [self.copy, core]
        mod.MIRRORED_PINS = {core: self.copy}
        pin = json.loads((core / "UPSTREAM.json").read_text(encoding="utf-8"))
        pin["note"] = "edited"
        (core / "UPSTREAM.json").write_text(json.dumps(pin), encoding="utf-8")
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(mod.main(), 1)
        self.assertIn("PIN DRIFT", out.getvalue())

    def test_missing_and_extra_files_are_caught(self):
        (self.copy / "HUNTING.md").unlink()
        (self.copy / "EXTRA.md").write_text("x", encoding="utf-8")
        fails = self._check()
        self.assertTrue(any("MISSING pinned file" in x for x in fails))
        self.assertTrue(any("UNPINNED extra file" in x for x in fails))


if __name__ == "__main__":
    unittest.main()
