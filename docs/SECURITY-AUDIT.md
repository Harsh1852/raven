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

## Flow

1. `/raven-audit [quick|standard|deep] [--path P]... [--budget N] [--model sonnet|opus] [--out DIR]`
2. `audit_run.py start … --dry-run` prints the **Educate briefing** (scope, depth, budget,
   model, cost and time estimate, files written). Nothing is written.
3. You type `go ahead`. `audit_run.py start …` creates the run folder and the marker
   `.raven/state/audit-run.json`.
4. The model reads the skill and runs all six phases in full audit mode with those settings.
5. `audit_run.py stop` ends the run.

The skill is guidance-only unless loaded this way; `raven-security` and the triage router
point full-audit asks at `/raven-audit` (Rule 6), and audit asks tier COMPLEX, never Haiku.

## Settings

Precedence: **options → `.raven/audit.json` → org caps → defaults.**

| Setting | Default | Notes |
|---|---|---|
| depth | `standard` (the skill's default) | `quick` · `standard` · `deep` |
| budget | quick 15 · standard 50 · deep 120 | the skill's max agent invocations; minimum 6 (quick) / 7 |
| model | `sonnet` | `opus` needs the user's explicit OK in the conversation (`--confirm-opus`, Rule 8) |
| out | `~/security-audit-skill/<repo>/run-N` | must be a new folder outside the repo |
| scope | whole repo minus `core/`, `plugin/`, `raven-core/`, `.claude/scripts/`, `directory/`, `docs/`, top-level `*.md` | `--path` (repeatable) for a scoped run; scoped and quick runs are partial |

`.raven/audit.json` may set `depth`, `budget`, `model` and `out_base`. Org caps live in the
`security_audit` block of `manifest.org.json` (`RAVEN_ORG_MANIFEST`, `.raven/manifest.org.json`,
`/usr/local/raven/` or `C:\Program Files\Raven\`):

```json
{"security_audit": {"max_budget": 50, "depths": ["quick", "standard"], "allow_opus": false}}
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

push-gate ignores a marker whose run folder is inside the repo, contains it, is the home
folder or a near-root path, or that lives longer than 4 hours. `audit_run.py validate`
and `start --dry-run` are read-only.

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

`audit_run.py` estimates $0.35/agent (Sonnet) and $1.60/agent (Opus), shown as a range.
Cost grows with target size. The quick trial used its whole budget and left 4 of 11
candidates unvalidated (`validation_budget_exhausted`): 15 agents is tight.
