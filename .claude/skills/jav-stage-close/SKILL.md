---
name: jav-stage-close
description: Closing a stage or a session in 58_JAV_AI (CLAUDE.md §2.4). Use it when a stage branch has been merged, a measurement has finished, the autopilot stops for the owner, or the session ends - the checklist, the numbered handoff from the template, and the decisions log and backlog.
---

# Closing a stage or a session

Sources: `CLAUDE.md` §2.4, §2.6, §2.7 and §8; `docs/guides/DOCUMENTATION.md` §5; `docs/guides/DEVELOPMENT.md` §5;
`docs/handoffs/TEMPLATE.md`. This skill names the steps; the rules live there.

## When a handoff is due

- At the end of a session, and when a stage closes: a merged stage branch, or a finished measurement.
- Under the autopilot: when a stage closes or the autopilot stops for the owner; otherwise the session goes on through
  compaction. Without the autopilot a session also ends when the context is roughly half full.
- Git carries the fine-grained history: no handoff per commit.

## 1. The checklist (DOCUMENTATION §5)

1. A capability changed → the README's "what it can do now" section.
2. A task finished → its status in `docs/BACKLOG.md`.
3. The owner decided → `docs/DECISIONS.md` (date, question, the answer chosen) and the handoff; persistent memory only
   on the owner's explicit request (`CLAUDE.md` §2.6).
4. A new technical term → `docs/GLOSSARY.md` first.
5. A measurement → a report under `docs/reports/`, with the location of the raw run.
6. The plan's progress section (CLAUDE.md §2.7): what was done, the implementation choices made, what comes next.
7. `python -m jav.cli preflight` is green → commit (codebase files only).

## 2. The handoff

- The next number, `docs/handoffs/NNN-YYYY-MM-DD-handoff.md` (the SessionStart hook names it), from `TEMPLATE.md`, in
  Hungarian. Earlier handoffs are never modified.
- It starts with a plain-language summary of 3–5 sentences under its Hungarian heading (§8, point 5) and holds:
  what was built (a table); the owner's decisions with dates (the same as in DECISIONS); measurements with
  evidence links; open questions; the next step; pitfalls; the commit hash; and the reuse decision ("existed /
  ported / new, because…", §3). Every section of the template is required, among them the mandatory reading list
  (with `docs/STATE.md`), the session start with `preflight`, and the proposed order of the next steps; the
  handoff review agent checks them.
- Never copy status numbers by hand: refer to `docs/STATE.md`.
- It stays local and is not committed; no codebase document links to it.
- The handoff review agent (PostToolUse) checks it: fix what it reports.
- **Pitfalls that come back** (after EveryInc/compound-engineering-plugin's ce-compound, MIT): before writing the
  pitfalls, search the earlier handoffs for each one. One that recurs gets its cheapest lasting form instead of
  another line: a guard, a test or a check as a backlog item with its id, or a rule line in `CLAUDE.md` §7 or
  `docs/guides/PITFALLS.md`. The handoff then names that id or rule only; a pitfall seen once stays one line.

## 3. Before the session ends

- `git status`: nothing uncommitted that belongs in git. Internal documents do not show up there, but they must be
  up to date; the daily backup copies them.
- A stop for the owner under the autopilot: `.claude/autopilot/needs_owner.md` (the question, the options and a
  recommendation, in Hungarian), a push notification, then the clarification tool; delete the marker once answered
  and record the decision in DECISIONS and the plan (§2.7).
