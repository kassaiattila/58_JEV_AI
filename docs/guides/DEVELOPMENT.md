# Development workflow: git, checks, handoff

**In force:** since 2026-09-27; English commit messages since 2026-09-30.

## Plain-language summary

Git records every change, so a bad change can be undone in one step. The main branch always works, every development stage is built on its own branch, and every measurement names the code state (commit) it ran on. A check before every commit and push keeps personal data, keys and internal working documents out of git. Everything that reaches GitHub, including commit messages, is written in English.

## 1. Branches and tags

- **`main`** is always green: `python -m jav.cli preflight` passes on it.
- Development happens **on a separate branch per stage**, named in English after its topic, usually with the session number: `<topic>-NNN`. A small fix may use a `fix-<topic>` branch.
- A branch is merged into `main` once the full `preflight` is green; the handoff is written at the end of the session (§5). Merges use `--no-ff`, so that a stage stays visible as one unit.
- **Merge gate** (`jav/devtools/merge_gate.py`, standard library only; rules in `configs/dev_gate.json`, read from the merging branch's last commit, never from the working tree, so a merged branch cannot loosen the gate's rules; only where that commit has no such file, or there is no commit yet, the gate's own checkout's, and any other git failure stops the check; a rule file without a required lens or run cap is refused). The gate guards against mistakes and shortcuts, not against a branch written to get around it: during a merge git runs the hooks, and the hooks run the gate's module, from the working tree, which already holds the merged branch's files, so a change to `scripts/githooks/` or `jav/devtools/merge_gate.py` is itself a reviewed change, and the audit of `main` stays the backstop. A merge into `main` needs, on the merged branch's latest commit, a PASS verdict from each required review lens (rules, tests, failures; `types` and `comments` are advisory), within two runs per lens and commit, or an override decided by the owner. The verdicts come from the read-only `jav-reviewer` helper agent and are recorded by the role guard (§4) under the main checkout's `runs/review/<sha12>/`, never written by hand; the steps are in `.claude/skills/jav-review-gate/SKILL.md`. One hook alone can be bypassed, so the gate has layers, installed by `hooks-install`:
  - `merge.ff false`: no fast-forward merge, during which no hook runs;
  - `pre-merge-commit`: the merge without conflicts (git writes `MERGE_HEAD` only after this hook, so the gate reads the merged names from `GIT_REFLOG_ACTION`); `pre-commit` while `MERGE_HEAD` exists: the merge with conflicts, where git skips `pre-merge-commit`;
  - `commit-msg`: for every merge, the whole check again, plus the line `Review-Verdict: PASS <sha12> (rules, tests, failures)` of the merged commit in the message (`python -m jav.devtools.merge_gate verdict-line <branch>` prints it; after an override, `Review-Verdict: OVERRIDE <sha12> (DECISIONS NNN)`);
  - the audit, in `pre-push` (a push of `main`, with the rules of the pushed commit; an audit that is off, without `since`, is named) and in `preflight`: every first-parent commit of `main` since `since` in `configs/dev_gate.json` must be a two-parent merge with that line for its merged commit, and where the verdict files exist they are checked too. A cherry-pick, a rebase, a reset or a direct commit on `main` shows up. On a machine without the verdict files (a fresh clone) only the lines are checked, and the audit says so.

  At merge time each verdict record is also compared with its reviewer's own transcript (the same agent, a `jav-reviewer`, the recorded report), and a lens whose latest start has no later record is refused: the role guard notes each reviewer start whose task names the lens and the head SHA (`<lens>.started.jsonl` beside the records), so a run that was stopped, or whose record failed, never leaves an earlier PASS standing; a reviewer task without those lines (the `jav-review-gate` skill's task format) is shown and logged as not noted. Nothing is read in silence as its absence: a damaged override file (also one that is not UTF-8), an unreadable slice manifest, start file or start line stops the check and names the file, and `status` lists such a problem. A merge of `main` into a branch is not guarded; an octopus merge is refused. While the parallel mode is on, a merge into its stage branch is guarded too, and the merged branch must stay within its slice manifest's `touches`. Commands: `python -m jav.devtools.merge_gate status <branch> | verdict-line <branch> | audit | override --sha <sha> --decision "DECISIONS NNN" --reason "..."`; an override only after the owner's explicit decision, named in the handoff.
