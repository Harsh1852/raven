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

try:
    from decision import parse_decisions  # noqa: E402
except ImportError:  # decision.py not present in this checkout: graph builds without decisions
    parse_decisions = None  # type: ignore

TYPE_DIRS = {
    "project": PROJECTS,
    "concept": CONCEPTS,
    "decision": DECISIONS,
    "session": SESSIONS,
}

MAX_LIVE_DECISIONS = 10  # per project; replaced ones are shown only when a shown decision points at them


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


def _decision_nodes(project: str, hub_rel: str, hub_text: str) -> tuple[list[dict], list[dict]]:
    """Decision nodes and edges for one project hub. Returns ([], []) when there is nothing to show."""
    if parse_decisions is None:
        return [], []
    try:
        rows = parse_decisions(hub_text)
    except Exception:
        return [], []
    if not rows:
        return [], []
    by_id = {r["id"]: r for r in rows}
    live = sorted((r for r in rows if not r["struck"]), key=lambda r: -r["id"])[:MAX_LIVE_DECISIONS]
    shown = {r["id"]: r for r in live}
    for r in live:  # a shown decision keeps the one it replaced, so the chain stays readable
        old = by_id.get(r["replaces"]) if r["replaces"] is not None else None
        if old is not None:
            shown.setdefault(old["id"], old)
    hub_id = f"projects/{project}"
    nodes: list[dict] = []
    edges: list[dict] = []
    for did in sorted(shown, reverse=True):
        r = shown[did]
        nid = f"decisions/{project}-D{did}"
        status = "replaced" if r["struck"] else "live"
        text = r["text"]
        nodes.append({
            "id": nid,
            "label": f"D{did}: {text[:60]}" + ("…" if len(text) > 60 else ""),
            "type": "decision",
            "path": hub_rel,
            "tags": ["decision", status],
            "icon": None,
            "decision_id": f"D{did}",
            "status": status,
            "date": r["date"],
            "text": text,
            "replaces": f"D{r['replaces']}" if r["replaces"] is not None else None,
            "replaced_by": f"D{r['replaced_by']}" if r["replaced_by"] is not None else None,
        })
        edges.append({"source": hub_id, "target": nid, "rel": "decision"})
        old_id = r["replaces"]
        if old_id is not None and old_id in shown:
            # arrow runs old -> new: "D33 is replaced by D35"
            edges.append({"source": f"decisions/{project}-D{old_id}", "target": nid, "rel": "replaced_by"})
    return nodes, edges


def build_graph(project_filter: str | None = None, session_days: int | None = 30) -> dict:
    ensure_dirs()
    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    link_refs: list[tuple[str, str]] = []  # (source note, [[target]]) as written, for the broken-link check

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
                text = path.read_text(errors="replace")
            except OSError:
                continue
            meta, body = parse_frontmatter(text)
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
            if ntype == "project":
                hub_rel = str(path.relative_to(VAULT)) if str(path).startswith(str(VAULT)) else str(path)
                d_nodes, d_edges = _decision_nodes(path.stem, hub_rel, text)
                for dn in d_nodes:
                    nodes.setdefault(dn["id"], dn)
                edges.extend(d_edges)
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
                ensure_stub(target)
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
                    edges.append(
                        {"source": rel_id, "target": t, "rel": "related"}
                    )

    # Links whose target note does not exist on disk (checked against the vault, not the graph).
    dangling: list[dict] = []
    seen_refs: set[tuple[str, str]] = set()
    for source, target in link_refs:
        if (source, target) in seen_refs:
            continue
        seen_refs.add((source, target))
        if not _link_target_exists(target):
            dangling.append({"source": source, "target": target})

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
    }


def format_dangling(graph: dict) -> str:
    """Plain-text broken-link report. Informational only."""
    rows = graph.get("dangling") or []
    if not rows:
        return "No broken links."
    lines = [f"{len(rows)} broken link(s): the target note does not exist"]
    lines += [f"  {r['source']} -> [[{r['target']}]]" for r in rows]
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
