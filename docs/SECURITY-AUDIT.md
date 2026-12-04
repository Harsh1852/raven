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

1. `/raven-audit [quick|standard|deep] [--repo | --path P... | --pr [--base B] | --commit SHA] [--budget N|lean|default|thorough] [--model sonnet|opus|fable] [--out DIR]`
2. Missing settings: `audit_run.py options …` returns JSON for at most 4 questions (scope,
   depth, budget, model) with only valid choices, a recommended pick and a cost estimate
   each. The model asks them with `AskUserQuestion` (2–4 options each); hosts without it
   get a numbered list. Settings given as options or saved in `.raven/audit.json` are not
   asked, so a fully specified command asks nothing. Choices above an org cap are hidden;
   a question left with one choice is resolved and named in `notes`.
3. `audit_run.py start … --dry-run` prints the **Educate briefing** (scope, depth, budget,
   model, cost and time estimate, files written). Nothing is written.
4. You type `go ahead` — typed, because an answer in the question tool is not a prompt and
   never reaches `push-approve.py`.
5. **Model check:** the command launches one agent on the chosen model (`Reply with the
   single word OK`, no tools, a few cents), Sonnet included, retrying once. If it still
   fails (plan, admin limit, quota, a provider alias not set up), nothing starts: you see
   the error and pick another allowed model, then get a new briefing and give a new
   go-ahead. The model is never switched for you (Rule 6). The check runs before `start`,
   so it does not use up a Rule 8 OK. `audit_run.py start … --preflight ok|skipped` then
   creates the run folder and the marker `.raven/state/audit-run.json`; `preflight` is
   stored in the marker and the ingested row as information only (the engine cannot
   verify it). A host whose agent tool cannot pick a model passes `skipped`.
6. The model reads the skill and runs all six phases in full audit mode with those settings.
   If an agent later fails because the model became unavailable (rate limit, quota), the
   run is recorded `incomplete`, stopped and reported as partial, with a suggestion to run
   again on another model. No automatic switch.
7. `audit_run.py stop` ends the run; `last` prints counts from the latest run folder
   (verdicts, confirmed severities; never titles or traces). `status` shows the active run.
8. The `Stop` hook runs `audit_run.py ingest --pending` at the end of every turn. It is a
   no-op unless the marker's run is finished (`run_status` complete or incomplete), stopped
   or expired, and it ingests each run once (`.raven/state/audit-ingested.json`). Hosts
   without a Stop hook: `audit_run.py ingest --pending` by hand, or `ingest --run DIR`.

## Results in Raven

| Where | What |
|---|---|
| `.raven/audit/YYYY-MM-DD.log` | one `event: security_audit_run` row, written directly: settings (depth, budget, model, scope kind and file count, sources), `partial`, `run_status`, `abandoned`, agents spent, counts by verdict, confirmed counts by severity and P-level (critical/high → P1, medium → P2, low/informational → P3), validators used, source commit, skill commit, Raven version, host OS, duration, the estimate. Counts only: no titles, traces or code |
| `emit-violation.py` + `notify.py --event=incident` | one per confirmed critical/high (at most 10, the last says how many more): run id, severity, `n/N`, report path |
| `docs/observations/security_log.md` (gitignored) | one `open` entry per run for `/raven-harden`, with confirmed critical/high fingerprints |
| Dashboard | the row counts under guard events as `security_audit_run` |

Without an OS sandbox (Windows) every finding stays `needs_validation`, so no P1 alert fires;
the row still records the counts.

The skill is guidance-only unless loaded this way; `raven-security` and the triage router
point full-audit asks at `/raven-audit` (Rule 6), and audit asks tier COMPLEX, never Haiku.

## Settings

Precedence: **options → `.raven/audit.json` → org caps → defaults.**

| Setting | Default | Notes |
|---|---|---|
| depth | `standard` (the skill's default) | `quick` · `standard` · `deep` |
| budget | quick 15 · standard 50 · deep 120 | the skill's max agent invocations, or a preset: `lean` ×0.6, `default`, `thorough` ×1.6 (an org cap limits a preset and the option says so); minimum 6 (quick) / 7 |
| model | `sonnet` | `opus` and `fable` need the user's typed OK (Rule 8): a message that starts with `use opus` / `use fable`. `push-approve.py` records it in `.raven/state/model-ok.json` (10 min, one model, used up by `start`); a click in the question is not the OK; neither is ever a saved default. Hosts without Raven's hooks: the user types `audit_run.py grant opus` in their own terminal |
| out | `~/security-audit-skill/<repo>/run-N` | must be a new folder outside the repo |
| scope | whole repo minus `core/`, `plugin/`, `raven-core/`, `.claude/scripts/`, `.claude/skills/`, `directory/`, `docs/`, top-level `*.md` | `--path` (repeatable) for a scoped run; scoped and quick runs are partial |
| diff scope | — | `--pr` (`git diff --name-only origin/<base>...HEAD`; `--base`, default `origin/HEAD`, else `main`/`master`) or `--commit SHA`: the changed files that still exist, minus the excludes above, plus up to 40 in-scope source files that import a changed module or name a changed file's path. Always partial. `options` offers **This PR** and **Last commit** with file counts and a cost estimate, and hides each when its diff is empty |
| baseline | — | for a diff run, the latest ingested run that is complete and not partial, if its `architecture.md` and `coverage-ledger.json` still exist; the recon agents get them as prior recon. None yet → recon starts fresh (the briefing says which) |

`.raven/audit.json` may set `depth`, `budget`, `model` (sonnet only) and `out_base`; write it with
`audit_run.py set depth=quick budget=lean` (`--unset key` removes one). Org caps live in the
`security_audit` block of `manifest.org.json` (`RAVEN_ORG_MANIFEST`, `.raven/manifest.org.json`,
`/usr/local/raven/` or `C:\Program Files\Raven\`):

```json
{"security_audit": {"max_budget": 50, "depths": ["quick", "standard"], "allow_opus": false, "allow_fable": false}}
```

A value above a cap is refused with the reason, never silently lowered.

## Gates while a run is active

The marker is written only by `audit_run.py start`, which push-gate treats as a write, so it
needs the go-ahead. It expires after 4 hours (or at `stop`).

| Gate | Without a run | With an active marker |
|---|---|---|
| `route-gate.py` | Bash/Write denied once the 600 s router stamp is stale | marker stands in for the stamp (sub-agents never refresh it) |
| `push-gate.py` | writes need `go ahead` (1 h) | writes inside the run folder, `mkdir` there, and `node <skill>/validate-*.cjs <file>` pass; **repo writes still need go ahead** |
| `raven-skill-gate.py` | gates repo paths | paths outside the project root are never gated |
| Model check (step 5) | not a hook: the Agent tool is outside the PreToolUse matcher (`Write\|Edit\|MultiEdit\|NotebookEdit\|Bash`), so no Raven gate sees the check call | same |
| `push-gate.py` (Rule 8) | in every mode, Lucky and educate off included: denies any Write/Edit to `model-ok.json`, any mutating Bash that names it, and `audit_run.py grant` | same |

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
| standard | Opus 5.5 | ~60 files | ~68 | ~86 min | $105.05 |

`audit_run.py` estimates $0.35/agent (Sonnet), $1.60/agent (Opus) and $3.20/agent (Fable,
2× Opus by list price, not measured), shown as a range, plus one model-check call (cents).
Cost grows with target size. The quick trial used its whole budget and left 4 of 11
candidates unvalidated (`validation_budget_exhausted`): 15 agents is tight.
