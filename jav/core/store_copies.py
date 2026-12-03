"""Other stores of this system, found and read for what they hold (289: the overall budget's calls made elsewhere; 290:
the GPT answers to keep in the answer folder).

Every `*.sqlite` under the paths given is a candidate. Left out and counted: a backup (any file under a folder named
`backups`: the backup's own folder, `store/backups/`, and its second location, are copies of the work store, whose
calls and answers the work store holds) and a free estimate's store copy (its answers and costs are stand-ins: a file
named as the estimates name their copies, or any file under an estimate's output folder, `<stamp>_..._estimate`).
Each store is opened read-only (no schema, no migration, no write); one that cannot be read, or that has no call log,
is named, never a reason to stop.

Layer: core (no application code).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from jav.core import store

BACKUPS = "backups"
ESTIMATE_STORE = "estimate-store.sqlite"  # the measurement round's free estimate (`jav/evals/measure_estimate.py`)
JEV_ESTIMATE_STORE = "estimate.sqlite"  # the JEV estimate (`jav/evals/jev_estimate.py`)
ESTIMATE_FOLDER = "_estimate"  # the end of an estimate's output folder name (`estimate_folder`)


def estimate_folder(kind: str, started: datetime) -> str:
    """291: the name of a free estimate's output folder (`<stamp>_measure_estimate`, `<stamp>_jev_estimate`), which
    `stand_in` recognises by its end."""
    return f"{started:%Y%m%d_%H%M%S}_{kind}{ESTIMATE_FOLDER}"


@dataclass
class Copies:
    """The stores found to read, and what was left out or skipped on the way."""
    files: list[Path] = field(default_factory=list)
    backups: int = 0
    estimates: int = 0
    skipped: list[str] = field(default_factory=list)


def stand_in(path: Path) -> bool:
    """Whether the file is a free estimate's store copy (stand-in answers and costs)."""
    return path.name in (ESTIMATE_STORE, JEV_ESTIMATE_STORE) or any(p.endswith(ESTIMATE_FOLDER) for p in path.parent.parts)


def find(paths: Iterable[Path], *, work: Path | None = None) -> Copies:
    """The stores under the paths given (a file itself, or every `*.sqlite` under a folder), in order; `work`, when
    given, is named as left out (the caller reads its own log)."""
    out, files = Copies(), set()
    for p in map(Path, paths):
        if not p.exists():
            out.skipped.append(f"{p}: no such file or folder")
        files |= {p.resolve()} if p.is_file() else {f.resolve() for f in p.rglob("*.sqlite")}
    mine = work.resolve() if work is not None else None
    for f in sorted(files):
        if f == mine:
            out.skipped.append(f"{f}: the work store itself (its calls are in its own call log)")
        elif BACKUPS in f.parent.parts:
            out.backups += 1
        elif stand_in(f):
            out.estimates += 1
        else:
            out.files.append(f)
    return out


def read(path: Path, query: str, params: tuple[Any, ...] = (), *, tables: tuple[str, ...] = ("invocations",),
         skipped: list[str]) -> list[sqlite3.Row] | None:
    """The rows of `query` in the store at `path`, opened read-only; None, with the reason added to `skipped`, when it
    cannot be read or lacks one of the `tables` (not a store of this system)."""
    try:
        with store.read_only(), store.connect(path) as other:
            if not all(store.has_table(other, t) for t in tables):
                skipped.append(f"{path}: no call log (not a store of this system)")
                return None
            return list(other.execute(query, params))
    except (sqlite3.Error, store.StoreMissing) as exc:
        skipped.append(f"{path}: {type(exc).__name__}: {exc}")
        return None
