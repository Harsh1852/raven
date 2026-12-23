#!/usr/bin/env python3
"""Proposed decisions: decision_capture.py (spot), decision.py (propose/confirm/reject/expire),
and how proposals show on the card, in search and in the graph. Throwaway vault only."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for _d in ("scripts/memory", "scripts/dashboard", "scripts"):
    sys.path.insert(0, str(ROOT / _d))

import decision as dec  # noqa: E402
import decision_capture as cap  # noqa: E402
import vault_common as vc  # noqa: E402


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ms = _load("memory_search", "scripts/memory/memory-search.py")
hook = _load("memory_card_hook", "scripts/memory/memory-card-hook.py")
PROJECT = "shop"
TODAY = "2026-12-23"


class TestDetector(unittest.TestCase):
    YES = [
        "We decided to use Postgres for orders because we need transactions.",
        "Let's go with Redis for the session cache.",
        "we'll go with weekly releases on Tuesdays",
        "Use pnpm instead of npm in this repo.",
        "Decision: logs are kept 14 days.",
        "From now on, never push straight to main.",
        "We agreed to drop IE11 support.",
        "I've decided we keep the monolith for now",
        "We decided not to cache user profiles.",
        "We're switching to GitHub Actions from Jenkins.",
        "ok, going with option B over option A",
    ]
    NO = [
        "Should we use Postgres or MySQL?",
        "We haven't decided on the database yet.",
        "If we decide to use Redis, add a TTL.",
        "Maybe we go with Redis.",
        "They decided to rewrite it last year.",
        "use the decision.py script to record it",
        "Build the plan for the proposed decisions capture",
        "what happens when a proposed decision is seen?",
        "We are still deciding between options.",
        "Fix in raven-gbrain",
        "ok",
    ]

    def test_decision_wording(self):
        for s in self.YES:
            self.assertTrue(cap.is_decision(s), s)
        for s in self.NO:
            self.assertFalse(cap.is_decision(s), s)

    def test_only_the_users_own_words(self):
        prompt = (
            "<system-reminder>We decided to use X.</system-reminder>\n"
            "<pasted_content id=1>We decided to use Y.</pasted_content>\n"
            "> we decided to quote someone\n"
            "```\nlet's go with code in a fence\n```\n"
            "Thanks. Let's go with Postgres for orders."
        )
        self.assertEqual(cap.decisions_in(prompt), ["Let's go with Postgres for orders."])

    def test_user_prompts_skip_tool_results_meta_and_assistant(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td) / "t.jsonl"
            rows = [
                {"type": "user", "message": {"role": "user", "content": "first prompt"}},
                {"type": "user", "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "x", "content": "we decided to use a tool result"}]}},
                {"type": "user", "isMeta": True, "message": {"role": "user", "content": "we decided meta"}},
                {"type": "assistant", "message": {"role": "assistant", "content": "We decided to say this."}},
                {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "second"}]}},
            ]
            t.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n", encoding="utf-8")
            self.assertEqual(cap.user_prompts(t), ["first prompt", "second"])


class VaultBase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        base = Path(self._td.name)
        self.root = base / "repo"
        (self.root / ".raven").mkdir(parents=True)
        (self.root / ".raven" / "manifest.json").write_text(json.dumps({"project": PROJECT}))
        self.vault = base / "vault"
        self.projects, self.notes = self.vault / "projects", self.vault / "decisions"
        self.sessions, self.concepts = self.vault / "sessions", self.vault / "concepts"
        for d in (self.projects, self.sessions):
            d.mkdir(parents=True)
        for name, val in (("PROJECTS", self.projects), ("DECISIONS", self.notes),
                          ("SESSIONS", self.sessions), ("CONCEPTS", self.concepts)):
            p = mock.patch.object(vc, name, val)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(vc, "ensure_dirs")  # never touch the real ~/RavenVault
        p.start()
        self.addCleanup(p.stop)
        self.hub = self.projects / f"{PROJECT}.md"
        self.transcript = base / "t.jsonl"
        self.transcript.write_text("", encoding="utf-8")

    def say(self, *prompts):
        with self.transcript.open("a", encoding="utf-8") as f:
            for text in prompts:
                f.write(json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n")

    def capture(self, today=TODAY, session="s1"):
        return cap.capture(self.root, project=PROJECT, session_id=session, transcript=self.transcript, today=today)

    def settings(self, **kw):
        (self.root / ".raven" / "decisions.json").write_text(json.dumps(kw))

    def d(self, *argv, today=TODAY):
        out, err = io.StringIO(), io.StringIO()
        rc = dec.run(list(argv) + ["--project", PROJECT], root=self.root, today=today, out=out, err=err)
        return rc, out.getvalue(), err.getvalue()

    def text(self):
        return vc.read_text_exact(self.hub)[0]

    def proposals(self):
        return dec.hub_proposals(self.text())

    def meta(self, name):
        return vc.parse_frontmatter((self.notes / f"{PROJECT}-{name}.md").read_text(encoding="utf-8"))[0]


class TestCapture(VaultBase):
    def test_propose_mode_adds_proposals_not_decisions(self):
        vc.ensure_project_hub(PROJECT)
        self.say("Please add the orders view. Let's go with Postgres for orders.", "looks good")
        msg = self.capture()
        self.assertIn("1 proposal(s) added", msg)
        rows = self.proposals()
        self.assertEqual([(r["id"], r["state"], r["session"]) for r in rows], [(1, "proposed", "s1")])
        self.assertEqual(rows[0]["text"], "Let's go with Postgres for orders.")
        self.assertEqual(dec.hub_decisions(self.text()), [])
        self.assertEqual(self.meta("P1")["status"], "proposed")
        self.assertEqual(len(vc.list_hub_snapshots(PROJECT)), 1)

    def test_each_prompt_is_read_once_and_new_ones_later(self):
        self.say("We decided to use Redis for sessions.")
        self.capture()
        self.assertIn("nothing new", self.capture())
        self.say("We agreed to ship on Tuesdays.")
        self.capture()
        self.assertEqual([r["id"] for r in self.proposals()], [2, 1])

    def test_no_duplicate_of_a_decision_or_a_rejected_proposal(self):
        vc.ensure_project_hub(PROJECT)
        self.d("add", "We decided to use Redis for sessions.")
        self.say("We decided to use Redis for sessions!", "Let's go with Postgres for orders.")
        self.capture()
        self.assertEqual([r["text"] for r in self.proposals()], ["Let's go with Postgres for orders."])
        self.d("reject", "P1")
        self.say("Let's go with Postgres for orders.")
        self.capture(session="s2")
        self.assertEqual(len(self.proposals()), 1)

    def test_at_most_three_per_turn(self):
        self.say(" ".join(f"We decided to use tool{i} for job{i}." for i in range(6)))
        self.capture()
        self.assertEqual(len(self.proposals()), cap.MAX_PER_TURN)

    def test_record_mode_writes_decisions_and_off_writes_nothing(self):
        self.settings(auto="record")
        self.say("We decided to use Redis for sessions.")
        self.assertIn("decision(s) recorded", self.capture())
        self.assertEqual([r["id"] for r in dec.hub_decisions(self.text())], [1])
        self.assertEqual(self.proposals(), [])
        self.settings(auto="off")
        self.say("We agreed to ship on Tuesdays.")
        self.assertEqual(self.capture(), "capture: off")
        self.assertEqual(len(dec.hub_decisions(self.text())), 1)

    def test_old_proposals_expire_and_stay(self):
        self.settings(expire_days=14)
        self.say("Let's go with Postgres for orders.")
        self.capture(today="2026-12-01")
        msg = self.capture(today="2026-12-20")
        self.assertIn("1 expired", msg)
        self.assertEqual(self.proposals()[0]["state"], "expired")
        self.assertIn("~~P1 · 2026-12-01", self.text())

    def test_rewound_transcript_is_read_again(self):
        self.say("Let's go with Postgres for orders.", "We decided to use Redis for sessions.")
        self.capture()
        self.transcript.write_text("", encoding="utf-8")
        self.say("We agreed to ship on Tuesdays.")
        self.capture()
        self.assertEqual(len(self.proposals()), 3)

    def test_windows_1252_hub_keeps_its_bytes(self):
        raw = b"# shop \x97 hub\r\n\r\n## Key decisions\r\n- D1 \xb7 2026-12-01 \xb7 x\r\n\r\n## Recent sessions\r\n"
        self.hub.write_bytes(raw)
        self.say("Let's go with Postgres for orders.")
        self.capture()
        new = self.hub.read_bytes()
        self.assertTrue(new.startswith(b"# shop \x97 hub\r\n"))
        self.assertIn(b"## Proposed decisions\r\n- P1 \xb7 2026-12-23 \xb7 Let's go with Postgres for orders.", new)

    def test_secret_in_a_stated_decision_is_masked(self):
        self.say("We decided to use the key AKIAABCDEFGHIJKLMNOP for uploads.")
        self.capture()
        self.assertNotIn("AKIAABCDEFGHIJKLMNOP", self.hub.read_text(encoding="utf-8", errors="replace"))

    def test_no_transcript_or_no_hub_change_is_harmless(self):
        self.assertIn("nothing new", cap.capture(self.root, project=PROJECT, session_id="s", transcript=None))
        self.assertFalse(self.hub.exists())


class TestProposalCommands(VaultBase):
    def seed(self):
        vc.ensure_project_hub(PROJECT)
        self.d("add", "use redis for the cache")
        self.d("propose", "Let's go with Postgres for orders.", "--session", "s1")

    def test_confirm_turns_proposal_into_decision_in_one_write(self):
        self.seed()
        snaps = len(vc.list_hub_snapshots(PROJECT))
        rc, out, err = self.d("confirm", "P1")
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(vc.list_hub_snapshots(PROJECT)), snaps + 1)
        d2 = dec.hub_decisions(self.text())[0]
        self.assertEqual((d2["id"], d2["text"], d2["from_proposal"]), (2, "Let's go with Postgres for orders.", 1))
        self.assertEqual((self.proposals()[0]["state"], self.proposals()[0]["confirmed_as"]), ("confirmed", 2))
        self.assertEqual(self.meta("D2")["confirmed_from"], "P1")
        self.assertEqual((self.meta("P1")["status"], self.meta("P1")["confirmed_as"]), ("confirmed", "D2"))

    def test_confirm_with_new_words_and_replacing_a_decision(self):
        self.seed()
        rc, _, err = self.d("confirm", "P1", "--text", "Orders live in Postgres", "--supersedes", "D1")
        self.assertEqual(rc, 0, err)
        rows = {r["id"]: r for r in dec.hub_decisions(self.text())}
        self.assertEqual((rows[2]["text"], rows[2]["replaces"]), ("Orders live in Postgres", 1))
        self.assertTrue(rows[1]["struck"])

    def test_reject_keeps_the_line_and_errors_are_clear(self):
        self.seed()
        before = self.text()
        self.assertEqual(self.d("reject", "P1")[0], 0)
        self.assertIn("~~P1 · ", self.text())
        self.assertNotEqual(self.text(), before)
        rc, _, err = self.d("confirm", "P1")
        self.assertEqual(rc, 2)
        self.assertIn("already rejected", err)
        self.assertEqual(self.d("confirm", "P9")[0], 2)
        self.assertEqual(self.d("reject", "D1")[0], 2)

    def test_expire_command_and_dry_run(self):
        self.seed()
        rc, out, _ = self.d("expire", "--days", "14", "--dry-run", today="2027-01-30")
        self.assertIn("P1 expired", out)
        self.assertEqual(self.proposals()[0]["state"], "proposed")
        self.d("expire", "--days", "14", today="2027-01-30")
        self.assertEqual(self.proposals()[0]["state"], "expired")

    def test_expired_proposal_can_still_be_confirmed(self):
        self.seed()
        self.d("expire", "--days", "14", today="2027-01-30")
        rc, _, err = self.d("confirm", "P1", today="2027-02-01")
        self.assertEqual(rc, 0, err)
        self.assertEqual((self.proposals()[0]["state"], self.proposals()[0]["confirmed_as"]), ("confirmed", 2))
        self.assertNotIn("expired", self.text())

    def test_hub_without_proposals_is_unchanged_by_export(self):
        vc.ensure_project_hub(PROJECT)
        self.d("add", "use redis")
        before = self.text()
        self.d("export")
        self.assertEqual(self.text(), before)
        self.assertNotIn("Proposed decisions", before)


class TestWhereProposalsShow(VaultBase):
    def seed(self):
        vc.ensure_project_hub(PROJECT)
        self.d("add", "use redis for the cache")
        for words in ("We decided to use Postgres for orders.", "Let's go with pnpm for installs.",
                      "We agreed to drop IE11."):
            self.d("propose", words)
        self.d("reject", "P3")

    def test_card_lists_open_proposals_and_the_rule(self):
        self.seed()
        card = vc.write_memory_card(self.root, project=PROJECT).read_text(encoding="utf-8")
        block = card[card.index("## Unconfirmed decisions"): card.index("## Agent rules")]
        self.assertIn("P2 · ", block)
        self.assertIn("P1 · ", block)
        self.assertNotIn("P3", block)
        self.assertIn("Yes: confirm P<n>", card)
        self.assertIn("D1 · ", card[card.index("## Open decisions"): card.index("## Unconfirmed")])

    def test_card_has_no_proposal_block_without_open_proposals(self):
        vc.ensure_project_hub(PROJECT)
        self.d("add", "use redis")
        card = vc.write_memory_card(self.root, project=PROJECT).read_text(encoding="utf-8")
        self.assertNotIn("Unconfirmed", card)

    def test_search_labels_proposals(self):
        self.seed()
        out, err = io.StringIO(), io.StringIO()
        ms.run(["use ie11", "--any", "--project", PROJECT], out=out, err=err)
        lines = [ln for ln in out.getvalue().splitlines() if ln.startswith("[")]
        kinds = [ln.split(" projects/")[0].split("] ", 1)[1] for ln in lines]
        self.assertEqual(kinds[0], "decision")
        self.assertIn("decision (proposed)", kinds)
        self.assertEqual(kinds[-1], "proposal (closed)")
        self.assertNotIn("decisions/", out.getvalue())  # generated notes are not searched twice

    def test_graph_shows_open_proposals_and_hides_closed(self):
        self.seed()
        graph = _load("graph_mod", "scripts/dashboard/graph.py")
        folders = {"project": self.projects, "concept": self.concepts, "decision": self.notes, "session": self.sessions}
        with mock.patch.object(graph, "VAULT", self.vault), mock.patch.object(graph, "TYPE_DIRS", folders), \
                mock.patch.object(graph, "ensure_dirs", lambda: None), \
                mock.patch.object(graph, "list_local_git_repos", lambda *a, **k: []):
            g = graph.build_graph(session_days=None)
        ids = {n["id"] for n in g["nodes"]}
        self.assertTrue({f"decisions/{PROJECT}-P1", f"decisions/{PROJECT}-P2", f"decisions/{PROJECT}-D1"} <= ids)
        self.assertNotIn(f"decisions/{PROJECT}-P3", ids)
        label = {n["id"]: n["label"] for n in g["nodes"]}[f"decisions/{PROJECT}-P1"]
        self.assertTrue(label.startswith("P1 (proposed) · "), label)


kx = _load("knowledge_extract", "scripts/memory/knowledge-extract.py")


class TestAgentProposals(VaultBase):
    """The agent rule: decision.py propose --via agent [--asked]."""

    def test_propose_records_via_and_asked(self):
        vc.ensure_project_hub(PROJECT)
        rc, out, err = self.d("propose", "Keep application logs for 14 days", "--asked")
        self.assertEqual(rc, 0, err)
        row = self.proposals()[0]
        self.assertEqual((row["via"], row["asked"], row["text"]), ("agent", TODAY, "Keep application logs for 14 days"))
        self.assertEqual((self.meta("P1")["via"], self.meta("P1")["asked"]), ("agent", TODAY))

    def test_duplicates_are_refused_whatever_found_them(self):
        vc.ensure_project_hub(PROJECT)
        self.d("add", "use redis for the cache")
        _, out, _ = self.d("propose", "Use Redis for the cache.")
        self.assertIn("already decided as D1", out)
        self.d("propose", "Postgres for orders")
        self.d("reject", "P1")
        _, out, _ = self.d("propose", "postgres for orders!")
        self.assertIn("already proposed as P1 (rejected)", out)
        self.assertEqual(len(self.proposals()), 1)

    def test_agent_proposal_then_same_words_from_the_phrase_rules_is_one_proposal(self):
        vc.ensure_project_hub(PROJECT)
        self.d("propose", "Let's go with Postgres for orders.", "--asked")
        self.say("Let's go with Postgres for orders.")
        _, ask = kx.turn(PROJECT, str(self.root), payload=self.payload(), out=io.StringIO())
        self.assertEqual(len(self.proposals()), 1)
        self.assertEqual(ask, [])  # already asked in the agent's reply

    def payload(self, **kw):
        return {"session_id": "s1", "transcript_path": str(self.transcript), **kw}


class TestAgentHandledTurns(VaultBase):
    """A prompt after which the agent ran a decision command is left to the agent:
    the phrase rules would only add a near-duplicate of the agent's own wording."""

    def agent_ran(self, command):
        with self.transcript.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": command}}]}}) + "\n")

    def test_prompt_the_agent_proposed_from_gets_no_phrase_proposal(self):
        vc.ensure_project_hub(PROJECT)
        self.say("Add a discount function. We decided discounts never go below zero.")
        self.d("propose", "Discounted prices never go below zero.", "--asked")
        self.agent_ran("python decision.py propose \"Discounted prices never go below zero.\" --asked")
        self.capture()
        self.assertEqual([r["text"] for r in self.proposals()], ["Discounted prices never go below zero."])

    def test_shell_helper_and_other_commands(self):
        self.say("We decided to use Redis for sessions.")
        self.agent_ran("D() { python x/decision.py \"$@\"; }; D confirm P1")
        self.say("We agreed to ship on Tuesdays.")
        self.agent_ran("git add -A && git commit -m 'confirm the build'")  # not a decision command
        turns = cap.prompt_turns(self.transcript)
        self.assertEqual([h for _, h in turns], [True, False])
        self.capture()
        self.assertEqual([r["text"] for r in self.proposals()], ["We agreed to ship on Tuesdays."])

    def test_only_commands_after_that_prompt_count(self):
        self.agent_ran("python decision.py propose \"x\" --asked")  # before any prompt
        self.say("We decided to use Redis for sessions.")
        self.assertEqual(cap.prompt_turns(self.transcript), [("We decided to use Redis for sessions.", False)])


