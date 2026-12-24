#!/usr/bin/env python3
"""Memory card: schema, atomic write, no graph, rotation isolated."""
from __future__ import annotations

import contextlib
import json
import re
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
        # H0: one short line per rule; the details are in docs/MEMORY-VERBS.md.
        self.assertIn('decision.py propose "<sentence>" --asked', text)
        self.assertIn("ask: Record as decision (topics: <area>, if set) / Change wording (or topic) / Drop it", text)
        self.assertIn("--asked [--topic <area>]", text)
        self.assertIn("Never record a decision without the user's yes", text)
        self.assertIn("Yes: confirm P<n>", text)
        self.assertIn("confirm P<n> --supersedes D<n>", text)
        self.assertIn("reject P<n>", text)
        # look up decisions the full lines miss; the hub holds them, not the settings file
        self.assertIn("Before answering about or editing an area: memory-search.py --related <file or topic>",
                      text)
        self.assertIn('decision.py show D<n> (or memory-search.py "<words>") for short or also-live lines', text)
        self.assertIn("Decisions are in the hub; .raven/decisions.json is settings.", text)
        self.assertNotIn("when asked", text)
        # The scripts folder, written once: the absolute path of the scripts next to the
        # card writer, so the names work in a project with no scripts/ folder (plugin-only).
        here = (ROOT / "scripts" / "memory").resolve().as_posix()
        self.assertEqual(vc._card_scripts_dir(), here)
        self.assertIn(f'- Run each script named on this card as {vc.CARD_PYTHON} "{here}/<script>" '
                      "(not ./scripts).", text)
        self.assertNotIn("\\", here)
        self.assertNotIn("CLAUDE_PLUGIN_ROOT", text)
        self.assertNotIn("superseded", text)
        rules = text[text.index("## Agent rules"):].rstrip()
        # about 1,250 before H0; the path adds its length; H3's related check adds about 210
        # + the open-questions clause and --supersedes D<n>[,D<m>] (branch fixes)
        self.assertLess(len(rules) - len(here), 1320)
        # the Scripts line comes before the first rule that names a script
        self.assertLess(rules.index("Run each script"), rules.index("decision.py show"))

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


# ── Stage H0: every live decision is on the card (full, short, by id, counted) ──
D_BUDGET, Q_BUDGET = vc.CARD_DECISIONS_TOKENS, vc.CARD_QUESTIONS_TOKENS


def _date(i: int) -> str:
    """A distinct date per i; a larger i is newer."""
    base = __import__("datetime").date(2020, 1, 1)
    return (base + __import__("datetime").timedelta(days=i)).isoformat()


def dated(n: int, text) -> list[str]:
    """n decisions D1..Dn, newest (Dn) first, which is also their rank order."""
    return [f"D{i} · {_date(i)} · {text(i)}" for i in range(n, 0, -1)]


def medium(i):
    return f"decision {i}: order totals round half-up to 2 places per line, before tax, as finance asked"


def qform(x: str) -> str:
    """A question as the hub (and the card) has it: '[ ] text' unless already ticked."""
    x = x.strip()
    return x if x.startswith("[") else f"[ ] {x}"


def hub(decisions=(), questions=(), heading="Key decisions", extra="") -> str:
    q = "".join(f"- {qform(x)}\n" for x in questions)
    d = "".join(f"- {x.strip()}\n" for x in decisions)
    return f"# hub\n\n## Open questions\n{q}\n## {heading}\n{d}{extra}\n## Recent sessions\n- s\n"


class CardRun:
    """Write a card from a synthetic hub in a temp vault (never ~/RavenVault)."""

    def __init__(self, hub_body, *, settings=None, raw: bytes = None, show_ok=None, hub_file=True):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "repo"
            (root / ".raven").mkdir(parents=True)
            (root / ".raven" / "manifest.json").write_text('{"project": "h0"}', encoding="utf-8")
            if settings is not None:
                (root / ".raven" / "decisions.json").write_text(settings, encoding="utf-8")
            hubs = Path(td) / "hubs"
            hubs.mkdir()
            if hub_file:
                if raw is not None:
                    (hubs / "h0.md").write_bytes(raw)
                else:
                    (hubs / "h0.md").write_text(hub_body, encoding="utf-8")
            patches = [mock.patch.object(vc, "PROJECTS", hubs)]
            if show_ok is not None:
                patches.append(mock.patch.object(vc, "_decision_show_supported", return_value=show_ok))
            with contextlib.ExitStack() as st:
                for pt in patches:
                    st.enter_context(pt)
                self.text = vc.write_memory_card(root).read_text(encoding="utf-8")

    def block(self, heading):
        t = self.text
        start = t.index(f"## {heading}\n") + len(heading) + 4
        end = t.index("\n\n", start)
        return t[start:end].split("\n")


