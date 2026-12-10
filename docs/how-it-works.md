# How NexKit works

This page is for people who use NexKit on a repository. After reading it, you can follow a run from command to merge, tell when NexKit needs you, read what it stores and decide what to trust.

1. A person posts `/nexkit plan` on an issue. NexKit adds 👀 to the command and posts a run comment, then the plan. [Stages](stages.md) and [Commands](commands.md) say what each step does.
2. A person posts `/nexkit go` to approve the plan. To change it, they post `/nexkit plan` with their answers.
3. NexKit implements the plan in a pull request, runs the checks and an AI review, and shows the outcome in the run comment.
4. When checks or the review find something, NexKit starts an automatic fix round, up to `fix.max_auto_rounds`.
5. A person merges the approved pull request, or NexKit merges it with `merge.auto`. When a person is needed, NexKit mentions the people in `notify`, as [When a person is needed](#when-a-person-is-needed) says.

## Who does what

This section says who acts around NexKit and what each one may change.

- **The person who decides:** the people [`notify`](merges-and-waits.md#mentions) mentions when a run needs them. They answer questions that have no recommended option, and questions that come back after autopilot answered them. They decide each merge while `merge.auto` is off, confirm criteria that the review could not verify, and decide the checklist items that only a person decides. They make the changes NexKit may not make, to `.nexkit/`, the workflow and `protected_paths`, in pull requests they make by hand. [`/nexkit review`](stages.md#a-persons-pull-request) checks those on request. [Troubleshooting](needs-a-person.md#when-nexkit-waits-for-a-person) says what to do at each stop.
- **A local agent session:** a Claude Code session with NexKit's plugin, working for the person who decides. It writes issues and their *blocked by* links with the `request` skill, comments on each plan as it is posted (see [Changing a plan](stages.md#change-a-plan)), reviews pull requests, and watches the work with the `status` skill. It steps in where autopilot stops, and asks the person who decides wherever the choice is theirs.
- **NexKit's agents** plan, implement, fix and review inside the pipeline. They read the repository's agent instructions, such as CLAUDE.md or AGENTS.md, and hold no token that can write.

NexKit writes on GitHub only as the repository's [GitHub App](configuration.md#the-github-app), for the reasons in [D13](decisions/d13-the-pipeline-writes-as-the-app-and-maintenance-jobs-with-the-actions-token.md). Its [engine](engine.md) decides every step of the loop. The GitHub host observes GitHub, stores the state and shows people the engine's answers.

NexKit carries the work on by itself, as [Autopilot](work-without-a-command.md#autopilot) and [Failure handling](failure-handling.md#failure-handling) say. So nobody needs to act until NexKit mentions `notify`, or `nexkit status` lists an item under *Needs a person*.

### Reviewing a pull request

A person reviews a NexKit pull request before merging one that waits for them, and after NexKit merged one with `merge.auto`, opening an issue for anything wrong. Check that:

- The change does what the issue and its latest plan ask, with the changes commented since. What the pull request did outside the plan has a reason in its *Outside the plan* section.
- The checks that the default branch requires are green. Rulesets and classic branch protection list them:

  ```sh
  gh api repos/{owner}/{repo}/rules/branches/<branch> \
    --jq '.[] | select(.type=="required_status_checks") | .parameters.required_status_checks[].context'
  gh api repos/{owner}/{repo}/branches/<branch>/protection/required_status_checks --jq '.contexts[]'
  ```

- Nothing in a protected path changed. NexKit rejects such a change from its agents, so this matters when someone pushed to the branch by hand.
- When the change alters what `setup` downloads, the [`cache`](configuration.md#caches) entries change with it. They are in a protected path, so a person makes that change by hand.
- An approved pull request whose review marked a criterion ❔ unverifiable does not merge by itself (see [Review](stages.md#review)). Check each criterion against the diff and the checks. If a test can show it, `/nexkit fix Add tests that show these criteria, so the review can verify them: <criteria>` lets the review verify it. If nothing can, the person who decides confirms it.

## One run, ten jobs

This section says what each job does, so you can tell where a run stopped.

Every command starts one run of [`pipeline.yml`](../.github/workflows/pipeline.yml). Jobs that do not apply are skipped. Other events run only `route` and `maintain` ([Work without a command](work-without-a-command.md#work-without-a-command)).

| Job | Runs for | Does |
|---|---|---|
| `route` | every event | Checks the command, the author's write access and the config from the default branch. On a person's pull request that changes `.nexkit/config.json`, loads that file from its head through the API. Asks the engine whether the command starts its stage, and shows that the run started. In an automatic review, skips the checks whose [`unaffected_by`](checks.md#checks-that-a-change-cannot-affect) lists every path changed since they passed. Never executes repository code. |
| `agent` | plan, go, fix | Installs the pinned runtimes the configuration uses. For go and fix, restores the [caches](configuration.md#caches) and runs `setup`. For fix, downloads the [result files](checks.md#result-files-of-failing-checks) of the failing checks (`actions: read`). For plan, go and fix, downloads the [CI evidence](checks.md#evidence-from-ci-runs) that the issue names (`actions: read`, `checks: read`). Runs the agent session, with the [fallback agents](configuration.md#fallback-agents) at a usage limit. With profiles, a triage call comes first. Uploads the result and a patch. |
| `publish` | plan, go, fix | Posts the plan or applies the patch, rejects protected paths, commits, pushes and opens the pull request. If the base branch moved, git checks whether its tip conflicts with the round's commit, whatever the rules. It merges the tip only when the rules want pull requests up to date ([A base branch that moved while the agent worked](base-branch.md#a-base-branch-that-moved-while-the-agent-worked)). For go and fix, stores the results in the pull request's state comment, so the state waits for the checks. Never executes repository code. |
| `shards` | go, fix, review, with [sharded checks](checks.md#parallel-checks) | Runs each sharded check's `count` on the published commit, and gives `verify` the matrix of shards. In an automatic review, also skips shards whose `unaffected_by` lists every changed path, from git. A failing `count` fails its check. |
| `verify` | go, fix, review | Restores the [caches](configuration.md#caches), runs `setup` and the checks on the published commit, and keeps the result files of failed checks. With [`parallel_checks`](checks.md#parallel-checks), one job runs per check job, at once. Skipped for a commit that conflicts with the base branch, and alone when `route` skipped every check. |
| `combine` | go, fix, review, with `parallel_checks` | Joins the check results into the `nexkit-checks` artifact that the review, `report` and the next fix round read, and writes each check job's time to the [run summary](logs-and-artifacts.md#the-run-summary), from the Actions API. Never checks out or executes repository code. |
| `review` | go, fix, review | A fresh read-only agent session reviews the diff against the plan, the discussion, the checks and the last review. After an update, if git shows that an approval [carries over](base-branch.md#a-pull-request-brought-up-to-date), no agent runs. |
| `report` | plan, go, fix, review | Sets commit statuses, posts the review, shows the outcome in the run's comment, and starts the next automatic round or asks for a person. With `merge.auto`, merges an approved pull request, closes its issue, deletes its branch when the repository deletes head branches on merge, and starts the due `merge.after_workflows`. Never checks out or executes repository code. |
| `maintain` | issue and milestone events, pushes to the default branch, finished runs of other workflows, the schedule, a part's end, the `resume`, `autopilot` and `step` dispatches, paused work that came due, `/nexkit trust`, a writer's approval of a NexKit pull request and the merge after it, a writer's `/nexkit plan` or `/nexkit go` that picks the option that only closes the issue, a command on a pull request whose base branch already holds its change, and a command NexKit started that `route` refused | Work that follows an event, such as closing a parent or an [autopilot](work-without-a-command.md#autopilot) sweep, which also deletes the [branches of closed work](stages.md#branches-of-closed-work). Its tasks are in `TASKS` in `nexkit/maintain.py`. Runs no agent, and never checks out or executes repository code. |
| `finish` | a command whose `report` did not finish | When `report` failed, was cancelled or lost its runner, and autopilot or `conflicts.auto_resolve` is on, starts a sweep that waits for the run to end, then handles the run comment ([autopilot](work-without-a-command.md#autopilot)) and the conflict round held back ([Resolving conflicts](work-without-a-command.md#resolving-conflicts)). With both off, it starts nothing, and a person decides. Not for a round stopped in its checks after the base branch moved, whose `report` and `finish` do not run. Runs no agent, and never checks out or executes repository code. |

The agent edits the working tree, and another job commits those edits. [Tokens and secrets](architecture.md#tokens-and-secrets) says which job holds which token and secret, and why.

The App's writes start workflows: a merge starts `push` workflows, a pull request starts `pull_request` workflows, and a run it starts sends `workflow_run`, NexKit's own included. These runs find their work done or nothing to do. NexKit's comments start nothing, since `route` ignores bots, and its reviews are comments, never *Request changes*.

## What you see during a run

This section says what a run writes on its issue or pull request. GitHub cannot show a live run, so NexKit updates the issue or pull request when a run starts and when it ends, and only `route` and `report` show progress between.

Each run gets its own comment, which `route` posts and `report` edits with the outcome. Earlier runs keep their final state. `maintain` may later show ⏭️ `continued`, or mark a run that ended without a report as `lost`.

| When | Command on an issue (`plan`, `go`) | Round on a pull request (`fix`, `review`, automatic, *Request changes*) |
|---|---|---|
| Start (`route`) | 👀 on the command comment. A new NexKit comment names the command and shows ⏳ with a link to the run. | 👀 on the command comment. A new NexKit comment shows the round number, its trigger and ⏳ with a link to the run. `nexkit/checks` and `nexkit/review` turn `pending` on the current commit, linking to the run. |
| End (`report`) | The same comment shows ✅, ❌ or ⏸️, the run log, each stage's agent and the result: the plan, the pull request and its outcome, or why the run stopped. | The same comment shows ✅, ❌ or ⏸️, the run log, each stage's agent, the round's commit, checks, review verdict and tokens (`N/A` when a stage has no count), and the next step. Statuses go on the new commit, and a commit the round did not check gets its earlier statuses back. |

Each run comment has a **Why:** line under its heading: the person and their command or review, linked; autopilot's reason and its cause; or an automatic round's kind. Logins sit in code spans, and the redacted, capped line opens no marker ([Agent output](security.md#agent-output)).

✅ means the run did its work, even when checks fail or the review asks for changes; the round's columns show that. ❌ means it stopped on an error. A run started by a comment ends with 🚀 or 😕 on that comment. Runs started by a dispatch or a *Request changes* review have no comment to react to. ⏸️ means the stage's agent, and each of its fallback agents, stopped at a usage limit; the run waits for the limit to reset (see [Usage limits](work-without-a-command.md#usage-limits)), and its command comment keeps 👀. ⏭️ `continued` replaces ⏸️ once a later run carries the command on.

### When a person is needed

`report` decides from the run's outcome and the agents' structured output. It records the reason in the run comment's hidden marker, and with `notify` set it mentions the people in a new comment ([Mentions](merges-and-waits.md#mentions)). The reason says what to do and why NexKit does not do it itself ([What a mention says](needs-a-person.md#what-a-mention-says)).

| Run result | A person is needed |
|---|---|
| Plan posted, and it has questions or says the issue is too large | yes, unless [autopilot](work-without-a-command.md#autopilot) answers it with an option that does more than close the issue, a split, a new plan for parts it lacks, a new plan for fewer parts when it has over ten, or a new plan for parts not titled like the issue |
| Plan posted without either | no |
| The agent returned `blocked` | yes, unless autopilot answers it |
| The agent failed or errored, publishing failed, or the review did not complete | yes, unless the error was transient and the command runs again after its [`retry.wait_minutes`](merges-and-waits.md#transient-errors) wait, or autopilot asks for a split after an implement or fix agent ran out of time ([limits on parts](work-without-a-command.md#limits-on-parts)) |
| Checks fail only as the default branch does while autopilot's `bug` issue about that is open (`ci_waiting`) | no: an automatic fix round starts once the default branch passes (see [Failing checks the default branch has](base-branch.md#failing-checks-the-default-branch-has)) |
| Checks or review still fail and no automatic fix rounds remain | yes |
| Checks or review still fail after a fix round found nothing to change for a cause outside the code and ran them again | yes |
| Ready, with `merge.auto` off | yes |
| Ready, with an acceptance criterion the review could not verify | yes, also with `merge.auto` on |
| Ready, with a checklist item not met that a person decides | yes, also with `merge.auto` on; their approval merges |
| GitHub refused the automatic merge | yes, unless the refusal passes by itself ([Failure handling](failure-handling.md#failure-handling)). A person's part, such as a code owner's approval, is enough: NexKit then merges, or with autopilot once GitHub reports the pull request as mergeable ([Merge after a person's part](merges-and-waits.md#merge-after-a-persons-part)) |
| Merged, or an automatic fix or conflict round started | no |
| The round's commit conflicts with the base branch, and no conflict round is left to start (`conflicting`) | yes |
| Paused at the usage limit, resuming by itself | no |
| Paused, and NexKit will not resume it (`usage_limit.resume: false`, or a second pause with an unknown reset time) | yes |

With autopilot on, its sweeps give the same answers for the issues in scope, and also name what else waits for a person: an issue whose pull request needs one, an author without write access, a blocker outside the scope, or a command that did not run after its starts were used up. When such an issue starts to wait and nobody was mentioned since its latest run, a `step` run mentions `notify` once, on the issue, unless the issue closed before that run read it. `nexkit status` lists each one under *Needs a person*, with the same reason.

### One run at a time

[The GitHub host's page](github-host.md#take-and-store-events-one-at-a-time) says how runs take an item's events and send `step` runs.

A work item is an issue with its NexKit pull request (`nexkit/issue-<n>`), or a person's pull request on its own, forks included. The `item` job names the item with `nexkit item`, and the run joins the group `nexkit-<item>`. If GitHub's API fails while `item` reads a pull request, the item is that pull request's own number.

Other comments do not wait in an item's queue. GitHub keeps one waiting run per group, so a newer command replaces a waiting one, also one posted while it waits behind a round. A command that never got 👀 did not run, so post it again.

| Group | Runs in it | Takes an item's events |
|---|---|---|
| `nexkit-<item>` | commands, *Request changes* reviews, `step` dispatches and the short run for a closed issue | yes |
| `nexkit-autopilot` | sweeps, and the issue and milestone events that bring issues into scope | no |
| `nexkit-resume` | the run that waits for paused commands, and for the reset of the App's API calls | no |
| `nexkit-approved-<pr>` | an approval of a pull request | no |
| One group per other event | the schedule, a push, a finished workflow run and the like | no |

A resume, an approval, a part's end and a sweep each send a `step` dispatch into the group of the item they act on, so its commands and rounds keep their order. [Resuming after the reset](work-without-a-command.md#resuming-after-the-reset), [Merging after an approval](work-without-a-command.md#merging-after-an-approval), [Parent issues](merges-and-waits.md#parent-issues) and [Step runs](work-without-a-command.md#step-runs) say what each run does.

A resume's `step` does nothing when its command is no longer paused or not yet due, and a resume sent twice starts the command once. Approve again if the merge did not come, since a waiting command can replace the approval's `step`. A part's end that a waiting command replaces reaches the parent's stored state at its next decision, and a parent with no `### NexKit state` comment stores nothing.

A sweep waits for the `step` runs it sends, so no second one replaces a waiting command ([A command starts once](work-without-a-command.md#a-command-starts-once)). The run in `nexkit-resume`, the hourly schedule and a push write no item's state.

A pull request runs one NexKit round at a time. Its rounds share the item's queue with the issue's commands, and so does the `/nexkit go` run that opened the pull request, until that run has checked, reviewed and, with `merge.auto`, merged it. The queue already orders them. When runs of one pull request overlap anyway, as in a workflow without the `item` job ([troubleshooting](troubleshooting.md#has-no-item-job-for-the-concurrency-group)), NexKit also orders the rounds itself:

- A conflict round waits while the implement round runs. When that round ends and the pull request conflicts, it starts the conflict round, after a refused merge or when it ends ready. A round that ends with findings, a failed review or a wait for CI starts none: a person decides, or the due fix round merges the base branch itself.
- A command or *Request changes* review meanwhile gets a reply that the implement round still runs. Comment it again once it ends.
- The rounds that a run starts as it ends, such as an automatic fix round, run after it in the queue.
- A conflict round also waits for any other round of the pull request. If the base branch moved meanwhile, the sweep at the end of that round starts it, unless the round failed, which a person decides ([Resolving conflicts](work-without-a-command.md#resolving-conflicts)). A round in its checks that can no longer lead to a merge is stopped at once ([Stopping a round in its checks](work-without-a-command.md#stopping-a-round-in-its-checks)).
- A run whose workflow ended without a report is shown as ended by the next sweep, and then counts as failed. Until then the stored state holds it, and the conflict round waits. With autopilot off, a person decides. With autopilot, the command starts again first.

A hidden marker in each run comment holds the run's URL, so `report` edits the comment its own run started. If that comment was deleted, `report` posts a new one.

## State

This section says what NexKit stores and where.

All state is on GitHub. NexKit stores the plan comment (with profiles, a hidden record of its profile on the line after its marker), one NexKit comment per run, the commit statuses, one comment per round, the pull request's state comment, the item's `### NexKit state` comment, and, with autopilot, one record comment per issue it worked on.

Three Actions artifacts hold more state, and each can expire: the `nexkit-rate-limit` artifact of a run whose `report` a GitHub rate limit stopped, which a sweep reads, the `nexkit-checks` artifact of the run that the pull request's state comment names, which a fix round reads for its result files, and, with `parallel_checks`, the `nexkit-checks-<job>` artifacts of a stopped round. A run that finds one expired leaves that detail out and carries on. Run comments only show runs.

The pull request's state comment, edited in place, says how many automatic fix rounds were used. It holds a hidden JSON record of the latest feedback: the run that holds its checks' result files, and the checks that failed the same way before and after the last fix round.

It also holds the `bug` issue that the pull request waits for, the last completed review (its commit and up to 30 of its findings: past 30, the blocking ones first, then the others in the reviewer's order, with how many were left out), and the recent fix rounds (summary, cause, note, the checks that still failed with their failure signatures and, after a merge, the files that had conflicts).

Recorded text is clipped, and only the last five fix rounds are kept. A passed check keeps its name, command and exit code, not its output, which no prompt reads.

The pull request's state comment always fits GitHub's 65,536 characters.

When the record would not, NexKit first leaves out any passed check's output, then shortens, in this order and each to the most that fits, the failing checks' outputs (keeping their end, down to 2,000 characters each, with the lines that report a failure from what it cut joining their failure lines), the findings other than blocking ones (keeping their start, down to 300 characters), the failure lines to nothing, the outputs to nothing, the blocking findings (keeping their start, down to 300 characters), the other findings to nothing, the blocking findings to nothing, and last the fix rounds.

Each failing check's failure signature is recorded first, so a shortened output still compares as before, and the fix prompt says that NexKit kept less of the output.

With autopilot, each issue it worked on has one record comment, edited in place, that names the command it started last. A pull request whose state comment is in an older format keeps that comment, and NexKit posts a new one in the current format and reads that one from then on.

On each open issue, and on each person's pull request that gets a non-approving review or a `/nexkit` command, the App keeps one `### NexKit state` comment with the engine's state document and its revision. [The GitHub host's page](github-host.md#take-and-store-events-one-at-a-time) says how runs store and take it, and [D18](decisions/d18-every-change-to-the-state-document-raises-its-schema-version.md) governs a change to the document.

An item's state comment that the current schema refuses, or cannot be read, stops the item: its runs store and take nothing and warn, and the item waits for a person. An item's state comment that someone other than the App changed counts for nothing, and the item waits for a person ([troubleshooting](needs-a-person.md#a-comment-of-nexkit-was-changed-by-someone-else)). Deleting the item's state comment has the next run store the first state again. A writer's `/nexkit plan` or `/nexkit go` can store it again without deleting it, and autopilot still waits.

A writer edits the pull request's state comment, and autopilot's record comment, only while it still holds what the writer read ([D1](decisions/d1-state-lives-only-on-github.md)). When another write came first, the writer applies its own changes to the newer state and tries again, a few times: for the count of automatic fix rounds it adds its own difference, and for any other field it changed, its value wins. After the last try it fails and changes nothing. The check narrows the race without closing it, since GitHub has no compare-and-set.

Run and round comments skip this check, so a write between a run's read and its edit can be lost. The item's state comment follows another rule: it is written only as the next revision of the one its writer read, and a stale write is refused ([Write the state comment](github-host.md#write-the-state-comment)).

Each run comment's hidden marker is machine-readable. It holds the command or round, its trigger, its status (running, success, failure, paused or continued) and its outcome, the agents of each stage, the reason a person is needed, the resume record of a paused run, and each `merge.after_workflows` run that an automatic merge started.

A round's marker holds its commit, whether its checks passed and which passed on that commit, each with a digest of its `run` command, and a digest of its `setup` commands. A conflict round's marker holds `conflicts` and the `base_sha` it started for. A plan's record holds `too_large` when the plan says the work does not fit one agent session. A review that carried an earlier approval over is marked `carried`.

`nexkit status` reads these markers, not the text people read, and NexKit reads a marker only where [Comments and markers](security.md#comments-and-markers) says. The markers can change between releases, so read them through `nexkit status --json`, whose `attention` field gives the reason an item needs a person.

The latest commit whose checks passed becomes the next round's `NEXKIT_VERIFIED_SHA`. For each check, the latest commit on which it passed, with its current command and `setup`, becomes its `NEXKIT_CHECK_VERIFIED_SHA` ([Skipping work that a change cannot affect](checks.md#skipping-work-that-a-change-cannot-affect)). In an automatic review, `route` compares the round's commit with that commit to skip the checks a change cannot affect.

A person meets these outcomes in run comments and in `nexkit status --json`. [What a mention says](needs-a-person.md#what-a-mention-says) says what to do about each one that needs a person.

| Outcome | Meaning |
|---|---|
| `planned` | The plan is posted, and the issue waits for its approval, its answers or a hand-made change. |
| `ready` | Checks and the AI review passed. A person decides what follows. |
| `merged` | NexKit merged the pull request after checks and review passed. |
| `auto_fix` | Checks or the review found something, and an automatic fix round started, up to `fix.max_auto_rounds`. |
| `conflict_fix` | The pull request conflicts with its base branch, and a round to resolve it started. |
| `up_to_date` | Git merges the base branch cleanly and GitHub does not report a conflict, so the round had nothing to do. The pull request goes back to where its checks and review left it: ready, merged when `merge.auto` is on, or reviewed again on the same commit when they were of another commit or did not pass. The round counts no automatic fix round. |
| `held` | A label holds the issue, so the round waits. A sweep starts it once no label holds the issue. |
| `ci_waiting` | The checks fail as the default branch does, and its bug issue is open. No fix round starts until the default branch passes. |
| `retry` | A transient error stopped the run, and the command started again at once. |
| `retry_waiting` | A transient error stopped the run, and the command waits for the next of `retry.wait_minutes`. See [Transient errors](merges-and-waits.md#transient-errors). |
| `paused` | The agent hit its usage limit, or GitHub's rate limit stopped the run's report. The command runs again after the reset, unless `usage_limit.resume` is `false`. See [Usage limits](merges-and-waits.md#usage-limits). |
| `lost` | An automatic run ended without a report. With autopilot, NexKit starts the command again, and a person decides once the starts are used up. See [Failure handling](failure-handling.md#failure-handling). |
| `needs_merge` | NexKit writes it on no round. A round whose comment holds it counts against neither `fix.max_auto_rounds` nor `conflicts.max_rounds`. |
| `conflicting` | The round's commit conflicts with the base branch, and `conflicts.max_rounds` are used up, so no conflict round starts. |
| `branch_updated` | GitHub refused the merge because the branch was behind its base. NexKit merged the base branch in and started `/nexkit review`. |
| `head_moved` | GitHub refused the merge because the branch moved after the round checked it. NexKit started `/nexkit review` on the new head. If GitHub says it moved but the pull request still shows the checked head, or NexKit cannot read the head, it is `merge_refused`. |
| `superseded` | The base branch moved so that the round's checks cannot lead to a merge. NexKit stopped the round and started the next one. See [Stopping a round in its checks](work-without-a-command.md#stopping-a-round-in-its-checks). |
| `stop_failed` | NexKit stopped the round in its checks, but the next round could not start. A person starts it. |
| `merge_waiting` | The automatic merge waits for required checks. See [Failure handling](failure-handling.md#failure-handling). |
| `recheck_failed` | The checks failed again after a fix round named a cause outside the code. See [Failing checks the base branch fixed](base-branch.md#failing-checks-the-base-branch-fixed). |
| `already_on_base` | The base branch already holds the change, so NexKit closed the pull request and its issue as completed, without merging. See [A pull request brought up to date that changes nothing](base-branch.md#a-pull-request-brought-up-to-date-that-changes-nothing). |
| `issue_closed` | The issue closed while its plan or `/nexkit go` ran, so NexKit published nothing. |
| `merge_issue_closed` | The pull request is approved, but its issue is closed, so NexKit did not merge it. A person merges or closes it. |
| `pull_closed` | A person merged or closed the approved pull request first, so NexKit did not merge it. Nobody is mentioned. Reopened, it waits for a person's approval or `/nexkit review`. |
| `agent_untrusted` | Someone without write access edited a vouched issue, so the round ran no agent. A new `/nexkit trust` starts it again. It counts against `fix.max_auto_rounds`, and with none left the pull request waits for a person. It never counts against `conflicts.max_rounds`. See [Vouching for an issue](autopilot.md#vouching-for-an-issue). |
| `merge_untrusted` | The same edit stopped a merge. A new `/nexkit trust` starts `/nexkit review`, which merges as usual. |
| `person_reviewed` | `/nexkit review` checked a person's pull request and changed nothing on it. See [A person's pull request](stages.md#a-persons-pull-request). |
| `no_change` | An implement round found that no change is needed, so the issue closes with its finding, at once or through autopilot's answer. A plan's finding closes it through autopilot. |
| `agent_blocked` | The agent asked questions, or said in `blocker` why it stopped. A person answers the questions, or reads the reason and answers with a command. |
| `agent_error` | The run stopped on an error. Agent errors never retry by themselves, so a person posts the command again. |
| `agent_failed` | The agent job ended without a result. A person posts the command again. |
| `publish_failed` | NexKit could not publish the agent's result. |
| `review_failed` | The AI review did not complete. A person posts `/nexkit review` again. |
| `needs_human` | Checks or the AI review still need attention, and no automatic fix round remains. |
| `merge_refused` | GitHub refused the automatic merge. A person decides how to unblock it. |
| `retry_failed` | A transient error stopped the run again after every wait of `retry.wait_minutes`. |
| `close_failed`, `on_base_failed` | GitHub refused NexKit's close, or the engine refused to decide the end, though no change is needed or the base branch already holds it. A person closes the issue, or the pull request and its issue. |

## Decide what to trust

This section lists the choices that remain with whoever runs NexKit on a repository. What NexKit trusts is in [Security](security.md).

- Treat `/nexkit go` like running a script that the issue describes. Approve plans only for issues whose content you trust, since the implement session can read the secrets its job holds (see [What the rules do not stop](security.md#what-the-rules-do-not-stop)).
- With [profiles](configuration.md#profiles), an issue's text can steer triage towards a more expensive profile. Requests in the issue do not count as a person's request, and the plan comment shows the profile before anyone comments `/nexkit go`.
- Logs and artifacts can show anything the agent saw, and redaction is best-effort (see [What is redacted](logs-and-artifacts.md#what-is-redacted)). On a public repository, treat them as public, and consider `transcript` and `log.tool_output` ([Logs and transcripts](configuration.md#logs-and-transcripts)).
- Add to `protected_paths` the paths that no agent may change, beyond `.github/` and `.nexkit/`, which are required (see the [configuration reference](configuration.md)).
- List in `autopilot.trusted_workflows` only workflows whose output you would act on unread (see [Issues from a workflow](autopilot.md#issues-from-a-workflow)). Vouch for any other issue that autopilot should take with [`/nexkit trust`](autopilot.md#vouching-for-an-issue).

The reasons are in [D19](decisions/d19-outside-text-is-untrusted-and-a-ticked-checkbox-keeps-a-comment-nexkits.md) and [D5](decisions/d5-agents-cannot-change-the-pipeline.md).
