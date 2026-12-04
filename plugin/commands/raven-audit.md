---
name: raven-audit
description: Full security audit of this repo with the vendored Cloudflare security-audit skill (six phases, many agents, billed). Use only when the user explicitly asks for a full audit or pen test.
argument-hint: "[quick|standard|deep] [--repo | --path P... | --pr [--base B] | --commit SHA] [--budget N|lean|default|thorough] [--model sonnet|opus|fable] [--out DIR]"
---

# /raven-audit

Runs the `security-audit` skill (vendored unedited from cloudflare/security-audit-skill,
MIT, pinned in `skills/security-audit/UPSTREAM.json`) in **full audit mode** with settings
resolved by `scripts/security/audit_run.py`. It costs real money: never start it without
the user's typed go-ahead.

`RUN` below means `python3 <engine>`, where `<engine>` is the first of these that exists:
`scripts/security/audit_run.py` (the Raven repo), `.claude/scripts/security/audit_run.py`
(project install), `~/.claude/scripts/security/audit_run.py` (global install),
`${CLAUDE_PLUGIN_ROOT}/scripts/security/audit_run.py` (plugin). If none exists, say
`/raven-audit is not installed here (no audit_run.py)` and stop.
Other subcommands: `RUN status` (active run), `RUN last` (counts from the latest run),
`RUN set depth=quick budget=lean` (project defaults; opus and fable are never saved defaults).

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
   - Opus / Fable (Rule 8): never pick them yourself, and a click in the question is not the
     OK. When the arguments name `--model opus` or `--model fable`, ask the user to send a
     message that starts with `use opus` (or `use fable`) and wait. Their message is
     recorded by the `push-approve.py` hook (`.raven/state/model-ok.json`, 10 min, one run).
     Never write that file or run `RUN grant` yourself: push-gate denies both.

3. **Briefing (writes nothing):** run `RUN start <arguments> --dry-run`.
   - Exit 2: show the `✋ raven-audit:` line, re-ask that one setting, repeat. If it asks
     for `use opus` / `use fable`, wait for that message (or a different model choice).
   - Print the briefing as it is. **STOP and wait.** Only a typed `go ahead` / `approved` /
     `proceed` starts the run (Educate). A click in the question tool is not a prompt, so
     it never reaches `push-approve.py` and never counts as the go-ahead.

4. **Model check (after the go-ahead, before `start`):** launch **one** agent with
   `model: <the chosen model>` and the prompt `Reply with the single word OK. Do not use
   any tools.` Do it for every model, Sonnet included. It costs a few cents and does not
   use up the Rule 8 OK (only `start` does).
   - It replies: go to step 5 with `--preflight ok`.
   - It errors: retry once. Still failing → say `✋ raven-audit: <model> is not available to
     this account: <error>` and do **not** run `start`. Run `RUN options <arguments without
     --model>` and ask its model question (other allowed models, Sonnet first). Never
     switch models yourself (Rule 6). The new model gets a new briefing (step 3) and a
     new go-ahead; Opus / Fable also need their own `use …` message.
   - This host's agent tool cannot pick a model: say so and use `--preflight skipped`.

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
   - Model: launch every delegated agent with `model: marker.settings.model`.

7. **During the run:**
   - A delegated agent fails because the model is unavailable (limit, quota, plan): do
     not switch models. Record `run_status: "incomplete"` with that reason in
     `run-metadata.json`, run `RUN stop`, report the run as partial, and suggest running
     again with another model.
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
