# Full security audit — `/raven-audit`

Raven's guards are always on and shallow: regex secret scans, a CVE check, gates.
`/raven-audit` adds the opposite: a deep, on-demand, multi-agent audit by Cloudflare's
open-source [`security-audit`](https://github.com/cloudflare/security-audit-skill) skill (MIT).

| Piece | Where |
|---|---|
| Skill (vendored, unedited) | `skills/security-audit/` — 20 upstream files + `LICENSE` |
| Pin | `skills/security-audit/UPSTREAM.json` — commit `c1c8a8c`, sha256 per file (LF bytes) |
| Pin check | `scripts/ops/check-vendor-pins.py` (CI `raven-vendor-pins-check`) |
| Run engine | `scripts/security/audit_run.py` (stdlib only) |
| Command | `commands/raven-audit.md` (+ `plugin/commands/`, `core/commands/` copies) |
| Core edition | `core/skills/security-audit/`: the same pinned copy (the pin check also requires its `UPSTREAM.json` to equal the canonical one). `setup/sr-02-install-files.sh`, `install.sh` and `install-enterprise.sh` copy a vendored skill (one with `UPSTREAM.json`) whole, and put the engine at `<.claude>/scripts/security/audit_run.py` so it finds `<.claude>/skills/security-audit`. `plugin/make-plugin.sh` packs `scripts/security/`. The command looks for the engine in the repo, then `.claude/scripts/security/`, then `~/.claude/scripts/security/`, then the plugin root |

## Flow

1. `/raven-audit [quick|standard|deep] [--repo | --path P... | --pr [--base B] | --commit SHA] [--budget N|lean|default|thorough] [--out DIR]`
2. Missing settings: `audit_run.py options …` returns JSON for at most 3 questions (scope,
   depth, budget) with only valid choices, a recommended pick and a cost estimate
   each. The model asks them with `AskUserQuestion` (2–4 options each); hosts without it
   get a numbered list. Settings given as options or saved in `.raven/audit.json` are not
   asked, so a fully specified command asks nothing. Choices above an org cap are hidden;
   a question left with one choice is resolved and named in `notes`.
3. `audit_run.py start … --dry-run` prints the **Educate briefing** (scope, depth, budget,
   model, cost and time estimate, files written). Nothing is written.
4. You type `go ahead` — typed, because an answer in the question tool is not a prompt and
   never reaches `push-approve.py`.
5. **Model check:** the command launches one Sonnet agent (`Reply with the single word
   OK`, no tools, a few cents), retrying once. If it still fails (plan, admin limit, quota,
   a provider alias not set up), you see the error and the command falls back to the
   session's own model (below). It never switches silently (Rule 6).
   **Fallback (`--session-model NAME`):** used when Sonnet fails or the host's agent tool
   cannot pick a model (most non-Claude IDEs). The model names the session model and runs
   `start --session-model NAME --dry-run`; the briefing says which model runs and that cost
   and quality were measured on Sonnet only (cost "not measured" for models other than
   Sonnet/Opus/Fable). Opus or Fable (Rule 8): the dry run records the briefing time in
   `.raven/state/audit-confirm.json` (30 min), and `start` refuses until
   `.raven/.push-approved` is newer than that briefing, i.e. the user typed go ahead after
   it. One OK, one run (the file is removed at start). Any other model (Haiku, GPT,
   Gemini…) proceeds. The marker and the audit row record `model_source` and `model_tier`.
   `audit_run.py start … --preflight ok|skipped` then
   creates the run folder and the marker `.raven/state/audit-run.json`; `preflight` is
   stored in the marker and the ingested row as information only (the engine cannot
   verify it). A host whose agent tool cannot pick a model passes `skipped`.
6. The model reads the skill and runs all six phases in full audit mode with those settings.
   If an agent later fails because the model became unavailable (rate limit, quota), the
   run is recorded `incomplete`, stopped and reported as partial, with a suggestion to run
   again later. No automatic switch.
7. `audit_run.py stop` ends the run; `last` prints counts from the latest run folder
   (verdicts, confirmed severities; never titles or traces). `status` shows the active run.
8. The `Stop` hook runs `audit_run.py ingest --pending` at the end of every turn. It is a
   no-op unless the marker's run is finished (`run_status` complete or incomplete), stopped
   or expired, and it ingests each run once (`.raven/state/audit-ingested.json`). Hosts
   without a Stop hook: `audit_run.py ingest --pending` by hand, or `ingest --run DIR`.

## Other IDEs (Cursor, Codex, Windsurf, Copilot, Gemini, Replit, AntiGravity)

They have no slash commands, no plugin skills and no hooks. `plugin/install-host.sh`
copies the vendored skill to `skills/security-audit/` (where `audit_run.py` looks for it)
and the command to `scripts/security/raven-audit.md`. Each host rules file has one line:
on a full-audit ask, follow that file. The same steps run; differences:

- No `AskUserQuestion`: the questions are a numbered list.
- No push-approve hook: the go-ahead is the model waiting (as for every Educate write
  there), so an Opus/Fable fallback cannot be confirmed and `start` refuses it. Other
  models, including GPT and Gemini, proceed.
- Most agent tools cannot pick a model per agent: the fallback runs on the session model.
- No sub-agent tool at all: the skill cannot run as written; the command says so and stops.
- No Stop hook: the model runs `audit_run.py ingest --pending` at the end.
- No PreToolUse: push-gate does not run, so run-folder and repo writes are not gated.

## Results in Raven

| Where | What |
|---|---|
| `.raven/audit/YYYY-MM-DD.log` | one `event: security_audit_run` row, written directly: settings (depth, budget, model, scope kind and file count, sources), `partial`, `run_status`, `abandoned`, agents spent, counts by verdict, confirmed counts by severity and P-level (critical/high → P1, medium → P2, low/informational → P3), validators used, source commit, skill commit, Raven version, host OS, duration, the estimate. Counts only: no titles, traces or code |
| `emit-violation.py` + `notify.py --event=incident` | one per confirmed critical/high (at most 10, the last says how many more): run id, severity, `n/N`, report path |
| `docs/observations/security_log.md` (gitignored) | one `open` entry per run for `/raven-harden`, with confirmed critical/high fingerprints |
| Dashboard | the row counts under guard events as `security_audit_run` |

Without an OS sandbox (Windows) every finding stays `needs_validation`, so no P1 alert fires;
the row still records the counts.

The skill is guidance-only unless loaded this way. No hook suggests `/raven-audit`: the
model decides from the skill descriptions, and `raven-security` points full-audit asks at it.
In `model-router.py`, full-audit asks tier COMPLEX and other audit or vulnerability asks
tier at least MEDIUM, so none goes to Haiku.

## Settings

Precedence: **options → `.raven/audit.json` → org caps → defaults.**

| Setting | Default | Notes |
|---|---|---|
| depth | `standard` (the skill's default) | `quick` · `standard` · `deep` |
| budget | quick 15 · standard 50 · deep 120 | the skill's max agent invocations, or a preset: `lean` ×0.6, `default`, `thorough` ×1.6 (an org cap limits a preset and the option says so); minimum 6 (quick) / 7 |
| model | `sonnet` | every audit agent runs on Sonnet. There is no model question; `--model` and `set model=` accept only `sonnet`. Only `start --session-model NAME` (the fallback in step 5) runs another model, for that run only |
| out | `~/security-audit-skill/<repo>/run-N` | must be a new folder outside the repo |
| scope | whole repo minus `core/`, `plugin/`, `raven-core/`, `.claude/scripts/`, `.claude/skills/`, `directory/`, `docs/`, top-level `*.md` | `--path` (repeatable) for a scoped run; scoped and quick runs are partial |
| diff scope | — | `--pr` (`git diff --name-only origin/<base>...HEAD`; `--base`, default `origin/HEAD`, else `main`/`master`) or `--commit SHA`: the changed files that still exist, minus the excludes above, plus up to 40 in-scope source files that import a changed module or name a changed file's path. Always partial. `options` offers **This PR** and **Last commit** with file counts and a cost estimate, and hides each when its diff is empty |
| baseline | — | for a diff run, the latest ingested run that is complete and not partial, if its `architecture.md` and `coverage-ledger.json` still exist; the recon agents get them as prior recon. None yet → recon starts fresh (the briefing says which) |

`.raven/audit.json` may set `depth`, `budget`, `model` (sonnet only) and `out_base`; write it with
`audit_run.py set depth=quick budget=lean` (`--unset key` removes one). Org caps live in the
`security_audit` block of `manifest.org.json` (`RAVEN_ORG_MANIFEST`, `.raven/manifest.org.json`,
`/usr/local/raven/` or `C:\Program Files\Raven\`):

```json
{"security_audit": {"max_budget": 50, "depths": ["quick", "standard"]}}
```

A value above a cap is refused with the reason, never silently lowered.

## Gates while a run is active

The marker is written only by `audit_run.py start`, which push-gate treats as a write, so it
needs the go-ahead. It expires after 4 hours (or at `stop`).

| Gate | Without a run | With an active marker |
|---|---|---|
| `route-gate.py` | Bash/Write denied once the 600 s router stamp is stale | marker stands in for the stamp (sub-agents never refresh it) |
| `push-gate.py` | writes need `go ahead` (1 h) | writes inside the run folder, `mkdir` there, and `node <skill>/validate-*.cjs <file>` pass; **repo writes still need go ahead** |
| `push-gate.py` (go-ahead files) | the model may never write, edit or remove `.raven/.push-approved` or `.raven/state/audit-confirm.json`, in any Educate mode | same |
| `raven-skill-gate.py` | gates repo paths | paths outside the project root are never gated |
| Model check (step 5) | not a hook: the Agent tool is outside the PreToolUse matcher (`Write\|Edit\|MultiEdit\|NotebookEdit\|Bash`), so no Raven gate sees the check call | same |

push-gate ignores a marker whose run folder is inside the repo, contains it, is the home
folder or a near-root path, or that lives longer than 4 hours. `audit_run.py options`,
`status`, `last`, `validate`, `node-check` and `start --dry-run` are read-only (`set`, `start` and `ingest` write).

## Node

Both validator paths run Node. `audit_run.py node-check` prints one ASCII line and always
exits 0: `direct <version>` (validators run as shipped), `wrapper <version>` (Node without
`O_NOFOLLOW`/`O_NONBLOCK`, so `audit_run.py validate` is used) or `missing none` (install
Node.js before a billed run). `setup/sr-06-verify.sh` and `raven-setup.ps1` print it during
setup as information, never as an error; `sr-06` also checks that the skill and engine
were installed.

## Windows

- **Validators:** `validate-findings.cjs` and `validate-coverage-ledger.cjs` only read
  (`O_RDONLY`, no write calls) and print. They need `fs.constants.O_NOFOLLOW` and
  `O_NONBLOCK`, which Node on Windows lacks, so they refuse every input. Use
  `audit_run.py validate findings|ledger FILE`: Raven checks the file (regular, not a
  symlink, one link, ≤ 5 MiB, unchanged while read) and calls the validator's exported
  `validateDocument` with the same code. The findings text-limit preflight is not exported,
  so that one step is skipped there.
- **No sandbox:** the skill runs target code only in an OS sandbox with no network, an empty
  environment, read-only mounts and resource limits. Windows has none, so the run is
  source-only and claims that need execution end as `needs_validation`; expect few or no
  `confirmed` records.

## Cost (estimates, not billed)

Measured 2026-12-04:

| Run | Model | Target | Agents | Time | Cost |
|---|---|---|---|---|---|
| quick, budget 15 | Sonnet 5.5 | 8 files, 1.9k lines | 15 | 11 min | $4.66 |
| standard (reference only: `/raven-audit` now runs Sonnet only) | Opus 5.5 | ~60 files | ~68 | ~86 min | $105.05 |

`audit_run.py` estimates $0.35/agent (Sonnet), shown as a range, plus one model-check call (cents).
Cost grows with target size. The quick trial used its whole budget and left 4 of 11
candidates unvalidated (`validation_budget_exhausted`): 15 agents is tight.
