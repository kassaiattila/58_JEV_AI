"""Stage metrics from the git history (281, plan R, slice R0): `python -m jav.cli stage-metrics`.

Plain-language summary: a stage of work ends with a merge into `main`. This tool reads those merges and measures, for
each stage, how long it took, how much of that was active work, how many commits and merge conflicts it had, and how
many fixes the next two stages had to make on its files. The numbers are the baseline against which the controlled
parallel trial of plan R is compared. They come from git alone, so they are estimates: the time before a stage's
first commit and any work that left no commit are invisible to them.

What is measured (the numbering follows plan R, part 9):

- **M1** wall-clock hours: from the stage's first commit to its last commit (its last merge into `main`, or a direct
  commit on `main` made after it).
- **M1a** active hours: the sum of the gaps between the stage's consecutive commits that are shorter than
  `gap_minutes` (45 by default), so a night or a wait for the owner does not count.
- **M2** slices per active hour, the active hours per slice and **M3** commits per slice, when the number of slices is
  known (given by the caller, or else counted from the slice tags of the commit subjects, such as `(277, O3a)`; a tag
  count is finer than a plan's slices, so a comparison names the slices).
- **M4** conflicted merges: the stage's merges (into `main` and inside its branch) whose two parents do not merge
  cleanly (`git merge-tree --write-tree`), and the same number per four slices.
- **M9** defect leakage: the `fix` commits of the next two stages that touch a code, configuration or test file the
  stage changed (documents, `*.md`, are left out: a wording fix is not a defect of the stage's work). It is a coarse
  proxy: a stage that changed a large shared module collects every later fix of that module.
- **M13** the always-loaded text: the bytes of `CLAUDE.md` and `AGENTS.md` at the measured revision, and the mean size
  of the latest five local handoffs.

A stage is named by the first number in the parentheses that end a merge subject (`... (265, J4)` is stage 265). A
direct (non-merge) commit on `main`'s first-parent line counts towards the stage its subject names, and is reported
separately, since plan R allows only merges there.

Layer: development tool; it runs git read-only and never touches the store.
"""

from __future__ import annotations

import re
import statistics
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

SCHEMA = "jav.stage-metrics/1"
GAP_MINUTES = 45
FOLLOWING_STAGES = 2
HANDOFFS_AVERAGED = 5
ALWAYS_LOADED = ("CLAUDE.md", "AGENTS.md")
# documents are left out of the leakage count: a wording fix is not a defect of the stage's work
LEAKAGE_IGNORED_SUFFIXES = (".md",)

_STAGE = re.compile(r"\((\d{3})(?:\s*,\s*([^()]*))?\)\s*$")
_FIX = re.compile(r"^fix(\(|:|!)")
_HANDOFF = re.compile(r"^\d{3}-\d{4}-\d{2}-\d{2}-handoff\.md$")


class StageMetricsError(RuntimeError):
    """The history could not be read (not a git repository, an unknown revision, a git failure)."""


@dataclass(frozen=True)
class Commit:
    sha: str
    parents: tuple[str, ...]
    when: datetime
    subject: str

    @property
    def is_merge(self) -> bool:
        return len(self.parents) > 1


@dataclass
class Stage:
    """One stage: its merges into `main`, the commits they brought, and its direct commits on `main`."""

    stage: str
    merges: list[Commit] = field(default_factory=list)
    branch_commits: list[Commit] = field(default_factory=list)
    direct_commits: list[Commit] = field(default_factory=list)

    @property
    def all_commits(self) -> list[Commit]:
        return sorted({c.sha: c for c in self.merges + self.branch_commits + self.direct_commits}.values(),
                      key=lambda c: c.when)

    @property
    def last_merge(self) -> Commit:
        return max(self.merges, key=lambda c: c.when)


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8",
                                errors="replace")
    except OSError as exc:
        raise StageMetricsError(f"git could not be started: {exc}") from exc
    if check and result.returncode != 0:
        raise StageMetricsError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result


_FORMAT = "%H%x1f%P%x1f%cI%x1f%s%x1e"


def _commits(repo: Path, *rev_args: str) -> list[Commit]:
    out = _git(repo, "log", f"--format={_FORMAT}", *rev_args).stdout
    commits = []
    for record in out.split("\x1e"):
        record = record.strip("\n")
        if not record:
            continue
        sha, parents, when, subject = record.split("\x1f", 3)
        commits.append(Commit(sha, tuple(parents.split()), datetime.fromisoformat(when), subject))
    return commits


def stage_of(subject: str) -> str | None:
    """The stage a subject names: the first number in its closing parentheses, or None."""
    m = _STAGE.search(subject)
    return m.group(1) if m else None


