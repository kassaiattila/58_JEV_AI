---
name: jav-paid-measurement
description: A paid measurement, or any live call to OpenAI, JEV or Azure, in 58_JAV_AI (CLAUDE.md §1, §2.7, §4). Use it before and during one - the owner's sub-budget, a clean tree with the commit hash, the budget flags, the golden run and determinism, reading the result, and when to stop.
---

# Paid measurement

Sources: `CLAUDE.md` §1 (standing constraints: the budgets, the approved samples), §2.7 (the stops) and §4 (choose
tools by measurement; measure before and after; the JEV checklist); `docs/guides/DEVELOPMENT.md` §3 (measurements and
reproducibility); `docs/guides/COMMANDS.md` (the commands and their budget flags); `docs/guides/PITFALLS.md` (JEV);
`docs/JEV_PLAYBOOK.md` (how a JEV question is written). This skill names the steps; the
rules live there.

## Before any paid call

1. **A sub-budget.** Allocate one within the owner's OpenAI or JEV budget before each new measurement; what is left
   of it: `python -m jav.cli budget` (a paid budget above that does not open). Never merge old budgets or raise them
   implicitly. Under the autopilot a sub-budget within the owner's standing allowance (a cap per measurement and
   per day; the amounts are in the decisions log, 2026-12-05) goes ahead without asking: write it into the plan's
   progress section first. The caps count a measurement's OpenAI and JEV sub-budgets together; an Azure budget is not
   part of the allowance, so a measurement that needs one is a stop for the owner. The day's spend so far: each
   sub-budget written into a progress section that day counts whole until its report names the real spend (one
   that ended without a report counts whole), checked against `python -m jav.cli budget`'s spent figure, read before
   the day's first measurement and again when checking, in the folder whose store recorded the calls (a worktree's
   measurement records in its own store: read it there, or after `budget-import`); that command shows the overall
   budget, not a day's. The larger of the two counts, and a measurement still running counts on every day it spends.
   A larger one, or one that would cross the day's cap, is a stop for the owner (`CLAUDE.md` §2.7).
2. **Free first.** Measure from earlier answers where that is enough: `measure` (every golden set), the rule preview,
   the replay (DEVELOPMENT §3); the free estimate of a paid round, JEV and GPT, per golden set:
   `measure --estimate <sets> --store <copy>` (its suggested sub-budget is the upper cost plus the largest
   reservation, with the JEV upper cost twice where JEV judges what a GPT stand-in answered); of another JEV measurement, `jav/evals/jev_estimate.py`.
3. **A clean working tree**, with the commit hash recorded: a live, paid measurement never starts on a dirty tree.
4. **The keys** live in the main folder's `.env`; a worktree has none. Load the main folder's `.env` into the
   measuring process through a start-up description that names it as its `env` (`JAV_START`; SETUP §5.1); never
   copy it, never print a value, and never name it in a shell command (the role guard refuses that). For the legacy
   golden sets from a worktree, set `JAV_LEGACY_ROOT`.

## Running it

- Every command that can make paid calls needs `--jev-budget-usd` / `--budget-usd` (OpenAI), or the Azure budget, for
  a live call; without them only earlier answers count.
- `--engine jev|decisions|gpt` names the judging service; a measurement defaults to jev.
- Determinism is measurable only with `use_cache=False` and `no_cache_write()`; never mix two registry versions in
  one determinism measurement.
- The concrete model version counts, not the alias. A changed Choice criterion makes new cache keys, so every case
  becomes a live call: budget for it.
- Every AI call, failed ones too, goes into the ledger; a paid call with an uncertain outcome is settled with
  `calls-uncertain` and `calls-resolve`.

## Reading the result

- Model agreement is never accuracy, and JEV support is not independent evidence of correctness. Say so when a
  refinement was measured on its own training examples.
- Diagnosis order: `runs/*.jsonl` → a `--no-cache` run or `verifier-probe` → only then an instruction or description
  change, as a general rule, never as a fixture hack.

## Afterwards

- A report under `docs/reports/` with the raw run's location, the commit hash and the spend against the sub-budget;
  a measurement on a store copy is in the overall budget's account by itself (`budget-import` brings in a copy's
  calls made before the account existed). The account is the work store's: a paid command run in a worktree checks
  and records against the worktree's own store (the command names the store it read), so run it from the main
  folder, or afterwards run `budget-import <the worktree>` there before the worktree's store copies are deleted.
- A reusable GPT answer is kept in the answer folder by itself (`runs/cache/answers/`, which the backup carries), so a
  later free check on a fresh copy of the work store reuses it; a measurement made in a worktree keeps it in the
  worktree's folder: run `answers-save <the worktree's store copy>` from the main folder before deleting it. A finished
  measurement closes a stage (the `jav-stage-close` skill).
