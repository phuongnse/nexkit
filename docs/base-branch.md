# When the base branch moves

This page is for people who use NexKit on a repository and see a round merge its base branch, wait for the default branch or close a pull request. After reading it, you know what the round did and when to act.

| What happened | What NexKit does | Read |
| --- | --- | --- |
| The base branch moved while the agent worked | Starts the pull request at the agent's base commit, and merges the new tip if required | [Moved while the agent worked](#a-base-branch-that-moved-while-the-agent-worked) |
| The pull request conflicts with its base branch | Resolves the conflict in a fix round, or waits for your answer | [Conflicts](#conflicts-with-the-base-branch) |
| Checks fail, and the base branch has fixed the failure | Merges the base branch, then runs the fix round | [Failing checks the base branch fixed](#failing-checks-the-base-branch-fixed) |
| Checks fail as the default branch does, and autopilot's `bug` issue is open | Starts no fix round, and waits for the default branch | [Failing checks the default branch has](#failing-checks-the-default-branch-has) |
| The base branch moved after an approval | With `conflicts.auto_resolve`, merges the base branch on GitHub | [A pull request brought up to date](#a-pull-request-brought-up-to-date) |
| The base branch already holds the change | Closes the pull request and its issue as completed | [A pull request brought up to date that changes nothing](#a-pull-request-brought-up-to-date-that-changes-nothing) |

## A base branch that moved while the agent worked

This section covers a base branch that moves while an implement or fix round runs.

An implement round starts its pull request at the base commit the agent started from, so the patch always applies. The pull request is then behind its base branch, which GitHub shows. It catches up only when its base branch's rules want it up to date, or when it conflicts with the base branch. An automatic fix round after failing checks also merges the base branch, as does a fix round whose `setup` fails on a head behind its base ([Failing checks](#failing-checks-the-base-branch-fixed), [Transient errors](merges-and-waits.md#transient-errors)). Otherwise it stays behind, and a person's `/nexkit fix` alone does not merge the base branch.

Before it pushes an implement or fix round's commit, `publish` compares it with the base branch's tip, using git and no repository code. Branch protection can require up-to-date branches if a repository wants every round to include the latest base: `publish` then merges the base branch's tip after the round's commit when it merges cleanly. There are three outcomes:

- **Up-to-date rules.** When the base branch's rules want pull requests up to date (GitHub's *Require branches to be up to date before merging*), `publish` merges the tip after the round's commit when the two merge cleanly, so the round checks a head that can merge ([Automatic merge](merges-and-waits.md#automatic-merge) gives the reason). The round's comment names the commit. NexKit reads the rule from GitHub's branch rules API, and from classic branch protection's `required_status_checks.strict`, which the App may not read. Without an answer, the rule counts as off, as when GitHub cannot answer.
- **A conflict.** A head that conflicts with the base branch's tip cannot merge, under any rules. With `conflicts.auto_resolve`, `publish` still pushes the commit, but the round skips `verify` and `review`. `nexkit/checks` and `nexkit/review` show an error that says why, and the round's comment says its checks were skipped because the head conflicts.

  `report` starts the conflict round, `fix (auto, conflicts)`, at once, within `conflicts.max_rounds`, as after a merge refused for a conflict. When those rounds are used up, the round ends as `conflicting`, and a person decides. Without `conflicts.auto_resolve`, `publish` pushes the commit alone, and the round checks and reviews that head.
- **Otherwise,** such as when the rules do not want pull requests up to date, or the base branch has not moved, the round publishes its commit alone.

The review judges the pull request's own change, so the extra merge changes nothing it reviews.

## Conflicts with the base branch

This section covers how a round resolves a conflict with its base branch. The settings that start such a round, and its limits, are in [Conflicts with the base branch](merges-and-waits.md#conflicts-with-the-base-branch).

The round works in these steps:

1. At the start of every fix round, the `agent` job checks with `git merge-tree` whether the branch conflicts with the base branch. Only then does it merge the base branch into the working tree, uncommitted. A branch that merges cleanly is not merged, so fix rounds stay small. The one case of a clean merge that an automatic conflict round still pushes is in [Which view decides](#which-view-decides). The exception is an automatic round after failing checks, which merges whenever the base branch has commits the branch lacks (see [Failing checks the base branch fixed](#failing-checks-the-base-branch-fixed)).
2. The prompt lists the conflicted files. The agent resolves the markers with the round's other feedback. When conflicts are the only problem, the round only resolves them. The agent keeps the intent of both sides when one answer is right, such as both sides adding different lines, or one side renaming something the other uses.
3. When a conflict needs a choice, the agent does not guess. A choice is needed when both sides changed the same behaviour differently, or one side deleted code the other changed, and nothing in the plan, the issue, the feedback or the note settles it. The agent returns `blocked`, and NexKit pushes nothing.

   The round's comment lists each open conflict: the file, what each side changed and the question. A person answers on the issue, for example `/nexkit plan Keep main's validation in Program.cs and add this PR's endpoint after it.` `/nexkit fix` is refused while the round waits for answers.
4. When the agent returns `done` but a file that had a conflict still holds a conflict marker, the round ends with the error "The agent left conflict markers in `calc.py`.", naming each such file, and NexKit pushes nothing. NexKit looks for a line that starts with `<<<<<<<`, `|||||||` or `>>>>>>>`, followed by a space or the end of the line, and checks only the files that had conflicts. Like any agent error, it starts no automatic round, and a person decides ([When a run fails](failure-handling.md#failure-handling)).
5. `publish` commits the result as a merge commit. Its parents are the branch head and the exact base commit the agent merged, never a newer tip. It pushes normally, never with force, so the reviewed commits stay. A squash merge keeps the base branch's history clean.
6. The checks and the review run on the merge commit. The round's comment says that the base branch was merged and which files had conflicts.

### Which view decides

GitHub's mergeability check decides that a pull request needs a merge, and git decides how to merge it. The two can disagree. Git follows renames, and GitHub's check does not. When both sides move the same file to the same new path with different contents, git merges cleanly, while GitHub sees an add/add conflict at the new path. The pull request then cannot merge, though a local merge has nothing to resolve.

An automatic conflict round therefore reads GitHub's flag when its context job starts. When git merges the base branch cleanly and GitHub still reports a conflict, the `agent` job runs no setup and no agent. It merges the base branch alone, and `publish` commits that merge as in step 5. The checks and the review then run on the new head. The round's comment says that git merged the base branch cleanly although GitHub reported a conflict.

When GitHub reports the pull request as mergeable, or has not worked it out after the usual wait, a clean merge still ends the round as `up_to_date` with nothing pushed. The same holds when the branch already holds the base branch's tip. A person's `/nexkit fix` merges only when git finds a conflict, or when `setup` fails on a head behind its base.

### The agent's own merge

The fix prompt forbids merging. When NexKit merged nothing, but the agent merged a commit of the base branch anyway, git's `MERGE_HEAD` shows it after the agent ran. NexKit then treats that commit as the round's merge. `publish` makes it the second parent, the protected-path check counts only what differs from git's own merge, and the comment says the base branch was merged. When the agent merged any other commit, or one other than NexKit's, the round ends with an error and publishes nothing.

### Conflicts in protected paths

Conflicts in protected paths stop the round before the agent runs, since the agent may not change those files. Changes that the base branch brings to protected paths are fine. The protected-path check compares the result with git's own merge, so only the agent's edits count. The App may push changes to `.github/workflows/` that a merge brings from the base branch.

## Failing checks the base branch fixed

This section covers a fix round after failing checks, when the base branch has commits the pull request lacks. A check can fail for a reason the base branch has since fixed, such as a flaky test.

An automatic fix round started after failing checks merges the base branch first, conflicts or not. Without a conflict, the prompt says the round merged cleanly, and asks the agent to fix only what still fails. If the agent changes nothing, `publish` pushes the merge alone. An empty patch is valid after a merge, and the next checks run on it.

When the base branch has not moved, nothing is merged. An empty patch is then the error "The agent finished without changing any files.", listing what the agent found.

The one exception is a cause outside the code: a package registry, a service or the network that failed while a check ran. The agent names it, with its evidence, in `cause` and sets `cause_outside`. The round then publishes nothing. Its checks and review run once more on the same commit, within the same run and automatic round. If they still fail, the round ends as `recheck_failed`, and a person decides with the agent's finding in the mention.

Rounds a person starts with `/nexkit fix`, and automatic rounds that only blocking review findings started while the checks passed, merge the base branch only on a conflict, or when `setup` fails on a head behind its base. So, without either, they bring in no base changes that nobody asked for.

## Failing checks the default branch has

This section covers a pull request whose failing checks are the default branch's own failure, and it waits for the default branch.

While autopilot's `bug` issue for a workflow of `merge.after_workflows` or `autopilot.watch_workflows` is open, every pull request branched from the default branch holds that failure. A fix round on each would fix it again in its own way, or change nothing. So a pull request into the default branch whose issue is in autopilot's scope gets no automatic fix round for that failure. It waits instead. [CI on the default branch](ci-on-the-default-branch.md) says what the `bug` issue holds.

- The round ends as `ci_waiting`, uses none of `fix.max_auto_rounds`, waits even when none is left, and mentions nobody. Its comment names the failing checks and the `bug` issue and says nothing is to be done. The state comment, `nexkit status` (its stored state, with a wait that names the issue) and the autopilot sweep name the `bug` issue.
- The issue keeps its place within `autopilot.max_parallel`. The `bug` issue it waits for, and its parts, never wait for a place: they start even when the waiting issues fill the limit. Once started, the `bug` issue counts toward the limit, so nothing else starts beyond it.
- The wait ends when the workflow passes on the default branch again, in its newest run that passed or failed, which must be the reported run or a newer one, or when the `bug` issue is closed. The next sweep then starts `review (auto)`, which counts no fix round, after it updates a head that lacks the default branch's latest commit under `conflicts.auto_resolve`. A conflict follows the conflict policy. A review that still fails gets the usual fix round. [Autopilot](autopilot.md#autopilot) describes the sweep's side.

### When a failure is the same

*The same failure* means that every failing check runs a command that failed in the latest failed attempt the `bug` issue records, and fails the same way. When both sides name failing tests, each test that fails in the check must also fail on the default branch. NexKit's checks are its own, not the workflow's jobs and steps, so it compares commands and tests:

- The issue's report holds, for each failed job, the commands of its `run` steps that failed or timed out, and the tests its error annotations name, as a test reporter titles them. A check is the same when the first line of its `run` is one of those commands, and its tests match those of the jobs that ran it.
- The check names its failing tests from the JUnit XML files in its `results` (see [Result files of failing checks](checks.md#result-files-of-failing-checks)). The `verify` job, which runs the check, records the cases that failed or erred. The `report` job decides and holds a write token. It reads only that record, and parses no file the repository's code wrote.
- A name is compared without case or runs of whitespace. A test named as code, such as `Shop.Tests.OrderTests.Totals(count: 2)` or a JUnit `classname` and `name`, is its class and method: `ordertests.totals`. Any other test is the last segment of its title, after its describe blocks, such as `adds tax` for `Orders > adds tax`. Its file is the annotation's path, the JUnit `file`, or a `classname` that names a file, without folders, line or column. Two titles match when their files match, or when one side names no file.
- A side names no test for a build or lint step, a check without JUnit results, results that name no failed case, more than 200 failing tests, or a report from before NexKit recorded tests. When neither side names a test, the command alone decides. When only one side does, the check fails otherwise than the default branch and gets the usual round. GitHub keeps at most 10 error annotations of a step, so a check that fails more tests than the default branch's annotations name gets the usual round.

A required check that failed when NexKit merged gets the same comparison, at the round's first try or while the merge waits (`merge_waiting`). It is a job of the repository's CI, so its commands are those of its failed `run` steps, from the job's log, and its tests are those its error annotations name. A check that is no job of a workflow run, such as a commit status, names no command and gets the usual round.

A check whose command the workflow does not run, or runs written differently, or that fails a test the default branch passes, is the pull request's own failure and gets the usual round. So does the `bug` issue's own pull request, and those of its parts. Review findings do not count: the round after the wait addresses them too.

## A pull request brought up to date

This section covers an approved pull request whose base branch moved while it waited. With GitHub's *Require branches to be up to date before merging*, it cannot merge until it includes the base branch's tip. With `conflicts.auto_resolve`, NexKit merges the base branch into it on GitHub and starts `/nexkit review` on the new commit. [Automatic merge](merges-and-waits.md#automatic-merge) gives the reason. Before the review agent starts, the `review` job compares, with git and without running repository code:

- The new commit must be a merge of a base-branch commit into the approved commit, as GitHub's update makes it. A commit pushed on top, such as a person's, or a merge of anything else, runs the review.
- The pull request's change against the base commit it merged must be the change the review approved against the base commit it started from, whatever the line numbers. Git's patch id of both diffs decides, with binary content and whitespace counted. So a merge that changed anything of the pull request's own, or a base change next to its lines, runs the review.

When both hold, the review carries over. No agent runs, and `nexkit/review` succeeds with "AI review of abc1234 carried over; the change is the same". The earlier findings stay the last review's, and the round's comment says that the review was carried over.

The checks run on the new commit. A check whose [`unaffected_by`](checks.md#checks-that-a-change-cannot-affect) lists every path changed since it passed gets no runner and counts as passed. If the checks pass, NexKit merges with the earlier approval. If they fail, an automatic fix round starts as after any failing checks, counted in `fix.max_auto_rounds`, and its own review runs as usual. Otherwise the review agent runs, and the comment says why.

A merge with a conflict is a conflict round instead, which the review always follows. A run again after a transient error compares the same way. A `/nexkit review` that a person comments never carries an approval over. A merge that leaves no change of the pull request's own closes it instead, before any review (see [A pull request brought up to date that changes nothing](#a-pull-request-brought-up-to-date-that-changes-nothing)).

## A pull request brought up to date that changes nothing

This section covers a pull request whose change another pull request already landed. Once the base branch merges into it, it changes no file against that branch any more.

So before each round, review or merge try, NexKit asks GitHub whether the pull request still changes a file, as its *Files changed* tab shows. When it does not:

- No round runs and nothing merges. NexKit closes the pull request without merging, and its issue as completed, as a merge would, with its parents under `close_parent_issues`. An issue that a commit of the base branch closes at the same moment counts as closed. NexKit deletes the branch as after a merge (see [Branches of closed work](merged-and-closed-work.md#branches-of-closed-work)). The outcome is `already_on_base`, and nobody is mentioned.
- The round's comment and a comment on the issue say the base branch already holds the change, and name the commit that brought it when NexKit can tell. Outside a fix round, that is the only base commit merged into the pull request since it started that changed a file the pull request's own commits changed.
- A command on such a pull request, from a person or from NexKit, such as `/nexkit review` after a branch update, goes to the `maintain` job. That job closes the pull request and shows the outcome on the latest round. A merge try closes it in its own round, or in the autopilot sweep that tries a waiting merge again.
- A fix round checks again in its `agent` job, since the base branch may have moved. When git's merge of the branch with the base branch's tip gives the base branch's own files, the round runs nothing, and `report` closes the pull request and its issue. The round gives back its automatic round. Git names the commit: the oldest one of the base branch that already holds everything the branch changes.
- `nexkit status` lists the pull request under those NexKit closed without merging, because its issue is stored as `noChange`, and not as waiting for a merge or a person.

A pull request whose own change differs from the base branch, however small, goes on as usual, and so does one that GitHub cannot compare.
