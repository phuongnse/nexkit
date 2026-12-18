# Work NexKit starts by itself

This page is for a person running NexKit on a repository who wants to know why NexKit started a run, or what autopilot does next. After reading it, you can tell which event or sweep started a run and what that run does. [How it works](how-it-works.md) holds the jobs of a run and what you see during one.

## Work without a command

Some events start a run without a `/nexkit` command. `route` turns each one into a task for the `maintain` job, or ends the run at once when the task's setting is off. No agent runs, and no agent credential is used.

| Event | NexKit starts | Setting |
| --- | --- | --- |
| An issue closes | Closes its parent, once every sub-issue is closed: [Closing parent issues](#closing-parent-issues), and with autopilot, a sweep | `close_parent_issues`, `autopilot.enabled` |
| A writer approves a NexKit pull request | Its merge, through a `step` run: [Merging after an approval](#merging-after-an-approval) | `merge.auto`, `review.checklist` |
| The base branch moves | A conflict round for each conflicting pull request: [Resolving conflicts](#resolving-conflicts) | `conflicts.auto_resolve` |
| A sweep runs | The steps of [autopilot](#autopilot) for the issues in scope, and a conflict round for each conflicting pull request | `autopilot.enabled`, `conflicts.auto_resolve` |
| A usage limit or a transient error pauses a command | The same command again, after the reset or the wait: [Usage limits](usage-limits.md#usage-limits), [Transient errors](merges-and-waits.md#transient-errors) | `usage_limit.resume`, `retry.wait_minutes` |

### Closing parent issues

When an issue closes and it is a sub-issue, NexKit checks its parent by the rules of [Parent issues](merges-and-waits.md#parent-issues). With `close_parent_issues` on, it closes the parent as completed when every sub-issue is closed and one was completed. When every sub-issue was closed as not planned or as a duplicate, a person decides. The comment lists each sub-issue and how it closed. NexKit then checks the parent's own parent the same way.

- A parent that is closed already, or has an open sub-issue, stays as it is. Reopening a sub-issue does not reopen its parent.
- A parent that autopilot split, whose plan lists more parts than it has sub-issues, waits for a person, even while its other parts are open. NexKit's comment gives both counts, and says a person should open the missing parts as sub-issues or close the parent.
- A parent a person split by hand has the parts that person chose, once a writer names them with `/nexkit split`: an open sub-issue that comment does not name keeps the parent open. A parent that NexKit stored before it had sub-issues, and has no such comment, is left to a person, as [Parent issues](merges-and-waits.md#parent-issues) says. A parent whose own plan found no change is closed by that plan, as that page says.
- A parent in another repository is left alone.

A merge by a person closes the issue through GitHub, and the `issues: closed` event starts the check. After an automatic merge, `report` runs the same check in its own run, so the event's run finds nothing left. With autopilot and `close_parent_issues`, each sweep also sends a `step` run that closes an open parent in scope by the same rules as the closing check, with the same exceptions, once every sub-issue is closed and one was completed. That covers a check that did not run or failed. Otherwise such a parent waits for a person, as [Parent issues](merges-and-waits.md#parent-issues) says.

A part's close also sends its end to the parent's queue, where a `step` run stores it in the parent's state and writes nothing else. Whichever closes the parent first posts its one comment, after the close. A run whose close another request beat leaves the parent, and its comment, to that request.

### Merging after an approval

A writer's approval of a NexKit pull request whose latest round ended as `merge_refused`, as `ready` for criteria the review could not verify or for checklist items a person decides, or as `pull_closed` before it was reopened while the item still waits for its merge, merges it on the head its checks and review passed, with the guards of [Merge after a person's part](merges-and-waits.md#merge-after-a-persons-part).

The approval's run has its own group, `nexkit-approved-<pr>`, so it never replaces or waits behind a command. It writes only a `step` run for the pull request's issue, or one reply on it. That step joins the issue's group, `nexkit-<item>` ([One run at a time](how-it-works.md#one-run-at-a-time)), reads the approving review back and merges, behind the rounds and commands queued.

An approval also accepts the checklist items a person decides, and turns `nexkit/review` green on that head. With `merge.auto` off, the person still merges.

An approval of a commit that is not the head merges nothing and starts no review, so approve the new head. A head that moved since the round's checks gets `/nexkit review` instead of a merge. An approval during a round, or of a pull request whose round ended otherwise, starts nothing.

### Merging after a writer's tick

With `merge.auto` on, a person's edit of a plan comment of NexKit's, such as a tick of a criterion, starts a short run that writes nothing. It runs in its own group, `nexkit-criteria-<issue>`, so it never replaces or waits behind a command. It starts nothing and gets no reply when the editor has no write access, when the comment is not part of the issue's latest plan, or when the issue has no open NexKit pull request. Otherwise it reads the plan's edit history from GitHub and sends a `step` run for the issue only when all of these hold:

- the latest round of the pull request is `ready` on the pull request's head, with criteria the review could not verify and no checklist item for a person to decide;
- a writer ticked each of those criteria after that round's comment was posted, and the box and the text of each is unchanged since the tick;
- the plan's boxes match the review's criteria by position.

That step joins the issue's group, `nexkit-<item>`, checks all of this again and merges as an approval does, with the writers who confirmed named in the round's comment. A tick made while an implement round runs counts for nothing, so the writer ticks again after its review. A repository's [workflow file](workflow-file.md#workflow-file) must pass these edits through; `nexkit doctor` reports one that does not.

A pull request that a person merged or closed before the step ran is left as it is, and nobody is mentioned. Its round comment stays as it was. With autopilot, each sweep also sends a `step` run that merges a `merge_refused` pull request that GitHub reports as mergeable (see [Merge after a person's part](merges-and-waits.md#merge-after-a-persons-part)).

### Resolving conflicts

When the base branch moves, NexKit checks its open pull requests for conflicts with GitHub's own mergeability check, so no code is checked out. A conflicting pull request gets an automatic fix round, shown as `fix (auto, conflicts)`, with the note to merge the base branch and keep both sides. One that merges cleanly is left alone. The limits and the blocked choices are in [Conflicts with the base branch](merges-and-waits.md#conflicts-with-the-base-branch).

The check runs at a push to the default branch, through the `push` trigger, in each sweep (see [What starts a sweep](#what-starts-a-sweep)), and on the hourly schedule. NexKit's own merge starts no `push` workflow, so `report` checks right after it. The check decides from stored state alone. So a pull request whose round failed, or ended waiting for CI, gets no conflict round. A round held back while another ran starts when that round ends, unless it failed.

While GitHub has not worked out mergeability after the base branch moved (`mergeable` is `null` for half a minute), the check decides nothing for that pull request. The next sweep or check asks again.

When GitHub refuses an automatic merge because the pull request conflicts, the round that tried it starts a conflict round at once. Its own comment still says running, so it does not count as a running round.

The start is recorded on the pull request's latest round, so a sweep that looks before that round posts its comment does not start it twice. A pull request is left alone while its latest round is paused at the usage limit, or while a round runs or is on its way. That includes an automatic fix round that a round started. It merges the base branch itself, and a new run would replace a command waiting behind it.

A round that started the next one, which has not run within six hours, holds nothing up. While the implement round that opened the pull request runs, the conflict round waits for it (see [One run at a time](how-it-works.md#one-run-at-a-time)). A sweep skips a pull request that autopilot started a command on in the same sweep. The end of the round that held it back starts the round, if still needed.

A conflict round that the engine refuses ends with no comment (see [Conflict rounds used up](needs-a-person-rounds.md#conflict-rounds-used-up)).

When the round starts and git merges the base branch cleanly, the round ends at once without running an agent, unless GitHub still reports a conflict. In that case the round pushes git's merge alone (see [Which view decides](base-branch.md#which-view-decides)).

When two starters look at the same moment, such as a push and a sweep, both may start one. The second waits behind the first in the item's group. If the first ended on the same base commit, `route` lets the second run nothing. It asks the engine nothing, so the item's stored state stays as the first round left it.

### Stopping a round in its checks

Each of these checks (the `push` trigger, the check after NexKit's own merge, and a sweep) also looks at the running round of each open NexKit pull request, or at the implement round that opened it. When that round's run is in its checks, so that only `shards`, `verify` or `combine` jobs still run, and the base branch moved so that those checks cannot lead to a merge, NexKit stops the run and starts the round that can, at once:

- The head under check conflicts with the base branch. NexKit starts the conflict round without waiting for the run to end.
- The base branch's rules want pull requests up to date, and the head does not contain its tip. NexKit brings the branch up to date and starts `/nexkit review`, as for a merge refused because the branch is behind. The approval carries over when the change is the same.

A round in `agent`, `publish`, `review` or `report` is never stopped: its agent time, patch and review are worth more than the checks. Nor is a run still queued, which has checked nothing yet. Neither is a run whose head still contains the base branch's tip, or whose base branch does not want pull requests up to date.

NexKit cancels the run with the jobs that would follow a cancellation, so neither `report` nor `finish` runs. The round shows outcome `superseded`, checks and review `not run`, and a comment that says why it stopped and what started instead. Its commits show an error on `nexkit/checks` and `nexkit/review`. It is not a run a person cancelled, so it counts against neither `fix.max_auto_rounds`, which an automatic fix round gives back, nor `conflicts.max_rounds`. Nothing retries it. The round it starts counts against `conflicts.max_rounds`. When none is left, NexKit leaves the round to end by itself.

When the next round cannot start, such as when GitHub refuses the update, the round ends as `stop_failed`, and a person starts the next round. Its result is not kept. Its checks could not lead to a merge, and a failure in the pull request's own code shows again on the new head.

With `parallel_checks`, NexKit also keeps which checks passed. It reads each finished check job's `nexkit-checks-<group>` artifact before it cancels the run, and the round's marker records each check that passed on the head it stopped. A job that checked another commit, or whose artifact cannot be read, adds nothing. Those checks get that commit in the next rounds' `NEXKIT_CHECK_VERIFIED_SHA`, so they can skip work their paths do not need (see [Skipping work that a change cannot affect](checks.md#skipping-work-that-a-change-cannot-affect)). They still run, and decide by themselves.

## Autopilot

Autopilot starts the commands for the open issues in scope, one step at a time. Its settings, and the table of what each issue state starts, are in [Autopilot](autopilot.md#autopilot). NexKit posts no commands on its own behalf. It starts them with a workflow dispatch, as it starts automatic rounds. A *sweep* decides which, in these steps:

1. It finds the issues in scope, in the order that [Autopilot](autopilot.md#order-issues-and-steer-them-with-labels) gives.
2. For each issue it reads the markers of NexKit's run comments, the latest plan, the *blocked by* relationships, the labels in `autopilot.labels` and whether it has sub-issues. From these alone it decides: start a command, leave it to a run or pull request that carries it on, or leave it to a person.
3. It sends a `step` for each issue whose step writes, in order, while fewer than `autopilot.max_parallel` issues are in progress. A `step` run carries it out in the issue's group and records each start. The sweep writes none itself. A `bug` issue about the default branch that pull requests wait for starts even at the limit. It starts nothing while few API calls are left ([details](autopilot.md#calls-left-of-githubs-api)). The sweep then waits for those runs to end, within a limit (`END_POLL` and `END_TRIES` in `maintain.py`).
4. With `conflicts.auto_resolve`, it starts the conflict round of each open NexKit pull request that conflicts with its base branch (see [Resolving conflicts](#resolving-conflicts)). With autopilot off, sweeps do only this step and the next.
5. It deletes the branches of closed work (see [Branches of closed work](merged-and-closed-work.md#branches-of-closed-work)).

### What starts a sweep

A sweep starts at each of these:

- The end of every NexKit run, except one that waits for a usage limit or waits to run again after a transient error. A run that started the next automatic round itself starts none, while no finished run on the default branch needs one (see [CI on the default branch](ci-on-the-default-branch.md)). A run whose `report` did not finish starts one from its `finish` job. A run whose `route` refused a command NexKit started itself starts one from its `maintain` job. Both wait for the run to end.
- A closed issue, whether a person or NexKit closed it. An issue that opens, is reopened or gets a milestone. A closed milestone: for the milestone scope, the issue comes into scope, or the next milestone becomes the scope.
- An issue that gets or loses a label, and a writer's `/nexkit trust` on an issue, whose `maintain` run starts one.
- A finished run on the default branch of a workflow in `merge.after_workflows` or `autopilot.watch_workflows`, through a `workflow_run` trigger, when it failed or was run again, or passed while a `bug` issue about its workflow is open (see [When a finished run is noticed](autopilot.md#when-a-finished-run-is-noticed)).
- The hourly schedule, which catches anything the others missed.

No sweep waits for new work: with nothing to start, a sweep ends.

### Step runs

A `workflow_dispatch` with the command `step` and an issue's number carries out that issue's step, which a sweep sends it. The run waits in the issue's group, behind its commands and its pull request's rounds. It changes nothing when the issue is closed, out of scope or has no step to take. It applies no `autopilot.max_parallel`, which only a sweep that sees every issue can keep.

The engine still decides each start, and an engine that refuses one leaves the issue for a person. After a split, the run starts a sweep, which sends the parts their steps one sweep later.

### A command starts once

The issue's record holds the command, the issue or pull request it runs on, and the newest NexKit run comment on both when it started. A run that starts posts a new run comment, and the `step` run that starts a command records it. The sweep waits for its `step` runs to end, so the next sweep sends no second `step`, which would replace a command waiting in the issue's queue. Until then the issue counts as in progress, and nothing else starts on it.

A command that posted no run comment starts again when its workflow run ended without running it. That happens when `route` refused it, a newer run in its group replaced it, or GitHub created no job for it.

It starts again with the same note: at once, then 30, 60 and 120 minutes after its last start. An outage wastes nothing. When the fifth start does not run either, the issue waits for a person, with a reason that names the outage. A sweep notices a refused or replaced command at once (see [What starts a sweep](#what-starts-a-sweep)).

A command that `route` refused starts once more. If that start is refused too, the issue waits for a person, with the refusal quoted.

### Runs that never end

A sweep reads the workflow run behind each run comment that still says running. When that run has ended, its `report` never wrote the outcome. The run's `finish` job starts a sweep, so this is handled within minutes. That sweep sends a `step` run, which marks the comment as ended without a report and sets the round's pending statuses to errors.

A command that autopilot started, or an automatic round, starts again as the same kind of round, so a round after failing checks merges a base branch that moved first. If its agent or review job ran to its end, so that only the report was lost, it starts once more only, since these starts count toward no budget. A person's command waits for a person. So does a paused run that NexKit does not resume: when `usage_limit.resume` is `false`, when no reset is known, or when it was paused more than eight days ago.

- A `/nexkit go` whose round opened its pull request starts `/nexkit review` on it instead, since `route` refuses a second go.
- A `/nexkit go` that a collaborator's comment replaced with a plan before its run began is not started again. Autopilot starts `/nexkit plan`.
- With autopilot off and `conflicts.auto_resolve` on, a sweep, the schedule or a push to the default branch ends such a comment too, when it is the latest round of a conflicting pull request. It then starts that pull request's conflict round.
- A continued run, or a round that started the next one by itself, records the command it started. When that command's run has posted nothing after `autopilot.lost_after_minutes`, a sweep starts it once more. If that start does not run, the issue waits for a person.
- A round whose comment records no command it started waits for a person after six hours.
- A run whose stored state already holds a wait for a time, such as after a transient error or a usage limit, starts its command again when that wait ends, with no person, even when its report was lost. Before then the issue shows as active.
- A run that GitHub's rate limit stopped is paused, not lost: see [Failure handling](failure-handling.md#failure-handling).

### People stay in charge

A person's command, a plan's questions, a blocked or failed run and a `needs_human` pull request each stop autopilot on that issue, as they stop NexKit without it. The issue then waits for a person, with the reason that `nexkit status` lists under *Needs a person*, and `notify` is mentioned once. The table in [What autopilot does with each issue](autopilot.md#what-autopilot-does-with-each-issue) says which states wait. An issue blocked by an open issue outside the scope waits for a person too. One blocked inside the scope waits for that issue, and with `null` a blocker in another milestone counts as inside.

### Answers and splits

Each question in a plan or a blocked round has options, and the number of the one the agent recommends, or 0 for none. A number cannot be copied loosely, as an option's text can, so NexKit records the option's text.

With `autopilot.answer: "recommended"` and a recommendation for every question, autopilot posts the answers in a comment with its own marker. It then plans again, or starts the blocked command again with the answers as its note. The plan, implement and fix prompts tell agents that those answers are the owner's decisions, which they must not ask again. A comment by any other bot never counts.

Autopilot answers once in a row. If the plan or round its answers started asks again, with no comment by a person since, it waits for a person. So the same question cannot start another run.

Text in `no_change` alone never closes an issue. Autopilot answers no round or plan that recommends closing otherwise, which a person decides. [Let autopilot answer questions](autopilot.md#let-autopilot-answer-questions) has the other answer rules, and [A question without a recommended option, or asked again](needs-a-person-runs.md#a-question-without-a-recommended-option-or-asked-again) says what a person does.

A plan that is too large becomes sub-issues, in order: every part it lists, or none. Each part names the earlier parts it needs (`depends_on`). NexKit keeps only earlier parts, so the parts cannot wait for each other in a cycle, and it records each as a *blocked by* relationship. A part may also name outside issues it needs (`prerequisites`), which block it too. Parts that need no other part start together, in the sweep that the splitting `step` run starts.

Each part is reviewed only against its own acceptance criteria. So the plan prompt asks that a part that later parts depend on has criteria that prove end to end the behaviour they rely on. An example is a request that goes through every service a later part calls.

The plan of a part that needs earlier parts gets the text, state and latest plan of at most six of those parts, the oldest first, found among its twelve oldest blockers. It must name what it assumes those parts do, and check it in the code. Each assumption goes in `decisions`, with the code that shows it. One the code does not bear out, or a part still open, goes in `risks` or `questions`.

The plan of an issue that autopilot split gets its parts, at most ten, each with its state: open, open with a pull request, merged or closed. Its result names each part it keeps by number, marks the parts it rewrites, and never changes or drops a merged part. NexKit sets to 0 a number that names no listed part, and a mark that cannot be right.

With autopilot, a writer's comment on such an issue, or an edit of its title, text or plan beyond the checkboxes, plans it again once, and the comment gets 👀. A change by someone who cannot write, a bot or the App starts nothing, and neither does a formatting-only edit. 

NexKit then rewrites the parts the new plan changes, files the ones it adds and closes the unstarted ones it drops as not planned. A merged part is left alone. A dropped part with an open pull request stays open, with its pull request. The parent then waits for a person, whom `nexkit status` and `notify` name: close the part, or let its pull request merge to keep it. A split that a writer made by hand with `/nexkit split` is not planned again.

An implement or fix agent that ran out of time leads to one re-plan, with a note to split the work. A second time waits for a person (see [An implement or fix round ran out of time again](needs-a-person-rounds.md#an-implement-or-fix-round-ran-out-of-time-again)). The note asks the plan to say why the round did not finish. A failure whose cause was not found makes the first part a diagnosis, with evidence, before the change. With profiles, triage picks that part's profile like any other part's, and does not force it onto `hard`.

Apart from the runs again after a transient error (see [Failure handling](failure-handling.md#failure-handling)), this is the only case where an agent error leads to more agent work, and it changes the plan rather than repeating the run.

A blocked `/nexkit go` that recommends an option changing the issue's scope, named in `replans`, gets `/nexkit plan` with the answers. Another `/nexkit go` cannot carry that option out. The plan splits the issue as any plan that is too large does, and the `/nexkit go` after it counts as the round the answers started. A blocked fix round with such an option waits for a person, since a new plan would leave its pull request behind.

### Limits on parts

A split has at most `autopilot.max_parts` parts, ten by default, and autopilot never files one cut. A plan with more is planned once more, with a note that names both counts and asks for fewer, larger parts. A second such plan waits for a person.

A plan that is too large but suggests no parts is planned once more, with a note that asks for parts that each fit one session. A second such plan waits too (see [A plan is too large again](needs-a-person-plans.md#a-plan-is-too-large-again)). `/nexkit split` by hand keeps ten parts, whatever the setting.

A part inherits the time-outs of the issues above it, found through GitHub's sub-issue parents. So when an issue above it already asked for a split, a part that runs out of time waits for a person, however deep it is. A part titled like its parent, or one that starts with the parent's title (ignoring case, spaces and trailing punctuation), is not created. Autopilot plans once more with a note that names those titles. A second such plan waits for a person.

Parts go at most `autopilot.max_depth` levels deep, three by default, and the issue that was split first is level 0. So an issue at that level is not split after a plan that is too large or a time-out. A person splits it by hand into sub-issues, which read every issue above them only when someone with write access files them, and comments `/nexkit split` on it so that its parts close it, or implements it. `nexkit status` shows each of these reasons.

### Done notices

Each sweep looks at each open milestone in scope: the current one for the milestone scope, and every open one with `null`. A milestone whose issues are all closed gets a notice once. It goes on its most recently closed issue, and mentions `notify`. A sweep that finds NexKit's notice on that issue says nothing. With the milestone scope, the notice asks a person to close the milestone, which stays current until then. With `null`, the other milestones go on.

### Changes after the merge or the close

Each sweep also looks at the issues that NexKit worked on and that closed in the last seven days. A writer's comment or edit after the merge or the close gets one reply that says the work was not carried on and asks for a new issue. It starts nothing. See [A change after the merge or the close](merged-and-closed-work.md#a-change-after-the-merge-or-the-close).

### What autopilot reads

The plan comment ends with a hidden record of its questions and its split, after everything the agent wrote. A run comment's marker holds the questions of a blocked round, and whether the agent ran out of time.

### Replaced sweeps and lost steps

A sweep is a `workflow_dispatch` with the command `autopilot`. Its `number` input is `autopilot` too, so `nexkit item` gives every sweep the group `nexkit-autopilot`. Sweeps run one at a time, and GitHub keeps one waiting sweep, which sees everything a replaced one would have. A replaced sweep's note changes little, since GitHub shows what is done (see [Done notices](#done-notices)). A sweep that replaced one after a run whose report did not finish does not wait for that run, so it or a later sweep handles the run once it ended.

Issue and milestone events other than a closed issue run in that group too, and each starts a sweep, even one that changes nothing in scope, such as a milestone event with the `null` scope, as it may have replaced a waiting sweep.

A step that GitHub replaced leaves the issue as it was, so the next sweep sends it again. Its sender sends a step that GitHub never started again ([Failure handling](failure-handling.md#failure-handling)). The notice in [Done notices](#done-notices) comes from what GitHub shows, so a sweep that replaced a closed issue's sweep says it too.

A dispatch that names no run, as on older GitHub Enterprise Servers, or whose run cannot be read, counts as lost after `autopilot.lost_after_minutes`. Only the first sweep after that time notices it: at the end of any NexKit run, or on the hourly schedule.

### A stored agent run that never started

An item's stored state can hold a pending agent run that no run carries out, such as the fix run that a dispatch `route` dropped left behind. A sweep finds it when all of these hold:

- No round comment says running, no round started the next one, and autopilot's own command is not in flight.
- The state comment has not changed for `autopilot.lost_after_minutes`, and the newest `dispatch-<run id>` that the state remembers names an ended run, or there is none.
- The step that the sweep would take anyway starts nothing and waits for no other issue, so the sweep is not about to start the run.

The sweep asks the engine to end that run as one that never started (`host.not_run`) and only previews the answer. The `step` run in the item's group stores it, also when `notify` is empty, and carries it out:

- After a review that passed this head, the item is ready again. NexKit tries the merge again, or starts `/nexkit review` when the head moved. It starts the conflict round that the engine asks for, or waits for the approval that the latest round names.
- Otherwise the item waits for a person, who is mentioned once with the run's id and the command that carries the item on, such as `/nexkit fix`. The engine stores that reason, and later sweeps and `nexkit status` list the item with it. See [A stored agent run never started](needs-a-person.md#a-stored-agent-run-never-started).