- **Tags:** release tags (`vX.Y.Z`, below). A finished measurement may get a `meres-<id>` tag if it has to be reproduced later.
- **Release version:** a state the owner marks as stable gets an annotated `vX.Y.Z` tag on the merge commit in `main`. Its release notes are kept as an internal working document; the [changelog](../../CHANGELOG.md) gets a short public entry. Before that, a full `preflight` and a live end-to-end check on a clean working tree are mandatory; a release that changes a rule file's main version first runs `python -m jav.cli cases-kept --store <a copy of the live store>` with the code to release, which lists the open cases that keep the older main version (such a case's steps that read the file would stop with why). Patch release (`vX.Y.Z+1`): bug fixes; a `feat` commit may only be included if it is a small change that completes a fix. New capability: `vX.Y+1.0`.
  - **Single version source:** the `version` field of `pyproject.toml` (`jav/core/version.py`). The release commit bumps `ui/package.json`, `ui/package-lock.json` and the README's current-stable-version line together with it; `tests/test_version_071.py` checks that they match. Between releases the version stays at the last release, and the commit identifies the development state.
  - The running service shows its version and the commit it was started from in the `/api/health` response and on the Settings › Operations page (with a warning if there were uncommitted changes). New code only takes effect after the service is restarted. The service and the worker load all their code and all their configs when they start, so editing files in the working tree does not change a running process; restart them to run the new code. **The live service runs from the main folder, which stays on the released `main`; development and stage branches live in a separate git worktree** (`<project>_worktrees/dev`, with `tools/tessdata` and `ui/node_modules` linked as `test-worktree` links them). On 2026-10-25 the main folder stood on a stage branch while the released service ran from it: it read the branch's process packs, which the released code refused (Settings › Processes showed the error); `/api/health` now names such a drift (`config_drift`). A browser tab loaded before the restart (or before a new UI build) shows a banner asking for a reload (it compares the commit and `ui_build` from `/api/health` with those at page load). **Restarting does not build the UI:** a release builds it in the main folder after the backup and before the restart (`cd ui; npm run build`; the `jav-release` skill). In 2026-11/12 the main folder's build stayed at 2026-11-03 for four releases, so their screen changes were never served; now `/api/health` names a build older than the UI's sources (`ui_build_stale`, against the sources the service started with), `dev.ps1 start` prints it as a warning and the start-up check shows it as a notice (`UI build`).
- **Remote:** `origin` is the project's GitHub repository.
  - The GitHub history starts at the repository's root commit: `git rev-list --max-parents=0 main`.
  - Only `main`, stage branches and tags built on that root are pushed, each by name: `git push origin <branch>` or `git push origin <tag>`. `--all`, `--tags` and `--mirror` are forbidden.
  - **Local protection:** the versioned `scripts/githooks/pre-push` hook rejects the push of any branch or tag whose history contains a commit listed under `forbidden_history` in `configs/data_guard.json` (an entry this clone cannot resolve is named, not skipped). Since 2026-10-31 it also checks the refs a push carries (`push` in the same file): `main`, the release tags (`v*`) and one stage branch may go; another tag, an archive branch, a ref that is no branch or tag, more than one stage branch, and the deletion of `main` or a tag are refused; every branch and tag it carries must be built on the repository's current root commit (`push.root`). The hook does not see the command line, so `--all`, `--tags` and `--mirror` are refused by the refs they bring. It also checks the content of the commits being pushed (see the data guard below). After `hooks-install`, hooks in `.git/hooks` no longer run.
