# The GitHub host

This page is for people who change `nexkit/host.py` or a job of the GitHub host. After reading it, you know how GitHub carries out the engine's work: its policies and settings, and how an item's runs take and store events. [The engine's words on GitHub](github-host-words.md), [GitHub's runner](github-host-runner.md) and [Runners, policies and hosts](engine-hosts.md) hold the rest.

## Policies and settings

The GitHub host sets each policy and its own settings as follows. The first column names each one, as [What a host decides](engine-hosts.md#what-a-host-decides) does.

| Setting | GitHub |
| --- | --- |
| Plan approval (`planApproval`) | `person`; `autoWhenClean` on an issue that autopilot takes |
| Answers (`answers`) | `never`; `recommended` with `autopilot.answer` |
| Review after failing checks (`reviewAfterFailingChecks`) | `always`: one fix round takes the failures and the findings |
| Accept (`accept`) | `person`; `autoWhenPassed` with `merge.auto` |
| Fix rounds (`fixRounds`) | `fix.max_auto_rounds`: rounds a person asked for, resumed, retried and stopped rounds do not count |
| When fix rounds run out (`whenRoundsRunOut`) | `person` |
| Conflicts (`conflicts`, `conflictRounds`) | `person`; `resolve` with `conflicts.auto_resolve`, at most `conflicts.max_rounds` |
| Budgets (`budgets`) | Each stage's `stages.*.timeout_minutes` as its seconds |
| Retries (`retryWaits`) | `retry.wait_minutes` |
| Lost work (`lostWaits`) | None; on an issue that autopilot takes, the waits of `autopilot.AGAIN`, given at each loss: only the first for a start that may run only once more, none for a person's command, since the GitHub host never sends `startAgain` |
| Agents (`agents`) | `agent`, `model`, `effort` and `stages`, with the profile triage chose; plan null when there are profiles |
| Splits (`splits`, `splitParts`, `splitDepth`) | Off; on for an issue that autopilot takes, at most `autopilot.max_parts` parts and `autopilot.max_depth` levels. The `prompt` call's policies carry `splitParts` for every stage, which the plan prompt names |
| A parent's end (`parentEnd`) | `whenPartAccepted` with `close_parent_issues`, else `person`: the engine's default differs from GitHub's, where `close_parent_issues` is off by default |
| Revised splits (`reviseSplits`) | On for an item that autopilot takes, so a writer's change to an issue that autopilot split plans it again and [revises its split](github-host-splits.md). Off for a split made by hand with `/nexkit split`, which has no part that NexKit may rewrite |
| After a failure (`afterFailure`) | `person`; `replan` on an issue that autopilot takes |
| Start | On a request, and by the sweep with autopilot |
| Checklist (`checklist`) | `review.checklist` |
| No-change findings (`noChange`) | A commit on the default branch that already fixed it, and a failure of CI from outside the repository that a newer run passed since |
| Evidence and required checks | The text of its CI runs (`the CI runs`, the folder the agent job downloaded them to, and no GitHub access in the session), a *Since* text that says whether a newer run of the workflow passed on the default branch, "GitHub refused the merge" with the sentence on branch protection, and the note on result files of `RESULTS_LIMIT_TEXT` (`nexkit/context.py`). It builds them from fixed text, numbers and the runner's own folder, never from what anyone wrote. |
| Words (`words`) | `prompt_words` in `nexkit/agent.py`: the issue's and the pull request's numbers, as in "GitHub issue #5" and "pull request #6", with fixed text for the rest, such as `/nexkit go` for the approval command. It never builds a word from what anyone wrote. The values are `item` "GitHub issue #5", `itemHeading` "Issue #5", `itemKind` "issue", `itemKinds` "issues", `change` "pull request #6", `changeKind` "pull request", `source` "on GitHub", `readers` "on GitHub", `approve` "`/nexkit go`", `fixRound` "`/nexkit fix`", `commands` "`/nexkit` commands", `systemName` "NexKit", `idMark` "#" and `projectKind` "repository". |
| Workspace text (`workspace.text`) | `WORKSPACE_TEXT` in `nexkit/agent.py`, all fixed strings, never built from what anyone wrote: where the agent works, what runs the checks, a protected path, a version and its base, what each side of a conflict changed, a location's form (`locationForm`: the file and line, such as `nexkit/report.py:262`, the file alone when the finding is not about one line, or an empty string when it is about no file) and the rule to remove git's conflict markers (`conflictRule`). It sends `workspace.versionLength` 7, so its prompts show a commit as 7 characters. It sends no `workspace.reviewSees`, so its agents write tests. The values are `location` "working in a checkout of the repository", `reviewLocation` "The repository is checked out at the candidate commit.", `candidate` "the candidate commit", `instructions` "(CLAUDE.md or AGENTS.md)", `saving` "Do not commit, push or create branches. NexKit commits your working-tree changes.", `leftovers` "Leave no temporary files, logs or build output in the working tree.", `summaryUse` "the commit message", `checksOn` "run by NexKit on this exact commit", `diffHeading` "Diff against", `pipeline` "CI configuration", `pipelineFiles` "workflows", `pipelineFile` "a workflow", `protectedExample` "`.github/workflows/ci.yml`", `protectedKind` "path", `protectedKinds` "paths", `personChange` "on this branch", `fixLocation` "working in a checkout of", `earlierWork` "The branch already contains earlier work.", `mergeRule` "Do not merge the base branch or any other branch yourself. NexKit merges the base branch when the round needs it, and publishes nothing after a merge of another commit.", `versionKind` "commit", `baseKind` "base branch", `mergeInto` "into the branch, without committing it", `lastMerged` "this branch last merged it", `mergeUndo` "do not run `git merge --abort`, `git commit` or `git reset`.", `sideHistory` "`git log --merge -p -- <file>` shows the commits that each side made to a file.", `sideNote` "A commit message on one side is not an answer.", `conflictRule` "Remove every conflict marker (`<<<<<<<`, `=======`, `>>>>>>>`). A file that one side deleted and the other side changed has no markers: keep it or delete it.", `otherVersions` "Any later commits were pushed without a NexKit fix round.", `workspaceName` "this checkout" and `locationForm` "the file and line, such as `nexkit/report.py:262`, the file alone when it is not about one line, or an empty string when it is about no file". |
| What only a person changes (`workspace.protected`, `protected` in a result) | `protected_paths` of the configuration, sent as `protected`. It keeps only the paths that the configuration protects in a result's list, reads `protected` or `protected_paths` from result files and stored comments, and writes `protected_paths` in its comments' and markers' records |
| `maxParallel` and `priority` | `autopilot.max_parallel` and `autopilot.priority` |
| Usage limits (`limit`, `limited`) | `limit` and its `reset` follow `usage_limit.*`, and the reset is null when `usage_limit.resume` is off. `limited` is always empty, since a usage limit pauses only the run that met it. |
| Item budget (`budgets.item`) | None |

## Take and store events one at a time

This section covers how a run in an item's group takes its events and stores the engine's answers.

### Take an item's events

An issue's commands and its NexKit pull request's rounds share one concurrency group keyed by the
issue. The workflow's `item` job derives the key with `nexkit item` (a person's pull request is its
own item).

