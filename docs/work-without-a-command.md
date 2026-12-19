# Work NexKit starts by itself

This page is for anyone who runs NexKit and wants to know what autopilot does next. After reading it, you can tell which sweep started a run and what that run does. [Events that start work](events-that-start-work.md) holds the other events that start a run.

## Autopilot

Autopilot starts the commands for the open issues in scope, one step at a time. Its settings, and the table of what each issue state starts, are in [Autopilot](autopilot.md#autopilot). NexKit posts no commands on its own behalf. It starts them with a workflow dispatch, as it starts automatic rounds. A *sweep* decides which, in these steps:

1. It finds the issues in scope, in the order that [Autopilot](autopilot.md#order-issues-and-steer-them-with-labels) gives.
2. For each issue it reads the markers of NexKit's run comments, the latest plan, the *blocked by* relationships, the labels in `autopilot.labels` and whether it has sub-issues. From these alone it decides: start a command, leave it to a run or pull request that carries it on, or leave it to a person.
3. It sends a `step` for each issue whose step writes, in order, while fewer than `autopilot.max_parallel` issues are in progress. A `step` run carries it out in the issue's group and records each start. The sweep writes none itself. A `bug` issue about the default branch that pull requests wait for starts even at the limit. It starts nothing while few API calls are left ([details](autopilot.md#calls-left-of-githubs-api)). The sweep then waits for those runs to end, within a limit (`END_POLL` and `END_TRIES` in `maintain.py`).
4. With `conflicts.auto_resolve`, it starts the conflict round of each open NexKit pull request that conflicts with its base branch (see [Resolving conflicts](events-that-start-work.md#resolving-conflicts)). With autopilot off, sweeps do only this step and the next.
5. It deletes the branches of closed work (see [Branches of closed work](merged-and-closed-work.md#branches-of-closed-work)).

### What starts a sweep

A sweep starts at each of these:

- The end of every NexKit run, except one that waits for a usage limit or waits to run again after a transient error. A run that started the next automatic round itself starts none, while no finished run on the default branch needs one (see [CI on the default branch](ci-on-the-default-branch.md)). A run whose `report` did not finish starts one from its `finish` job. A run whose `route` refused a command NexKit started itself starts one from its `maintain` job. Both wait for the run to end.
- A closed issue, whether a person or NexKit closed it. An issue that opens, is reopened or gets a milestone. A closed milestone: for the milestone scope, the issue comes into scope, or the next milestone becomes the scope.
- An issue that gets or loses a label, and a writer's `/nexkit trust` on an issue, whose `maintain` run starts one.
- A finished run on the default branch of a workflow in `merge.after_workflows` or `autopilot.watch_workflows`, through a `workflow_run` trigger, whatever its conclusion (see [When a finished run is noticed](autopilot.md#when-a-finished-run-is-noticed)).
- The hourly schedule, which catches anything the others missed.

No sweep waits for new work: with nothing to start, a sweep ends.

### Step runs

A `workflow_dispatch` with the command `step` and an issue's number carries out that issue's step, which a sweep sends it. The run waits in the issue's group, behind its commands and its pull request's rounds. It changes nothing when the issue is closed, out of scope or has no step to take. It applies no `autopilot.max_parallel`, which only a sweep that sees every issue can keep.

The engine still decides each start, and an engine that refuses one leaves the issue for a person. After a split, the run starts a sweep, which sends the parts their steps one sweep later.

### A command starts once

The issue's record holds the command, the issue or pull request it runs on, and the newest NexKit run comment on both when it started. A run that starts posts a new run comment. The `step` run that starts a command stores that record before it dispatches the command, and adds the run's link after. The sweep waits for its `step` runs to end, so the next sweep sends no second `step`, which would replace a command waiting in the issue's queue. Until then the issue counts as in progress, and nothing else starts on it.

A command that posted no run comment starts again when its workflow run ended without running it. That happens when `route` refused it, a newer run in its group replaced it, or GitHub created no job for it.

A command whose dispatch failed after its record was stored starts again too, once `autopilot.lost_after_minutes` have passed, since its record holds no link. The base-branch wait that its start ended stays ended.

It starts again with the same note: at once, then 30, 60 and 120 minutes after its last start. An outage wastes nothing. When the fifth start does not run either, the issue waits for a person, with a reason that names the outage. A sweep notices a refused or replaced command at once (see [What starts a sweep](#what-starts-a-sweep)).

A command that `route` refused starts once more. If that start is refused too, the issue waits for a person, with the refusal quoted.

A round that starts the next one as it reports stores the command in its own comment before it sends it. That holds for a run again after a transient error, a fix round for failed required checks, a conflict round, and a review after a branch update, a moved head or a round that found nothing to do.

The same holds for the work that maintenance and sweeps start: the stop of a round after the base branch or the branch moved, autopilot's update of a branch and the review that follows, and a sweep's conflict round. Autopilot's update also stores the review in its record on the issue, with no link, before it sends it. When GitHub refuses the dispatch, nobody is mentioned, and the first sweep after `autopilot.lost_after_minutes` sends the command from that comment. Only a refused dispatch is sent again: an agent's error or `blocked` result still starts nothing by itself.

### Runs that never end

A sweep reads the workflow run behind each run comment that still says running. When that run has ended, its `report` never wrote the outcome. The run's `finish` job starts a sweep, so this is handled within minutes. That sweep sends a `step` run, which marks the comment as ended without a report and sets the round's pending statuses to errors.

A command that autopilot started, or an automatic round, starts again as the same kind of round, so a round after failing checks merges a base branch that moved first. If its agent or review job ran to its end, so that only the report was lost, it starts once more only, since these starts count toward no budget. A person's command waits for a person. So does a paused run that NexKit does not resume: when `usage_limit.resume` is `false`, when no reset is known, or when it was paused more than eight days ago.

- A `/nexkit go` whose round opened its pull request starts `/nexkit review` on it instead, since `route` refuses a second go.
- A `/nexkit go` that a collaborator's comment replaced with a plan before its run began is not started again. Autopilot starts `/nexkit plan`.
- With autopilot off and `conflicts.auto_resolve` on, a sweep, the schedule or a push to the default branch ends such a comment too, when it is the latest round of a conflicting pull request. It then starts that pull request's conflict round.
- A continued run, or a round that started the next one by itself, records the command it started, as does a round that found nothing to do (`up_to_date`, `no_change_asked`) and started a review. When that command's run has posted nothing after `autopilot.lost_after_minutes`, a sweep starts it once more. If that start does not run, the issue waits for a person.
- A round that stopped for a push or a move of the base branch records the round it started next, and a sweep sends it once more in the same way. The conflict step does the same for a conflict round that a sweep recorded and never started, with autopilot on or off (see [Resolving conflicts](events-that-start-work.md#resolving-conflicts)).
- A round whose comment records no command it started waits for a person after six hours.
- A run whose stored state already holds a wait for a time, such as after a transient error or a usage limit, starts its command again when that wait ends, with no person, even when its report was lost. Before then the issue shows as active.
- A run that GitHub's rate limit stopped is paused, not lost: see [Failure handling](failure-handling.md#failure-handling).
- A paused command that is more than 15 minutes past its resume time and still paused has no run that waits for it, for example after GitHub's rate limit stopped that run. A sweep then starts one waiting run (`resume`) for all such commands, which sends each its step at once, and says so in its log. Until then the issue shows as active, with the time the command was due. A command still to come is left to its waiting run, and with `usage_limit.wait_minutes` at 0 and no `retry.wait_minutes` the hourly schedule resumes it. See [Resuming after the reset](usage-limits.md#resuming-after-the-reset).

### People stay in charge

A person's command, a plan's questions, a blocked or failed run and a `needs_human` pull request each stop autopilot on that issue, as they stop NexKit without it. The issue then waits for a person, with the reason that `nexkit status` lists under *Needs a person*, and `notify` is mentioned once. The table in [What autopilot does with each issue](autopilot.md#what-autopilot-does-with-each-issue) says which states wait. An issue blocked by an open issue outside the scope waits for a person too. One blocked inside the scope waits for that issue, and with `null` a blocker in another milestone counts as inside.

### Answers and splits

Each question in a plan or a blocked round has options, and the number of the one the agent recommends, or 0 for none. A number cannot be copied loosely, as an option's text can, so NexKit records the option's text.

With `autopilot.answer: "recommended"` and a recommendation for every question, autopilot posts the answers in a comment with its own marker. It then plans again, or starts the blocked command again with the answers as its note. The plan, implement and fix prompts tell agents that those answers are the owner's decisions, which they must not ask again. A comment by any other bot never counts.

Autopilot answers once in a row. If the plan or round its answers started asks again, with no comment by a person since, it waits for a person. So the same question cannot start another run.

Text in `no_change` alone never closes an issue. Autopilot answers no round or plan that recommends closing otherwise, which a person decides. [Let autopilot answer questions](autopilot.md#let-autopilot-answer-questions) has the other answer rules, and [A question without a recommended option, or asked again](needs-a-person-runs.md#a-question-without-a-recommended-option-or-asked-again) says what a person does.

A plan that is too large becomes sub-issues, in order: every part it lists, or none. Each part names the earlier parts it needs (`depends_on`). NexKit keeps only earlier parts, so the parts cannot wait for each other in a cycle, and it records each as a *blocked by* relationship. A part may also name outside issues it needs (`prerequisites`), which block it too. Parts that need no other part start together, in the sweep that the splitting `step` run starts.

Each part is reviewed only against its own acceptance criteria. So the plan prompt asks that a part that later parts depend on has criteria that prove end to end the behaviour they rely on.

The plan of a part that needs earlier parts gets the text, state and latest plan of at most six of those parts, the oldest first, found among its twelve oldest blockers. It must name what it assumes those parts do, and check it in the code. Each assumption goes in `decisions`, with the code that shows it. One the code does not bear out, or a part still open, goes in `risks` or `questions`.

The plan of an issue that autopilot split gets its parts, at most ten, each with its state: open, open with a pull request, merged or closed. Its result names each part it keeps by number, marks the parts it rewrites, and never changes or drops a merged part. NexKit sets to 0 a number that names no listed part, and a mark that cannot be right.

With autopilot, a writer's comment on such an issue, or an edit of its title, text or plan beyond the checkboxes, plans it again once, and the comment gets 👀. A change by someone who cannot write, a bot or the App starts nothing, and neither does a formatting-only edit. 

NexKit then rewrites the parts the new plan changes, files the ones it adds and closes the unstarted ones it drops as not planned. A merged part is left alone. A dropped part with an open pull request stays open, with its pull request. The parent then waits for a person, whom `nexkit status` and `notify` name: close the part, or let its pull request merge to keep it. A split that a writer made by hand with `/nexkit split` is not planned again.

An implement or fix agent that ran out of time leads to one re-plan, with a note to split the work. A second time waits for a person (see [An implement or fix round ran out of time again](needs-a-person-rounds.md#an-implement-or-fix-round-ran-out-of-time-again)). The note asks the plan to say why the round did not finish. A failure whose cause was not found makes the first part a diagnosis, with evidence, before the change. With profiles, triage picks that part's profile like any other part's, and does not force it onto `hard`.

Apart from the runs again after a transient error (see [Failure handling](failure-handling.md#failure-handling)), this is the only case where an agent error leads to more agent work, and it changes the plan rather than repeating the run.

A blocked `/nexkit go` that recommends an option changing the issue's scope, named in `replans`, gets `/nexkit plan` with the answers. The plan splits the issue as any too-large plan does, and its `/nexkit go` counts as the round the answers started. A blocked fix round with such an option waits for a person, since a new plan would leave its pull request behind.

For a recommended option that waits for an open issue (`waits_for`), `report` marks the issue *blocked by* it.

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

A step that GitHub replaced leaves the issue as it was, so the next sweep sends it again. Its sender sends a step that GitHub never started again, and when that one is lost too, an issue whose stored state holds an agent run that has not started waits for a person ([Failure handling](failure-handling.md#failure-handling)). The notice in [Done notices](#done-notices) comes from what GitHub shows, so a sweep that replaced a closed issue's sweep says it too.

A dispatch that names no run, as on older GitHub Enterprise Servers, or whose run cannot be read, counts as lost after `autopilot.lost_after_minutes`. Only the first sweep after that time notices it: at the end of any NexKit run, or on the hourly schedule.

### A stored agent run that never started

An item's stored state can hold a pending agent run that no run carries out, such as the fix run that a dispatch `route` dropped left behind. A sweep finds it when all of these hold:

- No round comment says running, no round started the next one, and autopilot's own command is not in flight.
- The state comment has not changed for `autopilot.lost_after_minutes`, and the newest `dispatch-<run id>` that the state remembers names an ended run, or there is none.
- The step that the sweep would take anyway starts nothing and waits for no other issue, so the sweep is not about to start the run.

The sweep asks the engine to end that run as one that never started (`host.not_run`) and only previews the answer. The `step` run in the item's group stores it, also when `notify` is empty, and carries it out:

- After a review that passed this head, the item is ready again. NexKit tries the merge again, or starts `/nexkit review` when the head moved. It starts the conflict round that the engine asks for, or waits for the approval that the latest round names.
- Otherwise the item waits for a person, who is mentioned once with the run's id and the command that carries the item on, such as `/nexkit fix`. The engine stores that reason, and later sweeps and `nexkit status` list the item with it. See [A stored agent run never started](needs-a-person.md#a-stored-agent-run-never-started).
