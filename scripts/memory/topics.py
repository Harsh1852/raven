#!/usr/bin/env python3
"""topics.py — map a file a session wrote to a topic of its project. Rule-based.

Used by knowledge-extract.py. No model call, no network, no vault access.

  relative_path(raw, root, project) → "src/auth/login.py" or None
  topic_for(rel_path)               → "auth" | "orders" | ... or None

A topic comes from, in order:
  1. a keyword in the path (login/oauth → auth, migrations/.sql → database, ...)
  2. otherwise the first folder that is not a generic one (src/orders/x.py → orders)
Files with neither, and tool/memory files (.raven/, .claude/, lock files, ...), get none.
"""
from __future__ import annotations

import pathlib
import re
from typing import Optional

# Folders and files that are tooling or generated output, not the project's own work.
IGNORED_DIRS = {
    ".raven", ".claude", ".git", ".venv", "venv", "env", "node_modules", "dist", "build",
    "out", "target", "coverage", "__pycache__", ".next", ".nuxt", ".cache", ".idea", ".vscode",
    ".pytest_cache", ".mypy_cache", ".tox", "site-packages", "vendor",
}
IGNORED_FILES = {
    "claude.md", "agents.md", "gemini.md", ".cursorrules", ".ds_store",
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "pipfile.lock",
    "uv.lock", "cargo.lock", "go.sum", "composer.lock", "gemfile.lock",
}
IGNORED_SUFFIXES = (".min.js", ".min.css", ".map", ".pyc", ".log", ".tmp")

# Folder names too generic to name a topic; skipped when looking for one.
GENERIC_DIRS = {
    "src", "source", "lib", "libs", "app", "apps", "packages", "internal", "pkg", "cmd",
    "main", "java", "kotlin", "scala", "com", "org", "net", "io", "utils", "util", "helpers",
    "common", "shared", "core", "scripts", "bin", "tools", "modules", "public", "static",
    "assets", "resources", "res", "include", "server", "client", "backend",
}

# A keyword is a whole path token: tokens split on / . _ - and on camelCase.
_B = r"(?:^|(?<=[/._\- ]))"
_E = r"(?=$|[/._\- ])"


def _kw(*words: str) -> re.Pattern:
    return re.compile(_B + "(?:" + "|".join(words) + ")" + _E)


# First match wins, so the order matters. Tests are matched last: tests/test_auth.py → auth.
KEYWORD_TOPICS: list[tuple[re.Pattern, str]] = [
    (_kw("auth", "authn", "authz", "login", "logout", "signin", "signup", "sign in", "oauth",
         "oauth2", "sso", "saml", "oidc", "jwt", "password", "passwords", "credential",
         "credentials", "permission", "permissions", "rbac", "acl"), "auth"),
    (_kw("security", "secret", "secrets", "encrypt", "encryption", "crypto", "cve",
         "sanitize", "guard", "guards", "firewall"), "security"),
    (_kw("payment", "payments", "billing", "invoice", "invoices", "stripe", "paypal",
         "subscription", "subscriptions", "refund", "refunds"), "payments"),
    (_kw("db", "database", "databases", "migration", "migrations", "migrate", "schema",
         "schemas", "sql", "postgres", "postgresql", "mysql", "sqlite", "mongo", "mongodb",
         "redis", "prisma", "orm", "alembic", "seed", "seeds"), "database"),
    (_kw("api", "apis", "route", "routes", "router", "routers", "endpoint", "endpoints",
         "controller", "controllers", "graphql", "grpc", "openapi", "swagger", "rest"), "api"),
    (_kw("workflows", "ci", "jenkinsfile", "gitlab ci"), "ci"),
    (_kw("deploy", "deployment", "deployments", "docker", "dockerfile", "compose", "k8s",
         "kubernetes", "helm", "terraform", "infra", "infrastructure", "aws", "gcp", "azure",
         "cloudflare", "vercel", "netlify", "serverless", "ansible"), "deploy"),
    (_kw("pipeline", "pipelines", "queue", "queues", "worker", "workers", "job", "jobs",
         "cron", "scheduler", "kafka", "celery", "stream", "streams", "etl"), "pipelines"),
    (_kw("ui", "frontend", "page", "pages", "component", "components", "view", "views",
         "screen", "screens", "layout", "layouts", "style", "styles", "theme", "tsx", "jsx",
         "vue", "svelte", "css", "scss", "sass", "less"), "ui"),
    (_kw("docs", "doc", "documentation", "readme", "changelog"), "docs"),
    (_kw("test", "tests", "spec", "specs", "__tests__", "e2e", "fixtures"), "tests"),
]

