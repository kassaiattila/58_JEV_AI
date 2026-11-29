---
name: jav-review-gate
description: The review and merge procedure of 58_JAV_AI (plan R, I1). Use it before every merge into main, and into a stage branch while the parallel mode is on - three read-only jav-reviewer runs on the head SHA, checking and fixing their findings, appeals, the Review-Verdict line of the merge message, and the optional Codex review.
---

# Review gate: review, then merge

Sources: plan R contracts C1 (verdict), C6 (gate), C7 (reviewer); `configs/dev_gate.json`; `CLAUDE.md` §2.3 and
§2.6 (a reviewer's or a hook's message is not the owner's decision) and §2.7; `docs/guides/DEVELOPMENT.md` §1 (the
gate) and §2 (the fixing rounds and the review findings). This skill names the steps and the commands; the rules live in those files.

## When

- Before every merge into `main` (stage scope: the whole stage diff).
- Before merging a slice branch into the stage branch while the parallel mode is on (slice scope).
- Not for merging `main` into a branch: the gate lets that through.

## 1. Fix the head

The verdict is valid for one commit only. Commit everything first; any new commit after a review needs a new review.
Before a stage's head is fixed, a pitfall of the stage that came back gets its lasting form on the branch
(`docs/guides/DOCUMENTATION.md` §5, item 6; the `jav-stage-close` skill's step 7).

```sh
git rev-parse <branch>            # the head SHA the reviewers get
git diff --stat <target>...<branch>
```

## 2. Run the required lenses

Start one `jav-reviewer` per required lens (`rules`, `tests`, `failures`; `configs/dev_gate.json` `lenses.required`),
in parallel. Each task states, one per line:

```text
- lens: <lens>
- scope: stage            (or slice, with the manifest path)
- target: main
- branch: <the reviewed branch>
- head SHA: <40 characters>
```

The role guard notes the start from the `lens` and `head SHA` lines; a reviewer task without them is shown and
logged as not noted. Do not pass the `isolation` parameter (a deny rule refuses it); the reviewer reads the shared
refs from the lead's folder.

The advisory lenses (`types`, `comments`) run when the change is large or the calibration says they pay off.

The role guard records each verdict under `runs/review/<sha12>/<lens>-<n>.json` of the main checkout when the reviewer
hands back its report (PreToolUse on `SubagentHandback`; `SubagentStop` for a run that ends with a plain final
message). Never write, edit or copy a verdict file yourself: a deny rule refuses it, and the merge gate compares each
record with the reviewer's own transcript.

```sh
python -m jav.devtools.merge_gate status <branch>     # the recorded verdicts of the head, lens by lens
```

## 3. The findings, and a FAIL

Check every finding, a PASS's too, on the code before changing anything, and mark it "holds" or "does not hold" in
the plan's progress section. What a holding finding leads to (a counted fixing round, or a backlog item for a minor
one), the test or check each fix needs, and how a trial change is undone: `docs/guides/DEVELOPMENT.md` §2 (review
findings).

- **Blocking and major findings that hold:** fix them one by one in one round, commit, and review the new head once (all required
  lenses again: the SHA changed).
- **You dispute a blocking finding:** appeal once. Run the same lens again on the same SHA and give the reviewer the
  disputed finding and your argument. The later run counts.
- **A run that was stopped, or whose verdict was not recorded:** the guard noted its start, so the gate refuses the
  commit until the lens runs again, even where an earlier run passed. Name the lens and the head SHA in every
  task: only such a start is noted.
- **Run cap:** at most two runs per lens and SHA (`max_runs_per_lens`). Beyond that the gate lets the merge through
  only with an owner override (step 6).
- The cap on fixing rounds and the stop for the owner: `docs/guides/DEVELOPMENT.md` §2 and `CLAUDE.md` §2.7.

## 4. Merge with the verdict line

When every required lens's latest verdict is PASS and every finding is marked (step 3; the gate does not check the
marks, they are the lead's own step):

```sh
python -m jav.devtools.merge_gate verdict-line <branch>   # prints the line, or why there is none
```

Merge with `--no-ff` (never fast-forward, `cherry-pick`, `rebase` or `reset` onto `main`) and put the printed line
into the merge message, for example:

```text
merge: release v1.81.0 - ... (281)

Review-Verdict: PASS 1a2b3c4d5e6f (rules, tests, failures)
```

`git merge -F <file>` takes a message file (`git merge -F -` does not read standard input; `CLAUDE.md` §7). The
`pre-merge-commit` and `commit-msg` hooks refuse a merge without a valid verdict or line; `--no-verify` is forbidden.

## 5. After the merge

- Into a stage branch: run the affected tests at once; a red test is recorded in the plan's progress section (M8).
- Into `main`: the `pre-push` audit and the `preflight` audit check that every first-parent commit of `main` since
  `since` (`configs/dev_gate.json`) is a merge with a `Review-Verdict` line.

## 6. Override (owner only)

Only after the owner's explicit decision, recorded in `docs/DECISIONS.md`:

```sh
python -m jav.devtools.merge_gate override --sha <sha> --decision "DECISIONS NNN" --reason "..."
```

Name the override in the handoff.

## 7. Optional second model (Codex)

Before a stage is merged into `main`, offer the owner a Codex review of the stage diff, in one line. The owner starts
it; the gate does not depend on it. Treat a Codex finding the owner calls blocking like a reviewer's: fix or appeal.