class TestHubLock(unittest.TestCase):
    def test_windows_delete_pending_is_treated_as_busy(self):
        # Windows: creating the lock file while another process deletes it raises
        # PermissionError. That must mean "wait and retry", not a crash.
        with tempfile.TemporaryDirectory() as td:
            hub = Path(td) / "p.md"
            real_open, calls = os.open, []

            def flaky_open(path, flags, *a):
                calls.append(path)
                if len(calls) == 1:
                    raise PermissionError(13, "Permission denied", path)
                return real_open(path, flags, *a)

            with mock.patch.object(vc.os, "open", flaky_open), vc.hub_lock(hub):
                self.assertTrue(vc.hub_lock_path(hub).exists())
            self.assertEqual(len(calls), 2)
            self.assertFalse(vc.hub_lock_path(hub).exists())


class TestConflictHint(unittest.TestCase):
    def test_card_rule_and_question_offer_to_replace_a_conflicting_decision(self):
        with tempfile.TemporaryDirectory() as td:
            rule = vc._card_decision_rule(Path(td))
        self.assertIn("conflicts with a live decision", rule)
        self.assertIn("confirm P<n> --supersedes D<n>", rule)
        ask = cap.ask_instruction([{"id": 5, "text": "Orders are stored in MySQL."}])
        self.assertIn("Record, replacing D<n>", ask)