- **Data guard:** versioned git hooks under `scripts/githooks/`, enabled once per clone with `python -m jav.cli hooks-install` (`core.hooksPath`, and `merge.ff false` for the merge gate). The start-up check reports an error if they are not enabled. The hooks run with the project's Python (`scripts/githooks/hook-python.sh`): the checkout's `.venv`, else the main checkout's (a linked worktree has none of its own; found through git's common directory), and only then the PATH's `python`.
  - **Before a commit** (`pre-commit`) and **before a push** (`pre-push`, for commits not yet pushed) it checks the new lines going into git; for a renamed or copied file, its whole content under the new path. It stops on a real-looking tax number, IBAN or bank account number: their check digits are valid, so they might be real. A value with invalid check digits cannot be real and passes. It also stops on email addresses that are not made up, Hungarian phone numbers, foreign tax numbers, known key formats (also a literal value assigned to one of the project's key variables) and any secret value from the `.env` of the checkout, of the main checkout (a linked worktree has none of its own) or of the installation; when it finds no `.env` at all, it says so. It also stops on a forbidden phrase (stored only as a fingerprint), even written without spaces. By path, it rejects internal working documents, `.env`, local data folders, document, image and store files, and every binary file.
  - **Exceptions** live in `configs/data_guard.json` (with a version bump): `allow` = made-up or public company values in plain text; `known` = tolerated old values, stored only as sha256 and passing only in the listed files (anywhere else it stops; see the [security notes](../SECURITY.md), section 8); `deny` = sha256 and length of the forbidden phrases. Output is always masked.
  - To scan the whole tracked tree: `python -m jav.cli data-guard [--all]`; the test suite and the start-up check run it too. Bypassing the hook (`--no-verify`) is forbidden; if a hit is a made-up value, it goes onto the exception list.
- **Internal working documents:** git does not track handoffs, plans, reports, the backlog, the decisions log, the roadmap or the local generated pages. The exclusion list is in `.gitignore`; its single source is `jav/core/doc_scope.py`. These files never go into a commit or to GitHub; the daily backup copies them. `git add` must only add codebase files; `git add -f` on an internal path is forbidden.
  - **Pitfall:** switching to (or merging) a commit or branch that still tracks internal files overwrites the local internal files, and switching back deletes them. To look at such a state, use `git show <commit>:<path>` or a separate worktree: `git worktree add <folder> <commit>`. Back up first: `python -m jav.cli backup --with-docs`. A worktree has no `.venv` or `tools/tessdata` of its own: run its tests with the main checkout's interpreter (the isolated reader takes that interpreter's packages) and set `JAV_TESSDATA_DIR` to the main checkout's `tools/tessdata`.

## 2. Commits and reviews

```text
<type>(<area>): <short English summary>

<why and what, 1–5 lines; reference to the plan / backlog item>

Co-Authored-By: ...
```

Types: `feat` (new capability), `fix` (bug), `refactor` (no behaviour change), `test`, `docs`, `chore` (tooling, settings), `exp` (experiment, measurement). The area is the module or the stage, for example `runtime`, `mail`, `ui`, `recipes`. The session number goes at the end of the summary line, as three digits in brackets: `(NNN)`.

