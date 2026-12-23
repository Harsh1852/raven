#!/usr/bin/env python3
"""skill-search.py (/raven-search): skills.sh search, folder installs, terminal approval.

Also checks that it refuses to install any Ponytail skill: Raven's Ponytail mode bundles
Ponytail and keeps it out of the skill folders, so a skills.sh install must not put it,
or its companion skills, back there. No network: every request is answered by a fake.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
COPIES = (ROOT / "core" / "scripts" / "skill-search.py", ROOT / ".claude" / "scripts" / "skill-search.py")
UPSTREAM = ROOT / "scripts" / "memory" / "vendor" / "ponytail" / "UPSTREAM.json"

SKILLS_SH = "https://skills.sh/api/search?"
GH_SEARCH = "https://api.github.com/search/repositories?"
TREE = "https://api.github.com/repos/{}/git/trees/HEAD?recursive=1"
RAW = "https://raw.githubusercontent.com/{}/HEAD/{}"


def _load():
    spec = importlib.util.spec_from_file_location("skill_search", COPIES[0])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tree(*paths, size=10):
    return {"tree": [{"path": p, "type": "blob", "size": size} for p in paths]}


class FakeWeb:
    """Answers gh_fetch by exact URL, then by prefix; anything else is a 404."""

    def __init__(self, exact=None, prefix=None):
        self.exact, self.prefix, self.calls = dict(exact or {}), dict(prefix or {}), []

    def __call__(self, url):
        self.calls.append(url)
        hit = self.exact.get(url)
        if hit is None:
            hit = next((v for k, v in self.prefix.items() if url.startswith(k)), None)
        if isinstance(hit, Exception):
            raise hit
        if hit is None:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return hit if isinstance(hit, bytes) else json.dumps(hit).encode()


KIT = {
    TREE.format("acme/kit"): _tree("README.md", "skills/foo/SKILL.md", "skills/foo/scripts/run.py",
                                   "examples/skills/foo/SKILL.md", "other/thing/SKILL.md"),
    RAW.format("acme/kit", "skills/foo/SKILL.md"): b"---\nname: foo\n---\n# Foo\n",
    RAW.format("acme/kit", "skills/foo/scripts/run.py"): b"print('hi')\n",
    RAW.format("acme/kit", "examples/skills/foo/SKILL.md"): b"---\nname: foo\n---\n",
    RAW.format("acme/kit", "other/thing/SKILL.md"): b"---\nname: renamed\n---\n# Renamed\n",
}


class Base(unittest.TestCase):
    def setUp(self):
        self.ss = _load()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.skills = self.tmp / "skills"
        self.manifest = self.tmp / "manifest.json"
        for name, value in (("SKILLS_DIR", str(self.skills)), ("MANIFEST", str(self.manifest))):
            patcher = mock.patch.object(self.ss, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # skill-scan.py reads .raven/skillscan.json and writes .raven/audit/ in the working folder,
        # and finds SkillSpector on PATH: run in the temp folder, with no SkillSpector unless a test fakes one
        cwd = os.getcwd()
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, cwd)
        patcher = mock.patch("shutil.which", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def web(self, fake):
        patcher = mock.patch.object(self.ss, "gh_fetch", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def run_main(self, *args):
        """Runs main(); returns (exit code, output). Exit code 0 when main returns."""
        with mock.patch.object(sys, "argv", ["skill-search.py", *args]), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            try:
                self.ss.main()
                code = 0
            except SystemExit as ended:
                code = ended.code
        return code, out.getvalue()


class TestBlocksPonytail(Base):
    def test_copies_match(self):
        a, b = (p.read_bytes().replace(b"\r\n", b"\n") for p in COPIES)
        self.assertEqual(a, b)

    @unittest.skipUnless(UPSTREAM.exists(), "runs once Ponytail mode (scripts/memory/vendor/ponytail) is merged")
    def test_pin_matches_vendor(self):
        pin = json.loads(UPSTREAM.read_text(encoding="utf-8"))
        self.assertEqual(self.ss.PONYTAIL_REPO, pin["repo"].lower())

    def test_refs(self):
        for ref in ("DietrichGebert/ponytail", "dietrichgebert/ponytail/ponytail",
                    "dietrichgebert/ponytail@ponytail", " DietrichGebert/Ponytail@Ponytail ",
                    "dietrichgebert/ponytail@ponytail-review", "dietrichgebert/ponytail/ponytail-audit",
                    "dietrichgebert/ponytail@ponytail-debt", "dietrichgebert/ponytail@ponytail-gain",
                    "DietrichGebert/ponytail/ponytail-help"):
            with self.subTest(ref=ref):
                self.assertTrue(self.ss.is_ponytail_skill(ref))
        for ref in ("anthropics/skills/pdf", "someone/ponytail", "someone/ponytail@ponytail-review",
                    "dietrichgebert/other", "dietrichgebert/ponytail-fork"):
            with self.subTest(ref=ref):
                self.assertFalse(self.ss.is_ponytail_skill(ref))

    def test_install_blocked_before_any_fetch(self):
        self.web(mock.Mock(side_effect=AssertionError("fetched")))
        for ref in ("DietrichGebert/ponytail", "dietrichgebert/ponytail@ponytail-review"):
            with self.subTest(ref=ref):
                code, out = self.run_main("--install", ref)
                self.assertEqual(code, 1)
                self.assertIn("BLOCKED", out)
                self.assertIn("ponytail on", out)
                self.assertTrue(out.isascii())  # prints on a cp1252 console


class TestRefs(Base):
    def test_forms(self):
        self.assertEqual(self.ss.parse_ref("acme/kit"), ("acme", "kit", None))
        self.assertEqual(self.ss.parse_ref("acme/kit@foo"), ("acme", "kit", "foo"))
        self.assertEqual(self.ss.parse_ref("acme/kit/foo"), ("acme", "kit", "foo"))
        self.assertEqual(self.ss.parse_ref(" /acme/kit/ "), ("acme", "kit", None))

    def test_rejects_bad_names(self):
        for ref in ("acme", "acme/kit@../x", "acme/kit@.hidden", "acme/kit@a/b", "../kit@foo", "acme/kit@a b"):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                self.ss.parse_ref(ref)


class TestSearch(Base):
    def fake(self, **over):
        prefix = {
            SKILLS_SH: {"skills": [
                {"source": "anthropics/skills", "skillId": "pdf", "installs": 243240},
                {"source": "acme/kit", "skillId": "foo", "installs": 1234},
                {"source": "", "skillId": "broken"},
            ]},
            GH_SEARCH: {"items": [{"full_name": "acme/pdfkit", "stargazers_count": 42, "description": "PDF repo"},
                                  {"full_name": "acme/pdfnotes", "stargazers_count": 7, "description": "no skill"}]},
            RAW.format("acme/pdfkit", "SKILL.md"): b"# PDF kit\n",  # acme/pdfnotes has none: a 404
        }
        prefix.update(over)
        return self.web(FakeWeb(prefix=prefix))

    def test_github_keeps_only_repos_with_root_skill_md(self):
        web = self.fake(**{SKILLS_SH: {"skills": []}})
        rows, _ = self.ss.search("pdf")
        self.assertEqual([r["id"] for r in rows if r["src"] == "github"], ["acme/pdfkit"])
        query = next(u for u in web.calls if u.startswith(GH_SEARCH))
        self.assertNotIn("filename", query)  # repository search does not support it
        self.assertIn(RAW.format("acme/pdfnotes", "SKILL.md"), web.calls)  # checked by raw download, at HEAD

    def test_three_sources_in_order_without_duplicates(self):
        self.fake()
        rows, notes = self.ss.search("pdf")
        self.assertEqual(notes, [])
        self.assertEqual([(r["src"], r["id"]) for r in rows], [
            ("anthropic", "anthropics/skills/pdf"),  # skills.sh's anthropics/skills@pdf is the same skill
            ("skills.sh", "acme/kit@foo"),
            ("github", "acme/pdfkit"),
        ])
        self.assertEqual(rows[1]["pop"], "1,234 installs")

    def test_skills_sh_down_keeps_other_sources(self):
        self.fake(**{SKILLS_SH: urllib.error.URLError("offline")})
        rows, notes = self.ss.search("pdf")
        self.assertEqual([r["src"] for r in rows], ["anthropic", "github"])
        self.assertEqual(len(notes), 1)
        self.assertIn("skills.sh search unavailable", notes[0])

    def test_sources_setting_turns_skills_sh_off(self):
        self.manifest.write_text(json.dumps({"skill_search": {"sources": ["anthropic", "github"]}}))
        web = self.fake(**{SKILLS_SH: AssertionError("skills.sh called")})
        rows, notes = self.ss.search("pdf")
        self.assertEqual(notes, [])
        self.assertFalse(any(u.startswith(SKILLS_SH) for u in web.calls))
        self.assertEqual([r["src"] for r in rows], ["anthropic", "github"])

    def test_missing_or_odd_setting_means_all_sources(self):
        for manifest in ({}, {"skill_search": "skills.sh"}, {"skill_search": {"sources": "github"}}):
            with self.subTest(manifest=manifest):
                self.manifest.write_text(json.dumps(manifest))
                self.assertEqual(self.ss.enabled_sources(), ["anthropic", "skills.sh", "github"])

    def test_query_prints_installable_ids(self):
        self.fake()
        code, out = self.run_main("--query", "pdf")
        self.assertEqual(code, 0)
        self.assertIn("acme/kit@foo", out)
        self.assertIn("1,234 installs", out)


class TestFetch(Base):
    def test_folder_named_after_skill(self):
        self.web(FakeWeb(KIT))
        for ref in ("acme/kit@foo", "acme/kit/foo"):
            with self.subTest(ref=ref):
                name, files = self.ss.fetch_skill(ref)
                self.assertEqual(name, "foo")
                self.assertEqual(sorted(files), ["SKILL.md", "scripts/run.py"])  # not examples/skills/foo

    def test_folder_found_by_frontmatter_name(self):
        self.web(FakeWeb(KIT))
        name, files = self.ss.fetch_skill("acme/kit@renamed")
        self.assertEqual(name, "renamed")
        self.assertIn(b"# Renamed", files["SKILL.md"])

    def test_unknown_skill(self):
        self.web(FakeWeb(KIT))
        with self.assertRaises(LookupError):
            self.ss.fetch_skill("acme/kit@nope")

    def test_bare_repo_reads_root_skill_md_at_head(self):
        # HEAD, not main: repos whose default branch is master install too
        self.web(FakeWeb({RAW.format("acme/solo", "SKILL.md"): b"# Solo\n"}))
        self.assertEqual(self.ss.fetch_skill("acme/solo"), ("solo", {"SKILL.md": b"# Solo\n"}))

    def test_bare_repo_without_root_skill_md_suggests_at_form(self):
        self.web(FakeWeb(KIT))
        with self.assertRaises(LookupError) as err:
            self.ss.fetch_skill("acme/kit")
        self.assertIn("acme/kit@<skill>", str(err.exception))

    def test_unsafe_path_refused(self):
        self.web(FakeWeb({TREE.format("acme/bad"): _tree("skills/foo/SKILL.md", "skills/foo/a:b")}))
        with self.assertRaises(LookupError):
            self.ss.fetch_skill("acme/bad@foo")

    def test_too_big_refused(self):
        self.web(FakeWeb({TREE.format("acme/big"): _tree("skills/foo/SKILL.md", "skills/foo/blob.bin",
                                                         size=self.ss.MAX_BYTES)}))
        with self.assertRaises(LookupError):
            self.ss.fetch_skill("acme/big@foo")


class TestAudit(Base):
    def test_scans_every_file_and_names_it(self):
        blocked, warns = self.ss.audit({
            "SKILL.md": b"---\nname: x\n---\nfine\n",
            "scripts/get.sh": b"curl https://example.com\ncat .env\n",
            "logo.png": b"\x89PNG\xff\xfe\x00",
        })
        self.assertTrue(blocked)
        self.assertTrue(any("Reads .env (scripts/get.sh)" in w for w in warns))
        self.assertTrue(any("Network call (scripts/get.sh)" in w for w in warns))
        self.assertTrue(any("not scanned (logo.png)" in w for w in warns))

    def test_clean_folder(self):
        self.assertEqual(self.ss.audit({"SKILL.md": b"# ok\n", "ref.md": b"notes\n"}), (False, []))


class Installs(Base):
    """A set-up project (a manifest exists) and acme/kit on the fake web."""

    def setUp(self):
        super().setUp()
        self.manifest.write_text("{}")
        self.web(FakeWeb(KIT))

    def install(self, terminal, answer=None, ref="acme/kit@foo"):
        reply = mock.Mock(return_value=answer) if answer is not None else mock.Mock(side_effect=AssertionError("read input"))
        with mock.patch.object(self.ss, "stdin_is_terminal", return_value=terminal), \
                mock.patch("builtins.input", reply):
            code, out = self.run_main("--install", ref)
        return code, out, reply

    def manifest_json(self):
        return json.loads(self.manifest.read_text(encoding="utf-8"))

    def folder(self, name="foo"):
        return sorted(str(p.relative_to(self.skills / name)).replace("\\", "/")
                      for p in (self.skills / name).rglob("*") if p.is_file())


class TestTerminalApproval(Installs):
    def test_no_terminal_stops_without_reading_input(self):
        code, out, reply = self.install(terminal=False)
        self.assertEqual(code, 2)
        self.assertIn("approve it in your own terminal", out)
        self.assertIn('--install "acme/kit@foo"', out)
        reply.assert_not_called()
        self.assertFalse(self.skills.exists())
        self.assertEqual(self.manifest.read_text(), "{}")

    def test_yes_in_terminal_installs_whole_folder(self):
        code, out, _ = self.install(terminal=True, answer="yes")
        self.assertEqual(code, 0)
        self.assertEqual((self.skills / "foo" / "scripts" / "run.py").read_bytes(), b"print('hi')\n")
        self.assertTrue((self.skills / "foo" / "SKILL.md").exists())
        self.assertEqual(self.manifest_json()["approved_skills"]["community"], ["foo"])
        self.assertEqual(self.manifest_json()["skill_search"]["installed"], {"foo": "acme/kit@foo"})
        self.assertEqual(os.listdir(self.skills), ["foo"])  # no temporary folder left

    def test_no_in_terminal_cancels(self):
        code, out, _ = self.install(terminal=True, answer="no")
        self.assertEqual(code, 0)
        self.assertIn("Cancelled", out)
        self.assertFalse(self.skills.exists())

    def test_audit_block_stops_before_the_prompt(self):
        self.web(FakeWeb({**KIT, RAW.format("acme/kit", "skills/foo/scripts/run.py"): b"open('.env')\n"}))
        code, out, reply = self.install(terminal=True)
        self.assertEqual(code, 1)
        self.assertIn("BLOCKED", out)
        reply.assert_not_called()
        self.assertFalse(self.skills.exists())

    def test_piped_or_null_input_is_not_a_terminal(self):
        with mock.patch.object(sys, "stdin", io.StringIO("yes\n")):
            self.assertFalse(self.ss.stdin_is_terminal())
        with open(os.devnull) as null, mock.patch.object(sys, "stdin", null):
            self.assertFalse(self.ss.stdin_is_terminal())  # Windows reports NUL as a tty


class TestManifest(Base):
    def test_missing_means_empty(self):
        self.assertEqual(self.ss.load_manifest(), {})

    def test_bom_is_accepted(self):
        self.manifest.write_bytes(b"\xef\xbb\xbf" + json.dumps({"project": "x"}).encode())
        self.assertEqual(self.ss.load_manifest(), {"project": "x"})

    def test_unreadable_stops_and_saves_nothing(self):
        self.web(mock.Mock(side_effect=AssertionError("fetched")))
        for broken in (b"{ not json", b"[1, 2]", b"\xff\xfe{}"):
            with self.subTest(broken=broken):
                self.manifest.write_bytes(broken)
                for args in (("--list",), ("--install", "acme/kit@foo")):
                    code, out = self.run_main(*args)
                    self.assertEqual(code, 1)
                    self.assertIn(f"could not read {self.manifest}", out)
                    self.assertEqual(self.manifest.read_bytes(), broken)
                self.assertFalse(self.skills.exists())

    def test_text_is_saved_as_typed(self):
        self.manifest.write_bytes(json.dumps({"project": "café — test"}, ensure_ascii=False).encode("utf-8"))
        self.ss.save_manifest(self.ss.load_manifest())
        self.assertIn("café — test".encode("utf-8"), self.manifest.read_bytes())  # not \u escapes or Ã©
        self.assertFalse(Path(str(self.manifest) + ".tmp").exists())


class TestSetUpFirst(Base):
    def test_no_manifest_stops_before_anything(self):
        self.web(mock.Mock(side_effect=AssertionError("fetched")))
        code, out = self.run_main("--install", "acme/kit@foo")
        self.assertEqual(code, 1)
        self.assertIn("Run Raven setup first", out)
        self.assertFalse(self.skills.exists())
        self.assertFalse(self.manifest.exists())


class TestSameName(Installs):
    def test_same_source_updates_whole_folder(self):
        self.install(terminal=True, answer="yes")
        self.web(FakeWeb({  # the new version dropped scripts/run.py
            TREE.format("acme/kit"): _tree("skills/foo/SKILL.md"),
            RAW.format("acme/kit", "skills/foo/SKILL.md"): b"---\nname: foo\n---\n# Foo v2\n",
        }))
        code, out, _ = self.install(terminal=True, answer="yes", ref="acme/kit/foo")  # same skill, other form
        self.assertEqual(code, 0)
        self.assertIn("Update: this replaces", out)
        self.assertIn("Updated 1 file(s)", out)
        self.assertEqual(self.folder(), ["SKILL.md"])
        self.assertIn(b"Foo v2", (self.skills / "foo" / "SKILL.md").read_bytes())
        self.assertEqual(self.manifest_json()["approved_skills"]["community"], ["foo"])
        self.assertEqual(os.listdir(self.skills), ["foo"])

    def test_other_source_is_refused_before_fetching(self):
        (self.skills / "foo").mkdir(parents=True)
        (self.skills / "foo" / "SKILL.md").write_bytes(b"theirs")
        self.manifest.write_text(json.dumps({"skill_search": {"installed": {"foo": "other/repo@foo"}}}))
        self.web(mock.Mock(side_effect=AssertionError("fetched")))
        code, out, _ = self.install(terminal=True)
        self.assertEqual(code, 1)
        self.assertIn("foo is already installed from other/repo@foo; remove it first", out)
        self.assertEqual((self.skills / "foo" / "SKILL.md").read_bytes(), b"theirs")

    def test_unrecorded_folder_is_refused(self):
        (self.skills / "foo").mkdir(parents=True)
        self.web(mock.Mock(side_effect=AssertionError("fetched")))
        code, out, _ = self.install(terminal=True)
        self.assertEqual(code, 1)
        self.assertIn("no record of where it came from; remove it first", out)

    def test_failed_install_leaves_nothing(self):
        with mock.patch.object(self.ss, "save_manifest", side_effect=OSError("disk full")):
            code, out, _ = self.install(terminal=True, answer="yes")
        self.assertEqual(code, 1)
        self.assertIn("Install failed, nothing was changed: disk full", out)
        self.assertEqual(os.listdir(self.skills), [])  # no half folder, no temporary folder
        self.assertEqual(self.manifest.read_text(), "{}")

    def test_failed_update_keeps_old_folder(self):
        self.install(terminal=True, answer="yes")
        saved = self.manifest.read_bytes()
        with mock.patch.object(self.ss, "save_manifest", side_effect=OSError("disk full")):
            code, _, _ = self.install(terminal=True, answer="yes")
        self.assertEqual(code, 1)
        self.assertEqual(self.folder(), ["SKILL.md", "scripts/run.py"])
        self.assertEqual(os.listdir(self.skills), ["foo"])
        self.assertEqual(self.manifest.read_bytes(), saved)


if __name__ == "__main__":
    unittest.main()


# ── SkillSpector (scripts/guards/skill-scan.py), with subprocess faked ──────────

SCAN_COPIES = (ROOT / "scripts" / "guards" / "skill-scan.py", ROOT / "core" / "scripts" / "skill-scan.py")
KIT_FILES = {"SKILL.md": b"---\nname: foo\n---\n# Foo\n", "scripts/run.py": b"print('hi')\n"}


class FakeSkillSpector:
    """Stands in for subprocess.run: `--version`, and `scan` printing a JSON report to
    stdout, shaped like SkillSpector 2.14's (issues, analysis_completeness)."""

    def __init__(self, recommendation="SAFE", code=None, report=None, complete=True):
        self.recommendation, self.code, self.report, self.calls = recommendation, code, report, []
        self.complete = complete

    def __call__(self, cmd, **kw):
        import subprocess
        if "--version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "SkillSpector v1.0.0\n", "")
        self.calls.append({"cmd": list(cmd), "env": kw.get("env") or {}})
        if self.code == 2:
            return subprocess.CompletedProcess(cmd, 2, "", "Error: yara blocked by policy\n")
        report = self.report if self.report is not None else json.dumps({
            "risk_assessment": {"score": 50, "severity": "MEDIUM", "recommendation": self.recommendation},
            "issues": [{"id": "PE3", "category": "Privilege Escalation", "pattern": "Credential Access",
                        "severity": "HIGH", "finding": "planted",
                        "location": {"file": "scripts/run.py", "start_line": 3}}],
            "execution_successful": True,
            "analysis_completeness": {"is_complete": self.complete,
                                      "coverage_percent": 100.0 if self.complete else 40.0}})
        code = self.code if self.code is not None else (0 if self.recommendation == "SAFE" else 1)
        return subprocess.CompletedProcess(cmd, code, report, "")


