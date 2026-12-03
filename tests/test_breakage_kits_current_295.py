"""295 (T-elavult-rontassorok): every line of every breakage kit of the repository is still in its file exactly once.

Plain-language summary: a kit whose line the code moved away from cannot be run again (the runner refuses the whole
kit), so a change that moves a kit's line retargets it in the same commit; this test and the start-up check's line say
which. It lives in a file of its own that no kit names: under any breakage the breakage's own line is gone from its file,
so this test would fail for every breakage and make each look caught (review F2).
"""

from __future__ import annotations

from jav.core.config import PROJECT_ROOT
from jav.devtools import preflight


def test_every_kit_of_the_repository_has_its_lines_in_place() -> None:
    ok, said = preflight.breakage_kits_status(PROJECT_ROOT)
    assert ok, said