_COUNT_RE = re.compile(
    r"^(\d+) (live|open)(?:, all in full|: (\d+) in full(?:, (\d+) shortened)?"
    r"(?:, (\d+) as hints)?(?:, (\d+) by id)?(?:, (\d+) older not listed)?"
    r"(?:, (\d+) (?:hand-typed )?not shown)?)"
)
_ID_HEAD = re.compile(r"^D\d+ · \d{4}-")


def parse_list(lines):
    """Split a card list into its tiers."""
    if lines == ["- (none)"]:
        return None
    m = _COUNT_RE.match(lines[0])
    assert m, lines[0]
    n = int(m.group(1))
    if m.group(3) is None:
        count = dict(n=n, full=n, short=0, hints=0, ids=0, older=0, hidden=0)
    else:
        g = [int(x or 0) for x in m.groups()[2:]]
        count = dict(n=n, full=g[0], short=g[1], hints=g[2], ids=g[3], older=g[4], hidden=g[5])
    out = dict(count=count, shown=[], hints=[], ids=[], older=0, counted=0)
    for ln in lines[1:]:
        if ln.startswith("- also live, id only: "):
            out["ids"] += [x.strip() for x in ln[len("- also live, id only: "):].split(",")]
        elif ln.startswith("- also live: "):
            for e in ln[len("- also live: "):].split(" · "):
                did, _, hint = e.partition(" ")
                out["hints"].append((did, hint))
        elif re.match(r"^- and (\d+) older", ln):
            out["older"] = int(re.match(r"^- and (\d+) older", ln).group(1))
        elif re.match(r"^- \+(\d+) hand-typed", ln) or re.match(r"^- \(\+(\d+) more open questions", ln):
            out["counted"] = int(re.search(r"\+(\d+)", ln).group(1))
        else:
            assert ln.startswith("- "), ln
            out["shown"].append(ln[2:])
    return out


def _is_prefix_form(shown: str, item: str) -> bool:
    """shown is item itself, or a cut of it ending in '…' / '… (decision.py show D<n>)'."""
    if shown == item:
        return True
    for mark in (" … (decision.py show ", "…"):
        if mark in shown:
            head = shown[: shown.index(mark)].rstrip()
            return bool(head) and item.startswith(head)
    return False


def _words(text: str) -> set:
    return {w.strip(".,;:!?()\"'").lower() for w in text.split()}


