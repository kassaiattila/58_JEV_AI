"""The options and helpers the command-line modules share (202, plan G-core-generalisation M3a): the sub-budgets of a
command that can make paid calls, the AI engine, the reference type and the type packs' help line."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

import argparse
from contextlib import contextmanager



_BUDGET_ARGS = (("jev_budget_usd", "jev"), ("budget_usd", "openai"), ("azure_budget_usd", "azure_di"))


def given_budgets(args: argparse.Namespace) -> dict[str, Decimal]:
    """289: the paid budgets a command was given (`--jev-budget-usd`, `--budget-usd`, `--azure-budget-usd`), by
    provider; a command whose option is another provider's budget names it (`<option>_of`: detect-golden's
    `--budget-usd` is the answering engine's, 294: a rule proposal's `--jev-budget-usd` the judging engine's, OpenAI
    Decisions' an OpenAI budget). Two options of one provider add up. 294: the options' own type (`usd_arg`) refuses
    one that is no amount of 0 or more before this; one that comes in otherwise is left out here and refused by the
    call log, by name."""
    out: dict[str, Decimal] = {}
    for name, provider in _BUDGET_ARGS:
        raw = getattr(args, name, None)
        if not raw:
            continue
        named = getattr(args, f"{name}_of", None)
        if callable(named):
            provider = named(args)
        try:
            value = Decimal(str(raw))
        except InvalidOperation:
            continue
        if value.is_finite():  # NaN or infinity: not an amount either
            out[provider] = out.get(provider, Decimal(0)) + value
    return out


def within_overall(limits: dict[str, Decimal]) -> bool:
    """289: says what is left of the owner's overall budget for each budget a paid command was given (or that none
    applies, with the work store it read), and refuses (False, with the reason) budgets larger than that before
    anything is opened, by the call log's own check (`calls.within_overall`)."""
    from jav.core import calls, overall_budget, providers, store

    for provider in providers.pooled(limits):
        left = overall_budget.left(provider)
        print(f"Overall budget: {left:.6f} USD left for {providers.label(provider)}" if left is not None else
              f"Overall budget: none applies to {providers.label(provider)} (work store {store.STORE_PATH}); only this "
              "command's own budget limits it")  # said, so a run outside the installation's store is not taken for a checked one
    try:
        calls.within_overall(limits)
    except calls.OverallBudgetExceeded as exc:
        print(f"Refused: {exc} (python -m jav.cli budget; raise it with budget-set, by the owner's decision)")
        return False
    return True


@contextmanager
def under_budget(args: argparse.Namespace, name: str, *, reuse: bool | None = None):
    """160 (review AI-8): a command that can make paid calls runs under the owner's sub-budget only: `--jev-budget-usd`,
    `--budget-usd` (OpenAI), Azure never. Without one only earlier answers count (the JEV cache): a live call is refused
    and becomes the item's to-do, so a forgotten budget cannot spend. 160-D: an earlier GPT answer to the same question
    is reused as the JEV cache is, unless `--no-cache`; a determinism measurement passes `reuse=False`."""
    from datetime import datetime
    from decimal import Decimal

    from jav.core import calls

    limits = {p: Decimal(v) for p, v in (("jev", getattr(args, "jev_budget_usd", None)),
                                         ("openai", getattr(args, "budget_usd", None))) if v}
    if not limits:
        print(calls.NO_BUDGET_NOTE)
    if reuse is None:
        reuse = not getattr(args, "no_cache", False)
    with calls.measurement(f"cli-{datetime.now():%Y%m%d_%H%M%S}-{name}", limits, reuse=reuse):
        yield


def usd_arg(raw: str) -> str:
    """294: the type of every paid budget option: an amount of 0 USD or more (`calls.budget_amount`), else the
    command stops before it does anything, saying so (argparse's own error, exit 2). The text is kept as given."""
    from jav.core import calls

    try:
        calls.budget_amount(raw)
    except calls.BudgetAmountInvalid as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return raw


def budget_args(p: argparse.ArgumentParser) -> None:
    """160: the sub-budgets of a command that can make paid calls (`under_budget`)."""
    p.add_argument("--jev-budget-usd", type=usd_arg,
                   help="hard JEV budget for the command; without any budget only earlier answers count")
    p.add_argument("--budget-usd", type=usd_arg, help="hard OpenAI budget for the command (GPT and OpenAI Decisions "
                                                      "spend from it); Azure is never called from here")


def engine_args(p: argparse.ArgumentParser, *, measurement: bool) -> None:
    """160-D (plan F-csak-gpt Sz5): the AI engine of a command that asks AI; `--no-jev` stays as the alias of
    `--engine gpt`. A processing command follows the application's AI engine when it names none, as a work package
    does; a measurement measures the registry's default engine unless told otherwise, so that its run file says what it
    measured. 265 (plan L): the choices are the engine registry's (`configs/engines.json`)."""
    from jav.ai import engine as engines

    default = ("the application's AI engine" if not measurement
               else f"{engines.default_id()} (a measurement does not follow the application)")
    named = "; ".join(f"{e} = {engines.get(e).label}" for e in engines.ids())
    p.add_argument("--engine", choices=engines.ids(), default=engines.default_id() if measurement else None,
                   help=f"{named}; default: {default}")
    p.add_argument("--no-jev", dest="engine", action="store_const", const="gpt", help="the same as --engine gpt")


def engine_of(args: argparse.Namespace) -> str:
    """The engine the command runs with: the one it names, or the application's (265: until then `jev_on`)."""
    engine = args.engine
    if engine is None:
        from jav.app import app_settings

        engine = app_settings.engine_default()
    return engine


REFERENCE_TYPE = "invoice_hu"
"""202: the `--type` default of the commands that measure or run one type pack: the reference flow (the shared code
itself names the type everywhere)."""
S_NEEDS_JEV = ("The S path needs a judgement service (it chooses among the candidates the code finds): use --arm G, or "
               "an engine with one.")


def s_without_judge(args: argparse.Namespace) -> bool:
    """160-D: the S path without a judgement service is refused before anything runs (265: until then
    `s_without_jev`)."""
    from jav.ai import engine as engines

    if args.arm == "S" and not engines.get(engine_of(args)).judged:
        print(S_NEEDS_JEV)
        return True
    return False


def type_pack_help() -> str:
    """The `--type` option's help: every type pack and the reference default."""
    from jav.ai.typepack import keys as pack_keys

    return "type pack (configs/types/<type>.json): " + " | ".join(pack_keys()) + f" (default: {REFERENCE_TYPE})"
