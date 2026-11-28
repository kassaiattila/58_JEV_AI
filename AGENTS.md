# Agent instructions

Read [CLAUDE.md](CLAUDE.md) for the shared project rules, architecture, commands and data boundaries. Its name is retained for compatibility with Claude Code; those project rules also apply in Codex. This file adds the host-specific instructions below.

## Starting and continuing work

- Read the latest local numbered handoff and current plan as described in CLAUDE.md. Internal working documents may be absent from a fresh clone; report that instead of inventing their contents.
- Inspect the branch and working tree before changes. Continue an explicitly authorised task without asking for the same permission again. Ask about unresolved scope, policy or budget decisions.
- Run the prescribed checks for the task. During an ongoing session, reuse completed checks when the relevant code and environment have not changed; compaction alone does not require repeating a full release check.
- Keep context small: search before reading, return short findings, and link to saved evidence. At session close, write the next numbered local handoff without overwriting an earlier one.

## Codex and Windows

- Codex reads AGENTS.md. Do not assume it loads CLAUDE.md or `.claude/settings.json` automatically; read the shared rules explicitly.
- Claude Code hooks and review agents are host-specific. The autopilot (CLAUDE.md §2.7) is Claude-only: only the Claude hooks pass `--host claude`, so the Codex Stop hook never blocks. When the Claude-only review agent is unavailable, check handoffs directly against the local template and existing evidence.
- Codex hooks use a separate configuration. Reproduce failures with synthetic input before changing them. Keep machine-specific paths, diagnostics and configuration backups outside tracked files.
- The versioned project lifecycle configuration is [scripts/hooks/codex-hooks.json](scripts/hooks/codex-hooks.json). Install a local copy at `.codex/hooks.json`, preserving any existing local hooks, then review it in Codex. It reuses the handoff guard for SessionStart, PreCompact and non-blocking Stop; Windows commands resolve the repository root and virtual environment even from a subdirectory. `additionalContextLimit` bounds startup context, so read the full local handoff if the host supplies a shortened preview.
- In PowerShell, invoke a quoted executable path with the `&` call operator. Resolve Git Bash explicitly when required; bare `bash` may resolve to the WSL launcher. Use the repository virtual environment for Python.
- A tool's shell runtime may differ from the host shell: context-mode can run Git Bash on Windows. Check its runtime before sending PowerShell syntax; use JavaScript for portable file analysis or invoke PowerShell explicitly. Keep raw diagnostics in local files and return focused findings.
- Prefer a hook's Windows command override to changing its portable command. End a PowerShell native-process launcher with `exit $LASTEXITCODE` so that it preserves the child's failure code (including hook exit code 2). Never disable protection or edit trust records merely to remove an error; use the host's normal review process for changed definitions.
- Use the clarification tool available in the current host instead of assuming `AskUserQuestion` exists. Update persistent memory only when the owner explicitly requests it; the local decisions log and handoff remain the project record.
- Git data-guard hooks are independent of assistant hooks and remain mandatory. Do not bypass them with `--no-verify`.

## Procedures (project skills)

Codex does not load the Claude Code skills; when a procedure applies, read its skill file:

| procedure | read |
|---|---|
| the start of a session | `.claude/skills/jav-session-start/SKILL.md` |
| a stage or a session closes | `.claude/skills/jav-stage-close/SKILL.md` |
| a merge into `main` | `.claude/skills/jav-review-gate/SKILL.md` |
| a release | `.claude/skills/jav-release/SKILL.md` |
| a paid measurement or call | `.claude/skills/jav-paid-measurement/SKILL.md` |
| a change under `ui/` | `.claude/skills/jav-ui-proof/SKILL.md` |
| parallel implementation (Claude Code only) | `.claude/skills/jav-parallel-work/SKILL.md` |

A merge into `main` needs the verdicts that the Claude Code role guard records from its read-only reviewer. Codex
cannot produce them, so a Codex session leaves that merge to a Claude Code session or to an owner's override.

The parallel mode (DEVELOPMENT §4.2) is Claude Code only: its implementers and their guard run on Claude Code hooks.
A Codex session is the single writer of its work and starts no implementer; while a Claude Code session has the mode
on, Codex does not touch that stage branch or its slices.

Shared development and documentation rules: [DEVELOPMENT.md](docs/guides/DEVELOPMENT.md) and [DOCUMENTATION.md](docs/guides/DOCUMENTATION.md).
