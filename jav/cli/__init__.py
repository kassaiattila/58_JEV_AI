"""Command line: `python -m jav.cli <command>`.

  candidates <pdf>            candidates by kind (no API)
  recall                      candidate recall on the golden set (no API) - the ceiling of the S path
  run <pdf> --arm S|G         runs one invoice through the Burr graph
  golden --arm S|G            golden eval for one path
  measure [golden ...] [--list]   every golden set with one command (data points, types, intents, logic packs)
  determinism --arm S --n 5   repeated runs, per-field agreement (no cache)
  store                       store statistics
  detect <pdf> | detect-golden | detect-determinism --n 3 | detect-corpus <folder> | detect-sample <folder>
                              M1 categorisation
  email <folder> | email-inbox <root> | email-golden | email-determinism --n 3   M3 email intent
  email-ingest-server [--port 8931] [--run]   receiver for the Outlook bridge (scripts/outlook_bridge.ps1)
  eval-report [files]         shared eval report from runs/*.jsonl ($0): bands, calibration, policy re-evaluation,
                              determinism
  configs                     configs/*.json versions + config_hash (config as data)
  flows [--check]             Burr contract lint + FLOW.md generation (docs/flows/)
  docs                        generated docs: call-site catalogue + flow contracts
  admin [--write]             control screen: configs, models, lint, store, golden, review; --write -> docs/STATE.md
  preflight [--skip-pytest]   session-start check: pytest + lint + configs + handoff freshness + STATE.md
  test-worktree [--no-ui]     the full test suite in a separate git worktree (the main tree stays free)
  recipes | wp-* | run-* | worker   work package → run (details: jav/cli/work_cli.py)
"""

from __future__ import annotations

import argparse
import importlib

import jav  # noqa: F401  - sets up UTF-8 output

# 202 (plan G-core-generalisation M3a): the shared command modules, each with its `register(sub)`; a domain names its
# own (`COMMANDS` in its domain module), so this module imports no domain's code
SHARED_COMMANDS = ("jav.cli.work_cli", "jav.cli.measure_cli", "jav.cli.maintenance_cli", "jav.cli.outputs_cli",
                   "jav.cli.type_teaching_cli")


def command_modules() -> tuple[str, ...]:
    """The shared command modules, then each domain's in `DOMAINS` order."""
    from jav.domains import DOMAINS

    return SHARED_COMMANDS + tuple(name for domain in DOMAINS for name in getattr(importlib.import_module(domain), "COMMANDS", ()))


def main(argv: list[str] | None = None) -> int:
    from jav.app import registrations

    registrations.load_all()  # 173 (plan 170 E2): every command, the worker included, with all the registrations
    ap = argparse.ArgumentParser(prog="jav", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in command_modules():
        importlib.import_module(name).register(sub)
    args = ap.parse_args(argv)
    from jav.cli.cli_options import given_budgets, within_overall
    from jav.core import calls

    # 289: every command given a paid budget says what is left of the overall budget (or that none applies, with the
    # store it read) and stops before it starts when its budget is larger; a refusal later is said, not a traceback
    try:
        budgets = given_budgets(args)
        if budgets and not within_overall(budgets):
            return 2
        return args.fn(args)
    except calls.OverallBudgetExceeded as exc:
        print(f"Refused: {exc} (python -m jav.cli budget).")
        return 2
    except calls.BudgetAmountInvalid as exc:  # 294: an amount that is no budget, wherever it was found
        print(f"Refused: {exc}.")
        return 2

