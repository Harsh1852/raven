#!/usr/bin/env python3
"""Memory card: schema, atomic write, no graph, rotation isolated."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "memory"))

import vault_common as vc  # noqa: E402


class TestMemoryCard(unittest.TestCase):
    def test_write_schema_and_no_graph(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".raven").mkdir()
            (root / ".raven" / "manifest.json").write_text(
                '{"project": "card-test"}', encoding="utf-8"
            )
            with mock.patch.object(vc, "PROJECTS", Path(td) / "hubs"):
                (vc.PROJECTS).mkdir()
                (vc.PROJECTS / "card-test.md").write_text(
                    "## Open questions\n- [ ] Should we ship the card?\n"
                    "## Key decisions\n- Use in-repo CARD.md\n"
                    "- ~~superseded old idea~~\n",
                    encoding="utf-8",
                )
                path = vc.write_memory_card(root, session_id="s1")
            text = path.read_text(encoding="utf-8")
            self.assertIn("schema: 1", text)
            self.assertIn("status: FRESH", text)
            self.assertIn("project: card-test", text)
            self.assertIn("Should we ship the card?", text)
            self.assertIn("Use in-repo CARD.md", text)
            self.assertNotIn("superseded", text)
            self.assertNotIn("knowledge-graph.json export", text)
            self.assertIn("Do not read ~/RavenVault or knowledge-graph.json unless asked.", text)
            self.assertTrue(path.exists())
            self.assertFalse(path.with_name("CARD.md.tmp").exists())

    def _card_for(self, hub_body: str) -> str:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".raven").mkdir()
            (root / ".raven" / "manifest.json").write_text(
                '{"project": "card-test"}', encoding="utf-8"
            )
            with mock.patch.object(vc, "PROJECTS", Path(td) / "hubs"):
                vc.PROJECTS.mkdir()
                # Default encoding on purpose: that is what the hub writers and
                # write_memory_card use for the hub (the card itself is UTF-8).
                (vc.PROJECTS / "card-test.md").write_text(hub_body)
                return vc.write_memory_card(root).read_text(encoding="utf-8")

    def test_none_markers_match_the_whole_bullet_only(self):
        text = self._card_for(
            "## Open questions\n- [ ] (none yet)\n- n/a\n- [ ] keep plan/apply separate?\n"
            "- real question (none of them n/a)\n"
            "## Key decisions\n- (none yet)\n- (none)\n- N/A\n- keep plan/apply separate\n"
        )
        self.assertIn("- keep plan/apply separate\n", text)
        self.assertIn("keep plan/apply separate?", text)
        self.assertIn("real question (none of them n/a)", text)
        self.assertNotIn("(none yet)", text)
        self.assertNotIn("- (none)", text)
        self.assertNotIn("- n/a", text.lower())

    def test_all_placeholders_still_give_none(self):
        text = self._card_for(
            "## Open questions\n- [ ] (none yet)\n## Key decisions\n- (none yet)\n"
        )
        self.assertEqual(text.count("- (none)"), 2)

    def test_replaced_decisions_do_not_crowd_out_live_ones(self):
        struck = "".join(f"- ~~D{i} · old~~ · replaced by D99\n" for i in range(20, 8, -1))
        text = self._card_for(f"## Key decisions\n{struck}- D1 · 2026-01-01 · still live\n")
        self.assertIn("- D1 · 2026-01-01 · still live", text)
        self.assertNotIn("~~", text)

    def test_agent_rules_keep_vault_rule_and_name_decision_script(self):
        text = self._card_for("## Key decisions\n- x\n")
        self.assertIn("Do not read ~/RavenVault or knowledge-graph.json unless asked.", text)
        # Default: the agent proposes any decision it hears and asks the user in the same reply.
        self.assertIn("scripts/memory/decision.py propose", text)
        self.assertIn("Record as decision / Change wording / Drop it", text)
        self.assertIn("Never record a decision without the user's yes", text)
        self.assertIn("docs/MEMORY-VERBS.md", text)
        self.assertIn("To search past notes when asked:", text)
        self.assertIn('scripts/memory/memory-search.py "<words>"', text)
        # plugin-only projects have no scripts/ folder: both scripts get a fallback path
        self.assertIn("${CLAUDE_PLUGIN_ROOT}/scripts/memory/memory-search.py", text)
        self.assertIn("${CLAUDE_PLUGIN_ROOT}/scripts/memory/decision.py", text)
        self.assertNotIn("superseded", text)

    # ── Stage D: ranked, size-capped card ─────────────────────────────────────
    @staticmethod
    def _section(text: str, heading: str) -> list[str]:
        return vc.section_bullets(text, heading, 100)

    def test_decisions_rank_newest_first_whatever_the_file_order(self):
        text = self._card_for(
            "## Key decisions\n"
            "- hand typed, undated one\n"
            "- D1 · 2026-01-05 · old\n"
            "- D7 · 2026-03-01 · newest\n"
            "- D3 · 2026-03-01 · same day, lower id\n"
            "- D2 · 2026-02-10 · middle\n"
            "- another hand typed\n"
        )
        got = self._section(text, "Open decisions")
        self.assertEqual(
            got,
            [
                "D7 · 2026-03-01 · newest",
                "D3 · 2026-03-01 · same day, lower id",
                "D2 · 2026-02-10 · middle",
                "D1 · 2026-01-05 · old",
                "hand typed, undated one",   # undated: after dated, file order
                "another hand typed",
            ],
        )

    def test_hand_typed_only_decisions_keep_file_order(self):
        text = self._card_for("## Key decisions\n- first\n- second\n- third\n")
        self.assertEqual(self._section(text, "Open decisions"), ["first", "second", "third"])

    def test_replaced_decisions_stay_hidden_in_ranking(self):
        text = self._card_for(
            "## Key decisions\n- D3 · 2026-03-01 · new · replaces D1\n"
            "- ~~D1 · 2026-01-01 · old~~ · replaced by D3\n"
        )
        self.assertEqual(self._section(text, "Open decisions"), ["D3 · 2026-03-01 · new · replaces D1"])

    def test_answered_questions_are_hidden_open_ones_keep_file_order(self):
        text = self._card_for(
            "## Open questions\n- [x] already answered\n- [ ] first open\n"
            "- plain bullet question\n- [X] also answered\n- [ ] second open\n"
        )
        self.assertEqual(
            self._section(text, "Open questions"),
            ["[ ] first open", "plain bullet question", "[ ] second open"],
        )

    def test_many_answered_questions_do_not_hide_an_open_one(self):
        done = "".join(f"- [x] done {i}\n" for i in range(20))
        text = self._card_for(f"## Open questions\n{done}- [ ] still open\n")
        self.assertEqual(self._section(text, "Open questions"), ["[ ] still open"])

    def test_card_never_exceeds_the_cap_and_counts_what_it_left_out(self):
        decisions = "".join(
            f"- D{i} · 2026-01-{i:02d} · " + ("decision text " * 12).strip() + "\n"
            for i in range(1, 21)
        )
        questions = "".join(f"- [ ] open question number {i} " + "x" * 80 + "\n" for i in range(1, 21))
        text = self._card_for(f"## Open questions\n{questions}## Key decisions\n{decisions}")
        self.assertLessEqual(len(text), vc.CARD_MAX_CHARS)
        d = self._section(text, "Open decisions")
        q = self._section(text, "Open questions")
        self.assertTrue(d[0].startswith("D20 · "))            # newest first
        self.assertTrue(d[-1].startswith("(+"))               # marker last
        shown_d = len(d) - 1
        self.assertEqual(d[-1], f"(+{20 - shown_d} more not shown)")
        shown_q = len(q) - 1
        self.assertEqual(q[-1], f"(+{20 - shown_q} more not shown)")
        self.assertLessEqual(shown_d, vc.CARD_MAX_ITEMS)
        self.assertGreater(shown_d, 0)
        self.assertGreater(shown_q, 0)

    def test_no_marker_when_everything_fits(self):
        text = self._card_for("## Open questions\n- [ ] a\n## Key decisions\n- D1 · 2026-01-01 · b\n")
        self.assertNotIn("more not shown", text)
        self.assertLess(len(text), vc.CARD_MAX_CHARS)

    def test_one_long_item_is_clipped_but_keeps_its_id_and_date(self):
        long_line = "D4 · 2026-05-05 · " + "word " * 200
        text = self._card_for(f"## Key decisions\n- {long_line}\n- D3 · 2026-05-04 · short\n")
        d = self._section(text, "Open decisions")
        self.assertTrue(d[0].startswith("D4 · 2026-05-05 · word"))
        self.assertTrue(d[0].endswith("…"))
        self.assertLessEqual(len(d[0]), vc.CARD_ITEM_MAX_CHARS)
        self.assertEqual(d[1], "D3 · 2026-05-04 · short")

    def test_top_item_is_always_shown_even_with_a_tiny_budget(self):
        with mock.patch.object(vc, "CARD_MAX_CHARS", 10), mock.patch.object(vc, "CARD_MIN_LIST_ROOM", 100):
            text = self._card_for(
                "## Key decisions\n- D2 · 2026-02-02 · " + "z" * 200 + "\n- D1 · 2026-01-01 · older\n"
            )
        d = self._section(text, "Open decisions")
        self.assertTrue(d[0].startswith("D2 · 2026-02-02 · z"))
        self.assertTrue(d[0].endswith("…"))
        self.assertEqual(d[1], "(+1 more not shown)")

    def test_secret_cut_in_half_by_clipping_still_blocks_the_card(self):
        secret = "sk-" + "A" * 24
        padded = "D1 · 2026-01-01 · " + "p" * (vc.CARD_ITEM_MAX_CHARS - 22) + " " + secret
        with mock.patch("sys.stderr"):
            with self.assertRaises(vc.CardWriteBlocked):
                self._card_for(f"## Key decisions\n- {padded}\n")

    def test_header_and_schema_are_unchanged_by_ranking(self):
        text = self._card_for("## Key decisions\n- D1 · 2026-01-01 · a\n")
        head = text.splitlines()[:7]
        self.assertEqual(head[0], "schema: 1")
        self.assertEqual(head[1], "status: FRESH")
        self.assertTrue(head[2].startswith("written_at: "))
        self.assertEqual(head[3], f"stale_after_hours: {vc.CARD_STALE_AFTER_HOURS}")
        self.assertEqual(head[4], "project: card-test")

    def test_invalid_schema_rule_in_card(self):
        self.assertEqual(vc.CARD_SCHEMA, 1)

    def test_rotate_does_not_write_card(self):
        self.assertIsNone(vc.maybe_rotate_sessions())


if __name__ == "__main__":
    unittest.main()