class TestStopAsk(VaultBase):
    """knowledge-extract at the end of the turn: one hub write, then ask once."""

    def payload(self, **kw):
        return {"session_id": "s1", "transcript_path": str(self.transcript), **kw}

    def turn(self, **kw):
        with mock.patch("sys.stdout", new=io.StringIO()):
            return kx.turn(PROJECT, str(self.root), payload=self.payload(**kw), out=io.StringIO())[1]

    def test_new_proposal_is_asked_once(self):
        vc.ensure_project_hub(PROJECT)
        self.say("Add the view. We decided to keep orders in Postgres.")
        ask = self.turn()
        self.assertEqual([r["id"] for r in ask], [1])
        self.assertEqual(self.proposals()[0]["asked"] is not None, True)
        self.assertIn("P1", cap.ask_instruction(ask))
        self.assertEqual(self.turn(stop_hook_active=True), [])
        self.assertEqual(self.turn(), [])  # nothing new, already asked
        self.assertEqual(self.meta("P1")["status"], "proposed")

    def test_concepts_and_proposals_are_one_hub_write(self):
        vc.ensure_project_hub(PROJECT)
        before = len(vc.list_hub_snapshots(PROJECT))
        self.say("We decided to keep orders in Postgres.")
        with mock.patch("sys.stdout", new=io.StringIO()):
            kx.update_hub(PROJECT, str(self.root), [f"[[concepts/{PROJECT}-orders]]"], self.payload(), out=io.StringIO())
        text = self.text()
        self.assertIn(f"[[concepts/{PROJECT}-orders]]", text)
        self.assertIn("## Proposed decisions", text)
        self.assertEqual(len(vc.list_hub_snapshots(PROJECT)), before + 1)

    def test_stop_hook_active_does_not_ask_and_the_next_prompt_does(self):
        vc.ensure_project_hub(PROJECT)
        self.say("We decided to keep orders in Postgres.")
        self.assertEqual(self.turn(stop_hook_active=True), [])
        self.assertIsNone(self.proposals()[0]["asked"])
        out = io.StringIO()
        with mock.patch("sys.stdout", new=out):
            hook.run("turn", root=self.root)
        self.assertIn("Before starting on this request", out.getvalue())
        self.assertIn("P1", out.getvalue())
        self.assertIsNotNone(self.proposals()[0]["asked"])
        out = io.StringIO()
        with mock.patch("sys.stdout", new=out):
            hook.run("turn", root=self.root)
        self.assertNotIn("Before starting", out.getvalue())

    def test_ask_card_and_auto_off_never_block(self):
        vc.ensure_project_hub(PROJECT)
        self.settings(ask="card")
        self.say("We decided to keep orders in Postgres.")
        self.assertEqual(self.turn(), [])
        self.assertEqual(len(self.proposals()), 1)
        self.settings(auto="off")
        self.say("We agreed to ship on Tuesdays.")
        self.assertEqual(self.turn(), [])
        self.assertEqual(len(self.proposals()), 1)

    def test_locked_hub_skips_the_turn_and_reads_the_prompt_again(self):
        vc.ensure_project_hub(PROJECT)
        self.say("We decided to keep orders in Postgres.")
        with mock.patch.object(vc, "HUB_LOCK_WAIT_SEC", 0.05), vc.hub_lock(self.hub):
            import threading

            box = {}
            th = threading.Thread(target=lambda: box.setdefault("ask", self.turn()))
            th.start()
            th.join()
        self.assertEqual(box["ask"], [])
        self.assertEqual(self.proposals(), [])
        self.assertEqual([r["id"] for r in self.turn()], [1])  # read again next turn


