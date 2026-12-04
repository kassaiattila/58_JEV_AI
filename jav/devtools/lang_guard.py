"""Language guard (073, plan N-angol): everything that reaches GitHub is written in English.

The owner decided on 2026-09-30 that code, comments, messages and codebase documents are English; Hungarian stays only
where it is data (document vocabulary printed on Hungarian invoices, UI translation files, synthetic test documents).
While the existing Hungarian text is being converted, this guard works as a ratchet:

- it counts the lines containing Hungarian letters in every tracked or new (not ignored) text file;
- a file may not have more such lines than its entry in the baseline (`configs/lang_guard.json`), and a file without
  an entry may not have any;
- `lang-guard --update` lowers the baseline after a conversion step; raising an entry needs an explicit
  `--accept <path>` (document vocabulary or test data), so the diff of the config shows every accepted file.

Lines are detected by accented Hungarian letters only; an unaccented Hungarian word ("Receptek") is not caught.

`same_python_code()` checks that two versions of a Python file differ only in comments and docstrings. It verifies
comment-only translation commits (`lang-guard --same-code <rev>`).
"""

from __future__ import annotations

import ast
import fnmatch
import json
import re
import subprocess
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

CONFIG_REL = "configs/lang_guard.json"
HUNGARIAN = re.compile(r"[áéíóöőúüűÁÉÍÓÖŐÚÜŰ]")


class LangGuardError(RuntimeError):
    """The guard cannot run (no git, unreadable config)."""


class UnreadableFile(LangGuardError):
    """287: a file to scan could not be read, so the guard cannot say it is within its baseline."""


@dataclass(frozen=True)
class Guard:
    version: str
    allow: tuple[str, ...]
    baseline: dict[str, int] = field(default_factory=dict)

    def allowed(self, path: str) -> bool:
        return any(fnmatch.fnmatch(path, pattern) for pattern in self.allow)


@dataclass(frozen=True)
class Excess:
    path: str
    lines: int
    limit: int


