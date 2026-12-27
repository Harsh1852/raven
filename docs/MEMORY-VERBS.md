# Memory verbs

A small, stable list of things the agent can do with project memory. A verb marked **built** works today in `scripts/memory/`. A verb marked **planned** is not built yet; do not rely on it.

| Verb | Status | How |
|---|---|---|
| remember | built | `python3 scripts/memory/decision.py add "<text>" [--src <commit>] [--topic T] [--files PATH …]` |
| supersede | built | `python3 scripts/memory/decision.py supersede D<n>[,D<m>…] "<text>" [--src <commit>] [--topic T] [--files PATH …]` |
| recall | built | `python3 scripts/memory/memory-search.py "<words>" [--limit N] [--any] [--project P] [--all-projects]` |
| confirm | built | `python3 scripts/memory/decision.py confirm P<n> [--text "<words>"] [--supersedes D<n>[,D<m>…]] [--src <commit>] [--topic T] [--files PATH …]` |
| reject | built | `python3 scripts/memory/decision.py reject P<n>` |
| propose | built | `python3 scripts/memory/decision.py propose "<text>" [--asked] [--via agent\|words] [--topic T] [--files PATH …]` (the agent, when it hears a decision) |
| expire | built | `python3 scripts/memory/decision.py expire [--days N]` (the capture also does this every turn) |
| export | built | `python3 scripts/memory/decision.py export [--project P \| --all-projects] [--dry-run]`; `export --infer-topics [--dry-run]` backfills topics (see "Topics") |
| show | built | `python3 scripts/memory/decision.py show D<n> [D<m> …] \| --all [--project P]` (read-only: full hub lines, replaced ones too, secrets masked; exit 2 for an unknown id) |
| related | built | `python3 scripts/memory/memory-search.py --related <path\|topic> [--project P] [--all] [--limit N]` (read-only: what is recorded about a file or area; see "Related") |
| question | built | `python3 scripts/memory/decision.py question "<text>"` (an open question; see "Open questions") |
| answer | built | `python3 scripts/memory/decision.py answer Q<n> [--decision "<text>"] [--src <commit>] [--topic T] [--files PATH …]` |
| delta | planned, not built, not yet defined | |

## Rules

- Run `remember`, `supersede`, `confirm`, `reject` and `recall` **only when the user asks**. They make no model call.
- Decisions you state are *proposed* (by the agent, or by the phrase rules at the end of the turn) and you are asked once (see "Proposed decisions"). A proposal is not a decision: it never reaches `## Key decisions` without your yes.
- The agent may **suggest**: if it notices decisions nobody recorded, it lists them and asks. It records only after the user says yes, never silently. The card's rule line says so. This is an instruction to the agent, not something the script can enforce.
- Add `--dry-run` to see the line without writing it. Add `--project <name>` to pick a hub other than the current repo's.
- **Which project:** every script finds the project root the same way, wherever the shell is inside the project: `CLAUDE_PROJECT_DIR`, else the git top folder of the current folder, else the nearest folder above with `.raven/manifest.json`, else the current folder. The name then comes from that root's `.raven/manifest.json` (`project`), else its git remote, else its folder name. So running `decision.py` from `src/` no longer files decisions under a project called `src`. A relative path given in a subfolder (`--files helpers.py`, `--related helpers.py` from `src/orders/`) is read from that subfolder.

## Where a decision is stored

One line under `## Key decisions` in `~/RavenVault/projects/<project>.md`, newest first:

```
- D3 · 2026-12-14 · chose X because Y · topics: orders, api · src: <commit> · replaces D1
```

- `topics:` is written only when the decision has topics (see "Topics"). It always comes right after the text; the other fields are read by their prefix, so their order does not matter to the readers.
- `src:` is written only if you pass `--src`. The text is one line, up to 300 characters; a `·` inside it becomes `;`.
- `supersede` strikes the old line and keeps it, and the new line says `replaces D<n>`. One change that replaces several decisions is one line: `supersede D1,D2 "<text>"` (or `confirm P<n> --supersedes D1,D2`) strikes each in the same hub write, and the new line says `replaces D1, D2`. Its note links each old decision (`Replaces [[…-D1]]`, `Replaces [[…-D2]]`), so the graph draws one edge per replaced decision. Without `--topic`, it keeps the topics of the decisions it replaces (at most 3). If any id is unknown or already replaced, nothing is written:

  ```
  - ~~D1 · 2026-12-10 · chose A because B~~ · replaced by D3
  ```

