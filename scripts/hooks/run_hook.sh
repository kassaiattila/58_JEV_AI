#!/bin/sh
# Runs a Claude Code hook script of this folder with the project's own Python (281, plan R).
#
# Before 281 the hooks called the bare `python` of the PATH, which on the development machine was the virtual
# environment of a folder git no longer knew; had it been removed, every hook would have exited with an error that
# Claude Code does not treat as a refusal, and the role guard would have stopped refusing anything, silently.
#
# The interpreter is looked up in this checkout's `.venv`, then in the main checkout's (a linked worktree has none of
# its own: the main checkout is read from the `.git` file, without running git). In --guard mode the guard's codes are
# 0 (allowed), 2 (refused) and 3 (a warning, passed on as 1); any other code means the guard did not decide: Python's
# own exit 1 for an error before it could (a syntax error in an edit, say), or an interpreter that cannot start. Then,
# and when no interpreter is found (the input is then, as a rule, still unread):
#   --guard   the role guard: exit 2 (a refusal) for a call made by a helper agent (the input names an
#             `agent_type`) and for the lead's start of a jav-implementer, so a missing interpreter never lets a
#             helper through or an implementer start unchecked; exit 1 (a warning) for the lead's other calls, so the
#             lead can still repair the installation, and for a helper's hand-back (SubagentHandback), so a helper
#             that has finished is never trapped; an input already read (nothing left to tell them apart): exit 2;
#   otherwise exit 1, which Claude Code shows as a non-blocking hook error.
# A missing hook script is never run: Python would exit 2 by itself, which would read as the guard's refusal of every
# call, the lead's too; it is handled as a hook that did not decide. So is one that exists but cannot be read (284:
# tried with the builtin `true` and a redirection, as `[ -r ]` reports such a file readable on Windows).
# A guard that runs and fails refuses on its own (agent_guard.py: exit 2 for a helper and an implementer's start; a
# helper's hand-back goes on).
#
# Usage: sh "$CLAUDE_PROJECT_DIR/scripts/hooks/run_hook.sh" [--guard] <script.py> [arguments...]
# shell builtins only: every external program costs tens of milliseconds on Windows, on every tool call
case "$0" in
  */*) dir=${0%/*} ;;
  *) dir=. ;;
esac
root=${dir%/*/*}
[ "$root" = "$dir" ] && root=$dir/../..
guard=no
if [ "$1" = "--guard" ]; then
  guard=yes
  shift
fi
script="$1"
shift
main="$root"
if [ -f "$root/.git" ]; then
  IFS= read -r gitdir < "$root/.git"
  gitdir=${gitdir#gitdir:}
  gitdir=${gitdir# }
  case "$gitdir" in
    */.git/worktrees/*) main="${gitdir%/.git/worktrees/*}" ;;
  esac
fi
found=
missing=
if [ ! -f "$dir/$script" ]; then
  missing=yes
elif ! true 2>/dev/null < "$dir/$script"; then
  missing=unreadable
else
  for py in "$root/.venv/Scripts/python.exe" "$root/.venv/bin/python" "$main/.venv/Scripts/python.exe" "$main/.venv/bin/python"; do
    if [ -x "$py" ]; then
      if [ "$guard" = no ]; then
        exec "$py" -X utf8 -S "$dir/$script" "$@"
      fi
      "$py" -X utf8 -S "$dir/$script" "$@"
      code=$?
      case "$code" in
        0|2) exit "$code" ;;
        3) exit 1 ;;  # the guard's own warning: the lead's call goes on, visibly
      esac
      found=$py  # Python's own exit 1 (the guard failed before it decided) or an interpreter that cannot start
      break
    fi
  done
fi
if [ "$missing" = unreadable ]; then
  echo "[hooks] the hook script $dir/$script cannot be read: the hook $script did not run" >&2
elif [ -n "$missing" ]; then
  echo "[hooks] the hook script $dir/$script is missing: the hook $script did not run" >&2
elif [ -n "$found" ]; then
  echo "[hooks] the interpreter $found ended with exit $code: the hook $script did not decide" >&2
else
  echo "[hooks] no project Python in $root/.venv or $main/.venv: the hook $script did not run" >&2
fi
if [ "$guard" = yes ]; then
  input=$(cat)
  case "$input" in
    '') exit 2 ;;  # read already: a helper cannot be told from the lead
  esac
  # a helper that has finished is never trapped. Quotes inside a string value are escaped, so only a key matches; an
  # input naming the key twice is left to the refusals below, so a nested key cannot pass for the payload's own
  case "$input" in
    *'"tool_name"'*'"tool_name"'*) ;;
    *'"tool_name": "SubagentHandback"'*|*'"tool_name":"SubagentHandback"'*) exit 1 ;;
  esac
  case "$input" in
    *'"agent_type"'*) exit 2 ;;
    *'"subagent_type"'*'jav-implementer'*) exit 2 ;;  # no implementer starts unchecked
  esac
fi
exit 1
