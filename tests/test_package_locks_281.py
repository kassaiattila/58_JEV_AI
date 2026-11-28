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
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\;]+)")
_HASH = re.compile(r"--hash=(sha256:[0-9a-f]{64})")


def _name(raw: str) -> str:
    return re.sub(r"[-_.]+", "-", raw).lower()


def _lock(name: str) -> dict[str, tuple[str, frozenset[str]]]:
    """Each pinned package: its version and its hashes."""
    pins: dict[str, tuple[str, frozenset[str]]] = {}
    current = None
    for line in (ROOT / name).read_text(encoding="utf-8").splitlines():
        found = _PIN.match(line)
        if found:
            current = _name(found.group(1))
            pins[current] = (found.group(2), frozenset())
        elif current and (hashes := _HASH.findall(line)):
            version, known = pins[current]
            pins[current] = (version, known | set(hashes))
    return pins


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
