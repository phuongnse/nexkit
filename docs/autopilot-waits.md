# When autopilot waits

This page is for a person with autopilot on whose issue does not move. After it, you know why the issue waits and what unblocks it.

## Find why an issue waits

Start with `nexkit status`. Its *Autopilot* section gives each open issue in scope a `state` and a `reason`, and its *Needs a person* section lists the issues that wait for you. Then:

1. Read the issue's `state` and `reason` under *Autopilot*. This page covers issues that autopilot does not start, parent issues, CI issues and runs that did not start. For any other `waits` reason, such as a changed comment of NexKit's, a question asked again or a failed plan, see [When NexKit waits for a person](needs-a-person.md#when-nexkit-waits-for-a-person). For a stop of a plan, see [When a plan needs a person](needs-a-person-plans.md#when-a-plan-waits-for-a-person).
2. Find the entry with the same reason, and do what it says.

An issue that needs a person's answer is also on [When a person is needed](needs-a-person.md). To sweep again at once, run `gh workflow run nexkit.yml -f command=autopilot -f number=autopilot`. To move an issue on by one step, dispatch `step` as [Move an issue on by hand](move-an-issue-on-by-hand.md#move-an-issue-on-by-hand) says. The full table of what autopilot does with each state is [What autopilot does with each issue](autopilot.md#what-autopilot-does-with-each-issue).

## Issues autopilot does not start

These entries cover issues that autopilot starts nothing for until the cause goes. The other reasons that `nexkit status` gives, such as a blocking issue or `max_parallel`, are in [Autopilot does not start an issue](troubleshooting.md#autopilot-does-not-start-an-issue).

### Autopilot leaves an issue alone

`nexkit status` says that autopilot leaves the issue alone, and its reason names the cause. Autopilot never takes an issue that someone without write access opened, since its text would drive an implement session. When a person with write access has read it and trusts it, they comment [`/nexkit trust`](autopilot.md#vouching-for-an-issue) on it.

An issue that a workflow opened needs its workflow in `autopilot.trusted_workflows` and a marker that checks out. The reason names the check that failed. Fix the workflow or the setting for the issues it opens next, then comment `/nexkit trust` on this one once you have read it (see [Issues from a workflow](autopilot.md#issues-from-a-workflow)).

An issue that a writer vouched for is left alone again after an edit by someone without write access. Read what changed, and comment `/nexkit trust` again if you trust it.

### An issue in a later wave does not start

`nexkit status` names the open issues of lower waves in its milestone that it waits for. Each of them carries on by itself or waits for a person, and a person's wait is listed under *Needs a person*. Once they are all closed, the issue starts. Without a milestone it never starts: give it one, or take the label off (see [Labels](autopilot.md#order-issues-and-steer-them-with-labels)).

### An issue or pull request shows as `held`

A label with `"hold": true` is on the issue, so autopilot starts nothing for it, and its pull request gets no automatic round or merge. Remove the label when the issue may go on. The next sweep starts what the hold kept back (see [Labels](autopilot.md#order-issues-and-steer-them-with-labels)).

### An issue is blocked by an issue outside the scope

Autopilot does not work on the blocker, so the issue waits. Bring the blocker into the scope, finish it, or remove the *blocked by* relationship when the issue does not really need it:

- With the `"milestone"` scope, give the blocker the scope's milestone (see [Choose the scope](autopilot.md#choose-the-scope)).
- With `null`, only a blocker in another repository is outside the scope: finish it there.

### A part waits for an outside issue it names

A plan may name, for a part of a split, the open issues outside the split that it needs (`prerequisites`). Autopilot marks the part *blocked by* each one that is an open issue of this repository and is not the parent, an issue above it, a pull request or a part of the split. It marks at most ten, and leaves out an issue that is itself blocked by the parent or an issue above it, since they would wait for each other. The job log has a line for each number it leaves out.

The part is not planned until those issues close, and then autopilot plans it by itself. A blocker outside the scope waits for a person, as the entry above says. Only this field counts: text such as "Depends on #12" is not read. Remove a wrong mark by hand. Splits filed before this field existed have no such marks, and a revised split marks only the parts it adds.

### A plan waits for an issue it names

A plan that is not split may name the open issues that must close before its work starts (`prerequisites`). When the plan is posted on an issue autopilot takes, autopilot marks the issue *blocked by* each one. The same numbers count as for a part: an open issue of this repository, not the issue itself, an issue above it or a pull request, at most ten. The job log has a line for each number it leaves out.

Autopilot starts no `/nexkit go` while a named issue is open. Once it closes, the next sweep starts the go by itself. A blocker outside the scope waits for a person, as the entry above says. Only this field counts: text such as "Depends on #12" is not read.

A plan adds no mark when it is split, since its parts name their own prerequisites. It adds none when it finds that no change is needed, or when the issue has a pull request. If GitHub refuses a mark, the job log has a warning and the issue stays unmarked, so its go may start early. A later plan never removes a mark. Remove a wrong mark by hand, in the issue's relationships.

### An answer waits for an issue it names

A blocked `/nexkit go` may say which of its options waits for an open issue that holds the work (`waits_for`), and the run's comment marks that option *(waits for #N to close)*. When autopilot answers with that option, it marks the issue *blocked by* the named issue. The same numbers count as for a plan: an open issue of this repository, not the issue itself, an issue above it or a pull request, at most ten. The job log has a line for each number it leaves out.

Autopilot starts nothing for the issue while the named issue is open. Once it closes, the next sweep starts `/nexkit go` again with autopilot's answers. A blocker outside the scope waits for a person, as the entry above says.

A writer can pick the option by commenting its text alone, or its number when NexKit asked one question. The issue gets the same mark. Once the named issue closes, autopilot plans the issue again with the writer's answer, then starts `/nexkit go`. A comment that says more than the option is a note for the next round and adds no mark. Only a writer's comment on an issue that autopilot takes counts.

A recommended option that changes the scope or closes the issue adds no mark. A person's own `/nexkit go` or `/nexkit plan` runs at once. A fix round on a pull request is unchanged. If GitHub refuses a mark, the job log has a warning and the issue stays unmarked, so its round may run again early. Nothing removes a mark: remove a wrong one by hand, in the issue's relationships.

## Parent issues

NexKit closes a parent issue only by the rules of [Parent issues](merges-and-waits.md#parent-issues). These entries cover a parent that stays open.

### A parent's parts all closed and it stays open

With `close_parent_issues` off, the default, NexKit never closes a parent. The reason in `nexkit status` names the setting, autopilot lists the parent under *Needs a person*, and NexKit posts no note that lists the sub-issues. Like any other wait for a person, autopilot mentions the people in `notify`.

With the setting on, NexKit closes the parent once a part was completed. Without a completed part it leaves the parent open with a comment that lists how each sub-issue closed. [Parent issues](merges-and-waits.md#parent-issues) gives the other cases. Decide whether the parent is done: close it, or open new parts for what is left.

### A parent has fewer sub-issues than its plan lists parts

Autopilot split the parent, but its latest plan lists more parts than the parent has sub-issues. A split can stop partway, such as when GitHub refused to create a part. A split that an older release filed was cut to the most parts a plan may suggest. A person may also have unlinked a part.

`nexkit status` gives both counts as soon as autopilot filed the parts, even while parts are open. Once the last sub-issue closes, and `close_parent_issues` is on, NexKit leaves the parent open and comments both counts, so it never closes with work left out. Compare the plan's *Suggested split* with the sub-issues. Open each missing part as a sub-issue of the parent with the [`request` skill](../skills/request/SKILL.md), or close the parent once its work is done.

### A new plan of a split issue drops a part that is under way

A writer changed an issue that autopilot split, and its new plan leaves out a part that has an open pull request or an implement run under way. NexKit keeps that part open, with its pull request, so it throws no work away. The reason in `nexkit status` names the part, and autopilot lists the parent under *Needs a person* and mentions `notify`.

Close the part to drop it, or let its pull request merge to keep it. After either, the parent waits on its other parts as before. [Parts of a split](autopilot.md#parts-of-a-split) says how a change to a split issue is carried out.

## CI issues

A CI issue is a `bug` or flaky-run issue that autopilot opens for a CI run that NexKit records (see [CI runs that NexKit records](ci-on-the-default-branch.md)). Its record names each failure.

### A CI issue says no job failed

The run failed with no failed job: GitHub never created some of its jobs, which the record names, or the run failed before any job did. NexKit ran its jobs again once and the run failed the same way, or another run did the same within the day (see [Flaky runs](ci-on-the-default-branch.md#flaky-runs)).

Check [githubstatus.com](https://www.githubstatus.com) for an outage of GitHub Actions at the run's time. Check the run's page for GitHub's reason, such as a workflow file error, before you look for a cause in the repository. When it was an outage, close the issue as not planned. When the workflow file is the cause, a person fixes it, since `.github/` is protected.

### A CI issue holds records of several failures

A CI issue can hold records of several failures while its plan and pull request cover only some (see [Flaky runs](ci-on-the-default-branch.md#flaky-runs)). Before it closes, account for every record as one of these:

- fixed by a named commit, whose change matches the failure's message or log line;
- tracked by an issue of its own. When no issue covers it, open one in the CI issue's milestone, if it has one, from the record's run, job, attempt and failure annotation (`gh api repos/{owner}/{repo}/check-runs/<job id>/annotations` names the failing test, its file and line). Guess no cause: ask for the cause, with evidence, first. Link the run and the job in the issue, so NexKit hands their evidence to its rounds;
- an outside failure, such as a lost runner or an unreachable package source, named as such.

When a record matches none of these and its evidence is gone, say so in the new issue instead of guessing. Do this through new issues, not comments on the CI issue while a NexKit run for it is queued or running.

## Runs that did not start

Autopilot starts a command or a run again when it never ran, and waits for a person when the last start does not run either.

### A command or round did not start

Autopilot starts again a command that never ran, and a run that a round started, as [A command starts once](work-without-a-command.md#a-command-starts-once) and [Runs that never end](work-without-a-command.md#runs-that-never-end) say. These starts cost no agent time when GitHub creates no job. When the last start does not run either, the issue waits for a person.

The reason names what did not run. After several starts it adds that GitHub created no job or ended its runs without a report, as in an outage of GitHub Actions. A run that autopilot started only once more, such as a round that started the next round itself, says "after autopilot started it once more". A command that `route` refused twice quotes the refusal instead of saying it did not run. A person's command says "the run ended without a report", as [A run kept ending without a report](#a-run-kept-ending-without-a-report) says. See also [Autopilot does not start an issue](troubleshooting.md#autopilot-does-not-start-an-issue).

Read the dispatched run in the Actions tab, or the reply on the issue or pull request, for why it did not run. Causes include a refusal by `route`, a run cancelled in the queue, or [an outage](https://www.githubstatus.com). The item has failed, so NexKit refuses `/nexkit go` on it. Once the cause is gone, comment `/nexkit plan` on the issue, or `/nexkit fix <instructions>` or `/nexkit review` on its pull request.

For a refusal by `route`, no outage is the cause. Read the refusal, then comment `/nexkit plan` on the issue, or `/nexkit fix <instructions>` or `/nexkit review` on its pull request.

When the run that did not start continued another run or round, and nothing records what autopilot started, the state still holds that run as not started. `route` then refuses the command, and no sweep lets the run go. The reason says what to do first:

- For an issue: "read the workflow run in the Actions tab for why, delete the `### NexKit state` comment of the issue, then post the command once more".
- For a pull request: "read the workflow run in the Actions tab for why, push a commit to pull request #N's branch, then comment `/nexkit review`".

### A run kept ending without a report

A sweep started the run again, as [Runs that never end](work-without-a-command.md#runs-that-never-end) says, and each run ended without a report. Or it was a person's command, which NexKit never starts again. Read the workflow runs for why they ended, such as lost runners or jobs that GitHub never created. Check [githubstatus.com](https://www.githubstatus.com) for an outage of GitHub Actions. Once Actions works again, comment `/nexkit plan` on the issue, or `/nexkit fix <instructions>` or `/nexkit review` on its pull request. The item has failed, so NexKit refuses `/nexkit go`. If it ends without a report again, find the cause first.