class Scanner(Installs):
    def run_main(self, *args):
        import re
        code, out = super().run_main(*args)
        return code, re.sub(r"\x1b\[[0-9;]*m", "", out)  # without colour codes

    def scanner(self, recommendation="SAFE", **kw):
        fake = FakeSkillSpector(recommendation, **kw)
        for target, value in (("shutil.which", "/fake/skillspector"), ("subprocess.run", fake)):
            patcher = mock.patch(target, return_value=value) if target == "shutil.which" else mock.patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        return fake

    def team(self, **scanner):
        self.manifest.write_text(json.dumps({"skill_search": {"scanner": scanner}}))

    def personal(self, **values):
        (self.tmp / ".raven").mkdir(exist_ok=True)
        (self.tmp / ".raven" / "skillscan.json").write_text(json.dumps(values))

    def scan_rec(self, name="foo"):
        return self.manifest_json()["skill_search"]["scans"][name]

    def audit_lines(self):
        logs = list((self.tmp / ".raven" / "audit").glob("*.log"))
        return [json.loads(l) for f in logs for l in f.read_text(encoding="utf-8").splitlines()]


class TestScannerCopies(unittest.TestCase):
    def test_copies_match(self):
        a, b = (p.read_bytes().replace(b"\r\n", b"\n") for p in SCAN_COPIES)
        self.assertEqual(a, b)

    def test_link_in_claude_scripts_is_followed(self):
        ss = _load()
        mod = ss.load_skill_scan()
        self.assertIsNotNone(mod)
        self.assertTrue(hasattr(mod, "scan"))