- Nothing is deleted. Replaced lines stay in the hub but are hidden from the memory card.
- Ids only go up: a new decision gets the highest id in the section plus one, struck lines included.

### Open questions

`decision.py question "<text>"` adds `- [ ] Q<n> · <date> · <text>` at the end of `## Open questions` (the section is created before `## Key decisions` if missing). An open question with the same text is not added twice. The card lists open questions; answered ones are hidden. `decision.py answer Q<n>` marks it `- [x] Q<n> · … · answered <date>`; with `--decision "<text>"` the answer is also recorded as the next decision in the same hub write, and the question line ends `· D<n>`. Hand-typed `- [ ]` lines without a `Q<n>` id keep working on the card; `answer` only takes Q ids. Same lock, backup, masking and atomic write as the other verbs. The card's rule: an open question the user raises is asked about first, like a decision, then recorded with `question`.

### Topics

A decision can name the topics it is about: the same names concept notes use (`orders`, `auth`, `database`, …, from `scripts/memory/topics.py`). At most 3; none is fine, and a line without `topics:` works as before. Topics come from files, never from guessing at the wording:

| Source | When |
|---|---|
| `--topic orders` (repeat it, or `--topic orders,api`) and `--files src/orders/totals.py …` | On `add`, `supersede`, `propose` and `confirm`. Each file goes through `topics.relative_path` (absolute, relative and Windows paths) and `topics.topic_for`; a file with no topic adds nothing. Ranked as below ("Which file topics count"). Both options together: `--topic` first. |
| `--src <commit>` and no `--topic`/`--files` | The files `git show --name-only <commit>` lists. No git, a bad commit or no topic gives no topic and no error. |
| `supersede` with no `--topic`/`--files` | The replaced decision's topics are kept (it is usually the same area). If it had none, the `--src` commit's are used. |
| End of a turn (`knowledge-extract`) | A topic only when the files the turn wrote agree on **one** (after minority docs/tests are dropped); a turn that touched two or more areas gives no topic. It goes on the P lines the phrase rules add, and on the agent's own proposals from that turn (P ids newer than at the last end of turn, in `.raven/memory/capture-state.json`) that have none; topics the agent set are never touched. Two sessions in one project at the same time can tag each other's proposals; `confirm --topic` fixes that. |
| `confirm P<n>` | The proposal's topics carry over. `confirm P<n> --topic …` (or `--files`) replaces them, so a wrong guess from the turn's files is fixed when you say yes. |

**You see the topic when you are asked.** The question shows a proposal's topics in its first option, `Record as decision (topics: orders) / Change wording / Drop it`, and nothing extra when it has none. This holds for the end-of-turn question, the next-prompt fallback and the agent's own same-reply question. Turn files can mislead (deciding "keep logs 30 days" while editing `src/orders/` tags it `orders`), so "Change wording" covers the topic too: answer "topic: logging" and the agent runs `confirm P<n> --topic logging`. The agent proposes mid-turn, before the end-of-turn topics exist, so the card's rule has it pass `--topic <area>` (or `--files`) itself when it knows the area; then the topic in its question is the one it set.

**Which file topics count** (commits, `--infer-topics`, `--files` and turns). Each file with a topic counts once. `docs` and `tests` (what `topics.py` gives READMEs, changelogs, `docs/`, `test_*`, `*.spec.*`, `tests/`, …) are padding when their files are **at most half** of the files with a topic: then they are dropped. When they are more than half they stay, and when they are the only topics they stay. The rest is ranked by file count (ties in file order), at most 3. For a turn, the result must be a single topic. Examples: 5 orders + 1 test + README → `orders`; 1 orders + 4 docs + 3 tests → `docs, tests, orders`; only docs → `docs`; `src/orders/x.py` + `README.md` → `orders` (exactly half is dropped); orders + auth + deploy in one turn → no topic. An explicit `--topic docs` or `--topic tests` is always kept.

The hub line is the record (`· topics: orders, api`, on D and P lines). The decision note gets `topics: [orders, api]` in its front matter and a `Topic: [[concepts/<project>-orders]]` line per topic, which is all the vault graph needs for a concept → decision arrow. The concept note may not exist yet (it is written once 2 files of the topic were written), so the link can point at a note that comes later; until then the graph hangs the decision from its project.

**Backfill:** `decision.py export --infer-topics [--dry-run]` adds topics to lines (live and replaced) that have a `src:` commit and no topics, from that commit's files. It never overwrites topics, prints every line it changes (`- old` / `+ new`), works on one project (not with `--all-projects`), backs up the hub like any write, and then rewrites the notes. With `--dry-run` it only prints.