class TestCardTiersH0(unittest.TestCase):
    """Rules that hold for any hub shape, checked on synthetic hubs."""

    def check(self, ranked, card: CardRun, heading="Open decisions", *, budget=None):
        """Every ranked item is in exactly one tier, in rank order, and the count matches."""
        lines = card.block(heading)
        ranked = [qform(r) if heading == "Open questions" else r.strip() for r in ranked]
        if not ranked:
            self.assertEqual(lines, ["- (none)"])
            return None
        got = parse_list(lines)
        count, shown = got["count"], got["shown"]
        self.assertEqual(count["n"], len(ranked))
        a, b = count["full"], count["short"]
        self.assertEqual(len(shown), a + b)
        self.assertGreaterEqual(a, 1)                       # the newest is always in full
        for i, s in enumerate(shown):                       # rank order, prefix of its own item
            self.assertTrue(_is_prefix_form(s, ranked[i]), (i, s[:60], ranked[i][:60]))
        for i, s in enumerate(shown[:a]):                   # full: whole, or cut only past ~250 tokens
            if s != ranked[i]:
                self.assertGreaterEqual(vc.card_tokens(ranked[i]), vc.CARD_FULL_LINE_TOKENS)
                self.assertGreaterEqual(vc.card_tokens(s), vc.CARD_FULL_LINE_TOKENS - 5)
        for s in shown[a:]:                                 # short: about 25 tokens
            self.assertLessEqual(vc.card_tokens(s), vc.CARD_SHORT_LINE_TOKENS)
        rest = ranked[a + b:]
        rest_id = [r for r in rest if _ID_HEAD.match(r)]
        rest_hand = [r for r in rest if not _ID_HEAD.match(r)]
        listed = [d for d, _ in got["hints"]] + got["ids"]
        self.assertEqual(listed, [r.split(" · ")[0] for r in rest_id][: len(listed)])  # rank order
        self.assertLessEqual(len(listed), vc.CARD_ID_LINE_MAX)
        for (did, hint), item in zip(got["hints"], rest_id):  # every hint: a few words of its own text
            self.assertTrue(hint, did)
            self.assertLessEqual(vc.card_tokens(hint), vc.CARD_HINT_TOKENS)
            for w in _words(hint):
                self.assertIn(w, item.lower(), (hint, item[:80]))
        self.assertEqual(got["older"], len(rest_id) - len(listed))
        self.assertEqual((count["hints"], count["ids"], count["older"]),
                         (len(got["hints"]), len(got["ids"]), got["older"]))
        self.assertEqual(got["counted"], len(rest_hand))   # hand-typed never by id
        self.assertEqual(count["hidden"], len(rest_hand))
        self.assertEqual(a + b + len(listed) + got["older"] + len(rest_hand), len(ranked))
        if b == 0 and not rest:
            self.assertTrue(lines[0].endswith("all in full"))
        if budget and a > 1:                                # every list line counts toward the budget
            self.assertLessEqual(sum(vc._line_tokens(ln) for ln in lines), budget)
        return dict(full=a, short=b, hints=len(got["hints"]), bare=len(got["ids"]),
                    ids=len(rest_id), hand=len(rest_hand), older=got["older"], lines=lines)

    # ── project shapes ──
    def test_no_hub_gives_none(self):
        card = CardRun("", hub_file=False)
        self.assertEqual(card.block("Open decisions"), ["- (none)"])
        self.assertEqual(card.block("Open questions"), ["- (none)"])
        here = (ROOT / "scripts" / "memory").resolve().as_posix()
        self.assertLess(len(card.text) - len(here), 1540)  # without the path; pre-H0 ~1,470

    def test_five_short_all_in_full(self):
        ranked = dated(5, lambda i: f"use tool {i}")
        card = CardRun(hub(ranked, ["ship it?"]))
        got = self.check(ranked, card, budget=D_BUDGET + Q_BUDGET)
        self.assertEqual(got["lines"][0], "5 live, all in full")
        self.assertEqual(got["lines"][1:], [f"- {r}" for r in ranked])
        self.assertNotIn("…", card.text.split("## Agent rules")[0])
        self.assertNotIn("also live", card.text)

    def test_three_very_long_decisions(self):
        ranked = dated(3, lambda i: f"long decision {i} " + "because the vendor contract says so " * 60)
        card = CardRun(hub(ranked))
        got = self.check(ranked, card, budget=D_BUDGET + Q_BUDGET)
        first = card.block("Open decisions")[1]
        self.assertTrue(first.endswith(" … (decision.py show D3)"), first[-40:])
        self.assertEqual(got["ids"] + got["full"] + got["short"], 3)

    def test_thirty_medium_decisions_all_reach_the_card(self):
        ranked = dated(30, medium)
        questions = [f"question {i}: should the export include archived rows?" for i in range(6)]
        card = CardRun(hub(ranked, questions))
        got = self.check(ranked, card, budget=D_BUDGET + Q_BUDGET)
        self.assertGreater(got["full"], 1)
        self.check(questions, card, "Open questions", budget=D_BUDGET + Q_BUDGET)

    def test_three_hundred_decisions(self):
        ranked = dated(300, medium)
        card = CardRun(hub(ranked, ["q?"]))
        got = self.check(ranked, card, budget=D_BUDGET + Q_BUDGET)
        self.assertEqual(got["hints"], vc.CARD_ID_LINE_MAX)   # every listed decision gets a hint
        self.assertEqual(got["bare"], 0)
        self.assertGreater(got["older"], 0)
        self.assertIn("older (decision.py show --all)", card.text)
        self.assertLess(vc.card_tokens(card.text), 2200)

    def test_hand_typed_only_are_never_listed_by_id(self):
        ranked = [f"hand typed rule {i}: " + "keep the importer idempotent and retry-safe " * 2
                  for i in range(80)]
        card = CardRun(hub(ranked))
        got = self.check(ranked, card, budget=D_BUDGET + Q_BUDGET)
        self.assertEqual(got["ids"], 0)
        self.assertNotIn("also live", card.text)
        self.assertGreater(got["hand"], 0)
        self.assertIn(f"- +{got['hand']} hand-typed decisions without ids", card.text)

    def test_mixed_dated_and_hand_typed(self):
        ranked = dated(120, medium) + [f"hand typed {i} " + "x" * 90 for i in range(20)]
        card = CardRun(hub(list(reversed(ranked[:60])) + ranked[60:]))  # file order differs
        self.check(ranked, card, budget=D_BUDGET + Q_BUDGET)

    def test_cjk_decisions_stay_about_the_same_token_size(self):
        ranked = dated(60, lambda i: f"第{i}条决定：订单金额按行四舍五入到两位小数，在计税之前处理，财务部门要求如此执行")
        card = CardRun(hub(ranked))
        got = self.check(ranked, card, budget=D_BUDGET + Q_BUDGET)
        block_chars = sum(len(x) for x in got["lines"])
        ascii_card = CardRun(hub(dated(60, medium)))
        ascii_chars = sum(len(x) for x in ascii_card.block("Open decisions"))
        self.assertLess(block_chars, ascii_chars)     # fewer characters for the same tokens

    def test_older_decisions_heading(self):
        ranked = dated(12, medium)
        card = CardRun(hub(ranked, heading="Decisions"))
        self.check(ranked, card, budget=D_BUDGET + Q_BUDGET)

    def test_cp1252_hub(self):
        ranked = dated(25, lambda i: f"café {i} keeps the naïve rounding rule for invoices and receipts")
        raw = hub(ranked).encode("cp1252")
        card = CardRun("", raw=raw)
        self.check(ranked, card, budget=D_BUDGET + Q_BUDGET)
        self.assertIn("café 25", card.text)

    def test_no_questions_gives_decisions_the_spare_room(self):
        ranked = dated(40, medium)
        alone = self.check(ranked, CardRun(hub(ranked)), budget=D_BUDGET + Q_BUDGET)
        many_q = [f"open question {i} " + "about the export format and archived rows " * 2 for i in range(30)]
        crowded = self.check(ranked, CardRun(hub(ranked, many_q)), budget=D_BUDGET + Q_BUDGET)
        self.assertGreater(alone["full"] + alone["short"], crowded["full"] + crowded["short"])
        # decisions alone may use more than their own budget (the questions' share)
        self.assertGreater(sum(vc._line_tokens(ln) for ln in alone["lines"]), D_BUDGET)

    def test_few_decisions_give_questions_the_spare_room(self):
        questions = [f"question {i} " + "should the nightly export include drafts " * 2 for i in range(40)]
        alone = self.check(questions, CardRun(hub(dated(1, medium), questions)), "Open questions")
        q_lines = alone["lines"]
        self.assertGreater(sum(vc._line_tokens(ln) for ln in q_lines), Q_BUDGET)
        self.assertTrue(q_lines[-1].startswith("- (+") or alone["full"] + alone["short"] == 40)

    def test_questions_tail_counts_the_rest_and_hints_search(self):
        questions = [f"question {i} " + "about the nightly export and archived rows " * 3 for i in range(120)]
        card = CardRun(hub(dated(30, medium), questions))
        got = self.check(questions, card, "Open questions", budget=D_BUDGET + Q_BUDGET)
        hidden = 120 - got["full"] - got["short"]
        self.assertGreater(hidden, 0)
        self.assertEqual(card.block("Open questions")[-1],
                         f'- (+{hidden} more open questions in the hub; search with memory-search.py "<words>")')

    def test_combined_budget_holds_for_both_lists(self):
        for n in (0, 1, 7, 30, 75, 300):
            ranked = dated(n, medium)
            qs = [f"q{i} " + "y" * 120 for i in range(n // 2)]
            card = CardRun(hub(ranked, qs))
            spent = sum(vc._line_tokens(ln) for h in ("Open decisions", "Open questions")
                        for ln in card.block(h))  # hint lines count too
            self.assertLessEqual(spent, D_BUDGET + Q_BUDGET + 10, n)

    def test_replaced_and_answered_stay_hidden(self):
        live = dated(50, medium)
        struck = [f"~~D{i} · 2019-01-01 · old {i}~~ · replaced by D1" for i in range(100, 160)]
        card = CardRun(hub(live[:25] + struck + live[25:], ["[x] answered", "still open?"]))
        self.check(live, card, budget=D_BUDGET + Q_BUDGET)
        self.assertNotIn("~~", card.text)
        self.assertNotIn("D100", card.text)
        self.assertNotIn("[x] answered", card.text)
        self.assertNotIn("- [ ] [x]", card.text)

    def test_more_than_forty_bullets_are_all_read(self):
        struck = [f"~~D{i} · 2019-01-01 · old~~ · replaced by D1" for i in range(200, 260)]
        live = dated(5, medium)
        card = CardRun(hub(struck + live))  # live ones sit below 60 struck lines
        self.check(live, card)

    def test_secret_in_a_decision_that_would_be_id_only_blocks_the_card(self):
        ranked = dated(300, medium)
        ranked[-1] = ranked[-1] + " key sk-" + "A" * 24
        with mock.patch("sys.stderr"), self.assertRaises(vc.CardWriteBlocked):
            CardRun(hub(ranked))

    def test_secret_past_the_full_line_cut_blocks_the_card(self):
        long_line = "D1 · 2026-01-01 · " + "p " * 700 + "sk-" + "A" * 24
        with mock.patch("sys.stderr"), self.assertRaises(vc.CardWriteBlocked):
            CardRun(hub([long_line]))

    # ── hints (the id tier carries a few words of each decision) ──
    SHOP = [
        "Logs keep 30 days of application logs and 1 year of audit logs.",
        "Rate limiting is 60 requests per minute per API key, 600 for partners.",
        "Order status changes are written to an append-only history table so support can see "
        "who changed what and when; corrections add a new row.",
        "Feature flags live in the database, not in environment variables.",
        "Cancelled orders are kept for 90 days, then archived to cold storage.",
        "Prices are stored as integer cents everywhere; no floats for money.",
        "Order totals are rounded per line item, not per order.",
    ]

    def shop(self, n):
        return dated(n, lambda i: self.SHOP[i % len(self.SHOP)] + f" (rule {i})")

    def test_every_decision_beyond_full_and_short_gets_a_hint_while_it_fits(self):
        for n in (33, 120, 300):
            ranked = self.shop(n)
            for d_tok, q_tok in ((250, 50), (300, 75), (600, 100), (1000, 375)):
                room = d_tok + q_tok  # no questions: their room goes to decisions
                card = CardRun(hub(ranked), settings=json.dumps(
                    {"card_decisions_tokens": d_tok, "card_questions_tokens": q_tok}))
                got = self.check(ranked, card, budget=room)
                self.assertLessEqual(sum(vc._line_tokens(ln) for ln in got["lines"]), room)
                listed = got["hints"] + got["bare"]
                self.assertEqual(got["full"] + got["short"] + listed + got["older"], n)
                if n == 33 or d_tok == 1000:  # room enough for a hint each: no bare ids
                    self.assertEqual(got["bare"], 0, (n, d_tok))
                    self.assertEqual(got["older"], max(0, n - got["full"] - got["short"]
                                                       - vc.CARD_ID_LINE_MAX), (n, d_tok))
                if got["bare"]:  # last resort: only once every hint is at its smallest
                    hints = parse_list(got["lines"])["hints"]
                    self.assertTrue(all(vc.card_tokens(h) <= vc.CARD_HINT_MIN_TOKENS
                                        for _, h in hints), (n, d_tok))

    def test_all_in_full_means_no_hints(self):
        ranked = self.shop(12)
        card = CardRun(hub(ranked), settings='{"card_decisions_tokens": 900}')
        got = self.check(ranked, card)
        self.assertEqual(got["lines"][0], "12 live, all in full")
        self.assertNotIn("also live", card.text)

    def test_hint_is_the_start_of_the_text_without_filler(self):
        hint = vc._decision_hint("D4 · 2026-01-01 · Prices are stored as integer cents everywhere; no floats.")
        self.assertEqual(hint, "Prices stored integer cents")
        self.assertEqual(vc._decision_hint("D7 · 2026-01-01 · Cancelled orders are kept for 90 days.", 8),
                         "Cancelled orders kept 90 days")
        self.assertEqual(vc._decision_hint("D2 · 2026-01-01 · Postgres · src: abc1234"), "Postgres")
        self.assertLessEqual(vc.card_tokens(vc._decision_hint("D1 · 2026-01-01 · " + "决" * 40)),
                             vc.CARD_HINT_TOKENS)

    def test_hints_shrink_before_any_decision_loses_its_hint(self):
        ranked = self.shop(33)
        roomy = CardRun(hub(ranked), settings='{"card_decisions_tokens": 600, "card_questions_tokens": 0}')
        tight = CardRun(hub(ranked), settings='{"card_decisions_tokens": 260, "card_questions_tokens": 0}')
        h_roomy = parse_list(roomy.block("Open decisions"))["hints"]
        h_tight = parse_list(tight.block("Open decisions"))["hints"]
        self.assertTrue(h_tight)
        longest = lambda hs: max(vc.card_tokens(h) for _, h in hs)  # noqa: E731
        self.assertLessEqual(longest(h_tight), longest(h_roomy))
        self.assertGreaterEqual(min(vc.card_tokens(h) for _, h in h_tight), 1)

    def test_a_secret_at_the_start_of_a_hinted_decision_blocks_the_card(self):
        ranked = self.shop(60)  # D20 sits in the hint tier; its hint would start with the key
        ranked[40] = re.sub(r"^(D\d+ · \d{4}-\d{2}-\d{2} · )", r"\1sk-" + "A" * 24 + " ", ranked[40])
        with mock.patch("sys.stderr"), self.assertRaises(vc.CardWriteBlocked):
            CardRun(hub(ranked))
        self.assertTrue(ranked[40].split(" · ")[2].startswith("sk-"))

    def test_bare_ids_and_older_only_when_hints_cannot_fit(self):
        ranked = self.shop(120)
        card = CardRun(hub(ranked), settings='{"card_decisions_tokens": 120, "card_questions_tokens": 0}')
        got = self.check(ranked, card)
        self.assertGreater(got["bare"] + got["older"], 0)
        self.assertEqual(got["full"] + got["short"] + got["hints"] + got["bare"] + got["older"], 120)

    # ── H1: topics on hub lines ──
    def test_full_lines_show_topics_short_lines_and_hints_do_not(self):
        ranked = dated(300, lambda i: medium(i) + " · topics: orders, api · src: ab12")
        card = CardRun(hub(ranked))
        got = self.check(ranked, card, budget=D_BUDGET + Q_BUDGET)
        lines = card.block("Open decisions")
        self.assertIn("· topics: orders, api", lines[1])          # full line, on purpose
        listed = parse_list(lines)
        for s in listed["shown"][got["full"]:]:                     # short lines
            self.assertNotIn("topics", s)
        for _, hint in listed["hints"]:
            self.assertNotIn("topics", hint)
        self.assertGreater(got["hints"], 0)

    # ── H3: the related check, folded into the lookup rule ──
    def _rules(self, settings=None, related_ok=True):
        with mock.patch.object(vc, "_search_related_supported", return_value=related_ok):
            text = CardRun(hub(dated(3, medium)), settings=settings).text
        return text[text.index("## Agent rules"):].rstrip()

    def test_related_check_is_part_of_the_lookup_rule(self):
        rules = self._rules()
        line = [ln for ln in rules.splitlines() if ln.startswith("- Before answering")]
        self.assertEqual(len(line), 1)                           # one rule, not two
        self.assertIn("decision.py show D<n>", line[0])
        # questions too, not only edits
        self.assertIn("Before answering about or editing an area: memory-search.py --related <file or topic> --about \"<request words>\" "
                      "(e.g. --related orders) once per topic per session", line[0])
        self.assertIn('(exit 3 = could not check, not "none")', line[0])
        self.assertIn("Against a live decision? Name it, ask before editing "
                      "(keep it / replace D<n> / change the request)", line[0])
        self.assertIn("Only related? Mention it.", line[0])

    def test_related_off_removes_only_the_related_part(self):
        for setting in ('{"related": "off"}', '{"related": "OFF", "auto": "propose"}'):
            rules = self._rules(settings=setting)
            self.assertNotIn("--related", rules, setting)
            self.assertNotIn("ask before editing", rules)
            self.assertIn("decision.py show D<n>", rules)        # the H0 lookup stays
        self.assertIn("--related", self._rules(settings='{"related": "on"}'))
        self.assertIn("--related", self._rules(settings="not json"))

    def test_no_related_rule_when_the_script_lacks_it(self):
        rules = self._rules(related_ok=False)
        self.assertNotIn("--related", rules)
        self.assertIn("decision.py show D<n>", rules)

    def test_the_real_memory_search_has_related(self):
        self.assertTrue(vc._search_related_supported())

    def test_rules_size_with_and_without_the_related_part(self):
        here = vc._card_scripts_dir()
        on, off = self._rules(), self._rules(settings='{"related": "off"}')
        self.assertLess(len(off) - len(here), 980)
        self.assertLess(len(on) - len(here), 1320)
        self.assertLess(len(on) - len(off), 330)

    # ── settings ──
    def test_budgets_come_from_decisions_json(self):
        ranked = dated(30, medium)
        small = CardRun(hub(ranked), settings='{"card_decisions_tokens": 200, "card_questions_tokens": 50}')
        got = self.check(ranked, small, budget=250)
        self.assertGreater(got["ids"], 0)

    def test_zero_means_no_limit(self):
        ranked = dated(300, medium)
        card = CardRun(hub(ranked, ["q?"] * 3),
                       settings='{"card_decisions_tokens": 0, "card_questions_tokens": 0}')
        got = self.check(ranked, card)
        self.assertEqual((got["full"], got["short"], got["ids"]), (300, 0, 0))

    def test_bad_settings_fall_back_to_defaults(self):
        ranked = dated(300, medium)
        default = CardRun(hub(ranked)).block("Open decisions")[0]
        for bad in ('{"card_decisions_tokens": -5}', '{"card_decisions_tokens": "big"}',
                    '{"card_decisions_tokens": true}', "not json", "[]"):
            self.assertEqual(CardRun(hub(ranked), settings=bad).block("Open decisions")[0], default, bad)

    def test_tiny_budget_still_shows_the_newest_in_full(self):
        ranked = dated(10, medium)
        card = CardRun(hub(ranked), settings='{"card_decisions_tokens": 5, "card_questions_tokens": 1}')
        got = self.check(ranked, card)
        self.assertEqual(card.block("Open decisions")[1], f"- {ranked[0]}")
        self.assertEqual(got["full"] + got["ids"], 10)

    # ── show hints ──
    def test_show_is_mentioned_only_when_decision_py_has_it(self):
        ranked = dated(300, lambda i: medium(i) + " " + "z" * 900 if i == 300 else medium(i))
        with_show = CardRun(hub(ranked), show_ok=True).text
        without = CardRun(hub(ranked), show_ok=False).text
        self.assertIn("decision.py show D<n>", with_show)
        self.assertNotIn("decision.py show", without)
        self.assertIn('full text: in the hub; memory-search.py "<words>"', without)
        self.assertIn('and memory-search.py "<words>" for short or also-live lines', without)

    def test_the_real_decision_py_has_show(self):
        self.assertTrue(vc._decision_show_supported())

    def test_card_tokens_estimate(self):
        self.assertEqual(vc.card_tokens("abcd" * 10), 10)
        self.assertEqual(vc.card_tokens("决定" * 5), 10)
        self.assertEqual(vc.card_tokens(""), 0)
        cut = vc._clip_tokens("word " * 100, 25)
        self.assertLessEqual(vc.card_tokens(cut), 25)
        self.assertTrue(cut.endswith("…"))


if __name__ == "__main__":
    unittest.main()