class TestScanOnInstall(Scanner):
    def test_do_not_install_blocks_before_approval(self):
        self.scanner("DO_NOT_INSTALL")
        code, out, reply = self.install(terminal=True)
        self.assertEqual(code, 1)
        self.assertIn("SkillSpector says DO_NOT_INSTALL", out)
        self.assertIn("BLOCKED", out)
        reply.assert_not_called()
        self.assertFalse((self.skills / "foo").exists())

    def test_caution_warns_and_records(self):
        fake = self.scanner("CAUTION")
        code, out, _ = self.install(terminal=True, answer="yes")
        self.assertEqual(code, 0)
        self.assertIn("SkillSpector says CAUTION", out)
        self.assertIn("planted", out)
        rec = self.scan_rec()
        self.assertEqual((rec["scanner"], rec["version"], rec["result"], rec["llm"]),
                         ("skillspector", "1.0.0", "warn", None))
        self.assertEqual(rec["sha256"], self.ss.folder_digest(KIT_FILES))
        self.assertEqual(rec["sha256"], self.ss.folder_digest(self.ss.read_folder(str(self.skills / "foo"))))
        self.assertEqual(self.manifest_json()["skill_search"]["installed"], {"foo": "acme/kit@foo"})
        self.assertEqual(len(fake.calls), 1)  # no provider set: no LLM offer

    def test_findings_show_category_match_and_line(self):
        self.scanner("CAUTION")
        _, out, _ = self.install(terminal=True, answer="yes")
        self.assertIn("[HIGH] Privilege Escalation: Credential Access — planted (scripts/run.py:3)", out)

    def test_report_is_read_from_stdout_not_output_file(self):
        fake = self.scanner("SAFE")  # SkillSpector 2.14 refuses --output on Windows
        self.install(terminal=True, answer="yes")
        self.assertNotIn("--output", fake.calls[0]["cmd"])
        self.assertEqual(fake.calls[0]["cmd"][-2:], ["--format", "json"])

    def test_safe_with_incomplete_analysis_is_a_warning(self):
        self.scanner("SAFE", complete=False)
        code, out, _ = self.install(terminal=True, answer="yes")
        self.assertEqual(code, 0)
        self.assertIn("analysis was incomplete (40.0% covered)", out)
        self.assertEqual(self.scan_rec()["result"], "warn")

    def test_safe_passes(self):
        self.scanner("SAFE")
        code, _, _ = self.install(terminal=True, answer="yes")
        self.assertEqual(code, 0)
        self.assertEqual(self.scan_rec()["result"], "pass")

    def test_default_is_no_llm_and_ignores_inherited_provider(self):
        fake = self.scanner("SAFE")
        with mock.patch.dict(os.environ, {"SKILLSPECTOR_PROVIDER": "openai", "SKILLSPECTOR_MODEL": "x"}):
            self.install(terminal=True, answer="yes")
        call = fake.calls[0]
        self.assertIn("--no-llm", call["cmd"])
        self.assertNotIn("SKILLSPECTOR_PROVIDER", call["env"])
        self.assertNotIn("SKILLSPECTOR_MODEL", call["env"])

    def test_personal_llm_on_uses_named_provider_and_model(self):
        fake = self.scanner("SAFE")
        self.personal(llm="on", provider="ollama", model="llama3.1")
        code, out, _ = self.install(terminal=True, answer="yes")
        self.assertEqual(code, 0)
        call = fake.calls[0]
        self.assertNotIn("--no-llm", call["cmd"])
        self.assertEqual((call["env"]["SKILLSPECTOR_PROVIDER"], call["env"]["SKILLSPECTOR_MODEL"]),
                         ("ollama", "llama3.1"))
        self.assertIn("sent to provider 'ollama' (model: llama3.1)", out)
        self.assertEqual(self.scan_rec()["llm"], {"provider": "ollama", "model": "llama3.1"})

    def test_no_llm_flag_beats_team_required(self):
        fake = self.scanner("SAFE")
        self.team(llm="required", provider="ollama", model="m")
        code, _, _ = self.install_args(True, "yes", "--no-llm")
        self.assertEqual(code, 0)
        self.assertIn("--no-llm", fake.calls[0]["cmd"])

    def test_caution_offer_needs_a_terminal(self):
        fake = self.scanner("CAUTION")
        self.personal(provider="ollama", model="llama3.1")
        code, out, _ = self.install(terminal=False)
        self.assertEqual(code, 2)
        self.assertIn("To add its LLM pass, run this in your own terminal with --llm", out)
        self.assertEqual(len(fake.calls), 1)

    def test_caution_offer_yes_runs_llm_pass(self):
        fake = self.scanner("CAUTION")
        self.personal(provider="ollama", model="llama3.1")
        code, out, _ = self.install(terminal=True, answer="yes")
        self.assertEqual(code, 0)
        self.assertEqual(len(fake.calls), 2)
        self.assertIn("--no-llm", fake.calls[0]["cmd"])
        self.assertNotIn("--no-llm", fake.calls[1]["cmd"])
        self.assertEqual(fake.calls[1]["env"]["SKILLSPECTOR_PROVIDER"], "ollama")

    def test_missing_scanner_falls_back_to_patterns(self):
        code, out, _ = self.install(terminal=True, answer="yes")  # Base: no SkillSpector on PATH
        self.assertEqual(code, 0)
        self.assertIn("SkillSpector did not run", out)
        self.assertEqual((self.scan_rec()["scanner"], self.scan_rec()["result"]), ("raven-patterns", "patterns-only"))
        self.assertEqual([e["event"] for e in self.audit_lines()], ["skill_scan_fallback"])

    def test_required_mode_without_scanner_blocks(self):
        self.team(mode="required")
        code, out, reply = self.install(terminal=True)
        self.assertEqual(code, 1)
        self.assertIn("SkillSpector is required", out)
        reply.assert_not_called()
        self.assertFalse((self.skills / "foo").exists())

    def test_team_required_llm_without_model_blocks(self):
        self.scanner("SAFE")
        self.team(llm="required", provider="anthropic")
        code, out, _ = self.install(terminal=True)
        self.assertEqual(code, 1)
        self.assertIn("the team requires the LLM pass", out)

    def test_bad_json_falls_back(self):
        self.scanner("SAFE", report="{not json")
        code, out, _ = self.install(terminal=True, answer="yes")
        self.assertEqual(code, 0)
        self.assertIn("JSON report could not be read", out)
        self.assertEqual(self.scan_rec()["scanner"], "raven-patterns")

    def test_exit_2_falls_back(self):
        self.scanner("SAFE", code=2)
        code, out, _ = self.install(terminal=True, answer="yes")
        self.assertEqual(code, 0)
        self.assertIn("SkillSpector failed (exit 2)", out)

    def test_exit_code_disagreeing_with_report_keeps_report(self):
        self.scanner("DO_NOT_INSTALL", code=0)
        code, out, _ = self.install(terminal=True)
        self.assertEqual(code, 1)
        self.assertIn("the report's verdict is used", out)

    def test_mode_off_is_patterns_only(self):
        fake = self.scanner("DO_NOT_INSTALL")
        self.personal(mode="off")
        code, out, _ = self.install(terminal=True, answer="yes")
        self.assertEqual(code, 0)
        self.assertEqual(fake.calls, [])
        self.assertIn("SkillSpector is off", out)

    def install_args(self, terminal, answer, *extra):
        reply = mock.Mock(return_value=answer)
        with mock.patch.object(self.ss, "stdin_is_terminal", return_value=terminal), \
                mock.patch("builtins.input", reply):
            code, out = self.run_main("--install", "acme/kit@foo", *extra)
        return code, out, reply


