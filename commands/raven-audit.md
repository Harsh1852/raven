---
name: raven-audit
description: Full security audit of this repo with the vendored Cloudflare security-audit skill (six phases, many agents, billed). Use only when the user explicitly asks for a full audit or pen test.
argument-hint: "[quick|standard|deep] [--path P]... [--budget N] [--model sonnet|opus] [--out DIR]"
---

# /raven-audit

Runs the `security-audit` skill (vendored unedited from cloudflare/security-audit-skill,
MIT, pinned in `skills/security-audit/UPSTREAM.json`) in **full audit mode** with settings
resolved by `scripts/security/audit_run.py`. It costs real money: never start it without
the user's typed go-ahead.

`RUN` below means `python3 scripts/security/audit_run.py` if that file exists in the
project, else `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/security/audit_run.py"`.

## Steps

1. **Route visibly (Rule 6):**
   `🪶 Raven gate: Routing through security-audit for a full audit (/raven-audit)`

2. **Briefing (writes nothing):** run `RUN start $ARGUMENTS --dry-run`.
   - Exit 2: show the `✋ raven-audit:` line, ask for a different setting, stop.
   - Opus: Rule 8 — never pick it yourself. If `--model opus` is in the arguments, ask
     the user to confirm Opus and its cost in plain words first; add `--confirm-opus`
     only after they say yes in this conversation.
   - Print the briefing as it is. **STOP and wait.** Only a typed `go ahead` / `approved` /
     `proceed` starts the run (Educate).

3. **Start:** run `RUN start $ARGUMENTS --json` with the same arguments. It writes the run
   folder and the marker `.raven/state/audit-run.json` (4 h). Use the returned `marker`
   values below; if it exits 2, show why and stop.

4. **Load the skill in full audit mode.** Read `<marker.skill_dir>/SKILL.md` and follow it.
   This is an explicit full-audit request. Resolve setup from the marker, not by asking:
   - Skill directory: `marker.skill_dir` · Target: `marker.target` · Repo name: `marker.repo`
   - Output directory: `marker.run_dir` (already created, outside the repo)
   - Profile: `marker.settings.depth` · Budget: `marker.settings.budget` agent invocations (strict)
   - Scope: `marker.settings.scope_paths`; everything else, including
     `marker.settings.excluded_paths`, is `out_of_scope`. A `partial: true` run says so.
   - Model: launch every delegated agent with `model: marker.settings.model`.

5. **During the run:**
   - Write only inside `marker.run_dir`. Never edit repo source. Run target code only in
     an OS sandbox the skill accepts; otherwise source-only (`needs_validation`).
   - Validators: run `node <skill_dir>/validate-findings.cjs <run_dir>/findings.json` and
     `node <skill_dir>/validate-coverage-ledger.cjs <run_dir>/coverage-ledger.json`. If node
     says `OS no-follow and nonblocking input protection is unavailable` (Windows), run
     `RUN validate findings <file>` / `RUN validate ledger <file>` instead: same validator
     code, with the safe-open checks done by Raven. Record which one ran in `run-metadata.json`.
   - The gates accept the marker: no router stamp needed; run-folder writes and the
     validators pass. Any repo write still needs a fresh go-ahead.

6. **Finish:** after the skill's terminal state (reports written and validators pass, or
   `run_status: "incomplete"` recorded), run `RUN stop`, then summarise: run folder,
   `run_status`, counts by verdict and severity (critical/high → P1, medium → P2,
   low/informational → P3), and anything incomplete. Do not paste exploit details.