A newer run may replace a run that waits, so a run in the group takes every event of the item still
at its source (`host.take`): comments, reviews, hold-label changes, writers' changes of the issue and comment edits after the
state comment's cursor, oldest first, where the *Hold* row of [the table](github-host-words.md#the-engines-words-on-github)
says which hold-label changes count. Each has its stable id, so that it counts once ([Events and actions arrive
more than once](engine-duties.md#events-and-actions-arrive-more-than-once)).

A change of the title, the text or the plan comment (as `plan-edit`; with an open pull request, only one made after it opened) is sent as `textChanged`, and its author's edit of their own comment as a `commented` event of a writer, only when its editor can write now, is neither NexKit's App nor another bot, and changes more than whitespace, Markdown formatting and task-list checkbox states.

A plain comment is sent as `commented`, with the role `writer` when its author can write now, `reader` when a collaborator cannot, and `outside` otherwise. With an open pull request, only a writer's comment changes the requirements, and it gets 👀.

The text of each revision comes from GitHub's edit history. A run takes only the newest change of the title or text, and the re-plan's prompt lists each change under *Since the last plan*. An edit of the title, the text or a comment waits for the next run or the sweep. The workflow's only `edited` trigger is a person's edit of a plan comment, for `merge.auto` ([Workflow file](workflow-file.md#workflow-file)).

`nexkit route`, the first job of every run in the group, takes the events before the run's own work. It fails the run when every write loses, and the event stays for the next run.

A command whose run was replaced is answered by the run that ran. `nexkit route` carries out the answer that `take` stored for the run's own command and does not send the command to the engine again, which would be a duplicate: each command is stored as one revision.

- A command that an earlier run took starts nothing and gets no reply.
- A command whose own run a newer run replaced starts its stage in the run that ran, when that run's own event starts nothing, and gets 👀 as in its own run.
- When the run's own comment asks for the same stage on the same issue or pull request as the command it starts, the engine's refusal of that comment is not posted, since the round's comment answers both. Any other reply to the own comment is still posted.
- A run whose own event starts a stage or a `maintain` task starts nothing else, so the person posts the other command again.

### Store the first state

Before taking, the first run of an open item with no state comment stores its first state as the
App's state comment at revision 1, with no cursor, so that what came after it is taken. A closed
item stores none.

That state is the engine's answer to `created`, then to `held` when a hold label is on an issue that
autopilot takes, built from GitHub's facts alone: the title, the open issues that block the item, a
part's depth and a split that autopilot's record on an issue above it says was asked, or a person's
pull request with its head commit.

For an issue, that includes its open NexKit pull request on `nexkit/issue-<n>`, taken as the item's
change at its head commit. A person's `/nexkit fix` on that pull request then starts a fix round.

No comment on the item sets any of it. A decision on an item with no state comment decides in memory
on that first state, and nothing is stored when the engine refuses it.

### Refuse a state comment that cannot be trusted

A state comment of the App whose document the current schema refuses, or that someone other than the App changed, counts for nothing. The run stores and takes nothing for the item, warns and goes on, and the item waits for a person. Deleting the comment has the next run store the first state again. With no open NexKit pull request, a writer's `/nexkit plan` or `/nexkit go` instead replaces its text with a note that holds no marker, and stores the first state again. `/nexkit go` does so for a changed plan too, and names no plan. Autopilot waits.

### Store a decision

A decision reads the stored state document and, in the item's group, stores the engine's answer at
the next revision (`host.decide`, `host.decide_all`).

The decisions come after a plan, for a new issue's first plan, after a writer's vouch, at a merge,
with the wait for required checks and the refusals of a merge, after a blocked or failed `/nexkit
go`, after a stopped or timed-out round, at a usage limit or a transient error, when a resume comes
due, for a lost command and about a pull request's rounds (a round's end, its conflicts, the end of
a wait for a hold or the base branch, and which rounds count).

The `publish` job after a round's push, the `report` after a stage, a round or at a merge, the
`step` run, the approval's merge and the `step` that starts a due resume write them. A decision that
sends several events in a row, such as a hold and then the stop, stores one answer, the state after
the last event, at the revision it read plus one.

GitHub gives an issue no event when its blocker closes, so a state stored while a blocker was open
keeps waiting for it. The first plan of an issue therefore sends the close of each stored blocker
that no longer blocks it, named `blocker-<n>`, before its start, and stores both as one answer.

### Store a stopped `/nexkit go`'s result

The `report` of a `/nexkit go` with no pull request that stopped as blocked, or failed on an error that was neither transient nor a time-out, stores its result for every issue, whether or not autopilot takes it and whether or not it has a plan (`host.go_stopped`). A blocked round then waits for answers from `/nexkit go <answers>` or `/nexkit plan <answers>`. A failed round waits in `failed` for `/nexkit plan`. A later sweep decides on that result (`after_go`) and sends nothing again.

A round keeps the policies it started with. `take` and a person's command start the round of an issue that autopilot does not take under the policies without autopilot, so the engine never answers its questions, plans again or splits for nobody to carry it out.

### Carry out a plan's result

The plan's `report` sends the plan's result once for every item with a stored state, under the item's own policies, and stores the answer. The mention to a person and autopilot's carry-on both come from that one answer. The mention words the reason of its `needPerson`: a plan that is too large, finds no change, needs protected paths or asks questions, or a plan that autopilot's engine stops, in the words of autopilot's own wait. A clean plan waits for a writer's `/nexkit go` and mentions nobody.

The sweep and the step run (`after_plan`) carry out the stored outbox after a plan: they send the
engine only the plan's result, while the stored state still waits for that plan run and has seen
neither its result nor a comment after the plan, and the newest change after the plan that the
state has not taken: a collaborator's comment, or a writer's change of the issue, its plan comment or a comment.
The re-plan's run comment names who edited and links it.

When only collaborators' plain comments came after the plan and no edit, also for the plan that replaces a `/nexkit go` that had not begun, the step starts it with the `auto` input `autopilot,commented`. An item whose stored state holds nothing to carry out waits for a person.

### Carry out a change of requirements

The step run takes the events, stores that round and starts it as `/nexkit fix` with the `auto` input `autopilot,requirements`, and nothing counts it. The note holds the diffs of edits and the plain comments of writers since the first change it carries, each with its author, redacted, with markers inert, clipped as a fix round's note is (`host.requirements_note`). Autopilot's record names the newest author and links the change.

A change that comes after it began gets one round after it (`carry_on`), and one that came before is in its note. An automatic round carries no change: when one waits, its comment says that a change it did not carry starts a fix round next.

`report.merge_pull` takes the events before `gh.merge` and does not merge while the stored state holds `requirementsChanged`: the round ends as `carry_on` when the engine stored a person's fix round, and as `merge_refused`, with `/nexkit fix <the change>` as its step, otherwise. It sends the engine nothing: its answer to the change cancelled the accept. A take that fails only warns, and the merge decides on the stored state.

Next, `report._split_guard` asks `autopilot.split_above` for the nearest issue above the part that is being planned again or revised (`split_moving`) or that a writer changed after its plan (`_writer_changed`). It walks up only while each link is a part that autopilot filed, and only with autopilot on. It stops at the first closed issue, which holds nothing. When it names one, the round ends as `split_waiting`, with that issue's number in its comment. The merge is not made and the engine is told nothing: the pending `accept` stays, and the merge answers it later.

An issue above that cannot be read ends the round as `merge_refused`, with `/nexkit review` as its step. The sweep's step for a `split_waiting` round (`autopilot._split_wait_step`) waits for another issue while one above moves, and takes no place within `max_parallel`. Otherwise it gives a merge step, whatever the age of the round.

### Store a round's publish, checks and review

The publish job of an implement or fix round stores its agent's result and then the publish result of a commit that does not conflict, as one write right after it pushes the commit, each only while the stored state has that action pending, so that the state waits for the round's checks on the published head. The round's `report` finds it stored and sends nothing again, or stores it when the publish job could not. A conflicting commit's publish result is sent by the decision about the conflict (`host.round_published`).

GitHub shows a round's checks and its review separately, so each is stored as its own revision, and a round's end decides on the stored state alone:

- With the round's checks pending, a hold goes first while the state is not held, then the checks' result and then the review's.
- With the checks pending again, as after a usage limit or a transient stop of the review, which the engine runs again as its checks first, the new run's checks and then the review's result go, and the round is decided on them. With the review's agent pending after a run that was lost, only the review's result goes.
- With neither, the round waits for a person with that reason. The exception is a `report` run again in the same run, as after GitHub's rate limit stopped it, whose review result is already stored: it sends nothing and carries out the answer that the stored state holds.

The automatic fix rounds used, a transient review's runs again and the conflict rounds used are the stored counts. The pull request's state comment keeps no count. The round's comment shows "Starting automatic fix round X of `fix.max_auto_rounds`", with X the stored `rounds.counted` after the engine's answer. A round that the host stopped gives its count back, so the next round shows the same number.

### Count a conflict round and a branch update

A conflict round that the push run, the schedule or another item's merge dispatches is counted by its own run in the item's group, which sends the conflict through the engine, stores one more conflict round used and the pending fix round, and starts the round only when the engine answers one.

The host counts conflict rounds and branch updates only from the stored `rounds`, never from round comments. When an item's state cannot be read, the sweep, the push run and autopilot start no conflict round, say that a person decides and claim no count, and `nexkit status` does not call the rounds used up.

A conflict round whose agent job found that git already merges the base branch cleanly, and that GitHub did not report a conflict, sends the pending fix run's result with `upToDate`, named by the pull request, its head and the run, and stores the engine's answer (`host.conflict_up_to_date`). It counts no automatic fix round: the stored `rounds.counted` stays as it was. The engine gives the conflict round back, so the stored `rounds.conflicts` goes back by one, and the comments' count skips the round through `up_to_date` in its marker.

The round then carries out the answer. It does nothing when the item is ready. It merges when the engine accepts the change, which `merge.auto` leads to. It starts `/nexkit review` on the same head when the last checks and review were of another commit or did not pass. When the engine refuses the result, as when no fix run is pending, the round's comment asks for a person.

A fix round that carried only writers' plain comments, and whose change check or whose fix agent, which changed no files, found that they ask for no change, sends the pending fix run's result with `noChangeAsked` (protocol 1.7), named by the pull request, its head and the run, and stores the engine's answer (`host.no_change_asked`).

A plan that only comments started carries the `auto` kind `commented`, which `route` reads only on a dispatch that autopilot started. When its change check finds that they ask for no change, its agent job runs no triage and no plan agent. The report job sends the pending plan run's result with `noChangeAsked`, named by the item and the run, and stores the engine's answer (`host.plan_no_change_asked`).

The engine takes the stored plan again. The report posts no plan and starts nothing: its comment says what follows, and the next autopilot sweep starts `/nexkit go` on a clean plan, or the plan waits for a person as before.

The engine drops the change of requirements that the round carried, keeps a later one, and counts no round. The host carries out the answer: the merge for `merge`, `/nexkit review` on the same head for `review`, the conflict round for `round`, and for `carry`, `ready` and `waits` only a line that says what waits, since the next autopilot sweep starts the round that carries a later change. The round's marker holds the outcome `no_change_asked`, which `state.UNCOUNTED` and `state.NOTHING_DONE` list.

The review that follows a branch update is stored the same way: it sends the update's result for the pending update, after the observation that the old head was behind when the push run made the update, so that the update is counted and the checks of the new head follow. When the push run stopped the checks of a counted automatic fix round, the run that it started (the conflict round or that review) gives the round's count back in the stored state.

### Let go of an agent run that never started

A sweep that finds a pending agent run which no run carries out (see [A stored agent run that never started](work-without-a-command.md#a-stored-agent-run-that-never-started)) sends that run's result with `notRun`, named by the item and the action (`host.not_run`). The host picks the first pending run without a `started` mark itself, since the id of the action that a result answers is not the first pending run's when that one has started. With no such run it sends nothing.

The engine's answer is one of four: an `accept` action, which `merge.auto` and a review of this head that approved it lead to; a fix run, which a conflict observed on this head leads to; a request that a person accepts the pull request or decides what failed; or nothing. The host never gets checks from it, since its conflict policy never replaces the change. Any other answer is refused. The `step` run in the item's group stores the answer, as for every other write.

### Preview without storing

The sweep, `nexkit status`, the run in `resume`, the push run, the hourly schedule and another item's merge only preview the engine's answers and store nothing, and an item with no state comment stores nothing from them. The sweep keeps the time of its first wait for required checks in the stored state. The `autopilot`, `resume` and `approved-N` groups are groups of their own, and no run in them takes an item's events (`nexkit/templates/workflow.yml`).

With an open pull request, the sweep also sends the engine a writer's `textChanged` and `commented` events that the state has not taken, to see whether it would store the fix round that carries the change on (`host.requirements_round`).

### Send a `step` into the item's group

The sweep carries out no item's step itself: it sends a `step` event into each item's group, and that run carries it out. The sweep still writes NexKit's own labels, CI bug issues, done notices and its conflict rounds on pull requests, from the `autopilot` group.

An approval's run in `approved-N` stores no state. It previews the engine's answer on the stored state and sends one `step` event for the item's issue, and the run that takes it in the item's group merges and stores the answer. The one exception is an approval that starts nothing while a writer's change of requirements stands that no fix round carries: that run replies once on the pull request, and sends no `step`.

The run in `resume` that waits for paused commands writes nothing either. For each resume that is due it sends a `step` event into the item's group, where that run reads the paused run comment again, starts the command, clears the wait in the stored state and marks the comment continued.

### Start a dispatched action

A run that NexKit dispatches to carry out a pending action (a plan, go, fix or review) first stores `actionStarted` for that action, named `dispatch-<run id>-started` (`host.command`), and then carries the action out only while the stored state still holds it. A run attempted again has the same run id, so the engine answers its start as unchanged and the run carries the action out again.

A fix or implement round that a person's comment or review started has no dispatch, so its run stores `actionStarted` too, named `<event id>-started`, when it begins (`host._began_round`). A writer's change made while the round runs then waits for the round after it, instead of counting as part of its note.

A collaborator's comment, or a writer's change of the issue's title or text, that the group took before the run's start replaces the automatic go with a plan. The dispatch is then a new request, which the engine refuses while the item plans, so no agent runs, and autopilot's next step starts `/nexkit plan`. The same holds for a person's `/nexkit go` that a change taken later in the same run replaced: it is refused. A comment or a change taken after the start leaves the go running.

### Answer a command from the stored state

A command's answer reads the stored state alone. A writer's `/nexkit plan` or `/nexkit go` whose
note picks the option that only closes the issue, among the questions that the state waits for, is
taken as an `answered` event while no change is open, so that the engine closes the issue, and the
run carries out the stored `close`.

A command that the engine does not take on the stored state, such as `/nexkit plan` while a NexKit
pull request is ready or a round runs on it, or `/nexkit fix` on an item with no change, gets the
reply that `route` writes.

A `/nexkit review` on a pull request whose head is not the version of the stored change is sent after an observation of that head, in the same write. The engine checks a new version as soon as it observes one, so the checks that it starts are on the head that the run checks, and the run's result is for the version that the stored action names. A `/nexkit fix` and a *Request changes* review are sent without one, because their results follow the head that the round publishes.

A host check refuses a command on a closed issue or pull request before the engine is asked ("The issue is closed", "The pull request is closed"). A state comment stays after an item closes, and `take` only moves the cursor past it, so no command changes a closed item's stored state.

### Store a merge, a close and a part's end

A merge that goes through is stored as the `accept` action's `accepted` result, whether or not the issue has a parent. The `close` action that the engine asked for is stored as finished once GitHub shows the item closed, so that a closed item keeps no `close` pending. The merge's `report`, the `step` run of a parent that its last part closed, and the item's own `issues: closed` run store it, each in the item's own group.

A part's end reaches its parent's state the same way. The `issues: closed` run of a sub-issue previews the parent's answer, closes the parent, and sends a `step` event with the note `part N` into the parent's group, where the run that takes it reads the part back from GitHub, stores the engine's answer to the part's end and writes nothing else.

An implement round that finds no change is needed, and a fix round that finds its change on the base branch, store the engine's answer from the `report` of the item's group.

### Keep the host deciding through the engine

Two tests keep the host deciding only through the engine. `tests/test_host.py` fails any `step` that
NexKit's code asks for on a state other than the stored document, the state the row's previous event
gave, or the created state in memory while nothing is stored.

`tests/test_answers.py` reads every module outside `nexkit/engine/` except `nexkit/github.py`, which
defines the writes, and fails on a write with no engine call before it. `NAMED` of
`tests/answers.py` names, with reasons, the writes that serve no item and those that carry out an
answer an earlier job took from the engine. The docstring of `nexkit/host.py` holds the detail of
each decision.

### Write the state comment

The state comment's write checks the revision too, as a backstop to the item's concurrency group. The host writes a state only as the next revision of the one its caller read, and reads the comment again by its id just before it edits it, making no write when the stored revision moved. GitHub has no compare-and-set, so a write by anyone else between that read and the edit is still overwritten: the check narrows the race and does not close it.

A write that loses reads the state again and handles the event again, after a short random wait, a few times. When every try lost, the outcome depends on the write:

- The run that takes events (`host.take`) fails, and each event stays at its source, past the cursor, so that the next run takes it, never dropped.
- A decision's write (`host.decide`, `host.decide_all`) only warns, and the run carries out the answer, which was not stored, because failing would lose the run's report or step. The next decision stores its own.
- The publish job's store of a round only warns too, and the round's report stores it.
