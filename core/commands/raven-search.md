---
name: raven-search
description: Use when developer wants to find, evaluate, or install a new
  Claude skill. Searches anthropics/skills, the skills.sh directory and GitHub,
  runs security audit, shows preview, requires architect approval typed in
  their own terminal before installing.
allowed-tools: Bash Read
---

# /raven-search

Search for skills, audit them, and install with approval.

## Usage
```
/raven-search {query}           ← search
/raven-search --install {id}    ← install with audit + approval
/raven-search --list            ← show approved skills and each skill folder's scan state
/raven-search --rescan {name}   ← scan an installed skill folder again (--rescan --all: every folder)
```

## Steps

### Search
Run: `python3 .claude/scripts/skill-search.py --query "{query}"`
Show results table. Each row has an ID that `--install` accepts:
- `anthropics/skills/{skill}`: built-in Anthropic list
- `owner/repo@skill`: from skills.sh; "installs" is how often it was installed there
- `owner/repo`: GitHub repo search; only repos with a SKILL.md at the root are shown

Installs and stars show popularity, not safety. A source that fails prints one line; the others still show.
Prompt: "Which would you like to install? (number or ID)"

### Install + Audit
Run: `python3 .claude/scripts/skill-search.py --install "{id}"`

Script will:
1. Refuse any skill from dietrichgebert/ponytail (Raven bundles it: `ponytail on`)
2. Stop with "Run Raven setup first." if .raven/manifest.json is missing, or name the file
   if it can't be read. Nothing is fetched or changed.
3. If .claude/skills/{name}/ already exists: from the same source it is an update that replaces
   the whole folder; from another source, or one Raven has no record of, it refuses ("remove it first")
4. Fetch the skill's whole folder (root SKILL.md only for `owner/repo`)
5. Run the security audit on every text file, then NVIDIA SkillSpector (see "SkillSpector check")
6. List the files and show the first 15 lines of SKILL.md
7. Block if critical issues found, or if SkillSpector says DO_NOT_INSTALL
8. Stop with "Not installed: approve it in your own terminal" (exit code 2).
   Claude's shell has no terminal, so the script never asks there and never reads piped input.

Then:
9. Show the developer the audit result, file list and preview, and say if it is an update
10. Give them the command the script printed, to run from the project folder in their own terminal
   (if an older Git Bash window says "Not installed" too: `winpty python3 ...`)
11. They answer yes or no there. Never pipe an answer in or answer for them.
12. On yes the script writes .claude/skills/{name}/ and the manifest together: it adds the skill to
   manifest.approved_skills, records its ID in `skill_search.installed` and its scan in
   `skill_search.scans`. If either step fails, both are left as they were.
13. Run `--list` to confirm, then remind them to restart Claude Code

### SkillSpector check
`scripts/guards/skill-scan.py` runs NVIDIA SkillSpector (Apache 2.0) on the downloaded folder:
`skillspector scan <dir> --no-llm --format json`. Its `risk_assessment.recommendation` decides:
DO_NOT_INSTALL blocks, CAUTION warns, SAFE passes; SAFE from an incomplete analysis warns.
Raven's own patterns always run too.

Install it (Python 3.12 or 3.13): `uv tool install --python 3.13 skillspector`.
If it is missing, fails or writes a bad report, the install says so, writes `skill_scan_fallback`
to `.raven/audit/YYYY-MM-DD.log`, and Raven's patterns decide alone. On Windows, WDAC can block
its native modules (yara-python, ormsgpack); that is the same fallback.

Where data goes: even with `--no-llm`, SkillSpector looks package names up on OSV.dev unless
`SKILLSPECTOR_OSV_DB_PATH` points at a local database. File contents leave the machine only
when the LLM pass is on, and only to the provider and model Raven passes in
(`SKILLSPECTOR_PROVIDER` / `SKILLSPECTOR_MODEL`). Each scan prints where its data goes.

### LLM pass
Off unless a provider AND a model are set; a provider's default model is never used, so Opus
or Fable run only when someone types the name. When both are set and nothing else says on or
off, a CAUTION result offers the LLM pass; only a person in a real terminal can say yes.

For one run: `--llm` / `--no-llm`, with `--provider` and `--model`.
Highest first: `--no-llm` > team `llm: required` > `--llm` > personal setting > team default >
the CAUTION offer > off.

### SkillSpector settings
Team minimum, in .raven/manifest.json:
`"skill_search": {"scanner": {"mode": "auto", "llm": "offer", "allowed_providers": ["ollama"],
"provider": "ollama", "model": "llama3.1"}}`
- `mode`: `off` (patterns only), `auto` (SkillSpector when it runs), `required` (no SkillSpector, no install)
- `llm`: `off`, `offer`, `on` (team default), `required` (no provider and model, no install)
No `scanner` block means no team minimum.

Personal settings live in `.raven/skillscan.json` (gitignored). They may only be stricter than the
team's and may only use providers the team allows. The developer changes them by typing one of
these as the whole message (the `skillscan_mode.py` hook acts on nothing else; pasted or quoted
text does nothing):
- `skillscan llm on <provider> <model>` · `skillscan llm off`
- `skillscan off` · `skillscan auto` · `skillscan required`
- `skillscan status`

Or in their own terminal: `python3 .claude/scripts/skill-search.py --scanner-llm on --provider P --model M`
(or `--scanner-llm off`), which asks yes or no before saving.
Never change these settings yourself, and never edit .raven/skillscan.json or the manifest's
`scanner` block. When asked in other words, tell the developer which phrase to type.

### Rescan and list
`--rescan {name}` or `--rescan --all` scans folders in .claude/skills/ in place, with the same
settings. It labels folders Raven did not install and says if a folder changed since its last
scan. It prints every result and never deletes anything. The new scan records are saved only
after a yes typed in the developer's own terminal, so give them the command it prints.

`--list` shows each skill folder: ✅ scanned (scanner, result, date), ⚠ changed since scan,
? never scanned.

### Turning skills.sh off
In .raven/manifest.json, leave "skills.sh" out of `skill_search.sources`:
`"skill_search": {"sources": ["anthropic", "github"]}`. No setting means all three.

### After install
Remind developer:
- Review full SKILL.md before using
- Pin to commit hash for production use
- Re-audit on every update (`--rescan {name}`)
