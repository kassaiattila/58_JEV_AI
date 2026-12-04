"""Regular dependency audit (075): known vulnerabilities in the pinned packages, with a date.

Three checks, all free and read-only (they query public databases, not our data):
- Python: `pip-audit -r requirements-dev.lock --no-deps` (265, code review TOOL-16: the runtime packages and the
  development tools, every pinned package with its hash) (the installed `pip-audit`, or, when only uv is present,
  `uvx --from pip-audit==<PIP_AUDIT_VERSION> pip-audit`: 265, code review TOOL-01, never the newest one unattended);
- UI: `npm audit --json` in `ui/` (the pinned `package-lock.json`);
- runtime (158, review item C7 of 153): the latest patch release of the running Python's version line, from the public
  release list of endoflife.date (only the version line, e.g. 3.12, is in the address). uv's own download list is not
  enough: it is built into uv, so an older uv offers an older patch (on 2026-10-16 uv 0.11.2 offered 3.12.13 while
  3.12.15 was out). A runtime behind its latest patch is a notice, not a failure.

The result goes to `runs/deps-audit.json` (not in git). The start-up check reports its age and findings, the System
page shows it, and the scheduled daily backup refreshes it when it is older than `MAX_AGE_DAYS` (`refresh_if_stale`).
A missing tool or network error is recorded as a failed audit, never raised: the audit must not stop a backup.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from jav.core.config import PROJECT_ROOT, RUNS_DIR
from jav.core.clock import utc_now as _now

STATUS_PATH = RUNS_DIR / "deps-audit.json"  # 265 (code review TOOL-17): the data folder's, not the program's
MAX_AGE_DAYS = 7
TIMEOUT_S = 600
RELEASES_URL = "https://endoflife.date/api/v1/products/python/releases/{line}"  # 158: the runtime's version line
FETCH_TIMEOUT_S = 20
PARTS = ("python", "npm", "runtime")


@dataclass(frozen=True)
class Finding:
    ecosystem: str  # "python" | "npm"
    package: str
    version: str
    advisory: str
    severity: str | None = None
    fix: str | None = None


PIP_AUDIT_VERSION = "2.10.0"  # 265 (code review TOOL-01): the version uvx runs; raised by hand, after a look at it


def _pip_audit_cmd() -> list[str] | None:
    exe = shutil.which("pip-audit")
    if exe:
        return [exe]
    uvx = shutil.which("uvx")
    return [uvx, "--from", f"pip-audit=={PIP_AUDIT_VERSION}", "pip-audit"] if uvx else None


def clean_env() -> dict[str, str]:
    """265 (code review TOOL-01): the audit tools' environment: this process's without the provider keys and any
    variable whose name says it holds a secret (`config.ENV_SECRET_NAME`); they query public databases only."""
    from jav.core import providers
    from jav.core.config import ENV_SECRET_NAME

    drop = set(providers.key_variables())  # 302 (T-estimate-uto-288): every provider's key, from the registry
    return {k: v for k, v in os.environ.items() if k not in drop and not ENV_SECRET_NAME.search(k)} | {
        "PYTHONIOENCODING": "utf-8"}


def _run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=TIMEOUT_S, env=clean_env())


def parse_pip_audit(report: dict[str, Any]) -> tuple[int, list[Finding]]:
    """(number of packages checked, findings) from `pip-audit --format json`."""
    deps = report.get("dependencies") or []
    found = [Finding("python", d["name"], d.get("version", ""), v.get("id", "?"), None, ", ".join(v.get("fix_versions") or []) or None)
             for d in deps for v in d.get("vulns") or []]
    return len(deps), found


def parse_npm_audit(report: dict[str, Any]) -> tuple[int, list[Finding]]:
    """(number of packages checked, findings) from `npm audit --json` (report version 2)."""
    total = int(((report.get("metadata") or {}).get("dependencies") or {}).get("total") or 0)
    found = []
    for name, v in (report.get("vulnerabilities") or {}).items():
        via = [x for x in v.get("via") or [] if isinstance(x, dict)]
        advisory = ", ".join(sorted({str(x.get("url") or x.get("source") or x.get("title") or "?") for x in via})) or "via dependency"
        fix = v.get("fixAvailable")
        found.append(Finding("npm", name, str(v.get("range") or ""), advisory, v.get("severity"),
                             "available" if fix else None))
    return total, found


def _python(root: Path) -> dict[str, Any]:
    cmd = _pip_audit_cmd()
    if cmd is None:
        return {"ok": False, "error": "pip-audit not found (install it, or install uv for uvx)"}
    try:
        proc = _run([*cmd, "-r", "requirements-dev.lock", "--no-deps", "--format", "json", "--progress-spinner", "off"], root)
        count, found = parse_pip_audit(json.loads(proc.stdout or "{}"))
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    if count == 0:
        return {"ok": False, "error": (proc.stderr or "no report").strip().splitlines()[-1][:200]}
    return {"ok": True, "packages": count, "findings": [f.__dict__ for f in found]}


def _npm(root: Path) -> dict[str, Any]:
    npm = shutil.which("npm")
    ui = root / "ui"
    if npm is None or not (ui / "package-lock.json").is_file():
        return {"ok": False, "error": "npm or ui/package-lock.json not found"}
    try:
        proc = _run([npm, "audit", "--json"], ui)
        count, found = parse_npm_audit(json.loads(proc.stdout or "{}"))
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    if count == 0:
        return {"ok": False, "error": (proc.stderr or "no report").strip().splitlines()[-1][:200] if proc.stderr else "empty report"}
    return {"ok": True, "packages": count, "findings": [f.__dict__ for f in found]}


def _fetch_json(url: str) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "jav-deps-audit"})
    with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as res:  # a fixed https address
        return json.loads(res.read().decode("utf-8"))


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(p) for p in text.split(".") if p.isdigit())


def parse_runtime(report: dict[str, Any], running: str) -> dict[str, Any]:
    """158: the running Python against the latest patch of its version line, from the release list's answer."""
    result = report["result"]
    latest = result["latest"]
    return {"ok": True, "running": running, "latest": latest["name"], "latest_date": latest.get("date"),
            "outdated": _version(latest["name"]) > _version(running), "maintained": result.get("isMaintained"),
            "eol_from": result.get("eolFrom")}


