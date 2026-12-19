# Events that start work

This page is for a person who wants to know which event started a run without a `/nexkit` command. After reading it, you can tell why NexKit closed a parent, merged after an approval, started a conflict round or stopped a round. [How it works](how-it-works.md) holds the jobs of a run. [Work NexKit starts by itself](work-without-a-command.md) holds autopilot.

## Work without a command

Some events start a run without a `/nexkit` command. `route` turns each one into a task for the `maintain` job, or ends the run at once when the task's setting is off. No agent runs, and no agent credential is used.

| Event | NexKit starts | Setting |
| --- | --- | --- |
| An issue closes | Closes its parent, once every sub-issue is closed: [Closing parent issues](#closing-parent-issues), and with autopilot, a sweep | `close_parent_issues`, `autopilot.enabled` |
| A writer approves a NexKit pull request | Its merge, through a `step` run: [Merging after an approval](#merging-after-an-approval) | `merge.auto`, `review.checklist` |
| The base branch moves | A conflict round for each conflicting pull request: [Resolving conflicts](#resolving-conflicts) | `conflicts.auto_resolve` |
| A push to a pull request's branch | No event: the round's `report` reads the head, stops a round that checked or reviewed the old head and starts the review of the new head: [Stopping a round in its checks or review](#stopping-a-round-in-its-checks-or-review) | None |
| A sweep runs | The steps of [autopilot](work-without-a-command.md#autopilot) for the issues in scope, and a conflict round for each conflicting pull request | `autopilot.enabled`, `conflicts.auto_resolve` |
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

When a rate limit, a server error or a dropped connection stops a read, the step shows a waiting line, waits and reads again once, and merges with no new approval. Any other error, or a second stop, gets a reply on the pull request with the error that says to approve again ([Failure handling](failure-handling.md#failure-handling)).

An approval also accepts the checklist items a person decides, and turns `nexkit/review` green on that head. With `merge.auto` off, the person still merges.

An approval of a commit that is not the head merges nothing and starts no review, so approve the new head. A head that moved since the round's checks gets `/nexkit review` instead of a merge. An approval during a round, or of a pull request whose round ended otherwise, starts nothing.

### Merging after a writer's tick

With `merge.auto` on, a person's edit of a plan comment of NexKit's, such as a tick of a criterion, starts a short run that writes nothing but the reply below. It runs in its own group, `nexkit-criteria-<issue>`, so it never replaces or waits behind a command. It starts nothing and gets no reply when the editor cannot write, the comment is not part of the issue's latest plan, or the issue has no open NexKit pull request. Otherwise it reads the plan's edit history from GitHub and sends a `step` run for the issue only when all of these hold:

- the latest round of the pull request is `ready` on the pull request's head, with criteria the review could not verify and no checklist item for a person to decide;
- a writer ticked each of those criteria after that round's comment was posted, and the box and the text of each is unchanged since the tick;
- the plan's boxes match the review's criteria by position.

That step joins the issue's group, `nexkit-<item>`, checks all of this again and merges as an approval does, with the writers who confirmed named in the round's comment. A tick made while an implement round runs counts for nothing, so the writer ticks again after its review. A repository's [workflow file](workflow-file.md#workflow-file) must pass these edits through; `nexkit doctor` reports one that does not.

When a rate limit, a server error or a dropped connection stops a read of that short run, it shows a waiting line on the issue and runs again once. Any other error, or a second stop, gets a reply on the issue with the error that says to approve the pull request ([Failure handling](failure-handling.md#failure-handling)).

A pull request that a person merged or closed before the step ran is left as it is, and nobody is mentioned. Its round comment stays as it was. With autopilot, each sweep also sends a `step` run that merges a `merge_refused` pull request that GitHub reports as mergeable (see [Merge after a person's part](merges-and-waits.md#merge-after-a-persons-part)).

### Resolving conflicts

When the base branch moves, NexKit checks its open pull requests for conflicts with GitHub's own mergeability check, so no code is checked out. A conflicting pull request gets an automatic fix round, shown as `fix (auto, conflicts)`, with the note to merge the base branch and keep both sides. One that merges cleanly is left alone. The limits and the blocked choices are in [Conflicts with the base branch](merges-and-waits.md#conflicts-with-the-base-branch).

The check runs at a push to the default branch, through the `push` trigger, in each sweep (see [What starts a sweep](work-without-a-command.md#what-starts-a-sweep)), and on the hourly schedule. NexKit's own merge starts no `push` workflow, so `report` checks right after it. The check decides from stored state alone. So a pull request whose round failed, or ended waiting for CI, gets no conflict round. A round held back while another ran starts when that round ends, unless it failed.

While GitHub has not worked out mergeability after the base branch moved (`mergeable` is `null` for half a minute), the check decides nothing for that pull request. The next sweep or check asks again.

When GitHub refuses an automatic merge because the pull request conflicts, the round that tried it starts a conflict round at once. Its own comment still says running, so it does not count as a running round.

A sweep stores the start on the pull request's latest round before it sends it, so a sweep that looks before the new round posts its comment does not start it twice. A pull request with no round comment has nowhere to record the start, so its round is sent without a record.

When GitHub refuses the dispatch, the sweep logs a warning and mentions nobody. The record stays, and the base commit counts as tried. A later sweep sends the round once more, once the round's comment is older than `autopilot.lost_after_minutes` and no round followed it. That needs no move of the base branch, and it works with autopilot on or off.

The round is sent again once for each base commit, so a dispatch that keeps failing does not repeat forever. With autopilot on, a round whose outcome an autopilot sweep sends itself is left to that sweep (see [Runs that never end](work-without-a-command.md#runs-that-never-end)).

A pull request is left alone while its latest round is paused at the usage limit, or while a round runs or is on its way. That includes an automatic fix round that a round started. It merges the base branch itself, and a new run would replace a command waiting behind it.

A round that started the next one, which has not run within six hours, holds nothing up. While the implement round that opened the pull request runs, the conflict round waits for it (see [One run at a time](how-it-works.md#one-run-at-a-time)). A sweep skips a pull request that autopilot started a command on in the same sweep. The end of the round that held it back starts the round, if still needed.

A conflict round that the engine refuses ends with no comment (see [Conflict rounds used up](needs-a-person-rounds.md#conflict-rounds-used-up)).

When the round starts and git merges the base branch cleanly, the round ends at once without running an agent, unless GitHub still reports a conflict. In that case the round pushes git's merge alone (see [Which view decides](base-branch.md#which-view-decides)).

When two starters look at the same moment, such as a push and a sweep, both may start one. The second waits behind the first in the item's group. If the first ended on the same base commit, `route` lets the second run nothing. It asks the engine nothing, so the item's stored state stays as the first round left it.

### Stopping a round in its checks or review

Each of these checks (the `push` trigger, the check after NexKit's own merge, and a sweep) also looks at the running round of each open NexKit pull request, or at the implement round that opened it. When that round's run is in its checks or review, so that only `shards`, `verify`, `combine` or `review` jobs still run, and the base branch moved so that the round cannot lead to a merge, NexKit stops the run and starts the round that can, at once:

- The head under check conflicts with the base branch. NexKit starts the conflict round without waiting for the run to end.
- The base branch's rules want pull requests up to date, and the head does not contain its tip. NexKit brings the branch up to date and starts `/nexkit review`, as for a merge refused because the branch is behind. The approval carries over when the change is the same.

A round in `agent`, `publish` or `report` is never stopped: its agent time and patch are worth more, and its report ends it. Nor is a run still queued. Neither is a run whose head still contains the base branch's tip, or whose base branch does not want pull requests up to date.

A push to the branch of an open pull request sends no event in the workflow that `nexkit init` installs, since GitHub refuses `pull_request_target` on public repositories unless an Actions policy allows it. `nexkit doctor` asks to remove that trigger from a workflow that kept it. The round notices the push itself, as the second item below says. A push that lands after `report` read the head is noticed only by the merge, which names the head it reviewed, so a head that moved never merges unreviewed: it gets `/nexkit review` instead ([When a run fails](failure-handling.md#failure-handling)).

- **A push stops the round of the old head.** Before it sets a status or posts a review, `report` reads its pull request's head, as [D25](decisions/d25-work-is-recorded-before-its-dispatch-and-the-sweep-alone-sends-again-what-no-run-carries-out.md) says. This holds for a go, fix or review round, whether the pull request is NexKit's or a person's own. When a push moved the head during the checks or the review, `report` stops its own round, and no review of the old head is posted, even when the push came during the review.
  - A round whose commit conflicts with the base branch ran no checks or review, and is not stopped.
  - A head that cannot be read, a closed pull request and a fork leave the report as it is.
  - A workflow that kept the old `pull_request_target` trigger also stops the round on the event of a push. `route` starts that stop only for the action `synchronize`. A fork, a closed pull request and any other action start nothing, and the run's log says why.
- **The review job's read.** For an open pull request of the repository, the review job reads the head in its context step, with its read-only token. Its agent step compares the head with the commit it checked out, and a head that differs runs no review agent.
  - The job prints why and writes a review result with status `moved`, zero tokens and both shas, and no `run.json`. A push during the checks so spends no agent time on the old head.
  - `report` still decides from its own read of the head, and never trusts the `moved` result, which an agent could rewrite. When it finds the head unmoved, such as after a force-push that moved it back, it shows the result as a transient review error, and the review runs again after its wait ([Transient errors](merges-and-waits.md#transient-errors)).
  - A closed pull request and a fork are not read, since `report` stops no round of theirs. Their review runs as before.

What follows applies to either stop.

When the round runs only its checks or its review, NexKit asks the engine what the new head leaves, and stops the run only when the engine cancels the work on the old version. A fix round whose own push made the head is no such case, since the engine holds that head already, so its checks go on.

What follows the stop depends on the writer. When a writer's `/nexkit` comment on the pull request, or on the issue of a NexKit pull request, was posted after the round started and no run has taken it yet, that command carries on and NexKit sends nothing, because a run of NexKit's own would replace the run that waits for it. The stopped round's comment then names that command, unless it is `/nexkit review`, which reviews the new head.

With no such comment, NexKit starts `/nexkit review` as an automatic round, and its run stores the new head before it checks it. The comment says which round reviews the new head and mentions nobody. When GitHub refuses the dispatch, the round stays `superseded` with the review stored, and nobody is mentioned. A sweep sends the review once more after `autopilot.lost_after_minutes`. An automatic fix round that a person's push stops keeps its count against `fix.max_auto_rounds`.

When the event stops the round, NexKit cancels the run with the jobs that would follow a cancellation, so neither `report` nor `finish` runs. When `report` stops its own round, it cancels nothing, since that would cancel the report.

The stop saves the stopped round's record before it dispatches anything: the review of the new head, the conflict round or the review after the update is its `next`. That holds when the event stops the round and when `report` does.

A `report` that runs again in the same run finds its round stopped, writes nothing new and sends that review once. The stopped round records the tokens of the agents that ran. A push during the checks leaves no review agent, so a review round records none, and a push during the review leaves the review agent's tokens on the round.

The round shows outcome `superseded`, checks and review `not run`, and a comment that says why it stopped and what started instead. Its commits show an error on `nexkit/checks` and `nexkit/review`. It is not a run a person cancelled, so it counts against neither `fix.max_auto_rounds`, which an automatic fix round gives back, nor `conflicts.max_rounds`. Nothing retries it. The round it starts counts against `conflicts.max_rounds`. When none is left, NexKit leaves the round to end by itself.

When the next round cannot start, such as when GitHub refuses the update of the branch, the round ends as `stop_failed`, and a person starts the next round. A dispatch that GitHub refuses after the record is saved is no such case: the round stays `superseded` with its `next`, and a sweep sends it again. The result of the stopped round is not kept. The round could not lead to a merge, and a failure in the pull request's own code shows again on the new head.

With `parallel_checks`, NexKit also keeps which checks passed. It reads each finished check job's `nexkit-checks-<group>` artifact before it cancels the run, and the round's marker records each check that passed on the head it stopped. A job that checked another commit, or whose artifact cannot be read, adds nothing. Those checks get that commit in the next rounds' `NEXKIT_CHECK_VERIFIED_SHA`, so they can skip work their paths do not need (see [Skipping work that a change cannot affect](checks.md#skipping-work-that-a-change-cannot-affect)). They still run, and decide by themselves.