def slice_tag(subject: str) -> str | None:
    """The slice tag after the stage number (`(277, O3a)` → `O3a`), or None."""
    m = _STAGE.search(subject)
    return m.group(2).strip() if m and m.group(2) else None


def is_fix(subject: str) -> bool:
    return bool(_FIX.match(subject))


def active_hours(times: list[datetime], gap_minutes: float = GAP_MINUTES) -> float:
    """M1a: the sum of the gaps between consecutive times that are shorter than `gap_minutes`, in hours."""
    ordered = sorted(times)
    seconds = 0.0
    for earlier, later in zip(ordered, ordered[1:], strict=False):
        gap = (later - earlier).total_seconds()
        if gap < gap_minutes * 60:
            seconds += gap
    return round(seconds / 3600, 3)


def conflicted(repo: Path, first: str, second: str) -> bool:
    """Whether two commits do not merge cleanly (`git merge-tree --write-tree`: exit 1 means conflicts)."""
    result = _git(repo, "merge-tree", "--write-tree", "--no-messages", first, second, check=False)
    if result.returncode not in (0, 1):
        raise StageMetricsError(f"git merge-tree {first[:12]} {second[:12]} failed: {result.stderr.strip()}")
    return result.returncode == 1


def _changed_files(repo: Path, commit: Commit) -> set[str]:
    """The files a commit changed against its first parent (a merge: what it brought into `main`)."""
    if not commit.parents:
        out = _git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", commit.sha).stdout
    else:
        out = _git(repo, "diff", "--name-only", commit.parents[0], commit.sha).stdout
    return {line for line in out.splitlines() if line}


def collect_stages(repo: Path, ref: str = "main") -> list[Stage]:
    """Every stage on `ref`'s first-parent line, oldest first (ordered by the stage's last merge)."""
    stages: dict[str, Stage] = {}
    for commit in reversed(_commits(repo, "--first-parent", ref)):
        stage = stage_of(commit.subject)
        if stage is None:
            continue
        entry = stages.setdefault(stage, Stage(stage))
        if commit.is_merge:
            entry.merges.append(commit)
            entry.branch_commits.extend(_commits(repo, f"{commit.parents[0]}..{commit.parents[1]}"))
        else:
            entry.direct_commits.append(commit)
    merged = [s for s in stages.values() if s.merges]
    return sorted(merged, key=lambda s: s.last_merge.when)


def _stage_files(repo: Path, stage: Stage) -> set[str]:
    files: set[str] = set()
    for commit in stage.merges + stage.direct_commits:
        files |= _changed_files(repo, commit)
    return {f for f in files if not f.endswith(LEAKAGE_IGNORED_SUFFIXES)}


def _conflicts(repo: Path, stage: Stage) -> int:
    merges = stage.merges + [c for c in stage.branch_commits if c.is_merge]
    return sum(conflicted(repo, m.parents[0], m.parents[1]) for m in merges)


def measure_stage(repo: Path, stage: Stage, following: list[Stage], *, slices: int | None = None,
                  gap_minutes: float = GAP_MINUTES) -> dict:
    """The metrics of one stage; `following` are the stages after it (at most the next two are read)."""
    commits = stage.all_commits
    first, last = commits[0].when, max(stage.last_merge.when, commits[-1].when)
    tags = sorted({t for c in stage.branch_commits + stage.direct_commits if (t := slice_tag(c.subject))})
    slices_source = "given" if slices is not None else ("tags" if tags else None)
    if slices is None and tags:
        slices = len(tags)
    work = [c for c in stage.branch_commits + stage.direct_commits if not c.is_merge]
    active = active_hours([c.when for c in commits], gap_minutes)
    conflicts = _conflicts(repo, stage)
    files = _stage_files(repo, stage)
    next_stages = following[:FOLLOWING_STAGES]
    leaked = []
    for later in next_stages:
        for c in later.branch_commits + later.direct_commits:
            if not c.is_merge and is_fix(c.subject) and _changed_files(repo, c) & files:
                leaked.append(c.sha[:12])
    return {
        "stage": stage.stage,
        "merges": [m.sha[:12] for m in stage.merges],
        "first_commit": first.isoformat(),
        "last_merge": stage.last_merge.when.isoformat(),
        "last_commit": last.isoformat(),
        "m1_wall_hours": round((last - first).total_seconds() / 3600, 3),
        "m1a_active_hours": active,
        "commits": len(work),
        "fix_commits_in_stage": sum(is_fix(c.subject) for c in work),
        "direct_main_commits": [c.sha[:12] for c in stage.direct_commits],
        "slices": slices,
        "slices_source": slices_source,
        "slice_tags": tags,
        "m2_slices_per_active_hour": round(slices / active, 3) if slices and active else None,
        "active_hours_per_slice": round(active / slices, 3) if slices else None,
        "m3_commits_per_slice": round(len(work) / slices, 3) if slices else None,
        "m4_conflicted_merges": conflicts,
        "m4_per_four_slices": round(conflicts * 4 / slices, 3) if slices else None,
        "files_changed": len(files),
        "m9_leaked_fixes": len(leaked),
        "m9_fix_commits": leaked,
        "m9_following_stages": [s.stage for s in next_stages],
        "m9_complete": len(next_stages) == FOLLOWING_STAGES,
    }


