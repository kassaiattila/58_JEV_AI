"""297 (T-keret-uto-294): the overall budget's smaller leftovers.

Plain-language summary: the prompt-injection probe accepted a limit for a mistyped provider (every call of a live run
would then be refused); the smoke test ended an overall budget's refusal in a traceback; a run's budget caps had their
own copy of the amount check; the start-up check did not say a daily JEV look that failed before any look had
resolved the moving name; and a rule proposal's recheck, whose engine falls back to the registry's default, was not
told apart from a new run in the budget check. Invented amounts in a temporary store; nothing is sent.
"""

from __future__ import annotations

import argparse
from decimal import Decimal
from pathlib import Path

import pytest

from jav.ai import jev_version
from jav.core import overall_budget, providers, store


@pytest.fixture
def where(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(store, "STORE_PATH", tmp_path / "t.sqlite")
    with store.connect(store.STORE_PATH):
        pass
    return tmp_path


def test_the_probe_refuses_a_limit_for_an_unknown_provider() -> None:
    from jav.evals import document_injection_probe as probe

    with pytest.raises(argparse.ArgumentTypeError) as refused:
        probe._provider_budget("opneai=0.5")
    assert str(refused.value) == f"a limit's provider: unknown provider 'opneai'; expected one of {providers.ids()}"
    assert probe._provider_budget("openai=0.5") == "openai=0.5"
    # review: OpenAI Decisions has no budget of its own, but the call log pools its limit into OpenAI's: still taken
    assert probe._provider_budget("openai_decisions=0.5") == "openai_decisions=0.5"


def test_the_probe_s_command_refuses_it_before_it_starts(capsys) -> None:
    from jav.evals import document_injection_probe as probe

    with pytest.raises(SystemExit) as stopped:
        probe._main(["--budget-usd", "opneai=0.5"])
    assert stopped.value.code == 2 and "a limit's provider: unknown provider 'opneai'" in capsys.readouterr().err


def test_the_smoke_test_says_an_overall_budget_s_refusal(where, monkeypatch, capsys) -> None:
    import smoke_test
    from jav.ai import jev

    overall_budget.set_total("jev", "0.001", note="invented", actor="Owner")
    monkeypatch.setattr(smoke_test, "get_api_key", lambda: "k" * 12)
    monkeypatch.setattr(jev, "get_adapter", lambda: pytest.fail("a call was sent past a refused budget"))
    assert smoke_test.main(["--jev-budget-usd", "0.05"]) == 2
    out = capsys.readouterr().out
    assert "\nRefused: " in out and "is more than the 0.001000 USD left of the overall budget" in out


@pytest.mark.parametrize("amount", ["NaN", "-0.01", "abc", None])
def test_a_run_s_budget_cap_is_read_by_the_one_amount_check(amount) -> None:
    from jav.app.document_processing import budget_caps

    with pytest.raises(ValueError, match="a budget is an amount in USD"):
        budget_caps({"jev": amount}, ValueError)
    assert budget_caps({"jev": "0.05", "openai": Decimal("1")}, ValueError) == {"jev": "0.05", "openai": "1"}


def test_a_first_look_that_failed_is_said_with_its_reason(where) -> None:
    jev_version._keep_look(failed=True, reason="its budget was refused: invented")
    st = jev_version.status(cache_dir=where / "cache", pinned="jev-1.14.0")
    assert not st["latest"]
    assert jev_version.verdict(st) == (True, f"jev-1.14.0 pinned; {jev_version.WATCH_ALIAS} not looked up yet; the last "
                                             f"daily look failed ({st['look_failed_at'][:10]}: its budget was refused: invented)")


def test_a_first_look_that_failed_without_a_known_reason_points_at_the_log(where) -> None:
    jev_version._keep_look(failed=True)
    st = jev_version.status(cache_dir=where / "cache", pinned="jev-1.14.0")
    assert jev_version.verdict(st)[1].endswith(f"not looked up yet; the last daily look failed "
                                               f"({st['look_failed_at'][:10]}: no answer from JEV, see the backup log)")


def test_a_recheck_s_judgement_budget_is_its_fallback_engine_s(where, monkeypatch) -> None:
    """A recheck under an engine that does not judge falls back to the registry's default; with a default that judges
    through OpenAI Decisions, its budget is checked against OpenAI's, while a new run's stays the request's JEV cap."""
    from jav.app import app_settings, rule_proposal_runs

    app_settings.save_engine_default("gpt", actor="tester")
    monkeypatch.setattr(rule_proposal_runs.engines, "default_id", lambda: "decisions")
    assert rule_proposal_runs.judge_budget_provider(recheck=True) == "openai_decisions"
    assert rule_proposal_runs.judge_budget_provider(recheck=False) == rule_proposal_runs.JUDGE_LIMIT


@pytest.mark.parametrize("damage", ["missing", "not JSON"])
def test_the_probe_says_why_the_provider_registry_cannot_be_read(tmp_path, monkeypatch, damage) -> None:
    """299 (review): the provider registry read from a missing file, or from one that is not JSON, is said with its
    reason, not as a bare invalid option value or a traceback."""
    from jav.core import cfg
    from jav.evals import document_injection_probe as probe

    broken = tmp_path / "providers.json"
    if damage == "not JSON":
        broken.write_text("{", encoding="utf-8")
    real = cfg.path_of
    with monkeypatch.context() as m:
        m.setattr(cfg, "path_of", lambda name: broken if name == providers.CONFIG else real(name))
        cfg._file.cache_clear()
        with pytest.raises(argparse.ArgumentTypeError) as refused:
            probe._provider_budget("openai=0.5")
    cfg._file.cache_clear()
    said = str(refused.value)
    assert said.startswith("a limit's provider: ")
    assert ("a config is missing: providers" in said) if damage == "missing" else ("Expecting property name" in said)


def test_the_probe_adds_up_one_provider_s_limits() -> None:
    """299 (review): a provider's limit given twice adds up, as a command's budget options do; none gives none."""
    from jav.evals import document_injection_probe as probe

    assert probe._hard_limits(["jev=0.05", "openai=0.10", "jev=0.02"]) == {"jev": Decimal("0.07"), "openai": Decimal("0.10")}
    assert probe._hard_limits([]) is None


def test_the_probe_s_command_adds_up_one_provider_s_limits(capsys) -> None:
    """299 (review): through the command itself, one provider's limit given twice adds up in the plan it prints."""
    from jav.evals import document_injection_probe as probe

    assert probe._main(["--budget-usd", "jev=0.05", "--budget-usd", "jev=0.02"]) == 0  # a plan only, nothing sent
    assert "hard limit: {'jev': Decimal('0.07')}" in capsys.readouterr().out


def test_the_recheck_command_checks_its_judgement_budget_as_a_recheck(where, monkeypatch, capsys) -> None:
    """299 (review): `rule-proposals-recheck` names its budget's provider as a recheck (`recheck=True`): under an engine
    that does not judge, the default engine judging through OpenAI Decisions, its budget is checked against OpenAI's
    overall budget (a new run's would be the JEV cap, with no overall budget set here)."""
    from jav.app import app_settings, rule_proposal_runs
    from jav.cli import main, maintenance_cli

    app_settings.save_engine_default("gpt", actor="tester")
    monkeypatch.setattr(rule_proposal_runs.engines, "default_id", lambda: "decisions")
    monkeypatch.setattr(maintenance_cli, "cmd_rule_proposals_recheck", lambda args: 0)
    overall_budget.set_total("openai", "0.01", note="invented", actor="Owner")
    assert main(["rule-proposals-recheck", "rpr-invented", "--jev-budget-usd", "0.05"]) == 2
    out = capsys.readouterr().out
    assert "Overall budget: 0.010000 USD left for OpenAI" in out and "is more than the 0.010000 USD left" in out