# Icon key for the vault graph (assets/kg-icons). Folder topics use "code".
TOPIC_ICONS = {
    "auth": "login", "security": "security", "payments": "money", "database": "database",
    "api": "api", "ci": "workflow", "deploy": "cloud", "pipelines": "workflow", "ui": "ui",
    "docs": "concept", "tests": "code",
}

_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_WIN_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]|^\\\\")


def _pure(raw: str):
    if _WIN_ABS_RE.match(raw) or ("\\" in raw and "/" not in raw):
        return pathlib.PureWindowsPath(raw)
    return pathlib.PurePosixPath(raw)


def _parts(p) -> list[str]:
    parts = list(p.parts)
    if p.is_absolute() and parts:
        parts = parts[1:]  # drop the drive / root
    return [x for x in parts if x not in ("", ".")]


def relative_path(raw: str, root: Optional[str], project: str = "") -> Optional[str]:
    """Path relative to the project root, with / separators. None if it is outside it.

    Paths in session notes are absolute (the file_path the edit tools were given).
    They are made relative to `root` (case-insensitive, so Windows paths match).
    If that fails, the path is cut after a folder named like the project. A path
    that is neither is outside the project, and dropped, so folder names above the
    project (your home, Documents, ...) never become topics.
    """
    raw = (raw or "").strip().strip("`")
    if not raw:
        return None
    p = _pure(raw)
    parts = _parts(p)
    if not parts:
        return None
    if not p.is_absolute():
        return "/".join(parts)
    if root:
        rparts = [x.casefold() for x in _parts(_pure(str(root)))]
        if rparts and [x.casefold() for x in parts[: len(rparts)]] == rparts and len(parts) > len(rparts):
            return "/".join(parts[len(rparts):])
    if project:
        low = [x.casefold() for x in parts]
        name = project.casefold()
        if name in low[:-1]:
            i = len(low) - 1 - low[::-1].index(name, 1)  # last folder with the project's name
            if i < len(parts) - 1:
                return "/".join(parts[i + 1:])
    return None


def is_ignored(rel: str) -> bool:
    parts = rel.split("/")
    name = parts[-1].casefold()
    if any(d.casefold() in IGNORED_DIRS for d in parts[:-1]):
        return True
    return name in IGNORED_FILES or name.endswith(IGNORED_SUFFIXES)


def _tokens(rel: str) -> str:
    """'web/src/pages/CheckoutPage.tsx' → 'web/src/pages/checkout page.tsx' (lower case)."""
    return _CAMEL_RE.sub(" ", rel).lower()


def slug(s: str) -> str:
    return _SLUG_RE.sub("-", s.lower()).strip("-")[:40]


def topic_for(rel: str) -> Optional[str]:
    """Topic for a project-relative path, or None."""
    if not rel or is_ignored(rel):
        return None
    text = _tokens(rel)
    for rx, topic in KEYWORD_TOPICS:
        if rx.search(text):
            return topic
    for folder in rel.split("/")[:-1]:  # folders only, never the file name
        if folder.casefold() in GENERIC_DIRS or folder.startswith("."):
            continue
        s = slug(_CAMEL_RE.sub("-", folder))
        if s:
            return s
    return None


def icon_for(topic: str) -> str:
    return TOPIC_ICONS.get(topic, "code")
