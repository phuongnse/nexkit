"""The GitHub host's calls of the engine's `step` (docs/github-host.md).

Every decision that moves an item is the engine's. Each reads the item's stored state document,
the one in its state comment or, when it has none, the first state in memory that the engine
answers to `created` (`stored`, `created_state`), sends the event that GitHub shows through
`decide`, or its events in a row through `decide_all`, stores the engine's answer in the item's
group and carries out the answer in the GitHub host's own words. The first run of an
item stores that first state (`store_created`). `tests/test_host.py` fails any `step` that
NexKit's code asks for on another state: anything but the stored document, the state the row's
previous event gave, or the created state in memory while nothing is stored. After a plan, a
stopped round and a review, `report` also sends what the runner's `run.json` says the agent spent
(`spent`).

The engine decides what follows a plan: its approval by autopilot, the answers to its
questions, once in a row, a writer's answer that only closes the issue, a plan that finds no
change or needs a hand-made change, splits and their rules, a new plan after a collaborator's
comment, and what a plan waits for without autopilot. That includes the plan that autopilot asked
for after a round of the issue's pull request ran out of time (`autopilot._replanned`): the host
sends it with the pull request as the change and `supersede` asked, and when the engine splits the
issue and answers `withdrawChange`, the host closes the pull request as superseded.

It also decides what follows a `/nexkit go` that stopped as blocked with questions or with
protected paths its change needs (`autopilot.engine_round`): the answers to its questions, once
in a row, a recommended option that only closes the issue, with the round's finding that no
change is needed or without it, one that only a new plan carries out, a writer's answer that
only closes the issue, by a comment or a command, and a new plan after a collaborator's comment
or the close of an issue that blocks it. So does one that stopped as blocked with nothing to
answer, which waits for a person and, with autopilot, is planned again after a comment or the
close of an issue that blocks it (`afterFailure`). So does one that failed on an error, with no
pull request, and not on time: the host sends it as an agent error, and the engine plans it again
after a collaborator's comment or the same close. These decisions (`after_go`, `round_carried_on`)
read the item's stored state alone. `report` sends the round's result on the stored `working`
state, for every issue whether or not autopilot takes it (`stage_stopped`), and an issue that
autopilot does not take gets the policies without autopilot (`item_taken`). The sweep and the
`step` run send it only while the stored state still waits for the implement run and does not
hold the result's event yet, so no second result reaches the engine. A
collaborator's comment or a blocker's close that the stored state holds (its id is in the events
seen, because `take` stored it) is not sent again, and a writer's closing answer names the
question reference that the state holds. When nothing is left to send, the step carries out what
the stored state holds: a pending run, with autopilot's answers shown when the state says it
answered, a close, or the wait for a person with the attention's reason. A stored round with no
run pending and a `start` wait, which autopilot's answers restart, gets autopilot's `requested`
start, with no person.

And it decides what follows a round's checks and review on a NexKit pull request (`report`):
the review's verdict and criteria, an automatic fix round within `fix.max_auto_rounds`, counted
when it ends, one that waits while the base branch has the same failure or while a hold is on, a
fix round that changed nothing, the rounds used up, and a change that passes, which a person
confirms, decides or merges, or which merges by `merge.auto` unless a hold keeps it back. A round
whose next step the engine refuses to decide waits for a person.

It also decides what follows a fix round that stopped as blocked with questions or protected
paths, as after a blocked `/nexkit go` but on the pull request, where an answer that changes
the issue's scope is a person's; and what follows an implement or fix round that ran out of
time: one plan that splits the issue, unless the issue asked before, a parent asked, or it is a
part at the deepest level. These decisions (`stopped`, `stop_carried_on`) read the item's stored
state alone, which holds the round's depth and a split that an issue above it asked for (`depth`
and `asked`). `report` sends the round's result on the stored state,
which waits for the round's agent run. The sweep sends it only while the stored state still
waits for that run and does not hold the result's event yet; otherwise it carries out what the
state holds: a pending run, with autopilot's answers shown when the state says it answered, or the
wait for a person. A stored round that waits for a `start` instead gets autopilot's `requested`
start, with no person, as for a blocked `/nexkit go`.

It decides the end of a round's wait too, in the sweep: once the label that held back a merge
or an automatic fix round is gone, a head pushed meanwhile is reviewed, and the fix round runs,
while `fix.max_auto_rounds` has one left, counted when it ends; once the base branch's failure
that a fix round waited for ends, its bug issue closed or the base passing again, the pull
request is checked and reviewed again instead, after the update that a head behind its base
gets, and no round is counted (`base_passes`). These decide on the stored state alone, and a
hold that `take` released already is carried out from the stored pending action, with no second
release.
And it decides which rounds count: an automatic fix round that NexKit stopped gives its count
back (`report._stop_round`), and required checks that fail at the merge
start a fix round, wait for the base branch, or leave the rounds used up
(`report._required_failed`).

It decides the wait for required checks that have not passed yet at a merge, and its end
(`report._refused`, `autopilot._merge_step`): `accept_answer` sends the merge's answer to
`step` as the result of the `accept` that the item's stored state holds as pending, so that the
item stays in `accepting` with its first start (the stored `checksSince`) kept,
and `checks_waited` sends the sweep's tick, which tries the merge again or, once the checks
have not passed for `machine.CHECKS_END` since the stored `checksSince`, leaves it to a person.
A later sweep, after that hand-off, finds the item `ready` with `acceptRefused` and a tick that
changes nothing, which is `waits` again. A merge whose issue no sweep looks at is the host's own
refusal, since no tick would come for it.

It decides, in the sweep, whether a merge that GitHub refused is tried again: `refusal_cleared`
sends the head as an observation, `acceptable` when GitHub's `mergeable_state` says it would
accept it, and the host merges only when the engine asks for the accept. A head that GitHub
refused while it called the pull request mergeable (`clean`, `unstable` or `has_hooks`) is tried
once: `report._refused` sends it as an `acceptable` observation before the refusal
(`acceptable_observed`), so that the engine keeps `refusedAcceptable`, which `refusal_cleared`
reads from the stored state.

It decides what follows the other refusals of a merge (`report._refused`, `report._head_moved`,
`report._guarded`): a head that moved, which the host sends as an observation of the new head
first, so that the engine checks it, or a person decides when none was read or it is the head
the round checked; the last refusal after the base branch kept moving through the host's quick
tries; the checks before the merge, an issue closed or unreadable; and any other refusal GitHub
gives that only a person clears. An issue edited after a vouch goes as an `untrusted` refusal,
which the engine answers with `ready` and attention `untrusted`.

It decides what follows a merge that GitHub refused for a conflict (`report._refused`):
`accept_answer` sends it as a `conflict` result, and the engine answers a conflict round while
`conflicts.max_rounds` has one left, counted from the stored `rounds.conflicts`, or a person. The
host starts the round with `start_conflict_round(left=...)`, which keeps the host's other reasons
not to start one. A pull request found `dirty` only at the end goes as a `conflict` without
`conflicts.auto_resolve` and as `needsPerson` with it.

It decides what follows a merge that GitHub refused because the branch is behind its base
(`report._update_branch`, `report._refused`): `accept_answer` sends it as a `behind` result, and
the engine answers an update while one is left under `conflicts.auto_resolve`, and a person
otherwise. The updates used are the stored `rounds.updates`, which `conflicts.max_rounds` limits
apart from conflict rounds. The
host carries out the update with `maintain.update_branch(left=...)`, which starts the review that
carries the approval over, and sends an update that GitHub refused back (`update_failed`) as the
result of the `updateChange` that the stored state holds as pending, which the engine hands to a
person. The review that the update starts stores the update's result for the
pending update (`command`, `_branch_updated`), so that the update is counted and the checks of the
new head follow. A sweep's merge that waits for required checks past six hours
sends the observation that its branch is behind first, in one row with the tick
(`checks_waited`), since the stored observation may say otherwise, and the engine keeps trying
the merge while `conflicts.auto_resolve` is on.

It decides what follows a move of the base branch under an open NexKit pull request (`base_moved`,
called by `maintain.resolve_conflicts`, `maintain.stop_superseded` and `report._conflicts_after`) on
the item's stored state alone: the host sends the conflict, and that the branch is behind its base
when the base branch's rules want it up to date, and passes no count. Whether a round runs its
checks or its review is the stored `runChecks` that the publish job stores (`publish.store_round`),
which the review job leaves unchanged, the conflict rounds and updates used and the automatic fix
rounds counted are the stored `rounds`. The engine starts the conflict round, updates the branch,
stops the round's checks or review as `superseded` or waits for a person. A hold, the host's other
reasons not to start a round and a conflict round or update that
fails to start after a stop (`stop_failed`) stay the host's. The push run, the schedule and another
item's merge only preview that answer, in groups of their own. The conflict round that they dispatch
is marked under way by its own run in the item's group (`command`): it sends the same
observation with the answer stored, so that the stored round under way is current before the
round starts, and the round starts only when the engine answers one, and a refusal ends the run
with no reply (`route`: no person waits for it). The review after the push run's update stores the
observation that the stopped head was behind and then the update's result, so that the stored
updates used are current too. When the push run stopped the checks of an automatic fix round under
way, the stored state is still `checking` with the round's `rounds.toCount`, and the engine ends
the round without a count as it stores the answer. A conflict on a stored state that waits, such
as `fixing` after a round that ended waiting for CI, or `failed` after a failed review, starts no
conflict round: a failed item waits for a person, and a due fix round merges the base branch itself
(`NoConflictRoundAfterAFailedRoundTest`).

It decides when a plan, implement or fix stage runs again after its agent stopped at a usage
limit or on a transient error (`stage_limited`, `stage_transient`, called by `report`), and when
a paused or waiting run starts at its time (`resumes`, called by `maintain.resume_one`), a hold
on the issue included. All three decide on the stored state alone: the pending agent run that the
stop's result answers, the `again.transient` count that the runs again are counted from, and the
limit or `time` wait that a resume's tick names. A hold goes first as `held` only when the
stored state is not held already, as the engine ignores a second one. A transient stop of publish
goes as a transient stop of the stage's agent. A reset stays the host's to give. A `report` run
again in the same run, after it stored the stop, sends nothing: the stored recent events hold this
run's (`_ran_here`), so it carries out the wait that the state holds, or starts nothing when a
later event came after this run's (`MOVED_ON`).

A fix round whose `setup` command stopped on a head that GitHub shows behind its base branch is
sent with that observation, and the engine may answer an update of the branch instead of a run
again (`stage_transient` with `behind` and `setup`): the host carries it out and sends its result
(`setup_updated`, called by `report._setup_update`), and the engine answers the fix again on the
new head, or the first wait of `retry.wait_minutes` when GitHub refused the update. When the
engine starts no update, its answer says why (`updateWithheld`), which `stage_transient` hands out
through `seen` for the round's comment: the host words the reason and checks none of it.

It decides what follows an untrusted edit that stopped the implement or fix round of a `/nexkit go`
or a fix command before its agent started (`stage_untrusted`, called by `report._untrusted_stop`):
the host sends the stop, which only it sees from who edited the issue, as an `untrusted` result of
the round's pending agent run, and the engine answers `failed` with attention `untrusted`, giving
an automatic fix round's count back. It decides on the stored state alone. A plan's untrusted stop
does not reach the engine, so the stored state still holds its plan run, which a writer's vouch
starts again (`vouched`).

It decides what follows a command that autopilot started and lost, whose run GitHub never
started, or that ended without a report, or that handed the work on to a run that never started
(`autopilot._again`, called by `_reportless` and `_handed_on`): `lost_again` decides on the
stored state alone and counts the losses from its `again.lost`, never from autopilot's record.
It sends `actionLost` at the time of the last start on the pending action that the stored state
holds for the command (a `runAgent` of its stage, or `runChecks` for a review), and the tick of
the wait that follows when that wait is due already, both as one write, and carries out the start
again, the wait or the person. A loss that the stored state counted already, with a `time`
wait, sends only that wait's tick once it is due, and before then says when
autopilot starts the command again and sends nothing. A stored state that holds neither carries
out its attention, an `outage` that waits for a person. A lost command that is not a plan, whose
stored state holds only a pending plan run, was replaced by a plan after a person's comment: the
step starts `/nexkit plan` and sends nothing. A lost `/nexkit go` whose round published its pull
request, whose stored state therefore holds a pending `runChecks` for that open pull request,
starts `/nexkit review` on it instead, which `route` accepts where it refuses a go. So does a
`/nexkit fix` whose report a GitHub rate limit stopped, after its round pushed its commit. The
ids hold the id of the pending action that the loss ends (`lost-<n>-<action id>`,
`lost-tick-<n>-<action id>`), which the engine never gives twice, so the sweep's preview and the
step run send the same ones, the engine counts each loss once, and a loss after work ended is no
repeat of an earlier one. The host gives the waits of
each loss (`lostWaits`): the first only for a start that may run only once more (the record's
`once`), none for a person's command, so that both wait for a person, with no tokens made up.
What counts as lost stays `autopilot`'s, as does the choice of autopilot's record.

The three results of a merge (`required_failed`, `accept_answer`, `update_failed`) decide on
the stored state alone. A result names the pending action that it answers by its id and its
change version (`_pending_action`): the `accept`, or the `updateChange` of a branch update that
GitHub refused. When the stored state holds no such action the decision is refused, with the
reason that the item has no pending action to answer, nothing is stored, and the merge waits for
a person. The ids of the result events include the action's id (`accept-<pr>-<action id>`), so
that the second refusal of the same commit, answering the next `accept`, is not taken for a
repeat of the first.
The fix rounds used, the conflict rounds, the updates and the start of the wait for required
checks are the stored ones, and the counts in a round's comment only word them.

It decides what the merge finds too (`report.merge_pull`, `autopilot._merge_step`):
`change_seen` sends a pull request that a person merged first, a change that its base branch
already holds, and a commit that a person pushed while the merge waited, as observations, and the
item ends or its new head is checked as the engine answers. `checks_waited`, `refusal_cleared`
and `change_seen` decide on the stored state alone, and the ids of their events carry the revision
that they were decided on, so that each sweep's event is new to the engine. A merge that goes
through is stored as the `accept` action's `accepted` result whether or not the issue has a parent
(`report._merge_stored`): when the engine refuses it, nothing is stored and the run only warns,
since the merge happened either way. Once GitHub shows an item closed, the `close` that its stored
outbox holds is stored as finished (`close_done`), by the run in the item's own group that sees
it: the merge's `report`, the `step` run of a parent that its last part closed
(`maintain.record_part_end`, the `parents` task) and the item's own `issues: closed` run, so that a
closed item keeps no `close` pending. A close that failed stays pending. An implement round that
finds no change is needed (`no_change_found`, called by `report._no_change`) and a fix round that
finds its change on the base branch (`on_base_found`, called by `report._already_on_base`) reach it
too, and close only when it ends the item as `noChange`; both decide on the stored state alone.
`no_change_found` sends the round's result, with the agent's finding, as the result of the implement
`runAgent` that the stored state has pending, and `on_base_found` sends the empty change on the
stored fix round. The `report` of the item's group stores the answer of both in the item's state;
with no configuration, or with no state to decide on, both raise `Refused`. Every parent's end
goes through it: `part_ended` sends the end of a part to its parent's stored state, at every level
and on every close of the part (a merge, a person's close, a change already on the base branch, no
change needed, autopilot's sweep), and the parent ends only when every part ended and one was
completed, under `parentEnd`. It builds no document from GitHub's sub-issues. Before the part's
own end, one row sends the end of every other sub-issue that GitHub shows closed and the stored
parts still hold as open, so that an end that never reached the parent's group still counts, and,
while the stored state waits for its parts to
be filed (`createParts`), the result that names the sub-issues autopilot filed, and for a revised
split the dropped parts that are still open (`kept`), which `parts_revised` reports as soon as
autopilot carries the revision out. Two guards only keep a parent open: a sub-issue that GitHub
shows open and the stored parts do not list, such as an eleventh or one added after the split
(but not the parts that a pending revision adds), keeps it open, and a parent whose stored state is
not `split`, because it was stored before it had sub-issues, is refused, so that a person decides
its end (the merge's own `accepted` result is stored before, whatever its parent). A parent whose
own plan found no change is refused there too, when a sub-issue closes, but its own `step`
closes it as the plan decided (`autopilot._assess` skips the parent rule for it). The
run of the part only previews that answer, and sends the end
to the parent's group as a `step` event with the note `part N` (`maintain.send_part_end`); the
run that takes it there stores the row in the parent's state (`maintain.record_part_end`),
and so does the `step` run of a parent whose parts are all closed. Only the facts GitHub knows,
such as parts never filed as sub-issues, stay with `maintain.close_parent`.

Every round's checks and review reach it (`round_ended`): a review that paused at a usage
limit, a review that stopped on a transient error, a review that failed, and a person's own pull
request, which is only reviewed. It finds the checks
that failed the same way before and after a fix round, which the state comment keeps, and
names those that the fix round `route` starts diagnoses (`diagnosis`): an automatic round that
NexKit dispatches takes them from the `diagnose` list of the `runAgent` fix that the engine
started for it, or of its pending one that the stored state holds and the dispatch carries out.
It asks the engine nothing. A retried or resumed round with nothing pending, and a round that
carries out a person's pending fix, diagnose the repeated checks that the round's comment
records, as many as the engine
diagnoses at most (`DIAGNOSES`). A round whose commit
conflicts with its base branch starts the round that resolves it, within
`conflicts.max_rounds`, unless a label holds the issue, which keeps it back until the sweep
finds the label gone (`conflicting`, `conflicts_released`). `conflicting` decides on the stored
state alone: the publish result of the conflicting commit answers the stored `publish` that the
round's report left pending, and for a stored state with no `publish` pending the conflict goes
as an observation of the head instead. When an implement or fix round
ends, its publish job stores the agent's result and then the publish result in one write
right after it pushes the commit (`publish.store_round`, `round_published`), each only while the
stored state has that action pending, except the publish result of a commit that conflicts,
which `conflicting` sends. The stored state then waits for the round's checks on the published
head while they run, and a fix round's record of the head it changed and of changing nothing is
in it. The `report` finds the round stored and sends nothing again, or stores it when the
publish job could not. The checks and the review are then decided on the stored state alone,
which says what goes next: with `runChecks` pending, a hold, then the checks' result, then the
review's; with the review's agent pending, as after a lost run of it, only the review's result,
since the engine took the checks already. A review that runs again after a usage limit or a
transient stop has the checks pending again, since the engine asks for them first, so the checks
that the new run ran are decided before its review. With neither, or with no state, the round is
refused and waits for a person with that reason.

It decides the start of the first plan of a new issue too (`first_plan`, called by
`autopilot._first_plan`): it decides on the item's stored document (`decide`), or on the created
state in memory when none is stored, and refuses with no configuration. It first sends
`blockerClosed` for each stored blocker wait whose blocker no longer blocks the issue, since GitHub
gives the issue no event when its blocker closes. It then sends a `requested` start with no
person, named `start-<n>-<revision>` after the stored revision so that a later start is never taken
for a duplicate, and dispatches `/nexkit plan` only when the engine answers with a plan run. When
the stored state still holds a plan run that never started, which is the engine's own answer, the
plan starts and the engine is not asked. A plan run that started never starts again here: a plan
that stopped reaches the engine as a failure (`stage_stopped`) and waits for a person. The host's
checks of a hold, trust, blockers and waves come first, so the engine is never asked for a held or
blocked issue.

It decides what follows a writer's vouch after an untrusted edit stopped a round or a merge
(`vouched`, called by `autopilot._vouched`): it decides on the item's stored state alone, which
holds `failed` with attention `untrusted` or, for a merge, `ready`, or on the created state in
memory when none is stored, and refuses with no configuration. It sends the writer's newer `/nexkit
trust` as a `requested` `trust`, and starts a plan, an automatic fix round, or the
checks and review, as the engine answers. When the item's own run already took the vouch (`take`
stored it), it carries out what the state holds instead of sending it again, and it starts the plan
run that a stored state still holds after a plan that an untrusted edit stopped. A pull request with
no automatic fix round left waits for a person. Every start that autopilot makes follows an answer
of the engine (`tests/test_autopilot.py` and `tests/test_answers.py`).

It decides what a writer's approval of a NexKit pull request does too (`approved`, called by
`maintain.send_approval` and `maintain.merge_approved`): it sends the approval as a `changeApproved`
named `review-<id>` after its review, the name that `take` gives it, on the item's stored document
(`decide`), or on the created state in memory when none is stored, and refuses with no
configuration. It merges, accepts the checklist items a person decides or starts nothing as the
engine answers. When the stored state already holds that name, because `take` stored the review in
the item's group, the stored answer is carried out and the engine is not asked again: a pending
`accept` merges (so does a hold on the accepting item, which `merge_approved` then says), and
attention `accept` accepts the items, unless a change of requirements stands, which no approval
ends (the engine's `needPerson` names the one that no fix round carries with its cause
`requirementsUncarried`, where the approval's own run replies on the pull request). A hold, an
implement round that still runs, a pull request with no round and a round whose outcome takes no
approval stay the host's. An engine that refuses to answer leaves GitHub as it was.

It decides which of the issues that may start do, and in what order, too (`sweep`, called by
`autopilot.preview`): the start steps without a pull request go to the engine's `sweep` call, with
the issues in progress as `running`, each issue's labels as its tags, its milestone's place in
due-date order as its group, its wave and whether pull requests wait for it as a bug issue about the
default branch, and no account at a usage limit. The host says each wait in the GitHub host's own
words, and an engine that refuses the sweep leaves each issue that would start waiting for a person.

It decides whether a person's command starts its stage, too (`command`, called by
`route._decide`): a `/nexkit` comment, a *Request changes* review and each dispatch of a
command that NexKit sends. It carries out the answer that `take` stored for the run's own
command and does not send it to the engine again, which would take it for a duplicate, so each
command is stored as one revision. A command that an earlier run took (its event is in the
state's events seen) starts nothing and gets no reply; another command taken in this run that
already started a stage refuses it. A dispatch that NexKit sends (its `auto` input names a
kind) carries out the action that the stored state has pending for it (`_carried`: a `plan` or
`implement` or `fix` `runAgent`, or the `runChecks` of a review), which the engine already
decided and stored. The run first stores `actionStarted` for that action
(`dispatch-<run id>-started`) and carries it out only while the stored state still holds it: a
person's comment taken before the run began may have replaced it, and the dispatch is then a new
request, which the engine refuses.
The run asks the engine nothing else, so the same round dispatched again is never taken for a
duplicate. The first dispatch of a conflict round with
nothing pending asks the engine about the conflict instead (`base_moved` with `write`) and
stores the answer, the round marked under way (`rounds.conflictRound`), before it starts the
round, unless an earlier round on the same base commit ended (`route._conflicts_tried`), which
`route` drops before the engine is asked, so the stored state stays; a resumed or retried round is
under way already. The engine counts the round, in `rounds.conflicts`, when its agent's result is
stored. The first dispatch of a review that follows a branch update (its `auto`
input names `carry`, and neither `resumed` nor `retry`) stores the update before it looks for a
pending action, and starts the checks only as the engine answers them (`_branch_updated`). Any
other command, a person's own dispatch and a dispatch with nothing pending too, is a new request,
named `dispatch-<run id>`, decided on the stored state, which a run of the item's group stores
(`decide`). An automatic fix round dispatched with nothing pending (its `auto` input names
`true`, and not `conflicts`, `retry` or `resumed`) says so in its request, and the engine counts it
and marks it automatic as it does its own due round, and its fix run is added to `carried` for
`diagnosis`; a person's dispatch stays a person's round.
A command whose own run a newer run replaced starts in the run that ran, when that run's own event
starts nothing (`route._taken_start`). No document built from GitHub's markers decides a
command: the stored state does, or the created state in memory when nothing is stored. It
holds the facts that `route` once read: whether the issue or pull request is open, the latest
plan, an open pull request and the round that opened it, and the base branch that already holds
the change, which `command` sends as an observation. The host starts only the stage that the
engine answers; a change that the engine ends as `noChange` goes to the `on_base` task. An open
pull request for `/nexkit plan` or `/nexkit go` is the engine's to refuse (reason `openChange`),
and `route` says it in the GitHub host's own words ("Pull request #N is already open"); so is a
command on an item
whose state does
not take it, such as `/nexkit fix` on an item with no change, which `route` refuses with the
engine's reply. An engine that refuses, or answers another stage, starts nothing, and the
person gets a reply. A closed issue or pull request, which a state comment outlives, a fork, a
person's pull request, which takes no `/nexkit fix`, an unknown command and an implement round
that still runs for a person's command (`route._one_round`) stay host checks: the reply to a
command on a closed item is the GitHub host's own ("The issue is closed", "The pull request is
closed"),
given before the engine is asked, and `take` only moves its cursor past such a command or
*Request changes* review, so that no command changes a closed item's stored state. When the
configuration did not load, `route._decide` answers a command, a *Request changes* review or a
dispatch with the configuration error before the engine is asked, and `command` and
`closing_command` raise `Refused`, since the engine needs the policies of the configuration.

A writer's `/nexkit plan` or `/nexkit go` whose note picks the option that only closes the issue,
among the questions that the stored state waits for (a blocked round's, or the plan's, as the
state's attention names them), closes it as not planned with no agent run, but only the engine
decides that, and it closes only on an answer. So `take` stores such a command as an `answered`
event while the state has no change (`_command_answer`), as it does a plain comment that picks
that option (`_closing_answer`), and `route._decide` carries out the `close` that this stored
(`closing_command`, which hands the `maintain` job its `close_answer` task), before it asks the
engine about the command: a run whose own comment is not among the events taken, and one whose
event an earlier run took, only previews the answer on the stored state and stores nothing. A
closing command whose run a newer run replaced is carried out by the run that ran, as any command
is (`route._taken_start`). With an open pull request the engine closes nothing on an answer, and
the command goes to its round as it is.

An item whose document or event the engine refuses waits for a person, and no other item is
held up by it.

Every run in an item's group first stores the item's first state when it has no state comment
(`store_created`): an open item's first state as a new work item, at revision 1. It then
takes the item's events (`take`, both called by `cli._take` from `nexkit route`): it answers every
comment, review and hold-label change of the item after the cursor in its state comment, oldest
first (a hold label's adding only when autopilot takes the issue, as autopilot reads a hold label
(`autopilot.held`)), so that
a command whose run a newer one replaced is still answered, and a run whose writes keep losing
fails and leaves its event for the next run. It passes over a command and a review of
a closed issue or pull request, which no stage follows. A state comment that someone other than
the App changed stores and takes nothing: the item waits for a person. So does a state comment
whose document the current schema refuses: the run stores and takes nothing for it, warns, and
the item waits for a person.

The decisions after a plan (`after_plan`, `plan_finished`), for a new issue's
first plan (`first_plan`), after a writer's vouch (`vouched`), at a merge (`required_failed`,
`accept_answer`, `checks_waited`, `refusal_cleared`, `update_failed`, `change_seen`), after a
blocked or failed `/nexkit go` (`after_go`, `round_carried_on`), after a stopped or timed-out round
(`stopped`, `stop_carried_on`), at a usage limit, a transient error or an untrusted edit
(`stage_limited`, `stage_transient`, `setup_updated`, `stage_untrusted`), when a resume comes due
(`resumes`), for a lost command (`lost_again`), on a person's command (`command`), on a closing
command (`closing_command`, which carries out the `close` that `take` stored, or previews when
nothing was taken, and the `maintain` job closes), on an approval (`approved`: the `step` run of the
item's group stores it, and the approval's own run in `approved-N` previews), at an item's end and a
parent's end (`no_change_found`, `on_base_found`, `part_ended`, as above) and about a pull request's
rounds read the item's stored state document (`stored`: the document in its state comment, or the
created state in memory when it has none) and send their event through `decide`, or their events in
a row through `decide_all`. The ones about its rounds are a round's end (`after_round`,
`round_ended`), a conflict (`conflicting`, `conflicts_released`, `base_moved`), the end of a wait
for a hold or the base branch (`released`, `base_passes`) and which rounds count (`stopped_counts`).
The checks and the review of a round are two events that GitHub shows apart, so `round_ended` stores
two revisions, and so does a wait's end that has a head to observe first. The conflict rounds used
are the stored `rounds` (`_stored_count`). A conflict round that the push run, the schedule, another
item's merge or a round's report starts is marked under way by the run it starts (`command`), and
counted when its agent's result is stored, so the stored count is current when the next decision
reads it.

The plan's `report` sends the plan's result once for every item with a stored state, under the
item's own policies (`plan_finished`), naming the plan run that the stored outbox holds
(`pending_id`) and echoing its change version, and stores the answer, whatever it is. The mention
and autopilot's carry-on (`plan_carries_on`) both read that one answer. The sweep
and the step run (`after_plan`) send the engine only what it has not seen: the plan's result
while the stored state waits for that plan run and has seen neither its result nor a comment after
the plan, and a collaborator's comment after the plan that the state has not taken, and carry out
the stored outbox (a close, a split, a start, with autopilot's answers when the outbox shows them,
or a wait for a person). The marks of a new plan are autopilot's record before the answer and the
stored `asked` after it. A round's checks and review decide on the stored state alone, and the
counts of automatic fix rounds and of a transient review's runs again are the stored `rounds` and
`again`, never the round's command or the pull request's state comment. The end of a wait is the
release
of a stored hold (`_release_row`), autopilot's start for a stored state that waits only to start,
or, when `take` released the hold already, the stored pending action. Whether a stopped round
is counted is the stored `rounds.toCount` and the pending fix run, never a flag of its caller,
and a round whose result `stop_carried_on` stored in the same run sends nothing more, which the
stored events seen show. In a conflict, the hold label goes first as a `held` event
while the stored state is not held, and the conflict follows.

A row of events, such as a hold and then the stop, or a round's result and then a comment, is one
write: the state after the last event, at the revision read plus one. So is every answer that
`item_state.apply` stores, `take`'s included, however many events it holds. A tick of a resume names
the wait of the document it is decided on (`wait_id`). A run in the item's group stores the answer
(`write`: the `report` after a stage, a round or at a merge, the `step` run, the approval's merge,
and the `step` that starts a due resume, `maintain.resume_one`), only on top of an existing state
comment, at the next revision, with `item_state.apply`: a write that lost reads the state again,
waits and decides again, and when every try lost, the run warns and carries out the answer anyway,
which the next decision stores again. One job outside that group stores too: the job that sent a
`step` run that GitHub never started, twice in a row, stores the engine's answer that the item's
stored agent run is lost (`step_lost`), since nothing runs in the group during an outage. Any other
run outside that group only previews: the sweep, `nexkit status`, the push run, the hourly schedule
and another item's merge, which decide `base_moved` and `stopped_counts` in groups of their own,
and the `resume` run, which only sends the `step`. `diagnosis` reads the
`diagnose` list of the fix run that the engine answered, or the repeated checks that the round's
comment records: it asks no
engine and stores nothing. None of them is an answer of the item, so the conflict round that the
push run, the schedule or a merge dispatches, the review after a branch update and the give-back of
a stopped automatic fix round are stored by the run that they start in the item's group (`command`),
so that the stored `counted`, `conflicts` and `updates` are current after such a stop. With no
configuration, every decision (`decide`, `decide_all`) raises `Refused`, before it reads or stores
anything, and the engine is not asked, as do `lost_again`, `resumes` and `plan_finished`.
`plan_finished` raises it too when the engine takes the plan's result for nothing, since no plan run
of the item waits for it. An item with no state comment stores nothing here, since only
`store_created` posts the first one, and one whose state comment someone other than the App changed
is refused (`autopilot.changed_comment`), except for a writer's `/nexkit plan` or `/nexkit go`,
which `set_aside_state` lets set it aside first. `pending_id` names the action of the outbox that a
result answers. A merge that waits for required checks keeps the time of its first wait in the
stored document across the sweeps' previews. `accept_answer` sends the events that the host read
before the merge's result, such as a head that moved, and then the result, as one row, stored as a
single write: the result names the `accept` that was pending before the row, which a head that moved
cancels in the engine, and the engine then ignores it.

No module outside `nexkit/engine/` writes on GitHub without an answer of the engine before it:
`tests/test_answers.py` reads their code and fails on a dispatch, a merge, a branch update, a close,
a cancel or a rerun that none comes before.
"""

from __future__ import annotations

import contextlib
import os
import re
import time

from . import (
    autopilot,
    item_state,
    pauses,
    program,
    progress,
    protocol,
    refusal,
    report,
    textutil,
    usage,
)
from . import config as configuration
from .checks import failing_signatures
from .github import TRUSTED_ASSOCIATIONS, GitHubError
from .protocol.size import BLOCKERS, DIAGNOSES, LONGEST, MOST
from .report import TOO_LARGE
from .route import COMMENTED, resume_kind
from .schema import filled
from .state import (
    MAX_PARTS,
    PART_CHANGE_CHAIN,
    PART_CHANGE_UNSAFE,
    PLAN_MARKER,
    asked_last,
    by_bot,
    changed_by,
    closing_answer,
    closing_option,
    latest_plan,
    part_number,
    plan_data,
    plan_profile,
    plan_record,
    planned_parts,
    protected_of,
    questions,
    recommended_option,
    replanning_options,
    run_comments,
    waiting_answer,
)

# A runner's result that spent nothing the host knows: `spent` fills it from `run.json`.
AGENT = {
    "tokens": None,
    "limit": None,
    "transient": False,
    "noResult": False,
    "error": None,
    "session": None,
    "changeVersion": None,
    "timedOut": False,
    "seconds": None,
}
# What the runner's result says an agent spent, which the engine adds to the item's `used`.
SPENT = ("tokens", "seconds", "session")


def spent(ran):
    """`AGENT` with what the runner's result `ran` (`run.json`) spent, when it fits the protocol;
    otherwise `AGENT`. The rest of the result is sent as it was."""
    if not isinstance(ran, dict) or protocol.check(
        ran, "actions/runAgent.result.schema.json", "run.json"
    ):
        return dict(AGENT)
    return {**AGENT, **{key: ran[key] for key in SPENT}}


# What the engine asks a plan once more for, as autopilot's record keeps it.
REMEMBER = {"fewer": "fewer_asked", "parts": "parts_asked", "titles": "titles_asked"}
# The time of an event that GitHub gives no time for.
NO_TIME = "1970-01-01T00:00:00Z"
# What a person does about an issue whose next step the engine refused to decide, by the cause of
# the refusal (`Refused` and its subclasses, `STEPS`).
DECLINED_DO = (
    "read why below, then carry the issue on with `/nexkit plan` or `/nexkit go`, and report a "
    "NexKit issue with the refusal if that command is refused the same way"
)
# The same for an issue that has an open NexKit pull request, which `/nexkit plan` and
# `/nexkit go` do not carry on (`{pull}` is its number).
DECLINED_PULL_DO = (
    "read why below, then carry pull request #{pull} on with `/nexkit fix <instructions>` or "
    "`/nexkit review` on it, which also checks a commit that you pushed to its branch, and "
    "report a NexKit issue with the refusal if that command is refused the same way"
)
# The same where the engine refused to decide what follows a merge that NexKit tried: the item
# stays `accepting`, where `/nexkit fix` starts nothing and `/nexkit review` starts only after a
# commit that a person pushed. A person merges the pull request, or pushes and asks for a review.
DECLINED_MERGE_DO = (
    "read why below, then merge the pull request yourself, or push a commit to the pull "
    "request's branch and comment `/nexkit review` on pull request #{pull}, and report a NexKit "
    "issue with the refusal if the review is refused the same way"
)
# The same where the engine refused the failed update of the branch: the item still holds the
# update as pending, so a commit that a person pushes is not reviewed, and only a merge is left.
DECLINED_UPDATE_DO = (
    "read why below, then merge the pull request yourself, since no command carries pull request "
    "#{pull} on while the item holds the update of its branch, and report a NexKit issue with "
    "the refusal"
)
UNREAD_DO = (
    "once GitHub answers again and NexKit's configuration loads, carry the issue on with "
    "`/nexkit plan` or `/nexkit go`"
)
UNREAD_PULL_DO = (
    "once GitHub answers again and NexKit's configuration loads, comment `/nexkit review` on "
    "pull request #{pull}"
)
UNFIT_DO = (
    "report a NexKit issue with the refusal below, as "
    "docs/troubleshooting.md#nexkit-stopped-on-exception says; no command carries the item on"
)


class Refused(Exception):
    """The engine refused an item's document or event, or answered nothing that the host
    carries out. Code in `nexkit/` raises one of its subclasses, which name the cause that picks
    the step of the reply (`STEPS`); this class stands only in `except` clauses, and for a
    refusal with no cause, such as a string, which is taken as `Declined`."""


class Changed(Refused):
    """Someone other than the App changed a comment of NexKit's, so its markers count for
    nothing."""


class Unread(Refused):
    """GitHub or the configuration could not be read, so the engine was not asked."""


class Unfit(Refused):
    """The stored state, or the engine's answer, is one that the host cannot carry out."""


class Declined(Refused):
    """The engine refused the event or the document it was asked about."""


# The step of a refusal, by its cause: (without a pull request, with an open NexKit pull request
# whose number `{pull}` stands for). A command that the cause refuses again is never named.
STEPS = {
    Changed: (autopilot.CHANGED_DO, autopilot.CHANGED_PULL_DO),
    Unread: (UNREAD_DO, UNREAD_PULL_DO),
    Unfit: (UNFIT_DO, UNFIT_DO),
    Declined: (DECLINED_DO, DECLINED_PULL_DO),
}
# The cause of each reason code of the engine's step answer (`protocol/v1/calls/step.answer`),
# in words for a reply, as docs/engine-events.md#why-the-engine-starts-nothing gives it. `None`
# stands for an answer with no reason, such as a refusal that the host makes after a branch
# update; a code that is not listed is taken as `wrongState`.
REFUSAL_WORDS = {
    "duplicate": "the engine already took this request",
    "ended": "the item has ended",
    "reviewOnly": "the item is review-only and takes no such request",
    "running": "an agent run or checks of the item are running",
    "notStarted": "an agent run or checks of the item have not started",
    "openChange": "the item already has a change",
    "changeMissing": "the item has no change to fix or review",
    "otherPlan": "the go names a plan other than the one that waits",
    "held": "a hold keeps the work back",
    "blocked": "a blocker keeps the item from starting",
    "conflictRoundsUsed": "no conflict round is left",
    "conflictsToPerson": "the conflict policy leaves a conflict to a person",
    "wrongState": "the item's state takes no such request",
    None: "the item's state takes no such request",
}
# Where a refusal happened, when its step differs from its cause's (`refused_parts`): at the merge
# of an open NexKit pull request, or at the update of its branch that the engine asked for.
AT_MERGE, AT_UPDATE = "merge", "update"
AT_STEPS = {
    AT_MERGE: {Declined: DECLINED_MERGE_DO},
    AT_UPDATE: {Declined: DECLINED_UPDATE_DO},
}


