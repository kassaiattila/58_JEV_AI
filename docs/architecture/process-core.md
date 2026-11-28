# Architecture: The process core: cases, steps and human tasks

**Plain-language summary.** The process core follows a business matter, a case, from start to finish, possibly over
days: its steps, its history, the events it receives, the handovers it sends, its timers, and the human tasks that
wait for a person. This page describes the core, how the workflows run as cases, and the list of what waits for a
person. The five pages after it (16.2–16.6) describe what was built with and on the core: the rules and the decision
trace, the process packs, the products and the insurance quote, the earlier kinds of work as packs, and the settings
and operation.

This page is one part of the [architecture](../ARCHITECTURE.md); the overview lists all of them.

## 16. The process core

**Plain-language summary.** A case is one business matter followed from start to finish, possibly over days. Its
process definition names its steps; the core keeps the case's steps, its history, the events it receives, the
handovers it sends and its timers in the store, each change with its history row in one transaction, and workers move
cases on under claims that no live process takes over. Its own tests are the engine trial's failure tests and a
second invented case. Every workflow ([section 6](execution.md#6-execution-layer-work-package--run--worker)) is a case under its own id, started with the workflow or
adopted from the state an earlier workflow reached, and the core moves its steps on. The core has human
tasks: work waiting for a person, with its assignee, deadline, reason rule and the result version it is about; in a
case a task is a running step's wait, and its closing moves the step on. The core knows no domain: step kinds and
task kinds are registered by the layers above it.

The last column names the process core's ten operating rules (written down before the engine was chosen): 1 a case
runs on the definition version it started with; 2 a person may override the order, never a gate; 3 a step builds on a
named result version; 4 a change, its history and its outgoing handover in one transaction; 5 every incoming event has
a stable id; 6 a paid call keeps its id and an unknown outcome is not repeated; 7 an event and a deadline never both
win; 8 who acts is recorded; 9 authorisation at the moment of the operation; 10 one owner for every task, timer and
recovery.

| part | module | rule |
|---|---|---|
| Process definition | `jav/core/process/definition.py`: steps in order; a step names earlier steps by order (`after`, a person may override it, recorded) or by gate (`gates`, nobody may); a canonical form and its fingerprint | 1, 2 |
| Who acts | `jav/core/identity.py` (the shared core's; before, the process core's `actor.py`): a stable id (`local:<name>` today), the name shown, human or machine, the organisation, the request; a machine names whom it acts for | 8 |
| Authorisation and observability | `jav/core/access.py`, `jav/core/observability.py` (the shared core's; before, the process core's `hooks.py`): one check per operation (allows everything today); one sink for duration, outcome category and attempts, off by default; a failing sink never stops work | 9 |
| Step kinds | `kinds.py`: `run(ctx)` returns `Done(result)`, `WAIT`, `Close(outcome)` or `Fail(note)`, outside any transaction and repeatable; `events` + `on_event` (applied or refused) and `on_timer` inside the engine's transaction | — |
| Case, steps, history, inbox | `cases.py`: tables `process_cases` (a copy of the definition the case started with), `process_steps` (waiting, ready, running, done, failed, stale; the result and its version; the step kind's own phase, `set_phase`, which the core keeps through its own changes and never reads), `process_history`, `process_inbox` (an event's id and content fingerprint: a repeat is a duplicate, other content a conflict, a closed case's event is ignored); reopening a done step makes the steps built on it stale; `start_in` starts a case inside the caller's transaction, `adopt` makes one from a state reached outside the core (each step's state, a running step's wait and timer; one history row), `hold` and `resume` put a whole case aside and take it up again; `override_order_in`, `retry_in` and `reopen_in` write a person's action in the caller's transaction, and reopening a step of a case closed as done opens the case again; `send_event_in` receives an event in the caller's transaction, and `on_leave` runs what else must change when a step stops running or the case closes | 1, 3, 4, 5 |
| Human tasks | `tasks.py`: `process_tasks` and `process_task_history`; a task's id is its kind and subject, so opening it again while open changes nothing and opening a closed one starts a new round; an assignee (a person's or group's id, or anyone), a deadline, whether a decision needs a reason (fixed when it opens), the result version it is about; it ends decided (once, by a person; `StaleResult` for another result version), expired or withdrawn; every change with its history row in the caller's transaction, and the authorisation check before anyone acts. In a case a task is a running step's wait (the step's kind takes its closing event, `task_closed` unless the opener names another), its deadline is the case's timer (expired when due, never by a woken turn), its closing sends the case the event in the same transaction, and when the step stops running or the case closes its open tasks are withdrawn without an event | 3, 4, 5, 7, 8, 9 |
| Timers | `timers.py`: `process_timers`, a stable id per case, step and name; armed with the wait, cancelled when the wait ends (in the event's transaction), fired once; a timer on a step that moved on only leaves a history row; a timer without `on_timer` is a retry that keeps the wait | 7 |
| Handovers | `outbox.py`: `process_outbox`, recorded with the case, then sent under the same id; a handover found sent without an answer, or whose answer was lost, is uncertain, never sent again by itself, and settled by a person | 4 |
| Engine | `engine.py`: `process_claims` (a claim names the process's call-log holder; a stopped process's claim is free at once); a turn fires due timers, takes the events steps wait for, then runs the runnable steps in order; a step's kind the running code lacks makes the case wait for a migration; `start`, `send_event`, `state` and `cancel` are the durable workflow engine's plug-in point; `turn` moves one named case on now under its claim (`claim_case`), a woken turn fires its waiting steps' retry timers at once (a deadline only when due), `due_cases` lists the cases with something to do, and a claim is exclusive between the threads of one process too; `turn_due` is the worker's round, a turn for every case with something to do of any process definition (a case whose turn raises is left to the next round) | 6, 10 |

The engine does not use the job queue (the queue, too, ties a claim to the process holding it). New SQL is portable (`ON CONFLICT`;
the write lock only through `store.begin_immediate`). Tests: `tests/test_process_core_213.py` (each rule on its own,
with a Hypothesis test of an event racing its deadline), `tests/test_process_trial_213.py` (T01 x3, T02, T03, T04, T06,
X2, T08 with separate worker processes over `tests/process_quote.py` and `tests/process_worker.py`),
`tests/test_process_claim_case_213.py` (parallel checks, a reminder and a deadline; a sign-off that goes to the
team lead when the clerk's deadline passes), `tests/test_process_adopt_214.py` (adoption, hold and resume) and
`tests/test_process_tasks_215.py` (human tasks, with a Hypothesis test of a decision racing its deadline).

**The core's boundary (SZ1a–SZ1b).** The worker's round turns every case with something
to do, of any process definition (`engine.turn_due`); before, it looked only at the workflows' cases. Each module of
the core lists what code outside it may use (`__all__`): the operations a caller makes in its own transaction, the
reads (`find_case_in`, `find_step_in`, `without_case_in`, `steps_in_phase_in`, `tasks.of_kind_in`,
`tasks.ids_of_kind_in`), the step and task kinds' registries and the plug-in point's four operations. Code outside the
core uses only these and never names the core's tables in SQL; it reads them through the core, as the domains' tables
are read through their registrations. The two tools that read a store copy of any version
(`jav/devtools/admin.py`, `jav/evals/before_after.py`) are the stated exceptions. Tests:
`tests/test_process_worker_229.py`, `tests/test_process_boundary_229.py`.

**Who acted, by a stable id.** Every column of the store that names who acted (a
decision, an approval, a correction, a closed to-do, a setting changed) has the actor's stable id beside it
(`<column>_id`). A business operation takes who acts as `identity.Who`: the actor the shared entrance knows, or a name,
which is the local person of that name; it writes the name and the id (`identity.name_of`, `identity.id_of`). Code that
acts again as someone a row recorded (a version backfilled with its runs' approver, a workflow's packages owned by its
maker) takes both back (`identity.recorded`). When an id column is added to an older store, its earlier rows get
`local:<name>` from their names once (`store.add_actor_ids`); a row written afterwards keeps its own id. The process
core keeps the whole actor already, and a worker's claim names a process, not a person. A human task's assignee is the
package owner's stored id. The service hands every operation the actor its shared entrance knows (`human_actor` returns
`identity.Actor`; SZ2c-3), so the company sign-in will change only the entrance (`service_shared.acting`). The machine
acting for a person has the machine's id, the name the lists always showed and the person's id
(`identity.acting_for`): a workflow's automatic step (`workflow-chain`, "<maker> (auto)") and a scheduled mailbox
download (`mailbox-schedule`, whose package the schedule's saver owns, by the saver's stored id); a person's start of a
workflow step keeps the person's id with the mark. Printed in a log line or a note, an actor is its name. Guard tests
(`tests/test_actor_ids_229.py`): every such column (47 in 33 tables) has its id column, every statement that writes one
writes the id too, and an insert into such a table names its columns.

**Workflows as cases.** `jav/app/workflow_cases.py`: a workflow's case has the workflow's id; its process
definition is the workflow's saved template (one step per template step, all of the core step kind `workflow_step`
with the template's step kind as its parameter, the template's `after` as the order), versioned by the saved
template's fingerprint. The case starts in the transaction that writes the workflow. A workflow without a case is
adopted by the store's schema change helper (`adopt_missing`, a savepoint per workflow, so one it cannot read never
stops the store from opening): waiting → waiting; starting → running; pulling → running, waiting for its fetch with a
check timer; started or linked → running, waiting for its package's approval with a check timer; needs_budget →
running, waiting for a budget; nothing_new → done; failed → failed. An archived workflow's case is on hold
(`archived`), held and resumed in the transaction that archives or restores the workflow.

The core moves the steps on: `jav/app/workflow_advance.py` (formerly `workflows.py`) registers the step kind `workflow_step` on import (a process that
turns a workflow's case must know it, or the case would wait for a migration for good). Under the case's claim it does
what the step's phase (the core step's own `phase`, see below) asks for: nothing
new is done; started or linked is done once its package's latest live run (a reconciliation's version) is approved,
otherwise it waits for that with a check timer (`TICK_EVERY_S`); pulling checks its download, otherwise it waits with
a check timer; a `starting` it finds was left by a stopped process (nobody else holds the claim) and fails at once;
waiting for a budget waits for a person; failed fails with its note; waiting starts when the chain is automatic,
otherwise it waits for a person. `advance` is one woken turn of the case; `tick` advances the automatic workflows with
a step to move as before (a woken turn each) and then turns the other workflow cases the core has something for (a
check timer that came due). A person's action reaches the case in the transaction of the workflow's own change:
`start_step` (`person_starts`: the order overridden and recorded, a failed step retried, a wait ended, a done step
reopened; the start is marked on the step's result and its next run takes it once, in the person's name), `link`
(`person_links`), `update(auto=True)` (`chain_on`: the steps waiting for a person go on); then the case's turn runs.
Two behaviours differ on purpose: a start left by a stopped process fails at the next turn (before: after
`STALE_START_S`), and a download a person started finishes its step while the chain is off (before: only once the
chain was switched on). Tests: `tests/test_workflow_case_214.py`, `tests/test_workflow_core_steps_214.py`,
`tests/test_process_turn_214.py`.