The memory card shows `· topics: …` on full lines on purpose. Short lines and hints are cut from the decision text only.

**Two repos with the same name share one hub.** The project name comes from `.raven/manifest.json`'s `project`, else the git remote's repo name, else the folder name. Set `project` in the manifest to keep two unrelated repos (say, two called `api`) apart; they then also keep their topics apart.

### The decision note

After every `add` / `supersede`, each numbered hub line is also written as a note, `~/RavenVault/decisions/<project>-D<n>.md`, so the vault graph and Obsidian see it:

```
---
type: decision
name: "D3 · chose X because Y"
title: "chose X because Y"
project: <project>
id: D3
date: 2026-12-14
status: live            # replaced, once a later decision supersedes it
src: <commit>           # only with --src
replaces: D1            # or replaced_by: D4 on the old note
source: hub-key-decisions
tags: [decision, raven]
---
# D3 · chose X because Y

[[projects/<project>]]
Replaces [[decisions/<project>-D1]]
```

- **The hub line is the record.** The note is a copy: the memory card reads the hub, and `memory-search.py` skips notes marked `source: hub-key-decisions` so a decision is not found twice. Edit the hub line, then run `export`; editing the note alone changes nothing that lasts.
- **`export`** writes the notes from the hub lines: use it once to backfill decisions recorded before notes existed, and after editing hub lines by hand. Unchanged notes are not rewritten, so running it again is harmless. Hand-typed bullets without the `D<n> · <date> ·` format get no note.
- **Never deleted.** A note whose hub line is gone is listed by `export` and left alone.
- The note text goes through the same secret masking as the hub line. If masking is unavailable, no note is written.
- If the hub line was written but a note was not, `decision.py` still exits 0 and prints the `export` command to run.
- Only the newer note links to the older one, so the graph draws one arrow per replacement (old → new).
- `knowledge-extract.py` no longer writes decision stubs: decisions are recorded only through `decision.py`, when the user asks.

## Proposed decisions (agent rule + phrase rules, asked once)

A decision you state in any wording becomes a **proposal** (`P<n>`), and you are asked once whether to record it. Nothing reaches `## Key decisions` without your yes.

**Two ways a proposal is made**

| | Agent rule (main) | Phrase rules (safety net) |
|---|---|---|
| Who | The agent, from the card's rule | `knowledge-extract.py` (Stop hook), via `scripts/memory/decision_capture.py` |
| Catches | Any wording, in context: "Postgres it is", "keep logs 14 days", "React, not Vue", "yes, option B", a button you picked | Fixed wording in your own prompts: "we decided (not) to", "we agreed to", "let's go with", "we'll go with", "use X instead of Y", "we're switching to", "decision: …", "from now on, …" |
| Writes | `decision.py propose "<one plain sentence>" --asked` (`via: agent`) | The sentence as you wrote it (`via: words`) |
| Asks you | In the same reply (no extra model call) | The Stop hook blocks the end of the turn (exit 2) so the agent asks before ending |

The phrase rules read only your prompts not read before (per session, `.raven/memory/capture-state.json`); never tool results (so not button answers; the agent rule covers those), injected `<system-reminder>`/command blocks, pasted content, quoted lines or code. They also skip a prompt after which the agent ran a decision command (`decision.py propose/confirm/supersede/reject/add`): the agent handled it, and its own wording would otherwise get a near-duplicate proposal. They skip questions and undecided wording ("should we", "haven't decided", "if we decide", "maybe", "they decided"), and take at most 3 a turn.

**One proposal per decision:** `propose` refuses text the hub already holds, as a decision or a proposal in any state (`already decided as D2`, `already proposed as P3 (rejected)`); the phrase rules skip it the same way. A rejected proposal is never proposed again.

**The line:**
```
- P4 · 2026-12-23 · Keep application logs for 14 days · via: agent · asked: 2026-12-23
- P5 · 2026-12-23 · Let's go with Postgres for orders. · via: words · session: <id> · asked: 2026-12-23
```
`asked:` is set when you have been asked, by the agent (`--asked`) or by the hook; a proposal is asked about once.

**End of the turn** (all Stop hooks run in parallel): `knowledge-extract.py` writes concept links and new proposals in **one** hub write, then, if any open proposal has no `asked:` (and `stop_hook_active` is not set), marks them asked and exits **2** with the question on stderr. Claude Code then does not end the turn: the agent asks you (*Record as decision / Change wording / Drop it*), and the next Stop finds nothing new and exits 0.