def _env(home: Path) -> dict:
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), PYTHONIOENCODING="utf-8")
    env.pop("RAVEN_HOOK_RUN", None)
    return env


class TestTurnTopics(VaultBase):
    """H1: proposals made at the end of a turn get the topics of the files that turn wrote."""

    def turn(self):
        payload = {"session_id": "s1", "transcript_path": str(self.transcript)}
        with mock.patch("sys.stdout", new=io.StringIO()):
            return kx.turn(PROJECT, str(self.root), payload=payload, out=io.StringIO())[1]

    def wrote(self, *rels):
        with self.transcript.open("a", encoding="utf-8") as f:
            for rel in rels:
                f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                    {"type": "tool_use", "name": "Edit",
                     "input": {"file_path": str(self.root / rel)}}]}}) + "\n")

    def p_rows(self):
        return {r["id"]: r for r in dec.hub_proposals(vc.read_text_exact(self.hub)[0])}

    def test_phrase_rule_proposal_carries_the_turns_one_topic(self):
        vc.ensure_project_hub(PROJECT)
        self.say("Add the view. We decided to keep orders in Postgres.")
        self.wrote("src/orders/a.py", "src/orders/b.py")
        self.turn()
        self.assertEqual(self.p_rows()[1]["topics"], ["orders"])
        self.assertIn("· topics: orders · via: words", vc.read_text_exact(self.hub)[0])

    def test_turn_that_touched_several_areas_tags_nothing(self):
        vc.ensure_project_hub(PROJECT)
        self.say("We decided to keep logs for 30 days.")
        self.wrote("src/orders/x.py", "src/auth/y.py", "deploy/z.tf")
        self.turn()
        self.assertEqual(self.p_rows()[1]["topics"], [])
        self.assertNotIn("topics:", vc.read_text_exact(self.hub)[0])

    def test_a_readme_next_to_one_area_does_not_split_it(self):
        vc.ensure_project_hub(PROJECT)
        self.say("We decided to keep orders in Postgres.")
        self.wrote("src/orders/x.py", "README.md", "Makefile")   # Makefile has no topic
        self.turn()
        self.assertEqual(self.p_rows()[1]["topics"], ["orders"])

    def test_agent_proposal_in_a_mixed_turn_stays_untagged(self):
        vc.ensure_project_hub(PROJECT)
        self.turn()
        self.d("propose", "Keep logs 30 days", "--asked")
        self.wrote("src/orders/x.py", "src/auth/y.py")
        self.turn()
        self.assertEqual(self.p_rows()[1]["topics"], [])

    def test_turn_without_project_files_adds_no_topics(self):
        vc.ensure_project_hub(PROJECT)
        self.say("We decided to keep orders in Postgres.")
        self.turn()
        self.assertEqual(self.p_rows()[1]["topics"], [])

    def test_agent_proposal_from_this_turn_is_tagged_once_a_turn_was_seen(self):
        vc.ensure_project_hub(PROJECT)
        self.turn()                                   # first end of turn: records the last P id
        self.d("propose", "Keep cancelled orders 90 days", "--asked")
        self.d("propose", "Use OAuth", "--asked", "--topic", "auth")  # has its own topic
        self.wrote("src/orders/retention.py")
        self.turn()
        rows = self.p_rows()
        self.assertEqual(rows[1]["topics"], ["orders"])
        self.assertEqual(rows[2]["topics"], ["auth"])  # never overwritten
        self.d("propose", "Archive to cold storage", "--asked")
        self.wrote("src/billing/archive.py")
        self.turn()
        rows = self.p_rows()
        self.assertEqual(rows[3]["topics"], ["payments"])
        self.assertEqual(rows[1]["topics"], ["orders"])  # older proposals are left alone

    def test_no_earlier_turn_recorded_means_agent_proposals_are_not_guessed(self):
        vc.ensure_project_hub(PROJECT)
        self.d("propose", "Keep cancelled orders 90 days", "--asked")
        self.wrote("src/orders/retention.py")
        self.turn()
        self.assertEqual(self.p_rows()[1]["topics"], [])

    def test_confirm_carries_the_turns_topics_and_topic_replaces_them(self):
        vc.ensure_project_hub(PROJECT)
        self.say("We decided to keep orders in Postgres. We agreed to drop IE11.")
        self.wrote("src/orders/totals.py")
        self.turn()
        self.d("confirm", "P1")
        self.d("confirm", "P2", "--topic", "ui")
        rows = {r["id"]: r for r in dec.hub_decisions(vc.read_text_exact(self.hub)[0])}
        self.assertEqual({rows[1]["topics"][0], rows[2]["topics"][0]}, {"orders", "ui"})

    def test_tag_new_proposals_is_pure_and_bounded(self):
        text = ("## Proposed decisions\n- P2 · 2026-01-02 · b · via: agent\n"
                "- P1 · 2026-01-01 · a · via: agent\n")
        new, ids = cap.tag_new_proposals(text, ["orders", "x", "y", "z"], since=1)
        self.assertEqual(ids, [2])
        self.assertIn("- P2 · 2026-01-02 · b · topics: orders, x, y · via: agent", new)
        self.assertIn("- P1 · 2026-01-01 · a · via: agent", new)
        self.assertEqual(cap.tag_new_proposals(text, ["orders"], since=None), (text, []))

    # ── the user sees a proposal's topics when asked about it ──
    def test_stop_hook_question_shows_the_topics(self):
        vc.ensure_project_hub(PROJECT)
        self.say("We decided to keep logs for 30 days.")
        self.wrote("src/orders/totals.py")
        ask = cap.ask_instruction(self.turn())
        self.assertIn("Record as decision (topics: orders) / Change wording / Drop it", ask)
        self.assertIn('Change wording also covers the topic ("topic: logging" → --topic logging)', ask)
        self.assertIn("[--topic <topic>]", ask)

    def test_question_without_topics_shows_nothing_extra(self):
        vc.ensure_project_hub(PROJECT)
        self.say("We decided to keep logs for 30 days.")
        ask = cap.ask_instruction(self.turn())
        self.assertIn("Record as decision / Change wording / Drop it", ask)
        self.assertNotIn("(topics:", ask)
        self.assertNotIn("topic: logging", ask)

    def test_each_proposal_gets_its_own_options(self):
        rows = [{"id": 2, "text": "b", "topics": ["auth"]}, {"id": 1, "text": "a", "topics": []}]
        ask = cap.ask_instruction(rows)
        self.assertIn('- P2: "b" → Record as decision (topics: auth) / Change wording / Drop it', ask)
        self.assertIn('- P1: "a" → Record as decision / Change wording / Drop it', ask)
        self.assertIn("the options shown for each", ask)

    def test_next_prompt_fallback_shows_the_topics(self):
        vc.ensure_project_hub(PROJECT)
        self.say("We decided to keep logs for 30 days.")
        self.wrote("src/orders/totals.py")
        payload = {"session_id": "s1", "transcript_path": str(self.transcript), "stop_hook_active": True}
        with mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(kx.turn(PROJECT, str(self.root), payload=payload, out=io.StringIO())[1], [])
        out = io.StringIO()
        with mock.patch("sys.stdout", new=out):
            hook.run("turn", root=self.root)
        self.assertIn("Before starting on this request", out.getvalue())
        self.assertIn("Record as decision (topics: orders) / Change wording / Drop it", out.getvalue())

    def test_card_rule_has_the_agent_set_the_topic_when_it_proposes(self):
        with tempfile.TemporaryDirectory() as td:
            rule = vc._card_decision_rule(Path(td))
        self.assertIn('propose "<sentence>" --asked [--topic <area>]', rule)
        self.assertIn("Record as decision (topics: <area>, if set) / Change wording (or topic) / Drop it", rule)
        self.assertIn("confirm P<n> [--text …] [--topic …]", rule)


