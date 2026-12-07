---
name: raven-audit
description: Full security audit of this repo with the vendored Cloudflare security-audit skill (six phases, many agents, billed). Use only when the user explicitly asks for a full audit or pen test.
argument-hint: "[quick|standard|deep] [--repo | --path P... | --pr [--base B] | --commit SHA] [--budget N|lean|default|thorough] [--out DIR]"
---

# /raven-audit

Runs the `security-audit` skill (vendored unedited from cloudflare/security-audit-skill,
MIT, pinned in `skills/security-audit/UPSTREAM.json`) in **full audit mode** with settings
resolved by `scripts/security/audit_run.py`. It costs real money: never start it without
the user's typed go-ahead.

`RUN` below means `python3 <engine>`, where `<engine>` is the first of these that exists:
`scripts/security/audit_run.py` (the Raven repo, or another IDE set up by `install-host.sh`), `.claude/scripts/security/audit_run.py`
(project install), `~/.claude/scripts/security/audit_run.py` (global install),
`${CLAUDE_PLUGIN_ROOT}/scripts/security/audit_run.py` (plugin). If none exists, say
`/raven-audit is not installed here (no audit_run.py)` and stop.
Other subcommands: `RUN status` (active run), `RUN last` (counts from the latest run),
`RUN set depth=quick budget=lean` (project defaults).
Every audit agent runs on **Sonnet** by default; `--model` accepts only `sonnet`. Only when
Sonnet is not available (step 4) do the agents run on the session's own model
(`--session-model`): Opus/Fable need a fresh typed go-ahead (Rule 8); any other model
(Haiku, GPT, Gemini…) proceeds with a note that Raven measured the audit on Sonnet only.
Other IDEs (Cursor, Codex, Windsurf…) follow this same file; where a step names a Claude
tool, use the host's equivalent. A host with no sub-agent (delegation) tool cannot run
the skill as written: say so and stop.

## Steps

1. **Route visibly (Rule 6):**
   `🪶 Raven gate: Routing through security-audit for a full audit (/raven-audit)`

2. **Ask only what is missing:** run `RUN options $ARGUMENTS` (read-only JSON).
   - `ask` empty → nothing to ask; go to step 3 with `$ARGUMENTS` + `start_args`.
   - Otherwise ask every entry of `ask` (at most 4) in **one** `AskUserQuestion` call: each
     entry's `question`, `header`, `multiSelect: false` and its `options` (`label`,
     `description`) as given — the first option is the recommended one. Do not add, drop
     or reword choices; they are the only valid ones (org caps already applied).
   - No `AskUserQuestion` tool on this host: print each question as a numbered list
     (`1. label — description`), ask the user to reply with numbers, and wait.
   - Build the arguments: `$ARGUMENTS` + `start_args` + the chosen options' `args`. An
     `Other` answer to the scope question is a folder: `--path <their text>`.

3. **Briefing (writes nothing):** run `RUN start <arguments> --dry-run`.
   - Exit 2: show the `✋ raven-audit:` line, re-ask that one setting, repeat.
   - Print the briefing as it is. **STOP and wait.** Only a typed `go ahead` / `approved` /
     `proceed` starts the run (Educate). A click in the question tool is not a prompt, so
     it never reaches `push-approve.py` and never counts as the go-ahead.

4. **Model check (after the go-ahead, before `start`):** launch **one** agent with
   `model: sonnet` and the prompt `Reply with the single word OK. Do not use any tools.`
   It costs a few cents.
   - It replies: go to step 5 with `--preflight ok`.
   - It errors: retry once. Still failing → say `✋ raven-audit: Sonnet is not available to
     this account: <error>`, then use the fallback below.
   - This host's agent tool cannot pick a model (most non-Claude IDEs): say so and use the
     fallback below.
   - **Fallback — the session's own model.** Name the model this session runs on (exactly,
     e.g. `claude-haiku-5-5`, `gpt-5`); unsure → ask the user, never guess. Run
     `RUN start <arguments> --session-model <name> --dry-run` and print the briefing.
     - Opus or Fable (Rule 8): **STOP.** The earlier go-ahead does not count; only a
       go-ahead typed after this briefing does. `start` refuses without it (and on hosts
       without the push-approve hook it cannot be given: suggest switching the session
       to Sonnet or a lower model).
     - Any other model: say it in one line (Raven measured quality and cost on Sonnet only)
       and go on; no new go-ahead is needed.
     - In step 5 add `--session-model <name> --preflight skipped`.

5. **Start:** run `RUN start <arguments> --preflight ok|skipped --json` with the same
   arguments. It writes the run folder and the marker `.raven/state/audit-run.json` (4 h).
   Use the returned `marker` values below; if it exits 2, show why and stop.

6. **Load the skill in full audit mode.** Read `<marker.skill_dir>/SKILL.md` and follow it.
   This is an explicit full-audit request. Resolve setup from the marker, not by asking:
   - Skill directory: `marker.skill_dir` · Target: `marker.target` · Repo name: `marker.repo`
   - Output directory: `marker.run_dir` (already created, outside the repo)
   - Profile: `marker.settings.depth` · Budget: `marker.settings.budget` agent invocations (strict)
   - Scope: `marker.settings.scope_paths`; everything else, including
     `marker.settings.excluded_paths`, is `out_of_scope`. A `partial: true` run says so.
   - Diff runs (`marker.settings.diff` set: `--pr` / `--commit`): the scope is the changed
     files plus the files that import or call them. If `marker.settings.baseline` is set,
     give the reconnaissance agents its `architecture.md` and `coverage-ledger.json` as
     prior recon (read-only, outside the run folder); still write this run's own copies.
   - Model: launch every delegated agent with `model: sonnet`. With
     `marker.settings.model_source: "session"`, launch them on the session's own model
     (`marker.settings.model`; a host that cannot pick a model does this anyway).

7. **During the run:**
   - A delegated agent fails because the model is unavailable (limit, quota, plan): do
     not switch models. Record `run_status: "incomplete"` with that reason in
     `run-metadata.json`, run `RUN stop`, report the run as partial, and suggest running
     again later.
   - Write only inside `marker.run_dir`. Never edit repo source. Run target code only in
     an OS sandbox the skill accepts; otherwise source-only (`needs_validation`).
   - Validators: run `node <skill_dir>/validate-findings.cjs <run_dir>/findings.json` and
     `node <skill_dir>/validate-coverage-ledger.cjs <run_dir>/coverage-ledger.json`. If node
     says `OS no-follow and nonblocking input protection is unavailable` (Windows), run
     `RUN validate findings <file>` / `RUN validate ledger <file>` instead: same validator
     code, with the safe-open checks done by Raven. Record which one ran in `run-metadata.json`.
   - The gates accept the marker: no router stamp needed; run-folder writes and the
     validators pass. Any repo write still needs a fresh go-ahead.

8. **Finish:** after the skill's terminal state (reports written and validators pass, or
   `run_status: "incomplete"` recorded), run `RUN stop`, then `RUN last` and summarise:
   run folder, `run_status`, counts by verdict and severity (critical/high → P1,
   medium → P2, low/informational → P3), and anything incomplete. No exploit details.
   The `Stop` hook then feeds the run into Raven (`RUN ingest --pending`: one counts-only
   `.raven/audit` row, P1 alerts, a `security_log.md` entry). A host without Stop hooks:
   run `RUN ingest --pending` yourself (a repo write: it needs the go-ahead).
