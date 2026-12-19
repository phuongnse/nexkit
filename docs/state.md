# What NexKit stores

This page is for people who read a run's comments, markers or `nexkit status --json`. After it, you know what NexKit keeps on GitHub, what each comment and artifact holds, and what NexKit does when a record cannot be read.

## State

This section says what NexKit stores and where.

All state is on GitHub: in the comments and issue texts below, in the commit statuses, and in the Actions artifacts of the next paragraph.

| Record | Where | Markers |
| --- | --- | --- |
| Plan | The plan comment. Its profile record sits on the line after the plan marker. Its profile text sits between hidden markers, which agents do not read. Its questions and split sit in a record at the end, which autopilot reads. | `nexkit:plan`, `nexkit:profile`, `nexkit:profile-text`, `nexkit:plan-data` |
| Continuation of a plan | Each comment after the plan's first one. It names the first comment and its own number. | `nexkit:plan-part` |
| Run comment | One comment for each command or round. Its record holds the status, the outcome and the agents of each stage. | `nexkit:run` |
| Continuation of a run report | Each comment after the run's first one. It names the run comment and its own number. | `nexkit:run-part` |
| Continuation of a long text | Comments that continue a long plan, run report or review. Hidden lines say which `<details>` blocks they reopen or close. | `nexkit:split-start`, `nexkit:split-end` |
| Review of a round | The first line of each review that NexKit's App posts on a pull request. It names the workflow run that posted the review, so a `report` run again in the same run finds it. See [Comments and markers](security.md#comments-and-markers). | `nexkit:review-run` |
| Pull request state | The pull request's state comment, edited in place. Its record holds the latest feedback. | `nexkit:state` |
| Item state | The `### NexKit state` comment of an open issue, or of a person's pull request that gets a non-approving review or a `/nexkit` command. Its record holds the engine's state. A cursor line before it holds the newest source taken. See [the GitHub host](github-host.md#take-and-store-events-one-at-a-time). | `nexkit:item-state`, `nexkit:item-since` |
| Autopilot record | One comment per issue that autopilot worked on, edited in place. It names the command that autopilot started last. | `nexkit:autopilot` |
| Autopilot answers | The answers that autopilot gave for the owner. Autopilot reads them back when it replans. | `nexkit:answers` |
| Milestone finished | A note on the last closed issue of a milestone whose issues are all closed. | `nexkit:autopilot-done` |
| After-close reply | A reply on an issue or a merged pull request to a writer's change after the merge or the close. It names the changes it answered. | `nexkit:after-close` |
| Part issue | An issue for one part of a split. Its text starts with the part's number. | `nexkit:part` |
| Part change | The App's comment on a part that a revised split rewrote. It ends with a record of the parent's number, the login of the writer whose change led to the revision, a link to that change and the fields that changed. Below the first level it may also hold the chain of issue numbers and links above the parent. The part reads it as that writer's change of the part, only while the writer can write. See [A revised split on GitHub](github-host-splits.md#a-changed-part-follows-the-change). | `nexkit:part-change` |
| Workflow issue | An issue that a workflow of the repository opens, such as the docs audit. Its text starts with the workflow's file and run. | `nexkit:workflow` |
| CI bug issue | The issue for a workflow that fails on the default branch, and its reports. Its text starts with the workflow's name. Each report ends with its commit, its failed jobs and its run attempts. See [CI on the default branch](ci-on-the-default-branch.md). | `nexkit:ci`, `nexkit:ci-sha`, `nexkit:ci-failed`, `nexkit:ci-runs` |
| Flaky-run issue | The issue for a failure that passed only when run again, or that a newer run overtook. Its text starts with the workflow's name and a key for the failure. Each record ends with its run attempts. See [CI on the default branch](ci-on-the-default-branch.md). | `nexkit:ci-flaky`, `nexkit:ci-runs` |
| Dependabot advisory | The issue for a Dependabot advisory. Its text starts with the advisory's ID and its alert numbers. A part of such an issue names the advisory too. A comment on a closed issue says that Dependabot still reports the advisory. See [Dependabot advisories](dependabot-advisories.md). | `nexkit:dependabot`, `nexkit:dependabot-part`, `nexkit:dependabot-open` |
| Parent issue note | A note on a parent issue whose sub-issues are all closed. It says whether NexKit closed the parent or a person must decide. | `nexkit:parent-undecided`, `nexkit:parent-unfiled`, `nexkit:parent-closed` |
| Kept branch note | A note on the issue of a branch that NexKit could not delete. The branch stays until a person deletes it. | `nexkit:branch-kept` |

Four Actions artifacts hold more state, and each can expire: the `nexkit-sweep-reads` artifact of a sweep, the `nexkit-rate-limit` artifact of a run whose `report` a GitHub rate limit stopped and that did not wait for the reset, which a sweep reads, the `nexkit-checks` artifact of the run that the pull request's state comment names, which a fix round reads for its result files, and, with `parallel_checks`, the `nexkit-checks-<group>` artifacts of a stopped round. A run that finds one expired leaves that detail out and carries on. Run comments only show runs.

The `nexkit-sweep-reads` artifact holds the reads of a sweep, which the `maintain` job uploads after each sweep ([how long it is kept](logs-and-artifacts.md#download-an-artifact)). The next sweep loads it only after [its provenance check](security.md#repository-code-and-ci). A missing, expired or refused one makes that sweep read everything.

The pull request's state comment, edited in place, holds a hidden JSON record of the latest feedback: the run that holds its checks' result files, and the checks that failed the same way before and after the last fix round. It holds no count of automatic fix rounds: they are the item state's `rounds.counted`, which counts each automatic round when it ends.

It also holds the `bug` issue that the pull request waits for, the last completed review (its commit and up to 30 of its findings: past 30, the blocking ones first, then the others in the reviewer's order, with how many were left out; the findings are the ones it raised and the earlier ones it marked still open), and the recent fix rounds (summary, cause, note, the checks that still failed with their failure signatures and, after a merge, the files that had conflicts).

Recorded text is clipped, and only the last five fix rounds are kept. A passed check keeps its name, command and exit code, not its output, which no prompt reads.

The pull request's state comment always fits GitHub's 65,536 characters.

When the record would not, NexKit first leaves out any passed check's output, then shortens, in this order and each to the most that fits, the failing checks' outputs (keeping their end, down to 2,000 characters each, with the lines that report a failure from what it cut joining their failure lines), the findings other than blocking ones (keeping their start, down to 300 characters), the failure lines to nothing, the outputs to nothing, the blocking findings (keeping their start, down to 300 characters), the other findings to nothing, the blocking findings to nothing, and last the fix rounds.

Each failing check's failure signature is recorded first, so a shortened output still compares as before, and the fix prompt says that NexKit kept less of the output.

With autopilot, each issue it worked on has one record comment, edited in place, that names the command it started last. A pull request whose state comment is in an older format keeps that comment, and NexKit posts a new one in the current format and reads that one from then on.

On each open issue, and on each person's pull request that gets a non-approving review or a `/nexkit` command, the App keeps one `### NexKit state` comment with the engine's state document and its revision. [The GitHub host's page](github-host.md#take-and-store-events-one-at-a-time) says how runs store and take it, and [D18](decisions/d18-every-change-to-the-state-document-raises-its-schema-version.md) governs a change to the document.

An item's state comment that the current schema refuses, or cannot be read, stops the item: its runs store and take nothing and warn, and the item waits for a person. An item's state comment that someone other than the App changed counts for nothing, and the item waits for a person ([troubleshooting](needs-a-person.md#a-comment-of-nexkit-was-changed-by-someone-else)). Deleting the item's state comment has the next run store the first state again. A writer's `/nexkit plan` or `/nexkit go` can store it again without deleting it, and autopilot still waits.

A writer edits the pull request's state comment, and autopilot's record comment, only while it still holds what the writer read ([D1](decisions/d1-state-lives-only-on-github.md)). When another write came first, the writer applies its own changes to the newer state and tries again, a few times: each field it changed takes its value. After the last try it fails and changes nothing. The check narrows the race without closing it, since GitHub has no compare-and-set.

Run and round comments skip this check, so a write between a run's read and its edit can be lost. The item's state comment follows another rule: it is written only as the next revision of the one its writer read, and a stale write is refused ([Write the state comment](github-host.md#write-the-state-comment)).

Each run comment's hidden marker is machine-readable. It holds the command or round, its trigger, its status (running, success, failure, paused or continued) and its outcome, and the other fields of the table below. A plan's record holds `too_large` when the plan says the work does not fit one agent session.

| Field | What it holds |
| --- | --- |
| `round` | The round's number. Round markers only. |
| `url` | The link to the Actions run. |
| `command` | The name of the issue command. Command markers only. |
| `trigger` | What started the run. |
| `action` | The engine action the run carries out, such as `fix` or `review`. |
| `kinds` | The kinds of the run, such as `auto` for an automatic round. |
| `why` | Who or what started it (`started_by`). |
| `conflicts` | Marks a conflict round. Round markers only. |
| `base_sha` | The commit of the base branch that a conflict round started for. Round markers only. |
| `up_to_date` | True when a conflict round found nothing to merge. Round markers only. |
| `conflicts_started` | The base commit for which NexKit started a conflict round. NexKit stores it, with the round as `next`, before it sends the round. Round markers only. |
| `conflicts_resent` | The base commit for which a sweep sent a recorded conflict round once more, because it never ran. It sends it once for each base commit. Round markers only. |
| `resumed` | Marks a run that carries on a paused one. |
| `retry` | Which run again after a transient error this is. |
| `setup` | A digest of the `setup` commands that the round's checks ran with. |
| `status` | Its status, as listed above. |
| `outcome` | Its outcome, from the table below. |
| `head` | The commit the round worked on. Round markers only. |
| `checks` | Whether the round's checks passed. Round markers only. |
| `verdict` | The review's verdict. Round markers only. |
| `tokens` | The tokens the round's agents used. |
| `agents` | The agents of each stage. |
| `attention` | The reason a person is needed. |
| `resume` | The resume record of a paused run: the command, its target and note, the time to run it again and the limit that stopped it (`for`). |
| `passed` | Which checks passed on the head, each with a digest of its `run` command. Round markers only. |
| `carried` | The commit whose approval a review carried over. Round markers only. |
| `on_base` | The commit on the base branch that already holds the change. |
| `decide` | The checklist items that a person decides and the review found not met. Round markers only. |
| `decided_by` | Who accepted those items by approving the head. Round markers only. |
| `changed` | A change that came after the plan or while the round ran. |
| `autopilot` | True when autopilot started the run. |
| `after_merge` | Each `merge.after_workflows` run that an automatic merge started. |
| `waiting_since` | When a merge began to wait for required checks. |
| `refused_clean` | The head that GitHub called mergeable and still refused to merge. |
| `ci_wait` | What an automatic merge waits for in CI. |
| `held_back` | What autopilot held back: a `merge`, a `fix` or `conflicts`. |
| `next` | The inputs of the run that NexKit started or waits to start. |
| `limited` | True when GitHub's API rate limit stopped the run's report, and `route` when it stopped a writer's command in `route`, before its round began: a sweep then never starts that command's continued run again, and the writer is told to comment it again. |
| `updated_branch` | True when the round updated its branch to run again. |
| `setup_updated` | The head after that update. |
| `setup_failure` | The signature of a failed `setup`. |
| `transient_error` | The transient error that ended the run. |
| `unrun` | The stored run that never started. |
| `timed_out` | True when an agent ran out of time. |
| `questions` | The questions a blocked run asks. |
| `protected_paths` | The protected paths that the change must modify. |
| `no_change` | The finding of a run that changed nothing. |

`nexkit status` takes each item's state, hold and waits from the state comment of its issue, as the engine stored it, and not from the text people read or from a round's outcome. NexKit reads a marker only where [Comments and markers](security.md#comments-and-markers) says. The markers can change between releases, so read them through `nexkit status --json`, whose `attention` field gives the reason an item needs a person.

The latest commit whose checks passed becomes the next round's `NEXKIT_VERIFIED_SHA`. For each check, the latest commit on which it passed, with its current command and `setup`, becomes its `NEXKIT_CHECK_VERIFIED_SHA` ([Skipping work that a change cannot affect](checks.md#skipping-work-that-a-change-cannot-affect)). In an automatic review, `route` compares the round's commit with that commit to skip the checks a change cannot affect.

A person meets these outcomes in run comments and in `nexkit status --json`. [What a mention says](needs-a-person.md#what-a-mention-says) says what to do about each one that needs a person.

| Outcome | Meaning |
|---|---|
| `planned` | The plan is posted, and the issue waits for its approval, its answers or a hand-made change. |
| `ready` | Checks and the AI review passed. A person decides what follows. |
| `merged` | NexKit merged the pull request after checks and review passed. |
| `auto_fix` | Checks or the review found something, and an automatic fix round started, up to `fix.max_auto_rounds`. |
| `carry_on` | A writer changed the requirements while the round ran, or before its merge, which did not happen, or the change came before an automatic round that did not carry it. A fix round that carries the change on starts next. It is a person's round and counts no automatic round. |
| `conflict_fix` | The pull request conflicts with its base branch, and a round to resolve it started. |
| `up_to_date` | Git merges the base branch cleanly and GitHub does not report a conflict, so the round had nothing to do. The pull request goes back to where its checks and review left it: ready, merged when `merge.auto` is on, or reviewed again on the same commit when they were of another commit or did not pass. The round counts against neither `fix.max_auto_rounds` nor `conflicts.max_rounds`. |
| `no_change_asked` | A fix round that carried only writers' plain comments found, by its change check before setup and any fix agent, or in the fix agent's own result, that they ask for no change ([Change a plan](change-a-plan.md#change-a-plan)). The engine drops the change the round carried. The pull request goes on as it would without the comment: ready, merged when `merge.auto` is on, reviewed again, or given a round for a later change or a conflict. A plan that autopilot started again only because of such comments, before `/nexkit go`, ends the same way before triage and any plan agent, and posts no plan: the engine takes the stored plan again, so autopilot starts `/nexkit go` or the plan waits for a person as before. The round counts against neither `fix.max_auto_rounds` nor `conflicts.max_rounds`, and autopilot reads it as it reads `up_to_date`. |
| `held` | A label holds the issue, so the round waits. A sweep starts it once no label holds the issue. |
| `ci_waiting` | The checks fail as the default branch does, and its bug issue is open. No fix round starts. Once the default branch passes, the pull request is checked and reviewed again. |
| `retry` | A transient error stopped the run, and the command started again at once. |
| `retry_waiting` | A transient error stopped the run, and the command waits for the next of `retry.wait_minutes`. See [Transient errors](merges-and-waits.md#transient-errors). |
| `paused` | The agent hit its usage limit, or GitHub's rate limit stopped the run's report. The command runs again after the reset, unless `usage_limit.resume` is `false`. See [Usage limits](merges-and-waits.md#usage-limits). |
| `lost` | An automatic run ended without a report. With autopilot, NexKit starts the command again, and a person decides once the starts are used up. See [Failure handling](failure-handling.md#failure-handling). When a later round of the pull request reports, it also marks an earlier round that ended without a report as `lost`. That round mentions no one and starts nothing. |
| `needs_merge` | NexKit writes it on no round. A round whose comment holds it counts against neither `fix.max_auto_rounds` nor `conflicts.max_rounds`. |
| `conflicting` | The round's commit conflicts with the base branch, and no conflict round started. This happens when `conflicts.max_rounds` are used up, when `conflicts.auto_resolve` is off, or when NexKit declines the start or GitHub refuses it. A person comments `/nexkit fix`. |
| `branch_updated` | GitHub refused the merge because the branch was behind its base. NexKit merged the base branch in and started `/nexkit review`. |
| `head_moved` | GitHub refused the merge because the branch moved after the round checked it. NexKit started `/nexkit review` on the new head. If GitHub says it moved but the pull request still shows the checked head, or NexKit cannot read the head, it is `merge_refused`. |
| `superseded` | The base branch moved so that the round's checks or review cannot lead to a merge, or a push moved the pull request's branch past the head they check. NexKit stopped the round, and the next one, or a writer's command that waited, carries on. See [Stopping a round in its checks or review](events-that-start-work.md#stopping-a-round-in-its-checks-or-review). |
| `stop_failed` | NexKit stopped the round in its checks or review after a move of the base branch, but the next round could not start, such as an update of the branch that GitHub refused. A person starts it. A refused dispatch is no such case: the round stays `superseded` and a sweep sends the round again. |
| `merge_waiting` | The automatic merge waits for required checks. See [Failure handling](failure-handling.md#failure-handling). |
| `split_waiting` | The round ended, but its merge waits: an issue above the part, which autopilot filed, is being planned again or revised, or has a writer's change that no plan holds yet. It also waits so when a rate limit, a server error or a dropped connection stops the read of the issues above while a sweep or an approval tries the merge again, and its comment then quotes the error. The round's checks and review stand. Nobody is mentioned, and `nexkit status` shows the item's stored state and names the issue above. A sweep tries the merge once nothing above is moving, however long it waited. See [Automatic merge](merges-and-waits.md#automatic-merge). |
| `recheck_failed` | The checks failed again after a fix round named a cause outside the code. See [Failing checks the base branch fixed](base-branch.md#failing-checks-the-base-branch-fixed). |
| `already_on_base` | The base branch already holds the change, so NexKit closed the pull request and its issue as completed, without merging. See [A pull request brought up to date that changes nothing](base-branch.md#a-pull-request-brought-up-to-date-that-changes-nothing). |
| `issue_closed` | The issue closed while its plan or `/nexkit go` ran, so NexKit published nothing. |
| `merge_issue_closed` | The pull request is approved, but its issue is closed, so NexKit did not merge it. A person merges or closes it. |
| `pull_closed` | A person merged or closed the approved pull request first, so NexKit did not merge it. Nobody is mentioned. Reopened, it waits for a person, who pushes a new commit and comments `/nexkit review`. |
| `agent_untrusted` | Someone without write access edited a vouched issue, so the round ran no agent. A new `/nexkit trust` starts it again. It counts against neither `fix.max_auto_rounds` nor `conflicts.max_rounds`. An automatic fix round is not counted. See [Vouching for an issue](autopilot.md#vouching-for-an-issue). |
| `merge_untrusted` | The same edit stopped a merge. A new `/nexkit trust` starts `/nexkit review`, which merges as usual. |
| `person_reviewed` | `/nexkit review` checked a person's pull request and changed nothing on it. See [A person's pull request](a-persons-pull-request.md#a-persons-pull-request). |
| `no_change` | An implement round found that no change is needed, so the issue closes with its finding, at once or through autopilot's answer. A plan's finding closes it through autopilot. |
| `agent_blocked` | The agent asked questions, or said in `blocker` why it stopped. A person answers the questions, or reads the reason and answers with a command. |
| `agent_error` | The run stopped on an error. Agent errors never retry by themselves, so a person posts the command again. |
| `agent_failed` | The agent job ended without a result. A person posts the command again. |
| `publish_failed` | NexKit could not publish the agent's result. |
| `review_failed` | The AI review did not complete. A person posts `/nexkit review` again. |
| `needs_human` | Checks or the AI review still need attention, and no automatic fix round remains. |
| `merge_refused` | GitHub refused the automatic merge, or the requirements changed since the review and no fix round carries the change on, so NexKit did not try it. A person decides how to unblock it. |
| `retry_failed` | A transient error stopped the run again after every wait of `retry.wait_minutes`. |
| `close_failed`, `on_base_failed` | GitHub refused NexKit's close, or the engine refused to decide the end, though no change is needed or the base branch already holds it. A person closes the issue, or the pull request and its issue. |
