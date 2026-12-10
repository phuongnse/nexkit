# When a person is needed

This page is for a person whom NexKit mentioned on an issue or pull request, or whom `nexkit status` lists under *Needs a person*. After it, you know what each stop means and what to do there.

For the stops of a plan, see [When a plan needs a person](needs-a-person-plans.md). For an issue that autopilot leaves waiting, see [When autopilot waits](autopilot-waits.md). For failed setup, commands and runs, see [Troubleshooting](troubleshooting.md).

## When NexKit waits for a person

NexKit mentions `notify` at most of these stops, and `nexkit status` lists each item under *Needs a person* with its reason. A few results are for a person to check, not work to do. Each entry says what the person who decides, or a session working for them, does (see [Who does what](how-it-works.md#who-does-what)).

Never guess a cause. A cause counts only when a run log, a trace or a result file shows it.

### What a mention says

Every mention, and every reason under *Needs a person*, says what to do, why NexKit does not do it itself, and where to look. The mention for each outcome of a run, and for an engine refusal, is:

| Outcome | `@owner a person is needed: …` | It also names |
|---|---|---|
| plan with questions | answer the plan's questions with `/nexkit plan <answers>`. The plan asks for decisions that are the owner's to make | every question, with its options |
| plan too large | split the issue by hand into parts that each fit one session, with the `request` skill, then comment `/nexkit split` on it, or make it smaller and comment the change on it. The plan says the issue is too large for one session | |
| plan finds no change | check the plan's finding, then close the issue, or comment `/nexkit plan <what still needs changing>`. The plan finds that no change is needed, and NexKit closes an issue by itself only with autopilot | |
| plan or round needs protected paths | make the change in the protected paths (…) by hand, as the plan says, then comment `/nexkit plan` to plan what is left. Only a person changes protected paths | the paths |
| a recommended close | answer the questions: an answer that is the option to close the issue closes it as not planned. The agent recommends closing the issue, and NexKit closes it by itself only when that is a round's one recommendation, with its finding that no change is needed | |
| `agent_blocked` | answer the questions in the run's comment with `/nexkit plan <answers>`, or `/nexkit go <answers>` when they leave the plan as it is (on a pull request: only the plan). The agent stopped at a decision that is the owner's to make | every question, with its options |
| `agent_blocked`, on a pull request, a new plan recommended | answer with `/nexkit plan <answers>` on the issue to plan it anew. The agent stopped at a decision that is the owner's to make. The round recommends changing the issue's scope, which only a new plan carries out, and a new plan would leave the open pull request behind | every question, with its options |
| `agent_blocked`, nothing to answer | read why the agent stopped in the run's comment, then answer with `/nexkit plan <changes>` (on a pull request: read why the agent stopped in the round's comment, then comment `/nexkit fix <instructions>` on the pull request, or `/nexkit plan <changes>` on the issue to plan it anew). The agent stopped before it finished and asked no question, and NexKit never runs a blocked round again by itself | |
| `agent_error` | read the error in the run's comment and log, remove its cause, then post the command again once autopilot's sweep lets the run go. The run stopped on an error, and NexKit runs a command again by itself only after an error of the service, the network or the runner. | the error |
| `agent_error`, out of time | comment `/nexkit plan` to split the issue into parts that each fit one session, or raise the stage's `timeout_minutes`, then post the command again. The agent ran out of time before it finished. | |
| failed `/nexkit go` | read the run's comment and log for why `/nexkit go` failed, then comment `/nexkit plan`. The last `/nexkit go` failed | |
| `agent_failed` | read the agent job's log for why it ended, then post the command again once autopilot's sweep lets the run go. The agent job ended without a result, so NexKit had nothing to go on. | |
| `publish_failed` | read the publish job's log, remove the cause, then post the command again once autopilot's sweep lets the run go. NexKit could not publish the result. | the error |
| `review_failed` | comment `/nexkit review` to run the review again. The AI review did not complete, and NexKit runs it again by itself only after an error of the service, the network or the runner | the error |
| `review_failed`, cannot sign in | fix the review agent's secret, then comment `/nexkit review`. The AI review could not sign in, and another try stops the same way | the error |
| `needs_human` | comment `/nexkit fix <instructions>` for what still fails, push a commit yourself, or close the pull request. Checks or review still need attention, and no automatic fix rounds remain | the failing checks, the number of blocking findings and where the first one is |
| `recheck_failed` | check what the fix agent found outside the code, then comment `/nexkit review` once it works again, or `/nexkit fix` with evidence that the code is the cause. The checks or review still fail on the same commit after the fix agent found a cause outside the code | what the agent found |
| `retry_failed` | post the command again once the cause has passed. The run stopped on a transient error again after every wait of `retry.wait_minutes`, such as `4 times, the last after every wait of retry.wait_minutes`, or at once with `retry.wait_minutes` empty | the last error |
| `conflicting` | comment `/nexkit fix` on the pull request, with any rule the conflict needs. Its commit conflicts with the base branch, and NexKit started no round to resolve it | |
| `ready`, with `merge.auto` off | review the pull request, then merge it or close it. Checks and the AI review passed, and with `merge.auto` off a person decides the merge | |
| `ready`, with checklist items a person decides | decide the checklist items in the round's comment: approve the pull request to accept them, which NexKit then merges (with `merge.auto` off, then merge it), or comment `/nexkit fix <what to change>`. Only a person decides them, and the review found them not met | every item, with what the review found; and every criterion the review could not verify |
| `ready`, with criteria the review could not verify | confirm from the diff and the checks the acceptance criteria that the review could not verify, then merge the pull request; with `merge.auto`, approve the pull request, which NexKit then merges | every criterion |
| `merge_refused` | what unblocks the merge, and the rule that refused it, such as `approve the pull request as a code owner (@owner), which NexKit then merges. GitHub requires a code owner's review for this file, and NexKit's App cannot review its own pull request: docs/reference/ui-glossary.json (+6 −0, owned by @owner)`: see [The automatic merge was refused](#the-automatic-merge-was-refused). When the round recorded no rule, the mention says: read GitHub's answer in the round's comment, then merge the pull request yourself or change the rule. GitHub refused the automatic merge | the rule, the files and their owners |
| `merge_issue_closed` | merge the pull request or close it. Its issue closed before NexKit merged it, and NexKit leaves the pull request of a closed issue to a person | |
| `pull_closed`, reopened | approve the pull request, which NexKit then merges, or comment `/nexkit review` on it. It was closed when its round was to merge it, and reopening it starts nothing by itself. A pull request that stays merged or closed needs nobody | |
| `agent_untrusted` | read the issue, and comment `/nexkit trust` on it if you trust it. Someone without write access edited it after a writer vouched for it, so NexKit does not act on its text | |
| `merge_untrusted` | read the issue, and comment `/nexkit trust` on it if you trust it. Someone without write access edited it after a writer vouched for it, so NexKit does not merge its pull request | |
| `close_failed` | close the issue yourself. No change is needed, but GitHub refused NexKit's close (when NexKit's engine refused to decide the end, the mention gives [its refusal](#nexkits-engine-refused-to-decide-the-next-step) instead) | the error |
| `on_base_failed` | close the pull request and its issue yourself. The base branch already holds this change, but GitHub refused NexKit's close (when NexKit's engine refused to decide the end, the mention gives [its refusal](#nexkits-engine-refused-to-decide-the-next-step) instead) | |
| NexKit's engine refused to decide | read why below, then carry the issue on with `/nexkit plan` or `/nexkit go`, and report a NexKit issue with the refusal if that command is refused the same way. NexKit's engine refused to decide its next step: see [below](#nexkits-engine-refused-to-decide-the-next-step), where the step also depends on the cause | the engine's refusal |
| `paused`, not resumed | post the command again once the usage limit has reset. The agent hit its usage limit, and NexKit does not resume this run | |
| `retry_waiting`, long past its time | post the command again, and check that NexKit's workflow has its `schedule` trigger. It was to run again after a transient error, and no run started it | the time it was to run |

A `/nexkit go` with no pull request that failed names `/nexkit plan`.

Without autopilot no sweep lets a stored run go, so `agent_error`, `agent_failed` and `publish_failed` say to delete the issue's `### NexKit state` comment first, or to push a commit to a pull request, then comment `/nexkit review`.

Questions, checklist items and criteria to decide or confirm are listed whole, as the comment lists them, so a person decides from the mention alone. Only a list longer than `LISTED_LIMIT` (`nexkit/report.py`) characters ends early, at the end of a word. The mention then says so and names the comment that has the list whole. `nexkit status` gives the same reason, one item to a line.

Text that an agent, GitHub or a person wrote is quoted whole, in a code span when it is one short line, else in a fenced block ([Agent output](security.md#agent-output)). A login goes in a code span, so a mention reaches only `notify`. Autopilot reasons do too: `opened by @someone, who cannot write to the repository`.

### Publishing failed after `/nexkit go`

Read the quoted error and the `publish` job's log. A server error, rate limit or dropped connection is not the cause: `publish` retries those, and NexKit runs the command again after each wait of `retry.wait_minutes` (see [A run kept stopping on a transient error](#a-run-kept-stopping-on-a-transient-error)). When the base branch was force-pushed, the same `/nexkit go` implements the plan again (see [the troubleshooting entry](troubleshooting.md#which-is-no-longer-on-main)). Otherwise find the cause, such as a branch rule or a missing App permission, then comment `/nexkit plan`, which plans the issue again.

### A question without a recommended option, or asked again

Answer every question in one comment, one line each:

- A plan's questions, or a blocked `/nexkit go`'s: with autopilot, comment the answers on the issue, and the next sweep plans again with them (see [Autopilot waits after a `/nexkit go` that was blocked or failed](troubleshooting.md#autopilot-waits-after-a-nexkit-go-that-was-blocked-or-failed)). Without autopilot, comment `/nexkit plan <answers>`, or for a blocked `/nexkit go` whose answers leave the plan as it is, `/nexkit go <answers>`. An option marked *(needs a new plan)*, such as splitting the issue, always takes `/nexkit plan`.
- A blocked round on a pull request: `/nexkit plan <answers>` on the issue, as `/nexkit fix` is refused then.

To close the issue through an answer, pick the option marked *(NexKit closes the issue as not planned)* and comment `/nexkit go <that option>` or `/nexkit plan <that option>`. With autopilot, the option alone also works from a writer. Write it as its text, give or take case, quotes and a final full stop, or as its number when NexKit asked one question.

NexKit then closes the issue as not planned, with a comment that quotes the answer and links the run or plan that asked, and runs no agent. An answer that says more goes to the next round as a note.

While a NexKit pull request for the issue is open, close both yourself. Agents offer closing only as such an option; a round on a pull request never offers it.

When a question comes back, the recommended option did not settle it. Read what is new in it, and answer from the plan, the issue and the docs, not with the same option again. To wait for another issue, mark the issue *blocked by* it (see the [`request` skill](../skills/request/SKILL.md)). With autopilot, it is planned again once that issue closes. A question that asks you to download or attach a CI run's files is answered as [Evidence from a CI run is missing](#evidence-from-a-ci-run-is-missing) says.

### A run kept stopping on a transient error

NexKit already ran the command again after each wait of [`retry.wait_minutes`](merges-and-waits.md#transient-errors), and the comment lists every error. Read them and the run logs. When the cause has passed, post the same command again. Otherwise wait, since another run stops the same way. After the last wait, the run ends as `retry_failed`.

When the stops were results that did not fit the schema, the cause is the model: post the command once more, and if it stops the same way, use a stronger model for that stage. When a service that the repository's `setup` downloads from has outages longer than the waits, add longer waits, such as `[15, 30, 60, 120, 240]`.

While the command waits, its comment shows ⏸️ with the time, and `nexkit status` lists it as `retrying`. Nobody needs to act. A command posted meanwhile replaces the wait.

### No automatic fix rounds left

Read the failing checks' output, the round's `nexkit-checks` artifact or the review's findings. When the same check failed the same way in the last rounds, ask for the cause first: `/nexkit fix Find the cause of the <check> failure from the result files first, with evidence, then change code only for that cause.` Otherwise post `/nexkit fix` with the review's blocking findings and its unmet criteria. When this stop comes often, `fix.max_auto_rounds` may be too low.

### A round ended as `recheck_failed`

The fix round found a cause outside the code, and the checks failed again on the same commit (see [The agent finished without changing any files](troubleshooting.md#the-agent-finished-without-changing-any-files)). Check the service or registry that the finding names, in the run log. When it works again, comment `/nexkit review`. When the result files show that the failure comes from the code after all, post `/nexkit fix` with that evidence.

### A command got the reply that the implement round still runs

The command, or *Request changes* review, did not run. Post it again once the `/nexkit go` run that opened the pull request has ended (see [One run at a time](how-it-works.md#one-run-at-a-time)). With the workflow's `item` job, the run waits in the queue instead, so this reply comes only from a workflow without it: run `nexkit doctor`.

### An issue closed as `no_change` that still needs a change

Check the finding and its evidence, such as that the failing test passes on the default branch after the commit it names. For a failure from outside the repository, check that the logs name the outside cause, and that the run linked as *Passed since* ran the same jobs. When the evidence contradicts the finding, reopen the issue and comment `/nexkit plan <what still needs changing, with the evidence>`.

A blocked round closes its issue only when its one question's recommended option is the one its `closes` names, so a round that recommended waiting never closes it.

### A pull request closed as `already_on_base` whose change is not on the base branch

NexKit closes a pull request this way only when GitHub shows it changes no file against its base branch, so the base branch now holds its change. The round's comment names the commit that brought the change, when NexKit can tell one. When the issue still needs a change, reopen the issue and comment `/nexkit plan <what still needs changing, with the evidence>`.

### Conflict rounds used up

The pull request had `conflicts.max_rounds` automatic conflict rounds, and no more start by themselves. When the last one was blocked on a choice, answer it with `/nexkit plan <decisions>` on the issue, as `/nexkit fix` is refused then. Otherwise comment `/nexkit fix` yourself, with any rule the conflict needs, such as which side's numbering to keep. A round that ended as `conflicting` is the same case: its commit conflicted with the base branch, so its checks and review did not run.

### A round ended as `stop_failed`

The base branch moved while the round ran its checks, so they could not lead to a merge. NexKit stopped the round, but the round that should follow did not start. The comment says why, such as an update of the branch that GitHub refused. Comment `/nexkit fix` when the pull request conflicts with its base branch. Otherwise comment `/nexkit review` after merging the base branch into it.

### A round needs a manual merge

The merge that the round needs, for a conflict in a protected path, is one NexKit cannot publish, so the round stopped before its agent (see [the troubleshooting entry](troubleshooting.md#conflicts-with-main-in-protected-paths)):

1. Merge the base branch into the pull request's branch yourself, in a separate worktree, and resolve the conflicts.
2. Run the repository's `setup` and `checks` commands locally.
3. Push to the branch, then comment `/nexkit review`.

### An implement or fix round ran out of time again

NexKit already asked for one split plan, and a part inherits the time-outs of the issues above it (see [Parts of a split](autopilot.md#parts-of-a-split)). Do not split it again blindly. Read the plan, the run log and the result files in the round's `nexkit-checks` artifact. When they show why the round did not finish, comment `/nexkit plan <the cause, with the evidence, and the smallest change that removes it>`.

When they show no cause, find it first, for example by running the slow check locally; then split the issue by hand with the `request` skill and comment `/nexkit split` on it, or comment a smaller plan. NexKit splits no issue again at the deepest level of parts that [Parts of a split](autopilot.md#parts-of-a-split) allows.

### A usage-limit pause with an unknown reset time

NexKit does not resume it (see the [usage limit entry](troubleshooting.md#the-agent-stopped-at-the-accounts-usage-limit)). Comment the command again after the reset.

### Every run misses a cache

The *Restore caches* step lists each entry as missed. Check that a workflow on the default branch uses [NexKit's cache action](configuration.md#caches), which `nexkit doctor` names, and that it succeeds: the cache is saved only at the end of a successful job. The job's log says whether a run saves or only restores. Hand-written `actions/cache` steps must repeat each entry's paths and key files in the same order.

### A checklist item waits for a person's decision

The review found a [checklist item that a person decides](configuration.md#review-checklist) not met, such as a change that accepts a risk. No fix round starts for it, since a fix cannot meet it without undoing the change. Read the item and the review's evidence in the round's comment.

To accept it, approve the commit the round reviewed. NexKit then turns `nexkit/review` green and, with `merge.auto`, merges the pull request. With it off, merge it yourself. After a new commit, wait for its review and approve again: an approval of a commit that is no longer the head merges nothing. To reject it, comment `/nexkit fix <what to change>`, or close the pull request.

### A review gave no answer for a checklist item

A review must answer every item of [`review.checklist`](configuration.md#review-checklist), so this one gave no verdict and nothing merged. Comment `/nexkit review`. When it happens again, read the item in the run's prompt. An item that says two things at once, or that the diff cannot show, is hard to answer, so reword it.

### The review job errored

NexKit already ran the review again after the waits of `retry.wait_minutes`, after a transient error or a review that left no result. The round's comment says why. Comment `/nexkit review` to try again, unless the comment names an authentication error that NexKit does not treat as transient. Fix the review agent's secret first, since another try stops the same way (see [The AI review did not complete](troubleshooting.md#the-ai-review-did-not-complete)).

### The automatic merge was refused

The round's comment says why, and NexKit handles the refusals that pass (see [Automatic merge was not possible](troubleshooting.md#automatic-merge-was-not-possible)). While a pull request waits for required checks (`merge_waiting`), a failing required check gets an automatic fix round, and a new commit gets `/nexkit review`, so nobody needs to post either. A person is needed only:

- when a required check failed and no automatic fix round is left: see [No automatic fix rounds left](#no-automatic-fix-rounds-left);
- when the checks neither passed nor failed within the time that [Autopilot](autopilot.md#autopilot) gives them: find out why from their runs, start them again if needed, and comment `/nexkit review` once they can pass;
- when its issue left autopilot's scope, since only sweeps try the merge again: merge it yourself, or bring the issue back into the scope.

For any other rule, the round's comment and the mention say what unblocks the merge, under *What unblocks it*. Then an approval by someone with write access merges the pull request, as [Merge after a person's part](merges-and-waits.md#merge-after-a-persons-part) says. An approval starts nothing while the workflow's `pull_request_review` trigger lets only *Request changes* reviews through, so update it as `nexkit init` writes it. `nexkit doctor` checks it.

NexKit reads the base branch's rules, the pull request's reviews, files and conversations, and the repository's merge settings. It names what blocks the merge:

- **a code owner's review**: the files that need it, with their lines added and removed and their owners from the base branch's `CODEOWNERS`, leaving out a file whose owner approved. A code owner approves the pull request, since NexKit's App cannot review its own. A team counts as not approved, since NexKit cannot tell who is in it;
- **required approvals**: how many the rule wants and how many there are;
- **a review that requests changes**: its reviewer approves or dismisses it;
- **open review conversations**: resolve them;
- **a draft, a merge queue, signed commits, a required deployment, or squash merges not allowed**: the step each needs.

Classic branch protection, which NexKit's token may not read, is named from GitHub's review decision and its words. Any other refusal quotes GitHub's answer: merge the pull request yourself, or change the rule.

### An approved pull request has criteria the review could not verify

Check each listed criterion as [Reviewing a pull request](how-it-works.md#reviewing-a-pull-request) says. When a test or a check could show it, comment `/nexkit fix Add tests that show these criteria, so the review can verify them: <criteria>`. When nothing can, the person who decides confirms the criterion from the diff and the check results, then merges.

### A stored agent run never started

The mention names the run's id, and says that its state was stored more than `autopilot.lost_after_minutes` minutes ago, that the run never started and that no run will carry it out. A sweep let the run go, and either the last review of the head did not pass or the run was a plan, implement or review run.

Comment the command that the mention names, such as `/nexkit fix` on the pull request, or `/nexkit review` or `/nexkit plan` on the issue, or push a commit yourself. `nexkit status` lists this reason in place of the earlier reason of the round's comment. See [A stored agent run that never started](work-without-a-command.md#a-stored-agent-run-that-never-started).

### NexKit's engine refused to decide the next step

NexKit's engine decides what an issue or pull request does next. When it refuses to decide, the mention and `nexkit status` under *Needs a person* quote its reason: "NexKit's engine refused to decide its next step: `…`". The step in front of the reason depends on the cause of the refusal, and never names a command that the same cause would refuse again. Below, `#N` stands for the number of the issue's open NexKit pull request.

- **Someone else changed a comment of NexKit.** Without an open pull request, the step is "read the comment, then carry the issue on with `/nexkit plan` or `/nexkit go` on it, which set the comment aside, or delete the comment to hand the issue back to autopilot". With pull request #N, it is "read the comment, then delete it, since no command sets a changed comment aside while NexKit pull request #N is open". See [A comment of NexKit was changed by someone else](#a-comment-of-nexkit-was-changed-by-someone-else).
- **GitHub or the configuration could not be read.** Without an open pull request, the step is "once GitHub answers again and NexKit's configuration loads, carry the issue on with `/nexkit plan` or `/nexkit go`". With pull request #N, it is "once GitHub answers again and NexKit's configuration loads, comment `/nexkit review` on pull request #N".
- **The host cannot carry out the engine's answer, or the stored state does not fit what it was asked.** With or without a pull request, the step is "report a NexKit issue with the refusal below, as docs/troubleshooting.md#nexkit-stopped-on-exception says; no command carries the item on". No command clears this cause, so the reply names none. See [NexKit stopped on `<exception>`](troubleshooting.md#nexkit-stopped-on-exception).
- **The engine refused an event.** Without an open pull request, the step is "read why below, then carry the issue on with `/nexkit plan` or `/nexkit go`, and report a NexKit issue with the refusal if that command is refused the same way". With pull request #N, it is "read why below, then carry pull request #N on with `/nexkit fix <instructions>` or `/nexkit review` on it, which also checks a commit that you pushed to its branch, and report a NexKit issue with the refusal if that command is refused the same way".

The reply to a writer's command that starts nothing never names that command as a step while its cause holds. It says to comment the command again only once the cause ends: the item's agent run has ended, or an autopilot sweep has let a run go that never started. A push alone starts no run: comment `/nexkit review` after it.

With an open NexKit pull request, the reply points to `/nexkit fix <instructions>` or `/nexkit review` on the pull request, never to `/nexkit plan` or `/nexkit go`. It names the item's state or its agent run that has not started. For autopilot's issues it adds the sweep of [A stored agent run that never started](work-without-a-command.md#a-stored-agent-run-that-never-started).

With no pull request, the reply names the run to wait for. After a refused `/nexkit go` with no run pending, it names `/nexkit plan`. In any other case, it says to report a NexKit issue with the refusal.

### Evidence from a CI run is missing

NexKit downloads the evidence of the CI runs that an issue names (see [Evidence from CI runs](checks.md#evidence-from-ci-runs)), so never answer a question by downloading or attaching a run's files. Read the round's *Collect issue context* log, then:

- When the run was not named, post the command again with the CI run's link in its note, such as `/nexkit fix <run link>` or `/nexkit plan <run link>`. Link the CI workflow's run, not a NexKit run, since NexKit's own runs never count.
- When the download failed for a transient reason, post the command again.
- When the artifacts expired, the evidence is gone: reproduce the failure, or decide without it.

### A comment of NexKit was changed by someone else

The reason under *Needs a person* names who changed which comment of NexKit's, on the issue or on its pull request. Anyone with write access, and any token, can edit the App's comments. So NexKit reads a comment's markers only when, by its edit history, no one but the App ever changed it. While such a comment is there, autopilot starts, merges and fixes nothing for the item, since its state, run or answers records may not be NexKit's.

Ticking or clearing a task-list checkbox, such as a plan's acceptance criterion, is no change: the comment stays NexKit's and the item goes on. Any other edit is one, and so is a revision whose text GitHub no longer shows.

Read the comment and its history. Then either:

- Delete the comment, which hands the item back to autopilot. A deleted pull request state comment starts the state again from nothing, including the count of automatic fix rounds, so check that `fix.max_auto_rounds` still bounds what you want. A deleted `### NexKit state` comment of an item is stored again by the item's next run, as a new work item, and nothing of the old one is kept. Until then, NexKit takes none of the item's comments, reviews or labels.

  When the issue's NexKit pull request is open, the new item takes it as its change, at its head commit. `/nexkit fix` or `/nexkit review` on that pull request then carries the item on, without closing it. The counts, plan and review record of the old item are not restored.
- Carry the item on yourself with `/nexkit plan` or `/nexkit go` on the issue, while it has no open NexKit pull request. The command sets the changed `### NexKit state` comment aside: its text becomes a note that holds no marker, and the edit history keeps what was written. NexKit then stores the item's state again from the first state in a newer comment. The old counts are not restored. With an open pull request the commands are refused, so delete the comment.

  `/nexkit go` does the same when someone changed the latest plan comment after the state was stored. It implements the latest plan that no one changed, or works from the issue alone, and never reads the changed plan. Autopilot still waits until someone deletes the changed comment, so each later step is yours.

`/nexkit trust` does not clear it: it vouches for an issue's text, not for NexKit's records.
