#!/usr/bin/env python3
"""The card is written by several hooks at once: no shared temp file, no leftovers."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
MEMORY = ROOT / "scripts" / "memory"
sys.path.insert(0, str(MEMORY))

import vault_common as vc  # noqa: E402


class TestAtomicWrite(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.dir = Path(self._td.name)
        self.dest = self.dir / "CARD.md"

    def _leftovers(self):
        return sorted(p.name for p in self.dir.iterdir() if p.name != "CARD.md")

    def test_writes_and_leaves_no_temp_file(self):
        vc._atomic_write_text(self.dest, "hello ✓\n")
        self.assertEqual(self.dest.read_text(encoding="utf-8"), "hello ✓\n")
        self.assertEqual(self._leftovers(), [])

    def test_temp_name_is_not_the_old_shared_one(self):
        seen = []
        real = vc.os.replace

        def spy(src, dst):
            seen.append(Path(src).name)
            return real(src, dst)

        with mock.patch.object(vc.os, "replace", spy):
            vc._atomic_write_text(self.dest, "x")
        self.assertEqual(len(seen), 1)
        self.assertNotEqual(seen[0], "CARD.md.tmp")
        self.assertTrue(seen[0].startswith("CARD.md.") and seen[0].endswith(".tmp"))

    def test_retries_a_failed_rename_then_succeeds(self):
        real = vc.os.replace
        calls = {"n": 0}

        def flaky(src, dst):
            calls["n"] += 1
            if calls["n"] < 3:
                raise PermissionError("target busy")
            return real(src, dst)

        with mock.patch.object(vc.os, "replace", flaky), mock.patch.object(vc.time, "sleep"):
            vc._atomic_write_text(self.dest, "after retries")
        self.assertEqual(calls["n"], 3)
        self.assertEqual(self.dest.read_text(encoding="utf-8"), "after retries")
        self.assertEqual(self._leftovers(), [])

    def test_gives_up_raises_and_removes_the_temp_file(self):
        self.dest.write_text("old card", encoding="utf-8")
        with mock.patch.object(vc.os, "replace", side_effect=PermissionError("busy")), \
                mock.patch.object(vc.time, "sleep"):
            with self.assertRaises(PermissionError):
                vc._atomic_write_text(self.dest, "new card")
        self.assertEqual(self.dest.read_text(encoding="utf-8"), "old card")  # never half-written
        self.assertEqual(self._leftovers(), [])

    def test_many_processes_writing_at_once_leave_one_whole_card(self):
        bodies = [f"writer {i}\n" + (f"line {i}\n" * 200) for i in range(6)]
        script = (
            "import sys, pathlib; sys.path.insert(0, sys.argv[1]); import vault_common as vc;"
            "dest = pathlib.Path(sys.argv[2]); body = sys.argv[3]\n"
            "errs = 0\n"
            "for _ in range(40):\n"
            "    try:\n"
            "        vc._atomic_write_text(dest, body)\n"
            "    except OSError:\n"
            "        errs += 1\n"
            "print(errs)\n"
        )
        procs = [
            subprocess.Popen([sys.executable, "-c", script, str(MEMORY), str(self.dest), b],
                             stdout=subprocess.PIPE, text=True)
            for b in bodies
        ]
        failed_writes = 0
        for p in procs:
            out, _ = p.communicate(timeout=120)
            self.assertEqual(p.returncode, 0)
            failed_writes += int(out.strip())
        # 240 back-to-back writes from 6 processes. The old shared temp name lost about
        # two thirds of them (~160); a per-process name loses almost none. The limit
        # is loose on purpose: a rename onto a file others are also replacing can
        # still fail now and then on Windows, and that must not make the test flaky.
        self.assertLessEqual(failed_writes, 12, f"{failed_writes} of 240 writes failed")
        self.assertIn(self.dest.read_text(encoding="utf-8"), bodies)   # one writer's card, intact
        self.assertEqual(self._leftovers(), [])                          # no stray .tmp


if __name__ == "__main__":
    unittest.main()
