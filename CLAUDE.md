# CLAUDE.md

Codex starts from [AGENTS.md](AGENTS.md). The project rules below are shared; host-specific hook and tool behaviour is described in that entry point.

Standing working rules for Claude Code in this repository. **Session state, progress and measured numbers do not belong here.** The current state lives in: the latest `docs/handoffs/NNN-*.md`, the generated `docs/STATE.md`, `docs/BACKLOG.md` and the current plan (`docs/INDEX.md` → "Aktuális munka"). These are **internal working documents** (070): they exist only locally, git does not track them, and a fresh clone does not have them. How the documents are organised is described in [docs/guides/DOCUMENTATION.md](docs/guides/DOCUMENTATION.md), the git workflow in [docs/guides/DEVELOPMENT.md](docs/guides/DEVELOPMENT.md).

**The procedures are project skills** (`.claude/skills/`, loaded when needed): `jav-session-start` (every session
start), `jav-stage-close` (a stage or a session closes), `jav-review-gate` (every merge), `jav-release`,
`jav-paid-measurement` (any paid call) and `jav-ui-proof` (any change under `ui/`). The rules stay here; a skill names the steps and points back to its sources.

## 1. What this project is

A general, multilingual **AI-flow framework for processing documents and emails**: Burr (orchestration) + Pydantic AI (GPT) + JEV/TypeSafe (typed judgements), with local SQLite. The Hungarian invoice flows (**M1** document type recognition, **M2** data-point extraction, **M3** email intent) are **reference flows**: they are how we measure the quality of the framework. When adding a capability, generalise the framework layer; do not grow invoice-specific code. Secondary goal: a new document type should be teachable, and the data points of unknown text should also be stored in a structured way.

- **Language (decision of 2026-09-30, 073; supersedes the earlier "comments and documentation in Hungarian" rule):**
  - Talk to the owner in Hungarian (§8).
  - Everything that reaches GitHub is native-level **British English**: code, identifiers, comments, docstrings, CLI/API/log messages, test names, codebase documents, commit and tag messages. The UI's source strings are English; Hungarian comes from the UI translation files and stays the default display language.
  - Internal working documents (handoffs, plans, reports, backlog, decisions log, roadmap) stay Hungarian.
  - Hungarian text printed on documents (labels such as *számla sorszáma*, keyword lists, glossary lines inside prompts) is document vocabulary and stays Hungarian: changing text sent to a model creates new cache keys and needs a paid re-measurement.
  - The conversion of the existing Hungarian code and documents is backlog item N-angol (plan 073). New and changed code is written in English from now on.
- **PII** (real documents, emails, golden-set content) never goes into git, only sha256 + path. New tests use synthetic or anonymised data only.
- **Legacy project:** `10_AIFLOW_V4`, a sibling folder of this repository (`JAV_LEGACY_ROOT` overrides it; `jav/core/config.py`), read-only (see §3). It is Burr-native; its state of 2026-09-09 also contains LangGraph. It is not Langflow, even when the owner calls it that.

### Standing constraints from the owner (details and dates: `docs/DECISIONS.md`; do not reopen)