- **Language:** commit and tag messages are in English (since 2026-09-30). Earlier commits with Hungarian messages are not rewritten.
- One commit is one logical change. Its tests and codebase documentation go into the same commit; internal working documents are updated locally, without a commit.
- Before a commit: `python -m jav.cli preflight --skip-pytest` and the affected tests (`pytest tests/test_<x>.py`). Before a merge: the full `preflight` and the merge gate's reviews (§1): a review that fails sends the change back for a fix and a new review of the new commit, at most twice per slice or stage; a review that still fails after the second fixing round, or a disputed blocking finding the appeal keeps, goes to the owner. The slowest tests (over about 5 s each: separate processes, long inputs) carry the `slow` marker, so a quick loop over many files can leave them out with `pytest tests/ -m "not slow"`; the full check always runs every test. The full check keeps the raw pytest output and a JUnit file of each run under `runs/preflight/<timestamp>/` (the latest 20); on a failure its summary names the folder, so an intermittent failure can still be looked up. The full check runs the Python tests in several processes (pytest-xdist: every core but two, at most six; one process when xdist is missing) and the UI checks at the same time, and lists the 25 slowest tests in the raw output; on an eight-core machine the Python tests take about 5 minutes instead of 30. A loop over many files can do the same: `pytest tests/ -n 6`. `python -m jav.cli test-worktree` runs the full Python and UI suites in a separate git worktree next to the project (`<project>_worktrees/test-run`), with the checked-out commit plus every changed and new file copied in, the OCR language data and the UI's packages linked and the internal documents copied, so the main folder stays free for work while it runs (run it in the background); its logs are under `runs/test-worktree/<timestamp>/`, and a green run of the same code may stand for the test part of the full check before a merge. On a machine short of memory a whole run can be stopped by the machine, so the command first says the free memory and the running Python and Node processes, and advises parts when the free memory is under what a whole run takes (about 11 GB). The suite then runs in parts, one after another and in the foreground: `--part K/N` runs the K-th of N parts of the Python test files (dealt out in turn, in at most three processes), `--ui-part K/N` the K-th of N parts of the UI tests (part 1 also runs the type check, ESLint and the translations), and both may go in one command. Each run keeps a record of the code state it tested (the commit and the content of the changed, new and deleted files; a run whose work changed while it was copied keeps none), and its last line says which parts of that state are green so far; a complete set of green parts of the same state stands for one whole run. The newest evidence wins: a red whole run withdraws the splits recorded before it, and a red part an earlier green whole run and the other splits. A record that cannot be read is named in the last line and keeps it from saying the whole suite is green. Every run of the state being tested is kept; of the others the newest 20. The tests' temporary stores do not wait for the disk after a write (`store.SYNCHRONOUS`, set in `tests/conftest.py`); the application keeps SQLite's own setting.
- **Before the head is fixed:** every switch of a new or changed public operation (a cache, a mode, a limit, an
  error path, an empty input) has a test that fails when that switch is broken. One deliberate breakage per switch,
  undone from a copy (below), proves it before the reviews start; such gaps once made two fixing rounds of a stage fail.
  The breakages are kept with the stage, in a kit (`tests/breakages/<stage>-<name>.json`: each breakage's file, the
  exact text it replaces, its replacement and the tests that must fail), and run with
  `python -m jav.devtools.breakages run <kit> ...`: it refuses a stale line (no longer in its file exactly once) and a
  file with uncommitted changes, runs each breakage's tests unbroken first, as they will run under it, and stops unless
  they pass, then applies each breakage alone and puts the file back from its copy. Only failing tests catch a
  breakage; tests that cannot run under it are an error of the breakage. Tests under `ui/` run with the UI's own
  vitest (its JSON report read the same way: failing tests catch, a file that cannot load or no test at all is an
  error); a breakage names UI tests or Python tests, never both. Before each breakage the tool writes a note with the
  file's original (`runs/breakages/in-progress.json`) and removes it once the file is back, so a run the machine stops
  midway leaves the note: the next `run` or `check`, or `python -m jav.devtools.breakages restore`, puts the file back
  from it, but only when the file still holds exactly what the breakage made of it (otherwise it refuses and says
  where the original is). One breakage run at a time in a folder; each breakage's tests run within 15 minutes, and a
  run past it is stopped and counted as an error of the breakage. After a fixing round every kit of the stage runs
  again; a stale line is brought up to date with the code, never dropped.
