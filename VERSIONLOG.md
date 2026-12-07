# Raven — Version Update Log

Canonical version lives in `raven-core/VERSION`. Every release bumps that file,
adds an entry here (newest first), and must pass `scripts/check-version-consistency.py`
(CI: `raven-version-consistency-check`). Historical changelogs in `docs/` are
never rewritten — this file is the roll-up index.

## Unreleased — Cloudflare security-audit skill, vendored

Not a release: the version stays 6.1.4. Adds a deep, on-demand audit beside Raven's always-on shallow guards.

- `skills/security-audit/`: the 20 files of
  [cloudflare/security-audit-skill](https://github.com/cloudflare/security-audit-skill)
  `skills/security-audit/` at `c1c8a8c` (2026-09-14), copied unedited, plus its MIT
  `LICENSE` and `UPSTREAM.json` (commit, per-file sha256 over LF bytes, git blob).
  `.gitattributes` keeps the copy LF on every checkout.
- `scripts/ops/check-vendor-pins.py` (CI: `raven-vendor-pins-check`) verifies the
  security-audit pins: no edited, missing or extra file.
- Skill registry: a `security` domain with layering for `raven-security` (front door),
  `security-specialist` (persona Q&A) and `security-audit` (full audit on explicit
  request). `raven-security` hands full audits off and maps severities
  critical/high → P1, medium → P2, low/informational → P3.
- Routing: in `model-router.py`, full-audit asks ("security audit", "pentest", "pen test",
  "threat model", "audit the repo", "full security review") are COMPLEX, and any other
  "audit" / "vulnerability" ask is at least MEDIUM (before, "security audit this codebase"
  scored SIMPLE, which forces a Haiku subagent under Rule 8). "audit log / trail" and
  `npm audit`-style commands stay out. `triage-router.py` is unchanged: no audit hint, the
  model decides whether to offer `/raven-audit`.
- `/raven-audit` (`commands/raven-audit.md`) + `scripts/security/audit_run.py` (stdlib):
  `start [depth] --path --budget --model --out` resolves options → `.raven/audit.json` →
  org caps (`manifest.org.json` `security_audit`) → defaults (quick 15 / standard 50 /
  deep 120 agents, Sonnet, `~/security-audit-skill/<repo>/run-N`, repo minus mirrors and
  docs). `--dry-run` prints the Educate briefing and writes nothing; after `go ahead`,
  `start` writes the run folder and `.raven/state/audit-run.json` (4 h). `stop` ends the run. `validate findings|ledger` runs the
  vendored validators read-only on Windows, whose Node lacks `O_NOFOLLOW`.
- Interactive: `audit_run.py options` returns the missing questions (scope, depth, budget;
  2–4 valid choices each, recommended first, cost estimate) and the command asks
  them with `AskUserQuestion` (numbered list elsewhere). Org-capped choices are hidden;
  `start` refuses the same values. `set` saves project defaults, `status` and
  `last` print the active run and counts from the latest run. The go-ahead stays typed.
- Gates honour the marker: `route-gate.py` accepts it in place of the 600 s router stamp;
  `push-gate.py` allows run-folder writes, `mkdir` there and `node <skill>/validate-*.cjs`
  (repo writes still need go ahead) and ignores markers that point into the repo or live
  over 4 h; `raven-skill-gate.py` no longer gates paths outside the project root.
- Results feed Raven: `audit_run.py ingest --pending` (new `Stop` hook, async, a no-op
  unless the marker's run finished, stopped or expired; once per run) writes one
  counts-only `event: security_audit_run` row to `.raven/audit/` (settings, partial,
  verdict / severity / P-level counts, agents, validators, commits, versions, duration,
  estimate), runs `emit-violation.py` + `notify.py --event=incident` per confirmed
  critical/high (≤ 10), and appends an open entry to `docs/observations/security_log.md`
  for `/raven-harden`. `ingest --run DIR` does the same by hand. Dashboard label
  `security_audit_run`; PRIVACY.md says where reports live.
- Diff scope: `--pr [--base B]` (changed vs `origin/<base>`) and `--commit SHA` audit the
  changed files minus mirrors and docs, plus up to 40 files that import or call them, as
  a partial run that reuses the latest complete full run's `architecture.md` and
  `coverage-ledger.json`. `options` offers "This PR" and "Last commit" (file count,
  cost) only when there is a diff.
- Core edition: `core/skills/security-audit/` (pinned like the canonical copy; the pin
  check also requires the two `UPSTREAM.json` files to match). The three installers
  (`setup/sr-02-install-files.sh`, `install.sh`, `install-enterprise.sh`) copy a vendored
  skill whole instead of only its `.md` files, and install the engine at
  `<.claude>/scripts/security/audit_run.py`; `make-plugin.sh` packs `scripts/security/`.
  Before this, installer and zip installs got `/raven-audit` with nothing behind it.
  Alerts find `emit-violation.py` / `notify.py` in the flat installed layout too, and
  `.claude/skills/` is out of the default audit scope. Installer comments: 36 skills.
- Setup reports Node for `/raven-audit`: `audit_run.py node-check` (read-only, ASCII,
  always exit 0) says `direct`, `wrapper` (Windows Node without `O_NOFOLLOW`) or
  `missing`; `setup/sr-06-verify.sh` and `raven-setup.ps1` print it as information,
  never an error, and `sr-06` checks the installed skill and engine.
- Sonnet by default: every `/raven-audit` agent runs on Sonnet. There is no model
  question; `--model` and `set model=` accept only `sonnet` (`push-approve.py` is
  unchanged from 6.1.4).
- Session-model fallback: when the Sonnet check fails or the host cannot pick a model,
  `start --session-model NAME` runs the session's model after a new briefing. Opus/Fable
  (Rule 8): `start` needs `.raven/.push-approved` newer than that dry-run briefing
  (`.raven/state/audit-confirm.json`, 30 min, one run). Other models proceed; cost says
  "not measured" unless the name is Sonnet/Opus/Fable. push-gate denies model writes to
  both files in every mode.
- Other IDEs: `plugin/install-host.sh` copies `skills/security-audit/` and the command to
  `scripts/security/raven-audit.md`; AGENTS.md, AGENTS.override.md, GEMINI.md, replit.md,
  `.agents/agents.md` and the Cursor, Windsurf, VS Code and Copilot rules each get one
  line pointing full-audit asks at it.
- Model check before a `/raven-audit` run: after the go-ahead the command launches one
  Sonnet agent (`Reply with the single word OK`, a few cents), retrying once. If it
  fails, the user sees the error and the session-model fallback applies; never a
  silent switch (Rule 6). `start --preflight
  ok|skipped` goes into the marker and the ingested row, information only. A model that
  fails mid-run: the run is recorded incomplete, stopped and reported partial. Not known:
  whether Claude Code falls back to another model without an error when one is unavailable.
- The directory edition skips `security-audit` (it copies `*.md` only and would drop the
  validators and schema) and `/raven-audit` (it runs a script). `skills/MANIFEST.json` paths are written POSIX on every OS.
- The `raven-plugin-v6.1.4.zip` is not rebuilt in this change.

## v6.1.4 — 2026-11-22 — CI that really scans, stale references, zip cleanup

Patch on 6.1.3. 6.1.3 fixed what the marketplace rejected. 6.1.4 fixes what a deep
scan of the clone found.

- Three CI checks (`check-docs-vs-reality`, `check-engine-drift`,
  `build-skill-manifest`) resolved the repo root one level too shallow after the
  move to `scripts/ops/`. Two passed on an empty scan (0 skills) and one crashed.
  They now use `parents[2]`. Every `Raven Discipline` job on `main` was red because
  the workflow still called the old script paths; the CI path fix is cherry-picked.
- With real scans on, repo drift surfaced and is fixed: the `CLAUDE.md` Hook Reality
  table now matches the wiring (`PreToolUse` added, `raven-xray.py` replaced by
  `code-xray.py`), `core/skills` mirrors of `dynamic-specialist`, `raven-core` and
  `raven-test` are synced from `skills/`, and `run-costs` is registered.
- Stale references repointed: `scripts/obsidian-log.py`, `scripts/knowledge-extract.py`,
  `scripts/export-hook-configs.py` and `scripts/build-skill-manifest.py` now name their
  real paths. Docs links to files moved into `docs/AUDIT/` and the banner path in
  `docs/HOW-TO-USE.md` resolve again.
- Zips: the current zip is `plugin/raven-plugin-v6.1.4.zip`. The one backup is
  `plugin/raven-plugin-v6.1.3_old.zip`. `raven-plugin-v6.1.zip` and
  `raven-plugin-v6.1.2.zip` are removed (tags `v6.1`, `v6.1.2` still point at the
  commits that built them). Older zips were in `plugin/version.archive.zip`, removed after this release; they stay in git history.

## v6.1.3 — 2026-11-22 — Marketplace publishing fixes

Patch on 6.1.2. Claude's marketplace rejected the plugin, and the repo could not
be installed as a clone. Fixes, all packaging:

- `.claude/scripts/schema-guard.py` was a dangling symlink to
  `../../scripts/schema-guard.py`, a file that never existed. It now points at
  `../../raven-core/schema-guard.py`.
- Seven `plugin/scripts/*` symlinks (`audit-log`, `cve-check`, `cve-prompt-guard`,
  `db-guard`, `emit-violation`, `schema-guard`, `secret-scan`) used absolute
  `/Users/<dev>/...` targets that dangle on any other checkout. They are now
  relative (`../../raven-core/<name>`).
- `.mcp.json` launched `${CLAUDE_PROJECT_DIR}/mcp/server.py`, the user's own
  project, so the MCP server could not start after a marketplace install. It now
  uses `${CLAUDE_PLUGIN_ROOT}/mcp/server.py`. The regression test follows.
- `plugin/.claude-plugin/plugin.json` is synced to the root manifest. It had a
  stale "v5.0" description and fields Claude Code ignores.
- README rewritten in depth: marketplace install, plugin anatomy (hooks, MCP
  tools, commands, agents), repository layout, packaging rules, release process,
  verification and troubleshooting.

The current zip is `plugin/raven-plugin-v6.1.3.zip`. The previous zip is
`plugin/raven-plugin-v6.1.2.zip`. Known, unchanged: `test_settings_stop_paths_exist`
in `tests/test_token_meter_write.py` was already failing on 6.1.2.

## v6.1.2 — 2026-11-16 — Andie reply tokens, hook-run on every script

`andie 1` clears the open offer and says `load andie now`. It does not ask again.
`andie 2` is the only skip. A bare `1` or `2`, or any other message, clears the
offer and writes no skip. A plain prompt still opens no hook offer. That stop
lives in CLAUDE.md and AGENTS.md. Every python hook runs through `hook-run.py`.
A missing script audits and exits 0. The previous zip is
`plugin/raven-plugin-v6.1.1_old.zip`. The current zip is
`plugin/raven-plugin-v6.1.2.zip`.

## v6.1.1 — 2026-11-16 — Hook paths, Andie HITL, local repo list

Patch on 6.1. Plugin hooks use the real script subfolders. A missing PreToolUse
script reports itself and exits 0, so it does not block every tool. `push-gate.py`
and `push-approve.py` ship in `scripts/guards/`. Andie is recommended, not
force-loaded. The tier map stays recommend-only: this host cannot swap the
session model from a prompt.

## v6.0 — 2026-10-17 — Jev, local models, and the ask gate (major)

Current version is 6.0. A new user is asked for a Jev TypeSafe key. No key keeps
default routing. Ollama and LlamaCPP can become flash and thinking. Any other
model can be added with its key. Keys stay in `.raven/manifest.secrets.json`.
Model names stay in `.model.env`. A bug goes to Andie Jr, then Guided. An
enhancement goes to Andie, then Guided. The skill gate blocks an edit until
both stamps exist. Tag `v6.0`.

## v5.5.8 — 2026-10-17 — Jev key prompt (patch)

Canonical version 5.5.8. Asks a new user for a TypeSafe API key and stores it
outside git. Does not check a token balance. Tag `v5.5.8`.

## v5.5.6 — 2026-08-31 — Rule 8 plugin session-start + marketplace pin (patch)

`plugin/scripts/session-start.py` is a symlink to canonical session-start (no
auto-tier Opus/Fable). Marketplace.json version 5.5.6. Tag `v5.5.6`.

---

## v5.5.5 — 2026-08-31 — Observability spend + dashboard refresh (patch)

Observability Spend uses cost-log `computed_cost_usd` (not pre-turn ~$2 estimates).
Refresh now does not jump to a dead `file://`→9787 URL. Costs and Observability
filter by repo. Local dashboard opens `http://127.0.0.1:9787`. Tag `v5.5.5`.

---

## v5.5.4 — 2026-08-23 — Session-start GitHub version check (patch)

On session start and the first router turn, Raven checks github.com/giggsoinc/raven
tags. Prints current **or** newer-available and asks to upgrade. Lists up to five
bullets from VERSIONLOG for that version. Fail-soft if offline. Tag `v5.5.4`.

---

## v5.5.3 — 2026-08-23 — Plugin-root first-load copies engine into app repo (patch)

Public Codex/Cursor often run in an app repo with no `scripts/`. `raven-first.py`
locates the plugin engine (`CLAUDE_PLUGIN_ROOT` / `RAVEN_PLUGIN_ROOT` / home plugins),
runs `host-ensure` to copy `raven-python.sh` + `scripts/{routing,memory,session,ops}`
+ AGENTS glue into the project, then execs boot/router/cost. Host docs lead with
`python3 scripts/ops/raven-first.py --prompt` (plugin-root fallback). Tag `v5.5.3`.

---

## v5.5.2 — 2026-08-23 — First-load UX on every IDE (patch)

Same first-load sequence for Claude, Codex, Grok, AntiGravity, Cursor, Windsurf,
VS Code, Gemini, and Replit: `ide-boot` → Read `memory=` if `load=1` →
`model-router --session-start` → every-turn router. Session-start banner lists
this host's rules file, educate mode, and expected tiers. Tag `v5.5.2`.

---

## v5.5.1 — 2026-08-23 — Host router + educate on every IDE (patch)

Fixes silent routing on Claude (wrong hook JSON key / `$PROMPT`) and honor-system
educated-push on Grok/Codex/Cursor/AntiGravity/Windsurf/VS Code. Session start
prints version, educate mode, and expected SIMPLE/MEDIUM/COMPLEX models. Toast
adds `educate=` and `expected=`. Tag `v5.5.1` is the install pin (5.5.0 lived on
main without a tag). `install-user-claude-hooks.py` rewires `~/.claude` to
`model-router.py --hook` and the deny-mode push-gate.

---

## v5.5.0 — 2026-08-22 — One plugin, every host (major)

Single artifact `plugin/raven-plugin-v5.5.0.zip`. Version is `raven-core/VERSION`.
`make-plugin.sh` reads that file. Zip includes Claude `.claude-plugin/` **and**
`hosts/` + `install-host.sh` for Grok, Codex, Cursor, AntiGravity, Windsurf,
Replit, Gemini. Engine trees `scripts/{session,routing,memory,guards,ops,dashboard}`
are in the zip. Dashboard: Overview-first, cost by repo then IDE, graph search,
open-file via `dashboard-server.py` `/api/open`. Host router + cost-log Stop path
fixed for Claude JSONL (`type=assistant` / `sessionId`).

---

## v5.0.0 — 2026-08-07 — Discipline Fix Chain (major)

The engine applied its own discipline to itself. Major because the engine
tree, installer payloads, and hook wiring all changed shape.

**Engine & config integrity**
- Triplicated script trees unified: `scripts/` canonical; `raven-core/` and
  `.claude/scripts/` same-named entries are relative symlinks (−8,612
  duplicate lines). CI: `raven-engine-drift-check`.
- Single canonical hook config (`.claude/settings.json`); `hooks/hooks.json`,
  `plugin/settings.json`, `core/hooks/settings.json` are now GENERATED by
  `scripts/export-hook-configs.py`. CI: `raven-config-canon-check`.
  (Previously the installer shipped a divergent, unmaintained config.)
- CLAUDE.md hook claims now provably match wiring — PostToolUse guards
  (db-guard + secret-scan) wired for real; stale Stop-row doc corrected.
  CI: `raven-docs-reality-check`.

**Skills governance**
- `skills/MANIFEST.json`: all 62 skills registered (owner/status/purpose).
  Overlaps resolved explicitly: `oci-specialist` deprecated (superseded by
  `oracle-oci-specialist`); Andie cluster (andie/jr/guru/frames) and DB
  cluster (db-router → db-specialist → per-DB leaves) documented as
  intentional layering. CI: `raven-skill-manifest-check`.

**Model routing honesty**
- Router hook actually runs now (it never had since inception — argparse
  exited on every invocation and the error was swallowed). First prompt of
  each session discloses the session model + router state; `/router` skill
  toggles advisory Haiku-subagent delegation. The primary session model is
  never changed and Raven no longer implies otherwise.
- Embedding/reranker models excluded from routing candidates; per-tier
  PASS/FAIL routing self-check + notifications PASS/DEGRADED status in
  session-start output. `notify.py` dry-run is loud ("NOTHING WAS ACTUALLY
  SENT") and its secrets path is repo-root-anchored.

**Tokenomics trust**
- Token metering counts true per-turn deltas (checkpointed) — the
  compounding bug that once produced $101K/294M-token fictional rollups is
  fixed AND fenced: dual-path verification (independent full-transcript
  recompute) flags >5% divergence as UNVERIFIED on the dashboard and in the
  audit log, never averaged. Corrupted 2026-06/07 rollups archived.
- Per-turn, per-model cost log (`.raven/cost-log.jsonl`): estimated vs
  computed kept separate, cumulative session/month columns, one row per
  model actually observed (hook scripts cost $0 and are never logged).

**Code Map (raven-xray)**
- New `scripts/raven-xray.py`: pure-stdlib Python code-symbol map (ast +
  JSON, no database, no external deps). CLI `--callers/--callees/--impact`;
  auto-rebuilt on Stop (throttled). Dashboard "🗺️ Code Map" section with
  hotspots + client-side symbol search. Python-only, static-import
  resolution only — stated, not hidden.

**Dashboard**
- Auto-rebuilds via Stop hook (`--if-stale 15`) — no manual command needed.
  Fixed-name `dashboard-kg.html` snapshot alongside `dashboard.html`.
  Fixed a pre-existing SyntaxError that broke the whole dashboard on
  Python ≤3.11.

Commits: 964e017 · 4129672 · b272f2f · 1b9df5a · 79d5dca · 83131cf · da3caa4
(and b37f2ba, 01d3c0f, 9de4131 from the preceding session).

---

## v4.3.0 — 2026-08-04 — Tokenomics Metering + Vibe-Coder Dashboard

- `token-meter-write.py` Stop-hook metering (session JSON, monthly rollup,
  audit log); session-end meters; Raven-metered vs Claude-reported
  cost-compare dashboard view; offline SVG icon set for the knowledge-graph
  UI. (Commit 78fdfc4.)

## v4.2.0 — 2026-08-04 — RavenVault Knowledge Graph & Agent Memory

- SessionStart vault digest; `knowledge_graph.py` session→graph export;
  interactive graph dashboard; trimmed obsidian-log with hub auto-create.
  (Commit 21feff8. Details: docs/CHANGELOG-4.2.0-vault-graph.md.)

## v4.1.0 — Privacy + Routing Hardening

- `.raven/` and `.model.env` anchored to repo root; Opus/Fable gated from
  auto-routing (Rule 8); SIMPLE-tier delegation directive.

## v4.0.0 — Honesty Pass + First Release

- Rule 5 ("no documenting features that do not exist") added after the
  audit that found fictional hooks; first public plugin release.