class TestProcesses(unittest.TestCase):
    """Real processes: the hook exit code, and parallel writers on one hub."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.home = Path(self._td.name) / "home"
        self.repo = Path(self._td.name) / "repo"
        (self.repo / ".raven").mkdir(parents=True)
        (self.repo / ".raven" / "manifest.json").write_text(json.dumps({"project": PROJECT}))
        self.hub = self.home / "RavenVault" / "projects" / f"{PROJECT}.md"
        self.hub.parent.mkdir(parents=True)
        self.hub.write_text("# shop\n\n## Key decisions\n- (none yet)\n\n## Concepts\n- (none yet)\n\n"
                            "## Recent sessions\n- (none yet)\n", encoding="utf-8")

    def test_stop_hook_exits_2_with_the_question_then_0(self):
        import subprocess

        tx = Path(self._td.name) / "t.jsonl"
        tx.write_text(json.dumps({"type": "user", "message": {"role": "user", "content":
                                  "We decided to keep orders in Postgres."}}) + "\n", encoding="utf-8")
        env = _env(self.home)
        env["CLAUDE_PROJECT_DIR"] = str(self.repo)

        def stop(**kw):
            payload = json.dumps({"session_id": "s1", "transcript_path": str(tx), **kw})
            return subprocess.run(
                [sys.executable, str(ROOT / "scripts/ops/hook-run.py"), "scripts/memory/knowledge-extract.py", "--quiet"],
                input=payload, capture_output=True, text=True, encoding="utf-8", errors="replace",
                cwd=self.repo, env=dict(env, CLAUDE_PLUGIN_ROOT=str(ROOT)),
            )

        first = stop()
        self.assertEqual(first.returncode, 2, first.stderr)
        self.assertIn('P1: "We decided to keep orders in Postgres."', first.stderr)
        self.assertIn("Record as decision / Change wording / Drop it", first.stderr)
        self.assertEqual(first.stdout.strip(), "")  # --quiet
        second = stop(stop_hook_active=True)
        self.assertEqual(second.returncode, 0, second.stderr)

    def test_parallel_writers_lose_nothing(self):
        import subprocess

        n = 8
        mem = str(ROOT / "scripts" / "memory")
        workers = {
            "decisions": f"import decision as d\nfor i in range({n}): d.run(['add', f'decision number {{i}}', '--project', '{PROJECT}'], root=r'{self.repo}')",
            "sessions": f"import vault_common as vc\nfor i in range({n}): vc.update_hub_recent_session('{PROJECT}', f'sessions/2026-12-{{i+1:02d}}-{PROJECT}')",
            "concepts": ("import importlib.util as u\ns=u.spec_from_file_location('kx', r'" + mem + "/knowledge-extract.py')\n"
                         "kx=u.module_from_spec(s); s.loader.exec_module(kx)\n"
                         f"for i in range({n}): kx.update_hub('{PROJECT}', r'{self.repo}', [f'[[concepts/{PROJECT}-t{{i}}]]'], {{}}, out=open(__import__('os').devnull,'w'))"),
        }
        procs = [
            subprocess.Popen([sys.executable, "-c", f"import sys; sys.path.insert(0, r'{mem}')\n{code}"],
                             env=_env(self.home), cwd=self.repo, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            for code in workers.values()
        ]
        errors = [p.communicate(timeout=120)[1] for p in procs]
        self.assertEqual([p.returncode for p in procs], [0, 0, 0], errors)
        text = vc.read_text_exact(self.hub)[0]
        self.assertEqual(sum(1 for ln in text.splitlines() if ln.startswith("- D")), n)
        self.assertEqual(sum(1 for ln in text.splitlines() if ln.startswith("- [[sessions/")), n)
        self.assertEqual(sum(1 for ln in text.splitlines() if ln.startswith("- [[concepts/")), n)
        self.assertFalse(any((self.hub.parent / ".locks").glob("*.lock")))


if __name__ == "__main__":
    unittest.main()
