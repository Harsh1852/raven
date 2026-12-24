#!/usr/bin/env python3
"""
knowledge_graph.py — scan RavenVault markdown → knowledge-graph.json
TRACKED: docs/DEPRECATIONS.md — vault note map, not code OKF; do not delete this version.

Usage:
  python3 knowledge_graph.py
  python3 knowledge_graph.py --project fin-processor
  python3 knowledge_graph.py --days 30
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import re
import sys
import time

_PKG_DIR = pathlib.Path(__file__).resolve().parent
_SCRIPT_DIR = _PKG_DIR.parent  # scripts/ — vault_common lives here
for _d in (str(_PKG_DIR), str(_SCRIPT_DIR)):
    if _d not in sys.path:
        sys.path.insert(0, _d)

_HERE = __import__('pathlib').Path(__file__).resolve().parent
for _d in (_HERE, _HERE.parent / 'memory', _HERE.parent / 'routing'):
    if str(_d) not in sys.path:
        sys.path.insert(0, str(_d))
from vault_common import (  # noqa: E402
    CONCEPTS,
    DECISIONS,
    GRAPH_DIR,
    PROJECTS,
    SESSIONS,
    VAULT,
    ensure_dirs,
    extract_wikilinks,
    parse_frontmatter,
)

HIDDEN_PROPOSALS = {"confirmed", "rejected", "expired"}  # proposal notes not drawn

# Hubs: a project points at its concepts, sessions and the decisions no concept holds; a
# concept points at its decisions. Notes that sit under a project: their [[projects/x]]
# link is drawn project -> note.
# (Decision notes from decision.py get their edges from front matter; this covers older ones.)
_CHILD_OF_PROJECT = {"concept", "session", "decision"}


_TOP_FILE_RE = re.compile(r"^- `([^`]+)`")


def _note_files(text: str, heading: str) -> list[str]:
    """Paths listed as "- `path`" under every "### <heading>" / "## <heading>" in a note."""
    out: list[str] = []
    take = False
    for line in text.splitlines():
        if line.startswith("#"):
            take = line.lstrip("#").strip().lower() == heading.lower()
            continue
        if take:
            m = _TOP_FILE_RE.match(line.strip())
            if m:
                out.append(m.group(1).strip())
    return out


def _norm_path(path: str) -> str:
    return re.sub(r"/+", "/", path.replace("\\", "/").strip()).casefold()


def _meta_list(raw: str) -> list[str]:
    """'[orders, api]' / 'D1, D2' → ['orders', 'api'] / ['D1', 'D2']."""
    return [p.strip() for p in (raw or "").strip("[]").split(",") if p.strip()]

# Decision nodes come only from note files in decisions/, as on main. The
# "## Key decisions" lines in project hubs feed the memory card, not the graph.
TYPE_DIRS = {
    "project": PROJECTS,
    "concept": CONCEPTS,
    "decision": DECISIONS,
    "session": SESSIONS,
}


def _node_id(rel: str) -> str:
    rel = rel.strip()
    # frontmatter `related:` may be written as [[target]] or "[[target]]"
    rel = rel.strip("\"'")
    if rel.startswith("[[") and rel.endswith("]]"):
        rel = rel[2:-2]
    rel = rel.replace("\\", "/").lstrip("./")
    if rel.endswith(".md"):
        rel = rel[:-3]
    # normalize wikilink targets
    return rel.split("|")[0].strip()


def _read_note(path: pathlib.Path) -> str:
    """Vault notes are UTF-8 (decision and concept notes) or the Windows default
    encoding (hubs and session notes written with it). UTF-8 first, so a label like
    'D2 · …' is not shown as 'D2 Â· …'; else cp1252."""
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _session_too_old(path: pathlib.Path, days: int | None) -> bool:
    if days is None:
        return False
    try:
        mtime = datetime.datetime.fromtimestamp(path.stat().st_mtime)
        return mtime < datetime.datetime.now() - datetime.timedelta(days=days)
    except OSError:
        return False


_LOCAL_ROOTS = (
    "AntiGravity_Projects",
    "Projects",
    "Developer",
    "src",
    "code",
)
_SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "dist",
    "build",
    "__pycache__",
    ".tox",
    "site-packages",
}


_DISCOVERY_CACHE: dict = {"at": 0.0, "depth": None, "rows": None, "error": ""}
LAST_DISCOVERY_ERROR = ""


def discovery_error() -> str:
    """Empty when the last local-repo scan succeeded."""
    return LAST_DISCOVERY_ERROR


def list_local_git_repos(max_depth: int = 3) -> list[dict]:
    """Git repos and Raven projects under the known local roots, plus the registry.

    A directory counts when it has `.git` or `.raven/manifest.json`. Results are
    cached for 60 seconds so one dashboard render does not walk the tree three times.
    One row per case-insensitive folder name. Shallower path wins.
    """
    global LAST_DISCOVERY_ERROR
    now = time.monotonic()
    cached = _DISCOVERY_CACHE
    if cached["rows"] is not None and cached["depth"] == max_depth and now - cached["at"] < 60:
        LAST_DISCOVERY_ERROR = cached["error"]
        return list(cached["rows"])
    try:
        rows = _scan_local_repos(max_depth)
    except Exception as exc:
        LAST_DISCOVERY_ERROR = f"{type(exc).__name__}: {exc}"
        cached.update(at=now, depth=max_depth, rows=[], error=LAST_DISCOVERY_ERROR)
        return []
    LAST_DISCOVERY_ERROR = ""
    cached.update(at=now, depth=max_depth, rows=rows, error="")
    return list(rows)


def _scan_local_repos(max_depth: int) -> list[dict]:
    found: dict[str, dict] = {}

    def consider(path: pathlib.Path) -> None:
        has_git = (path / ".git").exists()
        has_raven = (path / ".raven" / "manifest.json").is_file()
        if not has_git and not has_raven:
            return
        key = path.name.casefold()
        row = {"name": path.name, "path": str(path.resolve())}
        current = found.get(key)
        if current is None or len(pathlib.Path(row["path"]).parts) < len(pathlib.Path(current["path"]).parts):
            found[key] = row

    for root_name in _LOCAL_ROOTS:
        root = pathlib.Path.home() / root_name
        if not root.is_dir():
            continue
        for dirpath, dirnames, _files in os.walk(root, followlinks=False):
            current = pathlib.Path(dirpath)
            try:
                depth = len(current.relative_to(root).parts)
            except ValueError:
                depth = 0
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
            if depth > max_depth:
                dirnames[:] = []
                continue
            consider(current)

    registry = pathlib.Path.home() / ".raven" / "registry.json"
    if registry.is_file():
        try:
            payload = json.loads(registry.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        projects = payload.get("projects") if isinstance(payload, dict) else None
        rows = []
        if isinstance(projects, dict):
            rows = list(projects.values())
        elif isinstance(projects, list):
            rows = projects
        for row in rows:
            if not isinstance(row, dict):
                continue
            raw = row.get("path") or row.get("root") or ""
            if not raw:
                continue
            registered = pathlib.Path(raw).expanduser()
            if (registered / ".git").exists():
                consider(registered)
            elif registered.is_dir():
                key = registered.name.casefold()
                found.setdefault(key, {"name": registered.name, "path": str(registered.resolve())})

    return sorted(found.values(), key=lambda item: item["name"].casefold())


def _link_target_exists(target: str) -> bool:
    """True when a [[target]] points at a real file in the vault.

    Checks the disk, not the graph: sessions older than the window are not nodes
    but their notes still exist. A bare [[name]] is looked up in the four note folders.
    """
    base = target.split("#", 1)[0].strip()
    if not base:
        return True
    candidates = [VAULT / f"{base}.md", VAULT / base]
    if "/" not in base:
        candidates += [folder / f"{base}.md" for folder in TYPE_DIRS.values()]
    try:
        return any(c.is_file() for c in candidates)
    except OSError:
        return True  # cannot tell: do not report


def build_graph(project_filter: str | None = None, session_days: int | None = 30) -> dict:
    ensure_dirs()
    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    link_refs: list[tuple[str, str]] = []  # (source note, [[target]]) as written, for the broken-link check
    # A decision note links each of its topics to concepts/<project>-<topic>. That note is
    # written only once 2 files of the topic were written, so such links are "pending",
    # not broken.
    topic_links: set[tuple[str, str]] = set()
    note_ids: set[str] = set()  # nodes read from a real note (not link stubs)
    # Decision notes written by decision.py: their edges come from front matter (below),
    # not from the wikilinks in the note body.
    decision_meta: dict[str, dict] = {}
    # For session -> concept links: files a session wrote, files a concept lists.
    session_files: dict[str, tuple[str, list[str]]] = {}
    concept_files: dict[str, tuple[str, list[str]]] = {}

    def add_node(
        nid: str,
        ntype: str,
        path: str,
        label: str | None = None,
        tags=None,
        icon: str | None = None,
    ):
        if nid in nodes:
            # upgrade unknown stubs if we learn a better type/icon later
            existing = nodes[nid]
            if existing.get("type") in (None, "unknown") and ntype and ntype != "unknown":
                existing["type"] = ntype
            if icon and not existing.get("icon"):
                existing["icon"] = icon
            if label and existing.get("label") == nid.split("/")[-1]:
                existing["label"] = label
            return
        nodes[nid] = {
            "id": nid,
            "label": label or nid.split("/")[-1],
            "type": ntype,
            "path": path,
            "tags": tags or [ntype],
            "icon": icon,
        }

    def ensure_stub(target: str) -> None:
        """Placeholder node for a link target, typed by its folder prefix."""
        if target in nodes:
            return
        ttype = "unknown"
        for prefix, kind in (
            ("projects/", "project"),
            ("concepts/", "concept"),
            ("decisions/", "decision"),
            ("sessions/", "session"),
        ):
            if target.startswith(prefix):
                ttype = kind
                break
        add_node(target, ttype, f"{target}.md", label=target.split("/")[-1])

    for ntype, folder in TYPE_DIRS.items():
        if not folder.exists():
            continue
        for path in folder.glob("*.md"):
            if ntype == "session" and _session_too_old(path, session_days):
                continue
            try:
                text = _read_note(path)
            except OSError:
                continue
            meta, body = parse_frontmatter(text)
            if meta.get("source") == "hub-key-decisions" and meta.get("status") in HIDDEN_PROPOSALS:
                continue  # closed proposal: a confirmed one is already its D decision node
            rel_id = f"{folder.name}/{path.stem}"
            proj = meta.get("project") or ""
            if project_filter:
                if ntype == "project" and path.stem != project_filter:
                    # still include if linked later — skip primary filter for non-matching project hubs
                    continue
                if ntype != "project":
                    if proj and proj != project_filter and project_filter not in path.stem:
                        continue
                    if not proj and project_filter not in path.stem and project_filter not in text[:500]:
                        continue
            ntype_final = meta.get("type") or ntype
            if ntype_final == "decision" and meta.get("topics") and meta.get("project"):
                for t in meta["topics"].strip("[]").split(","):
                    if t.strip():
                        topic_links.add((rel_id, f"concepts/{meta['project'].strip()}-{t.strip()}"))
            tags = []
            if "tags" in meta:
                raw = meta["tags"].strip("[]")
                tags = [t.strip() for t in raw.split(",") if t.strip()]
            add_node(
                rel_id,
                ntype_final,
                (str(path.relative_to(VAULT)) if str(path).startswith(str(VAULT)) else str(path)),
                label=meta.get("name") or meta.get("title") or path.stem,
                tags=tags or [ntype_final],
                icon=meta.get("icon"),
            )
            note_ids.add(rel_id)
            if ntype_final == "session":
                session_files[rel_id] = ((meta.get("project") or "").strip(), _note_files(body, "Top files"))
            elif ntype_final == "concept":
                concept_files[rel_id] = ((meta.get("project") or "").strip(), _note_files(body, "Files"))
            structured = ntype_final == "decision" and bool(meta.get("project"))
            if ntype_final == "decision":
                nodes[rel_id]["status"] = (meta.get("status") or "live").strip()
            if structured:
                decision_meta[rel_id] = {
                    "project": meta["project"].strip(),
                    "topics": _meta_list(meta.get("topics", "")),
                    "replaces": _meta_list(meta.get("replaces", "")),
                }
            for link in extract_wikilinks(text):
                target = _node_id(link)
                if not target:
                    continue
                # skip anchors only
                if target.startswith("#"):
                    continue
                link_refs.append((rel_id, target))
                if target == rel_id:  # a note linking to itself is not an edge
                    continue
                if structured and target.startswith(("projects/", "concepts/", "decisions/")):
                    continue  # drawn from front matter after the scan
                ensure_stub(target)
                if ntype_final in _CHILD_OF_PROJECT and target.startswith("projects/"):
                    # block flow: the project is above its concepts and sessions
                    edges.append({"source": target, "target": rel_id, "rel": "wikilink"})
                    continue
                edges.append(
                    {"source": rel_id, "target": target, "rel": "wikilink"}
                )
            # frontmatter related:
            if meta.get("related"):
                for part in re.split(r"[, ]+", meta["related"]):
                    t = _node_id(part)
                    if not t or t.startswith("#"):
                        continue
                    link_refs.append((rel_id, t))
                    if t == rel_id:
                        continue
                    ensure_stub(t)  # same as wikilinks: every edge end is a node
                    if ntype_final in _CHILD_OF_PROJECT and t.startswith("projects/"):
                        edges.append({"source": t, "target": rel_id, "rel": "related"})
                        continue
                    edges.append(
                        {"source": rel_id, "target": t, "rel": "related"}
                    )

    # Links whose target note does not exist on disk (checked against the vault, not the graph).
    dangling: list[dict] = []
    pending: list[dict] = []
    seen_refs: set[tuple[str, str]] = set()
    for source, target in link_refs:
        if (source, target) in seen_refs:
            continue
        seen_refs.add((source, target))
        if not _link_target_exists(target):
            row = {"source": source, "target": target}
            (pending if (source, target) in topic_links else dangling).append(row)

    # Local clones that never got a RavenVault hub still appear as project nodes.
    if not project_filter:
        known = {nid.split("/")[-1].casefold() for nid in nodes if nid.startswith("projects/")}
        for repo in list_local_git_repos():
            if repo["name"].casefold() in known:
                continue
            add_node(
                f"projects/{repo['name']}",
                "project",
                repo["path"],
                label=repo["name"],
                tags=["project", "local-repo"],
            )
            known.add(repo["name"].casefold())

    _add_decision_edges(nodes, edges, decision_meta, note_ids, add_node)
    _add_session_concept_edges(edges, session_files, concept_files)

    # Attach vibe-coder icons (data-URI + emoji) for dashboard / exporters
    # icons.py sits next to this file (it was kg_icons.py before the dashboard/ move).
    try:
        from icons import enrich_node  # type: ignore
    except ImportError:
        enrich_node = None  # type: ignore

    # A session note repeats [[projects/x]] once per turn: merge identical edges, keep how many there were.
    merged: dict[tuple[str, str, str], dict] = {}
    for e in edges:
        key = (e["source"], e["target"], e["rel"])
        if key in merged:
            merged[key]["count"] += 1
        else:
            merged[key] = {**e, "count": 1}
    edges = list(merged.values())

    node_list = list(nodes.values())
    if enrich_node:
        node_list = [enrich_node(n) for n in node_list]

    return {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "project_filter": project_filter,
        "session_days": session_days,
        "nodes": node_list,
        "edges": edges,
        "dangling": dangling,
        "pending_concepts": pending,
    }


def _add_session_concept_edges(edges: list, session_files: dict, concept_files: dict) -> None:
    """session -> concept ("touched") when a file the session wrote is one the concept lists.

    Session notes hold absolute paths; concept notes hold paths relative to the project
    (src/orders/helpers.py), so a match is "the session path ends with /<concept path>".
    Only concepts of the session's own project (the `project:` of both notes) count, so two
    projects with a src/orders/ folder do not get each other's sessions. One edge per
    matching file; identical edges are merged later, so the count says how many files.
    """
    if not session_files or not concept_files:
        return
    for sid, (sproj, files) in session_files.items():
        if not sproj:
            continue
        mine = [(cid, cfiles) for cid, (cproj, cfiles) in concept_files.items()
                if cproj.casefold() == sproj.casefold()]
        for norm in dict.fromkeys(_norm_path(f) for f in files):  # one per file, however spelled
            path = "/" + norm.lstrip("/")
            for cid, cfiles in mine:
                if any(path.endswith("/" + _norm_path(c).lstrip("/")) for c in cfiles):
                    edges.append({"source": sid, "target": cid, "rel": "touched"})


def _add_decision_edges(nodes: dict, edges: list, decision_meta: dict, note_ids: set, add_node) -> None:
    """Edges for decision notes written by decision.py, from their front matter.

    - concept -> decision for each topic whose concept note exists;
    - project -> decision when none does (no topics, or the concepts are not written yet);
    - old -> new ("replaced_by") for each decision the note replaces.
    Any other edge between a project and such a decision is dropped, so a project points
    only at the decisions no concept holds.
    """
    if not decision_meta:
        return
    edges[:] = [
        e for e in edges
        if not (e["target"] in decision_meta and e["source"].startswith("projects/"))
        and not (e["source"] in decision_meta and e["target"].startswith("projects/"))
    ]
    for did, dm in decision_meta.items():
        proj = dm["project"]
        parents = [
            cid for cid in (f"concepts/{proj}-{t}" for t in dm["topics"])
            if cid in note_ids and nodes.get(cid, {}).get("type") == "concept"
        ]
        if parents:
            for cid in parents:
                edges.append({"source": cid, "target": did, "rel": "topic"})
        else:
            pid = f"projects/{proj}"
            if pid not in nodes:
                add_node(pid, "project", f"{pid}.md", label=proj)
            edges.append({"source": pid, "target": did, "rel": "decision"})
        for old in dm["replaces"]:
            oid = f"decisions/{proj}-{old}"
            if oid in nodes and oid != did:
                edges.append({"source": oid, "target": did, "rel": "replaced_by"})


def format_dangling(graph: dict) -> str:
    """Plain-text broken-link report. Informational only."""
    rows = graph.get("dangling") or []
    pending = graph.get("pending_concepts") or []
    if rows:
        lines = [f"{len(rows)} broken link(s): the target note does not exist"]
        lines += [f"  {r['source']} -> [[{r['target']}]]" for r in rows]
    else:
        lines = ["No broken links."]
    if pending:
        topics = sorted({r["target"] for r in pending})
        lines.append(f"pending concepts: {len(pending)} decision topic link(s) to {len(topics)} concept "
                     f"note(s) not written yet (knowledge-extract writes one once 2 files of a topic "
                     f"were written): {', '.join(t.split('/', 1)[1] for t in topics)}")
    return "\n".join(lines)


def write_graph(graph: dict, out: pathlib.Path | None = None) -> pathlib.Path:
    ensure_dirs()
    out = out or (GRAPH_DIR / "knowledge-graph.json")
    out.write_text(json.dumps(graph, indent=2))
    return out


def main() -> None:
    print(
        "graph.py writes vault *notes* JSON only. Code dashboard is xray.render_html → raven-dashboard.html.",
        file=sys.stderr,
    )
    ap = argparse.ArgumentParser(description="Build RavenVault knowledge-graph.json (notes, not code OKF)")
    ap.add_argument("--project", default=None)
    ap.add_argument("--days", type=int, default=30, help="Session node window (default 30)")
    ap.add_argument("--all-sessions", action="store_true", help="Include all sessions")
    ap.add_argument("--stdout", action="store_true")
    ap.add_argument(
        "--check-links",
        action="store_true",
        help="Print links to notes that do not exist, then exit 0. Writes nothing.",
    )
    args = ap.parse_args()
    days = None if args.all_sessions else args.days
    g = build_graph(project_filter=args.project, session_days=days)
    if args.check_links:
        print(format_dangling(g))
        return
    if args.stdout:
        print(json.dumps(g, indent=2))
    else:
        path = write_graph(g)
        print(f"Wrote {path} ({len(g['nodes'])} nodes, {len(g['edges'])} edges)")


if __name__ == "__main__":
    main()
