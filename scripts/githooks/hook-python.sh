#!/bin/sh
# Sourced by the git hooks of this folder: sets `root` (this checkout's top folder), `main` (the main checkout, also
# from a linked worktree, through git's common directory) and `py`, the project's Python: JAV_HOOK_PYTHON when set (the
# tests), this checkout's `.venv`, the main checkout's `.venv`, and only then the PATH's `python`. A linked worktree has
# no `.venv` of its own, and the PATH's `python` can be an interpreter of a folder git no longer knows (281, plan R).
root=$(git rev-parse --show-toplevel) || exit 1
common=$(git rev-parse --path-format=absolute --git-common-dir) || exit 1
main=${common%/.git}
py=
for candidate in "$JAV_HOOK_PYTHON" "$root/.venv/Scripts/python.exe" "$root/.venv/bin/python" \
                 "$main/.venv/Scripts/python.exe" "$main/.venv/bin/python"; do
  if [ -n "$candidate" ] && [ -x "$candidate" ]; then
    py=$candidate
    break
  fi
done
[ -n "$py" ] || py=python
