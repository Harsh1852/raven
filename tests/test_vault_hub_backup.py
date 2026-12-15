#!/usr/bin/env python3
"""Hub safety net: snapshot before lossy rewrite, shrink guard, pruning."""
from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "memory"))

import vault_common as vc  # noqa: E402

PROJECT = "hub-test"
BASE_HUB = (
    "---\ntype: project\nname: hub-test\nupdated: 2026-01-01T00:00:00Z\n---\n"
    "# hub-test\n\n## Open questions\n- [ ] one\n\n## Key decisions\n- keep plan/apply separate\n\n"
    "## Recent sessions\n- [[sessions/2026-01-01-hub-test]] — t0\n"
)


class HubBackupBase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.projects = Path(self._td.name) / "projects"
        self.projects.mkdir()
        self.hub = self.projects / f"{PROJECT}.md"
        # Never create dirs under the real ~/RavenVault.
        for p in (
            mock.patch.object(vc, "PROJECTS", self.projects),
            mock.patch.object(vc, "ensure_dirs"),
            mock.patch.dict(os.environ, {}, clear=False),
        ):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("RAVEN_HUB_ALLOW_SHRINK", None)
        os.environ.pop("RAVEN_HUB_HISTORY_KEEP", None)

    def run_update(self, link="sessions/2026-12-15-hub-test", summary="t1"):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            status = vc.update_hub_recent_session(PROJECT, link, summary)
        return status, err.getvalue()

    def snaps(self):
        return vc.list_hub_snapshots(PROJECT)


class TestHubBackup(HubBackupBase):
    def test_lossy_write_takes_snapshot_with_original_text(self):
        original = BASE_HUB + "\n## Notes\n- hand written note\n"
        self.hub.write_text(original)
        status, _ = self.run_update()
        self.assertEqual(status, "written")
        snaps = self.snaps()
        self.assertEqual(len(snaps), 1)
        self.assertEqual(snaps[0].read_text(), original)
        self.assertIn("hand written note", snaps[0].read_text())
        self.assertNotIn("hand written note", self.hub.read_text())
        # .history must not look like a hub to projects/*.md scanners
        self.assertEqual([p.name for p in self.projects.glob("*.md")], [f"{PROJECT}.md"])

    def test_normal_update_takes_only_daily_baseline(self):
        self.hub.write_text(BASE_HUB)
        status, err = self.run_update(summary="t1")
        self.assertEqual(status, "written")
        self.assertEqual(len(self.snaps()), 1)  # baseline for today
        status, err = self.run_update(summary="t2")
        self.assertEqual(status, "written")
        self.assertEqual(err, "")
        self.assertEqual(len(self.snaps()), 1)  # no new copy on an ordinary turn
        text = self.hub.read_text()
        self.assertIn("— t2", text)
        self.assertIn("— t1", text)
        self.assertIn("keep plan/apply separate", text)

    def test_big_shrink_is_skipped_with_warning_and_snapshot(self):
        original = BASE_HUB + "\n## Notes\n" + "- long hand written note line\n" * 40
        self.hub.write_text(original)
        status, err = self.run_update()
        self.assertEqual(status, "skipped-shrink")
        self.assertEqual(self.hub.read_text(), original)
        self.assertIn("update skipped", err)
        self.assertIn("RAVEN_HUB_ALLOW_SHRINK=1", err)
        snaps = self.snaps()
        self.assertEqual(len(snaps), 1)
        self.assertEqual(snaps[0].read_text(), original)
        self.assertIn(snaps[0].name, err)

    def test_allow_shrink_env_lets_write_through(self):
        original = BASE_HUB + "\n## Notes\n" + "- long hand written note line\n" * 40
        self.hub.write_text(original)
        with mock.patch.dict(os.environ, {"RAVEN_HUB_ALLOW_SHRINK": "1"}):
            status, _ = self.run_update()
        self.assertEqual(status, "written")
        self.assertNotIn("hand written note", self.hub.read_text())
        self.assertEqual(self.snaps()[0].read_text(), original)

    def test_small_hub_shrink_under_floor_is_not_skipped(self):
        # 75% rule alone would trip; the 200-byte floor must save it.
        original = "## Recent sessions\n- " + "x" * 120 + "\n"
        self.hub.write_text(original)
        status, _ = self.run_update()
        old_b = len(original.encode())
        new_b = len(self.hub.read_text().encode())
        self.assertLess(new_b, old_b * vc.HUB_SHRINK_RATIO)   # ratio rule would trip
        self.assertLess(old_b - new_b, vc.HUB_SHRINK_MIN_BYTES)  # floor saves it
        self.assertEqual(status, "written")

    def test_prune_keeps_newest_n(self):
        self.hub.write_text(BASE_HUB)
        hist = vc.hub_history_dir()
        hist.mkdir()
        for day in range(1, 13):
            (hist / f"{PROJECT}.202001{day:02d}T000000000000Z.md").write_text("old")
        with mock.patch.dict(os.environ, {"RAVEN_HUB_HISTORY_KEEP": "10"}):
            status, _ = self.run_update()  # no snapshot today -> baseline -> prune
        self.assertEqual(status, "written")
        names = [p.name for p in self.snaps()]
        self.assertEqual(len(names), 10)
        self.assertNotIn(f"{PROJECT}.20200101T000000000000Z.md", names)
        self.assertNotIn(f"{PROJECT}.20200103T000000000000Z.md", names)
        self.assertIn(f"{PROJECT}.20200104T000000000000Z.md", names)
        self.assertTrue(names[-1].startswith(f"{PROJECT}.2026") or names[-1] > names[0])

    def test_prune_does_not_touch_other_projects(self):
        self.hub.write_text(BASE_HUB)
        hist = vc.hub_history_dir()
        hist.mkdir()
        other = hist / f"{PROJECT}.v2.20200101T000000000000Z.md"  # project "hub-test.v2"
        other.write_text("other project")
        with mock.patch.dict(os.environ, {"RAVEN_HUB_HISTORY_KEEP": "1"}):
            self.run_update()
        self.assertTrue(other.exists())
        self.assertEqual(len(self.snaps()), 1)

    def test_backup_failure_blocks_lossy_write(self):
        original = BASE_HUB + "\n## Notes\n- hand written note\n"
        self.hub.write_text(original)
        (self.projects / ".history").write_text("not a dir")  # mkdir/copy will fail
        status, err = self.run_update()
        self.assertEqual(status, "skipped-no-backup")
        self.assertEqual(self.hub.read_text(), original)
        self.assertIn("backup", err)

    def test_backup_failure_does_not_block_harmless_write(self):
        self.hub.write_text(BASE_HUB)
        (self.projects / ".history").write_text("not a dir")
        status, _ = self.run_update()
        self.assertEqual(status, "written")
        self.assertIn("— t1", self.hub.read_text())

    def test_missing_hub_is_created_and_written(self):
        self.assertFalse(self.hub.exists())
        status, _ = self.run_update()
        self.assertEqual(status, "written")
        self.assertIn("[[sessions/2026-12-15-hub-test]]", self.hub.read_text())

    def test_unreadable_hub_returns_no_hub(self):
        with mock.patch.object(vc, "ensure_project_hub", return_value=self.projects / "nope.md"):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(vc.update_hub_recent_session(PROJECT, "sessions/x"), "no-hub")


if __name__ == "__main__":
    unittest.main()
