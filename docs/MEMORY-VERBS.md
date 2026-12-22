# Memory verbs

A small, stable list of things the agent can do with project memory. A verb marked **built** works today in `scripts/memory/`. A verb marked **planned** is not built yet; do not rely on it.

| Verb | Status | How |
|---|---|---|
| remember | built | `python3 scripts/memory/decision.py add "<text>" [--src <commit>]` |
| supersede | built | `python3 scripts/memory/decision.py supersede D<n> "<text>" [--src <commit>]` |
| recall | built | `python3 scripts/memory/memory-search.py "<words>" [--limit N] [--any] [--project P] [--all-projects]` |
| delta | planned, not built, not yet defined | |

## Rules

- Run `remember`, `supersede` and `recall` **only when the user asks**. They never run on their own, and they make no model call.
- The agent may **suggest**: if it notices decisions nobody recorded, it lists them and asks. It records only after the user says yes, never silently. The card's rule line says so. This is an instruction to the agent, not something the script can enforce.
- Add `--dry-run` to see the line without writing it. Add `--project <name>` to pick a hub other than the current repo's.

## Where a decision is stored

One line under `## Key decisions` in `~/RavenVault/projects/<project>.md`, newest first:

```
- D3 · 2026-12-14 · chose X because Y · src: <commit> · replaces D1
```

- `src:` is written only if you pass `--src`. The text is one line, up to 300 characters; a `·` inside it becomes `;`.
- `supersede` strikes the old line and keeps it, and the new line says `replaces D<n>`:

  ```
  - ~~D1 · 2026-12-10 · chose A because B~~ · replaced by D3
  ```

- Nothing is deleted. Replaced lines stay in the hub but are hidden from the memory card.
- Ids only go up: a new decision gets the highest id in the section plus one, struck lines included.

## What the card shows

`.raven/memory/CARD.md` lists live decisions newest first (by date, then id; hand-typed lines without an id come last, in file order) and open questions in file order (answered `[x]` ones are hidden). The lists are filled in that order until a character budget is used up: the whole card stays under about 2000 characters, 60% of the room goes to decisions, each item is cut at 240 characters (`…`), and at most 8 items per list are shown. If anything is left out, the list ends with `- (+N more not shown)`. The top item of each list is always shown. The limits are constants in `scripts/memory/vault_common.py` (`CARD_MAX_CHARS`, `CARD_DECISION_SHARE`, `CARD_ITEM_MAX_CHARS`, `CARD_MAX_ITEMS`).

The card is rebuilt at the next Stop, not at once. `CARD_SCHEMA` is still 1.

## Safety

- Before every write the hub is copied to `~/RavenVault/projects/.history/` (last 10 kept). If that copy fails, nothing is written.
- The hub is replaced in one step, so a failed write leaves it unchanged.
- Decision text is checked against the same 11 secret patterns as the commit gate. A match is replaced with `[REDACTED:<label>]` and a line is printed to stderr (labels only, never the value). If the pattern module is missing, nothing is written (exit 1).
- Exit codes: `0` done, `1` write failed (nothing changed), `2` bad input (empty or too long text, unknown or already replaced id).

## Search (`recall`)

Read-only keyword search. No index, no model call, no network, nothing is written.

- **Where it looks** (this project only; `--all-projects` widens it): the hub, `sessions/<date>-<project>.md` (exact project name), and notes in `concepts/` and `decisions/` that the hub links to or whose front matter says `project: <name>`. `sessions/raw/` and `projects/.history/` are never searched.
- **Matching:** case-insensitive. A line must hold every word; `--any` means at least one. A fact split over two lines can be missed.
- **Order:** replaced decisions last (marked `decision (replaced)`); otherwise more words matched, then live decisions, other hub lines, decision notes, concept notes, session notes; newer before older.
- **Output:** the top 8 (`--limit N`), each as `[n] kind path:line  text` with the text cut at 200 characters, then `(+N more matches not shown; use --limit)` when there are more. Files that could not be read or were over 512 KB are listed as a `note:`.
- **Secrets:** printed lines go through the same masker as the writes (`[REDACTED:<label>]`). If the masker is missing, nothing is printed.
- **Exit codes:** `0` results, `1` searched and nothing matched, `2` bad input (empty query, bad `--limit`), `3` unavailable: no vault, no notes for that project (check `--project`), every file unreadable, or masker missing. Exit 3 means nothing was searched, which is different from "no results".

## Vault graph (dashboard only)

The vault graph (`scripts/dashboard/graph.py`, shown on the dashboard) is built from the notes in `~/RavenVault` each time. Agents do not read it, and memory search does not use it. It reads the hubs and writes nothing to them.

- **Decisions:** each project hub's `## Key decisions` lines become `decision` nodes (`decisions/<project>-D<n>`), linked to the project (`rel: decision`). A replaced decision gets a `replaced_by` edge pointing to the decision that replaced it (arrow runs old → new). Per project, the newest 10 live decisions are shown, plus any replaced decision a shown one points at (`MAX_LIVE_DECISIONS`). The dashboard's click panel says "D2 is live; replaces D1" or "D1 is replaced by D2".
- **Broken links:** `python3 scripts/dashboard/graph.py --check-links` prints links whose target note does not exist (checked on disk, so old sessions outside the 30-day window are not reported). It writes nothing and always exits 0. The JSON export carries the same list as `dangling`.

## Not covered

`decision.py` and `memory-search.py` live in `scripts/memory/`. `raven-sync` copies them to registered projects (they are in `sync-manifest.json`), and the plugin zip carries all of `scripts/memory/`. They are not in the `raven-core` stub mirrors.

A project that has only the plugin, with no `scripts/` folder of its own, finds them under `${CLAUDE_PLUGIN_ROOT}/scripts/memory/`. The card's rule lines and the PreCompact note give both paths. Not verified: that `CLAUDE_PLUGIN_ROOT` is set in the shell Claude runs ordinary commands in. Hooks get it; `CLAUDE.md` already relies on it for `raven-first.py`.
