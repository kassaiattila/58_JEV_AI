---
name: jav-release
description: A release of 58_JAV_AI (CLAUDE.md §2.3 and §2.7, DEVELOPMENT §1). Use it when a merged state is to become a vX.Y.Z version - the checks, the version bump, the merge and the tag, the backup and the restart, and what may be pushed.
---

# Release

Sources: `CLAUDE.md` §2.3 (git: what may be merged, tagged and pushed) and §2.7 (what the autopilot may release
without asking); `docs/guides/DEVELOPMENT.md` §1 (branches and tags, release version, remote) and §3 (before/after);
the `jav-review-gate` skill (the reviews and the merge into `main`). This skill names the steps; the rules live there.

## Before

- Under the autopilot a release **without** a visible change may go ahead. A release **with** one, a paid call beyond
  the owner's standing allowance (`CLAUDE.md` §2.7), or anything that contradicts `docs/DECISIONS.md` is a stop for
  the owner.
- A clean working tree on the stage branch; the full `preflight` green (its test part may be a green
  `python -m jav.cli test-worktree` run of the same code); the before/after comparison where the stage changed the
  processing (DEVELOPMENT §3).
- A live end-to-end check on a clean working tree (DEVELOPMENT §1): the golden sets the release's changes affect, and
  every golden set at least at every third release and at the first release after one that measured only some (the
  release notes say which it was). A set the free round names as not checked at all
  is not "the same as before": the release notes name it, and measuring it needs a sub-budget. Neither is a set it
  names under "Found no case": the release notes name it too, and its cases have to be found first (for a legacy
  golden set, `JAV_LEGACY_ROOT`). A paid call it needs follows the `jav-paid-measurement` skill: within the owner's
  standing allowance it goes ahead under the autopilot, beyond it it is a stop for the owner.
- A release that changes a rule file's main version first runs
  `python -m jav.cli cases-kept --store <a copy of the live store>` with the code to release: it lists the open
  cases that keep the older main version.

## 1. The release commit (on the stage branch)

- Bump the single version source, `pyproject.toml` `version`, and with it `ui/package.json`, `ui/package-lock.json`
  and the README's current-stable-version line (`tests/test_version_071.py` checks them).
- A short public entry in `CHANGELOG.md`; the release notes are an internal report under `docs/reports/`.
- `preflight --skip-pytest` and the affected tests, then commit.

## 2. Review and merge

- The merge gate through the `jav-review-gate` skill: every required lens PASS on the head, then, in the main
  checkout, `git merge --no-ff -F <message file> <branch>` with the `Review-Verdict` line.
- Tag only after the merge commit exists: `git tag -a vX.Y.Z -m "..."` on that commit.

## 3. Back up and restart

- `python -m jav.cli backup --with-docs` before the restart. If the backup fails (exit 1, or 2: the copy failed), do
  not restart; exit 3 means it is done but a further folder was left out (`backup --check` says which).
- Build the UI in the main checkout: `cd ui; npm run build`. Restarting does not build it, so without this step the
  old build goes on being served (as happened for four releases in 2026-11/12).
- `.\scripts\dev.ps1 stop`, then `start`: the service and the worker freeze their code and configs at start-up, so
  new code takes effect only after a restart. Check `/api/health`: the version, the commit, `config_drift`, and
  `ui_build_stale` (empty when the build is as new as its sources; `start` prints it as a warning).
  If it shows another version or commit, a drift, or a `ui_build_stale` (or the UI build failed), do not push: find the cause and restart again; still wrong
  after three attempts, stop for the owner (`CLAUDE.md` §2.7).

## 4. Push (only what §2.3 allows)

- `git push origin main` and `git push origin vX.Y.Z`, each by name. Never `--all`, `--tags` or `--mirror`; never a
  local archive branch, an older stage branch or an old tag.
- The `pre-push` hook checks the refs (the data guard, and the merge gate's audit of `main`). A refusal is fixed,
  never bypassed: `--no-verify` is forbidden.

## After

- The handoff (the `jav-stage-close` skill) names the version, the merge commit and the tag.
