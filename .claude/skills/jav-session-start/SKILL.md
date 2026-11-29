---
name: jav-session-start
description: The session start of 58_JAV_AI (CLAUDE.md §2.1). Use it at the start of every session, and after a compaction that lost the plan - the situation assessment, the summary for the owner in the §8 order, and the owner's agreement before anything is built.
---

# Session start: assess first, build afterwards

Sources: `CLAUDE.md` §2.1 (the start is an assessment), §2.2 (independent judgement), §2.6 (the owner decides), §2.7
(the autopilot) and §8 (how to write to the owner); `AGENTS.md` (the Codex entry point); `docs/guides/DEVELOPMENT.md`
§4 (how a session runs). This skill names the
steps; the rules live there.

## 1. Where am I

- The folder: the main checkout or a worktree (`git rev-parse --show-toplevel`, `git worktree list`). The live service
  runs from the main folder, which stays on the released `main`; development happens in a worktree on a stage branch
  (`CLAUDE.md` §7).
- The internal documents (handoffs, plans, `docs/STATE.md`, BACKLOG, DECISIONS) exist only in the main checkout. In a
  worktree, read and write them there; the SessionStart hook names the folder.

## 2. The checks

```sh
python -m jav.cli preflight          # --skip-pytest when a green full run of the same code exists in this session
git status
git log --oneline -10
```

Reuse the checks already done in this session when the code and the environment are unchanged (`AGENTS.md`).
A red line goes into the summary for the owner and is fixed before the next slice; a check still failing after
three attempts is a stop for the owner (§2.7).

## 3. What to read

1. The latest handoff, `docs/handoffs/NNN-*.md` (the SessionStart hook loads it; `TEMPLATE.md` is not a handoff).
2. `docs/STATE.md` (generated; never copy its numbers by hand).
3. `docs/BACKLOG.md`: the `doing` items and the first `todo` ones.
4. The end of `docs/DECISIONS.md` (earlier periods: `docs/archive/`).
5. The current plan (named in `docs/INDEX.md`, CLAUDE.md's intro; under the autopilot, the end of its progress
   section, CLAUDE.md §2.7).

An earlier plan or handoff is input, not an order: check it against the code and the measured facts, and say so when
you deviate from it (§2.2).

## 4. The summary for the owner

In Hungarian, 5–8 lines, in the §8 order: the goal in one everyday sentence; what is done and what the system can do
now; what the numbers mean, with a point of comparison; the open decisions with options and a recommendation; the
proposed order; then the technical-details block (§8, point 2e). Use the words of `docs/GLOSSARY.md` only.

## 5. Agreement

- **Without the autopilot:** ask the owner whether they agree, with the host's clarification tool, before building
  anything.
- **Under the autopilot** (`python scripts/hooks/handoff_guard.py autopilot status`): the approved plan is the
  agreement; summarise and continue with its next slice (§2.7). A new session id needs the switch again
  (`autopilot on --plan <plan> --session <id>`).
- Unsettled policy, budget, scope or order questions go to the owner in one bundle at the start of a stage (§2.6,
  §2.7); do not ask again what the session has already authorised.