- OpenAI and JEV may both be used on the document and email samples already approved. Do not ask again for a general provider permission.
- Overall budget: separate OpenAI and JEV budgets approved by the owner. The amounts and their increases are only in the decisions log (internal: `DECISIONS.md`, budget increase of 2026-09-28; decision of 2026-09-30: not on GitHub). The system keeps the overall budget and what is left of it (`python -m jav.cli budget`, Settings › Cost budget; the owner's decision of 2026-12-02), and refuses a paid budget larger than what is left. Allocate a sub-budget within it before each new measurement; never merge old budgets or raise them implicitly.
- Manual labelling is postponed and is not a prerequisite. Never call model agreement accuracy.
- Enterprise and productisation work (SSO/RBAC, tenants, HA, pricing) is not a priority now.
- Production thresholds, policies or processes are activated only by an owner decision.

## 2. Session protocol (explicitly requested by the owner)

1. **Start = situation assessment, not coding** (the `jav-session-start` skill). Run `python -m jav.cli preflight`,
   `git status`, `git log --oneline -10`. Read the latest handoff (the SessionStart hook loads it), `docs/STATE.md`,
   `docs/BACKLOG.md`, the end of `docs/DECISIONS.md` and the current plan. Then give a 5–8 line summary following
   the §8 structure, with open decisions and a proposed order, and **ask the owner whether they agree** before
   building anything. Under the autopilot (7.) the approved plan is the agreement: summarise and continue.
2. **Independent professional judgement.** An earlier plan or handoff is input, not an order. Check it against the code and the measured facts. If you deviate from it, say so and explain why.
3. **Git.** `main` is always green. One branch per stage, small commits, tests and codebase documentation in the
   same commit as the code. Internal working documents (handoffs, plans, reports, BACKLOG, DECISIONS, ROADMAP,
   INDEX, `docs/callsites/`; list: `jav/core/doc_scope.py`) are never committed, and no codebase document links to
   them (DOCUMENTATION §1.7). Format and tags: see the DEVELOPMENT guide. Before a commit: `preflight --skip-pytest`
   + the affected tests; before a merge: the full `preflight`, whose test part may be a green `test-worktree` run
   of the same code (231), and the merge gate (the `jav-review-gate` skill; DEVELOPMENT §1). The data guard runs
   before every commit and push (`hooks-install`, DEVELOPMENT §1); `--no-verify` is forbidden. Use a remote only
   with an owner decision (under the autopilot it is given, see 7.). `origin` (GitHub) only receives `main`, release
   tags and stage branches built on the repository's current root commit; never push the local archive branches,
   older stage branches or old tags. `--all` / `--tags` / `--mirror` are forbidden; the local `pre-push` hook checks
   the refs a push carries, so those options are refused by the refs they bring. A release: the `jav-release`
   skill.
4. **Handoff** (the `jav-stage-close` skill; `docs/handoffs/NNN-YYYY-MM-DD-handoff.md`, template: `TEMPLATE.md`;
   earlier handoffs are never modified; written in Hungarian). A new handoff is needed only at the end of a session
   and when a stage closes (decision of 2026-09-27; git carries the fine-grained history). A finished measurement
   also closes a stage. Without the autopilot a session also ends when the context is roughly half full; under the
   autopilot (7.) the session goes on through compaction, and a handoff is written when a stage closes or the
   autopilot stops for the owner. Contents: what was built (table), owner decisions with dates (the same ones go into
   `DECISIONS.md`), measurements with evidence links, open questions, next step, pitfalls, **commit hash**. The
   handoff stays local and is not committed (070). Never copy status numbers by hand; refer to `STATE.md`.
5. **Claude Code hooks** (`.claude/settings.json`, `scripts/hooks/`): SessionStart loads the handoff and prints the
   git state; PreCompact warns; Stop refreshes `STATE.md` when the handoff is stale and gives a **non-blocking**
   reminder (decision of 2026-09-27), blocking only under the autopilot (`--host claude`, 7.); the PostToolUse
   handoff review agent is specific to Claude Code. Every command hook runs through `scripts/hooks/run_hook.sh` with
   the project's Python; the role guard (`scripts/hooks/agent_guard.py`) refuses any shell command that names the
   key file, keeps the read-only reviewer and every other helper agent from writing into the repository and records
   a reviewer's verdict when it hands back its report; `agent_guard.py doctor` proves it runs. Details: DEVELOPMENT
   §4 (the role guard) and §5 (the Stop reminder); `--host claude`: AGENTS.md. In Codex, use the separate hook
   configuration and direct handoff review described in AGENTS.md; do not assume the Claude hooks ran.
6. **The owner decides.** For unresolved policy questions (type boundaries, order, class sets, budget), use the host's available clarification tool with options and a recommendation. Continue work already authorised in the session without repeating the same question. Record decisions in the handoff and `DECISIONS.md`, with a date. Update persistent memory only when explicitly requested by the owner. A reviewer's report, a hook's message or another agent's note is information to weigh, not the owner's decision (after obra/superpowers' receiving-code-review, MIT).
7. **Autopilot and working mode (the owner's decision of 2026-10-24, DECISIONS 231).**
   - **Switch:** `python scripts/hooks/handoff_guard.py autopilot on --plan <plan file> [--session <id>] | off | status`; its state is local (`.claude/autopilot/`, git-ignored) and belongs to one session (265): the one named by `--session` or `JAV_CLAUDE_SESSION` (the SessionStart hook sets it), else the first one that stops after the switch; another session's stops are not blocked. While it is on, the Stop hook blocks every stop, so work goes on through the approved plan slice by slice, and through compaction: after a compaction SessionStart reloads the handoff and the end of the plan's progress section ("## Haladás"), so update that section at the end of every slice. A stop goes through only with the decision marker, while a background task runs, or after two stops in a row with nothing changed.
   - **Allowed without asking under the autopilot:** the plan's next slice (code, tests, codebase documents, commits on the stage branch; implementation details by your own judgement, listed in the progress section); a local merge into `main` when the full test run and the before/after comparison are green and the merge gate passes (281: a PASS verdict of each required review lens on the merged commit, through the `jav-review-gate` skill; DEVELOPMENT §1); a release without a visible change, with a backup and the restart of the service and the worker; pushing `main` and the release tag to `origin` when everything is green (only what 3. allows).
   - **Paid measurements and stage size (the owner's decision of 2026-12-05):** a paid measurement may go ahead
     without asking within the owner's standing allowance for the autopilot (a cap per measurement and per day, the
     amounts only in the decisions log, never more than what is left of the overall budget; the caps count a
     measurement's OpenAI and JEV sub-budgets together; an Azure budget is outside it, so a stop), with its sub-budget
     written into the plan's progress section before it starts (the `jav-paid-measurement` skill). A stage bundles
     3–5 backlog items, with one merge gate and one full suite run for the bundle.
   - **Always stop for the owner:** a paid call or sub-budget beyond that allowance, or a raise of a budget; a visible UI change (design approval with screenshots, §9) or a release with one; an unsettled policy, threshold, class set, scope or order question; anything that contradicts `DECISIONS.md`; a destructive action on live data beyond a release's own backed-up migration; a check still failing after three attempts; a review still failing after two fixing rounds (281), or an override of the merge gate; a permission denial. To stop: write `.claude/autopilot/needs_owner.md` (the question, the options and your recommendation, in Hungarian per §8), send a push notification, then ask with the clarification tool; delete the marker once answered.
   - **Questions in one bundle** at the start of a stage; during the work, decide reversible implementation choices yourself and list them.
   - **One writer:** only the main session writes code and documents. Subagents survey, design and review read-only and report back; agents writing in parallel are not used. Exception (the owner's decision of 2026-10-31, DECISIONS 265): one **parallel session** may write in its own worktree and branch, started in that folder, under the rules of DEVELOPMENT §4.1 (no paid call, no release, no restart of the live service; the main session merges its branch). Parallel implementing helpers were piloted and rolled back (DECISIONS 281: not faster than serial work); the guard's part stays dormant (DEVELOPMENT §4.2).
   - **Tests:** the affected tests in the main tree while working; the full suite with `python -m jav.cli test-worktree` in the background (a separate git worktree with the uncommitted changes, so the main tree stays free while it runs); when the machine is short of memory (the command says so first), in the foreground in parts, one after another (`--part K/N`, `--ui-part K/N`; DEVELOPMENT §2).

## 3. Reuse: search first, write only afterwards

Before building, check whether the legacy project already has it: `scripts/` (e.g. `outlook_bridge.ps1`), `flows/*-bare/` (flow + CONTRACT + golden), `orchestrator/framework/` (jobq, tabular, businessworkflows…), `sidecar/app/`, `ui/src/` (behavioural patterns and tests), `data/golden/`, `.planning/`. If it exists, reference it (path in `jav/core/config.py`) or port it selectively with a provenance note. Within this repository, too, extend existing code instead of duplicating it. The runtime must never import the legacy orchestrator through `sys.path` tricks or read the legacy production database. State the decision in the handoff: "existed / ported / new, because…".

## 4. Development rules

- **Choose tools by measurement.** Exact calculations, and format and source matching, are done in code. GPT and JEV may be used separately or together for interpretation, extraction, categorisation and verification. Measurement decides the division of roles: correctness, completeness, false acceptance, robustness, latency and cost. Model agreement and JEV support are not independent evidence of correctness. For a new JEV question, read the relevant part of `docs.typesafe.ai`.
- **JEV checklist** (details: `docs/JEV_PLAYBOOK.md`):
  - Write English instructions and glossaries; the state is verbatim text, in Hungarian or English.
  - Always offer a `none`/`unknown`/`other` answer; candidates are deduplicated. The API accepts at most 255 options per Choice; our own cap is 250 candidates plus `none` (`MAX_OPTIONS` in `jav/ai/candidates.py`), and a longer list is cut off, not split.
  - A few-shot example may only be included if it is consistent with the golden set.
  - The question names the narrowest deciding fact.
  - Choice descriptions: `what / not_for / examples`. Grades need a Score (≤ 10 levels); yes/no needs a Noul with a two-sided band.
  - Every optional field gets a presence Noul. The record confidence is the weakest judgement.
  - Number, date and string matching happens in code, before the question. In measurements the concrete `model` version counts, not the alias.
- **Raw probabilities in the state, thresholds only in versioned rule files:** the shared bands and thresholds in `configs/policy.json` (`jav/ai/policy.py`), a domain's own rules in its own file read by its own module (224: the email routes `configs/email.json`; the duplicate search and the reconciliation's bands `configs/finance.json`). The review latch is additive: `needs_review` may only change from False to True. `run_id` is the backbone. Every AI call goes into the ledger, failed ones too. On `JevUnavailableError` a `jev_unavailable:<reason>` review item is queued and the flow does not fail. Money: `Decimal`.
- **Config as data.** Type and intent registries, instructions, schemas and thresholds live in versioned JSON (`meta`); the `config_hash` goes into the ledger. After a config change: version bump, golden run, `python -m jav.cli docs`.
- **The Burr graph is the contract.** Phases, steps and edges are data structures; `FLOW.md` and the Mermaid diagram are generated from them, and a lint checks that they match. A new framework module is only created once two flows have already written the same thing by hand.
- **Measure before and after.** A registry, instruction or threshold change needs a golden run. Determinism is only measurable with `use_cache=False` and `no_cache_write()`. Say so when a refinement was measured on its own training examples. Before a code change: `recall` + `pytest`, test-first. A live, paid measurement only starts on a clean working tree, with the commit hash recorded.
- **Diagnosis order:** `runs/*.jsonl` → a `--no-cache` run / `verifier-probe` → only then an instruction or description change, as a general rule, never as a fixture hack.
- **Code quality.** New or substantially changed code is Ruff-clean, with no wildcard imports and no swallowed exceptions. Public operations have typed inputs and outputs and named errors. Dependency direction: UI/CLI → application operation → business module/runtime → adapter/store. Runtime code never imports experimental code.

## 5. Commands

The main commands: [docs/guides/COMMANDS.md](docs/guides/COMMANDS.md); every subcommand: `python -m jav.cli --help`. Activated venv:
`.\.venv\Scripts\Activate.ps1`; without it: `.venv\Scripts\python.exe`. Every command that can make paid calls
needs `--jev-budget-usd` / `--budget-usd` (OpenAI) for a live call, and Azure DI is paid too: the OCR escalation
calls it by itself on weak local OCR, only within the run's Azure budget (`--azure-budget-usd`, recipe switch
`azure_ocr`); without them only earlier answers count (the `jav-paid-measurement` skill). Keys live in `.env`; never
print a value.

```powershell
python -m jav.cli preflight [--skip-pytest]      # session start; before a commit (--skip-pytest) and a merge
python -m jav.cli test-worktree [--no-ui] [--part K/N] [--ui-part K/N]   # the full suite in a separate worktree; short of memory: in parts
pytest tests/test_emails.py -k next_flow         # the affected tests
python scripts/hooks/handoff_guard.py autopilot on --plan <plan> [--session <id>] | off | status
python -m jav.devtools.merge_gate status <branch> | verdict-line <branch> | audit
python -m jav.cli measure [<golden set> ...]      # every golden set, free from earlier answers
python -m jav.cli docs                            # the generated documents, after a config change
python -m jav.cli backup [--with-docs]            # before a release or a risky step
python -m jav.cli hooks-install | data-guard [--all]
.\scripts\dev.ps1 start|status|stop                     # UI + local service + the configured workers
cd ui; npm run build | npm test | npm run lint
```

## 6. Architecture (details: `docs/ARCHITECTURE.md`)

Work package → run → worker → UI: the UI and the CLI call the same operations through the local service
(`jav/service/`), which only enqueues and reads; the worker (`jav/runtime/worker.py`) runs the Burr graphs
(`jav/flows/`, `jav/domains/*/flow_*.py`) with Burr state persistence; every paid call reserves from the run's budget
and goes into the call log; every JEV call goes through `ask()` in `jav/ai/jev.py`. The store is `store/jav.sqlite`;
each module registers its own tables. Where each part of the code is:
[docs/architecture/code-map.md](docs/architecture/code-map.md); the system by topic: the parts listed in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## 7. Pitfalls

- **Encoding:** on Windows cp1252/cp1250, output must be UTF-8 (`jav/__init__.py`). Write files from Python with `encoding="utf-8"`. The repository uses LF line endings throughout (`.gitattributes`). When writing a text file, make sure there is no CRLF and the accented characters survive: two sections of the decisions log were once corrupted into "?".
- **The live service runs from the main folder** (`scripts/dev.ps1 start`), so the main folder stays on the released `main`: develop on a stage branch in a separate worktree (`git worktree add ../58_JAV_AI_worktrees/dev <branch>`, link `tools/tessdata` and `ui/node_modules` with `mklink /J`, remove the links with `rmdir` before removing the worktree). The service freezes its code and configs at start-up (231); `/api/health` `config_drift` names a folder that holds other configs. A worktree has no `.env` (the keys stay in the main folder): a paid command there names the missing key at its start and spends nothing, so load the main folder's `.env` into that process (never copy it); the legacy project's default location is the worktree's sibling, so set `JAV_LEGACY_ROOT` for a measurement of the legacy golden sets (231 D-h).
- **Tests before a commit:** run the affected tests as a step of their own and read their result and exit code before you commit; never chain a commit after a test run or a pipe (`pytest … | tail && git commit` committed failing tests three times). After obra/superpowers' verification-before-completion (MIT).
- **Git from the tools:** write commit messages with the Bash tool (`git commit -F - <<'EOF' … EOF`); from PowerShell, `git commit -F -` with a here-string does not reach standard input, so use a message file; so does a message that names the key file, as the role guard refuses a command that names it. `git merge -F -` does not read standard input at all (it looks for a file named `-`): give it a message file, and tag only after the merge commit exists. Ruff is not in the venv; `preflight` finds it (`jav/core/devstate.py` `ruff_executable`). The test worktree (`test-worktree`) links the OCR language data and the UI's packages with directory junctions: remove the junctions (`rmdir`) before deleting the worktree, never `git worktree remove --force` it with them in place.
- **Shell:** PowerShell 5.1 has no `&&`, and non-ASCII string literals are best avoided. PowerShell variable names are case-insensitive, so an inner `$action` overwrites the `$Action` parameter. In a Bash heredoc `\n` and `\\` can get mangled, so write code files with the Write/Edit tools.
- **Documents:** `docs/handoffs/TEMPLATE.md` is not a handoff. `docs/STATE.md` is generated; never edit it by hand. Changes to internal working documents do not show up in `git status`; they still have to be made (backlog, decisions log, handoff), and the daily backup copies them. **Never switch (`git switch` / `checkout` / `merge`) to a commit or branch that still tracks the internal files** (the local archive branches and older commits): git overwrites the local internal files and deletes them when you switch back. Look at an old state with `git show <commit>:<path>` or a separate worktree (`git worktree add`); run `backup --with-docs` first. The frozen file list of 036 (223 hashes) is only valid for the old measurements; new measurements are identified by commit hash.
- **PDF and OCR, JEV, Burr and the data:** [docs/guides/PITFALLS.md](docs/guides/PITFALLS.md).

## 8. Communication and documentation for the owner (2026-09-20, the owner's request — mandatory)

The owner reported that undefined jargon, numbers without context and code identifiers mixed into prose made it impossible to steer the work. Therefore every text addressed to the owner (chat replies, handoffs, decision questions) is written **in Hungarian** and follows this order:

1. **The glossary is the only dictionary** (`docs/GLOSSARY.md`; its Hungarian column gives the words to use with the owner). A new term may only appear in text after it has been added to the glossary. On first use, explain it in half a sentence or link to the glossary.
2. **Mandatory structure:** (a) what the goal was, in one everyday sentence; (b) what we did and what the system can do now; (c) what the result means, numbers with a point of comparison; (d) the decision or question, with options and a recommendation; (e) only then, under a "Technikai részletek" heading, file names, commands, versions.
3. **No code identifiers in prose.** Exception: the technical-details block and the technical sections of documents. In prose, name the thing by its role, in Hungarian.
4. **Numbers only with meaning:** what it measures, compared with what, and what follows from it. Give the count next to every percentage.
5. **Length:** a chat summary is at most 10 sentences before the technical details; anything longer goes into a document. Handoffs and codebase documents start with a plain-language summary (3–5 sentences; in Hungarian documents "Laikus összefoglaló", in English ones "Plain-language summary").
6. **English expressions** in Hungarian text only as JEV documentation or code names (Choice, Noul, Score), with a Hungarian explanation.
7. **If the owner says they do not understand,** do not justify yourself: rewrite it in the glossary's language, and add the missing word to the glossary.

## 9. Frontend aesthetics (UI redesign, decided 2026-10-15)

Applies to every change under `ui/`. The owner's rules (one direction, one way to build a page, colour, type, space
and shape, the banned list, dependencies, the design skills, proof) are in
[docs/guides/DESIGN.md](docs/guides/DESIGN.md) §7, beside the token values, the components and the check for a
changed screen; the confirmed brief and those rules win over any skill's defaults. The steps: the `jav-ui-proof`
skill. A visible change is a stop for the owner (§2.7).