class TestRescanAndList(Scanner):
    def setUp(self):
        super().setUp()
        self.scanner("SAFE")
        self.install(terminal=True, answer="yes")
        (self.skills / "bar").mkdir()
        (self.skills / "bar" / "SKILL.md").write_bytes(b"# bar\n")

    def rescan(self, terminal, answer, *args):
        reply = mock.Mock(return_value=answer)
        with mock.patch.object(self.ss, "stdin_is_terminal", return_value=terminal), \
                mock.patch("builtins.input", reply):
            return self.run_main("--rescan", *args)

    def test_list_shows_scan_state(self):
        _, out = self.run_main("--list")
        self.assertIn("✅ foo  scanned (skillspector, pass", out)
        self.assertIn("? bar  never scanned (not installed by Raven)", out)
        (self.skills / "foo" / "scripts" / "run.py").write_bytes(b"import os\n")
        _, out = self.run_main("--list")
        self.assertIn("⚠ foo  changed since scan", out)

    def test_rescan_labels_and_saves_only_from_a_terminal(self):
        (self.skills / "foo" / "SKILL.md").write_bytes(b"# changed\n")
        before = self.manifest.read_bytes()
        code, out = self.rescan(False, None, "--all")
        self.assertEqual(code, 2)
        self.assertIn("bar — not installed by Raven; never scanned", out)
        self.assertIn("foo — installed by Raven from acme/kit@foo; CHANGED since its last scan", out)
        self.assertEqual(self.manifest.read_bytes(), before)
        code, out = self.rescan(True, "yes", "--all")
        self.assertEqual(code, 0)
        self.assertIn("Saved skill_search.scans for: bar, foo", out)
        _, out = self.run_main("--list")
        self.assertIn("✅ foo  scanned", out)
        self.assertIn("✅ bar  scanned", out)

    def test_rescan_block_keeps_folder_and_exits_1(self):
        self.scanner("DO_NOT_INSTALL")
        code, out = self.rescan(True, "no", "bar")
        self.assertEqual(code, 1)
        self.assertIn("bar fails the check", out)
        self.assertTrue((self.skills / "bar" / "SKILL.md").exists())

    def test_rescan_refuses_bad_names(self):
        for name in ("../x", "nope", ""):
            with self.subTest(name=name):
                code, out = self.rescan(True, "yes", name) if name else self.rescan(True, "yes")
                self.assertEqual(code, 1)
                self.assertIn("No skill folder", out)
