# The GitHub host

This page is for people who change `nexkit/host.py` or a job of the GitHub host. After reading it, you know how GitHub carries out the engine's work: its words, policies and settings, its runner, what only GitHub shows, and how an item's runs take and store events. [Runners, policies and hosts](engine-hosts.md) holds what any host gives the engine.

## The engine's words on GitHub

This section maps the engine's words onto GitHub.

| Engine word | GitHub |
| --- | --- |
| Work item | An issue, or a person's pull request for a review-only item |
| Change | A pull request on `nexkit/issue-<n>`, its version a commit |
| Where the state lives | One comment of NexKit's App on the work item, ending with the marker `nexkit:item-state` |
| Events from | GitHub's events, commands and the hourly schedule |
| Runs actions in | Workflow runs, a round as one run |
| A run begins | The route job of NexKit's own dispatch that carries a pending action sends `actionStarted` before any agent runs, and carries the action out only while the stored state still holds it |
| Checks | The repository's `checks` |
| Accept | A squash merge |
| People who decide | `notify` |
| Tells people | A mention |
| Tags and group in the sweep | An issue's labels; the index of its milestone among the open milestones by due date |
| Hold | A hold label, whose name is the reason. Adding one counts only when autopilot takes the issue, and removing one always |
| Version | The head commit of the pull request's branch, read from the branch's ref; the pull request's `head.sha` once the branch is deleted, as after a merge, or for a fork |
| Observed conflict | `mergeable` is false (`mergeable_state` is `dirty`). While `mergeable` is null, as just after a push, the host reads again before it sends; a merged pull request keeps it null, and its observation says `conflicts` false |
| Observed merge | The pull request's `merged`, which needs no `mergeable` |
| Observed as empty | No file differs between the base and the head |
| Observed as behind | `mergeable_state` is `behind`, and after a move of the base branch the base branch's rules want pull requests up to date while the head lacks its tip; left out of an observation when it is not |
| Observed as acceptable | `mergeable_state` is `clean`, `unstable` or `has_hooks`; left out of an observation when it is not. The sweep sends it for a pull request whose merge GitHub refused, so that the engine tries the merge again; a merge's report sends it before a refusal while GitHub calls the head mergeable, so that the engine does not try that head again |
| Observes on | A push to the base branch, for each open change (the push run); each sweep; a merge's report; a command's run in the item's group |
| A change closed unmerged | Not an observation: the host tells a person, who drops the item or asks for the work again |
| Part | A sub-issue of the work item it was split from |
| Blocker | Work that the item waits for, named by its *blocked by* links |
| Trust | A writer's vouch, as [vouching for an issue](autopilot.md#vouching-for-an-issue) says |
| Event ids | `comment-<id>` for a comment; `review-<id>`; `issue-event-<id>` from the issue events API, which also names a change of an issue's title; `edit-<seconds>` for a change of an issue's text, `plan-edit-<seconds>` for a writer's change of the plan comment and `comment-edit-<seconds>` for an edit of a comment, where `<seconds>` is the Unix time of the edit, since GitHub gives it no number; `dispatch-<run id>`; `dispatch-<run id>-started` for the start of a dispatched run; and `run-<run id>` for an agent's result, so that the publish job, the report job and the sweep give one result the same id. An id is built only from GitHub's number, or for an edit its time, never from a text, and a comment and a review with one number stay apart by kind |
| Cursor | A hidden line before the state marker, with the time and the event id of the newest source taken |
| State size | The state document as base64 in one comment, of at most 65,536 characters (`TEXT_LIMIT`) |
| State for `prompt` | Built from the pull request's state comment |
| Stopped | Stops a run for an agent it may not run, a change already on the base branch, or checks that the base branch's move stopped |
| Session limit | `stages.*.timeout_minutes`, the seconds one session may run |
| Runner | The agent job runs `agent.run_action` on the action that `agent.action_for` builds from the configuration, as [GitHub's runner](#githubs-runner) says |
| One event at a time | One concurrency group for each issue, which takes each event of the item in turn, as [Take and store events one at a time](#take-and-store-events-one-at-a-time) says |
| One writer of the state | The item's concurrency group is the state comment's only writer, which stands for the compare-and-set, as [Take and store events one at a time](#take-and-store-events-one-at-a-time) says |

What exists only because of GitHub stays in the GitHub host: the GitHub App, statuses, branch clean-up, watching CI and flaky runs, Dependabot, shards, artifacts, carrying a review over a base merge, and up-to-date rules. Each reaches the engine as an event or a result. A failure the base branch has is a `runChecks` result. A branch behind its base is an `accept` refused as `behind`, or an observation sent while its checks run or with a fix round's `setup` stop. The engine answers with an `updateChange`, which the host carries out by merging the base into the branch.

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
| After a failure (`afterFailure`) | `person`; `replan` on an issue that autopilot takes |
| Start | On a request, and by the sweep with autopilot |
| Checklist (`checklist`) | `review.checklist` |
| No-change findings (`noChange`) | A commit on the default branch that already fixed it, and a failure of CI from outside the repository that a newer run passed since |
| Evidence and required checks | The text of its CI runs (`the CI runs`, the folder the agent job downloaded them to, and no GitHub access in the session), a *Since* text that says whether a newer run of the workflow passed on the default branch, "GitHub refused the merge" with the sentence on branch protection, and the note on result files of `RESULTS_LIMIT_TEXT` (`nexkit/context.py`). It builds them from fixed text, numbers and the runner's own folder, never from what anyone wrote, and its prompts match [`tests/prompts/`](../tests/prompts/)'s goldens, as [Testing](testing.md#which-check-covers-what) says. |
| Words (`words`) | `prompt_words` in `nexkit/agent.py`: the issue's and the pull request's numbers, as in "GitHub issue #5" and "pull request #6", with fixed text for the rest, such as `/nexkit go` for the approval command. It never builds a word from what anyone wrote. The values are `item` "GitHub issue #5", `itemHeading` "Issue #5", `itemKind` "issue", `itemKinds` "issues", `change` "pull request #6", `changeKind` "pull request", `source` "on GitHub", `readers` "on GitHub", `approve` "`/nexkit go`", `fixRound` "`/nexkit fix`", `commands` "`/nexkit` commands", `systemName` "NexKit", `idMark` "#" and `projectKind` "repository". |
| Workspace text (`workspace.text`) | `WORKSPACE_TEXT` in `nexkit/agent.py`, all fixed strings, never built from what anyone wrote: where the agent works, what runs the checks, a protected path, a version and its base, what each side of a conflict changed, a location's form (`locationForm`: the file and line, such as `nexkit/report.py:262`, the file alone when the finding is not about one line, or an empty string when it is about no file) and the rule to remove git's conflict markers (`conflictRule`). It sends `workspace.versionLength` 7, so its prompts show a commit as 7 characters. The values are `location` "working in a checkout of the repository", `reviewLocation` "The repository is checked out at the candidate commit.", `candidate` "the candidate commit", `instructions` "(CLAUDE.md or AGENTS.md)", `saving` "Do not commit, push or create branches. NexKit commits your working-tree changes.", `leftovers` "Leave no temporary files, logs or build output in the working tree.", `summaryUse` "the commit message", `checksOn` "run by NexKit on this exact commit", `diffHeading` "Diff against", `pipeline` "CI configuration", `pipelineFiles` "workflows", `pipelineFile` "a workflow", `protectedExample` "`.github/workflows/ci.yml`", `protectedKind` "path", `protectedKinds` "paths", `personChange` "on this branch", `fixLocation` "working in a checkout of", `earlierWork` "The branch already contains earlier work.", `mergeRule` "Do not merge the base branch or any other branch yourself. NexKit merges the base branch when the round needs it, and publishes nothing after a merge of another commit.", `versionKind` "commit", `baseKind` "base branch", `mergeInto` "into the branch, without committing it", `lastMerged` "this branch last merged it", `mergeUndo` "do not run `git merge --abort`, `git commit` or `git reset`.", `sideHistory` "`git log --merge -p -- <file>` shows the commits that each side made to a file.", `sideNote` "A commit message on one side is not an answer.", `conflictRule` "Remove every conflict marker (`<<<<<<<`, `=======`, `>>>>>>>`). A file that one side deleted and the other side changed has no markers: keep it or delete it.", `otherVersions` "Any later commits were pushed without a NexKit fix round.", `workspaceName` "this checkout" and `locationForm` "the file and line, such as `nexkit/report.py:262`, the file alone when it is not about one line, or an empty string when it is about no file". |
| What only a person changes (`workspace.protected`, `protected` in a result) | `protected_paths` of the configuration, sent as `protected`. It keeps only the paths that the configuration protects in a result's list, reads `protected` or `protected_paths` from result files and stored comments, and writes `protected_paths` in its comments' and markers' records |
| `maxParallel` and `priority` | `autopilot.max_parallel` and `autopilot.priority` |
| Usage limits (`limit`, `limited`) | `limit` and its `reset` follow `usage_limit.*`, and the reset is null when `usage_limit.resume` is off. `limited` is always empty, since a usage limit pauses only the run that met it. |
| Item budget (`budgets.item`) | None |

## GitHub's runner

The agent job builds each stage's action from the configuration with `agent.action_for`, and
`agent.run_action` runs it. Before any agent starts, it refuses an action that does not fit the
protocol, or that names another agent, model, effort or access than the configuration gives the
stage. The engine's `runAgent` names those values because the host fills the `agents` policy from
the configuration, with the profile of the item's latest plan. For the plan stage they are null when
there are profiles, since triage chooses the profile in the plan job.

The runner is Claude Code, behind the `Runtime` and `Provider` classes in `nexkit/runtimes/`. It
saves its result as `run.json`, beside the stage's `result.json`. Its session and change version are
null: the publish job makes the commit, and nothing asks the same session again.

## What the GitHub host observes

Only GitHub shows these facts, so the host gives them to the engine as they are, and the engine decides from them.

- Which reset a usage limit gives, and what counts as a lost run. The count of losses is the stored one.
- Whether a pull request conflicts, is behind or is acceptable, which [the table above](#the-engines-words-on-github) reads from GitHub's state.
- A hold label, a fork, a writer's vouch, an edit after a vouch, a person's own pull request and an unknown command.
- Parts that were never filed as sub-issues, and an implement round that still runs.

## Take and store events one at a time

This section covers how a run in an item's group takes its events and stores the engine's answers.

### Take an item's events

An issue's commands and its NexKit pull request's rounds share one concurrency group keyed by the
issue. The workflow's `item` job derives the key with `nexkit item` (a person's pull request is its
own item).

A newer run may replace a run that waits, so a run in the group takes every event of the item still
at its source (`host.take`): comments, reviews, hold-label changes, writers' changes of the issue and comment edits after the
state comment's cursor, oldest first, where the *Hold* row of [the table](#the-engines-words-on-github)
says which hold-label changes count. Each has its stable id, so that it counts once ([Events and actions arrive
more than once](engine-duties.md#events-and-actions-arrive-more-than-once)).

A change of the title, the text or, with no open pull request, the plan comment (as `plan-edit`) is sent as `textChanged`, and its author's edit of their own comment as a `commented` event of a writer, only when its editor can write now, is neither NexKit's App nor another bot, and changes more than whitespace, Markdown formatting and task-list checkbox states.

A plain comment is sent as `commented`, with the role `writer` when its author can write now, `reader` when a collaborator cannot, and `outside` otherwise. With an open pull request, only a writer's comment changes the requirements, and it gets 👀.

The text of each revision comes from GitHub's edit history. A run takes only the newest change of the title or text, and the re-plan's prompt lists each under *Since the last plan*. An edit waits for the next run or the sweep.

`nexkit route`, the first job of every run in the group, takes the events before the run's own work. It fails the run when every write loses, and the event stays for the next run.

A command whose run was replaced is answered by the run that ran. `nexkit route` carries out the answer that `take` stored for the run's own command and does not send the command to the engine again, which would be a duplicate: each command is stored as one revision.

- A command that an earlier run took starts nothing and gets no reply.
- A command whose own run a newer run replaced starts its stage in the run that ran, when that run's own event starts nothing, and gets 👀 as in its own run.
- When the run's own comment asks for the same stage as the command it starts, the engine's refusal of that comment is not posted, since the round's comment answers both. Any other reply is posted.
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

A state comment of the App whose document the current schema refuses, or that someone other than the App changed, counts for nothing. The run stores and takes nothing for the item, and the item waits for a person. Deleting the comment has the next run store the first state again. With no open NexKit pull request, a writer's `/nexkit plan` or `/nexkit go` instead replaces its text with a note that holds no marker, and stores the first state again. `/nexkit go` does so for a changed plan too, and names no plan. Autopilot waits.

### Store a decision

A decision reads the stored state document and, in the item's group, stores the engine's answer at
the next revision (`host.decide`, `host.decide_all`).

The decisions come after a plan, after a writer's vouch, at a merge,
with the wait for required checks and the refusals of a merge, after a blocked or failed `/nexkit
go`, after a stopped or timed-out round, at a usage limit or a transient error, when a resume comes
due, for a lost command and about a pull request's rounds (a round's end, its conflicts, the end of
a wait for a hold or the base branch, and which rounds count).

The `publish` job after a round's push, the `report` after a stage, a round or at a merge, the
`step` run, the approval's merge and the `step` that starts a due resume write them. A decision that
sends several events in a row, such as a hold and then the stop, stores one answer, the state after
the last event, at the revision it read plus one.

### Store a stopped `/nexkit go`'s result

The `report` of a `/nexkit go` with no pull request that stopped as blocked, or failed on an error that was neither transient nor a time-out, stores its result for every issue, whether or not autopilot takes it (`host.go_stopped`). A blocked round then waits for answers from `/nexkit go <answers>` or `/nexkit plan <answers>`. A failed round waits in `failed` for `/nexkit plan`. A later sweep decides on that result (`after_go`) and sends nothing again.

A round keeps the policies it started with. `take` and a person's command start the round of an issue that autopilot does not take under the policies without autopilot, so the engine never answers, plans again or splits for nobody.

### Carry out a plan's result

The plan's `report` sends the plan's result once for every plan of an issue that autopilot takes and
stores the answer. `plan_waits_for` reads the stored state alone, stores nothing and refuses without
GitHub, a configuration or an item.

The sweep and the step run (`after_plan`) carry out the stored outbox after a plan: they send the
engine only the plan's result, while the stored state still waits for that plan run and has seen
neither its result nor a comment after the plan, and the newest change after the plan that the
state has not taken: a collaborator's comment, or a writer's change of the issue, its plan comment or a comment.
The re-plan's run comment names who edited and links it. An item whose stored state holds nothing to carry out waits for a person.

### Carry out a change of requirements

The step run takes the events, stores that round and starts it as `/nexkit fix` with the `auto` input `autopilot,requirements`, and nothing counts it. The note holds the diffs of edits and the plain comments of writers since the first change it carries, each with its author, redacted, with markers inert, clipped as a fix round's note is (`host.requirements_note`). Autopilot's record names the newest author and links the change. A change that comes while it runs gets one round after it (`carry_on`).

### Store a round's publish, checks and review

The publish job of an implement or fix round stores its agent's result and then the publish result of a commit that does not conflict, as one write right after it pushes the commit, each only while the stored state has that action pending, so the state waits for the round's checks. The round's `report` finds it stored and sends nothing again, or stores it when the publish job could not. A conflicting commit's publish result is sent by the decision about the conflict (`host.round_published`).

GitHub shows a round's checks and its review separately, so each is stored as its own revision, and a round's end decides on the stored state alone:

- With the round's checks pending, a hold goes first while the state is not held, then the checks' result and then the review's.
- With the review's agent pending, as after a usage limit or a transient stop of the review, only the review's result goes.
- With neither, the round waits for a person with that reason.

The automatic fix rounds used, a transient review's runs again and the conflict rounds used are the stored counts.

### Count a conflict round and a branch update

A conflict round that the push run, the schedule or another item's merge dispatches is counted by its own run in the item's group, which sends the conflict through the engine, stores one more conflict round used and the pending fix round, and starts the round only when the engine answers one.

A conflict round whose agent job found that git already merges the base branch cleanly, and that GitHub did not report a conflict, sends the pending fix run's result with `upToDate` and stores the engine's answer (`host.conflict_up_to_date`). It counts no automatic fix round: `rounds.counted` and the pull request's `auto_fixes` stay as they were. The engine gives the conflict round back, so `rounds.conflicts` goes back by one, and the comments' count skips the round through `up_to_date` in its marker.

The round then carries out the answer. It does nothing when the item is ready. It merges when the engine accepts the change, which `merge.auto` leads to. It starts `/nexkit review` on the same head when the last checks and review were of another commit or did not pass. When the engine refuses the result, as when no fix run is pending, the round's comment asks for a person.

The review that follows a branch update is stored the same way: it sends the update's result for the pending update, after the observation that the old head was behind when the push run made the update, so that the update is counted and the checks of the new head follow. When the push run stopped the checks of a counted automatic fix round, the run that it started (the conflict round or that review) gives the round's count back in the stored state.

### Let go of an agent run that never started

A sweep that finds a pending agent run which no run carries out (see [A stored agent run that never started](work-without-a-command.md#a-stored-agent-run-that-never-started)) sends that run's result with `notRun`, named by the item and the action (`host.not_run`). The host picks the first pending run without a `started` mark itself, since the id of the action that a result answers is not the first pending run's when that one has started. With no such run it sends nothing.

The engine answers with an `accept` action, a fix run for a conflict observed on this head, a request that a person accepts the pull request or decides what failed, or nothing. Any other answer is refused. The `step` run in the item's group stores it, as for every other write.

### Preview without storing

The sweep, `nexkit status`, the run in `resume`, the push run, the hourly schedule and another item's merge only preview the engine's answers and store nothing, and an item with no state comment stores nothing from them. The sweep keeps the time of its first wait for required checks in the stored state. No run in the `autopilot`, `resume` and `approved-N` groups, which are groups of their own, takes an item's events.

With an open pull request, the sweep also sends the engine a writer's `textChanged` and `commented` events that the state has not taken, to see whether it would store the fix round that carries the change on (`host.requirements_round`).

### Send a `step` into the item's group

The sweep carries out no item's step itself: it sends a `step` event into each item's group, which carries it out. The sweep still writes NexKit's own labels, CI bug issues, done notices and conflict rounds from the `autopilot` group.

An approval's run in `approved-N` writes nothing. It previews the engine's answer on the stored state and sends one `step` event for the item's issue, and the run that takes it in the item's group merges and stores the answer.

The run in `resume` that waits for paused commands writes nothing either. For each resume that is due it sends a `step` event into the item's group, where that run reads the paused run comment again, starts the command, clears the wait in the stored state and marks the comment continued.

### Start a dispatched action

A run that NexKit dispatches to carry out a pending action (a plan, go, fix or review) first stores `actionStarted` for that action, named `dispatch-<run id>-started` (`host.command`), and then carries the action out only while the stored state still holds it. A run attempted again has the same run id, so the engine answers its start as unchanged and the run carries the action out again.

A collaborator's comment, or a writer's change of the issue's title or text, that the group took before the run's start replaces the automatic go with a plan. The dispatch is then a new request, which the engine refuses, so no agent runs, and autopilot's next step starts `/nexkit plan`. A person's `/nexkit go` that a change taken later in the same run replaced is refused too. A change taken after the start leaves the go running.

### Answer a command from the stored state

A command's answer reads the stored state alone. A writer's `/nexkit plan` or `/nexkit go` whose
note picks the option that only closes the issue, among the questions that the state waits for, is
taken as an `answered` event while no change is open, so that the engine closes the issue, and the
run carries out the stored `close`.

A command that the engine does not take on the stored state, such as `/nexkit plan` while a NexKit
pull request is ready or a round runs on it, or `/nexkit fix` on an item with no change, gets the
reply that `route` writes.

A `/nexkit review` on a pull request whose head is not the stored change's version is sent after an observation of that head, in the same write, so the checks that the engine starts are on the head that the run checks. A `/nexkit fix` and a *Request changes* review are sent without one, because their results follow the head that the round publishes.

A host check refuses a command on a closed issue or pull request before the engine is asked, and `take` only moves the cursor past it, so no command changes a closed item's stored state.

### Store a merge, a close and a part's end

A merge that goes through is stored as the `accept` action's `accepted` result. The `close` action that the engine asked for is stored as finished once GitHub shows the item closed, so that a closed item keeps no `close` pending. The merge's `report`, the `step` run of a parent that its last part closed, and the item's own `issues: closed` run store it, each in the item's own group.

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
