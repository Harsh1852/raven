#!/usr/bin/env python3
"""Unit tests: wikilink parse + golden vault → graph JSON + HTML kg marker."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for _d in (SCRIPTS, SCRIPTS / "memory", SCRIPTS / "dashboard"):
    sys.path.insert(0, str(_d))

from vault_common import extract_wikilinks, parse_frontmatter  # noqa: E402
import graph as knowledge_graph  # noqa: E402
import core as dashboard  # noqa: E402


class TestWikilinks(unittest.TestCase):
    def test_extract(self):
        text = "See [[projects/raven]] and [[concepts/foo|Foo]]."
        links = extract_wikilinks(text)
        self.assertEqual(links, ["projects/raven", "concepts/foo|Foo"])

    def test_frontmatter(self):
        text = "---\ntype: concept\nname: x\n---\n# Hi\n"
        meta, body = parse_frontmatter(text)
        self.assertEqual(meta.get("type"), "concept")
        self.assertIn("# Hi", body)


class TestGraphBuild(unittest.TestCase):
    def test_golden_vault(self):
        with tempfile.TemporaryDirectory() as td:
            vault = Path(td)
            for sub in ("projects", "concepts", "decisions", "sessions", "graph"):
                (vault / sub).mkdir()
            (vault / "projects" / "fin-processor.md").write_text(
                "---\ntype: project\nname: fin-processor\n---\n"
                "# fin\n- [[concepts/workspace]]\n- [[concepts/cards]]\n"
            )
            (vault / "concepts" / "workspace.md").write_text(
                "---\ntype: concept\n---\n# W\n[[projects/fin-processor]]\n"
            )
            (vault / "concepts" / "cards.md").write_text(
                "---\ntype: concept\n---\n# C\n[[projects/fin-processor]]\n"
            )
            (vault / "decisions" / "adr-1.md").write_text(
                "---\ntype: decision\n---\n# ADR\n[[projects/fin-processor]]\n"
            )
            (vault / "sessions" / "2026-08-03-fin-processor.md").write_text(
                "---\ntype: session\nproject: fin-processor\n---\n"
                "[[projects/fin-processor]]\n"
            )
            # TYPE_DIRS holds the folder paths from import time, so it is the one to patch.
            # ensure_dirs would otherwise create folders in the real ~/RavenVault.
            folders = {
                "project": vault / "projects",
                "concept": vault / "concepts",
                "decision": vault / "decisions",
                "session": vault / "sessions",
            }
            with mock.patch.object(knowledge_graph, "VAULT", vault), mock.patch.object(
                knowledge_graph, "TYPE_DIRS", folders
            ), mock.patch.object(
                knowledge_graph, "GRAPH_DIR", vault / "graph"
            ), mock.patch.object(
                knowledge_graph, "ensure_dirs", lambda: None
            ), mock.patch.object(
                knowledge_graph, "list_local_git_repos", lambda *a, **k: []
            ):
                g = knowledge_graph.build_graph(
                    project_filter="fin-processor", session_days=None
                )
            self.assertEqual(
                {n["id"] for n in g["nodes"]},
                {
                    "projects/fin-processor",
                    "concepts/workspace",
                    "concepts/cards",
                    "decisions/adr-1",
                    "sessions/2026-08-03-fin-processor",
                },
            )
            # Block flow: every arrow runs down from the project. A concept's link up to the
            # project and the hub's link down to it merge into one edge (count 2).
            self.assertEqual(
                {(e["source"], e["target"]): e["count"] for e in g["edges"]},
                {
                    ("projects/fin-processor", "concepts/workspace"): 2,
                    ("projects/fin-processor", "concepts/cards"): 2,
                    ("projects/fin-processor", "decisions/adr-1"): 1,
                    ("projects/fin-processor", "sessions/2026-08-03-fin-processor"): 1,
                },
            )


HUB_WITH_DECISIONS = (
    "---\ntype: project\nname: wardrobe\n---\n# wardrobe\n\n"
    "## Key decisions\n"
    "- D2 · 2026-12-12 · now use postgres because we need concurrency · src: abc123 · replaces D1\n"
    "- ~~D1 · 2026-12-10 · chose sqlite because it is simple~~ · replaced by D2\n\n"
    "## Recent sessions\n- [[sessions/2026-12-12-wardrobe]]\n"
)


class TestDecisionGraph(unittest.TestCase):
    """Where decision nodes come from, edge merging and the broken-link report. All on a throwaway vault."""

    def _build(self, vault: Path, **kwargs):
        folders = {
            "project": vault / "projects",
            "concept": vault / "concepts",
            "decision": vault / "decisions",
            "session": vault / "sessions",
        }
        patches = [
            mock.patch.object(knowledge_graph, "VAULT", vault),
            mock.patch.object(knowledge_graph, "TYPE_DIRS", folders),
            mock.patch.object(knowledge_graph, "GRAPH_DIR", vault / "graph"),
            mock.patch.object(knowledge_graph, "ensure_dirs", lambda: None),
            mock.patch.object(knowledge_graph, "list_local_git_repos", lambda *a, **k: []),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        kwargs.setdefault("session_days", None)
        return knowledge_graph.build_graph(**kwargs)

    @staticmethod
    def _keys(g):
        return {(e["source"], e["target"], e["rel"]) for e in g["edges"]}

    def test_repeated_links_become_one_edge_with_a_count(self):
        hub = "---\ntype: project\nname: wardrobe\n---\n# w\n"
        with tempfile.TemporaryDirectory() as td:
            vault = self._vault(td, hub)
            (vault / "sessions" / "2026-12-12-wardrobe.md").write_text(
                "---\ntype: session\n---\n" + "[[projects/wardrobe]]\n" * 5, encoding="utf-8"
            )
            g = self._build(vault)
        same = [e for e in g["edges"] if e["source"] == "projects/wardrobe" and e["target"] == "sessions/2026-12-12-wardrobe"]
        self.assertEqual(len(same), 1)
        self.assertEqual(same[0]["count"], 5)
        self.assertEqual(len(g["edges"]), len(self._keys(g)))

    def _vault(self, td: str, hub: str) -> Path:
        vault = Path(td)
        for sub in ("projects", "concepts", "decisions", "sessions", "graph"):
            (vault / sub).mkdir()
        (vault / "projects" / "wardrobe.md").write_text(hub, encoding="utf-8")
        (vault / "sessions" / "2026-12-12-wardrobe.md").write_text(
            "---\ntype: session\nproject: wardrobe\n---\n[[projects/wardrobe]]\n", encoding="utf-8"
        )
        return vault

    def test_decision_with_a_written_concept_hangs_from_the_concept(self):
        sys.path.insert(0, str(ROOT / "scripts" / "memory"))
        import decision as dec
        hub = "---\ntype: project\nname: wardrobe\n---\n# w\n"
        row = dict(id=1, date="2026-12-23", text="round per line", src=None, replaces=None,
                   struck=False, replaced_by=None, from_proposal=None, topics=["orders"])
        with tempfile.TemporaryDirectory() as td:
            vault = self._vault(td, hub)
            (vault / "decisions" / "wardrobe-D1.md").write_text(dec.render_note("wardrobe", row), encoding="utf-8")
            (vault / "concepts" / "wardrobe-orders.md").write_text(
                "---\ntype: concept\nproject: wardrobe\n---\n# orders\n[[projects/wardrobe]]\n", encoding="utf-8")
            g = self._build(vault)
        self.assertIn(("concepts/wardrobe-orders", "decisions/wardrobe-D1", "topic"), self._keys(g))
        # a concept holds it, so the project does not point at it
        self.assertFalse([k for k in self._keys(g) if k[1] == "decisions/wardrobe-D1" and k[0].startswith("projects/")])

    def test_topic_links_to_unwritten_concepts_are_pending_not_broken(self):
        sys.path.insert(0, str(ROOT / "scripts" / "memory"))
        import decision as dec
        hub = "---\ntype: project\nname: wardrobe\n---\n# w\n"
        row = dict(id=1, date="2026-12-23", text="round per line", src=None, replaces=None,
                   struck=False, replaced_by=None, from_proposal=None, topics=["orders", "api"])
        with tempfile.TemporaryDirectory() as td:
            vault = self._vault(td, hub)
            (vault / "decisions" / "wardrobe-D1.md").write_text(
                dec.render_note("wardrobe", row) + "\nSee [[concepts/nowhere]]\n", encoding="utf-8")
            g = self._build(vault)
        self.assertEqual([r["target"] for r in g["dangling"]], ["concepts/nowhere"])   # real ones stay
        self.assertEqual(sorted(r["target"] for r in g["pending_concepts"]),
                         ["concepts/wardrobe-api", "concepts/wardrobe-orders"])
        self.assertNotIn("concepts/wardrobe-orders", {n["id"] for n in g["nodes"]})    # no stub node
        self.assertIn(("projects/wardrobe", "decisions/wardrobe-D1", "decision"), self._keys(g))
        text = knowledge_graph.format_dangling(g)
        self.assertIn("1 broken link(s)", text)
        self.assertIn("pending concepts: 2 decision topic link(s) to 2 concept note(s) not written yet", text)
        self.assertNotIn("-> [[concepts/wardrobe-orders]]", text)

    def test_only_pending_concepts_means_no_broken_links(self):
        sys.path.insert(0, str(ROOT / "scripts" / "memory"))
        import decision as dec
        row = dict(id=1, date="2026-12-23", text="x", src=None, replaces=None, struck=False,
                   replaced_by=None, from_proposal=None, topics=["orders"])
        with tempfile.TemporaryDirectory() as td:
            vault = self._vault(td, "---\ntype: project\nname: wardrobe\n---\n# w\n")
            (vault / "decisions" / "wardrobe-D1.md").write_text(dec.render_note("wardrobe", row), encoding="utf-8")
            g = self._build(vault)
        self.assertEqual(g["dangling"], [])
        self.assertTrue(knowledge_graph.format_dangling(g).startswith("No broken links."))

    def test_a_decision_replacing_two_gives_two_edges(self):
        sys.path.insert(0, str(ROOT / "scripts" / "memory"))
        import decision as dec
        hub_text = ("## Key decisions\n- D3 · 2026-12-23 · one rule · replaces D1, D2\n"
                    "- ~~D2 · 2026-12-22 · b~~ · replaced by D3\n- ~~D1 · 2026-12-21 · a~~ · replaced by D3\n")
        with tempfile.TemporaryDirectory() as td:
            vault = self._vault(td, "---\ntype: project\nname: wardrobe\n---\n# w\n")
            for row in dec.hub_decisions(hub_text):
                (vault / "decisions" / f"wardrobe-D{row['id']}.md").write_text(
                    dec.render_note("wardrobe", row), encoding="utf-8")
            g = self._build(vault)
        keys = self._keys(g)
        self.assertIn(("decisions/wardrobe-D1", "decisions/wardrobe-D3", "replaced_by"), keys)
        self.assertIn(("decisions/wardrobe-D2", "decisions/wardrobe-D3", "replaced_by"), keys)

    def test_hub_decision_lines_make_no_nodes(self):
        # As on main: "## Key decisions" lines feed the memory card, not the graph.
        with tempfile.TemporaryDirectory() as td:
            g = self._build(self._vault(td, HUB_WITH_DECISIONS))
        self.assertFalse([n for n in g["nodes"] if n["type"] == "decision"])
        self.assertEqual({e["rel"] for e in g["edges"]}, {"wikilink"})
        for key in ("generated_at", "project_filter", "session_days", "nodes", "edges"):
            self.assertIn(key, g)

    def test_decision_notes_in_decisions_folder_become_nodes(self):
        hub = "---\ntype: project\nname: wardrobe\n---\n# w\n"
        with tempfile.TemporaryDirectory() as td:
            vault = self._vault(td, hub)
            (vault / "decisions" / "wardrobe-2026-12-12-session.md").write_text(
                "---\ntype: decision\ntitle: use postgres\nproject: wardrobe\n---\n"
                "# use postgres\n[[projects/wardrobe]]\n",
                encoding="utf-8",
            )
            g = self._build(vault)
        nodes = {n["id"]: n for n in g["nodes"]}
        node = nodes["decisions/wardrobe-2026-12-12-session"]
        self.assertEqual(node["type"], "decision")
        self.assertEqual(node["label"], "use postgres")
        self.assertIn(
            ("projects/wardrobe", "decisions/wardrobe-2026-12-12-session", "decision"), self._keys(g)
        )

    def test_notes_written_by_decision_py_become_nodes_with_a_replaces_edge(self):
        import decision as dec  # noqa: E402

        with tempfile.TemporaryDirectory() as td:
            vault = self._vault(td, HUB_WITH_DECISIONS)
            with mock.patch.object(dec.vc, "DECISIONS", vault / "decisions"):
                dec.sync_notes("wardrobe", HUB_WITH_DECISIONS)
            g = self._build(vault)
        nodes = {n["id"]: n for n in g["nodes"]}
        self.assertEqual(nodes["decisions/wardrobe-D2"]["type"], "decision")
        self.assertTrue(nodes["decisions/wardrobe-D2"]["label"].startswith("D2 · now use postgres"))
        self.assertIn(("decisions/wardrobe-D1", "decisions/wardrobe-D2", "replaced_by"), self._keys(g))
        self.assertIn(("projects/wardrobe", "decisions/wardrobe-D1", "decision"), self._keys(g))
        self.assertEqual(g["dangling"], [])

    def test_concept_notes_from_knowledge_extract_link_to_their_project(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "knowledge_extract", ROOT / "scripts" / "memory" / "knowledge-extract.py"
        )
        kx = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(kx)
        hub = "---\ntype: project\nname: wardrobe\n---\n# w\n"
        with tempfile.TemporaryDirectory() as td:
            vault = self._vault(td, hub)
            (vault / "concepts" / "wardrobe-auth.md").write_text(
                kx.render_concept("wardrobe", "auth", {"src/auth/a.py": "2026-12-22"}, "2026-12-22", ""),
                encoding="utf-8",
            )
            g = self._build(vault)
        node = {n["id"]: n for n in g["nodes"]}["concepts/wardrobe-auth"]
        self.assertEqual((node["type"], node["label"], node["icon"]), ("concept", "auth (wardrobe)", "login"))
        self.assertIn(("projects/wardrobe", "concepts/wardrobe-auth", "wikilink"), self._keys(g))

    def test_old_session_link_is_not_broken_but_missing_note_is(self):
        hub = (
            "---\ntype: project\nname: wardrobe\n---\n# w\n"
            "[[sessions/2020-01-01-wardrobe]] [[concepts/does-not-exist]] [[sessions/2026-12-12-wardrobe#top]]\n"
        )
        with tempfile.TemporaryDirectory() as td:
            vault = self._vault(td, hub)
            old = vault / "sessions" / "2020-01-01-wardrobe.md"
            old.write_text("---\ntype: session\n---\nold\n", encoding="utf-8")
            os.utime(old, (1_000_000_000, 1_000_000_000))  # far older than the 30-day window
            g = self._build(vault, session_days=30)
        self.assertEqual(
            g["dangling"],
            [{"source": "projects/wardrobe", "target": "concepts/does-not-exist"}],
        )
        self.assertIn("1 broken link", knowledge_graph.format_dangling(g))
        self.assertIn("concepts/does-not-exist", knowledge_graph.format_dangling(g))

    def test_no_broken_links_message(self):
        with tempfile.TemporaryDirectory() as td:
            g = self._build(self._vault(td, HUB_WITH_DECISIONS))
        self.assertEqual(g["dangling"], [])
        self.assertEqual(knowledge_graph.format_dangling(g), "No broken links.")

    def test_check_links_flag_writes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            vault = self._vault(td, HUB_WITH_DECISIONS)
            with mock.patch.object(sys, "argv", ["graph.py", "--check-links"]):
                self._build(vault)  # installs the vault patches for main()
                knowledge_graph.main()
            self.assertFalse((vault / "graph" / "knowledge-graph.json").exists())

    def test_self_links_and_related_targets(self):
        hub = "---\ntype: project\nname: wardrobe\n---\n# w\n"
        with tempfile.TemporaryDirectory() as td:
            vault = self._vault(td, hub)
            (vault / "concepts" / "login-flow.md").write_text(
                "---\ntype: concept\nrelated: concepts/ghost, [[projects/wardrobe]], concepts/login-flow\n---\n"
                "[[concepts/login-flow]] [[projects/wardrobe]]\n",
                encoding="utf-8",
            )
            g = self._build(vault)
        ids = {n["id"] for n in g["nodes"]}
        self.assertFalse([e for e in g["edges"] if e["source"] == e["target"]])
        self.assertFalse([e for e in g["edges"] if e["target"] not in ids])
        self.assertIn(("projects/wardrobe", "concepts/login-flow", "related"), self._keys(g))
        self.assertNotIn("[[projects/wardrobe]]", ids)
        self.assertEqual(
            g["dangling"], [{"source": "concepts/login-flow", "target": "concepts/ghost"}]
        )

    def test_json_nodes_carry_icons(self):
        hub = "---\ntype: project\nname: wardrobe\n---\n# w\n[[concepts/login-flow]]\n"
        with tempfile.TemporaryDirectory() as td:
            g = self._build(self._vault(td, hub))
        nodes = {n["id"]: n for n in g["nodes"]}
        for n in nodes.values():
            self.assertTrue(n.get("icon_data_uri", "").startswith("data:image/svg+xml"))
        self.assertEqual(nodes["projects/wardrobe"]["icon"], "project")
        self.assertEqual(nodes["concepts/login-flow"]["icon"], "login")


class TestHubs(unittest.TestCase):
    """The vault graph as hubs: a project or concept points at what it holds; replaced paths marked."""

    _build = TestDecisionGraph._build
    _vault = TestDecisionGraph._vault
    _keys = staticmethod(TestDecisionGraph._keys)

    def _note(self, vault: Path, **row):
        sys.path.insert(0, str(ROOT / "scripts" / "memory"))
        import decision as dec
        base = dict(date="2026-12-23", text="t", src=None, replaces=None, struck=False,
                    replaced_by=None, from_proposal=None, topics=[])
        base.update(row)
        (vault / "decisions" / f"wardrobe-D{base['id']}.md").write_text(
            dec.render_note("wardrobe", base), encoding="utf-8")

    def _concept(self, vault: Path, topic: str):
        (vault / "concepts" / f"wardrobe-{topic}.md").write_text(
            f"---\ntype: concept\nproject: wardrobe\n---\n# {topic}\n[[projects/wardrobe]]\n",
            encoding="utf-8")

    def test_replacement_chain_and_parents(self):
        hub = "---\ntype: project\nname: wardrobe\n---\n# w\n"
        with tempfile.TemporaryDirectory() as td:
            vault = self._vault(td, hub)
            self._concept(vault, "orders")
            self._note(vault, id=1, struck=True, replaced_by=2, topics=["orders"])
            self._note(vault, id=2, replaces=1, topics=["orders"])
            self._note(vault, id=3, replaces=2, struck=True, replaced_by=4)
            self._note(vault, id=4, replaces=3)
            g = self._build(vault)
        nodes = {n["id"]: n for n in g["nodes"]}
        self.assertFalse([n for n in nodes.values() if "level" in n])  # no rows
        self.assertEqual(nodes["decisions/wardrobe-D1"]["status"], "replaced")
        self.assertEqual(nodes["decisions/wardrobe-D2"]["status"], "live")
        keys = self._keys(g)
        self.assertIn(("concepts/wardrobe-orders", "decisions/wardrobe-D1", "topic"), keys)
        self.assertIn(("decisions/wardrobe-D1", "decisions/wardrobe-D2", "replaced_by"), keys)
        self.assertIn(("projects/wardrobe", "decisions/wardrobe-D3", "decision"), keys)
        self.assertIn(("decisions/wardrobe-D3", "decisions/wardrobe-D4", "replaced_by"), keys)
        self.assertIn(("projects/wardrobe", "concepts/wardrobe-orders", "wikilink"), keys)
        self.assertIn(("projects/wardrobe", "sessions/2026-12-12-wardrobe", "wikilink"), keys)
        # the concept holds D1 and D2, so the project does not point at them
        self.assertNotIn(("projects/wardrobe", "decisions/wardrobe-D1", "decision"), keys)
        self.assertNotIn(("projects/wardrobe", "decisions/wardrobe-D2", "decision"), keys)

    def test_one_written_concept_is_enough(self):
        hub = "---\ntype: project\nname: wardrobe\n---\n# w\n"
        with tempfile.TemporaryDirectory() as td:
            vault = self._vault(td, hub)
            self._concept(vault, "orders")
            self._note(vault, id=1, topics=["orders", "api"])  # api concept not written yet
            g = self._build(vault)
        into = {k for k in self._keys(g) if k[1] == "decisions/wardrobe-D1"}
        self.assertEqual(into, {("concepts/wardrobe-orders", "decisions/wardrobe-D1", "topic")})
        self.assertEqual([r["target"] for r in g["pending_concepts"]], ["concepts/wardrobe-api"])

    def test_hub_link_to_a_decision_is_dropped_when_a_concept_holds_it(self):
        hub = "---\ntype: project\nname: wardrobe\n---\n# w\n[[decisions/wardrobe-D1]]\n"
        with tempfile.TemporaryDirectory() as td:
            vault = self._vault(td, hub)
            self._concept(vault, "orders")
            self._note(vault, id=1, topics=["orders"])
            g = self._build(vault)
        self.assertFalse([k for k in self._keys(g)
                          if k[0] == "projects/wardrobe" and k[1] == "decisions/wardrobe-D1"])

    def test_open_proposal_is_shown_with_its_status(self):
        hub = "---\ntype: project\nname: wardrobe\n---\n# w\n"
        with tempfile.TemporaryDirectory() as td:
            vault = self._vault(td, hub)
            (vault / "decisions" / "wardrobe-P1.md").write_text(
                "---\ntype: decision\nname: \"P1 (proposed) · keep logs\"\nproject: wardrobe\nid: P1\n"
                "status: proposed\nsource: hub-key-decisions\n---\n# P1\n[[projects/wardrobe]]\n",
                encoding="utf-8")
            (vault / "decisions" / "wardrobe-P2.md").write_text(
                "---\ntype: decision\nproject: wardrobe\nid: P2\nstatus: rejected\n"
                "source: hub-key-decisions\n---\n# P2\n[[projects/wardrobe]]\n",
                encoding="utf-8")
            g = self._build(vault)
        nodes = {n["id"]: n for n in g["nodes"]}
        self.assertEqual(nodes["decisions/wardrobe-P1"]["status"], "proposed")
        self.assertNotIn("decisions/wardrobe-P2", nodes)  # closed proposals stay hidden
        self.assertIn(("projects/wardrobe", "decisions/wardrobe-P1", "decision"), self._keys(g))

    def test_session_links_to_concepts_its_files_touched(self):
        hub = "---\ntype: project\nname: wardrobe\n---\n# w\n"
        with tempfile.TemporaryDirectory() as td:
            vault = self._vault(td, hub)
            (vault / "concepts" / "wardrobe-orders.md").write_text(
                "---\ntype: concept\nproject: wardrobe\n---\n# orders\n[[projects/wardrobe]]\n\n## Files\n"
                "- `src/orders/totals.py` — 2026-12-23\n- `src/orders/tax.py` — 2026-12-23\n", encoding="utf-8")
            (vault / "concepts" / "wardrobe-auth.md").write_text(
                "---\ntype: concept\nproject: wardrobe\n---\n# auth\n[[projects/wardrobe]]\n\n## Files\n"
                "- `src/auth/login.py` — 2026-12-23\n", encoding="utf-8")
            # another project with the same folder layout: must not be linked
            (vault / "concepts" / "other-orders.md").write_text(
                "---\ntype: concept\nproject: other\n---\n# orders\n\n## Files\n"
                "- `src/orders/totals.py` — 2026-12-23\n", encoding="utf-8")
            (vault / "sessions" / "2026-12-12-wardrobe.md").write_text(
                "---\ntype: session\nproject: wardrobe\n---\n[[projects/wardrobe]]\n"
                "## Session Entry — 10:00\n### Top files\n"
                "- `C:\\code\\wardrobe\\src\\orders\\totals.py`\n- `C:\\code\\wardrobe\\README.md`\n"
                "### Commit tip\n- `abc123 not a file`\n"
                "## Session Entry — 11:00\n### Top files\n"
                "- `c:/code/wardrobe/src/orders/totals.py`\n- `C:\\code\\wardrobe\\src\\orders\\tax.py`\n",
                encoding="utf-8")
            g = self._build(vault)
        touched = {(e["source"], e["target"]): e["count"] for e in g["edges"] if e["rel"] == "touched"}
        # totals.py written twice (two spellings) counts once; tax.py once; auth untouched; other project never
        self.assertEqual(touched, {("sessions/2026-12-12-wardrobe", "concepts/wardrobe-orders"): 2})

    def test_dashboard_page_draws_hubs(self):
        hub = "---\ntype: project\nname: wardrobe\n---\n# w\n"
        with tempfile.TemporaryDirectory() as td:
            vault = self._vault(td, hub)
            self._note(vault, id=1, struck=True, replaced_by=2)
            self._note(vault, id=2, replaces=1)
            g = self._build(vault)
        html = dashboard.render_knowledge_graph_section(g)
        for piece in ("barnesHut", "REPLACED_EDGE", "proposal: '#fda4af'",
                      "e.rel === 'replaced_by' || statusById[e.target] === 'replaced'",
                      "Hub map",
                      "visibleAbove", "', hidden)'", "TOUCHED_EDGE", "e.rel !== 'touched'",
                      # graph tools: size by links, ego mode, search, path
                      'id="kg-search"', 'id="kg-ego"', 'id="kg-path-go"', "function shortestPath",
                      "const sizeFactor", "onNodeClick(", "data-eid=",
                      "avoidOverlap: 1", "pushApart(400)", "'beforeDrawing'", "minVelocity", "restAfter(2500)"):  # no overlaps, physics on  # unchecked types pass their links through
            self.assertIn(piece, html)
        self.assertNotIn("hierarchical", html)


class TestIcons(unittest.TestCase):
    def test_svg_folder_is_found(self):
        import icons

        self.assertTrue(icons.icon_dir().is_dir(), icons.icon_dir())
        self.assertIn("<svg", icons.load_svg("project"))

    def test_keywords_only_override_concepts(self):
        import icons

        self.assertEqual(icons.resolve_icon_key(ntype="concept", label="login-flow"), "login")
        self.assertEqual(icons.resolve_icon_key(ntype="concept", label="workspace"), "concept")
        self.assertEqual(icons.resolve_icon_key(ntype="session", node_id="sessions/2026-12-22-raven-vault"), "session")
        self.assertEqual(icons.resolve_icon_key(ntype="concept", label="x", explicit="money"), "money")


class TestHtmlMarker(unittest.TestCase):
    def test_kg_canvas_or_sparse(self):
        graph = {
            "nodes": [
                {"id": "projects/a", "label": "a", "type": "project", "path": "projects/a.md"},
                {"id": "concepts/b", "label": "b", "type": "concept", "path": "concepts/b.md"},
            ],
            "edges": [{"source": "concepts/b", "target": "projects/a", "rel": "wikilink"}],
        }
        metrics = {
            "by_project": {"a": {"sessions": 1, "tokens": 10, "cost_usd": 0.001}},
            "window_start": "2026-01-01",
            "window_end": "2026-01-31",
            "guard_events": {},
            "violations": {},
            "sessions_count": 1,
            "total_tokens": 10,
            "total_cost_usd": 0.001,
        }
        meta = {"project": "a", "vault_path": str(Path.home() / "RavenVault")}
        section = dashboard.render_knowledge_graph_section(
            graph, metrics=metrics, metadata=meta
        )
        self.assertIn('id="kg-canvas"', section)
        self.assertIn("kgShowNode", section)
        self.assertIn("Summary", section)
        self.assertIn("Generated by Andie - Guru", section)
        sparse = dashboard.render_knowledge_graph_section(
            {"nodes": [], "edges": []}, metrics=metrics, metadata=meta
        )
        self.assertIn("sparse", sparse.lower())


if __name__ == "__main__":
    unittest.main()
