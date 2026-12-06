# Commands

**Plain-language summary.** This is the list of the project's main commands: the checks, the tests, the
measurements, the processing commands, the work packages and the worker, the maintenance commands and the user
interface. Every subcommand, with its options, is in `python -m jav.cli --help`. Every command that can make a paid call needs an explicit budget flag; without
one it only uses earlier answers. The rules for running them are in `CLAUDE.md`; the most frequent commands are also
listed there.

Activated venv: `.\.venv\Scripts\Activate.ps1`; without it: `.venv\Scripts\python.exe`. Installation: [docs/guides/SETUP.md](SETUP.md).

```powershell
python -m jav.cli preflight [--skip-pytest]      # session start: tests (Python in parallel, the UI beside it) + contract lint + engine matrix + configs + handoff + git + data guard + merge gate + every breakage kit's lines in place + the active Python environment + the backup's further folders + whether the UI build is as new as its sources + language guard + Ruff limit + state snapshot
python -m jav.cli test-worktree [--no-ui] [--part K/N] [--ui-part K/N]   # the full test suite in a separate git worktree with the uncommitted changes (run it in the background; on a machine short of memory in parts, one after another, e.g. --part 1/8 ... 8/8 and --ui-part 1/3 ... 3/3; logs: runs/test-worktree/)
python scripts/hooks/handoff_guard.py autopilot on --plan <plan> [--session <id>] | off | status   # the autopilot (`CLAUDE.md` §2.7); it belongs to one session
pytest tests/                                     # offline tests; a single test: pytest tests/test_emails.py -k next_flow
python smoke_test.py [--jev-budget-usd X]         # venv + keys; with a budget one live JEV call (never outside one)
python -m jav.cli recall | golden --arm S|G [--synthetic] | determinism --arm S --n 5 | verifier-probe [--no-cache] [--type invoice_foreign]
python -m jav.cli measure [<golden set> ...] [--list] [--store <copy>]   # every golden set with one command (jav/evals/goldens.py); free from earlier answers, a paid round names one set; it names the sets it could not check; a disputed golden label (configs/golden_disputes.json) is shown apart, counted neither right nor wrong
python -m jav.cli measure --estimate [<golden set> ...] [--store <copy>] [--cache-dir <folder>]   # the free estimate of a paid round: per set, the JEV and GPT calls it would send, their expected and upper cost, the largest reservation and a suggested sub-budget; sends nothing
# every command that can make paid calls needs --jev-budget-usd / --budget-usd (OpenAI) for a live call; without them only earlier answers count; a budget is an amount of 0 USD or more, written with a decimal point, 0.05 (another, a decimal comma too, is refused before the command starts)
# every command that asks AI takes --engine jev|decisions|gpt (configs/engines.json; --no-jev = gpt); a processing command follows the application's engine, a measurement defaults to jev
python -m jav.cli detect <pdf> | detect-golden | detect-determinism --n 3 | detect-corpus <folder> [--redo-unknown] | detect-sample <folder>
python -m jav.cli email <folder> | email-golden | email-determinism --n 3 | email-inbox inbox/ | email-sample | email-injection-probe
python -m jav.cli email-ingest-server --port 8931 --run [--jev-budget-usd X]   # receiver for scripts/outlook_bridge.ps1 (8901 = legacy Docker); without a budget only earlier answers
python -m jav.cli recipes | wp-* | run-* | worker [--once] | worker-status | worker-stop   # work package → run (jav/cli/work_cli.py)
python -m jav.cli wp-split <batch> <item> [--parts "1-2,3" --leave-out "4=blank page" | --undo --reason "..."]   # a batch scan's PDF item: its boundary suggestion and split, split it, or undo it
python -m jav.cli calls-uncertain | calls-resolve <id> [--cost USD] --note N   # settle a paid call with an uncertain outcome by hand
python -m jav.cli budget | budget-set <budget> <usd> --note N --actor A | budget-correct <budget> <usd> --note N --actor A   # the owner's overall budget: what is spent and left; set it; correct what is spent
python -m jav.cli budget-import <folder|store> ...   # the paid calls of other store copies into the overall budget's account, once each (read only; backups and estimate stores left out)
python -m jav.cli answers-save <folder|store> ...   # the GPT answers of stores' call logs into the answer folder (runs/cache/answers/), for runs on other stores (read only; the latest asked answer stays, whatever order the stores are read in; backups and estimate stores left out; exit 1 when an answer could not be written)
python -m jav.cli duplicates [--write] | own-tax [--write] | reconcile [--golden]   # duplicate invoices | an own tax number as the supplier's (--write: open their to-dos) | invoice <-> statement line pairs (counts)
python -m jav.cli reconcile-ai <package> [--engine jev|decisions|gpt|both (default: the application's engine, with GPT beside a judgement service)] [--jev-budget-usd X] [--budget-usd Y] [--redo | --stale] [--incoming] | --evaluate | --golden   # AI proposals for a package's lines (without a budget: free estimate; only the new lines, the kind once per partner; incoming money its own kinds) | their hits against a person's decisions (free) | the incoming kinds on invented lines (with a budget)
python -m jav.cli fx-rates [--fetch FROM TO] [--currency C]             # stored MNB exchange rates (counts) | fetch a span (free; only dates and codes leave)
python -m jav.cli statement-table <file.xlsx|file.csv|file.pdf|folder>  # a bank statement export read by code (free): its accounts and checks (a CIB PDF or text statement, a camt.053 XML too)
.\scripts\dev.ps1 start|status|stop                     # UI + local service (serve, 127.0.0.1:8930) + the configured workers (one by default); start warns when the UI build is older than its sources (cd ui; npm run build)
cd ui; npm run build | npm test | npm run lint | npm run dev   # UI (ui/): build into ui/dist, vitest, ESLint, dev server :5173
python -m jav.cli ocr [<pdf>] [--force] [--psm N] [--limit N] [--engine native|azure_di --azure-budget-usd X] | --fetch-langs | --check-azure   # without a PDF: status of the OCR engines | the pinned language packs a fresh clone lacks | Azure live only under its budget; the free check of the Azure endpoint and key
python -m jav.cli store | eval-report [runs/*.jsonl] [--out f] | admin [--write] | configs | flows [--check] | docs
python -m jav.cli snapshot [--id S | --run R | --diff A B | --restore SHA --out F]   # calculation snapshots: the code and the rules a run, item, case or approval was computed with
python -m jav.cli trace [--points | --point P | --subject KIND:ID | --run R | --case C] [--last N]   # the decision trace: which rule decided, with what, in which version
python -m jav.cli rules-preview <file> --candidate F | --ref REF [--store COPY] [--replay BACKUP --work W --out-dir D]   # a rule file's proposed version tried on the traced decisions (free)
python -m jav.cli backup [--with-docs] [--with-burr] [--copy-to <dir>] | backup --check | burr-prune [--no-vacuum]   # store backup (daily: --scheduled; exit 3: done, with a warning - a further folder left out, or a kind of saved answer gone, its newest holder kept, or a backup that may hold saved answers could not be read now) | check the further folders, backing nothing up | thin out the Burr state store
python -m jav.cli hooks-install | data-guard [--all]        # data guard: enable the git hooks (once per clone) | scan the tracked tree
python -m jav.cli stage-metrics [--stages A,B] [--slices A=N] [--out F]   # each stage's duration, active time, conflicts and later fixes, from main's merges (free)
python -m jav.devtools.merge_gate status <branch> | verdict-line <branch> | audit | override --sha S --decision "DECISIONS NNN" --reason R   # the merge gate (DEVELOPMENT §1); the review steps: jav-review-gate skill
python -m jav.devtools.breakages run|check tests/breakages/<stage>-<name>.json ... | restore   # a stage's deliberate breakages, each alone, the UI's with vitest, never beside a full test run; restore: put back what a stopped run left (DEVELOPMENT §2)
python -m jav.cli deps-audit [--show]                       # known vulnerabilities in the pinned packages (weekly with the daily backup)
python -m jav.devtools.capability_catalog                  # deterministic inventory of types and intents
```

`JAV_OCR_ENGINE=azure_di <command>`: Azure DI, called directly with `AZURE_DI_ENDPOINT` and `AZURE_DI_KEY` from `.env` (`jav/documents/azure_di.py`; the only route, the legacy sidecar and the Docker engine are gone; free check of the endpoint and key: `python -m jav.cli ocr --check-azure`). **Paid**, at most 12 pages per document (`max_pages`), never chosen by `auto`, but OCR escalation (`configs/ocr.json`) calls it automatically on weak local OCR; only within the run's Azure budget (recipe switch `azure_ocr`, 0.02 USD per document by default) and through the call log (`jav/documents/ocr.py` `azure_recognise`). Live Outlook download: from the UI (Settings › Mailboxes) or with the Outlook bridge ported into `scripts/outlook_bridge.ps1` (Sent Items too); the exact command is in the README's email section. Keys live in `.env` (`TypeSafeJAV_API_KEY`, `OPENAI_API_KEY`, optionally `AZURE_DI_ENDPOINT` + `AZURE_DI_KEY`; optional variables: `.env.example`); never print a value.
