"""281: the package lists and their two locks agree.

A machine that only runs the service installs `requirements.lock`, while the dependency audit reads only
`requirements-dev.lock`: a runtime lock left behind (a vulnerable version, other hashes) would pass both the audit and
every other test. Offline: the files are only read.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s\\;]+)")
_HASH = re.compile(r"--hash=(sha256:[0-9a-f]{64})")


def _name(raw: str) -> str:
    return re.sub(r"[-_.]+", "-", raw).lower()


def _pins(text: str) -> dict[str, tuple[str, frozenset[str]]]:
    """Each pinned package of a lock text: its version and its hashes. A line at the margin that is no pin raises
    `ValueError`: read past, it would drop its package and give that package's hashes to the one before."""
    pins: dict[str, tuple[str, frozenset[str]]] = {}
    current = None
    for number, line in enumerate(text.splitlines(), start=1):
        found = _PIN.match(line)
        if found:
            current = _name(found.group(1))
            pins[current] = (found.group(2), frozenset())
        elif line[:1] not in ("", " ", "\t", "#"):
            raise ValueError(f"line {number} is no pin: {line[:60]!r}")
        elif current and (hashes := _HASH.findall(line)):
            version, known = pins[current]
            pins[current] = (version, known | set(hashes))
    return pins


def _lock(name: str) -> dict[str, tuple[str, frozenset[str]]]:
    return _pins((ROOT / name).read_text(encoding="utf-8"))


def _requirements(name: str) -> list[Requirement]:
    out = []
    for line in (ROOT / name).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line and not line.startswith("-"):
            out.append(Requirement(line))
    return out


RUNTIME, DEV = _lock("requirements.lock"), _lock("requirements-dev.lock")


def test_both_locks_pin_every_package_with_hashes() -> None:
    assert RUNTIME and DEV
    assert not [n for n, (_, hashes) in {**RUNTIME, **DEV}.items() if not hashes]


def test_every_runtime_package_is_pinned_the_same_in_the_development_lock() -> None:
    differ = {n: (RUNTIME[n], DEV.get(n)) for n in RUNTIME if DEV.get(n) != RUNTIME[n]}
    assert not differ


@pytest.mark.parametrize("lists, locks", [("requirements.txt", (RUNTIME, DEV)), ("requirements-dev.txt", (DEV,))])
def test_every_listed_package_is_locked_within_its_bounds(lists, locks) -> None:
    outside = []
    for requirement in _requirements(lists):
        for lock in locks:
            pinned = lock.get(_name(requirement.name))
            if pinned is None or Version(pinned[0]) not in requirement.specifier:
                outside.append((lists, requirement.name, str(requirement.specifier), pinned and pinned[0]))
    assert not outside


def test_the_check_sees_a_lock_below_its_bound() -> None:
    requirement = Requirement("opentelemetry-api>=1.45.2")
    assert Version("1.45.1") not in requirement.specifier and Version("1.45.2") in requirement.specifier


def test_the_lock_reader_gives_each_package_its_own_version_and_hashes() -> None:
    """The stage review (tests lens): the reader itself, on a synthetic lock text, not only the version library."""
    a, b, c = ("sha256:" + ch * 64 for ch in "abc")
    text = "\n".join([
        "# a comment",
        "anyio==4.6.2 \\", f"    --hash={a} \\", f"    --hash={b}", "    # via httpx",
        'Pydantic_Core==2.23.4 ; python_version >= "3.11" \\', f"    --hash={c}",
        "uvicorn[standard]==0.32.0 \\", f"    --hash={a}",
    ])
    assert _pins(text) == {"anyio": ("4.6.2", frozenset({a, b})), "pydantic-core": ("2.23.4", frozenset({c})),
                           "uvicorn": ("0.32.0", frozenset({a}))}
    with pytest.raises(ValueError, match="line 2 is no pin"):
        _pins("\n".join(["anyio==4.6.2 \\", "-e ./local \\", f"    --hash={b}"]))
