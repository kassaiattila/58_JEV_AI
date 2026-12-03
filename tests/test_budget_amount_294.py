"""294: a paid budget is an amount of 0 USD or more. Every budget option of the commands refuses another one by name
before the command starts, and the call log's budget opening refuses it before anything is read or compared (a NaN
budget with an overall budget set stopped with an unhandled error, and without one it was stored). No stand-ins for
the command or the opening. Invented amounts; no AI.
"""

from __future__ import annotations

import argparse
from decimal import Decimal

import pytest

from jav.cli import main
from jav.cli import cli_options
from jav.cli.cli_options import usd_arg
from jav.core import calls, overall_budget, store

BAD = ["NaN", "nan", "Infinity", "-inf", "-0.01", "abc", "", "12,5"]


def _budgets() -> list:
    with store.connect() as c:
        return c.execute("SELECT scope, provider, limit_usd FROM budgets").fetchall()


@pytest.mark.parametrize("good", ["0", "0.05", "1", ".5", "+1", Decimal("2.5"), 3, 0.5])
def test_an_amount_of_0_or_more_is_a_budget(good) -> None:
    assert calls.budget_amount(good) == Decimal(str(good))


@pytest.mark.parametrize("bad", BAD + [float("nan")])
def test_anything_else_is_refused_by_name(bad) -> None:
    with pytest.raises(calls.BudgetAmountInvalid, match="a budget must be an amount of 0 USD or more"):
        calls.budget_amount(bad)


@pytest.mark.parametrize("overall", [None, "1"], ids=["no-overall-budget", "an-overall-budget"])
@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-1"])
def test_opening_a_budget_refuses_it_and_opens_nothing(bad, overall) -> None:
    with store.connect(store.STORE_PATH):
        pass
    if overall:
        overall_budget.set_total("jev", overall, note="invented", actor="Owner")
    for opening in (lambda: calls.set_budget("cli-invented", "jev", bad),
                    lambda: calls.ensure_budget("cli-invented", "jev", bad),
                    lambda: calls.within_overall({"jev": bad})):
        with pytest.raises(calls.BudgetAmountInvalid):
            opening()
    assert _budgets() == []


def test_raising_an_open_budget_to_nan_is_refused_and_keeps_it() -> None:
    with store.connect(store.STORE_PATH):
        pass
    overall_budget.set_total("jev", "1", note="invented", actor="Owner")
    calls.set_budget("cli-invented", "jev", Decimal("0.10"))
    with pytest.raises(calls.BudgetAmountInvalid):
        calls.set_budget("cli-invented", "jev", "NaN")
    assert [(r["provider"], Decimal(r["limit_usd"])) for r in _budgets()] == [("jev", Decimal("0.10"))]


@pytest.mark.parametrize("bad", BAD)
def test_the_option_type_refuses_it(bad) -> None:
    with pytest.raises(argparse.ArgumentTypeError, match="a budget must be an amount of 0 USD or more"):
        usd_arg(bad)
    assert usd_arg("0.05") == "0.05"  # the text is kept as given


@pytest.mark.parametrize("argv", [
    ["measure", "reconcile:credit_kinds", "--jev-budget-usd", "NaN"],
    ["rule-propose", "doc@1", "--pdf", "invented.pdf", "--maker", "Owner", "--budget-usd", "-1"],
    ["rule-proposals-recheck", "rpr-invented", "--jev-budget-usd", "Infinity"],
    ["ocr", "invented.pdf", "--engine", "azure_di", "--azure-budget-usd", "NaN"],
    ["reconcile-ai", "wp-invented", "--budget-usd", "NaN"],
])
def test_every_budget_option_of_the_commands_refuses_it(argv, capsys) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(argv)
    assert stopped.value.code == 2
    assert "a budget must be an amount of 0 USD or more" in capsys.readouterr().err


def test_one_that_comes_in_past_the_option_is_said_not_a_traceback(capsys, monkeypatch) -> None:
    from jav.evals import goldens

    def opened(*args, **kwargs):
        calls.set_budget("cli-invented", "jev", "NaN")

    monkeypatch.setattr(goldens, "measure_round", opened)
    assert main(["measure", "reconcile:credit_kinds"]) == 2
    assert capsys.readouterr().out.strip() == "Refused: a budget must be an amount of 0 USD or more: NaN."


@pytest.mark.parametrize(("engine", "argv", "checked"), [
    ("jev", ["rule-propose", "doc@1", "--pdf", "invented.pdf", "--maker", "Owner", "--verify"], "JEV"),
    ("decisions", ["rule-propose", "doc@1", "--pdf", "invented.pdf", "--maker", "Owner", "--verify"], "OpenAI"),
    ("gpt", ["rule-propose", "doc@1", "--pdf", "invented.pdf", "--maker", "Owner", "--verify"], "JEV"),
    ("decisions", ["rule-proposals-recheck", "rpr-invented"], "OpenAI"),
    ("gpt", ["rule-proposals-recheck", "rpr-invented"], "JEV"),  # no judging engine: the request's JEV cap
])
def test_a_rule_proposal_s_judgement_budget_is_checked_against_the_budget_its_engine_spends(engine, argv, checked,
                                                                                            capsys, monkeypatch) -> None:
    from jav.app import app_settings
    from jav.cli import maintenance_cli

    with store.connect(store.STORE_PATH):
        pass
    app_settings.save_engine_default(engine, actor="tester")
    overall_budget.set_total("openai", "0.10", note="invented", actor="Owner")
    overall_budget.set_total("jev", "1", note="invented", actor="Owner")
    for name in ("cmd_rule_propose", "cmd_rule_proposals_recheck"):
        monkeypatch.setattr(maintenance_cli, name, lambda args: 0)
    code = main(argv + ["--jev-budget-usd", "0.50"])
    out = capsys.readouterr().out
    assert f"left for {checked}" in out
    assert code == (2 if checked == "OpenAI" else 0)  # 0.50 fits JEV's 1 USD, not OpenAI's 0.10


