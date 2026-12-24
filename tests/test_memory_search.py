#!/usr/bin/env python3
"""memory-search.py: read-only keyword search over one project's notes."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "memory"))

import vault_common as vc  # noqa: E402

_spec = importlib.util.spec_from_file_location("memory_search", ROOT / "scripts" / "memory" / "memory-search.py")
ms = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ms)

PROJECT = "srch"
FAKE_KEY = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4"  # shaped like an API key, not one


HUB = """---
type: project
name: srch
updated: 2026-12-10T00:00:00Z
---
# srch

## Open questions
- [ ] (none yet)

## Key decisions
- D3 · 2026-12-14 · chose sqlite for the cache because it is simple · replaces D1
- D2 · 2026-12-12 · use plain files for notes
- ~~D1 · 2026-12-10 · chose redis for the cache~~ · replaced by D3

## Concepts
- [[concepts/cache-layer]]

## Recent sessions
- [[sessions/2026-12-01-srch]] — 15:07
"""


class SearchBase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.vault = Path(self._td.name) / "vault"
        self.projects = self.vault / "projects"
        self.sessions = self.vault / "sessions"
        self.concepts = self.vault / "concepts"
        self.decisions = self.vault / "decisions"
        for d in (self.projects, self.sessions, self.concepts, self.decisions, self.sessions / "raw", self.projects / ".history"):
            d.mkdir(parents=True)
        for name, val in (("PROJECTS", self.projects), ("SESSIONS", self.sessions),
                          ("CONCEPTS", self.concepts), ("DECISIONS", self.decisions)):
            p = mock.patch.object(vc, name, val)
            p.start()
            self.addCleanup(p.stop)

    def write(self, path: Path, text: str):
        path.write_text(text, encoding="utf-8")
        return path

    def seed(self):
        self.write(self.projects / f"{PROJECT}.md", HUB)
        self.write(self.sessions / f"2026-12-01-{PROJECT}.md",
                   "---\ntype: session\n---\n# Session\nWe tried the cache layer today\nNothing else\n")
        self.write(self.sessions / f"2026-12-05-{PROJECT}.md", "Later we benchmarked the cache again\n")
        self.write(self.concepts / "cache-layer.md",
                   f"---\ntype: concept\nproject: {PROJECT}\nupdated: 2026-12-09T00:00:00Z\n---\n"
                   "# Cache Layer\n- the cache layer holds hot rows\n")
        self.write(self.decisions / "other-note.md",
                   "---\ntype: decision\nproject: another\n---\n# other\ncache decision for another project\n")

    def run_search(self, *argv, project=PROJECT):
        out, err = io.StringIO(), io.StringIO()
        rc = ms.run(list(argv) + ["--project", project], out=out, err=err)
        return rc, out.getvalue(), err.getvalue()

    def tree_state(self):
        return sorted((str(p.relative_to(self.vault)), p.stat().st_mtime_ns, p.stat().st_size)
                      for p in self.vault.rglob("*") if p.is_file())


class TestMatching(SearchBase):
    def test_finds_hub_session_concept_lines_with_file_and_line(self):
        self.seed()
        rc, out, _ = self.run_search("cache")
        self.assertEqual(rc, 0)
        self.assertIn("projects/srch.md:", out)
        self.assertIn("sessions/2026-12-01-srch.md:", out)
        self.assertIn("concepts/cache-layer.md:", out)
        self.assertIn("(searched 4 files)", out)

    def test_line_numbers_count_front_matter(self):
        self.seed()
        _, out, _ = self.run_search("hot rows")
        self.assertIn("concepts/cache-layer.md:7  ", out)  # 5 front-matter lines + heading + bullet

    def test_case_insensitive(self):
        self.seed()
        rc, out, _ = self.run_search("SQLITE")
        self.assertEqual(rc, 0)
        self.assertIn("chose sqlite", out)

    def test_all_words_must_share_a_line_by_default(self):
        self.seed()
        rc, out, _ = self.run_search("sqlite redis")       # no line has both: any-word retry
        self.assertEqual(rc, 0)
        self.assertIn("no line has all 2 words; showing lines with any of 'sqlite redis'", out)
        rc, out, _ = self.run_search("sqlite simple")      # one line has both: no retry
        self.assertEqual(rc, 0)
        self.assertNotIn("no line has all", out)
        self.assertNotIn(" of 2 words)", out)

    def test_any_mode_matches_either_word(self):
        self.seed()
        rc, out, _ = self.run_search("sqlite redis", "--any")
        self.assertEqual(rc, 0)
        self.assertIn("2 results", out)

    def test_front_matter_and_placeholders_do_not_match(self):
        self.seed()
        rc, _, _ = self.run_search("type:")
        self.assertEqual(rc, 1)
        rc, _, _ = self.run_search("none yet")
        self.assertEqual(rc, 1)


class TestScope(SearchBase):
    def test_exact_project_name_only(self):
        self.seed()
        self.write(self.sessions / f"2026-12-02-{PROJECT}.v2.md", "cache note from srch.v2\n")
        _, out, _ = self.run_search("cache")
        self.assertNotIn("srch.v2", out)

    def test_other_projects_notes_excluded_then_included(self):
        self.seed()
        _, out, _ = self.run_search("another")
        self.assertNotIn("other-note", out)
        rc, out, _ = self.run_search("another", "--all-projects")
        self.assertEqual(rc, 0)
        self.assertIn("decisions/other-note.md", out)

    def test_hub_linked_note_without_project_front_matter_is_included(self):
        self.seed()
        self.write(self.concepts / "cache-layer.md", "# Cache Layer\n- linked from hub, no front matter\n")
        rc, out, _ = self.run_search("linked from hub")
        self.assertEqual(rc, 0)

    def test_raw_sessions_and_history_never_searched(self):
        self.seed()
        self.write(self.sessions / "raw" / f"2026-12-01-{PROJECT}.md", "zzraw secret-ish text\n")
        self.write(self.projects / ".history" / f"{PROJECT}.20261201T000000000000Z.md", "zzhistory text\n")
        for word in ("zzraw", "zzhistory"):
            rc, _, _ = self.run_search(word, "--all-projects")
            self.assertEqual(rc, 1, word)


class TestRanking(SearchBase):
    def test_live_decision_before_hub_line_before_notes_before_sessions(self):
        self.seed()
        _, out, _ = self.run_search("cache")
        order = [ln.split()[1] for ln in out.splitlines() if ln.startswith("[")]
        self.assertEqual(order[0], "decision")
        self.assertLess(order.index("hub"), order.index("concept"))
        self.assertLess(order.index("concept"), order.index("session"))

    def test_replaced_decision_is_marked_and_last(self):
        self.seed()
        _, out, _ = self.run_search("cache")
        results = [ln for ln in out.splitlines() if ln.startswith("[")]
        self.assertIn("decision (replaced)", results[-1])
        self.assertIn("chose redis", results[-1])

    def test_newer_session_first(self):
        self.seed()
        _, out, _ = self.run_search("cache")
        self.assertLess(out.index("2026-12-05-srch"), out.index("2026-12-01-srch"))

    def test_more_words_matched_wins_in_any_mode(self):
        self.seed()
        self.write(self.sessions / f"2026-12-06-{PROJECT}.md", "alpha only\nalpha beta both\n")
        _, out, _ = self.run_search("alpha beta", "--any")
        first = [ln for ln in out.splitlines() if ln.startswith("[1]")][0]
        self.assertIn("alpha beta both", first)


class TestGeneratedDecisionNotes(SearchBase):
    def test_note_copied_from_a_hub_line_is_not_a_second_hit(self):
        self.seed()
        self.write(self.decisions / f"{PROJECT}-D3.md",
                   f"---\ntype: decision\nproject: {PROJECT}\nid: D3\nsource: hub-key-decisions\n---\n"
                   "# D3 · chose sqlite for the cache because it is simple\n")
        rc, out, _ = self.run_search("sqlite")
        self.assertEqual(rc, 0)
        self.assertIn("projects/srch.md:", out)
        self.assertNotIn(f"decisions/{PROJECT}-D3.md", out)

    def test_hand_written_decision_note_is_still_searched(self):
        self.seed()
        self.write(self.decisions / "adr-7.md",
                   f"---\ntype: decision\nproject: {PROJECT}\n---\n# ADR 7\nwe keep sqlite backups for 30 days\n")
        _, out, _ = self.run_search("backups")
        self.assertIn("decisions/adr-7.md:", out)


class TestWindows1252Hub(SearchBase):
    def test_decision_lines_in_a_1252_hub_are_recognised(self):
        # a hub written with the Windows default encoding: '·' is 0xB7, '—' is 0x97
        self.projects.joinpath(f"{PROJECT}.md").write_bytes(
            b"# srch\r\n\r\n## Key decisions\r\n- D2 \xb7 2026-12-14 \xb7 use postgres for orders \xb7 replaces D1\r\n"
            b"- ~~D1 \xb7 2026-12-10 \xb7 use sqlite for orders~~ \xb7 replaced by D2\r\n\r\n"
            b"## Recent sessions\r\n- [[sessions/a]] \x97 10:00\r\n"
        )
        rc, out, _ = self.run_search("orders")
        self.assertEqual(rc, 0)
        lines = [ln for ln in out.splitlines() if ln.startswith("[")]
        self.assertTrue(lines[0].startswith("[1] decision "), out)
        self.assertIn("D2 · 2026-12-14 · use postgres", lines[0])
        self.assertTrue(lines[1].startswith("[2] decision (replaced) "), out)


class TestLimitAndClip(SearchBase):
    def test_limit_and_exact_more_count(self):
        self.write(self.projects / f"{PROJECT}.md", "# srch\n")
        self.write(self.sessions / f"2026-12-01-{PROJECT}.md", "\n".join(f"hit number {i}" for i in range(12)) + "\n")
        rc, out, _ = self.run_search("hit", "--limit", "5")
        self.assertEqual(rc, 0)
        self.assertEqual(len([ln for ln in out.splitlines() if ln.startswith("[")]), 5)
        self.assertIn("(+7 more matches not shown; use --limit)", out)
        self.assertIn("12 results", out)

    def test_default_limit_is_8(self):
        self.write(self.projects / f"{PROJECT}.md", "# srch\n")
        self.write(self.sessions / f"2026-12-01-{PROJECT}.md", "\n".join(f"hit {i}" for i in range(10)) + "\n")
        _, out, _ = self.run_search("hit")
        self.assertEqual(len([ln for ln in out.splitlines() if ln.startswith("[")]), 8)
        self.assertIn("(+2 more matches", out)

    def test_no_more_line_when_everything_shown(self):
        self.seed()
        _, out, _ = self.run_search("sqlite")
        self.assertNotIn("more matches", out)

    def test_long_line_is_clipped(self):
        self.write(self.projects / f"{PROJECT}.md", "# srch\n")
        self.write(self.sessions / f"2026-12-01-{PROJECT}.md", "needle " + "x" * 600 + "\n")
        _, out, _ = self.run_search("needle")
        line = [ln for ln in out.splitlines() if ln.startswith("[1]")][0]
        self.assertLess(len(line), 260)
        self.assertTrue(line.endswith("..."))


class TestSecrets(SearchBase):
    def test_secret_in_old_note_is_masked_in_output(self):
        self.write(self.projects / f"{PROJECT}.md", "# srch\n")
        self.write(self.sessions / f"2026-12-01-{PROJECT}.md", f"deploy used key {FAKE_KEY} for the run\n")
        rc, out, _ = self.run_search("deploy")
        self.assertEqual(rc, 0)
        self.assertNotIn(FAKE_KEY, out)
        self.assertIn("[REDACTED:", out)

    def test_secret_in_query_is_not_echoed(self):
        self.seed()
        rc, out, _ = self.run_search(FAKE_KEY)
        self.assertEqual(rc, 1)
        self.assertNotIn(FAKE_KEY, out)

    def test_masker_missing_prints_nothing_and_exits_3(self):
        self.seed()
        with mock.patch.object(vc, "redact_text_checked", return_value=None):
            rc, out, err = self.run_search("cache")
        self.assertEqual(rc, 3)
        self.assertTrue(out.startswith("memory-search: could not check: secret masking is unavailable"))
        self.assertIn('(this is not the same as "no decisions")', out)
        self.assertNotIn("cache", out)                       # no result lines
        self.assertIn("UNAVAILABLE", err)
        self.assertNotIn("cache layer holds", err)


class TestUnavailableVsNoResults(SearchBase):
    def test_missing_vault_is_unavailable_not_no_results(self):
        with mock.patch.object(vc, "PROJECTS", self.vault / "nope1"), \
             mock.patch.object(vc, "SESSIONS", self.vault / "nope2"), \
             mock.patch.object(vc, "CONCEPTS", self.vault / "nope3"), \
             mock.patch.object(vc, "DECISIONS", self.vault / "nope4"):
            rc, out, err = self.run_search("cache")
        self.assertEqual(rc, 3)
        self.assertIn("UNAVAILABLE", err)
        self.assertIn("nothing was searched", err)
        self.assertNotIn("no results", out)

    def test_project_with_no_notes_is_unavailable(self):
        self.seed()
        rc, out, err = self.run_search("cache", project="typo-name")
        self.assertEqual(rc, 3)
        self.assertIn("no memory notes found for project 'typo-name'", err)

    def test_searched_but_nothing_matched_is_exit_1_and_says_how_many_files(self):
        self.seed()
        rc, out, err = self.run_search("zebra")
        self.assertEqual(rc, 1)
        self.assertIn("no results for 'zebra'", out)
        self.assertIn("searched 4 files", out)
        self.assertEqual(err, "")

    def test_unreadable_file_warns_but_results_still_print(self):
        self.seed()
        real = Path.read_bytes

        def flaky(self_path):
            if self_path.name == "2026-12-05-srch.md":
                raise PermissionError("locked")
            return real(self_path)

        with mock.patch.object(Path, "read_bytes", flaky):
            rc, out, _ = self.run_search("cache")
        self.assertEqual(rc, 0)
        self.assertIn("note: 1 file(s) could not be read", out)
        self.assertNotIn("2026-12-05-srch", out)

    def test_all_files_unreadable_is_unavailable(self):
        self.seed()
        with mock.patch.object(Path, "read_bytes", side_effect=PermissionError("locked")):
            rc, _, err = self.run_search("cache")
        self.assertEqual(rc, 3)
        self.assertIn("could not be read", err)

    def test_oversized_file_is_skipped_with_a_note(self):
        self.seed()
        self.write(self.sessions / f"2026-12-07-{PROJECT}.md", "cache " + "y" * (ms.MAX_FILE_BYTES + 10))
        rc, out, _ = self.run_search("cache")
        self.assertEqual(rc, 0)
        self.assertIn("over 512 KB were skipped", out)
        self.assertNotIn("2026-12-07", out)


class TestBadInput(SearchBase):
    def test_empty_query_exit_2(self):
        self.seed()
        rc, _, err = self.run_search("   ")
        self.assertEqual(rc, 2)
        self.assertIn("empty", err)

    def test_bad_limit_exit_2(self):
        self.seed()
        for bad in ("0", "-3", "abc"):
            with contextlib.redirect_stderr(io.StringIO()):
                rc, _, _ = self.run_search("cache", "--limit", bad)
            self.assertEqual(rc, 2, bad)


class TestReadOnly(SearchBase):
    def test_search_writes_nothing(self):
        self.seed()
        before = self.tree_state()
        self.run_search("cache")
        self.run_search("zebra")
        self.run_search("cache", "--all-projects")
        self.assertEqual(self.tree_state(), before)


class TestCliWithWindowsEncoding(SearchBase):
    def test_subprocess_with_cp1252_console_does_not_crash(self):
        home = Path(self._td.name) / "home"
        (home / "RavenVault" / "projects").mkdir(parents=True)
        (home / "RavenVault" / "sessions").mkdir()
        (home / "RavenVault" / "projects" / f"{PROJECT}.md").write_text("# srch\n- note · with a dot ✅ symbol\n", encoding="utf-8")
        env = dict(os.environ, USERPROFILE=str(home), HOME=str(home), PYTHONIOENCODING="cp1252")
        env.pop("PYTHONUTF8", None)
        res = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "memory" / "memory-search.py"), "symbol", "--project", PROJECT],
            capture_output=True, env=env, cwd=self._td.name,
        )
        self.assertEqual(res.returncode, 0, res.stderr.decode("cp1252", "replace"))
        self.assertIn(b"symbol", res.stdout)


class TestCardRule(unittest.TestCase):
    def test_card_rule_points_at_the_search_command(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "repo"
            (root / ".raven").mkdir(parents=True)
            (root / ".raven" / "manifest.json").write_text('{"project": "card-rule"}')
            projects = Path(td) / "projects"
            projects.mkdir()
            with mock.patch.object(vc, "PROJECTS", projects), mock.patch.object(vc, "ensure_dirs"):
                vc.ensure_project_hub("card-rule")
                vc.write_memory_card(root)
            text = (root / ".raven" / "memory" / "CARD.md").read_text(encoding="utf-8")
        self.assertIn("Do not read ~/RavenVault or knowledge-graph.json unless asked.", text)
        # H0: the card says once where its scripts are; "read-only" and the rest of
        # the detail moved to docs/MEMORY-VERBS.md.
        self.assertIn('memory-search.py "<words>"', text)
        self.assertIn(f'"{vc._card_scripts_dir()}/<script>"', text)
        self.assertIn("schema: 1", text)


class TestTopicsField(SearchBase):
    """H1: a hub line with '· topics: …' is still a decision (live or replaced) to search."""

    def test_lines_with_topics_keep_their_kind(self):
        self.write(self.projects / f"{PROJECT}.md",
                   "## Key decisions\n"
                   "- D2 · 2026-12-02 · round totals per line · topics: orders · src: ab12 · replaces D1\n"
                   "- ~~D1 · 2026-12-01 · round totals per order · topics: orders~~ · replaced by D2\n")
        rc, out, _ = self.run_search("round totals")
        self.assertEqual(rc, 0)
        lines = [ln for ln in out.splitlines() if ln.startswith("[")]
        self.assertTrue(lines[0].startswith("[1] decision projects/"), lines)
        self.assertIn("decision (replaced)", lines[-1])
        rc, out, _ = self.run_search("orders")       # the topic name is searchable text
        self.assertEqual(rc, 0)


class TestRelated(SearchBase):
    """H2: --related <path|topic> — decisions, proposals, concept and sessions for a topic."""

    def setUp(self):
        super().setUp()
        self.root = Path(self._td.name) / "repo"
        (self.root / "src" / "orders").mkdir(parents=True)
        (self.root / "setup.cfg").write_text("x\n")

    def seed_related(self, n_orders=3, secret=""):
        dec = "".join(f"- D{i} · 2026-12-{i:02d} · orders rule {i}{secret if i == n_orders else ''} · topics: orders\n"
                      for i in range(n_orders, 0, -1))
        self.write(self.projects / f"{PROJECT}.md",
                   "# hub\n\n## Key decisions\n"
                   "- D60 · 2026-12-20 · auth uses oauth · topics: auth\n"
                   "- D51 · 2026-12-19 · no topic one\n"
                   "- D50 · 2026-12-18 · no topic two · src: ab12\n"
                   + dec +
                   "- ~~D40 · 2026-11-01 · old orders rule · topics: orders~~ · replaced by D3\n"
                   "- hand typed rule\n\n"
                   "## Proposed decisions\n"
                   + "".join(f"- P{i} · 2026-12-1{i} · orders idea {i} · topics: orders · via: agent\n" for i in range(4, 0, -1))
                   + "- ~~P9 · 2026-12-01 · closed orders idea · topics: orders · via: agent~~ · rejected\n"
                   "- P8 · 2026-12-01 · auth idea · topics: auth · via: agent\n\n## Recent sessions\n- x\n")
        self.write(self.concepts / f"{PROJECT}-orders.md",
                   f"---\ntype: concept\nproject: {PROJECT}\ntopic: orders\nlast_seen: 2026-12-22\nfiles: 12\n---\n# orders\n")
        for date, rel in (("2026-12-01", "src/orders/a.py"), ("2026-12-02", "src/auth/login.py"),
                          ("2026-12-03", "src/orders/b.py")):
            self.write(self.sessions / f"{date}-{PROJECT}.md",
                       f"---\ntype: session\n---\n## Session Entry 10:00\n### Top files\n- `{self.root / rel}`\n\n### Other\n")

    def rel(self, *argv, project=PROJECT):
        out, err = io.StringIO(), io.StringIO()
        rc = ms.run(list(argv) + ["--project", project], root=self.root, out=out, err=err)
        return rc, out.getvalue(), err.getvalue()

    def test_path_gives_topic_decisions_proposals_concept_sessions(self):
        self.seed_related()
        before = self.tree_state()
        rc, out, err = self.rel("--related", "src/orders/totals.py")
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        self.assertEqual(lines[0], "topic: orders  (from src/orders/totals.py)")
        self.assertEqual(lines[1], "decisions (live)")
        self.assertEqual(lines[2:5], ["  D3  2026-12-03  orders rule 3", "  D2  2026-12-02  orders rule 2",
                                      "  D1  2026-12-01  orders rule 1"])
        self.assertIn("unconfirmed", lines)
        self.assertIn("  P4  2026-12-14  orders idea 4", lines)
        self.assertIn("  (+1 more)", lines)                         # 4 open, 3 shown; closed P9 not counted
        self.assertNotIn("closed orders idea", out)
        self.assertIn("concept   concepts/srch-orders.md  (12 files, last 2026-12-22)", lines)
        self.assertIn("sessions  2026-12-03, 2026-12-01  (wrote files in orders)", lines)
        self.assertIn("note: 3 live decisions have no topic; use a keyword search for those", lines)
        self.assertNotIn("auth", out)
        self.assertEqual(self.tree_state(), before)                   # writes nothing

    def test_bare_topic_and_case(self):
        self.seed_related()
        rc, out, _ = self.rel("--related", "Orders")
        self.assertEqual(rc, 0)
        self.assertEqual(out.splitlines()[0], "topic: orders")
        self.assertIn("  D3  2026-12-03  orders rule 3", out)

    def test_windows_absolute_path(self):
        self.seed_related()
        win = str(self.root / "src" / "orders" / "totals.py").replace("/", "\\")
        rc, out, _ = self.rel("--related", win)
        self.assertEqual(rc, 0)
        self.assertIn("(from src/orders/totals.py)", out)

    def test_path_with_no_topic_suggests_a_keyword_search(self):
        self.seed_related()
        rc, out, _ = self.rel("--related", "setup.cfg")
        self.assertEqual(rc, 1)
        self.assertIn('setup.cfg has no topic', out)
        self.assertIn('memory-search.py "setup.cfg"', out)

    def test_path_outside_the_project(self):
        self.seed_related()
        rc, out, _ = self.rel("--related", "C:\\elsewhere\\orders\\x.py")
        self.assertEqual(rc, 1)
        self.assertIn("is outside project", out)

    def test_unknown_topic_lists_this_projects_topics(self):
        self.seed_related()
        rc, out, _ = self.rel("--related", "zzzz")
        self.assertEqual(rc, 1)
        self.assertIn("unknown topic 'zzzz'; this project's topics: auth, orders", out)

    def test_known_topic_with_nothing_recorded_exits_1(self):
        self.seed_related()
        rc, out, _ = self.rel("--related", "deploy")               # a topics.py name
        self.assertEqual(rc, 1)
        self.assertIn("decisions (live): none with this topic", out)
        self.assertIn("concept   none yet", out)

    def test_missing_concept_note_is_fine(self):
        self.seed_related()
        rc, out, _ = self.rel("--related", "auth")
        self.assertEqual(rc, 0)
        self.assertIn("  D60  2026-12-20  auth uses oauth", out)
        self.assertIn("concept   none yet", out)
        self.assertIn("sessions  2026-12-02", out)

    def test_replaced_hidden_unless_all(self):
        self.seed_related()
        _, out, _ = self.rel("--related", "orders")
        self.assertNotIn("D40", out)
        rc, out, _ = self.rel("--related", "orders", "--all")
        self.assertEqual(rc, 0)
        self.assertIn("decisions (live and replaced)", out)
        self.assertIn("  ~~D40~~  2026-11-01  old orders rule (replaced by D3)", out)
        lines = out.splitlines()
        self.assertLess(lines.index("  D1  2026-12-01  orders rule 1"),
                        lines.index("  ~~D40~~  2026-11-01  old orders rule (replaced by D3)"))

    def test_decision_limit_and_more_marker(self):
        self.seed_related(n_orders=11)
        _, out, _ = self.rel("--related", "orders")
        self.assertEqual(sum(1 for ln in out.splitlines() if re.match(r"^  D\d+  ", ln)), 11)
        self.assertNotIn("more; use --limit", out)
        _, out, _ = self.rel("--related", "orders", "--limit", "8")
        self.assertIn("  (+3 more; use --limit)", out)
        _, out, _ = self.rel("--related", "orders", "--limit", "20")
        self.assertNotIn("more; use --limit", out)

    def test_about_ranks_matching_old_decision_first(self):
        self.seed_related(n_orders=11)
        hub = self.projects / f"{PROJECT}.md"
        text = hub.read_text(encoding="utf-8").replace(
            "orders rule 2 · topics: orders", "cancelled orders are never hard-deleted · topics: orders")
        self.write(hub, text)
        _, out, _ = self.rel("--related", "orders", "--about", "hard-delete old cancelled orders", "--limit", "3")
        first = [ln for ln in out.splitlines() if re.match(r"^  D\d+  ", ln)][0]
        self.assertTrue(first.startswith("  D2  "), out)
        self.assertIn("[matches: hard, delete, cancelled, orders]", first)

    def test_about_without_related_is_refused(self):
        rc, _, err = self.rel("words", "--about", "x")
        self.assertEqual(rc, 2)
        self.assertIn("--about goes with --related", err)

    def test_sessions_limit(self):
        self.seed_related()
        for d in range(10, 17):
            self.write(self.sessions / f"2026-12-{d}-{PROJECT}.md",
                       f"## Session Entry\n### Top files\n- `{self.root / 'src/orders/z.py'}`\n")
        _, out, _ = self.rel("--related", "orders")
        self.assertIn("sessions  2026-12-16, 2026-12-15, 2026-12-14, 2026-12-13, 2026-12-12 (+4 more)", out)

    def test_secret_in_a_decision_is_masked(self):
        self.seed_related(secret=" key sk-" + "A" * 24)
        rc, out, _ = self.rel("--related", "orders")
        self.assertEqual(rc, 0)
        self.assertNotIn("sk-" + "A" * 24, out)
        self.assertIn("[REDACTED", out)

    def test_no_masker_prints_nothing(self):
        self.seed_related()
        with mock.patch.object(vc, "_load_redactor", return_value=None):
            rc, out, err = self.rel("--related", "orders")
        self.assertEqual(rc, 3)
        self.assertIn("could not check: secret masking is unavailable", out)
        self.assertNotIn("orders rule", out)
        self.assertIn("UNAVAILABLE", err)

    def test_no_notes_for_the_project_is_unavailable(self):
        rc, out, err = self.rel("--related", "orders", project="nobody")
        self.assertEqual(rc, 3)
        self.assertIn('could not check: no memory notes found for project \'nobody\'', out)
        self.assertIn('(this is not the same as "no decisions")', out)
        self.assertIn("no memory notes found for project 'nobody'", err)

    def test_bad_input_exits_2(self):
        self.seed_related()
        for argv in (("--related", " "), ("words", "--related", "orders"), ("--related", "orders", "--any"),
                     ("--related", "orders", "--all-projects"), ("cache", "--all")):
            rc, _, _ = self.rel(*argv)
            self.assertEqual(rc, 2, argv)


class TestAnyWordRetry(SearchBase):
    """A plain search with no all-words line retries once with any meaningful word."""

    def hub(self, extra=""):
        self.write(self.projects / f"{PROJECT}.md",
                   "## Key decisions\n"
                   "- D4 · 2026-12-04 · Prices are stored as integer cents everywhere; no floats for money.\n"
                   "- D3 · 2026-12-03 · Money helpers return Decimal, never float\n"
                   "- D2 · 2026-12-02 · Tests use fixtures\n" + extra)

    def test_retry_finds_lines_and_labels_them(self):
        self.hub()
        rc, out, _ = self.run_search("How should money be stored in this project?")
        self.assertEqual(rc, 0)
        lines = out.splitlines()
        self.assertEqual(lines[0], "memory-search: no line has all 8 words; showing lines with any of "
                                   "'money stored' (skipped common or short words: how, should, be, in, "
                                   "this, project?)")
        self.assertIn("results with any of those words", lines[1])
        self.assertTrue(lines[2].startswith("[1] decision ") and lines[2].endswith("(2 of 2 words)"), lines[2])
        self.assertIn("Prices are stored as integer cents", lines[2])   # both words rank first
        self.assertIn("(1 of 2 words)", out)
        self.assertNotIn("fixtures", out)

    def test_only_stop_and_short_words_means_no_retry(self):
        self.hub()
        rc, out, _ = self.run_search("how is it to be", )
        self.assertEqual(rc, 1)
        self.assertIn("no results for 'how is it to be'", out)
        self.assertNotIn("also tried", out)

    def test_retry_with_nothing_found_exits_1_and_says_what_it_tried(self):
        self.hub()
        rc, out, _ = self.run_search("zebra giraffe")
        self.assertEqual(rc, 1)
        self.assertIn("(also tried any of: zebra giraffe)", out)

    def test_one_word_query_is_not_retried(self):
        self.hub()
        rc, out, _ = self.run_search("zebra")
        self.assertEqual(rc, 1)
        self.assertNotIn("also tried", out)

    def test_any_mode_is_unchanged(self):
        self.hub()
        rc, out, _ = self.run_search("money zebra", "--any")
        self.assertEqual(rc, 0)
        self.assertNotIn("no line has all", out)
        self.assertNotIn(" words)", out)

    def test_retry_results_are_masked(self):
        self.hub("- D1 · 2026-12-01 · money key sk-" + "A" * 24 + "\n")
        rc, out, _ = self.run_search("money zebra")
        self.assertEqual(rc, 0)
        self.assertNotIn("sk-" + "A" * 24, out)
        self.assertIn("[REDACTED", out)

    def test_retry_terms_helper(self):
        self.assertEqual(ms.retry_terms("How should money be stored in this project?"), ["money", "stored"])
        self.assertEqual(ms.retry_terms("the a of"), [])
        self.assertEqual(ms.retry_terms("db id api"), ["api"])           # under 3 characters dropped


if __name__ == "__main__":
    unittest.main()