def _runtime() -> dict[str, Any]:
    running = platform.python_version()
    line = ".".join(running.split(".")[:2])
    try:
        return parse_runtime(_fetch_json(RELEASES_URL.format(line=line)), running)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"ok": False, "running": running, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}


def run(root: Path = PROJECT_ROOT, *, status_path: Path | None = None) -> dict[str, Any]:
    """Runs the audits and writes the status file; returns the status."""
    status = {"checked_at": _now().isoformat(timespec="seconds"), "python": _python(root), "npm": _npm(root),
              "runtime": _runtime()}
    path = status_path or STATUS_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(status, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    return status


def status(*, status_path: Path | None = None, now: datetime | None = None) -> dict[str, Any] | None:
    """The last audit with its age and a verdict, or None if there has been none."""
    path = status_path or STATUS_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        checked = datetime.fromisoformat(data["checked_at"])
    except (OSError, ValueError, KeyError):
        return None
    age = ((now or _now()) - checked).total_seconds() / 86400
    findings = [f for part in ("python", "npm") for f in (data.get(part) or {}).get("findings") or []]
    # 158: an audit written before the runtime check has no `runtime` part: nothing to report about it
    errors = [f"{part}: {data[part].get('error', '?')}" for part in PARTS
              if part in data and not (data.get(part) or {}).get("ok")]
    errors += [f"{part}: missing" for part in ("python", "npm") if part not in data]
    return {**data, "age_days": round(age, 1), "stale": age > MAX_AGE_DAYS, "finding_count": len(findings), "errors": errors,
            "runtime_outdated": bool((data.get("runtime") or {}).get("outdated"))}


def refresh_if_stale(root: Path = PROJECT_ROOT, *, status_path: Path | None = None) -> dict[str, Any] | None:
    """For the scheduled daily backup: runs the audit only if the last one is missing, stale or failed."""
    current = status(status_path=status_path)
    if current is not None and not current["stale"] and not current["errors"]:
        return None
    return run(root, status_path=status_path)


def verdict(current: dict[str, Any] | None) -> tuple[bool, str]:
    """(passes, one line) for the start-up check: a finding fails; a missing, stale or failed audit is only a notice."""
    if current is None:
        return True, "no audit yet (python -m jav.cli deps-audit)"
    line = (f"{current['checked_at'][:10]} ({current['age_days']:g} days ago): {current['finding_count']} known vulnerabilities"
            f" in {(current.get('python') or {}).get('packages', 0)} Python and {(current.get('npm') or {}).get('packages', 0)} UI packages")
    if current.get("runtime_outdated"):
        rt = current["runtime"]
        line += f"; Python {rt['running']} is behind the latest patch of its line, {rt['latest']} ({rt.get('latest_date') or '?'})"
    if current["errors"]:
        line += f"; incomplete: {'; '.join(current['errors'])}"
    if current["stale"]:
        line += f"; older than {MAX_AGE_DAYS} days (python -m jav.cli deps-audit)"
    return current["finding_count"] == 0, line