- **Review findings** (after obra/superpowers' receiving-code-review, MIT):
  - Every finding, a passing review's too, is first checked on the code and marked "holds" or "does not hold", with
    its evidence, in the plan's progress section.
  - A blocking finding that holds makes the review fail (above). A major one that holds is fixed in a fixing round,
    which counts towards the two. A minor one goes to a follow-up backlog item and starts no round, unless a round
    runs anyway. A major or minor finding that still holds after the second round goes to the backlog; a review that
    still fails then goes to the owner (above, and `CLAUDE.md` §2.7).
  - Within a round the findings are fixed one by one, and the new head is reviewed once.
  - A fix that changes behaviour comes with a test that fails without it. Any other fix (text, a comment, a type, a
    rename) gets the checks that cover it: for text the language guard, the link and public-text tests and the
    skills test; for code Ruff and the affected tests. A fixing round adds no new path without its test.
  - A trial change is undone from a copy, never with `git checkout --`, `git restore` or `git reset --hard`: they
    also discard every other uncommitted change in the paths they name (`git reset --hard`: in the whole tree).
- **The real store and a development branch:** the start-up check, the state snapshot (`admin`) and the generated call-site pages (`docs`) only read the store (`store.read_only`), and the backup copies it without opening it through the code, so neither runs a branch's schema change or data migration on the real store, and neither creates a missing store. Every other command opens the store with the checked-out code and runs its migrations. On a branch that migrates data, stop the service and the worker and back up before running such a command, or work on a copy of the store, as the before/after comparison does (§3).
- **Never in git:** `.env`, `runs/`, `store/`, `inbox/`, `data/`, OCR language data, real documents, emails or bank exports (the data guard blocks `.csv`, `.xml`, `.txt`, `.sta`, `.940` and `.camt`; a synthetic statement for a test is built at run time). New tests need **synthetic or anonymised** data. A test that needs check-digit patterns (tax number, IBAN) computes them at run time, or the made-up value goes onto the `allow` list in `configs/data_guard.json`; the data guard (§1) checks this before the commit.
- Any further remote repository is added only after an explicit decision by the owner.

## 3. Measurements and reproducibility

- The raw run and receipt of every new measurement record the **commit hash** and whether the working tree was clean. Live, paid measurements never start on a dirty working tree.
- **Every golden set with one command** (free): `python -m jav.cli measure --store <copy of the store>` measures each golden set from earlier answers, the way its own command does (`measure --list` names them; a selector picks some, for example `datapoints:invoice_hu` or `reconcile`). The receipt `runs/<stamp>_measure.jsonl` records the commit, whether the working tree was clean and one line per set; the round names, on screen and in the receipt (`unchecked`), the sets it could not check: none of whose cases has a result, or only some (a free round answers only from earlier answers, so comparing such a set with an earlier round says nothing until a paid round with a sub-budget measures it); the sets' own reports are in `runs/<stamp>_measure.log`. A paid round names exactly one set, with its sub-budget; a whole key names its own set alone (`datapoints:invoice_hu:S` is the legacy S path without the synthetic cases). Without `--store` the measured results go into the work store, as with the sets' own commands. `--jev-again` asks JEV again without its cache but reuses GPT's earlier answers, so a G path set's JEV check, and its determinism, can be measured with a JEV budget alone (a worktree names the main folder's keys through a start-up description with `env`, SETUP 5.1).
- Experimental code must never be imported by the runtime. An experiment gets its own ID, recipe and receipt.
- **Before/after comparison of a refactoring step** (free; `jav/evals/before_after.py`). A step meant to change nothing visible is checked on a backed-up copy of the store:
  1. Back up the store once: `python -m jav.cli backup --with-docs --copy-to <scratch folder>`. Every snapshot then reads a fresh copy of that backup, with its native readings and source copies, so the store in use is never touched.
  2. Take the "before" snapshot with the code before the step, from a separate worktree of that commit (DEVELOPMENT §1 pitfall), so no edit made meanwhile is loaded: `python -m jav.cli before-after-snapshot <backup folder> --work <folder> --out before.jsonl`. The work folder is a new or empty one, or an earlier copy of the tool (its marker file `.before-after-copy`), which it replaces; any other folder is refused. A snapshot never runs beside a full test run (they share one lock on the machine: side by side they slowed each other into test failures).
  3. Take the "after" snapshot the same way with the new code, then compare: `python -m jav.cli before-after-diff before.jsonl after.jsonl` (exit code 1 if a view differs).
  - The snapshot reads the local service's own read views in process: packages, items, runs, reviews and next steps, each run's item results (`--no-items` leaves them out), journal and downloads, every dataset behind a table, the reconciliation views, parties, workflows, the activity log of each person and day, and the mailbox page, the process packs' cases and handovers with each case's page, the partner register and each process's own settings. It makes no AI call and opens no network connection.
  - A difference is allowed only where the step announced one, and the handoff names it.
  - A snapshot holds personal data. The tool refuses to write it inside the repository, except under the ignored `store/`.
  - Two snapshots of the same copy taken with the same code are identical: that is the tool's own check.
  - A snapshot taken in a worktree reads email attachments only from the message's own folder and under that worktree's own mail bridge folder (`jav/core/config.py` `BRIDGE_DATA_ROOT`, `inbox/.bridge/data/`, the attachment rule of `jav/domains/email/emails.py`), which a worktree lacks. An email package's `attachments_missing` is therefore 0 there and the true count in the main folder. Compare such views between snapshots taken in the same kind of folder.
- **Replay from earlier answers** (free; `jav/evals/before_after_replay.py`). A step that touches the processing itself (the flows, the worker, the checks) is also checked by processing again:
  1. Before the step's first edit: `python -m jav.cli before-after-replay <backup folder> --work <folder> --out before.jsonl`.
  2. After the step, the same command with `--out after.jsonl`, the same backup, the same work folder and on the same day (a few checks compare dates with today). Then `python -m jav.cli before-after-diff before.jsonl after.jsonl`.
  - About 150 units are replayed (an email together with its attachments counts as one). They are chosen so that every stratum appears at least once: flow, item kind, package kind, trial or live run, engine, the path of the data points, native facts, end state, email tasks and cross-document to-dos. Each item goes through the worker's own processing in a replayed copy of its run, one after the other in the original order.
  - Only earlier answers count: the answer cache folder (`--jev-cache`, default `runs/cache`: JEV's answers in it, the OpenAI Decisions' in its `decisions` folder) and the call log's earlier GPT answers and Azure texts. The keys are placeholders, every HTTP request goes to a closed local port (checked before the replay starts: a probe request must be refused there, and any other failure, a timeout or a reset say, also stops the replay), the exchange rate service is not asked, and the replayed runs have no budget. A question without an earlier answer therefore becomes a to-do, counted as "answers missing", never a call. The OCR cache and the operational log are copies in the work folder.
  - The gate: the call log and the ledger of the replayed runs may hold earlier answers only. Otherwise the command exits with code 3 and lists the calls.
  - The record holds each item's end state, its stored rows (data points, documents, to-dos in order, email result, native facts, ledger, call log) and its view, and each replayed run's views and tables, without times and process names.
  - Run both replays from the main folder, or from worktrees linked like it (`runs`, `store` and `inbox` as junctions to the main folder's, beside `tools/tessdata`): the replay reads the code root's untracked answer and OCR caches, OCR language pack and mailbox folders. A replay stops before it starts when an answer cache holds no answer although the backup's ledger records answered questions of its service (a worktree without the `runs` link reads an empty Decisions cache, and every question of that service then becomes a to-do: a false difference). The record's meta names each cache read, how many files it held and the concrete model of each alias (`answer_caches` by service, `ocr_cache`), and `before-after-diff` warns first when the two replays read different caches. Do not edit Python code while a replay runs, because the processing imports modules late.
  - Two replays of the same backup with the same code are identical: that is the tool's own check.
- **Rule preview** (free; `jav/evals/rules_preview.py`). Before a rule file changes (a threshold in `policy.json`, a route in `email.json`, a family in `finance.json`), try the proposed version on the decisions the trace holds: `python -m jav.cli rules-preview <file under configs/> --candidate <proposed file>` (or `--ref <git reference>`), on the active store or a copy (`--store`).
  - For every decision point that reads the file: how many decisions the trace holds, how many would change, a few of them (each part of the outcome now and with the candidate), and the to-dos that would open or close, by kind. A decision whose stored outcome differs from today's rule was made with other rules or code; it is counted and compared from today's outcome.
  - Each rule runs in a process of its own, once with the rule files in use now and once with a copy of `configs/` holding the candidate; nothing is written and no AI is asked. The candidate must be a rule file some decision point reads; a broken one is refused with its error.
  - The effect on whole items (the steps after a changed decision): `--replay <backup folder> --work <folder> --out-dir <folder>` replays a sample twice, with the rules in use now and with the candidate, under the replay's rules above, and lists the views that differ (exit code 3 if a replay made a live call).

- **Stage metrics** (free, read-only; `jav/devtools/stage_metrics.py`). `python -m jav.cli stage-metrics [--stages 274,277] [--slices 274=7] [--out runs/<name>.json]` reads `main`'s first-parent merges: a stage is the number in the parentheses that end a merge subject. Per stage it gives the wall-clock and the active hours (the gaps between commits shorter than 45 minutes), the commits per slice, the merges whose parents conflict (`git merge-tree`), and the `fix` commits of the next two stages on the stage's code, configuration and test files. These are estimates from git alone: work that left no commit does not show, so compare stages measured the same way and name the slice counts used.

## 4. How a session runs

1. **Start:** `python -m jav.cli preflight`, the latest handoff, `git status` and `git log --oneline -10`. Then a short summary and agreement with the owner (CLAUDE.md §2).
2. **Work:** on the stage branch, in small commits, test-first wherever code changes.
3. **Close:** the documentation checklist ([DOCUMENTATION.md](DOCUMENTATION.md) §5), green preflight, commit, then a handoff with the commit hash. The handoff is an internal working document: it stays local and is not committed.

- **The development worktree's environment.** `<project>_worktrees/dev` links the main checkout's `.venv` as well
  (`mklink /J .venv <main>\.venv`, beside `tools/tessdata` and `ui/node_modules`), so the git hooks, the type checker
  (`[tool.pyright]` in `pyproject.toml`, read by Claude Code's `pyright-lsp` plugin) and the commands find the project's
  packages. Like the other links, remove it with `rmdir` before the worktree is removed.
- **The role guard and the reviewer.** The Claude Code hooks run through `scripts/hooks/run_hook.sh` with the
  project's Python. `scripts/hooks/agent_guard.py` refuses a write by a helper agent inside the repository or its
  worktrees, lets the read-only reviewer (`.claude/agents/jav-reviewer.md`) run only the read-only commands of
  `configs/dev_gate.json`, logs each refusal to `runs/parallel/guard.log` of the main checkout, notes each reviewer
  start for the merge gate, and records a reviewer's verdict when the reviewer hands back its report, under
  `runs/review/<sha12>/`. When the guard itself fails, a helper's call is refused, and so is the lead's start of a
  jav-implementer (no implementer starts unchecked); the lead's other agent starts and a reviewer's or an
  implementer's hand-back go on, but with exit 1, so the reason is shown, and a log line; another helper's hand-back is
  not checked at all, so a helper that has finished is never trapped. The launcher
  (`scripts/hooks/run_hook.sh`) refuses a helper's call and the lead's start of a jav-implementer, and lets the lead's other calls and any
  helper's hand-back go on with exit 1, when the guard did not decide: the
  project's interpreter is missing or cannot start, the guard failed before it could decide, or its script is
  missing or cannot be read; an input already read leaves nothing to tell a helper from the lead, so it is refused. It also refuses a shell
  command, the lead's or a helper's, that names the key file in any case (`.env` or `.env.<name>`; `.env.example`
  holds no key), and a helper's search that could reach it without naming it: a recursive `grep`, `rg` with hidden or
  ignored files, an unquoted pattern that starts with a dot (a search pattern in quotes is not a path). A brace
  expansion or a program that opens the file itself is not caught: the guard stops a mistake, not a determined
  attempt. The deny rules of `.claude/settings.json` keep the file tools from reading `.env`, the session from writing
  a verdict, and from starting a helper agent in a worktree of its own through the call (`Agent(isolation:*)`): no
  agent gets a worktree of its own now, since the implementer's definition was removed (§4.2). The same file turns off the
  claude-md-management plugin for this project (`enabledPlugins`; the owner's decision: CLAUDE.md holds the standing
  rules only, and that plugin writes session state back into it; `/reload-plugins` applies it in a running session).
  `python scripts/hooks/agent_guard.py doctor` checks the registration, the git
  settings and the interpreter; `--canary` and `--check` prove that a reviewer's shell write is refused and its report
  reaches the guard. The review and merge steps: `.claude/skills/jav-review-gate/SKILL.md`.

### 4.1 A parallel session

Since 2026-10-31 the owner allows one second Claude session to write beside the main one. Its rules:

- **Its own folder and branch.** It works in its own worktree (`<project>_worktrees/par`, created like the development worktree, with `tools/tessdata` and `ui/node_modules` linked) on its own branch from `main`, and Claude is started in that folder. Its hooks, its autopilot state and its test worktree (`par_worktrees/test-run`) are then its own. The SessionStart hook of a linked worktree reads the internal documents from the main checkout and says so. Run Python with the main checkout's interpreter; in Git Bash put its `Scripts` folder first on `PATH`, so the git hooks find their packages.
- **Hands off the main session's work.** It never touches the main session's worktree or branch, the main folder's working tree, the live service or the live worker (no restart, no stop). A demonstration service of its own uses another port and a store of its own.
- **The internal documents are shared.** They exist only in the main checkout. It writes its own plan, adds only its own rows to the backlog and the decisions log, and reads a file again just before each edit. Its handoff takes the next free number when it is written; it never edits another session's handoff.
- **Memory.** Only one full test run at a time on the machine: before `test-worktree` or a full `preflight`, check that no other full run is going. While the other runs, run only the affected tests.
- **No paid calls** without a sub-budget of its own from the owner.
- **Merging and releasing** is the main session's work: the parallel session leaves its branch green (affected tests, `preflight --skip-pytest`) and names it in its plan; the main session merges it into `main` with its own full test run and release.
- **The autopilot** belongs to the session that switched it on (`autopilot on --plan <plan> --session "$JAV_CLAUDE_SESSION"` in Git Bash, or the first session that stops after the switch). Another session's stops are not blocked, and its session start only names the autopilot.

### 4.2 Controlled parallel implementation (rolled back)

A pilot (the owner's decision of 2026-11-28) let the lead hand at most two Python slices of a stage to implementer
helper agents that built them at the same time, each in a worktree of its own and held by the role guard to its
slice's files and a command list, with no key file in the worktree and no API key in its environment. The pilot stage
ran without a rule broken or a merge conflict, but it was not faster than serial work: every slice still waited for
the lead's reviews, merge and documents. The owner rolled it back on 2026-11-29.

- **Removed:** the implementer's definition (`.claude/agents/jav-implementer.md`), its skill (`jav-parallel-work`)
  and the `worktree.baseRef: "head"` setting, which made an implementer's worktree start from the lead's head.
- **Kept, dormant:** the guard's part of the mode (`plan-check`, `on`, `issue`, `claim`, the implementer's write and
  command lists in `configs/dev_gate.json`, the check of its report, the `implementer-stop` hook) with its tests, and
  the gate's slice scope. `agent_guard.py on` refuses while the definition is absent, so no implementer starts; the
  `doctor` asks for `worktree.baseRef` again once the definition is back.
- **To try it again:** restore the three removed files and settings, and this section's earlier text with the
  implementers' rules and the owner's condition on keys, from the commit before the rollback (`c7bfa4b4`).

## 5. When is a new handoff needed?

Only at the end of a session and when a stage closes. A finished measurement also counts as the close of a stage, and a session also ends when the context is roughly half full. The git log is the fine-grained history, so the handoff can be short: what was done, decisions, open questions, next step, pitfalls. The Stop hook does not force a handoff; it only reminds about uncommitted changes and the number of commits since the last handoff.

## 6. Security and quality checks

Run them before a release, after updating dependencies, or when a sensitive area has changed. None of them costs money. The start-up check runs none of them; it only reads the dependency audit's last result (it fails on a known vulnerability and notes an audit older than a week). The daily backup renews that result once a week, and the Operations page shows it.

```powershell
python -m jav.cli deps-audit                          # known vulnerabilities in the pinned Python and UI packages, and whether the Python runtime is behind its latest patch (needs network)
pytest tests/ --cov=jav --cov-report=term-missing     # test coverage: which lines no test executes
$env:JAV_HYPOTHESIS_EXAMPLES = "3000"; pytest tests/test_properties_067.py   # property-based tests with a deeper search
$env:JAV_LEGACY_GOLDEN_TESTS = "1"; pytest tests/test_validators.py -k legacy   # the legacy golden set's expected invoice records through the validators
```

The validator test in the suite runs on synthetic expected records. The legacy golden set's records (values read from real invoices) are read only when `JAV_LEGACY_GOLDEN_TESTS=1` is set; otherwise that test is skipped with this reason.

The property-based tests (`tests/test_properties_067.py`) do not pin single examples; they state rules. For example: the check always accepts a valid tax number and always notices a single wrong digit in it. Another rule: the grand total stays a candidate whatever ID or date lines are placed next to it. The `hypothesis` library tries hundreds of generated inputs and, on failure, shows the smallest counterexample. The test suite runs 150 examples per test. The input limits (file size, page count, page-image pixels) are in the `input_limits` section of `configs/service.json`.
