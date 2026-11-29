"""153 (review C1, C3): a crafted bank statement file does not keep the service busy, and an oversized one is refused
before it is read.

The review of 2026-10-13 sent a 20 KB camt.053 file with a 20,000-digit amount and a 40 KB CIB text file with long runs
of spaces to an isolated copy of the service: each kept it busy for 13-18 s (a health check waited as long), because
the statement patterns backtrack and the reading after the isolated helper's parse runs in the service. A 1 GB file was
read whole before its size was checked. Synthetic inputs only.

167 (review T-4): the times are compared, not bounded. An absolute limit fails on a busy machine; a backtracking pattern
grows with a power of the input's length, so the time on an input eight times longer than another tells it apart from
bounded work on any machine.
"""

from __future__ import annotations

import json
import re
import timeit
from decimal import Decimal
from collections.abc import Callable
from pathlib import Path

import pytest

from jav.domains.finance import statement_camt as camt, statement_common as common, statement_table as st
from jav.domains.finance import statement_tabular as tabular

ROOT = Path(__file__).resolve().parents[1]
PROFILES = {p["name"]: p for p in
            json.loads((ROOT / "configs" / "statement_tables.json").read_text(encoding="utf-8"))["profiles"]}
FACTOR = 8  # the longer input is this many times the shorter one
SLACK = 3  # linear work takes about FACTOR times as long; a quadratic pattern FACTOR ** 2 (64) times


def _seconds(fn: Callable[[], object]) -> float:
    """The best of five timings of `fn`, repeated until a timing reaches 10 ms (the clock's resolution is too coarse
    for a single microsecond call, and a window of a few milliseconds can fall wholly inside a burst of another
    process's work)."""
    number = 1
    while True:
        best = min(timeit.repeat(fn, number=number, repeat=5))
        if best >= 0.01 or number >= 100_000:
            return best / number
        number *= 10


def _grows_at_most_linearly(run: Callable[[object], object], make: Callable[[int], object], size: int) -> None:
    """281: each input is timed twice, in turn, and the better time counts. In the full suite, a burst of work in a
    neighbouring test process slowed only the short timing, so quadratic work once passed for linear
    (`test_the_growth_check_tells_quadratic_work_from_linear_work`, twice on one head); a burst during the long timing
    would fail a linear check the same way."""
    short, long = make(size), make(size * FACTOR)
    small = _seconds(lambda: run(short))
    big = _seconds(lambda: run(long))
    small = min(small, _seconds(lambda: run(short)))
    big = min(big, _seconds(lambda: run(long)))
    assert big <= SLACK * FACTOR * small, f"size {size}: {small:.6f} s, size {size * FACTOR}: {big:.6f} s"


@pytest.mark.parametrize("timings, quadratic", [
    ((0.03, 0.64, 0.01, 0.64), True),  # a burst slowed the first short timing: still quadratic (64 times)
    ((0.01, 0.30, 0.01, 0.08), False),  # a burst slowed the first long timing: still linear (8 times)
])
def test_the_growth_check_keeps_the_better_of_two_timings(monkeypatch, timings, quadratic) -> None:
    """The stage review of 281 (tests lens): the second timings decide, so a burst in either first timing changes
    nothing; without them the first case passes for linear and the second fails."""
    given = iter(timings)
    monkeypatch.setitem(globals(), "_seconds", lambda fn: next(given))
    if quadratic:
        with pytest.raises(AssertionError, match="size 200"):
            _grows_at_most_linearly(lambda text: text, lambda n: "1" * n, 200)
    else:
        _grows_at_most_linearly(lambda text: text, lambda n: "1" * n, 200)


def test_the_growth_check_tells_quadratic_work_from_linear_work():
    def quadratic(text: str) -> int:  # compares every character with every earlier one
        return sum(1 for i in range(len(text)) for j in range(i) if text[i] == text[j])

    with pytest.raises(AssertionError, match="size 200"):
        _grows_at_most_linearly(quadratic, lambda n: "1" * n, 200)
    _grows_at_most_linearly(lambda text: sum(1 for c in text if c == "1"), lambda n: "1" * n, 200)


def test_an_endless_xml_amount_is_refused_at_once():
    assert camt._xml_amount("1" * 20_000 + "x") is None
    assert camt._xml_amount("1" * 20_000) is None  # longer than any amount
    _grows_at_most_linearly(camt._xml_amount, lambda n: "1" * n + "x", 2_500)
    assert [camt._xml_amount(v) for v in ("7291.00", ".00", "-12.5", "12.")] == [Decimal("7291.00"), Decimal("0.00"),
                                                                                Decimal("-12.50"), None]


def test_the_erste_rate_pattern_reads_a_rate_and_not_an_endless_number():
    rate = re.compile(PROFILES["camt053"]["banks"]["GIBAHUHB"]["details"]["rate"])
    assert rate.search("1" * 20_000 + "x") is None
    _grows_at_most_linearly(rate.search, lambda n: "1" * n + "x", 2_500)
    assert rate.search("Tr.összeg - árfolyam: 20.00 USD 365.12 HUF/USD")["rate"] == "365.12 HUF/USD"


def test_long_lines_and_space_runs_are_bounded_before_the_patterns():
    lines, repairs = common._bounded(["2026.05.10. TRANSFER" + " " * 30_000 + "1.000,00   5.000,00", "x" * (common.LINE_MAX + 1), "ok"])
    assert lines == ["2026.05.10. TRANSFER  1.000,00  5.000,00", "ok"]
    assert repairs == [f"1 line(s) over {common.LINE_MAX} characters left out"]


def test_a_text_statement_full_of_space_runs_is_read_in_bounded_time():
    line_re = re.compile(PROFILES["cib_text_hu"]["line"])

    def crafted(words: int) -> list[str]:  # each line a near miss of the line pattern
        lines, _ = common._bounded(["2026.05.10. " + "A " * words + " " * 40 + "x"] * 2_000)
        assert len(lines) == 2_000  # nothing left out: the pattern sees every line
        return lines

    _grows_at_most_linearly(lambda lines: [line_re.match(ln) for ln in lines], crafted, 112)  # 112 and 896 words


def test_an_oversized_file_is_refused_before_it_is_read(tmp_path, monkeypatch):
    big = tmp_path / "statement.xlsx"
    with big.open("wb") as f:
        f.truncate(st._conf()["limits"]["max_bytes"] + 1)  # a sparse file: nothing to write
    monkeypatch.setattr(Path, "read_bytes", lambda self: pytest.fail("the file was read before its size was checked"))
    with pytest.raises(st.StatementTableError, match="size limit"):
        st._read_file(big)
    text = tmp_path / "statement.txt"
    with text.open("wb") as f:
        f.truncate(st._conf()["limits"]["max_bytes"] + 1)
    with pytest.raises(st.StatementTableError, match="size limit"):
        st._read_file(text)


def test_a_csv_of_empty_cells_stops_at_the_cell_limit():
    limits = {**st._conf()["limits"], "max_cells": 1_000}
    with pytest.raises(st.StatementTableError, match="cell limit"):
        tabular._csv_rows(b"," * 5_000, limits)
    assert tabular._csv_rows(b"a;b\n1;2\n", limits) == [["a", "b"], ["1", "2"]]