**If it cannot ask then** (you interrupted the turn, Claude Code's limit of 8 blocks in a row, or a host without Stop hooks): at your next prompt `memory-card-hook.py --event turn` prints the question for the agent ("Before starting on this request, ask …") and marks it asked.

**Conflicts:** if a proposal contradicts a live decision on the card (MySQL vs. a recorded Postgres), the agent says which one and offers *Record, replacing D<n>* (`confirm P<n> --supersedes D<n>`), so two contradicting decisions are not both live. Spotting the conflict is the agent's judgement; the scripts do not compare meanings.

**Your answer:** `confirm P<n>` records it as the next `D` (`· from P<n>`; the P line becomes `~~…~~ · confirmed as D<n>`), optionally in other words (`--text`) or replacing a decision (`--supersedes D<n>`), in one hub write. `reject P<n>` strikes it (`· rejected`). Ignored: it stays on the card as unconfirmed, is never asked again, and after `expire_days` is struck as `expired`; `confirm` still works on it later. Nothing is deleted.

**Hub lock:** the Stop hooks that rewrite the hub (`obsidian-log` via `update_hub_recent_session`, `knowledge-extract`, and `decision.py`) do read-change-write under `vault_common.hub_lock` (a lock file in `projects/.locks/`; wait up to 5 s; a lock older than 60 s is from a crashed writer and is taken over). A writer that cannot get the lock skips its write that turn; the phrase rules then read the same prompts again next turn.

**Elsewhere:** the card shows up to 3 open proposals under `## Unconfirmed decisions`. Search labels them `decision (proposed)` / `proposal (closed)`. The graph draws open ones as `P<n> (proposed) · …` in light rose with a dashed outline, and hides closed ones.

**Settings** (`.raven/decisions.json`):

| Key | Values | Default |
|---|---|---|
| `auto` | `propose`; `record` (phrase rules write `D` directly, no confirmation: main's behaviour, opt-in); `off` (no capture; the card goes back to "record only when asked") | `propose` |
| `ask` | `now` (block and ask at the end of the turn); `card` (wait on the card) | `now` |
| `expire_days` | number | `14` |
| `related` | `on`; `off` (the card's lookup rule drops its `--related` part; see "Related") | `on` |

## What the card shows

`.raven/memory/CARD.md` is read at session start and after compaction. Every live decision is on it in some form; nothing is left out without saying which.

**Reading.** The whole `## Key decisions` section is read (or the older `## Decisions`), up to 1,000 bullets. Replaced (struck) lines and placeholders like `(none yet)` are dropped, then decisions are ranked newest first (by date, then id; hand-typed lines without `D<n> · <date>` come last, in file order). Open questions keep file order; answered `[x]` ones are hidden.

**Budgets** are in *estimated* tokens: about 1 per 4 ASCII characters and 1 per other character, so a hub in Chinese, Japanese or Korean gets about the same card size as one in English. It is an estimate, not a tokenizer (it can be off by about 20% on code-heavy text). Decisions get 1,000 and open questions 375. Room one list does not use goes to the other, so a project with no open questions gives all of it to decisions.

**Tiers**, filled in rank order:

1. **Full lines.** If every live decision fits in full, all are shown in full and nothing else happens. A single line is never cut below about 250 tokens; a longer one ends `… (decision.py show D<n>)`.
2. **Short lines.** When not everything fits, full lines (newest first) stop at 75% of the budget, or earlier so that every remaining decision (up to 100) can still get a hint. The next decisions get one line each, cut to about 25 tokens (`…`), while the hints keep their room.
3. **Hints.** The rest are listed by id with a few words from the start of each decision, filler words dropped: `- also live: D7 Cancelled orders kept 90 days · D4 Prices stored integer cents · …` (8 per line). A bare id gave the agent no reason to look a decision up, so in trial runs it missed live decisions; the hint says what each one is about. At most 100 decisions are listed this way, then `- and N older (decision.py show --all)`. Hints count toward the budget. Every decision that is not in full or shortened gets one: hints shrink from about 8 tokens to 4 before any decision is left with only `- also live, id only: D2, D1`, which is a last resort (in trial runs the agent looked up hinted decisions, but never a bare id; a 40% cap on hints was tried and dropped for that reason). Hand-typed lines have no id, so they are never listed this way: if they don't fit as short lines they are counted, `- +N hand-typed decisions without ids (in the hub; search with memory-search.py)`.

The first line of each list says what happened: `33 live: 2 in full, 31 as hints (full text: decision.py show D<n>)`, or `5 live, all in full` (other parts: `N shortened`, `N by id`, `N older not listed`, `N hand-typed not shown`). Questions use the same tiers without ids and end with `- (+N more open questions in the hub; search with memory-search.py)`. An empty list is `- (none)`. The newest decision and the first question are always in full, even if a very small budget is set.

**Settings** (`.raven/decisions.json`): `card_decisions_tokens` (default `1000`) and `card_questions_tokens` (default `375`). `0` means no limit. A missing, negative or non-number value uses the default.

**Older synced copies.** The card mentions `show` only when the `decision.py` next to the script that writes the card has it. Otherwise the hints point at the hub and `memory-search.py`.

Every list line, hints included, counts toward the budget; only the newest decision may go over it, because it is always in full. Up to 3 unconfirmed proposals are shown (each cut at 240 characters). Before anything is written, the full, unclipped text of every listed item (so also the text hints are cut from) is checked for secrets, and the finished card is checked again; a match keeps the old card. The write is atomic. The card is rebuilt at the next Stop, not at once. `CARD_SCHEMA` is still 1.

### The card's agent rules, in full

The card keeps one short line per rule. This is what each line means:

- **Schema and staleness.** If `schema` is not 1, say `MEMORY: INVALID` and do not invent memory. If `written_at` is older than `stale_after_hours`, the card is `STALE`: do not treat it as current.
- **Vault.** Do not read `~/RavenVault` or `knowledge-graph.json` unless the user asks. Decisions live in the project hub and are read with `decision.py show` or `memory-search.py`; `.raven/decisions.json` holds only settings (in trial runs the agent took it for the decision store).
- **Look decisions up before acting.** Before answering about, or changing code in, an area the full lines don't cover, check the short and also-live lines and run `decision.py show D<n>` (or `memory-search.py "<words>"`, read-only) for any that may apply. When `show` is missing (an older synced `decision.py`), the card names `memory-search.py` instead.
- **Check the area before answering or editing** (same rule line, Stage H3). Before answering about or editing an area, the agent runs `memory-search.py --related <file or topic>` (for a question, a topic: `--related orders`) once per topic per session. If a change would go against a live decision, it names the decision and asks before editing: keep it / replace D<n> / change the request. If a decision only relates, it mentions it in the reply and carries on. The rule also says exit 3 means "could not check", not "no decisions". The `--related` part is left out when `.raven/decisions.json` has `"related": "off"`, or when the `memory-search.py` next to the card writer has no `--related` (an older synced copy).
- **Where the scripts are.** The card names the folder once: `- Run each script named on this card as python3 "<abs>/scripts/memory/<script>" (not ./scripts).` The folder is the one holding the `vault_common.py` that writes the card (forward slashes, quoted), so the `decision.py` and `memory-search.py` it names match it. The other rule lines use the bare names (`decision.py show D<n>`). The card is rebuilt every turn, so the path follows plugin updates, and it works in a plugin-only project with no `scripts/` folder (`CLAUDE_PLUGIN_ROOT` is set only inside hooks, not in the agent's shell). The interpreter is `python3`, as in `hooks/hooks.json`.
- **Decisions** (default, `auto` not `off`). When the user states or agrees to a decision in any wording, including picking an option the agent offered, the agent runs `decision.py propose "<the decision as one plain sentence>" --asked` and asks in the same reply: *Record as decision / Change wording / Drop it*. On a yes: `confirm P<n>` (with `--text "<words>"` for changed wording). On a no: `reject P<n>`. If the decision conflicts with a live decision on the card, the agent says which one and offers *Record, replacing D<n>* (`confirm P<n> --supersedes D<n>`). What counts: how the product or code should be, lasting rules. What does not: one-off actions (commit, push, run tests) and questions. The agent never records a decision without the user's yes; `add` and `supersede` are only for when the user asks directly.
- **Decisions with `auto: off`.** Record a decision only if the user asks, or after listing it and the user says yes; never silently (`decision.py add "<text>"` or `supersede D<n> "<text>"`).
- **Unconfirmed decisions** (shown only when there are some). They are not settled: do not act on them. Each is asked about once (at the end of the turn it was spotted); if the user leaves it, it is not asked again.
- **`show --all`** prints every line of the decisions section, for the `and N older` ones.

## Safety

- Before every write the hub is copied to `~/RavenVault/projects/.history/` (last 10 kept). If that copy fails, nothing is written.
- The hub is replaced in one step, so a failed write leaves it unchanged.
- Decision text is checked against the same 11 secret patterns as the commit gate. A match is replaced with `[REDACTED:<label>]` and a line is printed to stderr (labels only, never the value). If the pattern module is missing, nothing is written (exit 1).
- Exit codes: `0` done, `1` write failed (nothing changed), `2` bad input (empty or too long text, unknown or already replaced id).

## Search (`recall`)

Read-only keyword search. No index, no model call, no network, nothing is written.

- **Where it looks** (this project only; `--all-projects` widens it): the hub, `sessions/<date>-<project>.md` (exact project name), and notes in `concepts/` and `decisions/` that the hub links to or whose front matter says `project: <name>`. `sessions/raw/` and `projects/.history/` are never searched.
- **Matching:** case-insensitive. A line must hold every word; `--any` means at least one. A fact split over two lines can be missed. **Retry:** when no line holds every word (and `--any` was not given), the search runs once more with any of the words, leaving out common words (`the`, `is`, `how`, `should`, `this`, `project`, … see `RETRY_STOP_WORDS`) and words under 3 characters. Its output starts `no line has all N words; showing lines with any of '…' (skipped common or short words: …)` and each line ends `(k of M words)`; lines with more of the words come first. If only common or short words are left, or the query is one word, there is no retry. A question like "How should money be stored in this project?" so becomes a search for `money stored`.
- **Order:** replaced decisions last (marked `decision (replaced)`); otherwise more words matched, then live decisions, other hub lines, decision notes, concept notes, session notes; newer before older.
- **Output:** the top 8 (`--limit N`), each as `[n] kind path:line  text` with the text cut at 200 characters, then `(+N more matches not shown; use --limit)` when there are more. Files that could not be read or were over 512 KB are listed as a `note:`.
- **Secrets:** printed lines go through the same masker as the writes (`[REDACTED:<label>]`). If the masker is missing, nothing is printed.
- **Exit codes:** `0` results (also from the retry), `1` searched and nothing matched any word, `2` bad input (empty query, bad `--limit`), `3` unavailable: no vault, no notes for that project (check `--project`), every file unreadable, or masker missing. Exit 3 prints `could not check: <reason> (this is not the same as "no decisions")` on stdout (the detail also goes to stderr): nothing was searched, so it says nothing about what is recorded.

## Related (`--related`)

**Ranking (`--about "<words>"`).** With `--about`, the topic's live decisions are ordered by how many of those words they share (stop words and words under 3 characters skipped; refund ~ refunds), then by date, and each match is tagged `[matches: …]`. An old decision that fits the request is listed first instead of being cut by the 40-line cap. Word overlap only, no model call. The card rule passes the request's key words.

**When the agent runs it.** The card's lookup rule tells the agent to run it before answering about or editing an area (a file, or a topic for a question), once per topic per session, and to ask before an edit that would go against a live decision (keep the decision / replace D<n> / change the request); a decision that only relates is mentioned in the reply. This is an instruction on the card, not a hook: nothing enforces it, and whether a change conflicts with a decision is the agent's judgement (the scripts do not compare meanings). There is no PreToolUse hook for it. Turn it off with `"related": "off"` in `.raven/decisions.json`; the `show` / keyword part of the rule stays.

"What is recorded about the code I'm about to change?" Read-only, like `recall`: no model call, no network, nothing written.

```
$ memory-search.py --related src/orders/totals.py
topic: orders  (from src/orders/totals.py)
decisions (live)
  D7  2026-12-23  Round order totals per line, not per order
  D4  2026-12-10  Orders store prices in cents
unconfirmed
  P9  2026-12-23  Keep cancelled orders for 90 days
concept   concepts/raven-orders.md  (12 files, last 2026-12-22)
sessions  2026-12-22, 2026-12-19, 2026-12-15  (wrote files in orders)
note: 3 live decisions have no topic; use a keyword search for those
```

- **Path or topic:** the argument is a path when it has a `/`, `\` or `.`, or names a file in the project (`Makefile`). A path is made project-relative with `topics.relative_path` (Windows paths, any case) and mapped with `topic_for`. Anything else is a topic name; it must be known: on one of this project's D or P lines, a concept note of the project, or a name `topics.py` gives.
- **Reads** this project's hub (live D lines and open P lines whose `topics:` names the topic), its concept note `concepts/<project>-<topic>.md` (`files`, `last_seen`; a missing note is fine) and the `### Top files` lists of its session notes.
- **Limits:** 8 decisions (`--limit N` changes it), 3 proposals, 5 sessions, each with `(+N more)`. Live decisions newest first. Replaced ones are left out; `--all` lists them struck, after the live ones (`~~D1~~ … (replaced by D3)`).
- **No topic:** the last line counts live decisions without topics (numbered and hand-typed); a keyword search finds those. A path whose file has no topic gets `has no topic; try a keyword search: memory-search.py "<file name>"`.
- **Same rules as `recall`:** printed lines go through the secret masker, and nothing is printed if it is missing. Exit codes: `0` something recorded, `1` nothing for the topic (also an unknown topic, a path with no topic or outside the project), `2` bad input (empty argument; words, `--any` or `--all-projects` with `--related`; `--all` without it), `3` unavailable (no notes for the project, masker missing), with `could not check: …` on stdout.

## Concepts (`knowledge-extract.py`, Stop hook)

Concepts are the topic areas a project's sessions work in. They are written automatically at the end of each turn, with no model call; nothing here records a decision.

- **Project name:** the hub and concept notes use `.raven/manifest.json`'s project (else the git remote), like the card and `decision.py`; session notes are looked up under `obsidian-log`'s name (the git remote).
- **Input:** only the `### Top files` list of the newest entry in `sessions/<date>-<project>.md` (the files the session wrote). The git status block, the commit line and skills are not read. The session note must be named exactly `<date>-<project>.md`.
- **Hook turns also read git:** at the end of a turn (with a transcript), the files git sees as changed since the last end of turn are added to the turn's Write/Edit files: working-tree changes and untracked files from `git status --porcelain` whose modification time is new, and files in commits made since the HEAD recorded then. An agent that edits through Bash (`python -c`, `sed`) gets concepts too. Each file counts once per change; the state is kept per session in `.raven/memory/capture-state.json`. On a session's first turn, dirty files older than the session (its transcript's first timestamp) are not counted. Ignore rules are the same (`.raven/`, `.claude/`, `node_modules/`, …). No git, or more than 2,000 changed paths: only the tool calls count. Session notes (`obsidian-log`'s `### Top files`) still list Write/Edit files only, so `--related`'s sessions line does not see Bash edits yet.
- **Paths** are made relative to the project root (`CLAUDE_PROJECT_DIR`, else the git top folder, else the current folder; case-insensitive for Windows paths). A path outside the project is dropped, so folders above it never become topics. Tool and memory files are skipped: `.raven/`, `.claude/`, `.git/`, `node_modules/`, build output, `CLAUDE.md`, `AGENTS.md`, lock files.
- **Topic** (`scripts/memory/topics.py`): a keyword in the path, matched as a whole token (`login`/`oauth`/`jwt` → `auth`, `migrations`/`.sql` → `database`, `routes`/`controllers` → `api`, `pages`/`.tsx` → `ui`, `billing`/`stripe` → `payments`, `docker`/`terraform` → `deploy`, `.github/workflows` → `ci`, `queue`/`cron` → `pipelines`, `docs`/`README` → `docs`, test files → their subject or `tests`); otherwise the first folder that is not generic (`src`, `lib`, `app`, `utils`, ... are skipped), so `src/orders/totals.py` → `orders`. Files with neither get no topic.
- **When:** a topic becomes a concept once 2 different files of it were written (`MIN_FILES`), counting this project's earlier session notes too. Until then it prints `needs 2`.
- **The note:** `concepts/<project>-<topic>.md`, with `type: concept`, `project`, `topic`, `icon`, `first_seen`, `last_seen`, `files`, `source: knowledge-extract`, a `[[projects/<project>]]` link, and the newest 30 files with the date each was last written. The file list is rewritten; anything under `## Notes` is yours and kept. A note at that path that this script did not write is never touched.
- **The hub:** each concept is listed once under `## Concepts` as `[[concepts/<project>-<topic>]]` (a `(none yet)` placeholder is replaced; a missing section goes before `## Recent sessions`). The hub is backed up into `projects/.history/` first and written through a temp file. If the backup fails, or the hub is not valid UTF-8, the hub is left as it is (the note is still written).
- **Safety:** note text goes through the secret masker; if masking is unavailable, nothing is written. Running again on the same entry changes nothing. `--dry-run` prints what would change.
- Older concept notes from the previous version (`concepts/raven-vault.md`, `knowledge-graph.md`, ...) are left alone; the new names cannot clash with them.

## Vault graph (dashboard only)

The vault graph (`scripts/dashboard/graph.py`, shown on the dashboard) is built from the notes in `~/RavenVault` each time. Agents do not read it, and memory search does not use it. It reads the hubs and writes nothing to them.

- **Decisions:** decision nodes come only from note files in `~/RavenVault/decisions/*.md` (same as main). The graph does not parse hub lines itself; it shows them through the notes `decision.py` writes (see "The decision note"). For those notes the arrows come from the front matter (`project`, `topics`, `replaces`), not from the links in the note body:
  - **concept → decision** for each topic whose concept note exists;
  - **project → decision** when none does (no topics, or the concepts are not written yet). A project points only at decisions no concept holds;
  - **old → new** (`replaced_by`) for each decision a note replaces.
- **Hubs:** a project points at its concepts, its sessions and the decisions no concept holds; a concept points at its decisions. A concept's or session's link to its project is drawn project → note. The dashboard places the boxes with a force layout (vis-network physics when the CDN loads, a small built-in version offline), so each project and concept sits among the boxes it points at. There are no fixed rows; the arrangement can shift a little between loads online. Boxes do not overlap, and the vis-network view stays springy (dragging a box moves its neighbours). Spacing grows with the number of boxes, so small graphs stay compact. After the first layout any boxes that touch, by their real size, are pushed apart, and while physics runs a light push-apart pass on every frame keeps them apart; a box you are dragging is never pushed, the others make way. After you drop a box the graph reacts for about 2.5 seconds (3 seconds after it first loads), then boxes are pushed apart once more and the motion stops, so a big graph does not keep drifting. The offline view pushes boxes apart once, after its layout. Decision nodes carry `status` (`live`, `replaced`, `proposed`) in the JSON.
- **Styling:** a replaced decision is faded. The arrow into it (from its concept or project) and the arrow from it to the decision that replaced it are amber dashes, so its whole path reads as one trail. Open proposals are light rose with a dashed outline. Sessions are shown; the type checkboxes hide any kind. A hidden node passes its links through: unchecking concepts hides the concept boxes but draws project → decision for their decisions (hover says `via <concept>, hidden`).
- **Sessions and concepts:** a session points at each concept whose files it wrote, as grey dashes (`touched`; hover says how many files). The graph matches the session note's `### Top files` (absolute paths) against the paths a concept note lists under `## Files` (relative), only within the same `project:`. Nothing is written to the notes. These links do not pass through a hidden concept.
- **Tools above the graph** (page only; nothing is written):
  - **Size by links:** boxes are sized by type, largest first: project (2.3–2.6×), session (1.8–2.05×), concept (1.4–1.65×), then decisions and proposals (1–1.2×). The bands never overlap, so a project is always the biggest box; within its band a box grows with its links, relative to the busiest box of that type. Hidden boxes do not count.
  - **Ego mode** (checkbox, on by default): clicking a box dims everything except it and the boxes it links to directly; clicking empty space clears it. The briefing still opens.
  - **Search:** type a name (suggestions come from the boxes shown) and press Enter: the view moves to that box, highlights it and opens its briefing.
  - **Path:** pick *from* and *to* (or click a box, then Shift+click another) to draw the fewest-links route between them in blue, arrows ignored. "No path" when they are not connected. **Clear** removes any highlight.
- **Broken links:** `python3 scripts/dashboard/graph.py --check-links` prints links whose target note does not exist (checked on disk, so old sessions outside the 30-day window are not reported). It writes nothing and always exits 0. The JSON export carries the same list as `dangling`. A decision's topic link to `concepts/<project>-<topic>` whose concept note is not written yet is not broken: the concept appears once 2 files of the topic were written. Such links are listed apart as `pending concepts: N` (JSON: `pending_concepts`); the graph draws no node for the missing concept and hangs the decision from its project.

## Not covered

`decision.py` and `memory-search.py` live in `scripts/memory/`. `raven-sync` copies them to registered projects (they are in `sync-manifest.json`), and the plugin zip carries all of `scripts/memory/`. They are not in the `raven-core` stub mirrors.

A project that has only the plugin, with no `scripts/` folder of its own, finds them under `${CLAUDE_PLUGIN_ROOT}/scripts/memory/`. The memory card names the absolute folder instead (see "The card's agent rules, in full"); the PreCompact note still gives both forms. In trial runs `CLAUDE_PLUGIN_ROOT` was set only inside hooks, not in the shell Claude runs ordinary commands in.
