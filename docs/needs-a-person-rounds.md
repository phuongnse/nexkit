# When a round of a pull request stops

Read this page when a round on a pull request ran out of time, used up its automatic fix or conflict rounds, or needs a manual merge. Each section names one such stop, what it means and the step that carries the pull request on.

For the other stops, see [When a person is needed](needs-a-person.md#when-nexkit-waits-for-a-person).

## When a round waits for a person

### No automatic fix rounds left

Read the failing checks' output and the result files in the round's `nexkit-checks` artifact, or the review's findings. When the same check failed the same way in the last rounds, ask for the cause first: `/nexkit fix Find the cause of the <check> failure from the result files first, with evidence, then change code only for that cause.` Otherwise post `/nexkit fix` with the review's blocking findings and its unmet criteria. When this stop comes often, `fix.max_auto_rounds` may be too low.

### A round ended as `recheck_failed`

The fix round found a cause outside the code, and the checks failed again on the same commit (see [The agent finished without changing any files](troubleshooting.md#the-agent-finished-without-changing-any-files)). Check the service or registry that the finding names, in the run log. When it works again, comment `/nexkit review`. When the result files show that the failure comes from the code after all, post `/nexkit fix` with that evidence.

### A command got the reply that the implement round still runs

The command, or *Request changes* review, did not run. Post it again once the `/nexkit go` run that opened the pull request has ended (see [One run at a time](how-it-works.md#one-run-at-a-time)). With the workflow's `item` job, the run waits in the queue instead, so this reply comes only from a workflow without it: run `nexkit doctor`.

### An issue closed as `no_change` that still needs a change

Check the run's or plan's finding and its evidence, such as that the failing test passes on the default branch after the commit the finding names. For a failure from outside the repository, check that the logs name the outside cause, and that the run that the line "Passed on `<branch>` since:" links ran the same jobs. When the evidence contradicts the finding, reopen the issue and comment `/nexkit plan <what still needs changing, with the evidence>`.

A blocked round closes its issue only when its one question's recommended option is the one its `closes` names, so a round that recommended waiting never closes it.

### A pull request closed as `already_on_base` whose change is not on the base branch

NexKit closes a pull request this way only when the base branch already holds its change. It sees that in GitHub's compare, which lists no changed file, or in a fix round's git merge with the base branch, which leaves the base's files unchanged. [How NexKit finds it](base-branch.md#a-pull-request-brought-up-to-date-that-changes-nothing) gives the detail. The round's comment names the commit that brought the change, when NexKit can tell one. When the issue still needs a change, for example because that commit fixed only part of a CI failure, reopen the issue and comment `/nexkit plan <what still needs changing, with the evidence>`.

### Conflict rounds used up

The pull request had `conflicts.max_rounds` automatic conflict rounds, and no more start by themselves. Read the last one. When it was blocked on a choice, answer it with `/nexkit plan <decisions>` on the issue, as `/nexkit fix` is refused then. Otherwise comment `/nexkit fix` yourself, with any rule the conflict needs, such as which side's numbering to keep. A round that ended as `conflicting` is the same case: its commit conflicted with the base branch, so its checks and review did not run.

NexKit posts no reply when its own conflict round is refused for this reason. `nexkit status` gives this step for a change that conflicts, when its stored state waits with `acceptRefused`. A person's own `/nexkit fix` that the engine refuses still gets a reply.

### A round ended as `stop_failed`

The base branch moved while the round ran its checks, so they could not lead to a merge. NexKit stopped the round, but the round that should follow did not start. The comment says why, such as an update of the branch that GitHub refused. A dispatch that GitHub refused is no such case, since a sweep sends it again. Merge the base branch into the pull request's branch yourself, resolving any conflict, then comment `/nexkit review`.

### A round needs a manual merge

The merge that the round needs, for a conflict in a protected path, is one NexKit cannot publish, so the round stopped before its agent (see [the troubleshooting entry](troubleshooting.md#conflicts-with-main-in-protected-paths)):

1. Merge the base branch into the pull request's branch yourself, in a separate worktree, and resolve the conflicts.
2. Run the repository's `setup` and `checks` commands locally.
3. Push to the branch, then comment `/nexkit review`.

### An implement or fix round ran out of time again

NexKit already asked for one split plan, and a part inherits the time-outs of the issues above it (see [Parts of a split](autopilot.md#parts-of-a-split)). Do not split it again blindly. Read the plan, the run log and the result files in the round's `nexkit-checks` artifact. When they show why the round did not finish, comment `/nexkit plan <the cause, with the evidence, and the smallest change that removes it>`.

When they show no cause, find it first, for example by running the slow check locally; then split the issue by hand with the `request` skill and comment `/nexkit split` on it, or comment a smaller plan. NexKit splits no issue again at the deepest level of parts that [Parts of a split](autopilot.md#parts-of-a-split) allows.

### A usage-limit pause that NexKit does not resume

NexKit leaves the command to a person only when `usage_limit.resume` is `false`, or when a run that it resumed without a known reset time stopped at the limit again (see the [usage limit entry](troubleshooting.md#the-agent-stopped-at-the-accounts-usage-limit)). An unknown reset time alone still resumes, after `usage_limit.retry_minutes` ([Resuming after the reset](usage-limits.md#resuming-after-the-reset)). Comment the command again after the reset.

### Every run misses a cache

The *Restore caches* step lists each entry as missed. Check that a workflow on the default branch uses [NexKit's cache action](configuration.md#caches), which `nexkit doctor` names, and that it succeeds: the cache is saved only at the end of a successful job. The job's log says whether a run saves or only restores. Hand-written `actions/cache` steps must repeat each entry's paths and key files in the same order.