def always_loaded(repo: Path, ref: str, handoffs_dir: Path | None) -> dict:
    """M13: the bytes of the always-loaded files at `ref`, and the mean size of the latest local handoffs."""
    sizes = {}
    for name in ALWAYS_LOADED:
        result = _git(repo, "cat-file", "-s", f"{ref}:{name}", check=False)
        sizes[name] = int(result.stdout.strip()) if result.returncode == 0 else None
    handoffs: list[int] = []
    if handoffs_dir is not None and handoffs_dir.is_dir():
        names = sorted(p for p in handoffs_dir.iterdir() if _HANDOFF.match(p.name))
        handoffs = [p.stat().st_size for p in names[-HANDOFFS_AVERAGED:]]
    return {"files": sizes, "always_loaded_bytes": sum(v for v in sizes.values() if v),
            "latest_handoffs": len(handoffs),
            "handoff_mean_bytes": round(statistics.mean(handoffs)) if handoffs else None}


def measure(repo: Path, *, ref: str = "main", stages: list[str] | None = None,
            slices: dict[str, int] | None = None, gap_minutes: float = GAP_MINUTES,
            handoffs_dir: Path | None = None) -> dict:
    """The metrics of the chosen stages (every stage on `ref` when `stages` is None), with M13."""
    head = _git(repo, "rev-parse", ref).stdout.strip()
    every = collect_stages(repo, ref)
    known = {s.stage for s in every}
    wanted = stages if stages is not None else [s.stage for s in every]
    missing = [s for s in wanted if s not in known]
    if missing:
        raise StageMetricsError(f"no merge into {ref} names stage(s) {', '.join(missing)}")
    rows = []
    for i, stage in enumerate(every):
        if stage.stage in wanted:
            rows.append(measure_stage(repo, stage, every[i + 1:], slices=(slices or {}).get(stage.stage),
                                      gap_minutes=gap_minutes))
    return {"schema": SCHEMA, "ref": ref, "head": head, "gap_minutes": gap_minutes,
            "stages": rows, "m13": always_loaded(repo, ref, handoffs_dir)}


def parse_slices(items: list[str]) -> dict[str, int]:
    """`["274=7", "277=6"]` → `{"274": 7, "277": 6}`."""
    out = {}
    for item in items:
        stage, sep, count = item.partition("=")
        if not sep or not stage.strip().isdigit() or not count.strip().isdigit():
            raise StageMetricsError(f"a slice count is <stage>=<number>, not {item!r}")
        out[stage.strip()] = int(count)
    return out


def table(result: dict) -> list[str]:
    """A short text table of the result."""
    lines = [f"stage metrics of {result['ref']} @ {result['head'][:12]} (gaps under {result['gap_minutes']} min)",
             "stage  wall h  active h  commits  slices  sl/h  h/sl   c/sl  conflicts  leaked fixes"]
    for r in result["stages"]:
        def num(v: object) -> str:
            return "-" if v is None else str(v)
        leaked = f"{r['m9_leaked_fixes']}{'' if r['m9_complete'] else '*'}"
        lines.append(f"{r['stage']:<6} {r['m1_wall_hours']:>6} {r['m1a_active_hours']:>9} {r['commits']:>8} "
                     f"{num(r['slices']):>7} {num(r['m2_slices_per_active_hour']):>5} {num(r['active_hours_per_slice']):>5} "
                     f"{num(r['m3_commits_per_slice']):>6} "
                     f"{r['m4_conflicted_merges']:>10} {leaked:>13}")
    m13 = result["m13"]
    lines.append(f"always loaded: {m13['always_loaded_bytes']} bytes ({m13['files']}); mean of the latest "
                 f"{m13['latest_handoffs']} handoffs: {m13['handoff_mean_bytes']} bytes")
    if any(not r["m9_complete"] for r in result["stages"]):
        lines.append("* fewer than two later stages exist yet: the leakage count is not final")
    return lines
