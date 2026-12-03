"""289 (S2): the overall budget's commands, and a paid command refused before it starts when its budget is above what
is left. Invented amounts and stores; no AI."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from decimal import Decimal

import pytest

from jav.cli import main
from jav.cli.cli_options import under_budget, within_overall
from jav.core import calls, overall_budget, store


def test_the_status_says_what_is_not_set(capsys) -> None:
    assert main(["budget"]) == 0
    out = capsys.readouterr().out
    assert "OpenAI (openai): overall budget not set" in out and "JEV (jev): overall budget not set" in out
    assert "left:" not in out


def test_setting_and_correcting_it(capsys) -> None:
    assert main(["budget-set", "openai", "20", "--note", "an invented amount", "--actor", "Owner"]) == 0
    assert "overall budget 20.000000 USD (version 1)" in capsys.readouterr().out
    assert main(["budget-correct", "openai", "0.5", "--note", "a deleted copy", "--actor", "Owner"]) == 0
    out = capsys.readouterr().out
    assert "0.500000 USD by correction" in out and "left: 19.500000 USD" in out
    assert main(["budget", "--json"]) == 0
    rows = {r["budget"]: r for r in json.loads(capsys.readouterr().out)["budgets"]}
    assert rows["openai"]["left_usd"] == "19.5" and rows["jev"]["total_usd"] is None


@pytest.mark.parametrize("argv", [["budget-set", "openai", "-1", "--note", "x", "--actor", "Owner"],
                                  ["budget-set", "gemini", "1", "--note", "x", "--actor", "Owner"],
                                  ["budget-correct", "jev", "0", "--note", "x", "--actor", "Owner"]])
def test_a_wrong_change_is_refused(argv, capsys) -> None:
    assert main(argv) == 2
    assert capsys.readouterr().out.startswith("Refused: ")


def test_other_stores_are_read_once(tmp_path, capsys) -> None:
    with store.connect(store.STORE_PATH):
        pass
    copy = tmp_path / "runs" / "copy.sqlite"
    copy.parent.mkdir()
    with closing(sqlite3.connect(str(store.STORE_PATH))) as s, closing(sqlite3.connect(str(copy))) as d:
        s.backup(d)
    with closing(sqlite3.connect(str(copy))) as c, c:
        c.execute("INSERT INTO invocations(run_id, step_id, attempt, provider, status, max_cost_usd, cost_usd, cost_known,"
                  " created_at) VALUES ('m','s',1,'openai','succeeded','1','0.4',1,'2026-12-02T10:00:00+00:00')")
    assert main(["budget-import", str(tmp_path), str(tmp_path / "typo")]) == 0
    out = capsys.readouterr().out
    assert "Stores read: 1; added as spent elsewhere: openai 0.400000 USD; held for calls of unknown cost: nothing new" in out
    assert "backups left out (copies of the work store): 0" in out and f"skipped: {tmp_path / 'typo'}: no such" in out
    assert "estimate stores left out (stand-in costs): 0" in out  # 290: a free estimate's costs are no money spent
    assert main(["budget-import", str(tmp_path)]) == 0
    assert "added as spent elsewhere: nothing new" in capsys.readouterr().out


def test_a_paid_command_says_what_is_left_and_refuses_more(capsys) -> None:
    overall_budget.set_total("jev", "0.20", note="invented", actor="Owner")
    assert within_overall({"jev": Decimal("0.10"), "openai": Decimal("5")})  # OpenAI: none set, and it says so
    out = capsys.readouterr().out
    assert "Overall budget: 0.200000 USD left for JEV" in out
    assert f"Overall budget: none applies to OpenAI (work store {store.STORE_PATH}); only this command's own" in out
    assert not within_overall({"jev": Decimal("0.30")})
    assert "Refused: the JEV budget of 0.30 USD is more than the 0.200000 USD left" in capsys.readouterr().out
    with pytest.raises(calls.OverallBudgetExceeded):  # the call log refuses it too, where the budget opens
        with under_budget(argparse.Namespace(jev_budget_usd="0.30", budget_usd=None), "invented"):
            pytest.fail("the command must not start")
    with under_budget(argparse.Namespace(jev_budget_usd="0.10", budget_usd=None), "invented"):
        assert calls.left(calls.current().budget_scope, "jev") == Decimal("0.10")


def test_a_paid_measurement_round_is_refused_before_it_starts(capsys, monkeypatch) -> None:
    from jav.evals import goldens

    overall_budget.set_total("openai", "0.10", note="invented", actor="Owner")
    monkeypatch.setattr(goldens, "measure_round", lambda *a, **kw: pytest.fail("the round must not start"))
    assert main(["measure", "reconcile:credit_kinds", "--budget-usd", "0.50"]) == 2
    assert "Refused: the OpenAI budget of 0.50 USD is more than the 0.100000 USD left" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [["measure", "reconcile:credit_kinds", "--budget-usd", "0.50"],
                                  ["measure", "reconcile:credit_kinds", "--jev-budget-usd", "0.50"],
                                  ["ocr", "invented.pdf", "--engine", "azure_di", "--azure-budget-usd", "0.50"]])
def test_every_paid_command_is_checked_where_the_command_line_starts_it(argv, capsys, monkeypatch) -> None:
    from jav.cli import maintenance_cli
    from jav.evals import goldens

    overall_budget.set_total("openai", "0.10", note="invented", actor="Owner")
    overall_budget.set_total("jev", "0.10", note="invented", actor="Owner")
    monkeypatch.setattr(goldens, "measure_round", lambda *a, **kw: pytest.fail("the round must not start"))
    monkeypatch.setattr(maintenance_cli, "cmd_ocr", lambda args: pytest.fail("the command must not start"))
    if "azure_di" in argv:  # no overall budget for Azure: said, with the store read, and the command runs
        monkeypatch.setattr(maintenance_cli, "cmd_ocr", lambda args: 0)
        assert main(argv) == 0
        assert f"Overall budget: none applies to Azure DI (work store {store.STORE_PATH})" in capsys.readouterr().out
        return
    assert main(argv) == 2
    assert "is more than the 0.100000 USD left" in capsys.readouterr().out


def test_a_refusal_inside_a_command_is_said_not_a_traceback(capsys, monkeypatch) -> None:
    from jav.evals import goldens

    def refused(*args, **kwargs):
        raise calls.OverallBudgetExceeded("the JEV budget of 1 USD is more than the 0 USD left of the overall budget")

    monkeypatch.setattr(goldens, "measure_round", refused)
    assert main(["measure", "reconcile:credit_kinds"]) == 2
    assert capsys.readouterr().out.strip() == ("Refused: the JEV budget of 1 USD is more than the 0 USD left of the "
                                               "overall budget (python -m jav.cli budget).")


def test_an_import_that_reads_nothing_is_no_success(tmp_path, capsys) -> None:
    with store.connect(store.STORE_PATH):
        pass
    assert main(["budget-import", str(tmp_path / "typo")]) == 1
    assert "skipped: " in capsys.readouterr().out


@pytest.mark.parametrize(("engine", "checked"), [(None, "JEV"), ("gpt", "OpenAI")])
def test_detect_golden_s_budget_is_checked_against_the_answering_engine_s(engine, checked, capsys, monkeypatch) -> None:
    from jav.cli import measure_cli

    overall_budget.set_total("openai", "0.10", note="invented", actor="Owner")
    overall_budget.set_total("jev", "1", note="invented", actor="Owner")
    monkeypatch.setattr(measure_cli, "cmd_detect_golden", lambda args: 0)
    argv = ["detect-golden", "--budget-usd", "0.50"] + (["--engine", engine] if engine else [])
    assert main(argv) == (0 if checked == "JEV" else 2)
    out = capsys.readouterr().out
    assert f"left for {checked}" in out and ("left for OpenAI" not in out if checked == "JEV" else True)


def test_a_budget_that_is_not_a_number_is_refused_by_the_option(capsys, tmp_path) -> None:
    pdf = tmp_path / "invented.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    with pytest.raises(SystemExit) as stopped:  # 294: the option's own type, before the command starts
        main(["ocr", str(pdf), "--engine", "azure_di", "--azure-budget-usd", "abc"])
    assert stopped.value.code == 2
    assert "a budget must be an amount of 0 USD or more: abc" in capsys.readouterr().err


def test_an_import_of_a_folder_without_stores_is_no_success(tmp_path, capsys) -> None:
    with store.connect(store.STORE_PATH):
        pass
    (tmp_path / "empty").mkdir()
    assert main(["budget-import", str(tmp_path / "empty")]) == 1
    assert "Stores read: 0" in capsys.readouterr().out


@pytest.mark.parametrize("refusal", ["overall", "amount"])  # 294: an amount that is no budget too
@pytest.mark.parametrize("module", ["jav.evals.extract_cases", "jav.evals.document_injection_probe"])
def test_the_stand_alone_paid_tools_say_a_refusal(module, refusal, capsys, monkeypatch) -> None:
    import importlib

    tool = importlib.import_module(module)

    def refused(argv=None):
        if refusal == "amount":
            calls.budget_amount("-1")
        raise calls.OverallBudgetExceeded("the JEV budget of 1 USD is more than the 0 USD left of the overall budget")

    monkeypatch.setattr(tool, "_main", refused)
    assert tool.main([]) == 2
    expected = ("Refused: a budget must be an amount of 0 USD or more: -1." if refusal == "amount"
                else "Refused: the JEV budget of 1 USD")
    assert capsys.readouterr().out.startswith(expected)


@pytest.mark.parametrize("raw", ["NaN", "Infinity"])
def test_a_budget_that_is_no_finite_amount_is_refused_by_the_option(raw, capsys, monkeypatch) -> None:
    from jav.evals import goldens

    overall_budget.set_total("openai", "1", note="invented", actor="Owner")
    monkeypatch.setattr(goldens, "measure_round", lambda *a, **kw: pytest.fail("the round must not start"))
    with pytest.raises(SystemExit) as stopped:  # 294: refused by name before anything starts, no traceback
        main(["measure", "reconcile:credit_kinds", "--budget-usd", raw])
    assert stopped.value.code == 2
    assert f"a budget must be an amount of 0 USD or more: {raw}" in capsys.readouterr().err

