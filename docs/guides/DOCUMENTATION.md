# Documentation standard

**In force:** since 2026-09-27; language rules since 2026-09-30; public-text rule since 2026-09-30. **Audience:** the model doing the development work, and the project owner. Older documents stay where they are; this standard applies to every new or changed document.

## Plain-language summary

The same status used to be written down in five places (the Claude instructions, the README, the backlog, the handoff and the entry page), and the copies drifted apart. Now every kind of information has exactly one home, and every other place links to it. Current and historical material are kept apart, and generated pages are never written by hand.

Since 2026-09-29 (the owner's decision) documents fall into two groups. **Codebase documents** go into git and to GitHub together with the code: what the system can do, how it is built, how to install and develop it. **Internal working documents** (handoffs, plans, reports, backlog, decisions log, roadmap) exist only on the development machine: git does not track them, and the daily backup copies them.

Since 2026-09-30 (the owner's decision) **everything that reaches GitHub is written in native-level English**: codebase documents, code, comments, commit and tag messages. Internal working documents stay in Hungarian.

## 1. Ground rules

1. **One piece of information, one place.** If something would have to be written in two places, one of them becomes a link.
2. **Current and historical material are separate.** The current state lives in the entry page, the backlog and the latest handoff. Measurement reports and old handoffs are dated historical records and are never rewritten afterwards.
3. **Generated pages are never edited by hand.** These are the state snapshot, the flow diagrams and the call-site catalogue; run the generating command instead. The state snapshot and the call-site catalogue are built from the local store, so they are local. The flow descriptions are codebase documents.
4. **Numbers only with evidence.** In an internal working document, every measured number comes with the location of its raw run or receipt. A document never promises more than the measurement shows. Codebase documents do not quote measurement results at all (rule 7): they describe what the system does, and the evidence stays in the internal reports.
5. **Language and form:**
   - Codebase documents use native-level **British English** (recognise, colour, cancelled), consistent with the English UI translation and its en-GB number and date formats. Terms come from the [glossary](../GLOSSARY.md); a new term goes into the glossary before it is used.
   - Every codebase document starts with a **Plain-language summary** (3–5 sentences). Code identifiers belong in the technical parts, not in the prose. Two kinds are exceptions: the development models' instruction files (`AGENTS.md`, `CLAUDE.md`) and project skills (`.claude/skills/<name>/SKILL.md`), which are working rules and procedures, and the flow descriptions generated from a flow's contract (`docs/flows/*/FLOW.md`), which say in their first lines that they are generated.
   - UI elements are named by their English UI label, with the Hungarian label in parentheses on first mention, because the UI shows Hungarian by default: **Approve and release** (*Jóváhagyás és kiadás*).
   - Hungarian text printed on documents (for example *számla sorszáma*, invoice number) is document vocabulary: it is quoted in Hungarian with an English gloss.
   - Internal working documents and everything addressed to the owner are in Hungarian and follow CLAUDE.md §8 (plain language, fixed structure).
6. **A codebase document goes into git together with the code**, in the same commit, when both describe the same change. Internal working documents are never committed.
7. **Codebase documents are public: they describe the system, not the development process or the owner's data** (the owner's decision of 2026-09-30, tightening the rule of 2026-09-29). A codebase document:
   - does not link to, name or quote an internal working document: no path into the internal folders, no "internal:" pointer, no numbered handoff or plan. The documentation standard, the development guide and `CLAUDE.md` may describe the internal document *types* as part of the working method;
   - does not use the three-digit round numbers or stage codes of the development process. Where a point in time matters, it names the release (`v1.0.5`) or the date;
   - quotes no figure from real use: how many real documents, emails or mailboxes were processed, when a trial ran, what it cost, how large the store is, how many calls were made. Settings and defaults (a per-item budget, a price per page) describe behaviour and are allowed;
   - names no part of the owner's infrastructure: local machine paths, backup locations, mailbox names, the story of the repository's history;
   - lists open security weaknesses only in the [security notes](../SECURITY.md), briefly; the README links there.

   Release history goes into the changelog, in general terms. The link test (`tests/test_doc_links.py`) and the public-text test (`tests/test_public_docs_076.py`) enforce this; `CLAUDE.md` is outside the public-text test because it has to name the internal documents it tells the model to read. The project skills and agents (`.claude/skills/`, `.claude/agents/`) go to GitHub too and may name those documents for the same reason; every other pattern of the public-text test applies to them, the documents they name by a path must be on disk and known to git, tracked or new and not ignored (unless internal or made while the project runs), and the sections they point to after the name of `CLAUDE.md` or of the development, documentation or design guide must exist (`tests/test_project_skills_281.py`). The single list of internal paths is `jav/core/doc_scope.py`; `.gitignore` matches it (`tests/test_doc_scope_070.py`), and the daily backup reads it too.

8. **Writing for the development models** (a project skill `.claude/skills/<name>/SKILL.md`, an agent definition
   `.claude/agents/<name>.md`, `AGENTS.md` and `CLAUDE.md`; after mattpocock/skills' writing-for-agents, MIT):
   - a skill's description names one trigger for each case the skill covers, so the model loads it at the right
     moment;
   - a pointer says what the material is and when to open it;
   - a rule stays in its one place (rule 1); a skill names its steps and points there (the Project skill row below);
   - a prohibition stands only for a hard limit, together with the goal it serves;
   - a change is tried out, not argued. A fresh model gets the changed text and a few questions to answer from it,
     but not the expected answers, which are kept in a file it is not given; its answers are then compared with
     them. A question set is evidence only for the rules it asks about. The questions and answers are working material and
     stay out of git.

## 2. Document types

| Document | Group | Location | Purpose | Does NOT contain | Updated when |
|---|---|---|---|---|---|
| Claude instructions | codebase | `CLAUDE.md` | Standing working rules, commands, structure and pitfalls for the model | Session state, dated progress, measured numbers | A working rule changes |
| README | codebase | `README.md` | What this is, how to start it, what it can do **now**, where to go next; the list of codebase documents | Measurement results and history (those go into internal reports), anything rule 7 excludes | A capability or the start-up changes |
| Entry page | internal | `docs/INDEX.md` | Current plan, reading paths, list of internal material (plans, reports, historical documents) | A second backlog | A new plan, report or guide appears |
| State snapshot (generated) | local, generated | `docs/STATE.md` | Config versions, contracts, store, git state; **not in git** (it changes on every run) | Hand-written text | `preflight` / Stop hook |
| Call sites (generated) | local, generated | `docs/callsites/` | Questions and thresholds of the JEV call sites and the local call-log statistics | Hand-written text | `python -m jav.cli docs` |
| Flow description (generated) | codebase | `docs/flows/<flow>/FLOW.md` | Steps and diagram generated from the graph contract | Hand-written text | `python -m jav.cli flows` |
| Bank files (generated) | codebase | `docs/BANK_FILES.md` | Which bank files the system reads, how, and what it does not read; generated from `configs/bank_files.json` and the readers' configuration | Hand-written text | `python -m jav.cli docs` (a test checks it is current) |
| Backlog | internal | `docs/BACKLOG.md` | The single priority list, with status and plan IDs | Long justifications (those go into the plan) | Every finished task |
| Decisions log | internal | `docs/DECISIONS.md` | The owner's decisions with dates; append-only | Engineering proposals presented as decisions | Every owner decision |
| Glossary | codebase | `docs/GLOSSARY.md` | Every technical term in 1–3 sentences with an example, plus its Hungarian equivalent | Piles of synonyms | **Before** a new term is used |
| Architecture | codebase | `docs/ARCHITECTURE.md` (overview and the list of parts) and its parts in `docs/architecture/` (each numbered part keeps its section numbers from the single page; section 16 was divided into 16 and 16.2–16.6) | What actually works; planned parts clearly marked | Planned elements shown as finished | A structural change |
| Plan | internal | `docs/plans/NNN/PLAN.md` | Goal, stages and done criteria of a development round | Raw run data | When accepted and at each stage change (status line) |
| Report | internal | `docs/reports/YYYY-MM-DD-<topic>.md` | Conclusions of a measurement, audit or evaluation; release notes | Results corrected after the fact | Once, when closed |
| Guide | codebase | `docs/guides/<TOPIC>.md` | How to do something (installation, development, using the UI: `USER_GUIDE.md`, the config files: `CONFIGS.md`) | Status and measured numbers | The procedure, the UI or the role of a config file changes; a new config file also updates `CONFIGS.md` (a test checks it) |
| Security notes | codebase | `docs/SECURITY.md` | What protects the system and the data, where personal data lives, what is still open | Keys, personal data, links to internal evidence | A protection is added or changed |
| Changelog | codebase | `CHANGELOG.md` | Releases in brief, understandable for the public | Measurement details and figures from real use (those go into the internal release notes) | Every release |
| Project skill | codebase | `.claude/skills/<name>/SKILL.md` | The steps of one procedure (session start, closing a stage, review and merge, release, paid measurement, a changed screen), pointing back to the rules they follow | The rules themselves, copied | The procedure or its source rule changes |
| Handoff | internal | `docs/handoffs/NNN-YYYY-MM-DD-handoff.md` | Session close: what was done, decisions, next step, commit | An independent priority list, status numbers copied by hand | End of session and end of a stage |

**Retired type:** the `docs/CONTINUE_PROMPT_NNN.md` files. The last section of the handoff says how to continue. Existing files remain as historical material.

**Old root-level reports:** the `docs/*_2026-09-2x.md` files do not move, because many places link to them. The entry page lists them under its historical reports heading. New reports go under `docs/reports/` only.

## 3. Required header of plans and reports

Plans and reports are internal working documents, so their header is in Hungarian:

```markdown
# <Cím>

**Dátum:** ÉÉÉÉ-HH-NN · **Állapot:** javaslat | elfogadva | folyamatban | kész | elavult (→ utód) · **Kör:** NNN · **Commit:** <rövid hash, ha van>

## Laikus összefoglaló
3–5 mondat: cél · mit csináltunk · mit jelent · mi a döntés.
```

In a report this is followed by an evidence line (raw run, receipt, commit) and a validity limit: what the report does not claim.

## 4. Life cycle

- **Superseded:** one sentence goes under the first line of the old document: "Superseded: 2026-…, successor: [link]" (in an internal document, in Hungarian). The document is neither deleted nor rewritten.
- **Moving** a document requires a link check. If many links point to the old location, a one-line pointer file stays there.
- **Plan status:** the status field is updated at each stage change. Progress details go into the backlog, not into the plan.
- **Handoff:** earlier handoffs are never modified. A handoff names the commit hash it refers to.

## 5. End-of-session checklist

1. Did a capability change? → the README's "what it can do now" section.
2. Was a task finished? → its backlog status.
3. Did the owner decide something? → decisions log, handoff; persistent memory only on the owner's explicit request (`CLAUDE.md` §2.6).
4. A new technical term? → glossary.
5. A measurement? → a report under `docs/reports/`, with the location of the raw run.
6. A pitfall that came back? Search the earlier handoffs for each pitfall first (after
   EveryInc/compound-engineering-plugin's ce-compound, MIT). One that recurs gets its cheapest lasting form instead of
   another line in the handoff: a guard, a test, a check, or a rule line in `CLAUDE.md` §7 or
   [PITFALLS](PITFALLS.md). It is written on the current stage branch before its merge; after the merge it becomes a
   backlog item with its id, for the next stage branch, and never goes straight onto `main`. At a close before the
   merge (an owner stop, the session's end), a lasting form committed after the reviews needs every required review
   again; at an owner stop it goes into the plan's progress section instead, for after the answer. The handoff names
   only that rule or id, and the handoff review hook (`.claude/settings.json`) refuses a pitfall the previous handoff
   has too without one; a pitfall seen once stays one line.
7. `python -m jav.cli preflight` is green → commit (codebase files only): on the current stage branch before its merge;
   after the merge on the next stage branch, through the review gate (a backlog item until that branch exists); never
   straight onto `main`, and never onto a branch already merged, where it would silently stay out of `main` → handoff with the commit hash (the handoff stays local and is not committed).
