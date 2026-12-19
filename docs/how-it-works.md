# How NexKit works

This page is for people who use NexKit on a repository. After reading it, you can follow a run from command to merge, tell when NexKit needs you and decide what to trust. [What NexKit stores](state.md) says what NexKit keeps on GitHub.

1. A person posts `/nexkit plan` on an issue. NexKit adds 👀 to the command and posts a run comment, then the plan. [Stages](stages.md) and [Commands](commands.md) say what each step does.
2. A person posts `/nexkit go` to approve the plan. To change it, they post `/nexkit plan` with their answers.
3. NexKit implements the plan in a pull request, runs the checks and an AI review, and shows the outcome in the run comment.
4. When checks or the review find something, NexKit starts an automatic fix round, up to `fix.max_auto_rounds`.
5. A person merges the approved pull request, or NexKit merges it with `merge.auto`. When a person is needed, NexKit mentions the people in `notify`, as [When a person is needed](#when-a-person-is-needed) says.

## Who does what

This section says who acts around NexKit and what each one may change.

- **The person who decides:** the people [`notify`](merges-and-waits.md#mentions) mentions when a run needs them. They answer questions that have no recommended option, and questions that come back after autopilot answered them. They decide each merge while `merge.auto` is off, confirm criteria that the review could not verify, and decide the checklist items that only a person decides. They make the changes NexKit may not make, to `.nexkit/`, the workflow and `protected_paths`, in pull requests they make by hand. [`/nexkit review`](a-persons-pull-request.md#a-persons-pull-request) checks those on request. [Troubleshooting](needs-a-person.md#when-nexkit-waits-for-a-person) says what to do at each stop.
- **A local agent session:** a Claude Code session with NexKit's plugin, working for the person who decides. It writes issues and their *blocked by* links with the `request` skill, comments on each plan as it is posted (see [Changing a plan](change-a-plan.md#change-a-plan)), reviews pull requests, and watches the work with the `status` skill. It steps in where autopilot stops, and asks the person who decides wherever the choice is theirs.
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
- The ticked boxes of the acceptance criteria in the plan show what the AI review verified: each `met` criterion is ticked and every other box is cleared after each review. They are NexKit's own edits, so they start nothing. A writer's tick of a criterion the review marked `unverifiable` stays ticked on the current head, and NexKit clears every other tick. Under `merge.auto`, a tick that completes the confirmations can merge the pull request: see [Merging after a writer's tick](events-that-start-work.md#merging-after-a-writers-tick).

## One run, ten jobs

This section says what each job does, so you can tell where a run stopped.

Every command starts one run of [`pipeline.yml`](../.github/workflows/pipeline.yml). Jobs that do not apply are skipped. Other events run only `route` and `maintain` ([Work without a command](events-that-start-work.md#work-without-a-command)).

| Job | Runs for | Does |
|---|---|---|
| `route` | every event | Checks the command, the author's write access and the config from the default branch. On a person's pull request that changes `.nexkit/config.json`, loads that file from its head through the API. Asks the engine whether the command starts its stage, and shows that the run started. In an automatic review, skips the checks whose [`unaffected_by`](checks.md#checks-that-a-change-cannot-affect) lists every path changed since they passed. Never executes repository code. |
| `agent` | plan, go, fix | Installs the pinned runtimes the configuration uses. For go and fix, restores the [caches](configuration.md#caches) and runs `setup`. For fix, downloads the [result files](checks.md#result-files-of-failing-checks) of the failing checks (`actions: read`). For plan, go and fix, downloads the [CI evidence](checks.md#evidence-from-ci-runs) that the issue names (`actions: read`, `checks: read`). Runs the agent session, with the [fallback agents](configuration.md#fallback-agents) at a usage limit. With profiles, a triage call comes first. Uploads the result and a patch. |
| `publish` | plan, go, fix | Posts the plan or applies the patch, rejects protected paths, commits, pushes and opens the pull request. If the base branch moved, git checks whether its tip conflicts with the round's commit, whatever the rules. It merges the tip only when the rules want pull requests up to date ([A base branch that moved while the agent worked](base-branch.md#a-base-branch-that-moved-while-the-agent-worked)). For go and fix, stores the results in the pull request's state comment, so the state waits for the checks. Never executes repository code. |
| `shards` | go, fix, review, with [sharded checks](checks.md#parallel-checks) | Runs each sharded check's `count` on the published commit, and gives `verify` the matrix of shards. In an automatic review, also skips shards whose `unaffected_by` lists every changed path, from git. A failing `count` fails its check. |
| `verify` | go, fix, review | Restores the [caches](configuration.md#caches), runs `setup` and the checks on the published commit, and keeps the result files of failed checks. With [`parallel_checks`](checks.md#parallel-checks), one job runs per check job, at once. Skipped for a commit that conflicts with the base branch, and alone when `route` skipped every check. |
| `combine` | go, fix, review, with `parallel_checks` | Joins the check results into the `nexkit-checks` artifact that the review, `report` and the next fix round read, and writes each check job's time to the [run summary](logs-and-artifacts.md#the-run-summary), from the Actions API. Never checks out or executes repository code. |
| `review` | go, fix, review | A fresh read-only agent session reviews the diff against the plan, the discussion, the checks and the last review. After an update, if git shows that an approval [carries over](base-branch.md#a-pull-request-brought-up-to-date), no agent runs. When the pull request's head moved on since the job checked out its commit, no agent runs either ([the review job's read](events-that-start-work.md#stopping-a-round-in-its-checks-or-review)). |
| `report` | plan, go, fix, review | For go, fix and review, first reads the pull request's head: when a push moved it during the checks or the review, ends its own round as `superseded`, posts no review of the old head and sends the review of the new head ([Stopping a round in its checks or review](events-that-start-work.md#stopping-a-round-in-its-checks-or-review)). Otherwise sets commit statuses, posts the review, shows the outcome in the run's comment, and starts the next automatic round or asks for a person. With `merge.auto`, merges an approved pull request, closes its issue, deletes its branch when the repository deletes head branches on merge, and starts the due `merge.after_workflows`. Never checks out or executes repository code. |
| `maintain` | issue and milestone events, pushes to the default branch, pushes to a pull request's branch, finished runs of other workflows, the schedule, a part's end, the `resume`, `autopilot` and `step` dispatches, paused work that came due, `/nexkit trust`, `/nexkit split`, a writer's approval of a NexKit pull request and the merge after it, a writer's edit of the plan comment that confirms its criteria and the merge after it, a writer's `/nexkit plan` or `/nexkit go` that picks the option that only closes the issue, a command on a pull request whose base branch already holds its change, a command NexKit started that `route` refused, a writer's comment command that GitHub's rate limit stopped in `route`, and an approval, a confirmation of criteria or a plan edit that a transient GitHub error stopped in `route` | Work that follows an event, such as closing a parent or an [autopilot](work-without-a-command.md#autopilot) sweep, which also deletes the [branches of closed work](merged-and-closed-work.md#branches-of-closed-work). Its tasks are in `TASKS` in `nexkit/maintain.py`. Runs no agent, and never checks out or executes repository code. |
| `finish` | plan, go, fix, review, when `report` did not finish | When `report` failed, was cancelled or lost its runner, and autopilot or `conflicts.auto_resolve` is on, starts a sweep that waits for the run to end, then handles the run comment ([autopilot](work-without-a-command.md#autopilot)) and the conflict round held back ([Resolving conflicts](events-that-start-work.md#resolving-conflicts)). With both off, it starts nothing, and a person decides. Not for a round stopped in its checks or review after the base branch moved, whose `report` and `finish` do not run. Runs no agent, and never checks out or executes repository code. |

The agent edits the working tree, and another job commits those edits. [Tokens and secrets](architecture.md#tokens-and-secrets) says which job holds which token and secret, and why.

The App's writes start workflows: a merge starts `push` workflows, a pull request starts `pull_request` workflows, and a run it starts sends `workflow_run`, NexKit's own included. These runs find their work done or nothing to do. NexKit's comments start nothing, since `route` ignores bots, and its reviews are comments, never *Request changes*.

A review longer than GitHub keeps in one (65,536 characters) is posted whole. Its start is the review, and it ends with a line that says how many comments continue it. The App posts the rest as comments on the pull request. Each starts with "Review, part k of n" and links the review, and no text is cut.

A section or code block that a break falls inside is closed at the end of one part and opened again in the next. The statuses and the state comment are the same as for a short review, and the continuation comments hold no record. If one cannot be posted, the job warns and goes on, so the round still ends.

## What you see during a run

This section says what a run writes on its issue or pull request. GitHub cannot show a live run, so NexKit updates the issue or pull request when a run starts and when it ends, and only `route` and `report` show progress between.

Each run gets its own comment, which `route` posts and `report` edits with the outcome. Earlier runs keep their final state. `maintain` may later show ⏭️ `continued`, or mark a run that ended without a report as `lost`. So may `report` of a later round of the same pull request.

A run report longer than GitHub keeps in one comment (65,536 characters) is not cut. The run comment keeps its heading, its status link and its hidden marker, and a line says how many comments follow. The App posts the rest in more comments, each starting with "Run report, part k of n" and linking the run comment.

Later edits of the run, such as its outcome, ⏭️ `continued` or a resume, rewrite those comments, so a run never has two sets. A part that a shorter report no longer needs says so and stays, for a longer report to reuse. A break inside a section or code block closes it at the end of one part and opens it again in the next. A report that fits in one comment looks as it always did.

| When | Command on an issue (`plan`, `go`) | Round on a pull request (`fix`, `review`, automatic, *Request changes*) |
|---|---|---|
| Start (`route`) | 👀 on the command comment. A new NexKit comment names the command and shows ⏳ with a link to the run. | 👀 on the command comment. A new NexKit comment shows the round number, its trigger and ⏳ with a link to the run. `nexkit/checks` and `nexkit/review` turn `pending` on the current commit, linking to the run. |
| End (`report`) | The same comment shows ✅, ❌ or ⏸️, the run log, each stage's agent and the result: the plan, the pull request and its outcome, or why the run stopped. | The same comment shows ✅, ❌ or ⏸️, the run log, each stage's agent, the round's commit, checks, review verdict and tokens (`N/A` when a stage has no count), and the next step. Statuses go on the new commit, and a commit the round did not check gets its earlier statuses back. |

Each run comment has a **Why:** line under its heading: the person and their command or review, linked; autopilot's reason and its cause; or an automatic round's kind. Logins sit in code spans, and the redacted line, shown whole on one line, opens no marker ([Agent output](security.md#agent-output)).

An issue's run comment can also have a **Change:** line under **Why:**, when the issue changed after its plan ([Change a plan](change-a-plan.md#change-a-plan)). A plan or implement round's comment says that a writer's edit of the issue, or a collaborator's comment, came while the round ran, links it, and says that the change waits for the round to end and what follows. The same line can sit under **Why:** in a fix or review round's comment on the pull request, when a writer changed the requirements while the round ran, and says what carries the change on.

A `/nexkit go` on an issue that autopilot does not take, and that a writer changed after its plan, says that the round implements the plan as it was and how to carry the change on. The line is display only, redacted and shown whole on one line like **Why:**, and nothing reads it back.

Every text that NexKit quotes in a comment, an issue or `nexkit status` is shown whole: a short line in a code span, else a fenced block, collapsed when long ([Agent output](security.md#agent-output)). Only an issue title, at GitHub's 256 characters, and a commit status description, at 140, are cut. Each such cut says so and where the whole text is. A CI bug issue's log excerpt is the end of the failed step's output, and it links the job's whole log.

✅ means the run did its work, even when checks fail or the review asks for changes; the round's columns show that. ❌ means it stopped on an error. A run started by a comment ends with 🚀 or 😕 on that comment. Runs started by a dispatch or a *Request changes* review have no comment to react to. ⏸️ means the stage's agent, and each of its fallback agents, stopped at a usage limit; the run waits for the limit to reset (see [Usage limits](usage-limits.md#usage-limits)), and its command comment keeps 👀. ⏭️ `continued` replaces ⏸️ once a later run carries the command on.

A comment that is no command, new or edited, also gets 👀 when NexKit takes it as a change to the plan ([Change a plan](change-a-plan.md#change-a-plan)). A fix round that carried only plain comments ends early when its change check finds that they ask for no change, such as a question. Its comment says **The comment asked for no change**, quotes the check's reason and says that no fix agent ran. The round counts against no limit, and the pull request goes on as it would without the comment. The 👀 stays.

A re-plan that only such comments started before `/nexkit go` ends the same way, with no triage, no plan agent and no new plan comment. Its comment says that the plan stands and what follows, such as `/nexkit go` again.

### When a person is needed

`report` decides from the run's outcome and the agents' structured output. It records the reason in the run comment's hidden marker, and with `notify` set it mentions the people in a new comment ([Mentions](merges-and-waits.md#mentions)). The reason says what to do and why NexKit does not do it itself ([What a mention says](needs-a-person.md#what-a-mention-says)).

| Run result | A person is needed |
|---|---|
| Plan posted, and it has questions or says the issue is too large | yes, unless [autopilot](work-without-a-command.md#autopilot) answers it with an option that does more than close the issue, a split, a new plan for parts it lacks, a new plan for fewer parts when it has over `autopilot.max_parts`, or a new plan for parts not titled like the issue |
| Plan posted without either | no |
| The agent returned `blocked` | yes, unless autopilot answers it |
| The agent failed or errored, publishing failed, or the review did not complete | yes, unless the error was transient and the command runs again after its [`retry.wait_minutes`](merges-and-waits.md#transient-errors) wait, or autopilot asks for a split after an implement or fix agent ran out of time ([limits on parts](work-without-a-command.md#limits-on-parts)) |
| Checks fail only as the default branch does while autopilot's `bug` issue about that is open (`ci_waiting`) | no: it is checked and reviewed again once the default branch passes (see [Failing checks the default branch has](base-branch.md#failing-checks-the-default-branch-has)) |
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
| `nexkit-criteria-<issue>` | a person's edit of a plan comment of NexKit's | no |
| One group per other event | the schedule, a push, a finished workflow run and the like | no |

A resume, an approval, a writer's tick of the plan's criteria, a part's end and a sweep each send a `step` dispatch into the group of the item they act on, so its commands and rounds keep their order. [Resuming after the reset](usage-limits.md#resuming-after-the-reset), [Merging after an approval](events-that-start-work.md#merging-after-an-approval), [Parent issues](merges-and-waits.md#parent-issues) and [Step runs](work-without-a-command.md#step-runs) say what each run does.

A resume's `step` does nothing when its command is no longer paused or not yet due, and a resume sent twice starts the command once. Approve again if the merge did not come, since a waiting command can replace the approval's `step`. A part's end that a waiting command replaces reaches the parent's stored state at its next decision, and a parent with no `### NexKit state` comment stores nothing.

A sweep waits for the `step` runs it sends, so no second one replaces a waiting command ([A command starts once](work-without-a-command.md#a-command-starts-once)). The run in `nexkit-resume`, the hourly schedule and a push write no item's state.

A pull request runs one NexKit round at a time. Its rounds share the item's queue with the issue's commands, and so does the `/nexkit go` run that opened the pull request, until that run has checked, reviewed and, with `merge.auto`, merged it. The queue already orders them. When runs of one pull request overlap anyway, as in a workflow without the `item` job ([troubleshooting](troubleshooting.md#has-no-item-job-for-the-concurrency-group)), NexKit also orders the rounds itself:

- A conflict round waits while the implement round runs. When that round ends and the pull request conflicts, it starts the conflict round, after a refused merge or when it ends ready. A round that ends with findings, a failed review or a wait for CI starts none: a person decides, or the due fix round merges the base branch itself.
- A command or *Request changes* review meanwhile gets a reply that the implement round still runs. Comment it again once it ends.
- The rounds that a run starts as it ends, such as an automatic fix round, run after it in the queue.
- A conflict round also waits for any other round of the pull request. If the base branch moved meanwhile, the sweep at the end of that round starts it, unless the round failed, which a person decides ([Resolving conflicts](events-that-start-work.md#resolving-conflicts)). A round in its checks or review that can no longer lead to a merge is stopped at once ([Stopping a round in its checks or review](events-that-start-work.md#stopping-a-round-in-its-checks-or-review)).
- A run whose workflow ended without a report is shown as ended by the next sweep, and then counts as failed. Until then the stored state holds it, and the conflict round waits. With autopilot off, a person decides. With autopilot, the command starts again first.

A hidden marker in each run comment holds the run's URL, so `report` edits the comment its own run started. If that comment was deleted, `report` posts a new one. When the run comment continues in more comments, they start with a hidden marker that names it, and nothing reads state from them.

## Decide what to trust

[Decide what to trust](decide-what-to-trust.md) lists the choices that remain with whoever runs NexKit on a repository.