def test_two_options_of_one_budget_add_up(capsys, monkeypatch) -> None:
    from jav.app import app_settings
    from jav.cli import maintenance_cli

    with store.connect(store.STORE_PATH):
        pass
    app_settings.save_engine_default("decisions", actor="tester")
    overall_budget.set_total("openai", "0.10", note="invented", actor="Owner")
    monkeypatch.setattr(maintenance_cli, "cmd_rule_propose", lambda args: 0)
    argv = ["rule-propose", "doc@1", "--pdf", "invented.pdf", "--maker", "Owner", "--verify"]
    assert main(argv + ["--budget-usd", "0.06", "--jev-budget-usd", "0.06"]) == 2  # 0.12 together, 0.10 left
    assert "is more than the 0.100000 USD left" in capsys.readouterr().out


def test_two_options_naming_one_provider_add_up_at_the_entry() -> None:
    from jav.cli.cli_options import given_budgets

    args = argparse.Namespace(jev_budget_usd="0.06", budget_usd="0.06", azure_budget_usd=None,
                              jev_budget_usd_of=lambda a: "openai")
    assert given_budgets(args) == {"openai": Decimal("0.12")}


@pytest.mark.parametrize("raw", ["abc", "NaN", "Infinity", "-1"])
def test_the_entry_refuses_one_that_comes_in_past_the_option(raw) -> None:
    with pytest.raises(calls.BudgetAmountInvalid):
        cli_options.given_budgets(argparse.Namespace(jev_budget_usd=raw, budget_usd=None, azure_budget_usd=None))


@pytest.mark.parametrize("raw", ["-1", "abc"])
def test_the_command_entry_says_one_that_comes_in_past_the_option(raw, capsys, monkeypatch) -> None:
    from jav.evals import goldens

    monkeypatch.setattr(calls, "usd_option", lambda value: value)  # as if an option had no type
    monkeypatch.setattr(goldens, "measure_round", lambda *a, **kw: pytest.fail("the round must not start"))
    assert main(["measure", "reconcile:credit_kinds", "--budget-usd", raw]) == 2
    assert capsys.readouterr().out.strip() == f"Refused: a budget must be an amount of 0 USD or more: {raw}."


def _parser_actions() -> list[tuple[str, argparse.Action]]:
    import importlib

    from jav.app import registrations
    from jav.cli import command_modules

    registrations.load_all()
    ap = argparse.ArgumentParser(prog="jav")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in command_modules():
        importlib.import_module(name).register(sub)
    return [(command, action) for command, parser in sub.choices.items() for action in parser._actions]


def test_every_budget_option_of_every_command_is_typed() -> None:
    budget_options = [(command, a) for command, a in _parser_actions()
                      if a.dest in ("jev_budget_usd", "budget_usd", "azure_budget_usd")]
    assert len({command for command, _ in budget_options}) >= 10  # the walk found the paid commands
    assert [(command, a.dest) for command, a in budget_options if a.type is not usd_arg] == []


AMOUNT, PROVIDER_USD = "a budget must be an amount of 0 USD or more", "give a limit as PROVIDER=USD"


@pytest.mark.parametrize(("module", "argv", "said"), [
    ("jav.evals.extract_cases", ["cases.json", "--arm", "S", "--budget-usd", "NaN"], AMOUNT),
    ("jav.evals.extract_cases", ["cases.json", "--arm", "G", "--budget-usd", "0.1", "--jev-budget-usd", "-1"], AMOUNT),
    ("jav.evals.document_injection_probe", ["--budget-usd", "jev=NaN"], AMOUNT),
    ("jav.evals.document_injection_probe", ["--budget-usd", "jev"], PROVIDER_USD),
    ("jav.evals.document_injection_probe", ["--budget-usd", "=0.1"], PROVIDER_USD),
    ("smoke_test", ["--jev-budget-usd", "Infinity"], AMOUNT),
])
def test_the_stand_alone_tools_refuse_it_before_they_start(module, argv, said, capsys) -> None:
    import importlib

    tool = importlib.import_module(module)
    with pytest.raises(SystemExit) as stopped:
        (tool._main if hasattr(tool, "_main") else tool.main)(argv)
    assert stopped.value.code == 2
    assert said in capsys.readouterr().err



def test_the_probe_keeps_a_valid_limit(capsys) -> None:
    from jav.evals import document_injection_probe as probe

    assert probe._provider_budget("jev=0.05") == "jev=0.05"
    assert probe._main(["--budget-usd", "jev=0.05", "--budget-usd", "openai=0.1"]) == 0  # a plan only, nothing sent
    assert "hard limit: {'jev': Decimal('0.05'), 'openai': Decimal('0.1')}" in capsys.readouterr().out


def test_the_smoke_test_keeps_a_valid_budget(capsys, monkeypatch) -> None:
    import smoke_test
    from jav.core.config import MissingAPIKeyError

    def no_key():
        raise MissingAPIKeyError("invented: no key here")

    assert smoke_test._usd("0.05") == "0.05"
    monkeypatch.setattr(smoke_test, "get_api_key", no_key)
    assert smoke_test.main(["--jev-budget-usd", "0.05"]) == 1  # past the option: stopped by the missing key
    assert "[ERROR] invented: no key here" in capsys.readouterr().out
