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
            self.assertEqual(len(g["edges"]), 6)


HUB_WITH_DECISIONS = (
    "---\ntype: project\nname: wardrobe\n---\n# wardrobe\n\n"
    "## Key decisions\n"
    "- D2 · 2026-12-12 · now use postgres because we need concurrency · src: abc123 · replaces D1\n"
    "- ~~D1 · 2026-12-10 · chose sqlite because it is simple~~ · replaced by D2\n\n"
    "## Recent sessions\n- [[sessions/2026-12-12-wardrobe]]\n"
)


class TestDecisionGraph(unittest.TestCase):
    """Decision nodes, replaces edges and the broken-link report. All on a throwaway vault."""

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
        same = [e for e in g["edges"] if e["source"] == "sessions/2026-12-12-wardrobe" and e["target"] == "projects/wardrobe"]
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

    def test_replaces_edge_and_status(self):
        with tempfile.TemporaryDirectory() as td:
            g = self._build(self._vault(td, HUB_WITH_DECISIONS))
        nodes = {n["id"]: n for n in g["nodes"]}
        self.assertEqual(nodes["decisions/wardrobe-D2"]["status"], "live")
        self.assertEqual(nodes["decisions/wardrobe-D2"]["replaces"], "D1")
        self.assertEqual(nodes["decisions/wardrobe-D1"]["status"], "replaced")
        self.assertEqual(nodes["decisions/wardrobe-D1"]["replaced_by"], "D2")
        self.assertIn(("decisions/wardrobe-D1", "decisions/wardrobe-D2", "replaced_by"), self._keys(g))
        for did in ("D1", "D2"):
            self.assertIn(("projects/wardrobe", f"decisions/wardrobe-{did}", "decision"), self._keys(g))

    def test_hub_without_decisions_is_unchanged(self):
        hub = "---\ntype: project\nname: wardrobe\n---\n# w\n\n## Key decisions\n- (none yet)\n"
        with tempfile.TemporaryDirectory() as td:
            g = self._build(self._vault(td, hub))
        self.assertFalse([n for n in g["nodes"] if n["type"] == "decision"])
        self.assertEqual({e["rel"] for e in g["edges"]}, {"wikilink"})
        for key in ("generated_at", "project_filter", "session_days", "nodes", "edges"):
            self.assertIn(key, g)

    def test_only_newest_live_decisions_are_shown(self):
        lines = "\n".join(f"- D{n} · 2026-12-01 · decision number {n}" for n in range(12, 0, -1))
        hub = f"---\ntype: project\nname: wardrobe\n---\n# w\n\n## Key decisions\n{lines}\n"
        with tempfile.TemporaryDirectory() as td:
            g = self._build(self._vault(td, hub))
        ids = {n["id"] for n in g["nodes"] if n["type"] == "decision"}
        self.assertEqual(len(ids), knowledge_graph.MAX_LIVE_DECISIONS)
        self.assertIn("decisions/wardrobe-D12", ids)
        self.assertNotIn("decisions/wardrobe-D1", ids)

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
        self.assertIn(("concepts/login-flow", "projects/wardrobe", "related"), self._keys(g))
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

    def test_briefing_says_what_replaced_what(self):
        with tempfile.TemporaryDirectory() as td:
            g = self._build(self._vault(td, HUB_WITH_DECISIONS))
        briefings = dashboard.build_node_briefings(
            g, {"by_project": {}}, {"project": "wardrobe", "vault_path": str(Path(td))}
        )
        text = json.dumps(briefings["decisions/wardrobe-D2"])
        self.assertIn("D2 is live; replaces D1", text)
        self.assertIn("D1 is replaced by D2", json.dumps(briefings["decisions/wardrobe-D1"]))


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


class TestParseDecisions(unittest.TestCase):
    def test_parse_lines(self):
        from decision import parse_decisions  # noqa: E402

        rows = parse_decisions(HUB_WITH_DECISIONS)
        self.assertEqual([r["id"] for r in rows], [2, 1])
        self.assertEqual(rows[0]["src"], "abc123")
        self.assertEqual(rows[0]["replaces"], 1)
        self.assertFalse(rows[0]["struck"])
        self.assertTrue(rows[1]["struck"])
        self.assertEqual(rows[1]["replaced_by"], 2)
        self.assertEqual(rows[1]["text"], "chose sqlite because it is simple")

    def test_unparseable_and_placeholder_lines_are_skipped(self):
        hub = "## Key decisions\n- (none yet)\n- not a decision\n- D7 · 2026-01-01\n"
        from decision import parse_decisions  # noqa: E402

        self.assertEqual(parse_decisions(hub), [])
        self.assertEqual(parse_decisions("# no section here\n"), [])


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
