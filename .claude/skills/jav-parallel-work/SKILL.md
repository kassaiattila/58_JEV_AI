---
name: jav-parallel-work
description: The controlled parallel implementation of 58_JAV_AI (plan R, P; a pilot). Use it when a stage is to be built by at most two jav-implementer helpers at once - the slice manifests and the plan check, switching the mode on, issuing and starting a slice, the report, the slice review and merge into the stage branch, the cleanup, and switching it off.
---

# Parallel work: slices, implementers, merges

Sources: plan R contracts C2 (manifest), C3 (report), C4 (implementer), C5 (guard), C6 (gate), C9 (state);
`configs/dev_gate.json` (`implementer`, `parallel`); `docs/guides/DEVELOPMENT.md` §4.2; `CLAUDE.md` §2.7. This skill
names the steps and the commands; the rules live there, and the role guard enforces them.

## When

- Only in Claude Code, only for a stage the owner approved for the parallel mode, and only for Python slices.
- Never in the bypassPermissions mode, and never while the session's environment holds an API key (the owner's
  condition, DECISIONS 281: the guard refuses both).

`G` below is `.venv/Scripts/python.exe scripts/hooks/agent_guard.py`, run in the lead's checkout.

## 1. Slices

One manifest per slice in the main checkout: `runs/parallel/<stage branch>/slices/<id>.json`, schema `jav.slice/2`
(`stage_branch`, `slice` = the file name, `title`, `touches`, `tests`, `depends_on`, `status: "planned"`).

- `touches`: Python files only, as narrow as the work allows; never `ui/`, `docs/`, `.claude/`, the hooks, the merge
  gate, the data guard or `CHANGELOG.md`. Documents, the changelog and the glossary stay with the lead.
- `tests`: the slice's own test files, named exactly, inside `touches`. They must not need the OCR language data: an
  implementer's worktree has no `tools/tessdata`.
- Two slices that may run at once touch disjoint files; a hot spot (a config registry, `jav/cli/__init__.py`) goes to
  one slice, or the other depends on it.

```sh
G plan-check <stage branch>
```

## 2. Switch the mode on

The lead's checkout is on the stage branch, with nothing uncommitted (the implementers branch from its head).

```sh
G doctor --canary        # start the jav-reviewer canary it prints, then:
G doctor --check         # green, recorded for doctor_valid_hours
G on --stage-branch <stage branch> --max 2
```

## 3. Issue and start a slice

```sh
G issue <id>             # prints the task lines
```

Start one `jav-implementer` through the Agent tool with `run_in_background: true` and no `isolation` parameter (its
definition gives it a worktree; a deny rule refuses the parameter). The task holds, each on a line of its own:

```text
- slice: <id>
- claim (your first command): <the claim line `issue` printed>
```

and then what the slice is to do, in plain words. Start a second slice the same way; the guard refuses a third, a
slice that is not issued, and a start without a fresh doctor.

While they run, do other work that does not touch their files, and stay on the stage branch: a later start branches
from your head. Their completion wakes the session; never poll.

## 4. The report

The guard checks the implementer's report against its worktree (the real head, nothing uncommitted, nothing outside
`touches`, no key file, the canary refused) and refuses it with a numbered list until it matches. Then:

```sh
G status                 # each slice: status, branch, canary
```

The report is saved under `runs/parallel/<stage branch>/reports/<id>.md` (an earlier run's report of a slice
issued again is kept as `<id>-earlier-<time>.md`). A slice that comes back `returned` names
its reason in its manifest: change the manifest, or do the work yourself, then `G issue <id>` again. A slice left
`running` because the guard could not check its implementer's end (`report-not-checked`, `stop-not-checked`): look at
its report and worktree, then `G issue <id>`; it names the earlier worktree and branch, which you remove by hand.
A running slice whose implementer you have seen end with no line in the guard log: `G issue <id> --abandon`.

## 5. Review and merge into the stage branch

Follow the `jav-review-gate` skill with scope `slice`: the three lenses on the slice branch's head, target the stage
branch, and the manifest's path in each task. Then, in the lead's checkout, on the stage branch:

```sh
git merge --no-ff -F <message file> <slice branch>   # with the Review-Verdict line
```

The gate also refuses a slice whose changes leave its `touches`. Run the affected tests at once; a red one goes into
the plan's progress section (M8). Then write what the report's "Notes for the lead" asks (documents, changelog,
glossary) in a commit of your own.

```sh
G cleanup <id>           # removes the merged slice's worktree and branch; an unmerged one stays
```

## 6. Close

```sh
G off                    # always goes through; names a slice still running
```

Then the stage closes as any other: the full test run, the stage review and the merge into `main` (`jav-review-gate`
with scope `stage`), and `jav-stage-close`.

## Stops for the owner

- The guard refuses a legitimate implementer's work, or a doctor stays red: stop (CLAUDE.md §2.7).
- A slice fails its review twice: do it yourself or stop; never a third fixing round.
- What the guard does not cover: a program written to get around a command list, which could read the main
  checkout's key file (DEVELOPMENT §4.2). The limits: an environment without keys, the command list, the deny rules,
  the git-level merge gate, and your review of every slice before it merges.