**A step's state in one place.** A workflow step's whole state is its row in the case: the core's
state and wait, and where its start stands (waiting, starting, pulling, started, linked, needs_budget, nothing_new,
failed) as the core step's `phase`. The core's state alone cannot take the phase's place: a step that went out of
date loses its wait, and a fresh start, a start a stopped process left and a step woken by its package's approval are
all "running, waiting for nothing"; the phase tells the step how to go on. `workflows._update_step` writes the phase
(a claim with `expect`) with the step's own data in the same transaction; `workflow_steps` keeps only that own data
(source, budget, name, engine, package, download, run, note), and the control view's `state` is the phase. A case
starts with each step's first phase (`linked` or `waiting`); an adopted step's state of before becomes its phase. A
store of before moves the column `workflow_steps.state` into the core rows and drops it in one write transaction
(`workflow_cases.move_phases`, after `adopt_missing`), only once every workflow has its case. Two changes made outside
a turn fail the step in its case too (`workflow_cases.fail_outside`; a done step is reopened first): a deleted
package's step (its open budget task is withdrawn), and a start left by a stopped process that `release_stale_starts`
releases, now under the case's claim. Tests: `tests/test_workflow_phase_227.py`.

**A step built on a reopened step.** Rule 3 reaches the application: a done step's result names
the approval its package was done with (`ref`: a logic pack's own version and fingerprint, a processing package's
approved live runs; none for a step that found nothing new or a package done without an approval of its own, the email
routing) and the approvals its earlier steps were done with (`built_on`); the core's `step_done` history row names
their result versions. When the package of a done step is reopened, `workflow_cases.package_reopened` reopens the step
in the transaction of that change (a new live run of the package, `work_runs.start_run`; its approved own version
reopened, `package_release.reopen_own`), so the steps built on it go stale. The control view shows such a step as out of
date (`stale`, with `stale_of`: the earlier steps whose result changed) and does not count it as done. The owner's
decisions of 2026-10-23: the later step's approved version and its lock stay while the earlier step is open; once the
earlier step is approved again, the step's first look keeps the approvals that no longer count (`old_approval`: the one
it was done with and the one its package has then) and counts only another, so an approval given while the earlier step
was open does not count either: a logic pack approved as its own version is reopened with a reason through its
registered `LogicPack.reopen` (its approval task opens again), a processing package needs a new live run a person
starts. A step that goes out of date before it was ever done keeps what its earlier steps had then (`built_on`, written
by the core's `on_leave` in the transaction that marks it). A stopped new run leaves the earlier result, so the approval
built on it counts again. Nothing runs by itself. Tests: `tests/test_workflow_reopen_chain_218.py`, `ui/src/views/workflows/staleChain218.test.tsx`.

**Today's work as human tasks.** `jav/app/human_tasks.py` names whom a task is for (the owner's rule: the
package's responsible person; without one, its creator when on the Users list; otherwise anyone) and keeps the run
approval task `run_approval:<run>`: opened in the transaction in which a live run's status changes to a finished one
unapproved (`work_runs.refresh_run_status`), decided in the approval's transaction (`approve_run`), withdrawn when the
run is superseded or stopped. It belongs to the run, not to a workflow step (a run waiting to be superseded outlives its
step); when the run's package is a workflow step's and the step waits for its package's approval, its approval or
withdrawal sends the case an `approval` event in the same transaction (`workflow_cases.package_settled`). A step over
its budget asks a person with `workflow_budget:<workflow>:<step>`, a task in the case opened with the wait
(`workflow_cases.ask_budget`) and decided by the person's start, whose closing event ends the wait. The step kind takes
both events and refuses one of an earlier round of its task (`task_event`). The worker turns the cases with such an
event at each of its rounds (the core's own round, `engine.turn_due`, which turns every case with something to do,
of any process definition; before, `workflows.take_events` looked at the workflows' cases only), not only when
`tick`'s throttle allows; the check timer stays as the safety net (a run approved without its task, as by an earlier version).
No task has a deadline (the owner's decision). Tests: `tests/test_workflow_tasks_215.py`.

**To-dos and a logic pack's own approval as human tasks.** Every open to-do item is a task,
`review:<item>`, its mirror: the store calls the hook the application registers (`store.set_review_item_hook`,
`human_tasks.review_item_changed`) in the transaction that raises an item (`review_enqueue`) or closes it
(`_sync_review_item`, from `review_close`, `close_run_reasons` and `review_resolve`), so an item and its task are
written together or not at all, and `review_enqueue` keeps its signature. The task is for the package of the run that
raised the item last (`store.run_of` of the item's run; a measurement's item has no package and is anyone's) and keeps
what it is about and the kind of run that opened it (live, trial, measurement); when another package's run raises the
item, the task goes to that package's person. It is decided when a person resolves the item's last reason (the
outcome lists the reasons people resolved) and withdrawn when a machine closes it. An item never reopens (the next
to-do of its subject is a new item), so its task stays in its first round. A logic pack a person approves as its
own version (`LogicPack.own_approval`: a reconciliation; a case's quote opens it from its draft step; the email routing is done when every attachment is
decided and has none) waits for that approval as `own_approval:<package>` from when the package is made
(`work.create_workpackage`, by the pack's kind), and again when its approved version is reopened
(`package_release.reopen_own`); the approval decides it on the fingerprint the person approved
(`package_release.record_own`) and, for a workflow step's package, sends the case the same `approval` event as a run's
approval; deleting the package withdraws it, archiving it does not (restoring it needs the same approval). Since
A case's approval is its approving step's: `own_approval:<case>:<step>` (`human_tasks.own_subject`), and
an own version records its step (`package_versions.step_id`): each approving step of a case waits, is decided, holds a
version and is reopened on its own (`package_release.record_own`, `reopen_own`, `own_approval` with `step=`), while the
version numbers stay one sequence per package (a version's files keep their names). The case's steps that approve are
`process_runtime.own_version_steps` (those it waits for from its start: `approval_steps`); the reconciliation's
statement is its `pair` step's, the quote its `compose` step's (`process_runtime.step_using`). A task written for the
whole case before moves to its case's one approving step when the store opens (`human_tasks.own_approvals_per_step`,
through the core's `tasks.resubject_in`: its rounds, assignee, opening time and history stay) or when its package is
taken over as a case (`human_tasks.case_adopted`); a version recorded before has no step and counts as its case's
single approving step's (`tests/test_own_approval_steps_231.py`). An own version records its basis, the result
versions of the steps its step builds on (`package_versions.basis`, `process_runtime.basis_of`); when one changes the
approval is out of date (`process_runtime.outdated`) and the approving capability reopens it by itself with that reason
(the quote's composition, the reconciliation's pairing), so a person approves it again - formerly the step went on with
its old approval. A person may return a step's result with a reason instead of approving it (`package_release.reject_own`,
table `own_rejections`; `POST /api/cases/{id}/steps/{step}/approval/return`); the approval's state of a step - missing,
approved, out of date, returned - is one view (`package_release.approval_state`, `GET .../approval`), which the shared
`approval` element shows (`case_views`: data only for steps that approve, `ElementData.applies`;
`tests/test_approval_subject_231.py`, `ui/src/elements/approval231.test.tsx`). A package's
new responsible person takes its open tasks (`work.set_owner` → `human_tasks.package_owner_changed`: its runs'
approvals, the items its runs raised last, its own approval, its workflow step's budget), each move with its history
row. The work made before has its tasks opened by the store's schema change helper (`human_tasks.adopt_missing`,
registered after the version columns it reads by `jav/app/package_release.py`; opened by the machine
`human-task-adoption`, by the same rule), and a task left open while a version that keeps none settled its subject (an
item closed, a run approved or stopped, a package approved or deleted) is withdrawn by it; so a store that older code
and this code both use comes back into step at the next start. The state page counts the open tasks by
kind. Tests: `tests/test_review_tasks_215.py` (with a Hypothesis test that the open items and the open to-do tasks are
always the same).

**Waiting for me.** The interface's list of what waits for a person (`#/waiting`, `ui/src/views/Waiting.tsx`;
the header's link counts it) is the dataset `waiting` (`jav/app/datasets.py`), whose rows `jav/app/waiting.py` reads
from the open tasks for the person and anyone's (`tasks.open_for_in`): the kind, what it is about (a to-do's item title
in the package of the run that raised it last, its first open reason and how many are open; a run's approval; a logic
pack's approval; a step's budget), the package, since when it waits, its origin (live, trial, measurement; an approval
and a budget are live) and whether it is the person's own or anyone's. Each row's `_wp` and `_stage` lead to where it
is done (a to-do's review page, a run approval's package result, the package page). By default only live work shows;
the scope's `all` adds the to-dos of trial runs and measurements (the owner's decisions of 2026-10-23). The list reads
only. Tests: `tests/test_waiting_list_216.py`, `ui/src/waiting216.test.tsx`.

---

Previous: [Mailboxes, safeguards, measurement tools, file names and source instances](inputs-and-safeguards.md) · [Overview](../ARCHITECTURE.md) · Next: [Calculation snapshots, the decision trace and the rule files](rules.md)