def item_profile(cfg, comments):
    """The profile that the item's runs use: the latest plan's, or `default_profile` when no plan
    names one, and None when there are no profiles or the name is no longer in them. It mirrors
    `route.with_profile`."""
    if not cfg["profiles"]:
        return None
    plan = latest_plan(comments)
    record = plan_profile(plan) if plan else None
    name = (record["profile"] if record else None) or cfg["default_profile"]
    return name if name in cfg["profiles"] else None


def item_taken(gh, cfg, number):
    """Whether autopilot takes issue `number` now: it is on, and the issue is in its scope and
    from someone it trusts. False when GitHub cannot be read."""
    if not autopilot.takes(cfg):
        return False
    try:
        return bool(autopilot.taken(gh, cfg, gh.issue(number)))
    except GitHubError:
        return False


def policies(cfg, profile=None, taken=None):
    """The engine's policies for the GitHub host's configuration
    (docs/engine-hosts.md#what-a-host-decides). `profile` is the profile that the item's runs
    use (`item_profile`): its stage settings give the budgets and agents of every stage but
    triage, which no profile changes. `taken` says whether autopilot takes the item
    (`item_taken`); it defaults to whether autopilot is on, and an item that it does not take
    gets the policies without autopilot: a person approves its plan, and nothing replans,
    splits or waits for a lost run."""
    taken = autopilot.takes(cfg) if taken is None else taken
    variant = configuration.with_profile(cfg, profile) if profile in cfg["profiles"] else cfg
    stages = [
        stage
        for stage in ("triage", "plan", "implement", "fix", "review")
        if stage == "fix" or stage in cfg["stages"]
    ]

    def agents(stage):
        if stage == "plan" and cfg["profiles"]:
            # Triage chooses the profile inside the plan job, so the runner chooses these.
            return {"agent": None, "model": None, "effort": None}
        settings = configuration.stage(cfg if stage == "triage" else variant, stage)
        return {key: settings[key] for key in ("agent", "model", "effort")}

    return {
        "planApproval": "autoWhenClean" if taken else "person",
        "reviewAfterFailingChecks": "always",
        "accept": "autoWhenPassed" if cfg["merge"]["auto"] else "person",
        "fixRounds": cfg["fix"]["max_auto_rounds"],
        "whenRoundsRunOut": "person",
        "conflicts": "resolve" if cfg["conflicts"]["auto_resolve"] else "person",
        "conflictRounds": cfg["conflicts"]["max_rounds"],
        "answers": cfg["autopilot"]["answer"],
        "afterFailure": "replan" if taken else "person",
        "splits": taken,
        "splitParts": cfg["autopilot"]["max_parts"],
        "splitDepth": cfg["autopilot"]["max_depth"],
        # A writer's change to a split issue plans it again, and the host carries out the
        # revision (`autopilot.revise`). `_split_policies` turns it off for a split made by hand.
        "reviseSplits": taken,
        "retryWaits": list(cfg["retry"]["wait_minutes"]),
        "lostWaits": [int(wait.total_seconds() // 60) for wait in autopilot.AGAIN] if taken else [],
        # Triage has a time only when there are profiles to choose from.
        "budgets": {
            stage: {
                "seconds": configuration.stage_minutes(cfg if stage == "triage" else variant, stage)
                * 60
            }
            for stage in stages
        },
        "agents": {stage: agents(stage) for stage in stages},
    }


def parent_policies(cfg):
    """`policies` with `parentEnd`, which only a split parent's decision reads: `whenPartAccepted`
    with `close_parent_issues`, else `person` (docs/github-host-policies.md)."""
    end = "whenPartAccepted" if cfg["close_parent_issues"] else "person"
    return {**policies(cfg), "parentEnd": end}


def _split_policies(gh, number, found, state, cache):
    """`found`, the policies for the item `number`, with `reviseSplits` off when its stored
    `state` lists parts that autopilot did not file: a split made by hand has no part that
    NexKit may rewrite. A split whose parts are still being filed (a pending `createParts`) keeps
    the policies. `cache` is a list that the answer of `autopilot.filed_split` fills the first
    time it is needed, so that one call reads the sub-issues at most once."""
    if not found.get("reviseSplits") or not (state or {}).get("parts"):
        return found
    if any(action.get("kind") == "createParts" for action in state.get("pending") or []):
        return found
    if not cache:
        cache.append(autopilot.filed_split(gh, number))
    return found if cache[0] else {**found, "reviseSplits": False}


def step(state, event, found_policies):
    """The engine's answer to `event` on `state`, from the `nexkit-engine` program, which reads
    the request as JSON on standard input; `Refused` when the engine refuses it or the program
    fails."""
    request = {
        "protocol": 1,
        "call": "step",
        "state": state,
        "event": event,
        "policies": found_policies,
    }
    found = program.call("step", request)
    if "error" in found:
        raise Declined(found["error"])
    return found


def refused_reason(error, pull=None, at=None):
    """Why an issue waits whose next step the engine refused to decide. With `pull`, the number
    of the issue's open NexKit pull request, what to do names that pull request. With `at`, a key
    of `AT_STEPS`, it names the step of that place (`refused_parts`)."""
    return autopilot.person(*refused_parts(error, pull, at))


def refused_parts(error, pull=None, at=None):
    """(do, why) of `refused_reason`: the step is that of the error's cause (`STEPS`), with an
    open NexKit pull request `pull` or without one. An error with no cause, such as a string, is
    taken as `Declined`. With `at`, a key of `AT_STEPS`, the engine refused at the merge of `pull`
    or at the update of its branch, and a cause that has a step of its own there gives it."""
    why = f"NexKit's engine refused to decide its next step: {autopilot.quoted(str(error))}"
    cause = next((cls for cls in STEPS if isinstance(error, cls)), Declined)
    do = STEPS[cause][1 if pull else 0]
    if pull and at:
        do = AT_STEPS[at].get(cause, do)
    return do.format(pull=pull) if pull else do, why


def _reason(answer):
    """The engine's reason that `answer`, a step answer, gives for starting nothing, as
    `{"reason", "waitFor"?, "attention"?, "state"?}`, or None when the answer has none. It only
    passes the fields on. When the answer's state waits for a person (it holds an attention) and
    is not a person's own pull request (`reviewOnly`), `attention` and that `state` come along:
    the attention in an answer is always the wait in force, since the engine clears it on every
    move to a new state."""
    found = {key: answer[key] for key in ("reason", "waitFor") if key in answer}
    state = answer.get("state") or {}
    attention = state.get("attention")
    if "reason" in answer and attention and state.get("itemKind") != "reviewOnly":
        found.update(attention=attention, state=state)
    return found or None


def conflict_refusal(gh, cfg, item, pull, base, why=None):
    """Why the engine started no round for NexKit's own first dispatch of a conflict round on
    pull request `pull`, for the log of the run that ends quietly (`route._decide`). It is worded
    only from `why`, the engine's reason for the refusal (`_reason`) or None, and reads nothing. It
    says the automatic conflict rounds are used up only when the engine's reason is
    `conflictRoundsUsed`, with `conflicts.max_rounds`, and otherwise that a person decides, with
    the cause in words (`REFUSAL_WORDS`)."""
    code = (why or {}).get("reason")
    if code == "conflictRoundsUsed":
        limit = cfg["conflicts"]["max_rounds"]
        return (
            f"#{pull} conflicts with `{base}`, but its {limit} automatic conflict rounds are "
            "used up, so NexKit started no round and a person decides."
        )
    return (
        f"#{pull} conflicts with `{base}`. NexKit's engine started no conflict round for it "
        f"({REFUSAL_WORDS.get(code, REFUSAL_WORDS[None])}), so a person decides."
    )


def _named_run(run):
    """The run that the engine's `waitFor` names, as the reply words it: an agent run by its
    stage, id and commit, and checks by their id and commit."""
    version = textutil.inline(str(run.get("changeVersion") or "")[:7])
    if run["kind"] == "runChecks":
        return f"the checks {textutil.inline(run['id'])} of {version}"
    return f"the {run.get('stage')} run {textutil.inline(run['id'])} for {version}"


def command_refusal(gh, cfg, item, command, pull=None, why=None):
    """The reply to a writer's `/nexkit {command}` on work item `item` for which the engine
    started nothing. It is worded only from `why`, the engine's reason for the refusal,
    `{reason, waitFor?, attention?, state?}` or None (`command`), and reads no stored state. A
    step never names the command that it replies to, since that command started nothing.

    When the reason is `running` or `notStarted` and `waitFor` names the run, the reply names it
    (`_named_run`): a started run is waited for, and an autopilot sweep lets an agent run that has
    not started go. With `pull`, the number of the item's open NexKit pull request, a run that has
    not started is carried on by a push followed by `/nexkit review`, and the reply points to the
    pull request's own steps, never to `/nexkit plan` or `/nexkit go`. For any other reason, or
    none, a pull request gets merging it, or a push followed by `/nexkit review`
    (`DECLINED_MERGE_DO`). Without a pull request, a `go` gets `/nexkit plan`, which plans the
    issue again, and anything else says to report a NexKit issue (`Unfit`). The cause is in words,
    from `REFUSAL_WORDS`, and never a stored state's name.

    When the engine names no run and `why` holds an attention, the item waits for a person: the
    reply is that wait's step and why, as `nexkit status` words it (`attention_words`, with
    `pull`), followed by one sentence that the command started nothing, with its cause. That
    sentence names no command. The attention comes from the engine's answer, not a stored
    state."""
    code = (why or {}).get("reason")
    attention = (why or {}).get("attention")
    run = (why or {}).get("waitFor") if code in ("running", "notStarted") else None
    nothing = f"it starts nothing for `/nexkit {command}`"
    found = f"{nothing}: {REFUSAL_WORDS.get(code, REFUSAL_WORDS[None])}"
    # Without a pull request, the reply names no `/nexkit` command that it did not choose.
    asked = f"`/nexkit {command}`" if pull else "this command"
    if run is None:
        if attention:
            cause = REFUSAL_WORDS.get(code, REFUSAL_WORDS[None])
            return textutil.followed(
                attention_words(attention, why.get("state") or {}, pull),
                f"NexKit starts nothing for this command: {cause}.",
            )
        if pull:
            return refused_reason(found, pull, at=AT_MERGE)
        if command == "go":
            do = "comment `/nexkit plan` on the issue, which plans it again"
            return autopilot.person(do, refused_parts(found)[1])
        return refused_reason(Unfit(found))
    named = _named_run(run)
    if code == "running":
        if pull and command in ("plan", "go"):
            # Once the run ends, the same command is refused for the open pull request.
            do = (
                f"wait for {named} to end, then use `/nexkit fix` on pull request #{pull}, or "
                "close it to start over"
            )
        else:
            do = f"wait for {named} to end, then comment the command again"
        return autopilot.person(do, f"NexKit starts nothing for {asked}: {named} is running")
    wait = ""
    if run["kind"] == "runAgent" and item_taken(gh, cfg, item):
        minutes = cfg["autopilot"]["lost_after_minutes"]
        wait = (
            "wait, as an autopilot sweep lets the run go once the item's state has not "
            f"changed for {minutes} minutes (`autopilot.lost_after_minutes`), then comment the "
            "command again"
        )
    held = f"the item already holds {named}, which has not started"
    if not pull:
        if wait:
            return autopilot.person(wait, f"NexKit starts nothing for {asked}: {held}")
        return refused_reason(Unfit(held))
    push = (
        f"push a commit to pull request #{pull}'s branch, then comment `/nexkit review`, which "
        "stops that run and checks the new head"
    )
    return autopilot.person(
        f"{wait}, or {push}" if wait else push, f"NexKit starts nothing for {asked}: {held}"
    )


# -- the document and the events -------------------------------------------------------


def _part_output(part, number):
    """The plan result's entry for the part `number` of the record's split. It carries `part`
    and `changed` only when the record holds a valid `part` (`part_number`), checked again since
    the record is read back from a comment; any other entry is a new part for the engine."""
    entry = {
        "title": part.get("title") or "",
        "body": part.get("body") or "",
        # A plan from before parts named their dependencies: each needs the one before.
        "depends_on": part.get("depends_on", [number - 1] if number > 1 else []),
    }
    kept = part_number(part.get("part"))
    if kept is not None:
        entry["part"] = kept
        entry["changed"] = part.get("changed") is True
    return entry


def plan_output(plan, data, run):
    """The plan's result, as the plan stage gives it, from the record `data` at the end of the
    plan comment `plan`, for what the engine decides from. `run` is the plan's run."""
    if data is None:
        # A plan from before NexKit kept its record: its run's attention says that it asked.
        asked = [{"question": "", "options": [], "recommended": 0, "closes": 0}]
        return _output(asked if run.get("attention") else [], False, [], [], "")
    asked = [
        {
            "question": item["question"],
            "options": item["options"],
            "recommended": _number(item["options"], item["recommended"]),
            "closes": _number(item["options"], closing_option(item)),
        }
        for item in questions(data.get("questions"))
    ]
    parts = [_part_output(part, number) for number, part in enumerate(data.get("split") or [], 1)]
    # The record keeps no part of a plan that lists more than a split files, only how many.
    missing = planned_parts(plan, data) - len(parts)
    parts += [{"title": "", "body": "", "depends_on": []} for _ in range(missing)]
    return _output(
        asked,
        bool(data.get("too_large")),
        parts,
        protected_of(data),
        data.get("no_change") or "",
    )


def engine_output(output):
    """A copy of an agent's `output` for the engine, which reads only `protected`: the list
    that the results of an earlier NexKit name `protected_paths` moves to it."""
    if "protected_paths" not in output:
        return output
    kept = {key: value for key, value in output.items() if key != "protected_paths"}
    return {**kept, "protected": protected_of(output)}


def _output(asked, too_large, split, protected, finding):
    return {
        "summary": "",
        "changes": [],
        "decisions": [],
        "risks": [],
        "acceptance_criteria": [],
        "implementation_notes": [],
        "revision": {"started_over": False, "changes": []},
        "questions": asked,
        "too_large": too_large,
        "split": split,
        "protected": list(protected),
        "no_change": finding,
    }


def _number(options, text):
    return options.index(text) + 1 if text and text in options else 0


# The kinds of source that name an event: a comment, a review, an event of the issue events API,
# a dispatch (by its run) and an agent's result (by its run).
SOURCES = item_state.SOURCES


def event_id(kind, source):
    """The id `<kind>-<id>` of an event that GitHub's object `source` (or its id) gives, so a
    source gives the same id each time and two sources never share one. Only GitHub's positive
    numeric id counts, never a text that a person wrote. Raises `ValueError`.
    See docs/engine-duties.md#events-and-actions-arrive-more-than-once."""
    if kind not in SOURCES:
        raise ValueError(f"No event is named by a {kind!r}.")
    found = source.get("id") if isinstance(source, dict) else source
    if not isinstance(found, int) or isinstance(found, bool) or found <= 0:
        raise ValueError(f"A {kind} names an event by its positive number, not {found!r}.")
    return f"{kind}-{found}"


def _run_event_id(url=None):
    """The id of the agent's result of the workflow run that the link `url` of a run comment
    names, or of the run this process is in when there is no link. A process outside GitHub
    Actions, or a comment without a link, has no source and gives `run-local`."""
    from .route import RUN_ID

    match = RUN_ID.search(url or "")
    found = match.group(1) if match else None
    if found is None and not url:
        found = os.environ.get("GITHUB_RUN_ID", "")
    return event_id("run", int(found)) if found and found.isdigit() else "run-local"


# What a stage stop gives back when a later event came after this run's own: the stop's wait is
# not this run's to carry out any more, so nothing starts and nobody is mentioned.
MOVED_ON = ("movedOn",)
# What `stage_transient` gives back for a `report` run again whose first try already stored this
# run's update of the branch after a `setup` failure: the update is done, and `setup_updated`
# gives the answer that followed it.
UPDATED = ("updated",)


def _mine(name, run=None):
    """Whether the stored event id `name` is an event of the run `run` (default: this one): the
    run's own result (`run-<id>`) or an id that ends with it (`held-5-run-<id>`,
    `setup-6-<head>-run-<id>`), which is every event that a stage stop sends."""
    run = run or _run_event_id()
    return str(name) == run or str(name).endswith(f"-{run}")


def _ran_here(doc):
    """Whether the stored events of `doc` hold events of this run, for a `report` that runs again
    in the same run after it stored a stop: None when they hold none, True when the newest is this
    run's, False when a later event came after it, such as a resume or a person's command. The
    one check of every function that sends a result once per run (`stage_transient`,
    `stage_limited`, `setup_updated`, `stage_stopped`, `stop_carried_on`)."""
    events = (doc or {}).get("recentEvents") or []
    if not any(_mine(name) for name in events):
        return None
    return _mine(events[-1])


def _stored_actions(doc):
    """The actions that the stored state `doc` holds as the engine's answer: its pending actions
    and the wait for a person that its attention names (`_held`, which reads it)."""
    waits = [action for action in _held(doc) if action["kind"] == "needPerson"]
    return [*(doc.get("pending") or []), *waits]


def _event(kind, number, at, name, **fields):
    return {
        "protocol": 1,
        "kind": kind,
        "id": name,
        "item": str(number),
        "at": at or NO_TIME,
        **fields,
    }


def _result(number, plan, data, run, change=None):
    """The end of the plan's run, with the plan its comment `plan` holds."""
    version = (change or {}).get("version")
    return _event(
        "actionFinished",
        number,
        plan.get("created_at"),
        _run_event_id(run.get("url")),
        changeVersion=version,
        result={**AGENT, "changeVersion": version, "output": plan_output(plan, data, run)},
    )


def _person(login, role):
    return {"id": login or "someone", "role": role}


def _picked(text, data):
    """(question, option, text) of the option that only closes the issue that a person's
    `text` picks among the questions of the plan record or run marker `data`, or None
    (`state.closing_answer`)."""
    items = (data or {}).get("questions")
    option = closing_answer(text, items) if items else None
    if not option:
        return None
    for number, item in enumerate(questions(items), 1):
        if closing_option(item) == option:
            return number, item["options"].index(option) + 1, option
    return None


def _said(gh, number, comment, picked, asked, writer=False):
    """The event of a collaborator's `comment` on the plan that waits, whose text the ref
    `asked` names: an answer when it picks the option that only closes the issue, which `picked`
    names, otherwise a comment. With `writer`, the caller has checked that the comment's author
    can write now and is no bot (`autopilot._counts`), and the comment is a writer's: a split
    item follows only a writer's change."""
    by = (comment.get("user") or {}).get("login") or ""
    at = comment.get("created_at")
    if picked:
        # Closing is a write: a collaborator who may only read changes the plan at most.
        role = "writer" if by and gh.can_write(by) else "reader"
        answers = [{"question": picked[0], "option": picked[1]}]
        name = event_id("comment", comment)
        fields = {"by": _person(by, role), "answers": answers, "note": "", "asked": asked}
        return _event("answered", number, at, name, **fields)
    # A collaborator, as `autopilot._commented_after` reads them: whether they may write
    # matters only to an answer that closes.
    text = {"name": "comment", "ref": str(comment["id"])}
    by = _person(by, "writer" if writer else "reader")
    return _event("commented", number, at, event_id("comment", comment), by=by, text=text)


# -- an item's events from their sources ---------------------------------------------------

# What a writer's `/nexkit` comment can ask for on an item.
COMMANDS = ("plan", "go", "fix", "review", "trust")
# The form of a time that the cursor keeps.
TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


class _Source:
    """A comment, a review or an issue event of GitHub, with the id of the event it gives
    (`event_id`), the time it happened and the number of the issue or pull request that it is
    on (`on`)."""

    def __init__(self, kind, raw, on):
        self.kind, self.raw, self.on = kind, raw, on
        self.name = event_id(kind, raw)
        at = raw.get("submitted_at" if kind == "review" else "created_at") or ""
        self.at = at if TIME.fullmatch(at) else NO_TIME

    @property
    def cursor(self):
        return self.at, self.name

    @property
    def place(self):
        return item_state.order(self.cursor)


def _pull(doc):
    """The number of the change of the document `doc`, or None when it has none."""
    change = (doc.get("change") or {}).get("id") or ""
    return int(change) if change.isdigit() else None


def _sources(gh, number, pull, comments, changes=()):
    """The `_Source`s of work item `number`, whose change is the pull request `pull`, oldest
    first, in the order the cursor keeps: its comments (`comments`) and those of its pull
    request, the reviews of the pull request, the item's issue events and the changes that count
    (`changes`, from `autopilot.issue_changes`, `autopilot.comment_changes` and
    `autopilot.plan_edit`): a change of the item's text is an `edit`, an author's change of their
    own comment a `comment-edit` and a writer's change of its plan comment a `plan-edit`, each
    named by no number of GitHub's, so the Unix second of its time is its number. A revised
    split's rewrite of the item, a part, is a `part-change`, named by the id of the App's comment
    on it (`autopilot.part_changes`)."""
    found = [("comment", raw, number) for raw in comments]
    if pull:
        found += [("comment", raw, pull) for raw in gh.comments(pull)] if pull != number else []
        found += [("review", raw, pull) for raw in gh.reviews(pull)]
    found += [("issue-event", raw, number) for raw in gh.issue_events(number)]
    for change in changes:
        raw = {"id": int(change["name"].rpartition("-")[2]), "created_at": change["at"]}
        if change["what"] in ("text", "plan"):
            found.append(("plan-edit" if change["what"] == "plan" else "edit", raw, number))
        elif change["what"] == "comment":
            found.append(("comment-edit", raw, number))
        elif change["what"] == "part":
            # A revised split's rewrite of this part, named by the App's comment that says so.
            raw = {"id": change["comment"], "created_at": change["at"]}
            found.append(("part-change", raw, number))
    sources = []
    for kind, raw, on in found:
        try:
            sources.append(_Source(kind, raw, on))
        except ValueError:
            # No number of GitHub's names it, so no event can.
            continue
    return sorted(sources, key=lambda one: one.place)


def _newer(one, cursor, stored):
    """Whether the source `one` is after the cursor, or, while there is none, after the state
    comment `stored`: the first state counts what came before the comment, and of the comment's
    own second only a comment with a higher id follows, and an edit of the text or of a comment,
    which GitHub times to the second and gives no id to compare, since a change that plans again
    once too often costs less than one that is missed."""
    if cursor:
        return one.place > item_state.order(cursor)
    at = stored.get("created_at") or NO_TIME
    if one.at == at and one.kind in ("edit", "plan-edit", "comment-edit"):
        return True
    same = one.kind in ("comment", "part-change")
    return one.at > at or (one.at == at and same and one.raw["id"] > stored["id"])


def _edit_event(number, change):
    """The event of the change `change` that counts: `textChanged` for a change to an item's
    title or text (`autopilot.issue_changes`) or to its plan comment (`autopilot.plan_edit`),
    and `commented` for an author's edit of their own comment (`autopilot.comment_changes`),
    which counts as a new comment, from a writer, with the comment as its text."""
    if change["what"] == "comment":
        text = {"name": "comment", "ref": str(change["comment"])}
        by = _person(change["login"], "writer")
        return _event("commented", number, change["at"], change["name"], by=by, text=text)
    if change["what"] == "plan":
        text = {"name": "plan", "ref": str(change["comment"]["id"])}
    elif change["what"] == "part":
        # The part's text, which the writer's change of its parent led the App to rewrite.
        text = {"name": "body", "ref": str(number)}
    else:
        text = {"name": "title" if change["what"] == "title" else "body", "ref": str(number)}
    return _event(
        "textChanged",
        number,
        change["at"],
        change["name"],
        by=_person(change["login"], "writer"),
        text=text,
    )


def go_plan(doc, plan, current=None):
    """The name that a `/nexkit go` gives the plan it approves: the ref of the plan that the stored
    state `doc` holds (`plan.text.ref`, which the engine names a plan by: the id of the plan run's
    action), when the plan comment `plan` that the person saw is the item's latest (`current`,
    which is `plan` when not given). A go for an older plan comment, or for an item that stores no
    plan, names the comment, which the engine takes for another plan and does not approve. None
    when the person saw no plan."""
    if not plan:
        return None
    stored = (((doc or {}).get("plan") or {}).get("text") or {}).get("ref")
    if stored and (current or plan)["id"] == plan["id"]:
        return str(stored)
    return str(plan["id"])


def _taken_event(gh, number, pull, comments, holds, one, taken=lambda: True, changes=(), doc=None):
    """The event that the source `one` gives work item `number`, or None for a source that
    gives none: a comment of a bot, a review that is not a writer's approval or request for
    changes, any other event of an issue. `pull` is the item's change, `comments` the item's
    comments and `holds` the labels that hold. `taken` is a function that says whether autopilot
    takes the issue: adding a hold label counts only then, and its name is the event's reason, as
    autopilot reads one only then (`autopilot.held`). Removing one always counts: the engine
    ignores `released` while the item is not held, and without it a hold stored while autopilot
    took the issue could never end. `changes` are the changes to the item's title or text that
    count (`autopilot.issue_changes`, `autopilot.comment_changes`): an `edit` source or a
    `renamed` issue event gives a `textChanged` event, and a `comment-edit` source a `commented`
    event, only when one names it, so an edit by someone who cannot write, by a bot, that changes
    only formatting or that is not its comment's author's gives none. What each event does is the
    engine's to decide. `doc` is the item's stored state, which gives the plan that a go names
    (`go_plan`)."""
    raw, name, at = one.raw, one.name, one.at
    user = raw.get("user") or {}
    login = user.get("login") or ""
    renamed = one.kind == "issue-event" and raw.get("event") == "renamed"
    if one.kind in ("edit", "plan-edit", "comment-edit", "part-change") or renamed:
        return next((_edit_event(number, c) for c in changes if c["name"] == name), None)
    if one.kind == "issue-event":
        label = (raw.get("label") or {}).get("name")
        if raw.get("event") not in ("labeled", "unlabeled") or label not in holds:
            return None
        if raw["event"] == "labeled":
            if not taken():
                return None
            return _event("held", number, at, name, reason=label)
        return _event("released", number, at, name)
    if user.get("type") == "Bot" or by_bot(raw):
        return None
    if one.kind == "review":
        state = str(raw.get("state") or "").upper()
        if state not in ("APPROVED", "CHANGES_REQUESTED") or not login or not gh.can_write(login):
            return None
        by = _person(login, "writer")
        if state == "CHANGES_REQUESTED":
            note = {"name": "review", "ref": str(raw["id"])}
            return _event("changesRequested", number, at, name, by=by, note=note)
        version = raw.get("commit_id")
        if not pull or not isinstance(version, str) or not version:
            return None
        fields = {"by": by, "changeId": str(pull), "changeVersion": version}
        return _event("changeApproved", number, at, name, **fields)
    from .route import parse_command

    command, note = parse_command(raw.get("body"))
    if command in COMMANDS and login and gh.can_write(login):
        plan = None
        if command == "go":
            # The plan the person saw: the latest one posted before their command.
            before = [other for other in comments if other["id"] < raw["id"]]
            plan = go_plan(doc, latest_plan(before), latest_plan(comments))
        fields = {"what": command, "by": _person(login, "writer"), "note": note, "plan": plan}
        return _event("requested", number, at, name, **fields)
    text = {"name": "comment", "ref": str(raw["id"])}
    # The engine ignores what is not a collaborator's comment (`autopilot._commented_after`): an
    # author outside the repository's collaborators, and a command that is not taken as one.
    trusted = raw.get("author_association") in TRUSTED_ASSOCIATIONS and command is None
    # A collaborator who can write is a writer: with an open change, the engine counts a writer's
    # comment as a change of requirements (`requirements_changed`). One who cannot write is a
    # reader, which only plans again before `/nexkit go`.
    role = "writer" if autopilot._counts(gh, login) else "reader"
    by = _person(login, role if trusted else "outside")
    return _event("commented", number, at, name, by=by, text=text)


def _edited(edited):
    """The `Refused` that stands for the state comment `edited` (an `item_state.Edited`)."""
    return Changed(autopilot.changed_comment([edited.comment]))


def store_created(gh, cfg, number, now=None):
    """Store the first state of the open work item `number` as the App's state comment at
    revision 1, as the engine answers a `created` event (`created_state`), when it has no state
    comment, and answer whether it did. An open NexKit pull request of the issue is its change. It
    raises `item_state.StateError`, posting nothing, when the stored document cannot be read or
    the schema refuses it, and `Refused` when the engine refuses the first state. It keeps no
    cursor, so that `take` answers what came after the comment. A closed item stores nothing: it
    has nothing to carry on, and every closed issue starts a run in its group. A state comment
    that someone other than the App changed is not absent: it raises `Refused` and nothing is
    stored, until `set_aside_state` has set it aside."""
    try:
        _, doc = item_state.read(gh, number)
    except item_state.Edited as edited:
        raise _edited(edited) from None
    issue = gh.issue(number)
    if doc is not None or issue.get("state") != "open":
        return False
    state = created_state(gh, cfg, number, now)
    try:
        return item_state.write(gh, number, state, (None, None))
    except item_state.Edited as edited:
        raise _edited(edited) from None


def _newest_changed_plan(comments, state_comment):
    """The newest plan comment of the App among `comments` that someone else changed, when it
    was posted after `state_comment` and no unchanged plan came after it, or None. It goes by
    the comment's shape only: it never reads the markers of a changed comment."""
    plans = [c for c in comments if by_bot(c) and (c.get("body") or "").startswith(PLAN_MARKER)]
    newest = max(plans, key=lambda c: c["id"], default=None)
    if newest and changed_by(newest) and newest["id"] > state_comment["id"]:
        return newest
    return None


def set_aside_state(gh, cfg, number, by, what):
    """Set aside what stops a writer's `/nexkit plan` or `/nexkit go` (`what`) on issue `number`,
    by `by`, and store the item's first state again (`store_created`), as deleting the state
    comment does; answer whether it stored one. It sets aside the state comment that someone other
    than the App changed, for either command, and, for `go` only, the state comment that stands
    before a plan comment of the App that someone else changed after it was stored: the engine
    holds that plan by its run, and the host cannot link the run to the changed comment. The
    comment's text becomes a note that holds no marker (`item_state.set_aside`), so it counts for
    nothing, and `autopilot.changed_comment` still names it: autopilot waits for a person until
    someone deletes the changed comment.

    It answers False, and changes nothing, when no such comment exists, which includes a state
    comment set aside before, whose new state is newer than the changed plan. The caller does not
    ask while the issue has an open NexKit pull request, where a fresh state would store a fix
    round that nothing runs. It raises `Refused` as `store_created` does, and for a state comment
    that cannot be read."""
    try:
        comment, doc = item_state.read(gh, number)
    except item_state.Edited as edited:
        target, stored, changed = edited.comment, None, edited.comment
        kind = "state comment"
    except (item_state.StateError, GitHubError):
        return False
    else:
        target, stored = comment, doc
        try:
            changed = _newest_changed_plan(gh.comments(number), comment) if what == "go" else None
        except GitHubError:
            return False
        kind = "plan comment"
        if doc is None or changed is None:
            return False
    who = [f"`{login}`" if login else "someone GitHub cannot name" for login in changed_by(changed)]
    asker = f"`{by}`" if by else "A writer"
    why = (
        f"{', '.join(who)} changed the {kind} {changed.get('html_url') or changed['id']}, so "
        f"NexKit no longer reads its records. {asker}'s `/nexkit {what}` set the item's state "
        "aside, and NexKit stored it again from the first state in a newer comment. The edit "
        "history of this comment keeps the text it had. Autopilot waits for a person until the "
        "changed comment is deleted."
    )
    if not item_state.set_aside(gh, target, why, stored):
        return False
    return store_created(gh, cfg, number)


def blocking_ids(gh, cfg, issue):
    """The numbers, as strings, of the open issues that block `issue` now: its open *blocked by*
    issues and the lower waves of its milestone that it waits for, with no repeat and no cap."""
    blocked = gh.blocked_by(issue["number"])
    ids = [str(one["number"]) for one in blocked if one.get("state") == "open"]
    waited = autopilot.waited_waves(gh, cfg, issue)
    ids += [str(one) for one in ((waited[2] or []) if waited else [])]
    return list(dict.fromkeys(ids))


def created_state(gh, cfg, number, now=None):
    """The first state of work item `number` at revision 1, as the engine answers a `created`
    event, and a `held` event when a hold label is on an issue that autopilot takes. It reads
    only GitHub's facts: the title, the open issues that block it (*blocked by* and the lower
    waves of its milestone), the depth of a part, a split that autopilot's record on an issue
    above it says was asked, a person's pull request with its head commit, and the open NexKit
    pull request on an issue's branch, taken as the item's change at its head commit. The item's own
    run comments, plan, autopilot record and pull request state comment set none of it. `now` is
    unused: both events carry the issue's `created_at`, so every preview builds the same
    document. Raises `Refused` when the engine refuses."""
    issue = gh.issue(number)
    at = issue.get("created_at") or NO_TIME
    found = policies(cfg, item_profile(cfg, gh.comments(number)))
    fields = {
        "itemKind": "change",
        "title": str(issue.get("title") or ""),
        "text": {"name": "issue", "ref": str(number)},
        "actors": {"plan": "engine", "change": "engine", "review": "engine"},
        "plan": None,
        "change": None,
    }
    from .route import branch_for

    person = "pull_request" in issue
    if person:
        fields["itemKind"] = "reviewOnly"
        fields["actors"]["change"] = "person"
        fields["change"] = {"id": str(number), "version": gh.pull(number)["head"]["sha"]}
    else:
        above = autopilot.lineage(gh, issue)
        level = autopilot.depth(issue, above)
        if level > 0:
            fields["depth"] = level
        opened = gh.open_pulls(branch_for(number))
        if opened:
            fields["change"] = {"id": str(opened[0]["number"]), "version": opened[0]["head"]["sha"]}
        ids = blocking_ids(gh, cfg, issue)[:BLOCKERS]
        if ids:
            fields["blockers"] = ids
        if any(
            autopilot.find_record(gh.comments(parent["number"]))[1].get("split_asked")
            for parent in above
        ):
            fields["splitAsked"] = True
    state = step(None, _event("created", number, at, f"created-{number}", **fields), found)["state"]
    if not person and autopilot.takes(cfg) and autopilot.taken(gh, cfg, issue):
        label = autopilot.hold_label(cfg, issue)
        if label:
            held = _event("held", number, at, f"held-{number}-created", reason=label)
            state = step(state, held, found)["state"]
    return {**state, "revision": 1}


def take(gh, cfg, number, tries=item_state.TRIES, sleep=time.sleep, changes_only=False):
    """Answer every event of work item `number` that is still at its source after the state
    comment's cursor, oldest first, and give [(event, actions, why)] of those whose answer was
    stored, `why` being the engine's `{reason, waitFor?}` for the request or None. A run of an
    item's concurrency group calls it, so that a command whose run GitHub replaced with a newer
    one is answered by the run that ran, not lost
    (docs/github-host.md#take-and-store-events-one-at-a-time). The sources are a writer's
    `/nexkit` comments, other people's comments, a writer's approving or *Request changes* review
    of the change, and the adding of a label of `autopilot.labels` that holds the item: the
    adding counts only when autopilot takes the issue, as autopilot reads a hold label only then
    (`autopilot.held`), and the removing always counts. A comment of someone outside the
    repository's collaborators, or text of a command that is not
    taken as one, is sent with the role `outside`, which the engine ignores, as autopilot ignores it
    (`autopilot._commented_after`). A writer's comment that is the text of an option alone that
    waits for an open issue, on the questions of a blocked `/nexkit go`, is stored as a comment and
    then marks the issue *blocked by* that issue when autopilot takes it, so that nothing starts
    until it closes (`_mark_pick`). A writer's comment that picks the option that only closes the
    issue, on questions that the state holds, is sent as an `answered` event, and so is a writer's
    `/nexkit plan` or `/nexkit go` whose note picks that option while no change is open: the engine
    closes the issue only on an answer. Each is answered by
    `item_state.apply`, which moves the cursor past it, even when the answer changes nothing,
    so that an old remark is never answered on a state that moved on. A writer's `/nexkit review`
    on a pull request whose head is not the stored change's version is sent after an observation
    of that head (`_moved_head`), in the same write, so that the checks the engine starts are on
    the head that the run checks. The observation and the request are stored as one revision, the
    one read plus one (`item_state.apply`). A work item with no
    state comment has nothing to take: `store_created` stores its first state before.

    Raises `item_state.Moved` when every try to store an answer lost to other writes: the run
    fails, and that event, and those after it, stay at their source for the next run. Raises
    `Refused` when the engine refuses an event or the state, or when someone other than the
    App changed the state comment: nothing is taken then.

    With `changes_only`, which the `report` of a pull request's round passes before it sends the
    round's end, only a writer's plain comments and edits (`commented` and `textChanged`
    events) are taken. It stops at the first other event, such as a command, a review or a
    label change, and leaves that event and those after it at their source for the run that
    event starts, since a command that an earlier run took gets no run to carry it out. It takes
    nothing while the state holds questions, since a comment is then taken as an answer that
    only `route` carries out."""
    try:
        return _take(gh, cfg, number, tries, sleep, changes_only)
    except item_state.Edited as edited:
        raise _edited(edited) from None


def _untaken(gh, cfg, number, comment, doc, comments):
    """The sources of work item `number` that its stored state, the document `doc` of the state
    comment `comment`, has not taken yet, each with the event that it gives, oldest first, and the
    policies that decide them (None when nothing is untaken). `comments` are the item's comments.
    Only the newest change to the title or text counts: it holds the earlier ones, and the prompt
    lists each of them from GitHub's history (`context.fetch`). A source that gives no event, or
    an event that the schema refuses, is left out. It reads GitHub and stores nothing."""
    cursor = item_state.since(comment)
    pull = _pull(doc)
    # A person's own pull request is a work item too, but GitHub has no issue behind its
    # number for `issue_revisions`, and its text is not an issue's to edit.
    changes = []
    if doc.get("itemKind") != "reviewOnly":
        # What an author's edit of their own comment changes after the cursor, or after the state
        # comment while there is none, which `_newer` takes as it does the other sources.
        after = cursor[0] if cursor else comment.get("created_at")
        changes = [
            *autopilot.issue_changes(gh, number),
            *autopilot.comment_changes(gh, comments, after),
            # A revised split's rewrite of this part, as from the writer whose change led to it.
            *autopilot.part_changes(gh, number, comments),
        ]
        # A writer's change of the plan comment: while the item has a pull request, only one made
        # after it opened, since an older one waits for a person as it does without a change to
        # follow.
        rewritten = (
            autopilot.pull_plan_edit(gh, comments, pull)
            if pull
            else autopilot.plan_edit(gh, comments)
        )
        changes += [rewritten] if rewritten else []
    sources = [
        one for one in _sources(gh, number, pull, comments, changes) if _newer(one, cursor, comment)
    ]
    # Each run takes only the newest change to the title or text.
    named = {change["name"] for change in changes}
    kinds = ("edit", "plan-edit", "issue-event", "part-change")
    changed = [one for one in sources if one.name in named and one.kind in kinds]
    newest = changed[-1].cursor if changed else None
    holds = {name for name, does in autopilot.autopilot_labels(cfg).items() if does.get("hold")}
    autopilot_takes = []

    def takes_it():
        """Whether autopilot takes the issue now, read once for this run, when a hold label was
        added and for the policies of the events taken."""
        if not autopilot_takes:
            autopilot_takes.append(
                autopilot.takes(cfg) and autopilot.taken(gh, cfg, gh.issue(number))
            )
        return autopilot_takes[0]

    # An issue that autopilot does not take gets the policies without autopilot, whose rounds
    # nobody carries on but a person.
    found_policies = (
        policies(cfg, item_profile(cfg, comments), taken=takes_it()) if sources else None
    )
    found = []
    for one in sources:
        if one in changed and one.cursor != newest:
            continue
        event = _taken_event(gh, number, pull, comments, holds, one, takes_it, changes, doc)
        if event is not None and protocol.check(event, "event.schema.json", "event"):
            event = None
        if event is not None:
            found.append((one, event))
    return found, found_policies


def _take(gh, cfg, number, tries, sleep, changes_only=False):
    comment, doc = item_state.read(gh, number)
    if doc is None or (changes_only and doc.get("questions")):
        return []
    comments = gh.comments(number)
    untaken, found_policies = _untaken(gh, cfg, number, comment, doc, comments)
    pull = _pull(doc)
    closed = {}

    def is_closed(on):
        """Whether the issue or pull request `on` is closed, read once for this run."""
        if on not in closed:
            found = gh.pull(on) if on != number and on == pull else gh.issue(on)
            closed[on] = found.get("state") != "open"
        return closed[on]

    heads = {}

    def head_of(on):
        """The head of the pull request `on`, read once for this run."""
        if on not in heads:
            heads[on] = gh.pull(on)["head"]["sha"]
        return heads[on]

    filed = []
    taken = []
    for one, event in untaken:
        if changes_only and event["kind"] not in ("commented", "textChanged"):
            break
        if event["kind"] in ("requested", "changesRequested") and is_closed(one.on):
            # A command on a closed issue or pull request is refused before the engine is asked
            # (`route._decide`), so it never reaches the stored state: `take` only moves the
            # cursor past it, since a stage that it started would be stored and never run.
            item_state.apply(
                gh,
                number,
                lambda state: (state, [], False),
                tries=tries,
                sleep=sleep,
                since=one.cursor,
            )
            continue
        stored = []

        def answer(state, event=event, stored=stored, one=one):
            event = (
                _closing_answer(gh, number, event, one, state)
                or _command_answer(state, event, number, one.at)
                or event
            )
            moved = _moved_head(number, state, event, head_of)
            found = {"state": state, "actions": [], "changed": False}
            if moved:
                found = step(
                    state, moved, _split_policies(gh, number, found_policies, state, filed)
                )
            actions, changed = list(found["actions"]), found["changed"]
            # Whether a blocked `/nexkit go`'s questions wait for this event: a writer's comment
            # that picks an option that waits for an open issue then holds the round
            # (`_mark_pick`). Read here, written after the answer is stored.
            blocked = _blocked_go(state)
            found = step(
                found["state"],
                event,
                _split_policies(gh, number, found_policies, found["state"], filed),
            )
            changed = changed or found["changed"]
            stored[:] = [changed, event, blocked, _reason(found)]
            return found["state"], [*actions, *found["actions"]], changed

        state, actions = item_state.apply(
            gh, number, answer, tries=tries, sleep=sleep, since=one.cursor
        )
        # A writer's comment that comes while a change of requirements waits for its round or runs
        # (`requirementsChanged`) is taken as a change too, though the engine records nothing new.
        waits = "waitingChange" in state or (
            "requirementsChanged" in state
            and stored
            and (stored[1].get("by") or {}).get("role") == "writer"
        )
        if stored and (stored[0] or waits):
            _acknowledge(gh, stored[1])
        if stored and stored[2]:
            _mark_pick(gh, cfg, number, comments, stored[1], one)
        if stored and stored[0]:
            taken.append((stored[1], actions, stored[3]))
    return taken


def _blocked_go(state):
    """Whether the stored `state` waits for a person's answer to the questions of a blocked
    `/nexkit go` (`_waiting_asked`), which has no change open."""
    waiting, asked = _waiting_asked(state), state.get("questions")
    implement = bool(asked) and asked.get("stage") == "implement"
    return bool(waiting and implement and asked["ref"] == waiting[0])


def _mark_pick(gh, cfg, number, comments, event, one):
    """Mark issue `number` *blocked by* the open issue that a writer's comment waits for, when
    the stored `commented` event `event`, from the source `one`, is the text of an option alone
    that waits for it (`state.waiting_answer`) among the questions of the issue's blocked
    `/nexkit go` (`state.asked_last` of its `comments`), and autopilot takes the issue. The
    issue then waits as any *blocked by* issue does, until that issue closes, and autopilot plans
    it again with the answer. The issue comes from NexKit's run marker, never from the comment.
    A failure only warns: the round may then run again early. Called only after the event's
    answer is stored, and never for a person's own command."""
    if event["kind"] != "commented" or event["by"]["role"] != "writer":
        return
    asked = asked_last(comments)
    picked = waiting_answer(one.raw.get("body"), asked[1]) if asked else None
    if not picked:
        return
    try:
        issue = gh.issue(number)
        if autopilot.takes(cfg) and autopilot.taken(gh, cfg, issue):
            autopilot.mark_prerequisites(gh, issue, [picked[1]])
    except GitHubError as exc:
        print(
            f"::warning::Could not mark #{number} blocked by the issue that a writer's answer "
            f"waits for, so it may be planned again early: {autopilot.logged(exc)}"
        )


def _acknowledge(gh, event):
    """Add 👀 to the comment that the event `event` takes as a change: a `commented` event of a
    comment, new or edited, whose author is not `outside`. The caller adds it only after the
    engine's answer to the event is stored, when that answer changed the state or the state
    holds a change that waits for a round (`waitingChange`), or a writer's comment while a change
    of requirements stands (`requirementsChanged`), so a comment that changes nothing gets none.
    `GitHub.react` gives a reaction once, however often it is called."""
    text = event.get("text") or {}
    if event["kind"] != "commented" or text.get("name") != "comment":
        return
    if event["by"]["role"] == "outside":
        return
    gh.react(int(text["ref"]), "eyes")


def _moved_head(item, doc, request, head):
    """The `changeObserved` event of the pull request's head that `head`, a function of the pull
    request's number that reads it, gives, to send before the `/nexkit review` request `request`
    on the stored state `doc` when `doc`'s change has another version; otherwise None. Without it
    the engine starts the checks on the version it last saw, the run checks the head that the
    pull request has now, and the engine refuses that result. The engine checks a new version as
    soon as it observes it, so the observation, named by the request's id and `-moved`, starts
    the checks the request asks for. It says the head has no conflict, as `head_observed` does:
    a conflict would start a conflict round in place of the review. A fix round and a *Request
    changes* review are not sent one: their results follow the head that the round publishes."""
    if request["kind"] != "requested" or request["what"] != "review":
        return None
    change = doc.get("change")
    if not change or not str(change["id"]).isdigit():
        return None
    pull = int(change["id"])
    version = head(pull)
    if change["version"] == version:
        return None
    moved = head_observed(item, pull, version)
    return {**moved, "id": f"{request['id']}-moved"}


def _closing_answer(gh, number, event, one, state):
    """The `answered` event that the collaborator's comment `event`, taken from the source
    `one`, is on the questions that `state` holds, when it picks the option that only closes the
    issue and its author may write, which closing is; otherwise None, and the comment stays a
    comment. Without it, the questions that wait would be answered by a new plan, and the
    writer's answer lost (`after_go`)."""
    asked = state.get("questions")
    if event["kind"] != "commented" or event["by"]["role"] not in ("reader", "writer") or not asked:
        return None
    picked = _picked(one.raw.get("body"), {"questions": asked["items"]})
    by = (one.raw.get("user") or {}).get("login") or ""
    if not picked or not by or not gh.can_write(by):
        return None
    answers = [{"question": picked[0], "option": picked[1]}]
    fields = {"by": _person(by, "writer"), "answers": answers, "note": "", "asked": asked["ref"]}
    return _event("answered", number, one.at, one.name, **fields)


def _waiting_asked(state):
    """(ref, items) of the questions that `state` waits for answers to, as the engine reads them
    (`machine.waiting_questions`): those of the round or the plan that attention names, while the
    item awaits an answer with no change open, which is where an answer closes it. None when it
    waits for none."""
    if state["state"] != "awaitingApproval" or state.get("change"):
        return None
    ref = (state["attention"] or {}).get("ref")
    asked, plan = state.get("questions"), state["plan"]
    if ref is None:
        return None
    if asked and asked["ref"] == ref:
        return ref, asked["items"]
    if plan and plan["text"]["ref"] == ref:
        return ref, plan["questions"]
    return None


def _closing_pick(state, note, by, number, at, name):
    """The `answered` event `name` of the writer `by` (a `_person`) whose command note `note`
    picks, among the questions that `state` waits for (`_waiting_asked`), the option that only
    closes the issue; otherwise None. Only the pick is read here: whether the issue closes is the
    engine's (`on_answered`)."""
    waiting = _waiting_asked(state) if note else None
    picked = _picked(note, {"questions": waiting[1]}) if waiting else None
    if not picked:
        return None
    answers = [{"question": picked[0], "option": picked[1]}]
    fields = {"by": by, "answers": answers, "note": "", "asked": waiting[0]}
    return _event("answered", number, at, name, **fields)


def _command_answer(state, event, number, at):
    """The `answered` event that a writer's `/nexkit plan` or `/nexkit go`, the `requested` event
    `event`, is on the questions that `state` waits for, when its note picks the option that only
    closes the issue; otherwise None, and the command stays a request. A `requested` go on those
    questions would start the change, and the engine closes only on an answer."""
    if event["kind"] != "requested" or event["what"] not in ("plan", "go"):
        return None
    return _closing_pick(state, event["note"], event["by"], number, at, event["id"])


# -- the stored document and the decisions that store their answer -------------------------


def pending_id(doc, kind, stage=None):
    """The id of the first action of `doc`'s outbox that is a `kind` (and runs `stage`, when
    given), which the result of that action names. Raises `Refused` when `doc` holds none: a
    result never names an action that is not pending."""
    for action in doc.get("pending") or []:
        if action["kind"] == kind and (stage is None or action.get("stage") == stage):
            return action["id"]
    raise Unfit(f"The item has no pending {kind} to answer.")


def _pending_action(state, kind):
    """The first action of `state`'s outbox that is a `kind`, which the result of a merge
    answers, or `Refused` when the stored state holds none: the result never names an action
    that is not pending."""
    for action in (state or {}).get("pending") or []:
        if action["kind"] == kind:
            return action
    raise Unfit(f"The item has no pending {kind} to answer.")


def stored(gh, cfg, number):
    """(comment, document) of work item `number`: its state comment and the document stored
    in it, or (None, document) with the first state that `created_state` builds in memory when
    it has none, and (None, None) when the engine refuses that state or the comment holds a
    document that cannot be read or that the schema refuses. Nothing is stored. A `GitHubError`
    (a rate limit, a server error, a dropped connection) reaches the caller unchanged, never as
    (None, None), so that no caller reads GitHub's refusal as a state that does not fit. A
    caller whose answer goes to route or to the engine uses `stored_or_unread`. Raises `Refused`
    when someone other than the App changed the comment, which a writer's `/nexkit plan` or
    `/nexkit go` sets aside first (`set_aside_state`)."""
    try:
        comment, doc = item_state.read(gh, number)
    except item_state.Edited as edited:
        raise _edited(edited) from None
    except item_state.StateError:
        return None, None
    if doc is not None:
        return comment, doc
    try:
        return None, created_state(gh, cfg, number)
    except (item_state.StateError, ValueError, Refused):
        return None, None


def stored_or_unread(gh, cfg, number):
    """`stored`, with a `GitHubError` turned into `Unread` (whose `__cause__` is that error),
    for a caller whose answer goes to route or to the engine: route catches `Refused`, of which
    `Unread` is one, and replies with the step for GitHub that cannot be read, never with the
    step to report a NexKit issue."""
    try:
        return stored(gh, cfg, number)
    except GitHubError as error:
        raise Unread(f"GitHub could not be read for #{number}: {error}") from error


def rounds_used(gh, cfg, issue):
    """The automatic fix rounds that count for work item `issue`: its stored `rounds.counted`,
    or 0 when the item has no state to read (`stored`) or the engine refuses it. It is the only
    count there is: the pull request's state comment keeps none."""
    try:
        doc = stored(gh, cfg, issue)[1]
    except Refused:
        return 0
    return _stored_count(doc, "counted")


def fix_run_pending(gh, cfg, issue):
    """Whether the stored state of work item `issue` holds a pending fix run, which a stop of the
    round ends (`stopped_counts`). False when the item has no state to read or the engine refuses
    it."""
    try:
        doc = stored(gh, cfg, issue)[1]
    except Refused:
        return False
    pending = (doc or {}).get("pending") or []
    return any(a["kind"] == "runAgent" and a.get("stage") == "fix" for a in pending)


def round_shown(state):
    """The number of the automatic fix round that a round comment shows for the stored `state`:
    the rounds counted, and one more while a round is under way, since it is counted when it
    ends (`rounds.toCount`). The host decides nothing from it."""
    rounds = state["rounds"]
    return rounds["counted"] + (1 if rounds.get("toCount") else 0)


def _stored_count(state, key):
    """The stored `rounds[key]` of `state`, or 0 when no state can be read (no configuration,
    or a read that failed): nothing is counted from comments."""
    return int(((state or {}).get("rounds") or {}).get(key) or 0)


def wait_id(doc, kind):
    """The id of the first wait of `doc` that is a `kind` (`usageLimit`, `time`, ...), which a
    tick names, or `w1.1`, the id of the first wait that the engine gives, when `doc` has none."""
    for wait in doc.get("waits") or []:
        if wait["for"] == kind:
            return wait["id"]
    return "w1.1"


def decide_all(
    gh,
    cfg,
    number,
    events,
    *,
    pull=None,
    found_policies=None,
    action=None,
    wait=None,
    until=None,
    write=False,
    with_changed=False,
    seen=None,
    reasons=None,
):
    """The engine's answers to `events` sent in a row on work item `number`, as (state,
    [(event sent, actions), ...]): decided on the item's stored document, or on the created
    state in memory when it has none (`stored`), with `action`, (kind, stage), as the id of the
    pending action that an `actionFinished` or `actionLost` event answers (`pending_id`, which
    raises `Refused` when the stored state holds none), or a list of
    them, one for each event of the row (None for one that answers no action), each read on the
    state that the event before it gave, or a function of the row that gives either, and with the
    id of the wait of kind `wait` in the document that a `tick` names (`wait_id`). `events` may be
    a function of the stored document, which is read on each try, so that a hold is sent only
    while the state decided on is not held (`_hold_row`). The events after the first are sent on
    the state that the one before it gave, and the row stops after the event whose actions satisfy
    `until`, when given. `found_policies` default to the configuration's. With no `cfg` it raises
    `Refused` and reads nothing, since the created state and the policies need a configuration, and
    with a configuration but no state that can be read or fit it raises `Unfit`. A GitHub error
    while the state is read raises `Unread` (`stored_or_unread`).

    The state is the one after the last event, at the revision that was read plus one when
    anything changed (`item_state.one_revision`, the rule of every answer that `item_state.apply`
    stores): the row is stored as a single write. See
    `decide` for `write`. With `with_changed` the result is (state, answers, changed). `seen`, a
    dict, gets the `updateWithheld` of the answer that has one, as the answer that is stored
    gave it (it is cleared when a lost write decides again). `reasons`, a list, gets the engine's
    `{reason, waitFor?}` of each answer, or None, in the order of the row (cleared when a lost
    write decides again). Raises `Refused`."""
    if cfg is None:
        raise Unread(NO_CONFIG)
    found_policies = policies(cfg) if found_policies is None else found_policies
    last, filed = [], []

    def answer(state):
        if state is None:
            raise Unfit("The item has no state to decide on.")
        rows = events(state) if callable(events) else events
        read, answers, changed = state, [], False
        if seen is not None:
            seen.pop("updateWithheld", None)
        if reasons is not None:
            reasons.clear()
        for index, event in enumerate(rows):
            sent = event
            names = action(rows) if callable(action) else action
            named = names[index] if isinstance(names, list) else names
            if named is not None and event["kind"] in ("actionFinished", "actionLost"):
                sent = {**sent, "action": pending_id(state, *named)}
            if wait is not None and event["kind"] == "tick":
                sent = {**sent, "wait": wait_id(state, wait)}
            found = step(state, sent, _split_policies(gh, number, found_policies, state, filed))
            state, changed = found["state"], changed or found.get("changed", False)
            answers.append((sent, found["actions"]))
            if reasons is not None:
                reasons.append(_reason(found))
            if seen is not None and "updateWithheld" in found:
                seen["updateWithheld"] = found["updateWithheld"]
            if until is not None and until(found["actions"]):
                break
        if changed:
            state = item_state.one_revision(read, state)
        last[:] = [(state, answers, changed)]
        return state, answers, changed

    def given():
        return last[0] if with_changed else last[0][:2]

    comment, doc = stored_or_unread(gh, cfg, number)
    if not write or comment is None:
        answer(doc)
        return given()
    try:
        item_state.apply(
            gh, number, lambda state: answer(state), sleep=lambda wait: time.sleep(wait)
        )
    except item_state.Edited as edited:
        raise _edited(edited) from None
    except item_state.Moved:
        why = "other writes came first, so its answer is not stored"
        print(f"::warning::The state of #{number} moved: {why}.")
    return given()


def decide(
    gh,
    cfg,
    number,
    event,
    *,
    pull=None,
    found_policies=None,
    action=None,
    wait=None,
    write=False,
    with_changed=False,
    reasons=None,
):
    """The engine's answer to `event` on work item `number`, as (state, actions): decided on
    the item's stored document, or on the created state in memory when it has none (`stored`),
    with `action`, (kind, stage), the id of the pending action that the event's result answers
    (`pending_id`, and `Refused` when none is pending), or with `wait`, the kind of a wait, the id
    of the wait of that kind that the tick answers (`wait_id`). `found_policies` default to the
    configuration's. With no `cfg` it raises `Refused` before it reads anything.

    A run of the item's concurrency group passes `write`: when the item has a state comment,
    the answer is stored with `item_state.apply`, only on the revision that was read, and
    read and decided again after a wait when another write came first. When every try lost it
    warns and gives the answer anyway, which was not stored: the next decision stores its own,
    and failing the run would lose its report or its step. Without `write`, or with no state
    comment, which only `store_created` posts, the answer is a preview and nothing is stored.
    Raises `Refused` when the engine refuses or someone other than the App changed the
    state comment. With `with_changed` the answer is (state, actions, changed): whether the
    engine took the event as one that changes the state. `reasons`, a list, gets the engine's
    `{reason, waitFor?}` for the answer, or None. `decide_all` sends several events in a row."""
    state, answers, changed = decide_all(
        gh,
        cfg,
        number,
        [event],
        pull=pull,
        found_policies=found_policies,
        action=action,
        wait=wait,
        write=write,
        with_changed=True,
        reasons=reasons,
    )
    if with_changed:
        return state, answers[0][1], changed
    return state, answers[0][1]


# The events that a writer's change of requirements is sent as: a change to the item's text, and
# a comment. Only a writer's counts (`requirements_changed`).
REQUIREMENT_EVENTS = ("textChanged", "commented")


def requirements_round(gh, cfg, number, comments, write=False):
    """(state, action) of the fix round that carries a writer's change of requirements onto work
    item `number`'s open change, as the engine stored or would store it, or None when there is
    none to start. `action` is the pending `fix` `runAgent` that the engine's `carry_requirements`
    stores for a person: it has not started, is no automatic round and has an empty note, which a
    writer's own `/nexkit fix <note>` never has (that round runs itself).

    The sweep previews it (`write` False): the writer's `textChanged` and `commented` events that
    the stored state has not taken yet are decided on the stored state, and nothing is stored. The
    step run of the item's group, which `take` ran before (`write`), reads the stored state. Never
    raises: an item whose state cannot be read, or that the engine refuses, has none."""
    try:
        comment, doc = stored(gh, cfg, number)
        if comment is None or doc is None:
            return None
        state = doc
        if not write:
            untaken, found_policies = _untaken(gh, cfg, number, comment, doc, comments)
            events = [
                event
                for _, event in untaken
                if event["kind"] in REQUIREMENT_EVENTS and event["by"]["role"] == "writer"
            ]
            if events:
                state, _ = decide_all(
                    gh, cfg, number, events, found_policies=found_policies, write=False
                )
    except (Refused, GitHubError, item_state.StateError):
        return None
    if "requirementsChanged" not in state:
        return None
    fixing = (state.get("rounds") or {}).get("fixRound") or {}
    if fixing.get("auto") is not False or fixing.get("note"):
        return None
    for action in state.get("pending") or []:
        if action["kind"] == "runAgent" and action.get("stage") == "fix":
            return None if action.get("started") else (state, action)
    return None


def requirements_note(gh, number, comments, pull_comments, since, pull):
    """(note, newest) of the change of requirements that began at `since`, the time that the
    state's `requirementsChanged` holds: the note of the fix round that carries it on, and
    `newest`, (login, link, what) of the latest change, such as ("alice", link, "edited the issue")
    or ("alice", link, "commented"), or None when none is found.

    The note holds, oldest first, what writers changed after `since`: the diffs of their edits of
    the issue and of their own comments (`context.edit_notes`), the diff of their edit of the plan
    comment that they made after the pull request `pull` opened (`autopilot.pull_plan_edit`) and
    the texts of their plain comments on the issue and the pull request, each with its author,
    and the link to a comment.
    Each text is redacted, has its marker openings made inert and mentions no one, and the note
    is clipped to `HISTORY["note"]` characters. A comment counts when its author may write and is
    no bot (`autopilot._counts`) and it is no command."""
    from .context import _history_text

    entries = _requirement_entries(gh, number, comments, pull_comments, since, pull)
    if not entries:
        return "", None
    note = "\n\n".join(f"`@{login}` {text}" for _, _, login, _, _, text in entries)
    _, _, login, link, what, _ = entries[-1]
    # The size that the engine keeps of a fix round's note.
    return _history_text(note, "note"), (login, link, what)


def requirements_changed_since(gh, number, comments, pull_comments, since, pull):
    """Whether a writer changed the requirements of work item `number` after the time `since`,
    such as the start of a round: an edit of the issue, of the plan or of their own comment, or a
    plain comment on the issue or on the pull request `pull`, by the rules of
    `requirements_note`. It decides nothing and only words a run comment. A time or a GitHub
    answer that cannot be read gives False."""
    try:
        return bool(_requirement_entries(gh, number, comments, pull_comments, since, pull))
    except (GitHubError, Refused):
        return False


def _requirement_entries(gh, number, comments, pull_comments, since, pull):
    """The writers' changes of requirements after `since`, oldest first, each (at, name, login,
    link, what, text): `what` is "edited the issue", "edited their comment" and so on, or
    "commented", and `text` is redacted, has its marker openings made inert and mentions no one.
    The rules of what counts are those of `requirements_note`."""
    from .context import edit_changes, edit_note, plan_edit_note
    from .redact import Redactor
    from .route import parse_command
    from .state import inert_markers

    redact = Redactor()
    limit = autopilot.parse_iso(since)
    entries = []
    for change in edit_changes(gh, number, {"created_at": since}, comments):
        entry = edit_note(change, redact)
        link = _change_link(gh, number, change)
        what = _edited_phrase(change)
        at = autopilot.parse_iso(change["at"])
        entries.append((at, change["name"], change["login"], link, what, entry["text"]))
    rewritten = autopilot.pull_plan_edit(gh, comments, pull)
    when = autopilot.parse_iso(rewritten["at"]) if rewritten else None
    if rewritten and (limit is None or when >= limit):
        link = _change_link(gh, number, rewritten)
        text = plan_edit_note(rewritten)["text"]
        entries.append((when, rewritten["name"], rewritten["login"], link, "edited the plan", text))
    for raw in [*comments, *pull_comments]:
        login = (raw.get("user") or {}).get("login") or ""
        posted = autopilot.parse_iso(raw.get("created_at"))
        if (
            posted is None
            or (limit and posted < limit)
            or (raw.get("user") or {}).get("type") == "Bot"
            or by_bot(raw)
            or raw.get("author_association") not in TRUSTED_ASSOCIATIONS
            or parse_command(raw.get("body"))[0]
            or not autopilot._counts(gh, login)
        ):
            continue
        link = raw.get("html_url") or ""
        body = autopilot.unmentioned(inert_markers(redact(raw.get("body") or "")))
        text = f"commented {link}:\n\n{body}".strip()
        entries.append((posted, f"comment-{raw['id']:020d}", login, link, "commented", text))
    entries.sort(key=lambda entry: entry[:2])
    return entries


def ends_without_change(gh, cfg, number):
    """Whether work item `number`'s stored state comment holds `noChange` with a pending `close`:
    the engine already ended the item with no change, so its step closes it, as for an issue with
    no sub-issues (`autopilot._assess`), whatever its sub-issues. It decides nothing and stores
    nothing. False when no state comment can be read."""
    try:
        comment, doc = stored(gh, cfg, number)
    except Refused:
        return False
    return (
        comment is not None
        and doc["state"] == "noChange"
        and any(action["kind"] == "close" for action in doc["pending"])
    )


def split_moving(gh, cfg, number):
    """Whether the engine's stored state of work item `number` holds a split that is being
    planned again or revised, which autopilot's step carries on whatever a writer changed since:
    its state lists parts and is not `split` (it was moved to `planning`, or beyond), or its
    outbox holds a plan run or a `createParts` that carries `drop`. False with no state to read,
    since nothing is decided then. It decides nothing and stores nothing."""
    try:
        _, doc = stored(gh, cfg, number)
    except Refused:
        return False
    if doc is None:
        return False
    if doc["parts"] and doc["state"] != "split":
        return True
    return any(
        (action["kind"] == "runAgent" and action.get("stage") == "plan")
        or (action["kind"] == "createParts" and "drop" in action)
        for action in doc["pending"]
    )


def split_kept(gh, cfg, number):
    """The part, as an issue number in text, that a revision of the split of work item `number`
    left open for a person: the `ref` of the stored attention `splitIncomplete`, while the item
    is in `split`. None otherwise, and with no state to read. It never raises."""
    try:
        _, doc = stored(gh, cfg, number)
    except (Refused, GitHubError):
        return None
    if doc is None or doc["state"] != "split":
        return None
    attention = doc.get("attention") or {}
    if attention.get("reason") != "splitIncomplete":
        return None
    return attention.get("ref")


def close_done(gh, cfg, number):
    """Store the result of the `close` that work item `number`'s stored outbox holds, once
    GitHub shows the item closed, and answer whether the engine took it. A close that the engine
    asked for (a merge's, a parent's after its last part, an end with no change) is carried out
    by other code of NexKit, or by a person, and nothing else reports it, so without this the
    stored `close` stays pending after the item is closed. It reports what GitHub shows: an item
    that is still open, a close that failed, and an item that holds no `close` change nothing.
    Only a run in the item's group calls it, since it stores the item's state: the merge's
    `report`, the `step` run of a parent (`maintain.record_part_end`, the `parents` task) and the
    item's own `issues: closed` run. It decides on the stored state alone (`decide`), so an item
    with no state comment stores nothing. Raises `Refused` and `GitHubError`."""
    comment, doc = stored(gh, cfg, number)
    if comment is None or not any(action["kind"] == "close" for action in doc["pending"]):
        return False
    if gh.issue(number).get("state") == "open":
        return False
    action = pending_id(doc, "close")
    # A `close` has no change version, which is the one a result of it echoes.
    fields = {"action": action, "changeVersion": None, "result": {}}
    event = _event("actionFinished", number, None, f"closed-{number}-{action}", **fields)
    _, _, changed = decide(gh, cfg, number, event, action=("close",), write=True, with_changed=True)
    return changed


# -- what follows a plan -------------------------------------------------------------------


def after_plan(gh, cfg, issue, plan, run, record, start, comments, pull=None, write=False):
    """The step after the latest plan of `issue`, the comment `plan` that the run `run`
    posted, as the engine decides it: with `pull`, the plan autopilot asked for after a round
    of that pull request ran out of time. It decides on the item's stored state alone and carries
    out what its outbox holds after the plan: a close, a split, a start or a wait for a person.
    The engine is sent only what it has not seen: the plan's result, when the stored state still
    waits for that plan run, has not seen its result and has taken no comment after the plan (the
    plan's report could not store its answer), and a collaborator's comment after an issue's plan
    (`autopilot._assess`), when the stored state has not taken it. When the stored state holds
    nothing to carry out, the item waits for a person. `record` is autopilot's record, which gives
    the marks of the plan's own re-plan before the answer, and `start` what a command that the
    step starts begins from. With `write`, which only the run of the item's group passes, the
    engine's answer is stored (`decide`).

    For a parent whose stored state is `split`, only a writer's change counts: a comment of
    someone who cannot write now, or of a bot, is left out, and a comment is sent as a writer's,
    since the engine plans a split item again only for a writer (`reviseSplits`). When the state
    still holds the first split's `createParts`, and a change is sent or already held
    (`waitingChange`), the first event of the row is that action's result, built from the
    sub-issues that autopilot filed (`_parts_result`), so that the engine plans instead of only
    holding the change. A parent in `split` whose outbox then holds nothing to carry out waits as
    it does for its parts (`autopilot._parent_wait`). Raises `Refused`, with no
    configuration."""
    if cfg is None:
        raise Unread(NO_CONFIG)
    number, data = issue["number"], plan_data(plan)
    said = [] if pull else autopilot._commented_after(comments, plan)
    if said and (stored(gh, cfg, number)[1] or {}).get("state") == "split":
        said = [c for c in said if autopilot._counts(gh, (c.get("user") or {}).get("login"))]
    edits = [] if pull else autopilot.changed_after(gh, number, comments, plan)
    rewritten = None if pull else autopilot.plan_edit(gh, comments)
    if rewritten and rewritten["comment"]["id"] == plan["id"]:
        # A writer's edit of the plan comment itself, which `plan_data` reads nothing of.
        edits = sorted([*edits, rewritten], key=lambda change: usage.parse_iso(change["at"]))
    else:
        rewritten = None
    # The newest change after the plan, a comment, an edit of the issue's title or text, an
    # author's edit of their own comment or an edit of the plan: the engine is sent that one,
    # since it holds the earlier ones.
    edit = _newer_edit(said, edits)
    picked = _picked(said[-1].get("body"), data) if said and not edit else None
    result_id = _run_event_id(run.get("url"))

    def row(state):
        if state is None:
            raise Unfit("The item has no state to decide on.")
        seen = set(state["recentEvents"])
        told = any(event_id("comment", comment) in seen for comment in said)
        told = told or any(change["name"] in seen for change in edits)
        running = next(
            (a for a in state["pending"] if a["kind"] == "runAgent" and a.get("stage") == "plan"),
            None,
        )
        events = []
        # A plan run that the comment after the plan started is not this plan's.
        if running and result_id not in seen and not told:
            change = {"version": running.get("changeVersion")}
            events.append(_result(number, plan, data, run, change))
        if edit:
            if edit["name"] not in seen:
                if edit is rewritten and running and result_id not in seen:
                    # The plan's own result needs its record, which this never reads from a
                    # comment that someone changed.
                    raise Unfit("The edited plan's own result was never stored.")
                events.append(_edit_event(number, edit))
        elif said and event_id("comment", said[-1]) not in seen:
            asked = (state.get("attention") or {}).get("ref") or str(plan["id"])
            writer = state["state"] == "split"
            events.append(_said(gh, number, said[-1], picked, asked, writer=writer))
        return [*_first_split_result(gh, number, state, events), *events]

    def named(events):
        return [
            ("runAgent", "plan") if e["kind"] == "actionFinished" and "action" not in e else None
            for e in events
        ]

    state, answers, changed = decide_all(
        gh, cfg, number, row, pull=pull, action=named, write=write, with_changed=True
    )
    if write and (changed or "waitingChange" in state):
        for sent, _ in answers:
            _acknowledge(gh, sent)
    before = [name for name, key in REMEMBER.items() if record.get(key)]
    after = [name for name in state["asked"] if name in REMEMBER]
    limits = (cfg["autopilot"]["max_parts"], cfg["autopilot"]["max_depth"])
    view = _PlanView(issue, plan, data, run, start, pull, picked, said, limits)
    view.gh = gh
    view.listed = [held["item"] for held in state["parts"]]
    view.cause = record.get("cause") or ""
    if record.get("command") == "plan":
        # Whose change started this plan, which autopilot saved with its record; a plan that a
        # person started, or whose record lost it, finds the writer when it revises a split.
        view.writer = record.get("writer") or ""
        view.chain = record.get("chain") or []
    view.find_writer = lambda: _revision_writer(gh, number, comments, plan)
    if edit:
        view.edit, view.link = edit, _change_link(gh, number, edit)
    # Only plain comments after the plan, and no edit in the whole span (the newest edit alone
    # shows in `edit`): the plan's agent job may first run the change check.
    view.only_said = bool(said) and not edits
    if state["state"] == "split" and not _carries_out(gh, number, state):
        subs = [sub for sub in gh.sub_issues(number) if autopilot.in_repository(gh, sub)]
        return autopilot._parent_wait(gh, cfg, issue, subs)
    return view.carry(state["pending"], before, after)


def _revision_writer(gh, number, comments, plan):
    """The login of the writer whose change the plan comment `plan` of issue `number` followed:
    the newest change that counts (a comment, an edit of the issue, of the plan or of a comment)
    after the plan before it and not after `plan`, or "" when there is none or no plan before.
    A revised split names it on each part that it rewrites."""
    before = latest_plan([c for c in comments if c["id"] < plan["id"]])
    if before is None:
        return ""
    limit = usage.parse_iso(plan.get("created_at"))
    said = [
        c
        for c in autopilot._commented_after(comments, before)
        if c["id"] < plan["id"] and autopilot._counts(gh, (c.get("user") or {}).get("login"))
    ]
    edits = [
        change
        for change in autopilot.changed_after(gh, number, comments, before)
        if limit is None or (usage.parse_iso(change["at"]) or limit) <= limit
    ]
    edit = _newer_edit(said, edits)
    if edit:
        return edit["login"]
    return ((said[-1].get("user") or {}).get("login") or "") if said else ""


def _first_split_result(gh, number, state, events):
    """The events that report the result of the first split's `createParts` that the stored
    `state` of the parent `number` still holds, to send before `events`, the row's: a list with
    that action's result, or an empty one. It reports it only for a parent in `split` whose
    action has no `drop`, when `events` carry a writer's change or the state holds one that
    waits (`waitingChange`), and when autopilot filed parts of the parent. Without the result the
    engine only holds the change, since it takes the parts as still being filed."""
    if state["state"] != "split" or not (events or "waitingChange" in state):
        return []
    filing = [a for a in state["pending"] if a["kind"] == "createParts" and "drop" not in a]
    if not filing:
        return []
    subs = [sub for sub in gh.sub_issues(number) if autopilot.in_repository(gh, sub)]
    if not any(autopilot._part_of(sub, number) for sub in subs):
        return []
    ended = {held["item"]: held["state"] for held in state["parts"]}
    return [_parts_result(number, subs, filing[0], ended)[0]]


def _carries_out(gh, number, state):
    """Whether the outbox of the stored `state` of the parent `number`, which is in `split`, holds
    something for autopilot's step to carry out after a plan: a close, a plan run, a wait for a
    person (but not for the part that a revision kept, which is the parent's own wait on its
    parts), a revision (`createParts` with `drop`), or the first split's `createParts` while
    autopilot filed no part of it. With the parts filed, carrying it out again would file them
    twice, and the parent waits for them."""
    for action in state["pending"]:
        kind = action["kind"]
        if kind in ("close", "runAgent") or (kind == "createParts" and "drop" in action):
            return True
        if kind == "needPerson" and action["reason"] != "splitIncomplete":
            return True
        if kind == "createParts" and not autopilot.filed_split(gh, number):
            return True
    return False


def _change_link(gh, number, change):
    """The link to what the change `change` changed: the comment that its author edited, the
    plan comment, or issue `number`, whose title or text it changed."""
    if change["what"] == "comment":
        return change["url"]
    if change["what"] == "plan":
        return change["comment"].get("html_url") or autopilot.issue_url(gh, number)
    if change["what"] == "part":
        # The writer's change of the parent, else the App's comment that rewrote this part.
        return progress._own_link(gh, change["cause"]) or change["url"]
    return autopilot.issue_url(gh, number)


def _edited_what(change):
    """What `change`, an edit that counts, edited, as a run comment's reason says it: "the
    issue", "the plan", or "their comment" when its author edited their own comment."""
    return {"comment": "their comment", "plan": "the plan"}.get(change["what"], "the issue")


def _edited_phrase(change):
    """What `change`, an edit that counts, did, as a run comment's reason says it: "edited the
    issue", or, for a revised split's rewrite of a part, "changed #P, so this part changed". Below
    the first level, it names the chain: "changed #A, so part #B changed, so this part changed"."""
    if change["what"] == "part":
        chain = [step["issue"] for step in change.get("chain") or []]
        if chain:
            above = "".join(f", so part #{n} changed" for n in [*chain[1:], change["parent"]])
            return f"changed #{chain[0]}{above}, so this part changed"
        return f"changed #{change['parent']}, so this part changed"
    return f"edited {_edited_what(change)}"


def _safe_link(link):
    """`link`, or "" when it holds `<>()[]`, which a marker's chain refuses."""
    return "" if PART_CHANGE_UNSAFE.search(link) else link


def _part_steps(gh, edit):
    """The steps of the chain of changes that led to the revised split's rewrite `edit` of a part,
    top first, as {issue, link} pairs ending with the part itself, or [] at the first level, where
    `edit` has no chain. A link that is not on this repository's page, or holds `<>()[]`, is "",
    so it cannot end its Markdown link or open a marker."""
    chain = edit.get("chain")
    if not chain:
        return []
    steps = [
        *chain,
        {"issue": edit["parent"], "link": edit["cause"]},
        {"issue": edit.get("issue"), "link": edit["url"]},
    ]
    return [
        {
            "issue": step["issue"],
            "link": _safe_link(link),
        }
        for step in steps
        for link in [progress._own_link(gh, step["link"]) if gh else ""]
    ]


def edit_reason(edit, gh=None):
    """Why a plan starts again for the change `edit` (`autopilot.changed_after`,
    `autopilot.plan_edit`): who edited what. For a revised split's rewrite of a part, who changed
    the parent and what NexKit rewrote of the part. Below the first level it names the chain,
    "#A changed, so part #B changed, so part #C changed", each step with its link on this
    repository's page, which needs `gh`."""
    if edit["what"] == "part":
        parent, fields = edit["parent"], " and ".join(edit["fields"])
        steps = _part_steps(gh, edit)
        if steps:
            names = [
                f"[#{step['issue']} changed]({step['link']})"
                if step["link"]
                else f"#{step['issue']} changed"
                for step in steps
            ]
            head = ", so part ".join(names)
            first = steps[0]["issue"]
            return (
                f"{head}: `@{edit['login']}` changed #{first}, and NexKit rewrote the {fields} "
                "of this part"
            )
        return (
            f"#{parent} changed, so this part changed: `@{edit['login']}` changed #{parent}, "
            f"and NexKit rewrote the {fields} of this part"
        )
    after = "" if edit["what"] == "plan" else " after the plan"
    return f"`@{edit['login']}` edited {_edited_what(edit)}{after}"


def _newer_edit(said, edits):
    """The newest of the changes `edits` (`autopilot.changed_after`) when it is after the newest
    of the collaborators' comments `said`, otherwise None."""
    if not edits:
        return None
    if not said:
        return edits[-1]
    latest = usage.parse_iso(said[-1].get("created_at"))
    when = usage.parse_iso(edits[-1]["at"])
    return edits[-1] if latest is None or (when is not None and when > latest) else None


# What a person is told about a change that a writer or a collaborator made to an issue after its
# plan (`change_notice`). `{who}` is `WHO_*`, `{link}` the link to the change, with its space.
WHO_EDITED = "`@{login}` edited the issue"
WHO_EDITED_COMMENT = "`@{login}` edited their comment"
WHO_COMMENTED = "`@{login}` commented on the issue"
WHO_UNKNOWN = "The issue changed"
WHO_REQUIREMENTS = "The requirements changed"
CHANGE_LINK = " ([what changed]({link}))"
# A change that came while a plan or implement round ran, by the round's stage and whether
# autopilot takes the issue: the change waits for the round to end.
CHANGE_DURING = {
    ("plan", True): (
        "{who} while this round ran{link}. The change waits for the round to end, then "
        "autopilot plans the issue again with it."
    ),
    ("plan", False): (
        "{who} while this round ran{link}. The change waits for the round to end, then "
        "`/nexkit plan` plans the issue again with it."
    ),
    ("implement", True): (
        "{who} while this round ran{link}. The change waits for the round to end: autopilot "
        "then plans the issue again with it, unless the round opened a pull request, where "
        "`/nexkit fix <change>` carries it on."
    ),
    ("implement", False): (
        "{who} while this round ran{link}. The change waits for the round to end, then "
        "`/nexkit plan` plans the issue again with it, or, when the round opened a pull "
        "request, `/nexkit fix <change>` carries it on there."
    ),
    # A round of the issue's pull request: the fix round that carries the change on revises the
    # plan's criteria with it.
    ("fix", True): (
        "{who} while this round ran{link}. The change waits for the round to end, then one fix "
        "round carries it on and revises the plan's criteria."
    ),
    ("fix", False): (
        "{who} while this round ran{link}. The change waits for the round to end, then "
        "`/nexkit fix <change>` on this pull request carries it on."
    ),
}
CHANGE_DURING[("review", True)] = CHANGE_DURING[("fix", True)]
CHANGE_DURING[("review", False)] = CHANGE_DURING[("fix", False)]
# What a reply says, without autopilot, while a change of requirements is stored and not yet
# carried on. The bare `/nexkit fix` would carry the change into the code and never revise the
# plan's criteria (`publish.revise_criteria` needs a note), so the reply names the note.
CHANGE_REQUIREMENTS_REPLY = (
    "{who}{link} while pull request #{pull} is open. `/nexkit fix <change>` on the pull "
    "request carries the change on and revises the plan's criteria."
)
# A change after the plan, with no autopilot to plan again: in a reply, and in the run comment of
# a `/nexkit go`, which implements the plan as it was.
CHANGE_SINCE_PLAN = {
    "reply": ("{who} after its plan{link}. `/nexkit plan` plans the issue again with the change."),
    "go": (
        "{who} after its plan{link}, and this round implements the plan as it was. To carry the "
        "change on, comment `/nexkit fix <change>` on the round's pull request, or "
        "`/nexkit plan` once the round ends without one."
    ),
}


def _change_who(gh, number, said, edit):
    """(who, link) of the change that a notice names: the newest change after the plan, which
    is `edit` (a change to the title or text, or an edit of a writer's own comment) or else the
    newest comment of `said`, or no one when GitHub shows none. The link is one on this
    repository's page, with its space."""
    if edit:
        template = WHO_EDITED_COMMENT if edit["what"] == "comment" else WHO_EDITED
        who = template.format(login=edit["login"])
        if edit["what"] == "part":
            who = f"`@{edit['login']}` {_edited_phrase(edit)}"
        url = _change_link(gh, number, edit)
    elif said:
        login = (said[-1].get("user") or {}).get("login")
        who = WHO_COMMENTED.format(login=login) if login else WHO_UNKNOWN
        url = said[-1].get("html_url")
    else:
        return WHO_UNKNOWN, ""
    link = progress._own_link(gh, url)
    return who, CHANGE_LINK.format(link=link) if link else ""


def _requirement_who(gh, entry):
    """(who, link) of the change of requirements `entry` (`_requirement_entries`) for a notice,
    as `_change_who` gives them: who is "`@alice` edited the issue" and link is the link to
    the change, with its space, or "" when it is not on this repository's page. With no entry,
    ("The requirements changed", "")."""
    if entry is None:
        return WHO_REQUIREMENTS, ""
    _, _, login, url, what, _ = entry
    link = progress._own_link(gh, url)
    return f"`@{login}` {what}", CHANGE_LINK.format(link=link) if link else ""


def change_notice(
    gh, cfg, number, comments, *, since=None, stage=None, reply=False, pull_comments=None, pull=None
):
    """One line that says a change to work item `number` waits for a round, came after its plan,
    or changed its requirements while its pull request is open, or "" when there is none to say.
    It is display only: the engine decides what a change starts (`on_textChanged`,
    `on_commented`), and nothing reads the line back. A change is a collaborator's comment that
    is no command (`autopilot._commented_after`), an edit of the title or text, or of a writer's
    own comment, that counts (`autopilot.changed_after`), after the comment `since` or, with
    none, after the issue's latest plan.

    With `since`, the run comment of a `stage` round of the issue (`plan` or `implement`), the
    line says that the newest change after it waits for the round to end, and what follows. A
    `fix` or `review` round of the issue's pull request gives its comment as `since` and
    `pull_comments`, the pull request's comments, and `pull` its number: the change is then a
    writer's change of requirements after it (`requirements_note` counts them), and the line says
    what carries it on. With no `since`, it is for an issue that autopilot does not take, where
    nothing starts by itself, and only for a reply (`reply`) or the run comment of a `/nexkit go`.
    A reply says only what works for its reader: while the stored state holds a change of
    requirements (`requirementsChanged`, an open pull request) and no run of an agent, it says that
    `/nexkit fix <change>` on the pull request carries it on, and once a fix round has carried
    it on nothing; otherwise it says that the issue changed after its plan and that
    `/nexkit plan` plans it again, while that command works: the stored state holds no change
    and no run of an agent. The line is redacted, mentions no one and opens no marker
    (`progress.sanitised`). Never raises: a GitHub error or a refusal gives ""."""
    try:
        taken = item_taken(gh, cfg, number)
        if since is not None:
            if stage in ("fix", "review"):
                if pull_comments is None or not since.get("created_at"):
                    return ""
                entries = _requirement_entries(
                    gh, number, comments, pull_comments, since["created_at"], pull
                )
                if not entries:
                    return ""
                who, link = _requirement_who(gh, entries[-1])
                return progress.sanitised(CHANGE_DURING[stage, taken].format(who=who, link=link))
            if stage not in ("plan", "implement"):
                return ""
            if not any(comment["id"] == since["id"] for comment in comments):
                return ""
            said = autopilot._commented_after(comments, since)
            edit = _newer_edit(said, autopilot.changed_after(gh, number, comments, since))
            if not said and not edit:
                return ""
            who, link = _change_who(gh, number, said, edit)
            return progress.sanitised(CHANGE_DURING[stage, taken].format(who=who, link=link))
        if taken:
            return ""
        doc = None
        try:
            doc = stored(gh, cfg, number)[1]
        except Refused:
            pass
        running = any(action["kind"] == "runAgent" for action in (doc or {}).get("pending") or [])
        if reply and "requirementsChanged" in (doc or {}) and (doc or {}).get("change"):
            if running:
                return ""
            return _requirements_reply(gh, number, comments, doc)
        plan = latest_plan(comments)
        if plan is None:
            return ""
        said = autopilot._commented_after(comments, plan)
        edit = _newer_edit(said, autopilot.changed_after(gh, number, comments, plan))
        if not said and not edit and not (doc or {}).get("waitingChange"):
            return ""
        if reply and doc is not None and (doc.get("change") or running):
            return ""
        who, link = _change_who(gh, number, said, edit)
        notice = CHANGE_SINCE_PLAN["reply" if reply else "go"]
        return progress.sanitised(notice.format(who=who, link=link))
    except (GitHubError, Refused):
        return ""


def _requirements_reply(gh, number, comments, doc):
    """The reply's line for the change of requirements that state `doc` of issue `number` holds
    while its pull request is open (`change_notice`): who changed what after the time
    `requirementsChanged` holds, when that can be found, and what carries it on."""
    try:
        pull = int(doc["change"]["id"])
    except (KeyError, TypeError, ValueError):
        return ""
    since = (doc["requirementsChanged"] or {}).get("since")
    entries = (
        _requirement_entries(gh, number, comments, gh.comments(pull), since, pull) if since else []
    )
    who, link = _requirement_who(gh, entries[-1] if entries else None)
    notice = CHANGE_REQUIREMENTS_REPLY.format(who=who, link=link, pull=pull)
    return progress.sanitised(notice)


# The reasons the engine waits for a person after a plan that it cannot split.
SPLIT_WAITS = ("splitDepth", "tooManyParts", "noParts", "partTitles")


def split_wait(reason, parts, most_parts, most_depth):
    """What a person does when the engine stops a plan that is too large for `reason`, one of
    `SPLIT_WAITS`, in autopilot's words: the plan lists `parts` parts, autopilot files at most
    `most_parts` and splits down to `most_depth` levels. `nexkit status` and the mention after the
    plan's report word it alike. Any other `reason` is read as `partTitles`."""
    if reason == "splitDepth":
        # Its scope was set levels above, so a person splits it on, or implements it.
        depth = autopilot.DEPTH_REASON.format(depth=most_depth)
        return autopilot.person(autopilot.DEPTH_DO, depth)
    if reason == "tooManyParts":
        why = f"its plan has {parts} parts again, and autopilot files at most {most_parts}"
        return autopilot.person(autopilot.SPLIT_DO, why)
    if reason == "noParts":
        why = "its plan is too large for one session and suggests no parts again"
        return autopilot.person(autopilot.SPLIT_DO, why)
    return autopilot.person(
        autopilot.SPLIT_DO, "the parts of its plan are titled like the issue again"
    )


class _PlanView:
    """What autopilot does for one answer of the engine after a plan, in the GitHub host's own
    words. `limits` is `autopilot.max_parts` and `autopilot.max_depth`, which its notes and
    reasons name."""

    def __init__(self, issue, plan, data, run, start, pull, picked, said, limits=(MAX_PARTS, 3)):
        self.issue, self.plan, self.data, self.run = issue, plan, data or {}, run
        self.start, self.pull, self.picked, self.said = start, pull, picked, said
        self.most_parts, self.most_depth = limits
        # The newest change to the issue's title or text after the plan, when it is newer than
        # the comments after the plan, and the link to the issue that shows it.
        self.edit, self.link = None, ""
        # The items that the stored state lists as parts, and the link to the writer's change
        # that led to the plan, for a revised split (`split`).
        self.listed, self.cause = [], ""
        # Whose change led to the plan, which a revision names on each part that it rewrites.
        self.writer, self.find_writer = "", lambda: ""
        # The changes down to this plan, as {issue, link} pairs, for a part's re-plan, and the
        # GitHub client whose repository's page its links must be on.
        self.chain, self.gh = [], None
        # Whether collaborators' plain comments after the plan are the only change since it.
        self.only_said = False

    def carry(self, pending, before, after):
        """The step for what the stored outbox `pending` holds, the first action of each kind
        (`show` and `cancel` carry nothing out). `before` and `after` are the marks of the
        re-plans that autopilot's record and the stored state hold."""
        kinds = {}
        for action in pending:
            if action["kind"] not in ("show", "cancel"):
                kinds.setdefault(action["kind"], action)
        if "close" in kinds:
            return self.closed(kinds["close"])
        if "createParts" in kinds:
            return self.split(kinds["createParts"], kinds.get("withdrawChange"))
        if "runAgent" in kinds:
            run = kinds["runAgent"]
            # Answers that the same answer of the engine showed, not an older one still pending.
            prefix = str(run["id"]).split(".")[0]
            shown = any(
                a["kind"] == "show"
                and a.get("what") == "answers"
                and str(a["id"]).split(".")[0] == prefix
                for a in pending
            )
            asked = [name for name in after if name not in before]
            return self.started(run, shown, asked)
        if "needPerson" in kinds:
            return self.waits(kinds["needPerson"]["reason"])
        raise Unfit("The item's stored state holds nothing to carry out after its plan.")

    def step(self, state, reason="", **fields):
        return autopilot._step(self.issue, state, reason, **fields)

    def closed(self, close):
        url = self.plan.get("html_url") or ""
        if close["outcome"] == "notPlanned":
            if not self.said or not self.picked:
                raise Unfit("The engine closes the issue as not planned with no answer to it.")
            by = (self.said[-1].get("user") or {}).get("login") or ""
            reason = f"@{by} answered with the option that only closes the issue"
            return self.step("close", reason, answer=self.picked[2], by=by, asked=url)
        # Another round would find the same.
        reason = "its plan finds that no change is needed"
        return self.step("close", reason, finding=self.data["no_change"], plan_url=url)

    def split(self, create, withdraw):
        # The engine withdraws a change when it splits the item that has one, and only then.
        named = (withdraw or {}).get("changeId")
        if named != (str(self.pull) if self.pull else None):
            if not self.pull:
                raise Unfit("The engine withdraws a change from an issue with no pull request.")
            why = f"The engine splits the issue without withdrawing pull request #{self.pull}."
            raise Unfit(why)
        # The parts the engine files, as the plan's record holds them, which needs no more
        # than the earlier parts that each part's `needs` names.
        recorded = self.data.get("split") or []
        if "drop" in create:
            return self.revision(create)
        parts = [recorded[part["key"] - 1] for part in create["parts"]]
        fields = {"parts": parts, "plan_url": self.plan.get("html_url") or "", "pull": self.pull}
        return self.step("split", "the plan splits the issue", **fields, **self.start)

    def revision(self, create):
        """The step that revises a split, from the engine's `createParts` that carries `change`
        and `drop`: the parts it adds, the numbers of the parts it changes with the texts of
        the plan's record, and the numbers of the parts it drops. A key that the record has
        no part for, or an item that is no issue number, is refused."""
        recorded = self.data.get("split") or []

        def entry(key):
            if not isinstance(key, int) or not 0 < key <= len(recorded):
                raise Unfit(
                    f"The engine's revision names part {key}, which the plan does not list."
                )
            return recorded[key - 1]

        def number(item):
            if not str(item).isdigit():
                raise Unfit(f"The engine's revision names {item}, which is no issue number.")
            return int(item)

        added = [
            {
                **entry(part["key"]),
                "key": part["key"],
                "needs": list(part["needs"]),
                "needs_items": [number(item) for item in part.get("needsItems") or []],
            }
            for part in create["parts"]
        ]
        change = []
        for found in create.get("change") or []:
            name = (found.get("body") or {}).get("name") or ""
            key = int(name[5:]) if name.startswith("part-") and name[5:].isdigit() else None
            part = entry(key)
            change.append(
                {
                    "number": number(found["item"]),
                    "key": key,
                    "title": part["title"],
                    "body": part["body"],
                }
            )
        fields = {
            "action": create["id"],
            "parts": added,
            "change": change,
            "drop": [number(found["item"]) for found in create["drop"]],
            "listed": self.listed,
            "plan_url": self.plan.get("html_url") or "",
            "cause": self.cause,
            "writer": self.writer or self.find_writer(),
            "chain": self.chain,
        }
        return self.step("revise", "the new plan revises the split", **fields, **self.start)

    def started(self, run, shown, asked):
        start = self.start
        # What the run's comment links as the cause: the plan, or a writer's comment after it.
        cause = {"cause": self.plan["html_url"]} if self.plan.get("html_url") else {}
        if run["stage"] == "fix":
            reason = "the plan after the round that ran out of time needs nobody"
            fields = {**start, "target": self.pull, "note": autopilot.REPLANNED_NOTE, **cause}
            return self.step("start", reason, command="fix", **fields)
        if run["stage"] == "implement":
            return self.step("start", "the plan needs nobody", command="go", **start, **cause)
        if shown:
            found = [
                {"question": item["question"], "answer": item["recommended"]}
                for item in questions(self.data.get("questions"))
            ]
            reason = "autopilot answers the plan's questions"
            return self.step("start", reason, command="plan", answers=found, **start, **cause)
        if not asked:
            # Neither a comment nor an edit after the plan: a change that came while the plan ran.
            reason, cause = "the issue changed while its plan ran, so autopilot plans again", {}
            if self.edit:
                reason = edit_reason(self.edit, self.gh)
                cause = {"cause": self.link, "writer": self.edit["login"]}
                if self.edit["what"] == "part" and self.edit.get("issue"):
                    # The chain of changes down to this part, for the parts that its revision
                    # rewrites.
                    steps = [
                        *self.edit.get("chain", []),
                        {"issue": self.edit["parent"], "link": self.edit["cause"]},
                        {"issue": self.issue["number"], "link": self.edit["url"]},
                    ]
                    # A link that a marker's chain would refuse is left out, not the chain.
                    steps = [{**step, "link": _safe_link(step["link"])} for step in steps]
                    if len(steps) <= PART_CHANGE_CHAIN + 1:
                        cause["chain"] = steps
            elif self.said:
                said = self.said[-1]
                login = (said.get("user") or {}).get("login")
                if login:
                    reason = f"`@{login}` commented after the plan"
                cause = {"cause": said["html_url"]} if said.get("html_url") else {}
                if login:
                    # Whose change this plan follows, for the parts that its revision rewrites.
                    cause["writer"] = login
                if self.only_said:
                    start = {**start, "auto": f"{autopilot.AUTO},{COMMENTED}"}
            return self.step("start", reason, command="plan", **start, **cause)
        [name] = asked
        start = {**start, "note": self.note(name), "remember": {REMEMBER[name]: True}}
        return self.step("start", self.replan_reason(name), command="plan", **start, **cause)

    def parts(self):
        return planned_parts(self.plan, self.data)

    def note(self, name):
        if name == "fewer":
            return autopilot.FEWER_NOTE.format(parts=self.parts(), most=self.most_parts)
        if name == "parts":
            return autopilot.PARTS_NOTE
        repeated = autopilot.repeated_titles(self.issue, self.data.get("split") or [])
        titles = ", ".join(f'"{title}"' for title in repeated)
        return autopilot.TITLE_NOTE.format(titles=titles)

    def replan_reason(self, name):
        if name == "fewer":
            return (
                f"the plan has {self.parts()} parts and autopilot files at most {self.most_parts}, "
                "so autopilot plans again for fewer"
            )
        if name == "parts":
            return "the plan is too large and suggests no parts, so autopilot plans again"
        return "parts of the plan are titled like the issue, so autopilot plans again"

    def waits(self, reason):
        if reason == "question":
            text = self.run.get("attention") or autopilot.QUESTIONS_REASON
        elif reason == "askedAgain":
            text = autopilot.REPEATED
        elif reason == "closeRecommended":
            # The plan run's report names this reason and mentions `notify` with it, and an
            # older run that carried on records none.
            text = self.run.get("attention") or autopilot.CLOSE_UNFOUNDED
        elif reason == "handMadeChange":
            text = autopilot.protected_reason(protected_of(self.data))
        elif reason == "approval":
            # The plan is too large, and the engine splits an item with a change only from the
            # plan that a round which ran out of time asked for.
            text = TOO_LARGE
        elif reason in SPLIT_WAITS:
            text = split_wait(reason, self.parts(), self.most_parts, self.most_depth)
        else:
            raise Unfit(f"The engine waits for a person for {reason!r} after a plan.")
        return self.step("waits", text)


def _plan_version(gh, cfg, number):
    """The change version that the plan run of work item `number`'s stored state acts on, which
    the plan's result echoes: the head of the pull request that a plan after a round that ran
    out of time withdraws, and None for any other plan. None too when no state or plan run is
    stored, which the engine then refuses."""
    doc = stored(gh, cfg, number)[1]
    for action in (doc or {}).get("pending") or []:
        if action["kind"] == "runAgent" and action.get("stage") == "plan":
            return action.get("changeVersion")
    return None


def plan_finished(gh, cfg, number, output, ran=None, write=False):
    """The engine's actions after the plan `output` that a run posted for work item `number`: the
    plan's result is sent once, naming the plan run that the item's stored state holds
    (`pending_id`), under the item's own policies, as a person's command gets them: autopilot's
    only when it takes the item (`item_taken`). The answer is stored (`decide`) whatever it is,
    for a clean plan and one that finds no change too, and it serves both the person's mention
    (`report._planned`) and autopilot's carry-on (`plan_carries_on`). With `write`, which only
    `report` passes, the answer is stored. Raises `Refused`: with no configuration, and when the
    engine takes the result for nothing, since no plan run of the item waits for it."""
    if cfg is None:
        raise Unread(NO_CONFIG)
    data = plan_record(output)
    version = _plan_version(gh, cfg, number)
    result = {**spent(ran), "changeVersion": version, "output": plan_output({}, data, {})}
    event = _event(
        "actionFinished",
        number,
        None,
        _run_event_id(),
        changeVersion=version,
        result=result,
    )
    _, actions, changed = decide(
        gh,
        cfg,
        number,
        event,
        found_policies=policies(cfg, taken=item_taken(gh, cfg, number)),
        action=("runAgent", "plan"),
        write=write,
        with_changed=True,
    )
    if not changed:
        raise Unfit("The item has no plan run that this result answers.")
    return actions


def plan_carries_on(output, actions):
    """Whether autopilot carries on after the plan `output`, as the engine's `actions` after it
    (`plan_finished`) decide, so that `report` mentions nobody: a plan that finds no change
    carries on whatever else it says, also when the engine refused it (`actions` None). Otherwise
    the engine carries on when it starts something other than the implement round, or closes or
    splits the item, and a person is needed when it asks for one. A recommended answer that only
    closes the issue needs a person, whom `report` mentions: the sweep finds that mention since
    the run (`autopilot.mentioned`), so it mentions nobody again."""
    if filled(output.get("no_change")):
        return True
    if actions is None:
        return False
    kinds = {action["kind"]: action for action in actions}
    if "runAgent" in kinds:
        return kinds["runAgent"]["stage"] == "plan"
    return "needPerson" not in kinds


def _lifted_blockers(gh, cfg, issue, doc):
    """The `blockerClosed` events for each blocker wait of the stored state `doc` of `issue` whose
    blocker no longer blocks it: it closed, its *blocked by* mark was removed, or it is no longer
    a lower wave that the issue waits for. GitHub gives the issue no event when its blocker
    closes, so a state stored while the blocker was open keeps waiting for it. Each is named
    `blocker-<n>`, and none is sent when that name is among the recent events."""
    waits = [w for w in doc.get("waits") or [] if w["for"] == "blocker"]
    if not waits:
        return []
    blocking = set(blocking_ids(gh, cfg, issue))
    marked = {str(one["number"]): one for one in gh.blocked_by(issue["number"])}
    events, seen = [], set(doc["recentEvents"])
    for wait in waits:
        on = str(wait["on"])
        name = f"blocker-{on}"
        if on in blocking or name in seen:
            continue
        seen.add(name)
        found = marked.get(on)
        if found is None and on.isdigit():
            try:
                found = gh.issue(int(on))
            except GitHubError:
                found = None
        done = bool(found) and found.get("state") == "closed"
        done = done and found.get("state_reason") in (None, "completed")
        fields = {"blocker": on, "completed": done}
        events.append(_event("blockerClosed", issue["number"], None, name, **fields))
    return events


def first_plan(gh, cfg, issue, record, start, write=False):
    """The step that starts the first plan of `issue`, which has none yet, as the engine decides
    it on the item's stored state alone (`stored`, `decide`): autopilot's `requested` start of
    the plan, with no person behind it, named `start-<n>-<revision>` after the stored revision,
    so that a later start is never taken for a duplicate. When the stored state still holds a
    plan run that never started (the sweep's `_unrun` lets such a run go), that run is the
    engine's own answer and the plan starts, and the engine is not asked. A plan run that started
    is never started again here: a plan that stopped reaches the engine as a failure
    (`stage_stopped`), so a run still stored as started is running or lost, which the sweep
    handles, and the step raises `Unfit` (D15). Otherwise the host first sends `blockerClosed` for
    each blocker wait of the stored state whose blocker no longer blocks the issue
    (`_lifted_blockers`), since GitHub gives the issue no event when its blocker closes, and then
    the start, all stored as one revision. The plan runs only when the engine answers with a plan
    run; `start` is the step's fields. `record` is autopilot's record, which this decision no
    longer reads. With `write`, the engine's answer is stored (`decide`). Raises `Refused`, with
    no configuration or no state to decide on."""
    number = issue["number"]
    doc = stored(gh, cfg, number)[1] if cfg is not None else None
    if doc is None:
        raise Unfit("The item has no state to decide on.")
    view = _PlanView(issue, {}, {}, {}, start, None, None, [])
    held = [a for a in doc["pending"] if a["kind"] == "runAgent" and a.get("stage") == "plan"]
    if held and held[0].get("started"):
        raise Unfit("The item holds a plan run that started, which NexKit does not start again.")
    if held:
        # The plan run is the engine's own answer, which the stored state still holds.
        return view.step("start", "no plan yet", command="plan", **start)

    def rows(state):
        name = f"start-{number}-{state['revision']}"
        fields = {"what": "start", "by": None, "note": "", "plan": None, "title": state["title"]}
        start = _event("requested", number, None, name, **fields)
        return [*_lifted_blockers(gh, cfg, issue, state), start]

    _, answers = decide_all(
        gh,
        cfg,
        number,
        rows,
        until=lambda acts: any(a["kind"] == "runAgent" for a in acts),
        write=write,
    )
    if any(a["kind"] == "runAgent" and a["stage"] == "plan" for _, acts in answers for a in acts):
        return view.step("start", "no plan yet", command="plan", **start)
    raise Unfit("The engine starts no plan for a new issue.")


def plan_answered(gh, cfg, issue, found, start, write=False):
    """The step that starts a new plan of `issue` after a plan stopped as blocked with questions
    that autopilot answers with `found`, as the engine decides it on the item's stored state
    alone: autopilot's `requested` plan, with no person behind it, named `start-<n>-<revision>`
    as `first_plan` names its start. The stored state holds the stopped plan as `failed`
    (`stage_stopped`), which a retry of the run could not take. The answers are posted, and the
    plan starts, only when the engine answers with a plan run; `start` is the step's fields. With
    `write`, the engine's answer is stored (`decide`). Raises `Refused`, with no configuration or
    no state to decide on, and `Unfit` when the engine starts no plan."""
    number = issue["number"]
    doc = stored(gh, cfg, number)[1] if cfg is not None else None
    if doc is None:
        raise Unfit("The item has no state to decide on.")
    name = f"start-{number}-{doc['revision']}"
    fields = {"what": "plan", "by": None, "note": "", "plan": None}
    event = _event("requested", number, None, name, **fields)
    _, actions = decide(gh, cfg, number, event, write=write)
    if not any(a["kind"] == "runAgent" and a["stage"] == "plan" for a in actions):
        raise Unfit("The engine starts no plan after autopilot's answers.")
    fields = {**start, "target": number, "note": autopilot.answer_note(found)}
    reason = "autopilot answers the questions of the blocked plan"
    return autopilot._step(issue, "start", reason, command="plan", answers=found, **fields)


VOUCHED = "a writer vouched for it again"


def vouched(gh, cfg, issue, comment, run, record, start, pull=None, write=False):
    """The step after a writer vouched for `issue` again once an untrusted edit stopped the
    round whose run comment `comment` holds the marker `run` (`autopilot._vouched_again`), as the
    engine decides it on the item's stored state alone (`stored`, `decide`): the state is `failed`
    with attention `untrusted` for a round that stopped, or `ready` for a merge that did, and the
    writer's newer vouch (`autopilot.vouch`) is a `requested` `trust` with role `writer`, named
    `comment-<id>` as `take` names it. When the item's own run already took that vouch (its name is
    among the stored recent events), nothing is sent: the step carries out what the state holds
    (`_vouch_held`), a plan, an automatic fix round, the checks and review, or the wait
    for a person. So does an issue whose stored state still holds its plan run, since an untrusted
    edit's stop of a plan never reaches the engine and the engine ignores a vouch there: the plan
    starts again. A plan, a fix round or the checks and review start only when the state or the
    engine's answer holds them; a pull request with no automatic round left waits for a person.
    `record` is autopilot's record, which this decision no longer reads. With `write`, the engine's
    answer is stored (`decide`). Raises `Refused`, with no configuration or no state to decide
    on."""
    number = issue["number"]
    found = autopilot.vouch(gh, issue)
    if found is None or found["id"] <= comment["id"]:
        raise Unfit("No writer vouched for the issue after the round that stopped.")
    doc = stored(gh, cfg, number)[1] if cfg is not None else None
    if doc is None:
        raise Unfit("The item has no state to decide on.")
    actions = _vouch_actions(gh, cfg, number, found, doc, pull, write)
    kinds = {action["kind"]: action for action in actions}
    agent = kinds.get("runAgent")
    if agent and agent["stage"] == "plan" and pull is None:
        return autopilot._step(issue, "start", VOUCHED, command="plan", **start)
    if agent and agent["stage"] == "fix" and pull is not None:
        fields = {**start, "target": pull, "auto": "true", "command": "fix", "count": True}
        return autopilot._step(issue, "start", VOUCHED, **fields)
    if "runChecks" in kinds and pull is not None:
        fields = {**start, "target": pull, "auto": "true", "command": "review"}
        return autopilot._step(issue, "start", VOUCHED, **fields)
    if (kinds.get("needPerson") or {}).get("reason") == "roundsUsedUp" and pull is not None:
        do = f"comment `/nexkit fix` on pull request #{pull} for what still fails"
        why = f"{VOUCHED}, but it has no automatic fix rounds left"
        return autopilot._step(issue, "waits", autopilot.person(do, why))
    raise Unfit("The engine starts nothing after a writer vouched for the item again.")


def _vouch_actions(gh, cfg, number, found, doc, pull, write):
    """The engine's actions for the writer's vouch `found` on the item's stored state `doc`: what
    `_vouch_held` says when the vouch is taken already or the state holds the issue's plan run,
    otherwise the answer to the vouch as a `requested` `trust` (`decide`)."""
    name = event_id("comment", found)
    pending = any(a["kind"] == "runAgent" and a.get("stage") == "plan" for a in doc["pending"])
    if name in doc["recentEvents"] or (pull is None and pending):
        return _vouch_held(doc)
    login = (found.get("user") or {}).get("login") or ""
    fields = {"what": "trust", "by": _person(login, "writer"), "note": "", "plan": None}
    event = _event("requested", number, found.get("created_at"), name, **fields)
    return decide(gh, cfg, number, event, pull=pull, write=write)[1]


def _vouch_held(doc):
    """What the stored state `doc` holds for a writer's vouch to carry out, as the engine's
    actions: its first pending run (a plan or a fix) or checks, otherwise the wait for a person
    that its attention names, otherwise nothing."""
    for action in doc["pending"]:
        if action["kind"] in ("runAgent", "runChecks"):
            return [action]
    if doc["attention"]:
        return [{"kind": "needPerson", "reason": doc["attention"]["reason"]}]
    return []


def sweep(cfg, where, starts, issues, running, awaited):
    """The start steps `starts` (no pull request, in `scope`'s order) that start, in the engine's
    order: its `sweep`, which orders them and keeps them within `autopilot.max_parallel`, with each
    issue's labels as its tags and its milestone's place in due-date order as its group, and
    `running` issues in progress (`autopilot.preview`). The others become waits in the GitHub host's
    own words. `issues` maps a number to its issue, and `awaited` a number to the pull requests that
    wait for it as a bug issue about the default branch. An engine that refuses the sweep leaves
    each issue that would start waiting for a person."""
    listed = [m["number"] for m in where.get("milestones") or []]
    items = []
    for one in starts:
        issue = issues[one["number"]]
        number = (issue.get("milestone") or {}).get("number")
        items.append(
            {
                "item": str(one["number"]),
                "tags": sorted(autopilot.labels_of(issue)),
                "group": listed.index(number) if number in listed else None,
                "wave": autopilot.wave(cfg, issue)[0],
                "awaited": bool(awaited.get(one["number"])),
                "account": None,
            }
        )
    request = {
        "protocol": 1,
        "call": "sweep",
        "policies": {
            **policies(cfg),
            "maxParallel": cfg["autopilot"]["max_parallel"],
            "priority": list(where["priority"]),
        },
        "running": running,
        "limited": [],
        "items": items,
    }
    found = program.call("sweep", request)
    if "error" in found:
        for one in starts:
            one.update(state="waits", reason=refused_reason(found["error"]), person=True)
        return []
    by_number = {str(one["number"]): one for one in starts}
    for wait in found["waits"]:
        reason = f"{wait['running']} issues are in progress (max_parallel)"
        by_number[wait["item"]].update(state="waits", reason=reason, person=False)
    started = []
    for start in found["starts"]:
        one = by_number[start["item"]]
        if start["beyondLimit"]:
            waiting = awaited[one["number"]]
            names = ", ".join(f"#{n}" for n in waiting)
            those = (
                f"pull requests {names} wait" if len(waiting) > 1 else f"pull request {names} waits"
            )
            one["reason"] += f"; {those} for it, so it starts beyond max_parallel"
        started.append(one)
    return started


# -- a blocked round ------------------------------------------------------------------


def asked_of(run):
    """The questions of the blocked round whose marker is `run`, as its agent named them:
    options by their numbers from 1, as the round's result gives them."""
    asked = []
    for item in questions(run.get("questions")):
        options = item["options"]
        replans = replanning_options(item)
        asked.append(
            {
                "question": item["question"],
                "options": options,
                "recommended": _number(options, recommended_option(item)),
                "closes": _number(options, closing_option(item)),
                "replans": [_number(options, option) for option in replans],
            }
        )
    return asked


def round_output(run):
    """The result of the implement round that stopped as blocked, whose marker is `run`, for
    what the engine decides from: its questions, the protected paths its change needs, and
    its finding that no change is needed."""
    return {
        "status": "blocked",
        "summary": "",
        "blocker": "",
        "questions": asked_of(run),
        "checks_run": [],
        "protected": protected_of(run),
        "changes": [],
        "testing": "",
        "outside_plan": [],
        "reviewer_notes": [],
        "no_change": run.get("no_change") or "",
    }


def _round_result(number, comment, run):
    """The end of the `/nexkit go` whose run comment `comment` holds the marker `run`: a
    blocked round's result, or for any other failed round an agent error, worded from NexKit's
    own marker and never from agent text. `decide`'s `action=` names the pending run it answers."""
    if run.get("outcome") == "agent_blocked":
        result = {**AGENT, "output": round_output(run)}
    else:
        text = str(run.get("attention") or "The round failed.")[: LONGEST["reason"]]
        result = {**AGENT, "error": text, "output": None}
    return _event(
        "actionFinished",
        number,
        comment.get("created_at"),
        _run_event_id(run.get("url")),
        changeVersion=None,
        result=result,
    )


def after_go(gh, cfg, issue, comment, run, record, start, comments, write=False):
    """The step after the `/nexkit go` of `issue` whose run comment `comment`, with the
    marker `run`, says it stopped as blocked, with questions or protected paths or with
    nothing to answer, or failed on an error and not on time (`autopilot.engine_round`,
    `autopilot._assess`), as the engine decides it on the item's stored state alone. It sends
    only what that state does not hold yet: the round's result, while the state still waits for
    the implement run and does not have the result's event among its recent events; then a
    writer's answer that picks the option that only closes the issue, which names the question
    reference the state holds, or a collaborator's comment since, or the close of an issue that
    blocked it after the round started, each unless its id is in the recent events, because
    `take` or `report` stored it. When nothing is left to send, the step carries out what the
    state holds (`_held`): a pending run, a close, or the wait for a person. `record` is
    autopilot's record, which this decision no longer reads, and `start` what a command that
    the step starts begins from. With `write`, which only the run of the item's group passes,
    the engine's answer is stored (`decide_all`). Raises `Refused`, with no configuration or no
    state to decide on."""
    number = issue["number"]
    said = autopilot._commented_after(comments, comment)
    # With no comment after the round, a change to the issue's title or text counts as one.
    edits = [] if said else autopilot.changed_after(gh, number, comments, comment)
    edit = edits[-1] if edits else None
    picked = _picked(said[-1].get("body"), run) if said else None
    by = ((said[-1].get("user") or {}).get("login") or "") if picked else ""
    view = _RoundView(issue, run, start, said, picked)
    if edit:
        view.edit, view.link = edit, _change_link(gh, number, edit)
    doc = stored(gh, cfg, number)[1] if cfg is not None else None
    if doc is None:
        raise Unfit("The item has no state to decide on.")
    seen = set(doc["recentEvents"])
    result = _round_result(number, comment, run)
    waiting = any(a["kind"] == "runAgent" and a.get("stage") == "implement" for a in doc["pending"])
    send_result = result["id"] not in seen and waiting
    events = [result] if send_result else []
    heard, restart = None, False
    if said:
        at, name = said[-1].get("created_at"), event_id("comment", said[-1])
        login = (said[-1].get("user") or {}).get("login") or ""
        # `take` stored it: a writer's pick on the questions as an answer (`_closing_answer`),
        # any other comment as a comment. A comment that `take` stored before the questions
        # existed, while the round ran, is a change of the state (`waitingChange`), so it is
        # among the recent events, and its pick is still answered while the state waits for
        # answers or for the round's result, under a name of its own.
        taken = name in seen
        answers_name = f"{name}-answer" if taken else name
        pending = send_result or _waiting_asked(doc) is not None
        if answers_name in seen or (taken and not (picked and by and pending)):
            heard = "commented"
        elif picked and by and gh.can_write(by):
            # Closing is a write: a collaborator who may only read comments on the questions.
            asked = pending_id(doc, "runAgent", "implement") if send_result else None
            asked = asked or (doc.get("questions") or {}).get("ref")
            if asked is None:
                raise Unfit("The round has no questions that the answer names.")
            answers = [{"question": picked[0], "option": picked[1]}]
            fields = {"by": _person(by, "writer"), "answers": answers, "note": "", "asked": asked}
            events.append(_event("answered", number, at, answers_name, **fields))
        elif taken:
            heard = "commented"
        else:
            # A collaborator, as `autopilot._commented_after` reads them.
            text = {"name": "comment", "ref": str(said[-1]["id"])}
            by_reader = _person(login, "reader")
            events.append(_event("commented", number, at, name, by=by_reader, text=text))
    elif edit:
        # `take` stored it, or this sends it: a writer's change of the title or text.
        if edit["name"] in seen:
            heard = "textChanged"
        else:
            events.append(_edit_event(number, edit))
    else:
        closed = _closed_since(gh, issue, comment)
        view.closed = list(closed)
        for found, done in closed.items():
            name = f"blocker-{found}"
            if name in seen:
                heard = "blockerClosed"
                continue
            events.append(
                _event("blockerClosed", number, None, name, blocker=str(found), completed=done)
            )
        if not send_result:
            begin = _restart(doc, number)
            if begin is not None:
                events.insert(0, begin)
                restart = True
    if not events:
        view.by_event = heard
        return view.carry(_held(doc))
    state, answers = decide_all(
        gh,
        cfg,
        number,
        events,
        action=("runAgent", "implement"),
        until=lambda acts: any(x["kind"] in ("runAgent", "close", "createParts") for x in acts),
        write=write,
    )
    actions = []
    for sent, found in answers:
        if found:
            actions = found
            view.by_event = sent["kind"]
            if write:
                _acknowledge(gh, sent)
    if restart:
        # A request shows no answers, though the state says that autopilot's answers started it.
        actions = _with_answers(actions, state)
    return view.carry(actions or _held(state))


def _restart(doc, number):
    """Autopilot's `requested` start of the round that the stored state `doc` of work item
    `number` waits to start, or None. A stored round that autopilot's answers or its split
    restart has no run pending, only a `start` wait, in `working`, `planning` or `fixing`."""
    if doc["state"] not in ("working", "planning", "fixing"):
        return None
    if any(a["kind"] == "runAgent" for a in doc["pending"]):
        return None
    if not any(wait["for"] == "start" for wait in doc["waits"]):
        return None
    name = f"start-{number}-{doc['revision']}"
    fields = {"what": "start", "by": None, "note": "", "plan": None}
    return _event("requested", number, None, name, **fields)


def _with_answers(actions, doc):
    """`actions` and, when they run an agent that autopilot's answers started, which the state
    `doc` says in its `asked`, the `show` of those answers, if they do not hold it."""
    shown = any(a["kind"] == "show" and a["what"] == "answers" for a in actions)
    runs = any(a["kind"] == "runAgent" for a in actions)
    if runs and not shown and "answers" in doc["asked"]:
        return [*actions, {"kind": "show", "what": "answers"}]
    return actions


def _held(doc):
    """What the stored state `doc` holds for autopilot to carry out, as the engine's actions:
    its pending run, with autopilot's answers shown when it answered, or its pending close; a
    change that ends as `noChange` closes as completed;
    otherwise the wait for a person that its attention names. None when it holds nothing."""
    for action in doc["pending"]:
        if action["kind"] == "runAgent":
            return _with_answers([action], doc)
    for action in doc["pending"]:
        if action["kind"] == "close":
            return [action]
    if doc["state"] == "noChange":
        return [{"kind": "close", "outcome": "completed"}]
    if doc["attention"]:
        return [{"kind": "needPerson", "reason": doc["attention"]["reason"]}]
    return []


def _closed_since(gh, issue, comment):
    """{number: completed} of the issues that block `issue` and closed after the round of the
    run comment `comment` started."""
    started = autopilot.parse_iso(comment.get("created_at"))
    return {
        blocker["number"]: blocker.get("state_reason") in (None, "completed")
        for blocker in sorted(gh.blocked_by(issue["number"]), key=lambda found: found["number"])
        if blocker.get("state") == "closed" and autopilot._later(blocker.get("closed_at"), started)
    }


class _RoundView:
    """What autopilot does for one answer of the engine after a blocked `/nexkit go`, in
    the GitHub host's own words."""

    def __init__(self, issue, run, start, said, picked):
        self.issue, self.run, self.start, self.said, self.picked = issue, run, start, said, picked
        self.closed, self.by_event = [], None
        # The change to the issue's title or text after the round, and the link to the issue.
        self.edit, self.link = None, ""

    def step(self, state, reason="", **fields):
        return autopilot._step(self.issue, state, reason, **fields)

    def carry(self, actions):
        kinds = {action["kind"]: action for action in actions}
        run = self.run
        if "close" in kinds and kinds["close"]["outcome"] == "notPlanned":
            by = (self.said[-1].get("user") or {}).get("login") or ""
            reason = f"@{by} answered with the option that only closes the issue"
            fields = {"answer": self.picked[2], "by": by, "asked": run.get("url") or ""}
            return self.step("close", reason, **fields)
        if "close" in kinds:
            # The recommended answer only closes the issue: another round would find the same.
            reason = "the last round found no change is needed and recommends closing the issue"
            return self.step("close", reason, finding=run["no_change"], run_url=run.get("url"))
        if "runAgent" in kinds:
            shown = any(a["kind"] == "show" and a["what"] == "answers" for a in actions)
            return self.started(kinds["runAgent"]["stage"], shown)
        if "needPerson" in kinds:
            return self.waits(kinds["needPerson"]["reason"])
        raise Unfit("The engine answered nothing to carry out.")

    def started(self, stage, shown):
        start, number = self.start, self.issue["number"]
        found = [
            {"question": item["question"], "answer": item["recommended"]}
            for item in questions(self.run.get("questions"))
        ]
        if shown and stage == "plan":
            note = f"{autopilot.REPLAN_NOTE}\n\n{autopilot.answer_note(found)}"
            fields = {**start, "target": number, "note": note}
            reason = (
                "autopilot answers the blocked round with an option that a new plan carries out"
            )
            return self.step("start", reason, command="plan", answers=found, replan=True, **fields)
        if shown:
            fields = {**start, "target": number, "note": autopilot.answer_note(found)}
            reason = "autopilot answers the questions of the blocked round"
            return self.step("start", reason, command="go", answers=found, **fields)
        if stage != "plan":
            raise Unfit(f"The engine starts {stage} after a blocked round with no answers.")
        cause = {}
        # A change to the issue is sent only when no comment came after the round, so an edit
        # here is the newest change, even when it is an author's edit of their own comment,
        # which the engine hears as a `commented` event.
        if self.edit and not self.closed:
            what = _edited_phrase(self.edit)
            reason = f"`@{self.edit['login']}` {what} after the stopped `/nexkit go`"
            cause = {"cause": self.link}
        elif self.by_event == "commented":
            reason = "collaborators commented after the stopped `/nexkit go`"
        else:
            listed = ", ".join(f"#{n}" for n in self.closed)
            reason = f"{listed}, which blocked it, closed after the stopped `/nexkit go`"
        reason += ", so autopilot plans again"
        return self.step("start", reason, command="plan", **start, **cause)

    def waits(self, reason):
        if reason == "handMadeChange":
            text = autopilot.protected_reason(protected_of(self.run))
        elif reason == "askedAgain":
            text = autopilot.REPEATED
        elif reason == "closeRecommended":
            text = autopilot.CLOSE_UNFOUNDED
        elif reason in ("question", "blocked", "roundFailed"):
            text = self.run.get("attention") or autopilot.failed_reason("go")
        else:
            raise Unfit(f"The engine waits for a person for {reason!r} after a stopped round.")
        return self.step("waits", text)


def _carries_on(actions):
    """Whether the engine's `actions` after a stopped round start a run or close the issue.
    Any wait for a person, the recommended answer that only closes the issue included, needs
    that person now, so `report` mentions them and the sweep does not (see
    `docs/github-host-words.md#the-engines-words-on-github`)."""
    return any(action["kind"] in ("runAgent", "close") for action in actions)


def stage_stopped(gh, cfg, decision, agent, ran=None, write=False):
    """The engine's actions after the plan or the `/nexkit go` of `decision` stopped with the
    agent's result `agent`, which the item's stored state, waiting for that stage's run, takes.
    An implement run that stopped as blocked sends the round's result, with its questions and the
    protected paths its change needs, and any other failure an agent error, worded from the
    clipped text of `agent`. A plan run has no blocked status in its result, so it always goes as
    an agent error, with the blocker's text of a blocked plan or the agent's error, clipped the
    same way: the engine moves the item to `failed` with that text as its attention, and a
    writer's next command starts at once. Transient stops are not sent here, nor are time-outs
    of an implement run (`stop_carried_on`); a plan that ran out of time is. Nothing is sent when
    the stored state holds no run of that stage to answer, or already holds the event of this run
    (`report` stored it, or the sweep's `after_go` did): the actions are then what the state holds
    (`_held`). With `write`, which the `report` of the item's group passes, the answer is stored
    (`decide`). Raises `Refused`, with no configuration or no state to decide on."""
    from .report import _autopilot_fields

    agent = agent or {}
    stage, number = decision["action"], decision["issue"]
    if stage not in ("plan", "implement"):
        raise Unfit(f"No stopped {stage} run is sent as a stage's stop.")
    doc = stored(gh, cfg, number)[1] if cfg is not None else None
    if doc is None:
        raise Unfit("The item has no state to decide on.")
    waiting = any(a["kind"] == "runAgent" and a.get("stage") == stage for a in doc["pending"])
    if not waiting or _ran_here(doc) is not None:
        return _held(doc)
    version = None
    if stage == "plan":
        output = agent.get("output") or {}
        text = str(agent.get("error") or output.get("blocker") or "")
        text = (text or "The plan stopped.")[: LONGEST["reason"]]
        version = _plan_version(gh, cfg, number)
        result = {**spent(ran), "changeVersion": version, "error": text, "output": None}
    elif agent.get("status") == "blocked":
        found = _autopilot_fields(agent)
        run = {**found, "protected_paths": protected_of(agent.get("output"))}
        result = {**spent(ran), "output": round_output(run)}
    else:
        text = str(agent.get("error") or "The round failed.")[: LONGEST["reason"]]
        result = {**spent(ran), "error": text, "output": None}
    event = _event(
        "actionFinished", number, None, _run_event_id(), changeVersion=version, result=result
    )
    _, actions = decide(gh, cfg, number, event, action=("runAgent", stage), write=write)
    return actions


def round_carried_on(gh, cfg, issue, decision, agent, ran=None, write=False):
    """Whether autopilot carries on after the `/nexkit go` that a run of `decision` ran and
    that stopped as blocked, with the agent's result `agent`, as the engine decides what
    follows it on the item's stored state, which waits for the implement run, so that `report`
    mentions nobody. A wait for a person, the closing answer included, makes `report` mention
    them. With `write`, which the `report` of the item's group passes, the answer is stored
    (`stage_stopped`), unless `report` stored it before, and the sweep's `after_go` then does not
    send the result again. Raises `Refused`."""
    stopped = {"action": "implement", "issue": issue["number"]}
    return _carries_on(stage_stopped(gh, cfg, stopped, agent, ran, write))


# -- a fix round that stopped, and a round that ran out of time --------------------------


def fix_output(run):
    """The result of the fix round that stopped as blocked, whose marker is `run`, for what the
    engine decides from: its questions, its conflicts among them, and the protected paths its
    change needs."""
    return {
        "status": "blocked",
        "summary": "",
        "blocker": "",
        "questions": asked_of(run),
        "checks_run": [],
        "protected": protected_of(run),
        "cause": "",
        "cause_outside": False,
        "open_conflicts": [],
    }


def _stop_event(number, name, version, output, timed_out, ran=None):
    """The result of a stopped round of work item `number`, named `name`: a time-out, or the
    blocked `output` of the agent, on the change `version` that its fix round ran on (None for a
    `/nexkit go`)."""
    result = {**spent(ran), "timedOut": timed_out, "output": None if timed_out else output}
    return _event(
        "actionFinished",
        number,
        None,
        name,
        changeVersion=version,
        result=result,
    )


def stopped(gh, cfg, issue, run, record, start, comments, pull=None, pull_comments=(), write=False):
    """The step after a round that stopped, whose marker is `run`, as the engine decides it on
    the item's stored state alone: with `pull`, a fix round of that pull request that stopped as
    blocked with questions or protected paths (`autopilot.engine_round`); or a fix round or a
    `/nexkit go` that ran out of time, after which autopilot asks once for a split, unless the
    stored `asked` and `depth` say a person decides. It sends only what that state does not hold
    yet: the round's result, while the state still waits for that stage's agent run and does not
    have the result's event among its recent events (`report` stores it otherwise). Then, when
    the state waits to start a round that autopilot's answers or its split restart,
    autopilot's `requested` start; otherwise the step carries out what the
    state holds (`_held`). `comments` and `pull_comments` are not read any more, and `record`
    only for the words of a time-out's wait. `start` is what a command that the step starts
    begins from. With `write`, which only the run of the item's group passes, the engine's
    answer is stored (`decide`). Raises `Refused`, with no configuration or no state to decide
    on."""
    number = issue["number"]
    timed_out = bool(run.get("timed_out"))
    doc = stored(gh, cfg, number)[1] if cfg is not None else None
    if doc is None:
        raise Unfit("The item has no state to decide on.")
    stage = "fix" if pull else "implement"
    name = _run_event_id(run.get("url"))
    waiting = any(a["kind"] == "runAgent" and a.get("stage") == stage for a in doc["pending"])
    if waiting and name not in doc["recentEvents"]:
        version = (doc["change"] or {}).get("version") if pull else None
        event = _stop_event(number, name, version, fix_output(run), timed_out)
        action = ("runAgent", stage)
    else:
        event, action = _restart(doc, number), None
    if event is None:
        actions = _held(doc)
    else:
        state, actions = decide(gh, cfg, number, event, pull=pull, action=action, write=write)
        if action is None:
            # A request shows no answers, though the state says that autopilot's answers started it.
            actions = _with_answers(actions, state)
    kinds = {action["kind"]: action for action in actions}

    def step(kind, reason, **fields):
        # What the engine's answer asks for, which the stored state holds when it was stored
        # before (`_held`), as `_RoundView.step` carries out an answer.
        return autopilot._step(issue, kind, reason, **fields)

    found = [
        {"question": item["question"], "answer": item["recommended"]}
        for item in questions(run.get("questions"))
    ]
    if timed_out and (kinds.get("runAgent") or {}).get("stage") == "plan":
        fields = {**start, "note": autopilot.SPLIT_NOTE, "remember": {"split_asked": True}}
        reason = "the agent ran out of time, so autopilot asks for a split"
        return step("start", reason, command="plan", **fields)
    if not timed_out and (kinds.get("runAgent") or {}).get("stage") == "fix":
        fields = {**start, "target": pull, "note": autopilot.answer_note(found)}
        reason = "autopilot answers the questions of the blocked round"
        return step("start", reason, command="fix", answers=found, **fields)
    reason = (kinds.get("needPerson") or {}).get("reason")
    if pull:
        failed = autopilot.person(
            f"read the last round's comment on #{pull} for why, then comment `/nexkit plan "
            "<changes>` on the issue to plan it anew",
            f"the last round of #{pull} failed",
        )
    else:
        failed = autopilot.failed_reason("go")
    if timed_out and reason == "failed":
        refused = (
            None
            if record.get("split_asked")
            else autopilot.split_refused(gh, issue, cfg["autopilot"]["max_depth"])
        )
        text = refused or run.get("attention") or failed
    elif not timed_out and reason in ROUND_WAITS:
        text = ROUND_WAITS[reason](run) or run.get("attention") or failed
    else:
        raise Unfit(f"The engine answers {sorted(kinds)} after a stopped round.")
    return autopilot._step(issue, "waits", text)


# What a sweep says of a fix round's questions that wait for a person, by the engine's reason,
# in the GitHub host's own words; "" for the round's own attention.
ROUND_WAITS = {
    "handMadeChange": lambda run: autopilot.protected_reason(protected_of(run)),
    "askedAgain": lambda run: autopilot.REPEATED,
    "closeRecommended": lambda run: autopilot.CLOSE_UNFOUNDED,
    "replanRecommended": lambda run: autopilot.REPLAN_IN_PULL,
    "question": lambda run: "",
    "blocked": lambda run: "",
}


def stop_carried_on(gh, cfg, issue, decision, agent, ran=None, write=False):
    """Whether autopilot carries on after a fix round of `decision` that stopped as blocked,
    or an implement or fix round that ran out of time, with the agent's result `agent`, as
    the engine decides what follows it on the item's stored state, which waits for that round's
    agent run, so that `report` mentions nobody. The round's depth and a split that an issue
    above it asked for are the stored `depth` and `asked`. A wait for a person, the closing
    answer included, makes `report` mention them. With `write`, which the `report` of the item's
    group passes, the answer is stored (`decide`), and the sweep's `stopped` then does not send
    the result again. A `report` that runs again in the same run, once the stored state holds this
    run's result (`_ran_here`), sends nothing and decides from the actions the state holds
    (`_held`). Raises `Refused`."""
    from .report import _autopilot_fields

    doc = stored(gh, cfg, issue["number"])[1] if cfg is not None else None
    if _ran_here(doc) is not None:
        return _carries_on(_held(doc))
    timed_out = bool(agent.get("timed_out"))
    pr = decision.get("pr") if decision["action"] == "fix" else None
    found = _autopilot_fields(agent)
    run = {**found, "protected_paths": protected_of(agent.get("output"))}
    output = fix_output(run) if pr else round_output(run)
    version = str(decision.get("head") or pr) if pr else None
    event = _stop_event(issue["number"], _run_event_id(), version, output, timed_out, ran)
    _, actions = decide(
        gh,
        cfg,
        issue["number"],
        event,
        pull=pr,
        action=("runAgent", "fix" if pr else "implement"),
        write=write,
    )
    return _carries_on(actions)


# -- a person's command ----------------------------------------------------------------

# What a path that needs the engine raises when the configuration did not load: `route._decide`
# answers with the configuration error before it gets here, so no decision is made without the
# policies of the configuration.
NO_CONFIG = "NexKit's configuration did not load, so the engine is not asked."


def closing_command(gh, cfg, number, note, comments, source_id, *, branch, by=None, taken=None):
    """What the `maintain` job needs to close issue `number` as not planned, with no agent run, as
    {"answer": the option that was picked, "asked": the link of the questions}, for a writer's
    `/nexkit plan` or `/nexkit go` whose note picks the option that only closes the issue, among
    the questions that its stored state waits for, when the engine drops the issue for that
    answer (`route._decide` builds the `close_answer` task from it); otherwise None, and the
    command goes to its round as it is. `source_id` is the id
    of the command's comment, which names the event as `take` does, `by` the writer, `branch` the
    issue's NexKit branch, and `comments` the issue's comments, which hold the questions' link.

    The engine's answer is stored by `take`, which sends the command as an `answered` event
    (`_command_answer`): when it is among `taken`, [(event, actions, why)] as `take` gives them, the
    `close` it stored is carried out, and the engine is not asked again, which it would take for a
    duplicate. Otherwise the engine is asked on the item's stored state, or on the created state in
    memory when none is stored, and nothing is stored: a command that an earlier run took is not
    answered here, and an open pull request keeps the item for a person, since the engine closes
    only an item with no change. With no `cfg` it raises `Refused` and asks the engine nothing. It
    only sees an open issue: `route._decide` refuses a command on a closed one first."""
    if cfg is None:
        raise Unread(NO_CONFIG)
    name = event_id("comment", source_id)
    mine = [actions for event, actions, _ in taken or [] if event["id"] == name]
    if mine:
        actions = mine[0]
    else:
        pulls = gh.open_pulls(branch)
        pull = pulls[0]["number"] if pulls else None
        _, doc = stored_or_unread(gh, cfg, number)
        if doc is None or name in doc["recentEvents"]:
            return None
        event = _closing_pick(doc, note, _person(by, "writer"), number, None, name)
        if event is None:
            return None
        try:
            _, actions = decide(gh, cfg, number, event, pull=pull, write=False)
        except Refused:
            return None
    if not any(action["kind"] == "close" for action in actions):
        return None
    asked = asked_last(comments)
    picked = _picked(note, {"questions": asked[1]}) if asked else None
    return {"answer": picked[2] if picked else note, "asked": asked[0] if asked else ""}


# What the engine's answer to a person's command names, by the stage it runs.
STARTS = {"plan": "plan", "implement": "implement", "fix": "fix"}


def starts(actions):
    """The stage that the engine's `actions` start, as `STARTS` names it (`review` for
    `runChecks`), or None when they start none."""
    for action in actions:
        if action["kind"] == "runChecks":
            return "review"
        if action["kind"] == "runAgent" and action["stage"] in STARTS:
            return STARTS[action["stage"]]
    return None


def _started_action(actions):
    """The first of `actions` that starts a stage (`starts`), a `runAgent` or a `runChecks`, or
    None when none does."""
    for action in actions:
        if starts([action]):
            return action
    return None


# The stage of the pending action that NexKit's own dispatch of a command carries out.
DISPATCHED = {"plan": "plan", "go": "implement", "fix": "fix", "review": "review"}


def _carried(doc, what):
    """The first action of `doc`'s outbox that NexKit's own dispatch of the command `what`
    carries out, or None: one that `starts` as the stage the command runs. A review that lost its
    agent run, which `lost_again` counted, is a `runAgent` of the review stage: `/nexkit review`
    carries it out.
    `command` stores `actionStarted` for the action first and carries it out only while the
    stored state still holds it."""
    for action in (doc or {}).get("pending") or []:
        reviews = action["kind"] == "runAgent" and action.get("stage") == "review"
        if (starts([action]) or ("review" if reviews else None)) == DISPATCHED[what]:
            return action
    return None


def _dispatch_id(doc):
    """The id of a dispatch that no comment or review gave: `dispatch-<run id>`, so that two
    runs never send the same request. Outside GitHub Actions there is no run id, and the id
    is `dispatch-local-<revision + 1>` of the stored `doc`."""
    run = os.environ.get("GITHUB_RUN_ID", "")
    if run.isdigit() and int(run) > 0:
        return event_id("dispatch", int(run))
    return f"dispatch-local-{int((doc or {}).get('revision', 0)) + 1}"


def command(
    cfg,
    item,
    what,
    *,
    gh=None,
    taken=None,
    by=None,
    note="",
    change=None,
    plan=None,
    empty=False,
    review_id=None,
    source_id=None,
    dispatched=False,
    carried=None,
    why=None,
    observe_conflict=False,
    updated=False,
    automatic=False,
    moved=False,
):
    """What the engine answers to a person's command `what` (`plan`, `go`, `fix` or `review`)
    on work item `item` (`route._decide`): `plan`, `implement`, `fix` or `review` for the stage
    it runs (`runChecks` is a `review`), `noChange` when the item ends because its base branch
    already holds the change, `refused` when it runs nothing, or `answered` when an earlier run
    already took the command, so that this one starts nothing and replies nothing. It raises
    `Refused` when the engine refuses the document or the event, and when there is no `gh` or no
    `cfg`, since the engine needs the configuration's policies and `route._decide` gives the
    configuration error before it asks.

    The command is carried out from the item's stored state. When `take` answered it in this
    run (`taken`, [(event, actions, why)] as `take` gives them), the actions it stored are carried
    out and the engine is not asked again, which it would take for a duplicate. Otherwise the
    stored state says whether an earlier run took it (`answered`), and another command taken in
    this run that already started a stage refuses it.

    `why`, a list the caller passes like `carried`, gets one entry each time the answer is
    `refused`, and none for any other answer: the engine's `{reason, waitFor?}` for the request
    that it refused, kept by `take` for a command it answered, or the host's own `notStarted`
    with the run to wait for, for a command refused because another command taken in this run
    started a stage, or `wrongState` when a later edit replaced a go's implement run and started
    none. The entry is None when the engine gives no reason, such as after a branch update.

    After those, NexKit's own `dispatched` command (its `auto` input names a kind) carries out the
    action that the stored state already has pending for it (`_carried`). The run first stores
    `actionStarted` for it (`dispatch-<run id>-started`), so that no comment cancels it from then
    on, and carries it out only while the stored state still holds it; when a comment taken before
    replaced it, such as the plan that replaces an automatic go, the dispatch falls through to a
    new request, which the engine refuses, and no agent runs. That request, and a conflict round,
    are decided on the state that the start's write read and stored. The engine is asked nothing
    else.
    The action is added to `carried`, a list the caller passes, so that
    `diagnosis` reads its checks; the fix run that the engine starts for NexKit's own first
    automatic fix round (below) is added to it too. With nothing pending, a conflict round
    (`observe_conflict`, which `route` sets for the first dispatch of one that no earlier round on
    that base commit stops: `route` drops such a repeat before the engine is asked, so it never
    reaches here and the stored state stays) is counted here, by its own run in the item's group:
    the run sends the observation that the head conflicts through `base_moved` with `write`, named
    `dispatch-<run id>`, with the configuration's policies and `conflicts.auto_resolve` on, as the
    push run previewed it, and stores the answer, the round marked under way and the fix round
    pending, which the engine counts when its agent's result is stored. The round starts only
    when the engine answers one (`fix`), and `refused` otherwise;
    `route` then ends the run with no reply (`conflict_refusal` gives the reason for the log).
    The review that follows a branch update (`updated`, which `route` sets for a `review`
    dispatch whose `auto` input names `carry` and neither `resumed` nor `retry`) stores that
    update first (`_branch_updated`), before it looks for a pending action, and starts when the
    engine answers its checks. The review that follows a push to the pull request's branch
    (`moved`, which `route` sets for a `review` dispatch whose `auto` input names `pushed` and
    neither `resumed` nor `retry`) stores the observation of the new head first, named
    `dispatch-<run id>-moved` (`_moved_head`), since the stored state still holds the pending checks
    of the old head, which the dispatch would otherwise carry out. With nothing pending, an
    automatic fix round (`automatic`, which
    `route` sets when the `auto` input names `true` and none of `conflicts`, `retry` or
    `resumed`) is a new request named `dispatch-<run id>` (`_dispatch_id`) that says it is
    automatic, with `by` null: the engine marks it `toCount`, counts it when it ends and diagnoses
    the repeated checks, as it does its own due round, and the run it starts is added to `carried`.
    A person's own dispatch, and any other command with nothing pending, is a new request of
    that name from the person, decided on the stored state (`decide_all`, which stores the
    answer in the item's group). A `review` request is sent after an observation of the pull
    request's head (`_moved_head`) when the stored change has another version, in the same
    write: the engine then checks the head that the run checks, and answers `review` on that
    observation, where it refuses the request as already checking. A `review` that an earlier
    run answered with such an observation is `answered` too. No closed issue or pull request
    reaches it: `route._decide` refuses a command on one before, in the GitHub
    host's own words, so that no command changes the stored state of a closed item.

    The item's state decides all of it: nothing is built from markers in comments. `change`,
    `{"id", "version"}` of the open pull request, names it where the item has no state comment yet
    (the created state in memory); `plan` is the issue's latest plan comment, which only names the
    plan that a `/nexkit go` was sent for. `empty` says that the change's base branch already holds
    it. `by` is the person, `note` their text, and `review_id` the id of a *Request changes* review,
    which is sent as `changesRequested` as `take` sends it. `source_id` is the id of the comment or
    review that gave the command, which names the event as `take` does."""
    if gh is None or cfg is None:
        raise Unread(NO_CONFIG)
    observed = None
    if empty and change:
        seen = {"version": change["version"], "merged": False, "empty": True}
        name = f"seen-{change['id']}-{change['version']}"
        fields = {"changeId": change["id"], "conflicts": False, **seen}
        observed = _event("changeObserved", item, None, name, **fields)
    kind = "review" if review_id is not None else "comment"
    sourced = True
    try:
        name = event_id(kind, review_id if review_id is not None else source_id)
    except ValueError:
        # NexKit's own dispatch, or a person's from the Actions tab, has no source: each run
        # is a request of its own, named by the run.
        name, sourced = _dispatch_id(None), False
    person = _person(by, "writer")
    if review_id is not None:
        found = {"by": person, "note": {"name": "review", "ref": str(review_id)}}
        request = _event("changesRequested", item, None, name, **found)
    else:
        found = {
            "what": what,
            "by": person,
            "note": note,
            "plan": (
                go_plan(stored_or_unread(gh, cfg, item)[1], plan) if plan and what == "go" else None
            ),
        }
        request = _event("requested", item, None, name, **found)
    pull = int(change["id"]) if change else None

    def refused(reason):
        """`refused`, after the `reason` that `why` gets."""
        if why is not None:
            why.append(reason)
        return "refused"

    mine = [(actions, reason) for event, actions, reason in taken or [] if event["id"] == name]
    if mine:
        if observed and _on_base(gh, cfg, item, observed, pull):
            return "noChange"
        cancel = _cancelled_later(taken, name)
        if cancel:
            # A writer's edit taken after the command replaced its implement round with a plan.
            return refused(cancel)
        _began_round(gh, cfg, item, pull, name, mine[0][0])
        return starts(mine[0][0]) or refused(mine[0][1])
    _, seen_doc = stored_or_unread(gh, cfg, item)
    if sourced and seen_doc is not None and {name, f"{name}-moved"} & set(seen_doc["recentEvents"]):
        # The `-moved` observation of a head (`_moved_head`) that started the checks is stored
        # while the request that it came with, refused as already checking, is not.
        return "answered"
    for event, actions, _ in taken or []:
        if event["kind"] in ("requested", "changesRequested") and starts(actions):
            return refused({"reason": "notStarted", "waitFor": _started_action(actions)})
    if not sourced and updated and what == "review" and change:
        comment, found = stored_or_unread(gh, cfg, item)
        if comment is not None:
            # Before the base branch is asked and before `_carried`: the engine holds what it
            # observes of the head while the update is pending, and the checks of the round that
            # the update stopped may still be pending, so carrying them out would leave the update
            # uncounted. A change that the update left empty ends the item there.
            answer = _branch_updated(gh, cfg, item, change, found, empty=bool(observed), why=why)
            if answer is not None:
                return answer
    if observed and _on_base(gh, cfg, item, observed, pull):
        return "noChange"
    first_round = False
    if not sourced:
        comment, found = stored_or_unread(gh, cfg, item)
        same = str(((found or {}).get("change") or {}).get("id")) == str(pull)
        if moved and what == "review" and change and found and same:
            # The head moved after the pending checks were stored for the old one: the engine
            # takes the new head first, which cancels those checks and asks for the new head's.
            # A repeat of this run finds the observation stored.
            seen = _moved_head(
                item, found, {**request, "id": _dispatch_id(found)}, lambda _: change["version"]
            )
            if seen and seen["id"] not in found["recentEvents"]:
                found, _ = decide(gh, cfg, item, seen, pull=pull, write=True)
                seen_doc = found
        action = _carried(found, what) if dispatched else None
        if action:
            # The run has begun: a person's comment from now on leaves the action as it is. The
            # engine answers a repeat of this run (a re-run attempt) as unchanged.
            began = _event(
                "actionStarted", item, None, f"{_dispatch_id(found)}-started", action=action["id"]
            )
            held, _ = decide(gh, cfg, item, began, pull=pull, write=True)
            if any(one["id"] == action["id"] for one in held["pending"]):
                if carried is not None:
                    carried.append(action)
                return starts([action]) or DISPATCHED[what]
            # A comment replaced the action, so the rest decides on the state that this write
            # read and stored, not the older one.
            found = held
        if observe_conflict and what == "fix" and change:
            return _conflict_round(gh, cfg, item, change, found, why)
        request = {**request, "id": _dispatch_id(found)}
        if automatic and what == "fix":
            # NexKit's own automatic fix round: the engine marks it as its own, and counts it
            # when it ends.
            request = {**request, "by": None, "automatic": True}
            first_round = True
    # A person's command on an issue that autopilot does not take starts a round that nobody
    # carries on but a person, so the engine decides it with the policies without autopilot.
    own = by is not None and not automatic
    found_policies = policies(cfg, taken=item_taken(gh, cfg, item)) if own else None
    row = [request]
    if what == "review" and review_id is None and not observed and not updated and seen_doc:
        # A head that moved since the stored state saw it is observed first, so that the checks
        # that the engine starts are on the head that this run checks.
        same = str((seen_doc.get("change") or {}).get("id")) == str(pull)
        moved = _moved_head(item, seen_doc, request, lambda _: change["version"]) if same else None
        row = [moved, request] if moved else row
    found_reasons = []
    _, answers = decide_all(
        gh,
        cfg,
        item,
        row,
        pull=pull,
        found_policies=found_policies,
        write=True,
        reasons=found_reasons,
    )
    actions = [action for _, found in answers for action in found]
    if carried is not None and first_round:
        # The fix run that the engine started names the checks that the round diagnoses.
        fix = [a for a in actions if a["kind"] == "runAgent" and a.get("stage") == "fix"]
        carried.extend(fix[:1])
    # The last answer is the request's, after any observation of the head.
    return starts(actions) or refused(found_reasons[-1] if found_reasons else None)


def _began_round(gh, cfg, item, pull, name, actions):
    """Store `actionStarted` for the plan, implement or fix run that the actions of the person's
    request `name` issued, as the run that carries it out begins. A dispatch reports its own start
    (`command`), but a person's comment or review gives the run no dispatch, so without this the
    engine would take the run as not begun until it ends, a writer's change made while it runs
    would count as one that the round's note shows (`Events.requirements_changed`), and a plan
    that stopped would look unstarted, which the sweep lets go only after 30 minutes
    (`command_refusal`). It changes nothing when a later event already replaced or ended the
    run."""
    for action in actions:
        if action["kind"] == "runAgent" and action["stage"] in ("plan", "implement", "fix"):
            began = _event("actionStarted", item, None, f"{name}-started", action=action["id"])
            decide(gh, cfg, item, began, pull=pull, write=True)
            return


def _cancelled_later(taken, name):
    """None when no later event of `taken`, the (event, actions, why) triples that `take` stored in
    this run, cancels the implement run that the actions of the event `name` started. Otherwise
    the host's own reason for refusing the go: `notStarted`, with the run that the cancelling event
    started as `waitFor`, or `wrongState` when that event started none."""
    ids, cancelled = set(), None
    seen = False
    for event, actions, _ in taken or []:
        if event["id"] == name:
            seen = True
            ids = {
                a["id"] for a in actions if a["kind"] == "runAgent" and a["stage"] == "implement"
            }
        elif seen and cancelled is None:
            if ids & {a["action"] for a in actions if a["kind"] == "cancel"}:
                cancelled = actions
    if cancelled is None:
        return None
    run = _started_action(cancelled)
    if run is None:
        return {"reason": "wrongState"}
    return {"reason": "notStarted", "waitFor": run}


def _latest_round(gh, pull):
    """The record of the latest round comment of the pull request `pull`, or `{}`."""
    rounds = [run for _, run in run_comments(gh.comments(pull)) if "round" in run]
    return rounds[-1] if rounds else {}


def _asked(cfg):
    """The configuration as the push run asked the engine about a base move: a conflict round
    or an update of the branch is automatic, whatever the configuration says."""
    return {**cfg, "conflicts": {**cfg["conflicts"], "auto_resolve": True}}


def _conflict_round(gh, cfg, item, change, found, why=None):
    """`fix` when the engine answers a conflict round on the observation that `change`, the
    pull request's `{"id", "version"}`, conflicts with its base branch, which it stores as a
    conflict round under way (`rounds.conflictRound`), else `refused` (`command`). `found` is the
    stored state. When the
    push run stopped the pull request's checks (`maintain.stop_superseded`), the stored state is
    still `checking`, and the engine cancels the checks and gives back the count of an automatic
    fix round under way, which is never counted (`rounds.toCount`). When it is `refused`, `why`, a
    list, gets the engine's reason for it, or None."""
    pull = int(change["id"])
    answer = base_moved(
        gh,
        cfg,
        item,
        pull,
        change["version"],
        True,
        False,
        write=True,
        name=_dispatch_id(found),
        found_policies=policies(_asked(cfg)),
        why=why,
    )
    return "fix" if answer == "round" else "refused"


def _branch_updated(gh, cfg, item, change, found, empty=False, why=None):
    """`review` when the engine answers the checks of the new head `change` (`{"id", "version"}`)
    after a branch update, which it stores as one more update used (`command`), `noChange` when
    the head, which `empty` says holds no change against the base branch, ends the item, `refused`
    when it answers none, and None when this run is not the one to store it. `found` is the stored
    state.

    A merge's update (`report._update_branch`) is stored as a pending `updateChange` already
    (`accept_answer`): only its result is sent. After the push run's update
    (`maintain.stop_superseded`) nothing is pending, so the run first tells the engine that the
    head the stopped round checked (the latest round comment's, which records the update) is behind
    its base, as the push run previewed it, and the engine answers the update. The stopped
    round's count is given back with that observation (`base_moved`). Where the engine answers no
    update, the new head is sent as an observation and the checks run only as the engine asks for
    them. None, so that the dispatch carries out what is pending, for a run that sent these events
    already, and when the latest round does not record an update from another head. When it is
    `refused`, `why`, a list, gets the engine's reason for the last answer, which it leaves out
    for these events, so the entry is None."""
    name = _dispatch_id(found)
    if {name, f"{name}-updated"} & set(found["recentEvents"]):
        return None
    pull, version = int(change["id"]), change["version"]
    pending = next((a for a in found["pending"] if a["kind"] == "updateChange"), None)
    if pending:
        old = pending["changeVersion"]
    elif any(
        a["kind"] == "runChecks" and a.get("changeVersion") == version for a in found["pending"]
    ):
        # A review that was lost stored the update (`lost_again`): the checks are pending.
        return None
    else:
        row = _latest_round(gh, pull)
        if not row.get("updated_branch") or not row.get("head") or row["head"] == version:
            return None
        old = row["head"]
        answer = base_moved(
            gh,
            cfg,
            item,
            pull,
            old,
            False,
            True,
            write=True,
            name=name,
            found_policies=policies(_asked(cfg)),
        )
        if answer != "update":
            seen = {**head_observed(item, pull, version), "id": f"{name}-head", "empty": empty}
            reasons = []
            state, actions = decide(gh, cfg, item, seen, pull=pull, write=True, reasons=reasons)
            return _updated_refused(_updated_end(state, actions), why, reasons)
    observed = {
        "changeId": change["id"],
        "version": version,
        "conflicts": False,
        "merged": False,
        "empty": empty,
    }
    result = {"change": {"id": change["id"], "version": version}, "refused": None}
    result["observed"] = observed
    # `decide`'s `action=` names the pending update.
    event = _event(
        "actionFinished",
        item,
        None,
        f"{name}-updated",
        changeVersion=old,
        result=result,
    )
    options = {"pull": pull, "action": ("updateChange",), "write": True}
    reasons = []
    state, actions = decide(gh, cfg, item, event, reasons=reasons, **options)
    return _updated_refused(_updated_end(state, actions), why, reasons)


def _updated_end(state, actions):
    """What `command` does after the engine's answer to a branch update: `noChange` when it ends
    the item, otherwise the stage that it starts, or `refused`."""
    return "noChange" if state["state"] == "noChange" else starts(actions) or "refused"


def _updated_refused(answer, why, reasons):
    """`answer`, the end of a branch update (`_updated_end`); when it is `refused`, `why`, a list
    or None, gets the reason of the last of `reasons`, the engine's answers, or None."""
    if answer == "refused" and why is not None:
        why.append(reasons[-1] if reasons else None)
    return answer


def _on_base(gh, cfg, item, observed, pull):
    """Whether the engine ends the item as `noChange` on the observation `observed` that its
    base branch already holds the change (`command`)."""
    state, _ = decide(gh, cfg, item, observed, pull=pull, write=True)
    return state["state"] == "noChange"


# -- what follows a round's checks and review ------------------------------------------

# What `report` does after a round of a NexKit pull request, by what the engine answers: the
# round is ready for a person, or merges, or a hold keeps its merge back; an automatic fix
# round starts, a fix round that carries a writer's change of requirements starts (`carry_on`),
# the item waits for the base branch's failure to end, or a hold keeps it back; or a person
# decides what still fails. A round that passes while a writer's change of requirements stands
# and no fix round carries it ends as `ready` too: the engine's `needPerson` has the cause
# `requirementsUncarried`, which `round_ended` hands out as `seen["cause"]`, and says that only a
# fix request or a review that requests changes carries the change on.
ROUND_ENDS = (
    "ready",
    "merge",
    "held_merge",
    "auto_fix",
    "carry_on",
    "ci_waiting",
    "held_fix",
    "needs_human",
    "recheck_failed",
)


def round_published(gh, cfg, decision, pr, head, agent, ran, conflicts):
    """Store the end of the implement or fix round of `decision`, whose commit `head` is on the
    pull request `pr`, in the item's state, so that the round's checks are decided on it: the
    agent's result (`agent`, the stage's checked result; `ran`, what its session spent), and
    when the commit does not `conflict` with its base branch, the publish result, in one write.
    A conflicting commit gets only the agent's result, since `conflicting` sends its publish
    result. The publish job calls it first, right after it pushes the commit. The report's call
    then finds the round stored and sends nothing: the stored state waits for the round's
    checks on `head`, with one `runChecks` that the engine gave an id. Each result is sent only
    while the stored state has that action pending. True when the stored state then has `runChecks`
    pending on `head`: the checks and the review decide on it alone (`round_ended`), and a
    conflicting commit decides on the stored state too (`conflicting`). False when nothing was
    sent, or the engine did not answer so, which warns; the round's end then finds a stored state
    that waits for no checks and leaves the round to a person. Raises `Refused`."""
    if cfg is None or decision.get("action") not in ("implement", "fix"):
        return False
    if not isinstance(agent, dict) or not isinstance(agent.get("output"), dict):
        return False
    number = decision["issue"]
    stage = "fix" if decision["action"] == "fix" else "implement"
    comment, doc = stored(gh, cfg, number)
    if comment is None:
        return False
    running = [
        action
        for action in doc.get("pending") or []
        if action["kind"] == "runAgent" and action.get("stage") == stage
    ]
    if not running:
        # The publish job stored the round already: one `runChecks` on `head`.
        checks = [a for a in doc.get("pending") or [] if a["kind"] == "runChecks"]
        return not conflicts and len(checks) == 1 and checks[0].get("changeVersion") == head
    run = _run_event_id()
    result = {**spent(ran), "changeVersion": head, "output": engine_output(agent["output"])}
    events = [
        _event(
            "actionFinished",
            number,
            None,
            run,
            changeVersion=running[0].get("changeVersion"),
            result=result,
        )
    ]
    if not conflicts:
        seen = {"changeId": str(pr), "version": head, "conflicts": False}
        seen.update(merged=False, empty=False)
        published = {"change": {"id": str(pr), "version": head}, "refused": None, "observed": seen}
        # The id names the round's run too: a fix round that changes nothing publishes the head
        # that an earlier round did, and the engine takes a repeated id for a duplicate.
        name = f"publish-{pr}-{head}-{run}"
        events.append(
            _event("actionFinished", number, None, name, changeVersion=None, result=published)
        )
    names = [("runAgent", stage), ("publish", stage)][: len(events)]
    state, _ = decide_all(gh, cfg, number, events, pull=pr, action=names, write=True)
    if conflicts:
        return False
    checks = [a for a in state["pending"] if a["kind"] == "runChecks"]
    if len(checks) == 1 and checks[0].get("changeVersion") == head:
        return True
    print(f"::warning::The state of #{number} does not wait for the checks of {head[:7]}.")
    return False


def after_round(
    gh,
    cfg,
    decision,
    pr,
    head,
    checks,
    review,
    recheck,
    wait,
    label,
    seen=None,
    ran=None,
    write=False,
):
    """What follows a round of the NexKit pull request `pr` whose checks and review ended on
    `head`, as the engine decides it on the stored state: one of `ROUND_ENDS`. `checks` are the
    checks' results (None: they did not run), `review` the review NexKit acts on
    (`report.apply_criteria`), `recheck` whether the round is a fix round that changed nothing
    and checked the same head again, `wait` what a fix round would wait for while the base
    branch has the same failure (`autopilot.ci_wait`), and `label` the label that holds the
    issue. `seen`, a dict, gets the checks that failed the same way before and after a fix round
    as `repeated`, and the number of the automatic fix round under way, or the rounds used when
    none is, as `counted` (`round_shown`), with the
    `cause` of the engine's `needPerson`, and whether NexKit's merge went through already, as
    `merged` (`round_ended`).
    With `write`, which only `report` passes, the answers are stored (`round_ended`). Raises
    `Refused`."""
    end, repeated = round_ended(
        gh,
        cfg,
        decision,
        pr,
        head,
        checks,
        ("done", review),
        recheck,
        wait,
        label,
        ran,
        seen=seen,
        write=write,
    )
    if seen is not None:
        seen["repeated"] = repeated
    return end


# What `report` does after a round's review that is not a verdict on a NexKit pull request,
# by what the engine answers: a person's own pull request reviewed, a review paused at a
# usage limit or failed.
REVIEW_ENDS = ("person_reviewed", "paused", "review_failed")


@contextlib.contextmanager
def _failing_on_github():
    """Turns an `Unread` that a GitHub error caused back into that `GitHubError`: `report` must
    fail on it, so that `nexkit report` records a rate limit and `report-wait` runs it again,
    and the sweep handles a server error as a lost run. Any other `Unread` goes on."""
    try:
        yield
    except Unread as unread:
        if isinstance(unread.__cause__, GitHubError):
            raise unread.__cause__ from None
        raise


@_failing_on_github()
def round_ended(
    gh,
    cfg,
    decision,
    pr,
    head,
    checks,
    review,
    recheck=False,
    wait=None,
    label=None,
    ran=None,
    now=None,
    seen=None,
    write=False,
):
    """What follows the checks and the review of the round of `decision` on the pull request
    `pr`, which ended on `head`, as the engine decides it: (end, repeated). `review` is
    (`done`, the review NexKit acts on), (`paused`, the time the host runs it again after
    its usage limit resets, or None when it does not), (`failed`, why), or (`transient`, the
    error) for a review that stopped on a transient error at `now`, which the engine runs
    again, makes wait or leaves to a person as `stage_transient` does. The end is one of
    `ROUND_ENDS` after a verdict on a NexKit pull request, `stage_transient`'s answer after a
    transient stop, else one of `REVIEW_ENDS`; `repeated` names the checks that failed the same
    way before and after a fix round, for the next automatic fix round to diagnose. `recheck`
    only names the end `recheck_failed`: the engine reads that the round changed nothing from
    the stored `rounds`, which `round_published` wrote.

    It decides on the stored state alone, and the stored state says which result goes next. With
    `runChecks` pending, as for a round whose report has just ended, `label`, the label that
    holds the pull request, goes first as a `held` event while the stored state is not held,
    then the checks' result, then the review's: a review that runs again after a usage limit or a
    transient stop is in this case too, since the engine asks for its checks again first, and the
    round is decided on the new run's checks. With the review's `runAgent` pending, as after a lost
    run of it, which the engine took the checks of already, only the review's result goes. A stored
    state with neither raises `Refused`, and nothing is stored, unless it holds this run's review
    event for the round, as after a `report` that GitHub's rate limit stopped and `report-wait`
    ran again: then nothing is sent, and the answer that the state and its pending actions hold
    is carried out. When that state holds this pull request's `accept` result, `seen["merged"]` says
    so, and an `accepted` state ends the round as `merge`: NexKit's merge went through before the
    stop. A merge by a person stores no such result. A round with no state to decide on raises
    `Refused` too. The two results are
    events that GitHub shows apart, and each is stored as its own revision (`decide`) by the
    `report` of the item's group, which passes `write`, since the ids that the engine gives hold
    the revision they were decided on. Without `write`, or with no state comment, nothing is
    stored, and both results are decided in one row on what is stored. The ids of both events hold
    the run and the id of the action that each answers, so that a second round on the same head,
    or a second end of the same round in one run, is not taken for a repeat. The automatic fix
    rounds used, the runs again of a transient review and the checks of the round before are the
    stored `rounds` and `again`: the round's command and the pull request's state comment count
    for nothing here. `seen`, a dict, gets the number of the automatic fix round under way, or the
    rounds used when none is, as `counted` (`round_shown`), which the round's comment shows, and
    the `cause` of the engine's `needPerson`, or None: `requirementsUncarried` says that a change
    of requirements waits and only a fix request or a review that requests changes carries it on,
    which no approval ends. A GitHub error while
    any state is read raises that `GitHubError`, not `Refused`, so that `report` fails on it
    (`_failing_on_github`); only a state that cannot be read or does not fit raises `Refused`."""
    number = decision["issue"]
    found = policies(cfg)
    kind, given = review
    options = {"pull": pr, "found_policies": found, "write": write}
    comment, doc = stored(gh, cfg, number)
    if doc is None:
        raise Unfit("The item has no state to decide on.")
    run = _run_event_id()
    base = f"{pr}-{head}-{run}"
    named = ("runAgent", "review")
    pending = doc.get("pending") or []
    checking = any(action["kind"] == "runChecks" for action in pending)
    review_run = [a for a in pending if a["kind"] == "runAgent" and a.get("stage") == "review"]
    stored_round = not checking and not review_run and _review_stored(doc, base)
    merged = stored_round and _accept_stored(doc, pr)
    if seen is not None:
        seen["merged"] = merged
    if not checking and not review_run and not stored_round:
        why = f"The stored state of #{number} waits for neither the round's checks nor its review."
        raise Unfit(why)
    if kind == "done":
        result = {**spent(ran), "output": _review_output(given)}
    elif kind == "paused":
        message = "The review stopped at its usage limit."
        limit = {"message": message, "reset": _time(given)}
        result = {**spent(ran), "output": None, "limit": limit}
    elif kind == "transient":
        result = {**spent(ran), "output": None, "transient": True, "error": str(given)}
    else:
        result = {**spent(ran), "output": None, "error": str(given or "The review failed.")}
    at = usage.iso(now) if kind == "transient" and now else None

    def reviewed(name):
        fields = {"changeVersion": head, "result": result}
        return _event("actionFinished", number, at, f"round-review-{base}-{name}", **fields)

    if stored_round:
        # This run stored the round's review already, and the engine's answer to it is what the
        # state and its pending actions hold: nothing is sent.
        state, actions = doc, list(pending)
    elif checking:
        results = {"checks": _checks(checks), "baseFailure": str(wait["bug"]) if wait else None}

        def ended(state):
            # The id holds the action that it answers: a second round on the same head, or a
            # second end of the round in this run, is no repeat of the first.
            name = f"checks-{base}-{pending_id(state, 'runChecks')}"
            fields = {"changeVersion": head, "result": results}
            return _event("actionFinished", number, None, name, **fields)

        def row(state):
            # A label added while the agent worked, or the hold that `report` assumes when it
            # cannot read the labels, is not stored yet: `held` goes first, only while the state
            # is not held.
            return _hold_row(number, label, ended(state))(state)

        if write and comment is not None:
            state, answers = decide_all(gh, cfg, number, row, action=("runChecks", None), **options)
            review_run = [a for a in answers[-1][1] if a["kind"] == "runAgent"]
            if not review_run or review_run[0]["stage"] != "review":
                raise Unfit("The engine runs no review after a round's checks.")
            # Its own revision: the ids that the engine gives hold the revision they were decided
            # on, and the review's, the merge's or the next round's would repeat the checks'.
            state, actions = decide(
                gh, cfg, number, reviewed(review_run[0]["id"]), action=named, **options
            )
        else:
            # Nothing is stored, so the answer is a preview and the review result cannot be
            # decided on a stored answer to the checks: both go in a row.
            def both(state):
                # The engine issues the review only in answer to the checks, and the preview
                # stores nothing, so a review that the stored state does not hold yet is named
                # by a fixed id. `names` gives the event the review that the engine issued.
                reviews = [
                    a["id"]
                    for a in (state or {}).get("pending") or []
                    if a["kind"] == "runAgent" and a.get("stage") == "review"
                ]
                return [*row(state), reviewed(reviews[0] if reviews else "preview")]

            def names(rows):
                return [None] * (len(rows) - 2) + [("runChecks", None), named]

            state, answers = decide_all(gh, cfg, number, both, action=names, **options)
            if not any(a["kind"] == "runAgent" for a in answers[-2][1]):
                raise Unfit("The engine runs no review after a round's checks.")
            actions = answers[-1][1]
    else:
        state, actions = decide(
            gh, cfg, number, reviewed(review_run[0]["id"]), action=named, **options
        )
    answer = {"state": state, "actions": actions}
    if seen is not None:
        seen["counted"] = round_shown(state)
        seen["cause"] = next((a.get("cause") for a in actions if a["kind"] == "needPerson"), None)
    if kind == "transient":
        return _transient_answer(state, actions, "review"), _repeated(answer)
    person = bool(decision.get("person"))
    if kind == "done" and not person:
        return _round_end(answer, recheck, merged), _repeated(answer)
    return _review_end(answer, kind, person), _repeated(answer)


def _review_stored(doc, base):
    """Whether the state's recent events hold the review result sent in this run for `base`."""
    prefix = f"round-review-{base}-"
    return any(str(name).startswith(prefix) for name in doc.get("recentEvents") or [])


def _accept_stored(doc, pr):
    """Whether the state's recent events hold the result of NexKit's merge of the pull request
    `pr`, the id that `accept_answer` gives it."""
    prefix = f"accept-{pr}-"
    return any(str(name).startswith(prefix) for name in doc.get("recentEvents") or [])


def _repeated(answer):
    return list(answer["state"]["rounds"].get("repeated") or [])


def _time(at):
    """`at` as the protocol writes a time, or None when it is none."""
    found = autopilot.parse_iso(at) if at else None
    return found.strftime("%Y-%m-%dT%H:%M:%SZ") if found else None


def _review_end(answer, kind, person):
    """`REVIEW_ENDS`' name for the engine's `answer` after a review that is not a verdict on a
    NexKit pull request."""
    state, actions = answer["state"], answer["actions"]
    kinds = {action["kind"]: action for action in actions}
    reason = (kinds.get("needPerson") or {}).get("reason")
    if kind == "done" and person and state["state"] == "ready" and "show" in kinds:
        return "person_reviewed"
    if kind == "paused" and (reason == "failed" or "wait" in kinds):
        return "paused"
    if kind == "failed" and reason == "failed":
        return "review_failed"
    raise Unfit(f"The engine answers {sorted(kinds)} after a review, which the host cannot do.")


def _checks(checks):
    """The checks' results as `runChecks` gives them, each failing one with its signature
    (`checks.failing_signatures`); checks that did not run fail as one."""
    if checks is None:
        return [_check("checks", False)]
    found = []
    for check in checks:
        # Named as `checks.failing_signatures` names it, which the checks before compare by.
        name, passed = str(check.get("name")), bool(check.get("passed"))
        sign = None if passed else failing_signatures([check]).get(name)
        found.append(_check(name, passed, sign or None))
    return found


def _check(name, passed, sign=None):
    return {
        "name": name,
        "passed": passed,
        "skipped": False,
        "signature": sign,
        "knownBaseFailure": False,
    }


def _review_output(review):
    """The review NexKit acts on as the review stage gives it, for what the engine decides
    from: its verdict, each criterion's status, its findings and the checklist items not met
    that a person decides (`report.to_decide`)."""
    from .report import criterion_status, to_decide

    criteria = [
        {
            "criterion": str(item.get("criterion") or ""),
            "status": criterion_status(item),
            "test": "",
            "evidence": "",
        }
        for item in review.get("criteria") or []
    ]
    findings = [
        {
            "severity": "blocking" if item.get("severity") == "blocking" else "suggestion",
            "location": "",
            "body": str(item.get("body") or ""),
        }
        for item in review.get("findings") or []
    ]
    checklist = [
        {"number": number, "answer": "not_met", "evidence": ""}
        for number, _ in enumerate(to_decide(review), 1)
    ]
    return {
        "verdict": review["verdict"],
        "summary": "",
        "criteria": criteria,
        "findings": findings,
        "previous_findings": [],
        "checklist": checklist,
    }


def _stored_questions(state):
    """The questions that the stored state waits for a person to answer: a round's, else the
    plan's."""
    asked = state.get("questions") or {}
    return asked.get("items") or (state.get("plan") or {}).get("questions") or []


def _engine_text(why, attention):
    """`why`, then the engine's own text of the stored attention, quoted whole."""
    found = str((attention or {}).get("text") or "").strip()
    if not found:
        return why
    return textutil.followed(why, f"The engine says: {autopilot.quoted(found)}")


def _approval_words(attention, state, pull, base):
    plan = state.get("plan") or {}
    if plan.get("tooLarge"):
        return report.TOO_LARGE
    if plan.get("noChange"):
        return report.NO_CHANGE_PLAN
    return (
        "read the plan, then comment `/nexkit go` to implement it, or `/nexkit plan <changes>` "
        "to change it",
        "the plan waits for the approval of a person",
    )


def _question_words(attention, state, pull, base):
    if pull:
        do = (
            f"answer the questions with `/nexkit fix <answers>` on pull request #{pull}, or "
            "`/nexkit plan <answers>` on the issue to plan it anew"
        )
        why = "the agent stopped at a decision that is the owner's to make"
    else:
        do = "answer the plan's questions with `/nexkit plan <answers>`"
        why = "the plan asks for decisions that are the owner's to make"
    items = _stored_questions(state)
    if items:
        do = report._listed(do, report._question_lines(items), "the plan comment")
    return do, why


def _split_words(attention, state, pull, base):
    reason = attention["reason"]
    parts = (state.get("plan") or {}).get("parts")
    if reason == "splitDepth":
        return autopilot.DEPTH_DO, autopilot.DEPTH_REASON.format(depth=state.get("depth") or 0)
    if reason == "tooManyParts":
        return autopilot.SPLIT_DO, f"its plan has {parts} parts again, more than autopilot files"
    if reason == "noParts":
        why = "its plan is too large for one session and suggests no parts again"
        return autopilot.SPLIT_DO, why
    return autopilot.SPLIT_DO, "the parts of its plan are titled like the issue again"


def _handmade_words(attention, state, pull, base):
    return autopilot.protected_reason((state.get("plan") or {}).get("protected") or [])


def _untrusted_words(attention, state, pull, base):
    if pull:
        return (
            autopilot.TRUST_DO,
            "someone without write access edited it after a writer vouched for it, so NexKit "
            "does not merge its pull request",
        )
    return autopilot.UNTRUSTED_REASON


def _reopened_words(attention, state, pull, base):
    if pull:
        return autopilot.REOPENED
    return (
        "comment `/nexkit plan` to plan it again",
        "it was closed and opened again, and NexKit had decided its outcome before",
    )


def _split_kept_words(attention, state, pull, base):
    part = attention.get("ref")
    if part:
        return autopilot.KEPT_PART_DO.format(part=part), "a revised split dropped it"
    return autopilot.UNFILED_DO, "not every part of its split was filed"


def _no_pull_words(attention):
    """The words for a stop that names a pull request, when the issue has no open one."""
    do = "read the issue's comments for why, then comment `/nexkit plan <changes>` to plan it anew"
    why = "the engine waits for a person, and the issue has no open pull request"
    return do, _engine_text(why, attention)


def _accept_words(attention, state, pull, base):
    if not pull:
        return _no_pull_words(attention)
    if attention.get("cause") == "requirementsUncarried":
        return report.CARRY_DO.format(pr=pull), report.CARRY_WHY
    return report.READY


def _decide_words(attention, state, pull, base):
    where = f"the round's comment on #{pull}" if pull else "the plan comment"
    if attention["reason"] == "personChecklistItem":
        return (
            f"decide the checklist items in {where}: approve the pull request to accept them, "
            "or comment `/nexkit fix <what to change>`",
            "only a person decides them, and the review found them not met",
        )
    return (
        "confirm the acceptance criteria that the review could not verify, from the diff and "
        f"the checks, then merge the pull request; {where} lists them",
        "the review could not verify them from the diff and the checks",
    )


def _refused_words(attention, state, pull, base):
    if not pull:
        return _no_pull_words(attention)
    if (state.get("observed") or {}).get("conflicts"):
        return (
            f"comment `/nexkit fix` on pull request #{pull}, with any rule the conflict needs",
            f"it conflicts with `{base}`, and NexKit starts no more rounds to resolve it",
        )
    return refusal.FALLBACK_DO, _engine_text("GitHub refused the automatic merge", attention)


def _used_up_words(attention, state, pull, base):
    do = (
        "comment `/nexkit fix <instructions>` for what still fails, push a commit yourself, or "
        "close the pull request"
    )
    why = "checks or review still need attention, and no automatic fix rounds remain"
    return do, _engine_text(why, attention)


def _blocked_words(attention, state, pull, base):
    """A round or run that the agent stopped before it finished, as `report` words it."""
    do, why = report.BLOCKED_NOTHING
    if pull:
        do = report.BLOCKED_NOTHING_PULL_DO
    return do, _engine_text(why, attention)


def _failed_words(attention, state, pull, base):
    if attention.get("cause") == "closeRefused":
        # The engine ended the item, and GitHub refused NexKit's close: the step is the close.
        do = report.ON_BASE_FAILED_NEED[0] if pull else report.NEEDS_PERSON["close_failed"][0]
        return do, _engine_text("GitHub refused NexKit's close", attention)
    if pull:
        do = (
            f"read the last round's comment on #{pull} for why, then comment `/nexkit fix "
            "<instructions>` on the pull request, or `/nexkit plan <changes>` on the issue to "
            "plan it anew"
        )
        why = f"the last round of #{pull} failed"
    else:
        do = "read the run's comment and log for why it failed, then comment `/nexkit plan`"
        why = "the last run failed"
    return do, _engine_text(why, attention)


def outage_do(pull=None):
    """The one step after an outage, for `nexkit status`, `_lost_attention` and
    `autopilot.step_lost`: the engine moved the item to `failed`, so the step is one that it
    takes there."""
    return autopilot.OUTAGE_PULL_DO.format(pull=pull) if pull else autopilot.OUTAGE_DO


def _outage_words(attention, state, pull, base):
    return outage_do(pull), _engine_text("GitHub lost the run that NexKit dispatched", attention)


def _unknown_words(attention, state, pull, base):
    """A reason of a newer release: the engine's text, and where to read more."""
    do = "read the item's comments for why NexKit waits, then comment what it needs"
    return do, _engine_text("the engine waits for a person", attention)


# What `nexkit status` says for each reason that a stored state waits for a person, from the
# pages on when a person is needed. A word is the whole text, or the step and its why.
ATTENTION_WORDS = {
    "approval": _approval_words,
    "question": _question_words,
    "handMadeChange": _handmade_words,
    "unverifiableCriterion": _decide_words,
    "personChecklistItem": _decide_words,
    "accept": _accept_words,
    "acceptRefused": _refused_words,
    "roundsUsedUp": _used_up_words,
    "splitIncomplete": _split_kept_words,
    "blocked": _blocked_words,
    "failed": _failed_words,
    "roundFailed": _failed_words,
    "untrusted": _untrusted_words,
    "reopened": _reopened_words,
    "outage": _outage_words,
    "askedAgain": lambda attention, state, pull, base: autopilot.REPEATED,
    "closeRecommended": lambda attention, state, pull, base: autopilot.CLOSE_UNFOUNDED,
    "splitDepth": _split_words,
    "tooManyParts": _split_words,
    "noParts": _split_words,
    "partTitles": _split_words,
    "replanRecommended": lambda attention, state, pull, base: autopilot.REPLAN_IN_PULL,
}


def attention_words(attention, state, pull=None, base=None):
    """What `nexkit status` says for the reason of `attention`, the stored attention or a
    pending `needPerson` action of the work item whose state document is `state`: the step and
    its why, from `ATTENTION_WORDS`. `pull` is the number of the item's open NexKit pull request
    and `base` its base branch. The engine chose the reason: this words it and decides no step."""
    words = ATTENTION_WORDS.get(attention["reason"], _unknown_words)
    do = words(attention, state, pull, base)
    return do if isinstance(do, str) else autopilot.person(*do)


def _round_end(answer, recheck, merged=False):
    """`ROUND_ENDS`' name for the engine's `answer` after a round's review. With `merged`, the
    stored state holds the result of NexKit's merge of the pull request (`_accept_stored`): an
    `accepted` state then ends the round as `merge`, which carries out what is left of it."""
    state, actions = answer["state"], answer["actions"]
    if merged and state["state"] == "accepted":
        return "merge"
    kinds = {action["kind"]: action for action in actions}
    if "accept" in kinds:
        return "merge"
    if state["state"] == "accepting" and state["hold"]:
        return "held_merge"
    if "runAgent" in kinds and kinds["runAgent"]["stage"] == "fix":
        person = kinds["runAgent"].get("by") == "person"
        # A person's round counts no automatic round: it carries a writer's change of requirements
        # that came while this round ran, which autopilot's sweep starts as it starts the first.
        return "carry_on" if person and "requirementsChanged" in state else "auto_fix"
    if state["state"] == "fixing":
        if any(w["for"] == "baseFailure" for w in state["waits"]):
            return "ci_waiting"
        if state["hold"]:
            return "held_fix"
    reason = (kinds.get("needPerson") or {}).get("reason")
    if reason == "roundsUsedUp":
        return "recheck_failed" if recheck else "needs_human"
    if reason in ("accept", "unverifiableCriterion", "personChecklistItem"):
        return "ready"
    raise Unfit(
        f"The engine answers {sorted(kinds)} after a round, which the host does not carry out."
    )


# -- a round whose change conflicts, and a hold on its conflict round ----------------------


def conflicting(gh, cfg, decision, pr, head, held, write=False):
    """What follows a round of `decision` whose commit `head` on the pull request `pr`
    conflicts with its base branch's tip, as `publish` found, so that its checks and review
    did not run, as the engine decides it (`report._skipped_conflicting`): `round`, the
    round that resolves the conflict; `held` while a label `held` the issue, which keeps it
    back; or `used_up` when the conflict rounds used leave none, or when
    `conflicts.auto_resolve` is off. `publish` finds a conflict only with it on, so that
    answer comes only when the configuration changed between the two jobs.

    It decides on the stored state alone, and the conflict rounds used are the stored
    `rounds.conflicts`. The label `held` goes first as a `held` event while the stored state is
    not held. On the stored `publish`, the engine then keeps the round back however many rounds
    are left, and the stored count does not change. On the observation path below, the engine
    cancels the checks that run and answers no round, so the host raises `Refused` and leaves
    the round to a person. The conflict answers the `publish` that the round's report
    left pending: `round_published` stored the agent's result only, so the publish result of the
    conflicting commit is sent here. A stored state with no `publish` of the stage pending
    gets the conflict as an observation of the head instead (`changeObserved`), as
    `base_moved` sends it. The engine then leaves its checks pending when no conflict round is
    left, and the host does not decide for it: that raises `Refused`, which leaves the round to a
    person, as it does for a hold.
    With `write`, which only `report` passes, the answer is stored (`decide_all`). Raises
    `Refused`."""
    number = decision["issue"]
    stage = "fix" if decision["action"] == "fix" else "implement"
    seen = {"changeId": str(pr), "version": head, "conflicts": True}
    seen.update(merged=False, empty=False)
    result = {"change": {"id": str(pr), "version": head}, "refused": None, "observed": seen}
    # The round's run names both events: a fix round that changed nothing publishes the head that
    # an earlier event named, and the engine takes a repeated id for a duplicate. The observation
    # has an id of its own, so that a later move of the base branch on this head is no repeat.
    run = _run_event_id()
    fields = {"changeVersion": None, "result": result}
    finished = _event("actionFinished", number, None, f"publish-{pr}-{head}-{run}", **fields)
    observed = _event("changeObserved", number, None, f"conflict-{pr}-{head}-{run}", **seen)

    def row(state):
        publishing = any(
            action["kind"] == "publish" and action.get("stage") == stage
            for action in (state or {}).get("pending") or []
        )
        return _hold_row(number, held, finished if publishing else observed)(state)

    state, answers = decide_all(
        gh, cfg, number, row, pull=pr, action=("publish", stage), write=write
    )
    kinds = {action["kind"]: action for _, found in answers for action in found}
    if (kinds.get("runAgent") or {}).get("stage") == "fix":
        return "round"
    if state["state"] == "checking" and state["hold"] and not state["pending"]:
        return "held"
    if (kinds.get("needPerson") or {}).get("reason") == "acceptRefused":
        return "used_up"
    raise Unfit(f"The engine answers {sorted(kinds)} after a conflict, which the host cannot do.")


# The state of the item while a round's agent runs, by its stage.
RUNS_OF = {"implement": "working", "fix": "fixing"}


def conflicts_released(gh, cfg, issue, pull, run, head, conflicts, write=False):
    """What follows once no label holds `issue` whose pull request's round, the marker `run`,
    held back the round that resolves its conflict, as the engine decides it
    (`autopilot._conflicts_released`): `review` of a head that moved, which the next round
    checks for a conflict, or of one that no longer `conflicts`; `round`, while the conflict
    rounds used, the stored `rounds.conflicts`, leave one; or `waits` for a person, with
    `conflicts.auto_resolve` off or no conflict round left. It decides on the stored state
    alone: the head's observation and the release (`_release_row`) are two events, each decided
    on the stored document and, with `write`, which only the item's own `step` run passes,
    stored as its own revision. When `take` stored the label's removal already, no release is
    sent: the action that the stored state has pending is carried out. Raises `Refused`."""
    version = str(run.get("head") or pull)
    moved = head != run.get("head")
    seen = {"changeId": str(pull), "version": str(head or "none") if moved else version}
    seen.update(conflicts=bool(conflicts) and not moved, merged=False, empty=False)
    events = [
        _event("changeObserved", issue, None, f"head-{pull}-{seen['version']}", **seen),
        _release_row(issue, pull, version),
    ]
    state, actions = _decided(gh, cfg, issue, pull, events, write)
    kinds = {action["kind"]: action for action in actions or state["pending"]}
    if "runChecks" in kinds:
        return "review"
    if (kinds.get("runAgent") or {}).get("stage") == "fix":
        return "round"
    if (kinds.get("needPerson") or {}).get("reason") == "acceptRefused":
        return "waits"
    raise Unfit(f"The engine answers {sorted(kinds)} after a held conflict, which it cannot do.")


def _release_row(issue, pull, version):
    """The event that ends a hold on `issue`'s pull request `pull`, whose round ran on `version`,
    as a function of the stored document (`decide_all`), since what the stored state holds says
    which it is: `released` while it holds the item, autopilot's start `requested` when the
    stored state waits only to start, and none when `take` stored the removal already, so that
    the pending action is carried out and the engine takes no second release."""

    def row(state):
        if state is None:
            return []
        if state["hold"]:
            return [_event("released", issue, None, f"released-{pull}-{version}")]
        if any(wait["for"] == "start" for wait in state["waits"]):
            fields = {"what": "start", "by": None, "note": "", "plan": None}
            name = f"start-{issue}-{state['revision']}"
            return [_event("requested", issue, None, name, **fields)]
        return []

    return row


def _decided(gh, cfg, issue, pull, events, write, found_policies=None):
    """(state, actions) of the engine's answers to `events` sent in order on work item `issue`,
    each on the stored document: an event, or a function of the stored document that gives a list
    of events (`decide_all`). With `write` and a state comment, each element is decided and
    stored as its own revision; otherwise they are sent in a row on one read, so that the next
    sees what the one before it gave. The actions of every answer, in order; none when the
    stored state needs none."""
    options = {"pull": pull, "found_policies": found_policies}

    def row(state, elements=events):
        found = []
        for one in elements:
            found += one(state) if callable(one) else [one]
        return found

    comment = stored_or_unread(gh, cfg, issue)[0] if write and len(events) > 1 else None
    if comment is None:
        state, answers = decide_all(gh, cfg, issue, row, write=write, **options)
        return state, [action for _, found in answers for action in found]
    actions = []
    for one in events:
        state, answers = decide_all(
            gh, cfg, issue, lambda state, one=one: row(state, [one]), write=True, **options
        )
        actions += [action for _, found in answers for action in found]
    return state, actions


# -- a move of the base branch -----------------------------------------------------------


def base_moved(
    gh,
    cfg,
    issue,
    pr,
    head,
    conflicts,
    behind,
    write=False,
    name=None,
    found_policies=None,
    why=None,
):
    """What follows the move of the base branch under the NexKit pull request `pr` of `issue`,
    whose head is `head`, as the engine decides it from the item's stored state alone
    (`maintain.resolve_conflicts`, `maintain.stop_superseded`, `report._conflicts_after`):
    `conflicts` says that the head conflicts with the base branch's tip, and `behind` that it lacks
    the tip while the base branch's rules want pull requests up to date, which only the host's
    reading of those rules says. Whether a round runs its checks or its review is the stored
    `runChecks` that the publish job stores (`publish.store_round`), which the review job leaves
    unchanged, and the conflict rounds used, the updates of the
    branch used and the automatic fix rounds counted are the stored `rounds`, which
    `conflicts.max_rounds` limits apart from each other. Returns `round`, the round that resolves
    the conflict; `update`, an update of the branch; or `waits`, when a person decides or the checks
    that run go on to their end. A hold is read before. The sweep, the push run and a merge's run
    each decide in a group of their own, so they never pass `write`: it would store a state that
    only the item's group may write. The run of the conflict round or of the review after a branch
    update that they start, in the item's group, passes `write` (`command`), with `name`, the
    event's id, which is `base-<pr>-<head>` by default, and `found_policies`, which default to the
    configuration's. When the checks of an automatic fix round under way are stopped, the engine's
    cancel of the pending checks ends the round without a count (`machine.give_back`), as
    `stopped_counts` decides it for the push run's preview. When the answer is `waits`, `why`, a
    list, gets the engine's `{reason, waitFor?}` for the observation, or None. Raises `Refused`."""
    version = str(head or pr)
    seen = {"changeId": str(pr), "version": version, "conflicts": bool(conflicts)}
    seen.update(merged=False, empty=False)
    if behind:
        seen["behind"] = True
    event = _event("changeObserved", issue, None, name or f"base-{pr}-{version}", **seen)
    options = {"pull": pr, "found_policies": found_policies, "write": write}
    reasons = []
    _, actions = decide(gh, cfg, issue, event, reasons=reasons, **options)
    kinds = {action["kind"]: action for action in actions}
    if (kinds.get("runAgent") or {}).get("stage") == "fix":
        return "round"
    if "updateChange" in kinds:
        return "update"
    if not kinds or "needPerson" in kinds:
        if why is not None:
            why.append(reasons[0])
        return "waits"
    raise Unfit(f"The engine answers {sorted(kinds)} after a base branch moved.")


def head_moved(gh, cfg, issue, pr, head):
    """The version that the pull request `pr` of work item `issue` is stored at, when its new head
    `head` supersedes it: the engine answers a `cancel` to the observation of `head`
    (`maintain.stop_for_push`, which `report` calls). None when it answers
    none, as after a fix round's own push, which the stored state holds already, or when the item
    has no stored state to ask. It is a preview and writes nothing, also when `report` asks, which
    is in the item's group: the review that follows (`command`, whose `moved` is set for the
    dispatch's `pushed` kind) stores the observation. Raises `Refused`."""
    comment, found = stored_or_unread(gh, cfg, issue)
    change = (found or {}).get("change") or {}
    if comment is None or str(change.get("id")) != str(pr) or change.get("version") == head:
        return None
    _, actions = decide(gh, cfg, issue, head_observed(issue, pr, head), pull=pr, write=False)
    return change["version"] if any(action["kind"] == "cancel" for action in actions) else None


# -- the checks a fix round diagnoses ------------------------------------------------------


def diagnosis(automatic, repeated, pending=None):
    """The checks that the fix round `route` starts looks into first, as the engine runs that
    round: for an `automatic` round, the `diagnose` list of its `pending` action, the `runAgent`
    fix that the engine started or that the stored state holds and that the dispatch carries out
    (`command`). A person's round and a conflict round diagnose nothing: only an automatic round
    is diagnosed.

    Without a `pending` action, such as a retried or resumed round that has none, or with one
    that a person's command stored (`by`) and that no round ran, such as a conflict round that
    `route` refused, the `repeated` checks that failed the same way before and after the fix
    round before it, which the state comment keeps, are the ones to diagnose, as many as the
    engine's own limit (`DIAGNOSES`). It reads nothing from GitHub, asks the engine nothing and
    stores nothing."""
    if not automatic:
        return []
    if (
        pending is not None
        and pending["kind"] == "runAgent"
        and pending.get("stage") == "fix"
        and pending.get("by") != "person"
    ):
        return list(pending.get("diagnose") or [])
    return list(repeated or [])[: min(MOST["repeated"], DIAGNOSES)]


# -- the end of a round's wait, and which rounds count ----------------------------------


def _wait_end(doc, actions):
    """What follows the end of a round's wait, by the engine's answer: `review` of a head
    pushed meanwhile, `merge`, the automatic `fix` round, counted when it ends, or `used_up` when
    it has no round left."""
    kinds = {action["kind"]: action for action in actions}
    if "runChecks" in kinds:
        return "review"
    if "accept" in kinds:
        return "merge"
    if (kinds.get("runAgent") or {}).get("stage") == "fix":
        return "fix"
    if (kinds.get("needPerson") or {}).get("reason") == "roundsUsedUp":
        return "used_up"
    raise Unfit(f"The engine answers {sorted(kinds)} after a wait, which the host cannot do.")


def released(gh, cfg, issue, pull, run, head, write=False):
    """What follows once no label holds `issue` whose pull request's round, the marker `run`,
    held back its merge or its automatic fix round, as the engine decides it
    (`autopilot._released`): one of `_wait_end`'s. `head` is the pull request's head now. A
    fix round held back is issued only now, while `fix.max_auto_rounds` has one left as it
    reads now, and counted when it ends: the rounds used are the stored `rounds.counted`.
    `_released` reads only the head, so a conflict is the next round's to find. For a held merge,
    `autopilot._released` uses the answer only to guard against a refusal, while `_merge_step`
    reads the head and merges. It decides on the stored state alone. A head pushed meanwhile and
    the release (`_release_row`) are two events, each decided on the stored document and, with
    `write`, which only the item's own `step` run passes, stored as its own revision
    (`decide_all`). When `take` stored the label's removal already, no release is sent and
    nothing is stored: the action that the stored state has pending is carried out. Raises
    `Refused`."""
    version = str(run.get("head") or pull)
    events = []
    if head != run.get("head"):
        fields = {"changeId": str(pull), "version": str(head or "none")}
        fields.update(conflicts=False, merged=False, empty=False)
        events.append(_event("changeObserved", issue, None, f"head-{pull}-{head}", **fields))
    events.append(_release_row(issue, pull, version))
    state, actions = _decided(gh, cfg, issue, pull, events, write)
    return _wait_end(state, actions or state["pending"])


def base_passes(gh, cfg, issue, pull, run, details, write=False):
    """What follows the end of the wait of `issue`'s pull request `pull`, whose round, the
    marker `run`, waits while the base branch has the same failure (`ci_waiting`), once its
    bug issue closed or the base passes again, which the host sends as the end of that bug
    issue (`autopilot._ci_step`). The round that waited issues no fix round and counts none: the
    pull request is checked and reviewed again on its head, as the engine decides, so this
    returns `review`; `update`, when the head is observed behind the base branch's tip and
    `conflicts.auto_resolve` leaves an update (`maintain.update_branch` carries it out and
    starts the review); `round`, the conflict round, or `waits` for a person, when the head
    conflicts with its base, as the conflict policy says; or `held`, while a label holds the
    issue, since its release then starts the checks (`released`). `details` is the pull request
    as `_ci_step` read it: its head, whether it conflicts and its base. The observation of the
    head, sent first in one row with the end of the wait, carries the stored revision in its id
    (`_revision`), and none is sent once the end is stored already: the action that the stored
    state has pending is carried out. It decides on the stored state alone. With `write`, which
    only the item's own `step` run passes, the answer is stored (`decide_all`). Raises
    `Refused`."""
    bug = str((run.get("ci_wait") or {}).get("bug") or "none")
    head = str((details.get("head") or {}).get("sha") or "none")
    conflicts = details.get("mergeable") is False
    behind = False
    if not conflicts and head != "none":
        # GitHub's own comparison with the base branch's tip: the branch may be behind it
        # whatever its rules say, since the checks of this head must run on the base's fix.
        from .maintain import is_behind  # maintain imports this module

        base = (details.get("base") or {}).get("ref") or ""
        try:
            behind = bool(base) and is_behind(gh, gh.branch_sha(base), head)
        except GitHubError:
            behind = False

    def events(state):
        if state is not None and not any(
            wait["for"] == "baseFailure" and wait["on"] == bug for wait in state["waits"]
        ):
            return []
        fields = {"changeId": str(pull), "version": head, "conflicts": conflicts}
        fields.update(merged=False, empty=False)
        if behind:
            fields["behind"] = True
        name = f"base-head-{pull}-{head}-r{_revision(state)}"
        end = f"base-{pull}-{bug}"
        return [
            _event("changeObserved", issue, None, name, **fields),
            _event("blockerClosed", issue, None, end, blocker=bug, completed=True),
        ]

    state, answers = decide_all(gh, cfg, issue, events, pull=pull, write=write)
    return _base_end(state, answers)


def _base_end(state, answers):
    """What `base_passes` returns, by the engine's answers to the end of the wait, or the
    actions that the stored state has pending when it gave none."""
    kinds = _answered(answers) or {action["kind"]: action for action in state["pending"]}
    if "runChecks" in kinds:
        return "review"
    if "updateChange" in kinds:
        return "update"
    if (kinds.get("runAgent") or {}).get("stage") == "fix":
        return "round"
    if "needPerson" in kinds:
        return "waits"
    if state["hold"]:
        return "held"
    raise Unfit(f"The engine answers {sorted(kinds)} after a wait, which the host cannot do.")


def required_failed(gh, cfg, issue, pr, wait, seen=None, write=False):
    """What follows required checks that failed at the merge of the NexKit pull request `pr`, as
    the engine decides it (`report._required_failed`): `auto_fix`, counted, `ci_waiting` while
    they fail as the base branch does, which `wait` names (`autopilot.ci_wait`), whether or not a
    fix round is left, or `needs_human` when no automatic fix round is left. The result answers
    the `accept` that the item's stored state holds as pending, with its id and change version,
    and the automatic fix rounds used are the stored ones; `seen`, a dict, gets the number of the
    round under way as `counted` (`round_shown`). `wait` is looked up whatever the count, since
    the engine decides whether the base branch's failure matters: it waits for it whatever the
    count, as the wait no longer ends in a fix round. The host tries a merge only when no label
    holds the issue. `write` stores the answer (`decide_all`). Raises `Refused`, also when the
    stored state holds no pending `accept`, and then stores nothing."""

    def row(state):
        pending = _pending_action(state, "accept")
        result = {
            "accepted": False,
            "refusal": "checkFailed",
            "text": "A required check failed.",
            "baseFailure": str(wait["bug"]) if wait else None,
        }
        fields = {
            "action": pending["id"],
            "changeVersion": pending.get("changeVersion"),
            "result": result,
        }
        return [_event("actionFinished", issue, None, f"required-{pr}-{pending['id']}", **fields)]

    state, answers = decide_all(gh, cfg, issue, row, pull=pr, write=write)
    if seen is not None:
        seen["counted"] = round_shown(state)
    kinds = {action["kind"]: action for _, actions in answers for action in actions}
    if (kinds.get("runAgent") or {}).get("stage") == "fix":
        return "auto_fix"
    if any(wait["for"] == "baseFailure" for wait in state["waits"]):
        return "ci_waiting"
    if (kinds.get("needPerson") or {}).get("reason") == "roundsUsedUp":
        return "needs_human"
    raise Unfit(f"The engine answers {sorted(kinds)} after a required check failed.")


def head_observed(issue, pr, head):
    """The event that tells the engine the NexKit pull request `pr` has the head `head` now,
    for `accept_answer`'s `before`."""
    fields = {"changeId": str(pr), "version": str(head), "conflicts": False}
    fields.update(merged=False, empty=False)
    return _event("changeObserved", issue, None, f"head-{pr}-{head}", **fields)


def acceptable_observed(issue, pr, head, at):
    """The event that tells the engine GitHub would accept the head `head` of the NexKit pull
    request `pr` now, for `accept_answer`'s `before`: sent before a refusal of that head, so that
    the engine keeps `refusedAcceptable` and does not try the head again (`report._refused`)."""
    fields = {"changeId": str(pr), "version": str(head), "conflicts": False}
    fields.update(merged=False, empty=False, acceptable=True)
    return _event("changeObserved", issue, at, f"acceptable-{pr}-{head}-{at}", **fields)


def accept_answer(gh, cfg, issue, pr, result, before=(), at=None, write=False):
    """What follows the answer of GitHub's merge of the NexKit pull request `pr`, as the engine
    decides it (`report._refused`): the accept's `result`, as `accepted` or with its refusal
    kind, sent after the events `before`, which tell the engine what the host read, such as a
    head that moved, and `at` the time of the events. It answers the `accept` that the item's
    stored state holds as pending, with its id and change version, as read before the events
    `before`: a head that moved cancels that `accept` in the engine, which ignores the result
    then. The conflict rounds and updates used, which `conflicts.max_rounds` limits apart from
    each other, and the start of the wait for required checks (`checksSince`) are the stored
    ones. Returns `(end, state)`, `end` being `accepted`, `waiting` while the required checks
    are awaited, `review` for the checks and review of a newer head that `before` observed, `fix`
    or `redo` for the round that follows, `update` for the update of a branch that is behind its
    base, `base_failure` while a failure the base branch has is awaited, or `person`, whose reason
    `state["attention"]` names. The events `before` and the result are one row, stored as a
    single write with `write` (`decide_all`). Raises `Refused`, also when the stored state holds
    no pending `accept`, and then stores nothing."""

    def row(state):
        pending = _pending_action(state, "accept")
        fields = {
            "action": pending["id"],
            "changeVersion": pending.get("changeVersion"),
            "result": result,
        }
        finished = _event("actionFinished", issue, at, f"accept-{pr}-{pending['id']}", **fields)
        return [*({**event, "at": at or event["at"]} for event in before), finished]

    state, answers = decide_all(gh, cfg, issue, row, pull=pr, write=write)
    actions = [action for _, found in answers for action in found]
    kinds = {action["kind"]: action for action in actions}
    waits = {wait["for"] for wait in state["waits"]}
    stage = (kinds.get("runAgent") or {}).get("stage")
    if state["state"] == "accepted":
        return "accepted", state
    if "updateChange" in kinds:
        return "update", state
    if state["state"] == "accepting" and "requiredChecks" in waits:
        return "waiting", state
    if "runChecks" in kinds:
        return "review", state
    if stage == "fix":
        return "fix", state
    if stage == "implement":
        return "redo", state
    if "baseFailure" in waits:
        return "base_failure", state
    if "needPerson" in kinds:
        return "person", state
    raise Unfit(f"The engine answers {sorted(kinds)} after a merge, which the host cannot do.")


def approved(gh, cfg, issue, pr, run, commit, actor, write=False, review=None, name=None):
    """What a writer's approval of the NexKit pull request `pr` of `issue` does, as the engine
    decides it (`maintain.send_approval`, `maintain.merge_approved`): `run` is the marker of
    the pull request's latest round, which passed, `commit` the commit that the approval names,
    or None, and `review` the id of the approving review. The approval is a `changeApproved`
    named `review-<id>` after its review, which is the name `take` gives it (`event_id`), or
    `approval-<pr>-<version>` with no review id. A `name` replaces both: a writer's
    confirmation of the criteria the review could not verify names its event
    `criteria-<pr>-<head>` (`maintain.merge_confirmed`), so it never clashes with a review's.
    Returns `merge`, when the engine accepts the
    change; `accept`, when it takes the approval as a person's decision of the checklist items
    (`run` has `decide`) and leaves the accept to them; or `none`, when it changes nothing, as
    for an approval of another version of a change that waits for its accept, or with
    `merge.auto` off. A held item that takes the approval gives `merge` too, with no accept, so
    that `maintain.merge_approved` says the hold. The engine answers on the item's stored state
    alone (`stored`, `decide`).
    When the stored state already holds the approval's event, because `take` stored it in the
    item's group, the stored answer is carried out and the engine is not asked again: a pending
    `accept` merges, and attention `accept` accepts the items a person decides, unless a change
    of requirements stands, which no approval ends. Only the `step` run in the item's group passes
    `write`, which stores the answer; the approval's own run in its group `approved-N` only
    previews. Raises `Refused`, with no configuration or no state
    to decide on."""
    decide_items = bool(run.get("decide"))
    doc = stored(gh, cfg, issue)[1] if cfg is not None else None
    if doc is None:
        raise Unfit("The item has no state to decide on.")
    version = str(commit or doc["change"]["version"])
    if name is None:
        name = event_id("review", review) if review is not None else f"approval-{pr}-{version}"
    if name in doc["recentEvents"]:
        held = doc["hold"] and doc["state"] == "accepting"
        if held or any(action["kind"] == "accept" for action in doc["pending"]):
            return "merge"
        # No approval ends a change of requirements, so it accepts no checklist item either.
        if (
            decide_items
            and (doc["attention"] or {}).get("reason") == "accept"
            and "requirementsChanged" not in doc
        ):
            return "accept"
        return "none"
    fields = {"by": _person(actor or "someone", "writer"), "changeId": str(pr)}
    fields["changeVersion"] = version
    event = _event("changeApproved", issue, None, name, **fields)
    state, actions, changed = decide(gh, cfg, issue, event, pull=pr, write=write, with_changed=True)
    kinds = {action["kind"] for action in actions}
    if not changed:
        return "none"
    if "accept" in kinds or (not kinds and state["hold"] and state["state"] == "accepting"):
        # A hold keeps the engine's accept back, and the host says so (`maintain.merge_approved`).
        return "merge"
    if decide_items and (state["attention"] or {}).get("reason") == "accept":
        return "accept"
    raise Unfit(f"The engine answers {sorted(kinds)} to an approval, which the host cannot do.")


def _revision(state):
    """The stored revision of `state`, which a sweep's events name in their ids: it changes on
    every stored write, so that each sweep's event is new to the engine and a repeated id is
    never mistaken for a duplicate. 0 when there is no state."""
    return int((state or {}).get("revision") or 0)


def _answered(answers):
    """The kinds of the actions of all `answers` (`decide_all`'s rows), each with its action."""
    return {action["kind"]: action for _, actions in answers for action in actions}


def checks_waited(gh, cfg, issue, pr, head, now, behind=False, write=False):
    """What follows a sweep's tick of the merge of the NexKit pull request `pr` that waits for
    required checks on `head`, as the engine decides it (`autopilot._merge_step`): `merge`, to
    try it again, or `waits` for a person once the checks have not passed for more than six
    hours. The start of the wait is the stored `checksSince`. `behind` says that GitHub calls the
    branch behind its base: it is sent first, as an observation in one row with the tick, since
    the stored observation may say otherwise, and a `behind` branch keeps being tried under
    `conflicts.auto_resolve`, as the engine decides. After the six hours the engine left the merge
    to a person (`ready` with `acceptRefused`) and a later tick changes nothing, which is
    `waits` too. A merge that a label held back has no wait for required checks: it is `merge`,
    since its accept is the one that the release gives (`released`). The ids of the events carry
    the stored revision (`_revision`). It decides on the stored state alone. `write` stores the
    answer (`decide_all`). Raises `Refused`."""
    head, at = str(head), usage.iso(now)

    def events(state):
        row, rev = [], _revision(state)
        if behind:
            fields = {"changeId": str(pr), "version": head, "conflicts": False}
            fields.update(merged=False, empty=False, behind=True)
            row.append(_event("changeObserved", issue, at, f"behind-{pr}-{head}-r{rev}", **fields))
        row.append(_event("tick", issue, at, f"merge-{pr}-{head}-r{rev}", wait="w1.1"))
        return row

    state, answers = decide_all(gh, cfg, issue, events, pull=pr, wait="requiredChecks", write=write)
    kinds = _answered(answers)
    if "accept" in kinds:
        return "merge"
    if (kinds.get("needPerson") or {}).get("reason") == "acceptRefused":
        return "waits"
    left = (state["attention"] or {}).get("reason") == "acceptRefused"
    if not kinds and state["state"] == "ready" and left:
        return "waits"
    waiting = any(wait["for"] == "requiredChecks" for wait in state["waits"])
    if not kinds and state["state"] == "accepting" and not waiting:
        # A merge that a label held back waits for no required checks: its accept is the one
        # that the release gives (`released`), pending in the stored state or still to be
        # stored, and the host tries the merge (`autopilot._released`).
        return "merge"
    raise Unfit(f"The engine answers {sorted(kinds)} after a merge's wait, which it cannot do.")


def refusal_cleared(gh, cfg, issue, pr, head, acceptable, write=False):
    """What follows a sweep's look at the NexKit pull request `pr` whose merge GitHub refused, on
    its head `head` (`autopilot._refused_step`), as the engine decides it: `merge` when the
    engine accepts it again, once `acceptable` says GitHub would accept `head` now
    (`mergeable_state` `clean`, `unstable` or `has_hooks`), or `waits` when it asks for nothing,
    such as when GitHub would not, or when that head was refused while it was acceptable, so that
    each head is tried once: the stored `refusedAcceptable` says so, which `report._refused` sends
    as an `acceptable` observation before a refusal of a mergeable pull request. The accept policy
    decides nothing here. The id of the event carries the stored revision
    (`_revision`). It decides on the stored state alone. `write` stores the answer
    (`decide_all`). Raises `Refused`."""
    head = str(head)

    def events(state):
        fields = {"changeId": str(pr), "version": head, "conflicts": False}
        fields.update(merged=False, empty=False)
        if acceptable:
            fields["acceptable"] = True
        name = f"cleared-{pr}-{head}-r{_revision(state)}"
        return [_event("changeObserved", issue, None, name, **fields)]

    _, answers = decide_all(gh, cfg, issue, events, pull=pr, write=write)
    kinds = set(_answered(answers))
    if "accept" in kinds:
        return "merge"
    if not kinds:
        return "waits"
    raise Unfit(f"The engine answers {sorted(kinds)} after a refused merge, which it cannot do.")


def update_failed(gh, cfg, issue, pr, why, write=False):
    """What follows an update of the NexKit pull request `pr`'s branch, which the engine asked
    for and GitHub refused, as it decides it (`report._update_branch`): `why` is GitHub's
    answer. The result answers the `updateChange` that the item's stored state holds as
    pending, with its id and change version. The engine hands the merge to a person: this
    returns `person`. `write` stores the answer (`decide_all`). Raises `Refused`, also when the
    stored state holds no pending `updateChange`, and then stores nothing."""

    def row(state):
        pending = _pending_action(state, "updateChange")
        result = {"change": None, "refused": str(why), "observed": None}
        fields = {
            "action": pending["id"],
            "changeVersion": pending.get("changeVersion"),
            "result": result,
        }
        return [_event("actionFinished", issue, None, f"update-{pr}-{pending['id']}", **fields)]

    _, answers = decide_all(gh, cfg, issue, row, pull=pr, write=write)
    reasons = {action["kind"]: action for _, actions in answers for action in actions}
    if (reasons.get("needPerson") or {}).get("reason") == "acceptRefused":
        return "person"
    raise Unfit(f"The engine answers {sorted(reasons)} after a failed update.")


def change_seen(gh, cfg, issue, pr, seen, write=False):
    """What follows what the host found about the NexKit pull request `pr` at its merge, as the
    engine decides it (`report.merge_pull`, `autopilot._merge_step`): `seen` is the observation
    without its change and its conflict, the pull request's `version`, and whether it was
    `merged` by a person or became `empty` because its base branch already holds the change.
    NexKit never tried the merge then, so the merge has no result to send. The stored state
    holds whether the merge waits for required checks or has its accept pending. Returns
    `accepted` or `noChange` when the item ended, and `review` when the engine checks the
    version that a person pushed, also when the stored state checks that version already and
    waits for its checks to start or has them pending (a held merge whose pull request got a
    commit). The host starts the review in both cases. The id of the event carries the
    stored revision
    (`_revision`). It decides on the stored state alone. `write` stores the answer
    (`decide_all`). Raises `Refused`."""

    def events(state):
        name = f"seen-{pr}-{seen['version']}-r{_revision(state)}"
        return [
            _event("changeObserved", issue, None, name, changeId=str(pr), conflicts=False, **seen)
        ]

    state, answers = decide_all(gh, cfg, issue, events, pull=pr, write=write)
    kinds = set(_answered(answers))
    if state["state"] in ("accepted", "noChange"):
        return state["state"]
    if "runChecks" in kinds:
        return "review"
    same = state["change"]["version"] == seen["version"]
    starting = any(wait["for"] == "start" for wait in state["waits"]) or any(
        action["kind"] == "runChecks" and action.get("changeVersion") == seen["version"]
        for action in state["pending"]
    )
    if not kinds and state["state"] == "checking" and same and starting:
        # The stored state checks that version already and waits for its checks to start, or has
        # them pending since the release of the hold stored the start, as for a held merge whose
        # pull request got a commit: the host starts them.
        return "review"
    raise Unfit(f"The engine answers {sorted(kinds)} to what the merge found.")


def no_change_found(gh, cfg, decision, finding, write=False):
    """`noChange` when the engine ends the item of `decision`, an implement round whose agent
    found that no change is needed, with `finding`, where the issue or its plan says to stop
    then (`report._no_change`): the host sends the round's result, which holds the finding, as
    the result of the implement `runAgent` that the item's stored state has pending, and closes
    the issue only as the engine ends the item. With `write`, which only the `report` of the
    item's group passes, the engine's answer is stored in the item's state (`decide`). Raises
    `Refused` for any other answer, for an item with no state to decide on, and with no
    configuration, before anything is read or written."""
    number = decision["issue"]
    output = {**round_output({}), "status": "done", "no_change": finding}
    result = {**AGENT, "changeVersion": None, "output": output}
    fields = {"changeVersion": None, "result": result}
    event = _event("actionFinished", number, None, _run_event_id(), **fields)
    state, actions = decide(gh, cfg, number, event, action=("runAgent", "implement"), write=write)
    if state["state"] == "noChange" and any(action["kind"] == "close" for action in actions):
        return "noChange"
    kinds = sorted({action["kind"] for action in actions})
    raise Unfit(f"The engine answers {kinds} to an implement round that found no change.")


def on_base_found(gh, cfg, decision, write=False):
    """`noChange` when the engine ends the item of `decision`, a fix round that found, before
    its agent, that its base branch already holds the pull request's change
    (`report._already_on_base`): the host sends the observation that the change is empty, as
    the merge does (`change_seen`), on the item's stored fix round, and closes the pull request
    and its issue only as the engine ends the item. With `write`, which only the `report` of
    the item's group passes, the engine's answer is stored in the item's state (`decide`).
    Raises `Refused` for any other answer, for an item with no state to decide on, and with no
    configuration, before anything is read or written."""
    number, pr = decision["issue"], decision["pr"]
    version = _stage_version(decision)
    seen = {"conflicts": False, "version": version, "merged": False, "empty": True}
    name = f"onbase-{pr}-{version}"
    event = _event("changeObserved", number, None, name, changeId=str(pr), **seen)
    state, actions = decide(gh, cfg, number, event, pull=pr, write=write)
    if state["state"] == "noChange" and any(action["kind"] == "close" for action in actions):
        return "noChange"
    kinds = sorted({action["kind"] for action in actions})
    raise Unfit(f"The engine answers {kinds} to a change that its base branch already holds.")


def parts_revised(gh, cfg, parent, action_id, made, kept, write=True):
    """Tell the engine the result of the revision of `parent`'s split that its `createParts`
    `action_id` asked for, right after the host carried it out: `made`, the issue numbers of the
    parts it added by key, and `kept`, the numbers of the dropped parts that it left open for a
    person. The engine then asks a person about each kept part at once
    (`splitIncomplete`). The stored state is left as it was when it holds no such pending
    revision, such as one that `part_ended` already reported. With `write`, the answer is stored.
    Raises `Refused`."""

    def row(doc):
        pending = [a for a in doc["pending"] if a["kind"] == "createParts" and a["id"] == action_id]
        if not pending or "drop" not in pending[0]:
            return []
        result = {
            "parts": [{"key": key, "item": str(item)} for key, item in sorted(made.items())],
            "kept": [{"item": str(item)} for item in kept],
        }
        fields = {"action": action_id, "changeVersion": None, "result": result}
        return [_event("actionFinished", parent, None, f"parts-{parent}-{action_id}", **fields)]

    decide_all(gh, cfg, parent, row, found_policies=parent_policies(cfg), write=write)


def _parts_result(parent, subs, action, ended):
    """(event, ended) for the `createParts` `action` of the parent `parent`, whose sub-issues are
    `subs`: the event that reports its result, and `ended`, {item: state or None}, which the
    parent's parts hold, with the parts that the action filed. The result matches the action's
    part keys, in order, to the sub-issues that autopilot filed for `parent`
    (`autopilot._part_of`). For a revision (`drop`), the keys go only to the sub-issues that
    `ended` does not list, and `kept` holds the dropped parts that are still open. The event is
    named `parts-<parent>` for a first split and `parts-<parent>-<action>` for a revision, so
    the engine drops a second report of the same result as a duplicate."""
    keys = [made["key"] for made in action["parts"]]
    revision = "drop" in action
    known = set(ended) if revision else set()
    filed = sorted(
        sub["number"]
        for sub in subs
        if autopilot._part_of(sub, parent) and str(sub["number"]) not in known
    )
    pairs = zip(keys, filed, strict=False)
    named = [{"key": key, "item": str(item)} for key, item in pairs]
    result = {"parts": named}
    name = f"parts-{parent}"
    if revision:
        open_ = {str(sub["number"]) for sub in subs if sub.get("state") == "open"}
        dropped = [found["item"] for found in action["drop"] if found["item"] in open_]
        result["kept"] = [{"item": item} for item in dropped]
        name = f"parts-{parent}-{action['id']}"
        ended = {**ended, **{made["item"]: None for made in named}}
    else:
        ended = {made["item"]: ended.get(made["item"]) for made in named[: MOST["split"]]}
    fields = {"action": action["id"], "changeVersion": None, "result": result}
    return _event("actionFinished", parent, None, name, **fields), ended


def part_ended(gh, cfg, parent, subs, part, state, write=False):
    """Whether the parent issue `parent` ends once its sub-issue `part`, which closed as
    `state`, ended, as the engine decides it on the parent's stored state alone
    (`maintain.close_parent`, at every level and for every way a part closes): `close` when
    every part ended and one was completed, under `parentEnd`, which GitHub gives as `person`
    without `close_parent_issues`; `person` when every part ended and a person decides;
    otherwise `stays`. The answer comes from the state after the row as well as from its
    actions, so that a parent whose end was already stored answers the end of a part that closed
    at the same time with `close` too, whether its `close` is pending or done.

    The row that the engine gets holds what GitHub shows and the stored state lacks. Before the
    end of `part`, it holds the end of every other sub-issue that GitHub shows closed and the
    stored `parts` still hold as open, so that the end of an earlier part that never reached the
    parent's group still counts. When the stored state still waits for its parts to be filed
    (`createParts`, which autopilot carries out and reports nowhere else), the row starts with
    that action's result: the sub-issues that autopilot filed for this parent
    (`autopilot._part_of`), by number, matched to the action's part keys in order. For a
    revision (`createParts` with `drop`), which `parts_revised` reports as soon as it is carried
    out, the keys go only to the sub-issues that the stored parts do not list, and `kept` holds
    the dropped parts that are still open: the engine keeps them as the parent's open parts. A
    revision that autopilot has not carried out, which its split record newer than the latest
    plan shows (`autopilot.revision_carried_out`), answers `stays` with nothing sent or stored,
    so that the parent's own `revise` step files its parts and closes its dropped ones first.

    The host guards two facts that no event carries, only in the direction of keeping the parent
    open. D20 leaves no such guard to a host: it stays until the engine takes these facts as
    events. A sub-issue other than `part` that GitHub shows open and the stored `parts` do
    not list, such as an eleventh one or one added after the split, answers `stays` before
    anything is sent or stored. A parent whose stored state is not `split`, such as one stored
    before it had sub-issues, takes the split that a writer stated with `/nexkit split`
    (`autopilot.stated_split`) when it has one: the stated parts are the ones listed, the first
    event of the row carries them as `stated`, and the engine takes them only for an item that
    waits with no change. Without a valid statement, or when the engine did not take it, it
    raises `Refused`: a person decides its end. A completed sub-issue
    beyond the ten that a state holds is not sent either, so the engine may leave the parent to
    a person (`ParentAsksTheEngineTests`). A parent that the engine
    already accepted answers `close` with nothing sent. A parent whose own stored state is
    `noChange` with a pending `close` is refused here too, as any state but `split` and
    `accepted`, when a sub-issue closes (`maintain.close_parent`, `report`,
    `maintain.record_part_end`). Only its own `step` skips this rule, and closes it as the engine
    decided (`ends_without_change`, `autopilot._assess`).

    With `write`, which only the `step` run of the parent's group passes
    (`maintain.record_part_end`), the row is stored in the parent's state, when it has a state
    comment (`decide_all`); the run of the part never does. Raises `Refused`."""
    _, doc = stored(gh, cfg, parent)
    if doc is None:
        raise Unfit("The parent has no state to decide on.")
    stated, problem = [], ""
    if doc["state"] not in ("split", "accepted"):
        stated, problem = autopilot.stated_split(gh, parent, subs)
    listed = set(stated) or {held["item"] for held in doc["parts"]}
    revising = [a for a in doc["pending"] if a["kind"] == "createParts" and "drop" in a]
    if revising:
        # The sub-issues that autopilot filed for a revision that its report never told the engine
        # are the revision's added parts, as many as it adds.
        new = sorted(
            sub["number"]
            for sub in subs
            if autopilot._part_of(sub, parent) and str(sub["number"]) not in listed
        )
        listed |= {str(number) for number in new[: len(revising[0]["parts"])]}
    unlisted = [
        sub
        for sub in subs
        if sub.get("state") == "open"
        and sub["number"] != int(part)
        and str(sub["number"]) not in listed
    ]
    if unlisted:
        return "stays"
    if revising and not autopilot.revision_carried_out(gh, parent):
        # A revision that is stored but not carried out yet, such as when this part ended just
        # after the re-plan or the parent's `revise` step was replaced, files nothing and
        # closes nothing. Reporting it now would give the engine no added parts and every open
        # dropped part as kept, so the parent's own step carries it out first.
        return "stays"
    if doc["state"] == "accepted":
        return "close"
    if doc["state"] != "split" and not stated:
        why = (
            "The parent's stored state holds no split, so a person decides its end. A writer "
            "may comment `/nexkit split` on it to name its parts."
        )
        if problem:
            why += f" Its latest `/nexkit split` does not count: {problem}."
        raise Declined(why)
    own = str(part)

    def row(stored_state):
        events = []
        taking = bool(stated) and stored_state["state"] != "split"
        if taking:
            ended = {item: None for item in stated}
        else:
            ended = {held["item"]: held["state"] for held in stored_state["parts"]}
        filing = [a for a in stored_state.get("pending") or [] if a["kind"] == "createParts"]
        if filing:
            event, ended = _parts_result(parent, subs, filing[0], ended)
            events.append(event)
        for sub in subs:
            number, how = str(sub["number"]), autopilot.part_end(sub)
            if number != own and how and number in ended and ended[number] is None:
                name = f"part-{parent}-{number}"
                events.append(_event("partEnded", parent, None, name, part=number, state=how))
        name = f"part-{parent}-{part}"
        events.append(_event("partEnded", parent, None, name, part=own, state=state))
        if taking:
            events[0] = {**events[0], "stated": list(stated)}
        return events

    found = parent_policies(cfg)
    after, answers = decide_all(gh, cfg, parent, row, found_policies=found, write=write)
    if stated and after["state"] not in ("split", "accepted"):
        raise Declined(
            f"The engine did not take the split that a writer stated: the parent is "
            f"`{after['state']}`, so a person decides its end."
        )
    kinds = {action["kind"] for _, actions in answers for action in actions}
    if "close" in kinds or after["state"] == "accepted":
        return "close"
    reason = (after.get("attention") or {}).get("reason")
    parts = after["parts"]
    waits = after["state"] == "split" and reason == "splitIncomplete"
    if "needPerson" in kinds or (waits and all(held["state"] for held in parts)):
        return "person"
    return "stays"


def stopped_counts(gh, cfg, issue, pr, head, by_host, write=False):
    """How many automatic fix rounds of the NexKit pull request `pr` count after its round on
    `head` stopped, as the engine decides it from the stored state alone: a round that the host
    stopped before its review ended (`by_host`), such as for an agent it may not run, a change
    already on the base branch, or checks or a review that the base branch's move stopped, gives
    its count back, or never counts it, when the stored `rounds.toCount` (or a stored
    `rounds.automatic`) marks it and the stored state still holds its pending fix run or checks
    (`machine.give_back`), under the item's own policies; a round whose agent stopped by itself
    is counted when it ends (`report._stop_round`). The count is the stored `rounds.counted`.
    The host's own stops, and what follows them, stay the host's, so the host reports one as
    `stopped`; no policy decides a stop. With `write`, which only a run of the item's group
    passes, the answer is stored (`decide`). The push run's and the sweep's groups never store it:
    the run that the push run starts in the item's group stores the give-back (`command`,
    `base_moved`). A round whose
    agent stopped by itself and whose result `stop_carried_on` stored in this run, which the
    stored events seen show (`_run_event_id`), sends nothing more: the stored `rounds.counted`
    is the count, and a second result would overwrite the answer stored for the stop. Raises
    `Refused`. With `write` and a result of a round whose agent stopped by itself, the stored
    state holding no pending fix run to answer gives the stored `rounds.counted` too, and
    sends nothing, since the result would be refused."""
    version = str(head or pr)
    action = None
    if write and not by_host:
        doc = stored(gh, cfg, issue)[1] if cfg is not None else None
        if doc is not None and _run_event_id() in doc["recentEvents"]:
            return _stored_count(doc, "counted")
        pending = (doc or {}).get("pending") or []
        if doc is not None and not any(
            a["kind"] == "runAgent" and a.get("stage") == "fix" for a in pending
        ):
            return _stored_count(doc, "counted")
    if by_host:
        text = "The host stopped the round before its review."
        event = _event("stopped", issue, None, f"stop-{pr}-{version}", outcome="other", text=text)
    else:
        result = {**AGENT, "changeVersion": version, "output": None, "error": "The round stopped."}
        fields = {"changeVersion": version, "result": result}
        event = _event("actionFinished", issue, None, f"stop-{pr}-{version}", **fields)
        action = ("runAgent", "fix")
    found = policies(cfg, taken=item_taken(gh, cfg, issue)) if cfg is not None else None
    state, _ = decide(
        gh, cfg, issue, event, pull=pr, found_policies=found, action=action, write=write
    )
    return state["rounds"]["counted"]


def conflict_up_to_date(gh, cfg, decision, write=False):
    """What follows a conflict round of the NexKit pull request of `decision` whose agent job
    found, before any agent ran, that the base branch merges cleanly into it already, as the
    engine decides it from the stored state alone: `merge` when it answers with an `accept`
    action, which `merge.auto` and a review of this head that approved it lead to, `ready` when
    it answers that a person accepts the pull request (`accept`, `unverifiableCriterion` or
    `personChecklistItem`), and `review` when its last checks and review were of another head or
    did not pass, so it runs the checks again on this head. The stored state decides which, and
    nothing else: the round counts no automatic fix round, so `rounds.counted` stays, and a
    conflict round counts no conflict round either (`rounds.conflicts`), since its agent never
    ran. The result
    is the pending fix run's, with `upToDate`; its id holds the pull request, its head and the
    run (`_run_event_id`), because the engine drops an event whose id is among its last twenty,
    so a second conflict round on the same head that also found nothing to do is not taken for a
    repeat, while a second end of the same job is. `pending_id` raises `Refused` when the stored
    state holds no pending fix run, as it also does for any answer that is none of the three,
    since the round's end would not be stored. With `write`, which only a run of the item's group
    passes, the answer is stored (`decide`)."""
    number, pr = decision["issue"], decision["pr"]
    version = str(decision.get("head") or pr)
    result = {**AGENT, "changeVersion": version, "output": None, "upToDate": True}
    fields = {"changeVersion": version, "result": result}
    name = f"uptodate-{pr}-{version}-{_run_event_id()}"
    event = _event("actionFinished", number, None, name, **fields)
    _, actions = decide(gh, cfg, number, event, pull=pr, action=("runAgent", "fix"), write=write)
    kinds = {a["kind"]: a for a in actions}
    if "accept" in kinds:
        return "merge"
    if "runChecks" in kinds:
        return "review"
    person = (kinds.get("needPerson") or {}).get("reason")
    if person in ("accept", "unverifiableCriterion", "personChecklistItem"):
        return "ready"
    raise Unfit(f"The engine answers {sorted(kinds)} to a conflict round with nothing to do.")


def no_change_asked(gh, cfg, decision, ran, write=False):
    """What follows a fix round of the NexKit pull request of `decision` that carried writers'
    plain comments and whose agent job found that the comments ask for no change, before setup
    and any fix agent (`change_check`) or from the fix agent's own result that changed no files,
    as the engine decides it from the stored state alone. The
    result is the pending fix run's, with `noChangeAsked` (protocol 1.7), and what the check
    spent, from the runner's result `ran` (`run.json`, or None). The round counts no automatic
    fix round, and the engine drops the change of requirements that it carried. The word is:
    `merge` when the engine answers with an `accept` action, `review` when it starts the checks
    on this head, `round` when it starts a conflict round, `carry` when it starts a fix round
    that carries a later change (`requirementsChanged.carrying` is set again), `ready` when a
    person accepts the pull request (`accept`, `unverifiableCriterion` or
    `personChecklistItem`), and `waits` for any other need of a person or for no action, such
    as under a hold. The result's id holds the pull request, its head and the run
    (`_run_event_id`), so a second end of the same job is dropped. `Refused` propagates, as it
    does when the stored state holds no pending fix run. With `write`, which only a run of the
    item's group passes, the answer is stored (`decide`)."""
    number, pr = decision["issue"], decision["pr"]
    version = str(decision.get("head") or pr)
    result = {**spent(ran), "changeVersion": version, "output": None, "noChangeAsked": True}
    fields = {"changeVersion": version, "result": result}
    name = f"nochange-{pr}-{version}-{_run_event_id()}"
    event = _event("actionFinished", number, None, name, **fields)
    state, actions = decide(
        gh, cfg, number, event, pull=pr, action=("runAgent", "fix"), write=write
    )
    kinds = {a["kind"]: a for a in actions}
    person = (kinds.get("needPerson") or {}).get("reason")
    if "accept" in kinds:
        return "merge"
    if "runChecks" in kinds:
        return "review"
    if (kinds.get("runAgent") or {}).get("stage") == "fix":
        carrying = ((state or {}).get("requirementsChanged") or {}).get("carrying")
        return "carry" if carrying else "round"
    if person in ("accept", "unverifiableCriterion", "personChecklistItem"):
        return "ready"
    return "waits"


def plan_no_change_asked(gh, cfg, decision, ran, write=False):
    """What follows a plan run of work item `decision["issue"]` that autopilot started only for
    collaborators' plain comments after the latest plan, and whose agent job found, before triage
    and any plan agent, that the comments ask for no change (`change_check`), as the engine
    decides it from the stored state alone. The result is the pending plan run's, with
    `noChangeAsked` (protocol 1.7), and what the check spent, from the runner's result `ran` (or
    None). The engine takes the stored plan again, with no new plan comment. The word is: `go`
    when it starts the implement round (autopilot's next sweep starts `/nexkit go`), `plan` when
    it plans again, `split` when the item is a split that waits on its parts, `close` when it
    closes the item, and `waits` for any other need of a person or for no action. The event's id
    holds the run (`_run_event_id`), so a second end of the same job is dropped. `Refused`
    propagates, as it does when the stored state holds no pending plan run, and `Unfit` when the
    engine took the result for nothing. With `write`, which only a run of the item's group
    passes, the answer is stored (`decide`)."""
    if cfg is None:
        raise Unread(NO_CONFIG)
    number = decision["issue"]
    version = _plan_version(gh, cfg, number)
    result = {**spent(ran), "changeVersion": version, "output": None, "noChangeAsked": True}
    event = _event(
        "actionFinished",
        number,
        None,
        f"nochange-{number}-{_run_event_id()}",
        changeVersion=version,
        result=result,
    )
    state, actions, changed = decide(
        gh, cfg, number, event, action=("runAgent", "plan"), write=write, with_changed=True
    )
    if not changed:
        raise Unfit("The item has no plan run that this result answers.")
    kinds = {action["kind"]: action for action in actions}
    stage = (kinds.get("runAgent") or {}).get("stage")
    if stage == "implement":
        return "go"
    if stage == "plan":
        return "plan"
    if "close" in kinds:
        return "close"
    if (state or {}).get("state") == "split":
        return "split"
    return "waits"


def not_run(gh, cfg, number, pull, write=False):
    """What follows the agent run that the stored state of work item `number` holds as pending
    with no `started` mark, once a sweep found that no run will carry it out
    (`autopilot._unrun`), as the engine decides it: the result is that run's, with `notRun`
    (protocol 1.2). Returns None when the stored state holds no such run, and otherwise
    (word, action, state), `action` being the run that was let go and `state` the state after the
    answer. `word` is `merge` when the engine answers with an `accept` action, which `merge.auto`
    and a review of this head that approved it lead to, `round` when it starts a conflict
    round, `ready` when a person accepts the pull request (`accept`, `unverifiableCriterion`,
    `personChecklistItem` or `acceptRefused`) or when the item is held and the engine answers
    nothing, and `waits` for any other need of a person, such as a `failed` item, which the
    lost action's own command carries on. The engine never answers a conflict round with
    checks, and the host's conflict policy is never `redo` here, so any other answer raises
    `Refused`, as it does when the engine refuses the result. The event is a function of the
    stored state, since the run is the first pending one that has not started, which
    `pending_id` cannot tell. Its id holds the action's, so a second end of the same action is
    dropped. With `write`, which only a run of the item's group passes, the answer is stored
    (`decide_all`). `pull` is the item's pull request, or None."""
    found = []

    def events(state):
        found[:] = [
            a
            for a in (state or {}).get("pending") or []
            if a["kind"] == "runAgent" and not a.get("started")
        ][:1]
        if not found:
            return []
        action = found[0]
        version = action.get("changeVersion")
        result = {**AGENT, "changeVersion": version, "output": None, "notRun": True}
        fields = {"action": action["id"], "changeVersion": version, "result": result}
        return [_event("actionFinished", number, None, f"notrun-{number}-{action['id']}", **fields)]

    state, answers = decide_all(gh, cfg, number, events, pull=pull, write=write)
    if not found:
        return None
    kinds = _answered(answers)
    person = (kinds.get("needPerson") or {}).get("reason")
    if "accept" in kinds:
        word = "merge"
    elif (kinds.get("runAgent") or {}).get("stage") == "fix":
        word = "round"
    elif person in ("accept", "unverifiableCriterion", "personChecklistItem", "acceptRefused"):
        word = "ready"
    elif person:
        word = "waits"
    elif not kinds:
        word = "ready"
    else:
        raise Unfit(f"The engine answers {sorted(kinds)} to a run that never started.")
    return word, found[0], state


def step_lost(gh, cfg, number, now):
    """The answer to a `step` run that GitHub never started, twice in a row, which a sweep sent
    to start the agent run that the stored state of work item `number` holds as pending with no
    `started` mark, as the engine decides it: that run is lost, with no wait to start it again
    (`lostWaits` is empty), so the item fails and waits for a person with the reason `outage`.
    Returns None when the item has no state comment, since only a run in its group posts the
    first one (`store_created`), or when its stored state holds no such run. Otherwise returns
    (action, state): the run that was let go and the state after the answer, which is stored
    with `item_state.apply` (`decide_all` with `write`). The sending job calls it from outside
    the item's group, as nothing runs in the group during an outage. The write is the usual
    conditional one, but GitHub has no compare-and-set, so a run of the group that writes at the
    same moment may race with it. The event's id holds the action's, so the same loss, told
    twice, is dropped.
    Raises `Refused` with no `cfg`, before it reads anything. A GitHub error reaches the
    caller."""
    if cfg is None:
        raise Unread(NO_CONFIG)
    comment, doc = stored(gh, cfg, number)
    if comment is None or not any(
        autopilot._unstarted_run(a) for a in (doc or {}).get("pending") or []
    ):
        return None
    found = []

    def events(state):
        pending = (state or {}).get("pending") or []
        found[:] = [a for a in pending if autopilot._unstarted_run(a)][:1]
        if not found:
            return []
        action = found[0]
        version = action.get("changeVersion")
        fields = {
            "action": action["id"],
            "changeVersion": version,
            "tokens": None,
            "seconds": None,
        }
        name = f"step-lost-{number}-{action['id']}"
        return [_event("actionLost", number, usage.iso(now), name, **fields)]

    found_policies = {**policies(cfg), "lostWaits": []}
    state, _ = decide_all(gh, cfg, number, events, found_policies=found_policies, write=True)
    return (found[0], state) if found else None


# -- a stage that stops at a usage limit or on a transient error, and its resume ------------

# The stage that a resume record's command runs again.
RESUMED = {"plan": "plan", "go": "implement", "fix": "fix", "review": "review"}


def _stage_version(decision):
    """The version of the change that the stage of `decision` runs on: a fix round's pull
    request head, or None for a plan and an implement round, which have no change yet."""
    pr = decision.get("pr")
    return str(decision.get("head") or pr) if pr else None


def _hold_events(number, label):
    """The `held` event of a label that holds the item, if any, with the label's name as its
    reason. Its id holds the run, because the engine drops an event whose id is among its last
    twenty: a hold of a later round, after the label went and came again, is a new event and not a
    repeat of the earlier one."""
    if not label:
        return []
    return [_event("held", number, None, f"held-{number}-{_run_event_id()}", reason=str(label))]


def _hold_row(number, label, *rest):
    """The events of a stop or a tick, as a function of the stored document: `held` first only
    while the state decided on is not held already, since the engine ignores a second hold."""

    def row(state):
        held = [] if (state or {}).get("hold") else _hold_events(number, label)
        return [*held, *rest]

    return row


@_failing_on_github()
def stage_limited(gh, cfg, decision, reset, label=None, write=False):
    """Until when the run of `decision`, a plan, implement or fix stage whose agent stopped at
    the usage limit, waits to run again as the engine decides it (`report.pause`), or None
    when it leaves the run to a person. `reset` is the time the host gives, or None when it
    does not resume the run, and `label` the label that holds the issue, if any. It decides on
    the stored state alone, on its pending agent run, and sends `held` first only when the
    state is not held. With `write`, which the `report` of the item's group passes, the answer
    is stored (`decide_all`). A `report` that runs again in the same run, after it stored the stop
    (`_ran_here`), sends nothing and gives the stored answer: the `until` of the pending wait, or
    None for a person; `MOVED_ON` when a later event came after this run's. A GitHub error while
    the state is read raises that `GitHubError`, so that `report` fails on it
    (`_failing_on_github`); only a state that cannot be read or does not fit raises `Refused`."""
    number = decision["issue"]
    doc = stored_or_unread(gh, cfg, number)[1] if cfg is not None else None
    here = _ran_here(doc)
    if here is False:
        return MOVED_ON
    if here:
        found = {action["kind"]: action for action in _stored_actions(doc)}
        if "wait" in found:
            return found["wait"]["until"]
        if (found.get("needPerson") or {}).get("reason") == "failed":
            return None
        raise Unfit(f"The engine answers {sorted(found)} after a usage limit, which it cannot do.")
    version = _stage_version(decision)
    message = "The agent stopped at its usage limit."
    limit = {"message": message, "reset": _time(reset)}
    result = {**AGENT, "changeVersion": version, "output": None, "limit": limit}
    fields = {"changeVersion": version, "result": result}
    finished = _event("actionFinished", number, None, _run_event_id(), **fields)
    _, answers = decide_all(
        gh,
        cfg,
        number,
        _hold_row(number, label, finished),
        pull=decision.get("pr"),
        action=("runAgent", decision["action"]),
        write=write,
    )
    kinds = {action["kind"]: action for _, actions in answers for action in actions}
    if "wait" in kinds:
        return kinds["wait"]["until"]
    if (kinds.get("needPerson") or {}).get("reason") == "failed":
        return None
    raise Unfit(f"The engine answers {sorted(kinds)} after a usage limit, which it cannot do.")


@_failing_on_github()
def stage_transient(
    gh, cfg, decision, now, error, label=None, write=False, behind=None, setup=False, seen=None
):
    """What follows the transient stop of the agent of `decision`, a plan, implement or fix
    stage, or of its publish, which goes as the same stop, at `now` (`report._retry`), as the
    engine decides it: `("now", count)` to run it
    again at once, `("later", until, count)` after the next wait of `retry.wait_minutes`, or
    `("failed",)` for a person after the last. `count` is the number of the run again, counted
    from the stored `again.transient`. It decides on the stored state alone, on its pending
    agent run, and sends `held` first only when the state is not held. With `write`, which the
    `report` of the item's group passes, the answer is stored (`decide_all`). Raises
    `Refused`.

    `setup` marks a fix run that stopped in its `setup` command. With it, `behind`, when given,
    is `{"conflicts": bool}` for a head that GitHub shows behind its base branch: it is sent
    first as an observation of the head, and the engine may answer an update of the branch
    instead of a run again (`setup_updated` carries it out). The answer is then `("update",)`.
    Without `behind`, nothing is observed, which is a head that is not behind. When the engine
    starts no update, `seen`, a dict, gets its `updateWithheld`, the reason it names (`conflicts`,
    `conflictPolicy`, `updatesUsedUp`, `hold`, `ranAgain` or `noRetry`), which the round's comment
    words (`report._not_updated`). It stays unset when the update starts, when the head is not
    observed behind, and on a run again in the same run, which sends nothing.

    A `report` that runs again in the same run, after it stored the stop (`_ran_here`), sends
    nothing and gives the answer that the stored state holds: `("update",)` while an update of the
    branch is pending, `UPDATED` once this run's update result is stored too (`setup_updated`
    then gives the answer after it), otherwise the answer of the pending wait or run, or
    `("failed",)`. It gives `MOVED_ON` when a later event came after this run's. A GitHub error
    while the state is read raises that `GitHubError`, so that `report` fails on it
    (`_failing_on_github`); only a state that cannot be read or does not fit raises `Refused`."""
    number = decision["issue"]
    doc = stored_or_unread(gh, cfg, number)[1] if cfg is not None else None
    here = _ran_here(doc)
    if here is False:
        return MOVED_ON
    if here:
        found = _stored_actions(doc)
        if any(action["kind"] == "updateChange" for action in found):
            return ("update",)
        if decision.get("pr") and _setup_update_name(decision) in doc["recentEvents"]:
            return UPDATED
        return _transient_answer(doc, found, decision["action"])
    version = _stage_version(decision)
    result = {**AGENT, "changeVersion": version, "output": None, "transient": True}
    result["error"] = str(error)
    if setup:
        result["setup"] = True
    fields = {"changeVersion": version, "result": result}
    finished = _event("actionFinished", number, usage.iso(now), _run_event_id(), **fields)
    rows = [finished]
    if behind is not None:
        pr = decision["pr"]
        observed = {"changeId": str(pr), "version": version, "conflicts": bool(behind["conflicts"])}
        observed.update(merged=False, empty=False, behind=True)
        name = f"setup-{pr}-{version}-{_run_event_id()}"
        rows.insert(0, _event("changeObserved", number, usage.iso(now), name, **observed))
    state, answers = decide_all(
        gh,
        cfg,
        number,
        _hold_row(number, label, *rows),
        pull=decision.get("pr"),
        action=("runAgent", decision["action"]),
        write=write,
        seen=seen,
    )
    actions = [action for _, found in answers for action in found]
    if any(action["kind"] == "updateChange" for action in actions):
        return ("update",)
    return _transient_answer(state, actions, decision["action"])


def _setup_update_name(decision):
    """The id of the event that this run's update of the branch of the fix round of `decision`
    sends (`setup_updated`)."""
    return f"setup-update-{decision['pr']}-{_stage_version(decision)}-{_run_event_id()}"


@_failing_on_github()
def setup_updated(gh, cfg, decision, head, why=None, write=False):
    """What follows the update of the branch of the fix round of `decision`, which the engine
    asked for after the round's `setup` stopped on a head behind its base (`stage_transient`
    answered `("update",)`), as it decides it (`report._setup_update`): `head` is the pull
    request's new head, or `why` GitHub's refusal, or the words that the head did not move, with
    `head` None. The result answers the `updateChange` that the stored state holds as pending,
    with its id and change version, under an event id that holds the run's id, so that a second
    command on the same head is not taken for the first. The answer is `("now", count)` for the
    fix to run again on the new head at once, `("later", until, count)` or `("failed",)` after a
    refusal, as `stage_transient` says. It decides on the stored state alone. `write` stores the
    answer (`decide_all`). A `report` that runs again in the same run, once the stored state holds
    this run's update result, sends nothing and gives the answer that state holds, or `MOVED_ON`
    when a later event came after this run's (`_ran_here`). A GitHub error while the state is read
    raises that `GitHubError`, so that `report` fails on it (`_failing_on_github`). Otherwise
    raises `Refused`, also when the stored state holds no pending `updateChange`, and then stores
    nothing."""
    number, pr = decision["issue"], decision["pr"]
    name = _setup_update_name(decision)
    doc = stored_or_unread(gh, cfg, number)[1] if cfg is not None else None
    here = _ran_here(doc)
    if here is False:
        return MOVED_ON
    if here and name in doc["recentEvents"]:
        return _transient_answer(doc, _stored_actions(doc), "fix")

    def row(state):
        pending = _pending_action(state, "updateChange")
        if why is None:
            moved = {"changeId": str(pr), "version": str(head), "conflicts": False}
            moved.update(merged=False, empty=False)
            result = {"change": {"id": str(pr), "version": str(head)}, "refused": None}
            result["observed"] = moved
        else:
            result = {"change": None, "refused": str(why), "observed": None}
        fields = {
            "action": pending["id"],
            "changeVersion": pending.get("changeVersion"),
            "result": result,
        }
        return [_event("actionFinished", number, None, name, **fields)]

    state, answers = decide_all(gh, cfg, number, row, pull=pr, write=write)
    actions = [action for _, found in answers for action in found]
    return _transient_answer(state, actions, "fix")


def stage_untrusted(gh, cfg, decision, text, write=False):
    """The state after an untrusted edit stopped the implement or fix round of `decision`
    before its agent started (`report._untrusted_stop`), as the engine decides it: `failed`,
    with attention `untrusted` and `text` as its words, and an automatic fix round's count
    given back. The host sends the stop as an `untrusted` result of the round's pending agent
    run, since only it sees who edited the issue. It decides on the stored state alone. With
    `write`, which the `report` of the item's group passes, the answer is stored
    (`decide`). Raises `Refused` for any other answer, for an item with no state to decide on,
    and with no configuration, before anything is read or written."""
    number = decision["issue"]
    version = _stage_version(decision)
    result = {**AGENT, "changeVersion": version, "output": None, "untrusted": True}
    result["error"] = str(text or "") or None
    fields = {"changeVersion": version, "result": result}
    event = _event("actionFinished", number, None, _run_event_id(), **fields)
    state, _ = decide(
        gh,
        cfg,
        number,
        event,
        pull=decision.get("pr"),
        action=("runAgent", decision["action"]),
        write=write,
    )
    if state["state"] != "failed" or (state["attention"] or {}).get("reason") != "untrusted":
        raise Unfit(f"The engine answers {state['state']} to an untrusted stop of a round.")
    return state


def _transient_answer(state, actions, stage):
    """What the engine answers after the transient stop of `stage`'s agent, from the `state`
    and `actions` it gave: `("now", count)`, `("later", until, count)` or `("failed",)` as
    `stage_transient` says. Raises `Refused`."""
    kinds = {action["kind"]: action for action in actions}
    count = (state.get("again") or {}).get("transient")
    if (kinds.get("runAgent") or {}).get("stage") == stage and count:
        return "now", count
    # A review that runs again asks for its checks first (`Again.run_again`).
    if stage == "review" and "runChecks" in kinds and count:
        return "now", count
    if "wait" in kinds and count:
        return "later", kinds["wait"]["until"], count
    # An implement round on an item with no change ends in `roundFailed`.
    if (kinds.get("needPerson") or {}).get("reason") in ("failed", "roundFailed"):
        return ("failed",)
    raise Unfit(f"The engine answers {sorted(kinds)} after a transient stop, which it cannot do.")


def _pull_item(gh, number):
    """(item, pull) of a run that paused on `number`, which is a pull request when its fix round
    or review ran on it: the issue of a NexKit pull request of this repository, which holds
    the state, and the pull request, or `number` itself and None for an issue and for any other
    pull request, as `route.work_item` keys the queue. Raises `Refused` when GitHub cannot be
    read."""
    from .route import issue_from_branch

    try:
        if "pull_request" not in gh.issue(number):
            return number, None
        head = gh.pull(number).get("head") or {}
    except GitHubError as error:
        raise Unread(f"GitHub could not be read for #{number}: {error}") from error
    issue = issue_from_branch(head.get("ref"))
    if issue is not None and (head.get("repo") or {}).get("full_name") == gh.repository:
        return issue, number
    return number, None


def resumes(gh, cfg, run, number, now, label=None, write=False):
    """Whether the engine runs again the command of the resume record of `run`, which `number`
    paused at a limit or which waits to run again after a transient error, at `now`
    (`maintain.resume_one`): True to start it, which a hold on the issue, the `label`, does
    not stop. With `write`, which the `step` run of the item's group passes, the answer is
    stored and the wait is gone from the stored document (`decide_all`); the `resume` run
    only previews it. It decides on the stored state alone: the tick names the wait that the
    record's `for` names (`githubLimit`, `usageLimit`), or for a record with none, written before
    records named their limit, its `usageLimit` or `time` wait, and `held` goes first only when
    the state is not held. A run paused on a NexKit pull request of this repository (`number` is
    the pull request) is decided on the state of its issue (`_pull_item`). Raises `Refused` with
    no `cfg`, before it reads anything, and for a command that NexKit never writes."""
    if cfg is None:
        raise Unread("The configuration did not load, so there is no state to resume on.")
    resume = run["resume"]
    command = str(resume.get("command") or "")
    if command not in RESUMED:
        raise Unfit(f"NexKit writes no resume of the command `{command}`.")
    stage = RESUMED[command]
    target = str(resume.get("number") or number)
    retry = resume.get("retry")
    retry = retry if isinstance(retry, int) and not isinstance(retry, bool) else 0
    # A record names its limit in `for`; one written before that did is a transient error's
    # retry or the usage limit's.
    kind = pauses.known(resume.get("for")) or ("time" if retry else "usageLimit")
    # A fix round and a review run on their pull request.
    pull = int(target) if stage in ("fix", "review") and target.isdigit() else None
    item = number
    if pull is not None and pull == number:
        item, pull = _pull_item(gh, number)
    # The id names this wait by its resume time: the engine ignores an id that it still holds
    # among its last events, and one issue resumes more than once.
    tick = _event("tick", item, usage.iso(now), f"resume-{number}-{resume.get('at')}", wait="w1.1")
    _, answers = decide_all(
        gh, cfg, item, _hold_row(item, label, tick), pull=pull, wait=kind, write=write
    )
    if any(
        action["kind"] in ("runAgent", "runChecks") for _, actions in answers for action in actions
    ):
        return True
    raise Unfit("The engine starts nothing at a resume, which the host cannot do.")


# -- a command that autopilot started again after it was lost -------------------------------


def _pending_of(doc, stage):
    """The action of `doc`'s outbox that a lost command of `stage` was running, or None: its
    `runAgent`, and for a review also `runChecks`, since a review runs its checks first. With
    none of those, the one run that the outbox holds, whatever its stage: the host starts a round
    of a pull request again as a review or a fix, whichever stage the round's comment shows.
    A lost `/nexkit go` that published its pull request holds only `runChecks`, which `lost_again`
    then starts as `/nexkit review` on that pull request."""
    found = [one for one in doc.get("pending") or [] if one["kind"] in ("runAgent", "runChecks")]
    for one in found:
        if one["kind"] == "runAgent" and one.get("stage") == stage:
            return one
        if one["kind"] == "runChecks" and stage == "review":
            return one
    return found[0] if len(found) == 1 else None


def _published_pull(gh, doc, pending):
    """The number of the open pull request that a lost `/nexkit go` published, or None: the
    stored state waits for the checks of that pull request (`pending` is a `runChecks`, which
    `publish` stores with the round's pull request), and the pull request is open."""
    if pending is None or pending["kind"] != "runChecks":
        return None
    found = str((doc.get("change") or {}).get("id") or "")
    if not found.isdigit() or gh.pull(int(found)).get("state") != "open":
        return None
    return int(found)


def _replaced_reason(gh, number):
    """(reason, fields) of the plan that replaced a lost `/nexkit go`: who changed the issue
    after its latest plan, when its title or text was the newest change, else the general
    reason that collaborators commented (`lost_again`). `fields` hold the link to the issue, or
    the `auto` kinds that mark the plan as one that only comments started (`_PlanView.only_said`)
    when no edit of any kind came after the plan."""
    reason = "collaborators commented after the plan"
    comments = gh.comments(number)
    plan = latest_plan(comments)
    rewritten = autopilot.plan_edit(gh, comments)
    if rewritten and not (plan and plan["id"] > rewritten["comment"]["id"]):
        plan = rewritten["comment"]
    else:
        rewritten = None
    if plan:
        edits = autopilot.changed_after(gh, number, comments, plan)
        if rewritten:
            edits = sorted([*edits, rewritten], key=lambda change: usage.parse_iso(change["at"]))
        said = autopilot._commented_after(comments, plan)
        edit = _newer_edit(said, edits)
        if edit:
            return edit_reason(edit, gh), {"cause": _change_link(gh, number, edit)}
        if said and not edits:
            return reason, {"auto": f"{autopilot.AUTO},{COMMENTED}"}
    return reason, {}


def lost_again(
    gh,
    cfg,
    issue,
    record,
    now,
    what,
    fields,
    extra=None,
    person=False,
    label=None,
    write=False,
    limit=None,
):
    """The step for a command whose run GitHub never started, or that ended without a report
    (`autopilot._again`, `_reportless`, `_handed_on`), as the engine decides it, or None for a
    person's command whose comment already shows its end. `what` says which loss it is, `fields`
    the command's start, `record` autopilot's record of its last start, or {} when none counts,
    and `extra` what the step carries besides. With `person`, the command is a person's, which
    waits for them. With `write`, which the `step` run of the item's group passes, the answer is
    stored (`decide_all`). Raises `Refused` with no `cfg`, before it reads anything, and for an
    item with no state to decide on.

    It decides on the stored state alone, and counts the losses from its `again.lost`, never
    from autopilot's record. A stored state that holds the command's pending action, a `runAgent`
    of its stage or `runChecks` for a review, gets `actionLost` at the time of the last start,
    as the engine measures a wait from the loss, and then the tick of its wait when that wait is
    due already, both as one write. A stored state with no pending run
    of the command, a `time` or limit wait (`pauses.PAUSES`) and no attention that asks for a
    person, as after a loss that it counted or a transient error or limit that it waited out,
    gets only the tick of that wait once it is due, and before then the step says when autopilot
    starts the command again and nothing is sent. Its tick has the id
    `lost-wait-tick-<n>-<until>`, counted loss or not, since the engine takes an id once and the
    wait's end is its own. The run that the loss answers is the command's own, or the only run
    that the state holds. A review that a branch update started, whose update the state still
    holds as pending, since only that review stores its result, gets the update's result first,
    with the pull request's head now (`lost-updated-<pull>-<old head>`), so that the loss answers
    the checks of the new head, and the review that starts again finds the update stored. A
    stored state that holds none of these carries out its attention: an `outage` waits for a
    person. A lost `/nexkit go` whose stored state holds only a pending plan
    `runAgent` was replaced by a plan: a person's comment before the engine's own go began made
    the engine plan again (`on_commented`). The step then starts `/nexkit plan` ("collaborators
    commented after the plan"), counts no loss and sends nothing. A lost `/nexkit go` whose
    stored state holds only a pending `runChecks` for an open pull request, which its round
    published (`_published_pull`), goes on as `/nexkit review` on that pull request, since
    `route` refuses `/nexkit go` on an issue whose pull request is open; the loss is counted and
    the start limited as for a lost review. The ids hold the id of the pending action that the loss
    ends: `lost-<n>-<action id>` and `lost-tick-<n>-<action id>`, so that the sweep's preview and
    the step run send the same ones. The engine never gives an action id twice, so a loss after
    work ended, when the count started again, is no repeat of an earlier one. A review that only a
    branch update started is named after the update's id.

    With `limit`, an aware time, a GitHub rate limit stopped the run's report and resets then
    (`autopilot._rate_limit`). The `actionLost` then carries `limit`, with `for` `githubLimit`, so
    the engine stores a `githubLimit` wait until the reset, counting no loss and keeping a
    person's command theirs, and its tick follows
    once that wait ends (`lost-limit-<n>-<reset>` and `lost-limit-tick-<n>-<reset>`: a limit
    counts no loss and may leave the same run pending, so the usual ids would match a later loss
    of that run that the engine then ignores). A wait still to come gives the step `pause`, built
    from the wait that the engine stored (`until`, `for`), which `autopilot.pause_limited` shows
    as a paused run that resumes at the reset, and a wait that ended starts the command at once.
    A person's `/nexkit go` that published its pull request goes on as a review as well, and so
    does a `/nexkit fix` that pushed its commit, whose checks the stored state still waits for,
    since `route` refuses a fix while the item waits for them, since its start again is no longer
    left to them. A stored state with no pending run to lose ignores `limit` and decides as above.
    The host gives the engine the waits of this loss (`lostWaits`): all of autopilot's, only the
    first for a start that may run only once more (the record's `once`), none for a person's
    command, so that both wait for a person. The agent's tokens are not sent."""
    if cfg is None:
        raise Unread("The configuration did not load, so there is no state to decide a loss on.")
    extra = extra or {}
    command = str(fields["command"])
    if command not in RESUMED:
        raise Unfit(f"NexKit writes no start of the command `{command}`.")
    number, shown = issue["number"], f"`/nexkit {command}`"
    # The pull request that the command runs on; a start that names the issue itself has none.
    target = int(fields["target"]) if str(fields["target"]).isdigit() else number
    pull = target if command in ("fix", "review") and target != number else None
    stage = RESUMED[command]
    doc = stored(gh, cfg, number)[1]
    if doc is None:
        raise Unfit("The item has no state to decide on.")
    pending = _pending_of(doc, stage)
    published = None
    if (command == "go" and (limit or not person)) or (command == "fix" and limit):
        published = _published_pull(gh, doc, pending)
    if published is not None:
        # The round published its pull request and only its report was lost: `route` refuses a
        # `/nexkit go` on an issue whose pull request is open, and a `/nexkit fix` of an item
        # that waits for the checks of the commit that it pushed, so the lost round goes on as a
        # review of that pull request, which carries out the checks that the stored state still
        # waits for.
        command, stage, pull, shown = "review", "review", published, "`/nexkit review`"
        fields = {**fields, "command": command, "target": pull}
        pending = _pending_of(doc, stage)
    if pending is None:
        # A rate limit stopped a run that the stored state does not hold: nothing to wait for.
        limit = None
    waits = [int(wait.total_seconds() // 60) for wait in autopilot.AGAIN]
    waits = [] if person else waits[:1] if record.get("once") else waits
    found = {**policies(cfg), "lostWaits": waits}
    options = {"pull": pull, "found_policies": found, "write": write}
    at = _time(record.get("at")) or usage.iso(now)
    if stage == "implement" and pending and pending["kind"] == "runAgent":
        if pending.get("stage") == "plan":
            # A person's comment replaced the engine's own go with a plan (`on_commented`): the
            # lost go is not counted, and autopilot starts the plan that the stored state holds,
            # as `_lost_attention` carries out the attention that it holds. The engine decided
            # that plan when it stored it, so it is not asked again.
            reason, cause = _replaced_reason(gh, number)
            return _stored_step(
                issue,
                "start",
                reason,
                command="plan",
                target=number,
                note="",
                basis=fields.get("basis"),
                remember={},
                **{**cause, **(extra or {})},
            )
    action = (pending["kind"], pending.get("stage")) if pending else None
    again = doc.get("again") or {}
    wait = next((w for w in doc.get("waits") or [] if w["for"] in ("time", *pauses.PAUSES)), None)
    rest = (extra, person, label, pull)
    updating = None
    if pending is None and pull is not None and stage == "review":
        # The review that a branch update starts stores the update's result (`command`,
        # `_branch_updated`), and the one that was lost never did: the stored state still holds
        # the update, which the new head, that the review would check, ends.
        updating = next((a for a in doc.get("pending") or [] if a["kind"] == "updateChange"), None)
    if pending is not None or updating is not None:
        tries = again.get("lost", 0)
        head = gh.pull(pull)["head"]["sha"] if updating else None
        # The events of the row that was read last, and how many of them were answered.
        sent = [0, []]
        # The action that the row found for the stage, which names a loss that `action` does not.
        sent_asked = [None]

        def row(state):
            asked = _pending_of(state or {}, stage)
            sent_asked[:] = [asked]
            both = (state or {}).get("pending") or []
            old = next((a for a in both if a["kind"] == "updateChange"), None)
            updated = []
            if asked is None and old is not None and head is not None:
                # `lost-updated-<pull>-<old head>` is one update, whoever stores it first.
                version = old["changeVersion"]
                result = {
                    "change": {"id": str(pull), "version": head},
                    "refused": None,
                    "observed": {
                        "changeId": str(pull),
                        "version": head,
                        "conflicts": False,
                        "merged": False,
                        "empty": False,
                    },
                }
                name = f"lost-updated-{pull}-{version}"
                updated = [
                    _event(
                        "actionFinished",
                        number,
                        None,
                        name,
                        action=old["id"],
                        changeVersion=version,
                        result=result,
                    )
                ]
            version = head if updated else (asked or pending or {}).get("changeVersion")
            if limit:
                reset = usage.iso(limit)
                lost_id, name = f"lost-limit-{number}-{reset}", f"lost-limit-tick-{number}-{reset}"
                found_limit = {"limit": {"reset": reset, "for": "githubLimit"}}
            else:
                # The id of the action that the loss ends, which the engine never gives twice,
                # so a later loss, after work ended and the count started again, has its own.
                ref = (old if updated else asked or pending or updating)["id"]
                lost_id, name = f"lost-{number}-{ref}", f"lost-tick-{number}-{ref}"
                found_limit = {}
            lost = _event(
                "actionLost",
                number,
                at,
                lost_id,
                changeVersion=version,
                tokens=None,
                seconds=None,
                **found_limit,
            )
            tick = _event("tick", number, usage.iso(now), name, wait="w1.1")
            held = [] if (state or {}).get("hold") else _hold_events(number, label)
            sent[:] = [0, [*held, *updated, lost, tick]]
            return sent[1]

        def names(rows):
            # An update's result names the update, and the loss then the checks of the new head.
            ended = any(one["id"].startswith("lost-updated-") for one in rows)
            kind = ("runChecks", None) if ended else action
            found = sent_asked[0]
            if kind is None and found is not None:
                kind = (found["kind"], found.get("stage"))
            return [
                None
                if one["id"].startswith("lost-updated-")
                else kind
                if one["kind"] == "actionLost"
                else None
                for one in rows
            ]

        def due(acts):
            # A wait that has ended goes on to its tick; any other answer ends the row, but that
            # of an update's result, which only leaves the checks of the new head to be lost.
            sent[0] += 1
            if sent[1][sent[0] - 1]["id"].startswith("lost-updated-"):
                return False
            return bool(acts) and not any(
                a["kind"] == "wait" and autopilot.parse_iso(a["until"]) <= now for a in acts
            )

        kind = "githubLimit" if limit else "time"
        kept = decide_all(gh, cfg, number, row, action=names, wait=kind, until=due, **options)
    elif wait is not None and (again.get("lost") or not doc.get("attention")):
        # A stored wait with no run to lose: the loss counted, or another step of the engine
        # (a transient error, a usage limit) stored the wait that the lost run left behind.
        counted = bool(again.get("lost"))
        tries = again["lost"] - 1 if counted else 0
        if autopilot.parse_iso(wait["until"]) > now:
            return _lost_waits(
                issue, shown, what, autopilot.parse_iso(wait["until"]), extra, counted
            )
        name = f"lost-wait-tick-{number}-{wait['until']}"
        tick = _event("tick", number, usage.iso(now), name, wait="w1.1")
        kept = decide_all(
            gh, cfg, number, _hold_row(number, label, tick), wait=wait["for"], **options
        )
    else:
        # The stored state holds nothing to send: it carries out what it holds.
        actions = _held(doc)
        if any(one["kind"] in ("runAgent", "runChecks") for one in actions):
            raise Unfit(f"The item's stored state holds no pending run of {shown}.")
        return _lost_attention(issue, actions, again.get("lost", 0), what, record, *rest)
    state, answers = kept
    actions = [item for _, found_actions in answers for item in found_actions]
    late = [
        one for one in actions if one["kind"] == "wait" and autopilot.parse_iso(one["until"]) > now
    ]
    if late:
        # A wait with a row in the table of limits is shown as a paused run, from the wait that
        # the engine stored: the host decides no pause itself.
        stored_wait = next((w for w in state.get("waits") or [] if w["id"] == late[0]["wait"]), {})
        key = pauses.known(stored_wait.get("for"))
        if key:
            return _limit_waits(issue, fields, person, shown, stored_wait, key, extra)
        return _lost_waits(issue, shown, what, autopilot.parse_iso(late[0]["until"]), extra)
    if any(one["kind"] in ("runAgent", "runChecks") for one in actions):
        again = state.get("again") or {}
        # The record's `once` carries on to the start that the engine asked for, whatever the
        # engine kept: it learns that an agent ran only from tokens, which the host never sends.
        once = again.get("once") or record.get("once")
        remember = {
            **fields.get("remember", {}),
            "tries": again.get("lost", 0),
            **({"once": True} if once else {}),
        }
        reason = f"{what}, so autopilot starts {shown} {'again' if tries else 'once more'}"
        if limit:
            # A limit counts no loss, so it leaves the tries as they were.
            name = pauses.PAUSES["githubLimit"].name
            reason = f"{name} stopped the run's report, so autopilot starts {shown}"
            extra = {**extra, "limited": True}
            if person:
                # A person's command runs again as theirs, as after any limit wait.
                fields = {**fields, "auto": resume_kind("githubLimit")}
        return autopilot._step(issue, "start", reason, **{**fields, "remember": remember}, **extra)
    return _lost_attention(issue, actions, tries, what, record, *rest)


def _stored_step(issue, kind, reason, **fields):
    """The step `kind` that carries out what the stored state holds, which an earlier run stored
    from the engine's answer, as `_RoundView.step` carries out an answer."""
    return autopilot._step(issue, kind, reason, **fields)


def _lost_attention(issue, actions, tries, what, record, extra, person, label, pull):
    """The step for a lost command that the engine starts no run for, as `actions` say, after
    `tries` losses counted before this one: a person is needed after an outage, the label holds
    the start back, or the engine answered something that it cannot (`Refused`)."""
    kinds = {action["kind"]: action for action in actions}
    if (kinds.get("needPerson") or {}).get("reason") == "outage":
        do = outage_do(pull)
        if person:
            if not extra:
                return None
            return autopilot._step(
                issue, "waits", autopilot.person(do, autopilot.REPORTLESS), **extra
            )
        if record.get("refused"):
            # `route` refused the start twice, which no outage explains: word its steps only.
            open_pull = record.get("open_pull")
            do = (
                autopilot.REFUSED_START_PULL_DO.format(pull=open_pull)
                if open_pull
                else autopilot.REFUSED_START_DO
            )
        if record.get("once"):
            why = f"{what}, after autopilot started it once more"
            return autopilot._step(issue, "waits", autopilot.person(do, why), **extra)
        why = (
            f"{what}, {tries + 1} times: GitHub created no job for it, or ended its run "
            "without a report, as it does while GitHub Actions has an outage"
        )
        return autopilot._step(issue, "waits", autopilot.person(do, why), **extra)
    if label:
        return autopilot._step(issue, "held", autopilot.held_reason(label), running=False)
    raise Unfit(f"The engine answers {sorted(kinds)} after a lost run, which it cannot do.")


def _limit_waits(issue, fields, person, shown, wait, key, extra):
    """The step of a command that a limit stopped, as the engine's stored `wait`, a `key` row of
    `pauses.PAUSES` that ends after the sweep's time: its run shows as paused, with the record
    that resumes `fields`' command at the wait's end (`autopilot.pause_limited`). It is
    automatic unless `person`."""
    due = autopilot.parse_iso(wait["until"])
    kinds = [k for k in str(fields.get("auto") or "").split(",") if k]
    kinds += [autopilot.AUTO] if not person and not kinds else []
    kinds += ["resume"]
    pause = {
        "command": fields["command"],
        "number": fields["target"],
        "note": fields.get("note") or "",
        "auto": ",".join(kinds),
        "at": wait["until"],
        "for": key,
    }
    reason = (
        f"{pauses.PAUSES[key].name} stopped the run's report; {shown} runs again after "
        f"{due:%H:%M} UTC"
    )
    return autopilot._step(issue, "active", reason, pause=pause, limited=True, **extra)


def _lost_waits(issue, shown, what, due, extra, counted=True):
    """The step of a lost command whose wait ends at `due`, which is after the sweep's time:
    autopilot starts the command again then. A wait that no counted loss made is one that the
    engine stored earlier, so the reason does not blame GitHub's runs."""
    reason = (
        f"{what}; autopilot starts {shown} again after {due:%H:%M} UTC, since GitHub "
        "may not start runs for a while"
        if counted
        else f"{what}; autopilot starts {shown} again after {due:%H:%M} UTC, when the wait "
        "that NexKit stored ends"
    )
    return autopilot._step(issue, "active", reason, **extra)