def load_guard(root: Path) -> Guard:
    try:
        data = json.loads((root / CONFIG_REL).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise LangGuardError(f"{CONFIG_REL}: {e}") from e
    return Guard(version=data["meta"]["version"], allow=tuple(data.get("allow", [])),
                 baseline={k: int(v) for k, v in data.get("baseline", {}).items()})


def hungarian_lines(text: str) -> int:
    return sum(1 for line in text.splitlines() if HUNGARIAN.search(line))


def files_to_scan(root: Path) -> list[str]:
    """The tracked files and, since 287 (T-nyelvor-uj-fajl-286), the new ones git does not ignore: a file not yet
    added passed the check before a commit, and only the full test run caught its Hungarian lines."""
    try:
        out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=root,
                             capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as e:
        raise LangGuardError(f"git ls-files: {e}") from e
    # a file is either tracked or new, never both; 303 (T-release-uto-287): an untracked nested repository is listed
    # as its folder (`sub/`), whose files git never carries into this repository (added, it is only a reference to the
    # other one), so it is no file to scan and not an unreadable one
    return [p for p in out.decode("utf-8").split("\0") if p and not p.endswith("/")]


def _utf16(raw: bytes) -> str | None:
    """272 (K5): the text of a UTF-16 file (by its byte order mark, or a zero byte in every other place of a text of
    ASCII-range letters), else None; such a file has zero bytes and was skipped as binary."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    head = raw[:200]
    if len(head) >= 8 and len(head) % 2 == 0:
        if all(b == 0 for b in head[1::2]) and not any(b == 0 for b in head[0::2]):
            return raw.decode("utf-16-le", errors="replace")
        if all(b == 0 for b in head[0::2]) and not any(b == 0 for b in head[1::2]):
            return raw.decode("utf-16-be", errors="replace")
    return None


def scan(root: Path, guard: Guard) -> dict[str, int]:
    """Hungarian line count of every tracked or new (not ignored), non-allowed text file that has at least one such
    line."""
    counts: dict[str, int] = {}
    for rel in files_to_scan(root):
        if guard.allowed(rel):
            continue
        try:
            path = root / rel
            if path.is_dir() and not path.is_symlink():  # 306 (T-release-uto-303): an added nested repository, listed
                continue  # as its folder (a gitlink): only a reference to it reaches this one; a link is read as before
            raw = (root / rel).read_bytes()
        except FileNotFoundError:
            continue  # deleted in the working tree
        except OSError as e:  # T-release-guard-uto-287: a file it cannot read is never passed unread
            raise UnreadableFile(f"{rel} could not be read: {e}") from e
        text = _utf16(raw)  # 272 (K5, the rest of TOOL-19): Windows PowerShell 5.1 writes UTF-16 by default
        if text is None and b"\0" in raw:
            continue  # binary
        try:
            text = text if text is not None else raw.decode("utf-8")
        except UnicodeDecodeError:
            # 265 (code review TOOL-19): a text file in another encoding is read as Windows-1250 and counted, never
            # skipped (skipping it let Hungarian text past the guard)
            text = raw.decode("cp1250", errors="replace")
        n = hungarian_lines(text)
        if n:
            counts[rel] = n
    return counts


def excess(counts: dict[str, int], guard: Guard) -> list[Excess]:
    return [Excess(p, n, guard.baseline.get(p, 0)) for p, n in sorted(counts.items()) if n > guard.baseline.get(p, 0)]


def lowered_baseline(counts: dict[str, int], guard: Guard, accept: tuple[str, ...] = ()) -> dict[str, int]:
    """The new baseline after a conversion step: every entry drops to the current count (zeros disappear); a file in
    `accept` is raised to its current count."""
    out: dict[str, int] = {}
    for path in sorted(set(guard.baseline) | set(accept)):
        now = counts.get(path, 0)
        new = now if path in accept else min(now, guard.baseline.get(path, 0))
        if new:
            out[path] = new
    return out


def write_baseline(root: Path, baseline: dict[str, int], note: str) -> None:
    """231 (F3): every change of the baseline steps the file's version and says what changed (newest first): the
    baseline used to grow while the version stayed, so a raised file could hide in the history."""
    path = root / CONFIG_REL
    data = json.loads(path.read_text(encoding="utf-8"))
    data["baseline"] = dict(sorted(baseline.items()))
    major, minor, patch = (int(x) for x in data["meta"]["version"].split("."))
    data["meta"]["version"] = f"{major}.{minor}.{patch + 1}"
    data["meta"]["changelog"].insert(0, {"version": data["meta"]["version"], "date": date.today().isoformat(), "note": note})
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def _strip_docstrings(tree: ast.AST) -> ast.AST:
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                node.body = body[1:] or [ast.Pass()]
    return tree


def same_python_code(old: str, new: str) -> bool:
    """True if the two sources parse to the same syntax tree once comments and docstrings are ignored."""
    try:
        a, b = (_strip_docstrings(ast.parse(src)) for src in (old, new))
    except SyntaxError:
        return False
    return ast.dump(a, include_attributes=False) == ast.dump(b, include_attributes=False)


def changed_python_code(root: Path, rev: str) -> list[str]:
    """Tracked .py files whose code (not only comments or docstrings) differs from revision `rev`."""
    try:
        names = subprocess.run(["git", "diff", "--name-only", rev, "--", "*.py"], cwd=root, capture_output=True,
                               check=True, text=True, encoding="utf-8").stdout.split()
    except (OSError, subprocess.CalledProcessError) as e:
        raise LangGuardError(f"git diff {rev}: {e}") from e
    changed = []
    for rel in names:
        new_path = root / rel
        old = subprocess.run(["git", "show", f"{rev}:{rel}"], cwd=root, capture_output=True)
        if old.returncode != 0 or not new_path.is_file():
            changed.append(rel)  # added or deleted file
            continue
        if not same_python_code(old.stdout.decode("utf-8"), new_path.read_text(encoding="utf-8")):
            changed.append(rel)
    return changed
