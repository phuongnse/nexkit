# Merges, conflicts and waits

This page is for the owner of a repository who lets NexKit merge its pull requests, close parent issues, resolve conflicts and run commands again, or who chooses whom NexKit mentions. After reading it, you can set each of these and know what NexKit does by itself. The [configuration reference](configuration.md) lists every setting and its default.

## Automatic merge

Automatic merge covers `merge.auto`, which lets NexKit merge a pull request once its checks and review pass. The rules that can still stop a merge are under [Rules that block a merge](#rules-that-block-a-merge).

To let NexKit merge, set:

```json
"merge": {"auto": true, "after_workflows": ["ci.yml"]}
```

With `auto: false`, the default, a person decides every merge. With `true`, the `report` job squash-merges a NexKit pull request as soon as every check passes and the AI review approves. It merges as the [GitHub App](configuration.md#the-github-app). The pull request description says which of the two applies.

The review approves only when no acceptance criterion is unmet. If it could not verify a criterion from the diff, its tests and the check results, NexKit does not merge. The round's comment lists the criteria for a person to confirm, and `notify` mentions its people. Once they confirm, approving the pull request is enough: see [Merge after a person's part](#merge-after-a-persons-part). The review's rules are in [Review](stages.md#review).

Before it merges, NexKit sets the `nexkit/checks` and `nexkit/review` statuses, so you can require those two.

After the merge, NexKit closes the issue the pull request implements. When GitHub's *Automatically delete head branches* setting is on, it also deletes the pull request's `nexkit/issue-<number>` branch. See [After the merge](merged-and-closed-work.md#after-the-merge). A writer's comment or edit after the merge starts nothing. With autopilot, a sweep replies once that the work already merged and that a new issue carries the change: see [A change after the merge or the close](merged-and-closed-work.md#a-change-after-the-merge-or-the-close).

A pull request whose issue a person closed meanwhile is not merged. The round's comment says so, and the pull request waits for a person to merge or close it.

Just before every automatic merge, NexKit takes the issue's events that it has not taken yet, since a sweep notices a change only when it runs. The take sends the engine nothing, since its answer to the change cancelled the accept, and a take that fails only warns: the merge then decides on the stored state.

A change that came while the round ran is already taken, because the round's `report` takes it before it ends the round ([Take an item's events](github-host.md#take-an-items-events)). When a writer changed the requirements since the review, that is, edited the issue or their own comment, or posted a plain comment, and no round carried the change on, NexKit does not merge.

With autopilot, the round ends as `carry_on`: its comment says that the requirements changed since the review, and a fix round carries the change on and revises the plan's criteria ([Change a plan](change-a-plan.md#change-a-plan)). The pull request merges after its checks and review pass again.

Without autopilot, or while a label holds the issue, the round ends as `merge_refused`, and its comment and mention say to comment `/nexkit fix <the change>` on the pull request. A pull request with no such change merges as before, also when the only new comments come from people who cannot write.

A review round can also end while such a change stands and no fix round carries it. The round ends as `ready`, and its comment says that the requirements changed and no round carries the change on yet. The comment, the mention and `nexkit status` name `/nexkit fix <the change>`, or a review that requests changes, and not an approval. The comment lists no checklist items for an approval to accept: the review after the fix round judges them again on its commit.

An approval of that pull request merges nothing and accepts nothing. It gets one reply on the pull request that says why and what carries the change on. The reply names the approver in a code span and mentions no one.

A part that autopilot filed does not merge while a split issue above it is being planned again or revised, or has a writer's change that no plan holds yet. This holds at any level, up to the issue that was split first, and only along parts that autopilot filed. A round that is already running finishes, and its checks and review are recorded as usual. Only its merge waits.

A closed issue above a part holds nothing, whatever a writer wrote on it after its plan, since autopilot never plans a closed issue again. The walk up ends at the first closed issue, and the issues above it are not looked at.

The round ends as `split_waiting`, and its comment names the open issue above that is moving, or quotes GitHub's error when a stop of the read made it wait (see below). Nobody is mentioned. With autopilot on, `nexkit status` names the same issue. A sweep tries the merge again once nothing above is moving. The six hours that required checks may wait do not count here. A new commit on the branch gets `/nexkit review`, as for a merge that waits for checks.

A part that the revised split did not change then merges with its checks and review. A split made by hand, or a repository without autopilot, merges as before. NexKit never merges before it has read what is above. If GitHub's rate limit or a server error stops that read at a round's end, `report` fails and runs again after the wait, and the merge goes on with no person. Any other error ends the round as `merge_refused`: comment `/nexkit review`.

When a sweep or an approval tries the merge again, a rate limit, a server error or a dropped connection at that read makes the merge wait as `split_waiting`. Nobody is mentioned. The comment quotes the error, and the next sweep tries the merge again. Any other error there ends as `merge_refused` too.

### Merge after a person's part

A person's approval can merge a pull request that GitHub refused to merge, so no merge by hand is needed. Which approvals merge, and on which head, is in [Merging after an approval](events-that-start-work.md#merging-after-an-approval). The approval needs the workflow's `pull_request_review` trigger, its job condition and the approvals' own concurrency group, as `nexkit init` writes them. `nexkit doctor` says when any of them is missing.

With autopilot, each sweep also merges the pull request once GitHub reports the pull request as mergeable (`clean`, `unstable` for a check it does not require, or `has_hooks` when the server runs hooks before a push). A head that GitHub reported as mergeable and still refused is not tried again by sweeps.

Each try after a refusal has the guards of every merge. Nothing merges when the issue closed, when an edit by someone without write access came to the vouched issue after a writer vouched for it, when a label holds the issue, or when the base branch already holds the change. A head that moved gets `/nexkit review` instead. A refusal for another reason stays `merge_refused`, and the new mention says why. A pull request that a person merged or closed meanwhile is left as it is, with no mention (`pull_closed`).

A pull request also does not merge when a writer changed the requirements since the review and no round carried the change on, or while a split above its part is being planned again, as [Automatic merge](#automatic-merge) says.

### Rules that block a merge

Branch protection and rulesets apply to NexKit's App too, unless you add the App to their bypass list. When GitHub refuses a merge, the round's comment names the rule and what unblocks it, such as a code owner's review of named files. The pull request then waits for a person. See [The automatic merge was refused](needs-a-person.md#the-automatic-merge-was-refused).

These rules block every automatic merge:

- a required merge queue;
- a base branch that requires signed commits, since NexKit's commits are not signed;
- squash merging turned off for the repository, or left out of the merge methods that a ruleset on the base branch allows.

### Branches that must be up to date

GitHub's *Require branches to be up to date before merging* keeps two pull requests that pass alone from breaking the base branch together. Under this rule, checks count only on a head that contains the base branch's tip. NexKit reads the rule from the branch rules API, or from classic branch protection when its token may read it.

- When the base branch moved while a round's agent worked, `publish` merges its tip after the round's commit, if the merge is clean. The checks then run on a head that can merge. See [A base branch that moved while the agent worked](base-branch.md#a-base-branch-that-moved-while-the-agent-worked).
- When the base branch moves while a round runs its checks or its review, that round cannot lead to a merge. With `conflicts.auto_resolve`, NexKit stops that round, brings the pull request up to date and runs its checks again. A move after the checks, which GitHub refuses at the merge, is handled the same way. See [Stopping a round in its checks or review](events-that-start-work.md#stopping-a-round-in-its-checks-or-review).
- **A push to the branch of a pull request.** When a push moves the branch while a round runs its checks or its review on the old head, the round's `report` notices it and stops that round too. No review of the old head is posted, and the review of the new head carries on as the writer's waiting command or as NexKit's own `/nexkit review`. A fix round's own push does not stop it. A push after that read is caught by the merge. See [Stopping a round in its checks or review](events-that-start-work.md#stopping-a-round-in-its-checks-or-review).
- When the update adds no conflict and the pull request's own change is the one the review approved, the approval carries over. The rule then costs a run of the checks, not a second AI review. See [A pull request brought up to date](base-branch.md#a-pull-request-brought-up-to-date).

### Run workflows after a merge

A merge by NexKit starts your `push` workflows on the base branch, as a person's merge does. `merge.after_workflows` saves runners. Take a costly workflow's `push` trigger off for the default branch, then list the workflow here. A workflow that has both triggers runs twice.

After each merge, NexKit starts every listed workflow that is due on the base branch, with `workflow_dispatch`.

- Each workflow needs a `workflow_dispatch` trigger whose required inputs all have a `default`, because NexKit starts it with no inputs. For example: `on: {pull_request: {}, workflow_dispatch: {}}`.
- `nexkit init --after-workflow FILE`, repeated for each file, sets the list.
- `nexkit doctor` marks ✗ a listed file that is missing, has no such trigger, or requires an input without a default. It also marks ✗ a `push` trigger that runs the file on the default branch, through `branches`, through a `branches-ignore` that leaves that branch out, or through no filter.
- The run uses the base branch's newest commit when it starts, normally the merge commit. Its event is `workflow_dispatch`, so steps limited to `push` events are skipped.
- With autopilot, a finished run starts a sweep, so a failure is noticed within minutes. See [When a finished run is noticed](autopilot.md#when-a-finished-run-is-noticed).
- The round's comment links each workflow it started, or says why a start failed. A failed start does not undo the merge.
- Nothing starts when `merge.auto` is `false` or the merge was refused.

### Run a workflow every few merges

A workflow that costs too much to run after every merge, such as a long CI, CodeQL or performance test, can run once every few merges. This is better than a `schedule`, which GitHub may delay or drop.

```json
"after_workflows": [
  "smoke.yml",
  {"workflow": "ci.yml", "every": 5},
  {"workflow": "codeql.yml", "every": 30}
]
```

After each merge, NexKit looks at the latest run of each such workflow on the base branch, whatever started it and however it ended. It counts the commits on the base branch since that run's commit. It keeps no count of its own, so a person's push that ran the workflow starts the count again.

- When the count reaches `every`, NexKit starts the workflow, as described above.
- While a run of the workflow on the base branch is queued or in progress, NexKit starts none.
- When in doubt, NexKit starts the workflow. That is when the workflow has no run on the base branch, when that run's commit is missing from the base branch, or when GitHub cannot tell.
- A start that failed is tried again at the next merge, since the count is still at `every` or above.
- For a workflow it did not start, the round's comment says how many of its commits have come, or that a run has not finished yet.
- NexKit watches the runs it starts like those of any other entry. With autopilot, a failure that repeats on the base branch opens a `bug` issue, and pull requests that fail the same way wait for it.
- A plain file name, or `"every": 1`, starts the workflow after every merge, even while another run of it has not finished.
- `nexkit doctor` rejects an `every` that is not an integer from 1 to 1000.

## Parent issues

Parent issues covers whether NexKit closes a parent issue when its last open sub-issue closes. GitHub leaves a parent open, because a parent can mean more than the sum of its parts.

To close parents when their sub-issues close, set:

```json
"close_parent_issues": true
```

Turn it on in a repository where a parent is only its sub-issues, for example after a too-large issue is split. NexKit closes the parent as completed when the last open sub-issue closes and at least one sub-issue was completed. Otherwise a person decides. The rules are in [Closing parent issues](events-that-start-work.md#closing-parent-issues).

NexKit decides on the parent's stored state, which lists at most ten sub-issues. So:

- an open sub-issue that the state does not list keeps the parent open, such as an eleventh one or one added after the split;
- only the first ten sub-issues count as completed parts, so a parent whose only completed part is the eleventh waits for a person;
- a parent that NexKit stored before it had sub-issues, such as one a person split by hand later, is left to a person, unless a writer comments `/nexkit split` on it. The comment names its parts, or takes every sub-issue it has when it names none, and the parent then ends by the rules above, with the named parts as its list. An open sub-issue that the comment does not name keeps the parent open. Without that comment, its run's log and `nexkit status` say why it waits;
- a parent whose own plan found no change is closed by that plan once all its sub-issues are closed, with or without `close_parent_issues`. It is the plan's own close, as for an issue with no sub-issues. A sub-issue that is still open keeps it waiting.

Without this setting, autopilot lists a parent whose sub-issues are all closed under *Needs a person*. The workflow must listen to `issues: closed`, as `nexkit init` writes it. `nexkit doctor` warns when it does not.

With this setting off and autopilot on, a closed issue's run still stores the close in the issue's state, sends a sub-issue's end to its parent's queue and starts a sweep. It closes no parent. With this setting and autopilot both off, a closed issue starts a short run that ends at once.

## Mentions

Mentions covers the comment that tells the people in `notify` when a run needs them.

To mention an owner, set:

```json
"notify": ["owner"]
```

NexKit mentions the listed people when a run ends in a state that needs a person. Right after the run's comment, it posts the mention on the issue, or on the pull request once there is one, such as:

> @owner a person is needed: answer the plan's questions with `/nexkit plan <answers>`. The
> plan asks for decisions that are the owner's to make:
>
> 1. `Which host?`
>    - `Fly.io` (recommended)
>    - `Render`

The mention says what to do, why NexKit does not do it itself and where to look. See [What a mention says](needs-a-person.md#what-a-mention-says). Every question, checklist item and criterion to decide or confirm is written out whole, unless the list is very long: then the mention cuts it short and names the comment that holds it whole. The mention is its own comment because GitHub notifies people mentioned in a new comment, but not in an edited one. The run's comment is edited when the run ends.

- The outcome of the run decides whether a mention is posted, never a judgment by the agent. See [How it works](how-it-works.md#when-a-person-is-needed).
- A run mentions at most once. Only the logins in `notify` are ever mentioned. Write them without `@`.
- `nexkit doctor` warns about a listed login without write access, but NexKit still mentions it.
- `[]` posts nothing.
- With autopilot, an issue that starts waiting for a person without a run that mentioned anyone, such as one whose command never ran, is mentioned by the next sweep, once for its latest run.
- Autopilot runs unattended, so `nexkit doctor` says when autopilot is on and `notify` is empty. `nexkit init --notify LOGIN`, repeated for each login, sets the list.

## Conflicts with the base branch

Conflicts with the base branch covers how NexKit keeps its open pull requests free of conflicts when the base branch moves. It matters most with `merge.auto` and several issues at once, since each merge can make other pull requests conflict.

To fix conflicts automatically, set:

```json
"conflicts": {"auto_resolve": true, "max_rounds": 3}
```

With `auto_resolve: false`, the default, a person comments `/nexkit fix` on a pull request that conflicts with its base branch. With `true`, each open pull request that conflicts after the base branch moves gets an automatic fix round. The round merges the base branch and keeps both sides. Which events start a round, and how a round that is running waits or stops, is in [Resolving conflicts](events-that-start-work.md#resolving-conflicts) and [Stopping a round in its checks or review](events-that-start-work.md#stopping-a-round-in-its-checks-or-review).

- A conflict that needs a choice ends the round as `blocked`, with its questions. A person answers with `/nexkit plan <decisions>` on the issue, as `/nexkit fix` is refused while the round waits for answers.
- When the base branch moved while a round's agent worked and conflicts with the round's commit, the round pushes its commit, skips its checks and AI review, and starts a conflict round at once. See [Failure handling](failure-handling.md#failure-handling).
- Each pull request gets at most `max_rounds` of these rounds, which is 3 by default, apart from `fix.max_auto_rounds`. It also gets one round per base commit, until another round of the pull request has run.
- When GitHub refuses a merge because branch protection wants the branch up to date, NexKit merges the base branch into it on GitHub and runs its checks again. Each pull request gets at most `max_rounds` of these updates too, counted apart from its conflict rounds, so by default it can get 3 of each. A refusal that says required checks are "expected" on a pull request that GitHub reports as behind counts the same, also while the merge waits for them. The AI review runs again only when the pull request's own change differs from the one it approved.
- `nexkit doctor` warns when the `push` trigger is missing. Without it, the other triggers in [Resolving conflicts](events-that-start-work.md#resolving-conflicts) still start the check.

## Usage limits

Usage limits covers what NexKit does when an agent's account reaches a limit that resets. By default, it runs the same command again after the reset.

To choose what happens at a limit, set:

```json
"usage_limit": {"resume": true, "retry_minutes": 60, "wait_minutes": 330}
```

When an agent hits its usage limit, NexKit moves the stage to one of the agent's [fallback agents](configuration.md#fallback-agents), if any. With none left, it pauses the run and shows the reset time in its comment. With `resume: true`, it runs the same command again after the reset. The full behaviour is in [Usage limits](usage-limits.md#usage-limits).

- With `resume: false`, the comment still names the limit and the reset time. A person comments the command again.
- When the reset time is unknown, NexKit runs the command again after `retry_minutes`, which is 60 by default.
- Each runtime says whether it reports usage limits. `claude-code` does.

NexKit starts a run that waits for the reset, however far away it is. Each such run waits for at most `wait_minutes`, which is 330 (five and a half hours) by default. Then it starts the next one, until the reset. The command resumes within ten minutes of the reset.

These runs use no agent and no repository code, but they hold a runner for the whole wait. The runner is free on public repositories and billed on private ones. A weekly limit can hold one for days. Set `wait_minutes` to 0 to spend none: the hourly schedule then resumes the command.

The same settings apply to a run that GitHub's API rate limit stopped, when `report` did not wait for the reset, or failed again after it, and left its record: it resumes at the limit's reset, or after `retry_minutes` when the record has no reset. [Failure handling](failure-handling.md#failure-handling) says how often one command waits so.

The same settings apply to a sweep that holds back its starts because the App has too few GitHub API calls left: the waiting run waits for the reset and then starts a sweep ([Calls left of GitHub's API](autopilot.md#calls-left-of-githubs-api)).

The job that sent a waiting run checks that GitHub started it, and sends it once more when it did not (see [Failure handling](failure-handling.md#failure-handling)). The hourly `schedule` stays as a safety net: it starts a waiting run that GitHub never started twice, at any distance, and with `wait_minutes` at 0 it resumes the command. A sweep is another: it starts a waiting run for a paused command that is more than 15 minutes past its time, as when GitHub's rate limit stopped the waiting run (see [Resuming after the reset](usage-limits.md#resuming-after-the-reset)).

`nexkit init` writes the schedule, and `nexkit doctor` warns when it is missing. GitHub runs scheduled workflows when it can, so a scheduled run can come hours late. A schedule run with nothing to resume runs only the workflow's `item` job and the pipeline's `route` and `maintain`. It takes well under a minute and runs no agent. To check less often, change the `cron` line, for example to `"23 */3 * * *"`.

`nexkit doctor` and `nexkit status` report a workflow that GitHub or a person disabled, and a schedule that has not run for three of its own intervals: three hours for the hourly line, nine for `"23 */3 * * *"`, three days for a daily one. See [A scheduled run does not come](troubleshooting.md#no-scheduled-run-of-nexkityml-since).

## Transient errors

Transient errors covers a run that stops for a reason outside the work, such as an overloaded API or a lost runner. [Failure handling](failure-handling.md#failure-handling) says what counts. A key that the API itself refuses is not transient: that stop waits for a person at once.

To change the waits, set:

```json
"retry": {"wait_minutes": [15, 30, 60]}
```

NexKit runs the same command again, with the same note, after each wait in turn. By default that is 15 minutes after the first stop, 30 after the second and 60 after the third. An outage usually lasts minutes to hours, which is why the waits grow. A stop after the last wait waits for a person. Its comment lists every error the command's runs stopped on.

A `setup` failure during implement or fix that repeats the command, exit code and last lines of output of the run before asks a person at once, since the base branch is likely broken and another try fails the same way. A new command starts the comparison afresh. Output that reads like an outage, such as a 503 or a refused connection, keeps the waits even when it repeats. What the comparison ignores, such as runner paths and times, is listed in `nexkit/checks.py`.

A fix round whose `setup` fails on a head that is behind its base branch gets the base branch merged in first, since the base branch may have fixed what `setup` needs and an agent that never starts cannot merge it. NexKit updates the branch through GitHub's update-branch call and runs the same command again at once on the new head, with the same note. That run is the first of the waits above, so the update happens once per command, and a `setup` failure that repeats on the new head asks a person at once.

- While it waits, the run's comment shows ⏸️ with the time the command runs again. It also shows which run this is out of how many, and from the second on, the errors so far. `nexkit/checks` and `nexkit/review` stay as the round left them, except that a review waiting to run again is pending. A review that runs again runs the checks again first, and the round is decided on them.
- `nexkit status` lists the issue or pull request with its stored state and a `time` wait that says when the command runs again, not under *Needs a person*. The run that starts the command is shown as `(retry N)`. Once it starts, the run's comment shows ⏭️ `continued`.
- A wait holds no agent runner. NexKit starts the run that waits for paused commands, and that run also resumes runs paused at the [usage limit](#usage-limits). It may wait as long as the longest of these waits. The hourly `schedule` starts what that run missed, as does a sweep for a command more than 15 minutes past its time, so `nexkit doctor` warns when the schedule is missing.
- A new command on the same issue or pull request ends the wait, and the waiting run then starts nothing. A job that a person cancelled never runs again.
- Runs started again count against neither `fix.max_auto_rounds` nor `conflicts.max_rounds`.
- `[0]` runs the command again once, at once. A 0 among other waits runs it again at once at that place. `[]` waits for a person at the first such stop.
- The update of a head that is behind its base branch needs `conflicts.auto_resolve`, an update left under `conflicts.max_rounds` (counted with the updates before a merge), no label that holds the issue and a head that does not conflict with its base branch.
- When NexKit does not update such a head, the round's comment says why, and the usual wait follows. The engine names the reason, and NexKit's comment only words it: a conflict with the base branch, `conflicts.auto_resolve` off, updates used up, a label that holds the issue, a command that already ran again, or an empty `retry.wait_minutes`. A refusal by GitHub, or a head that did not move, is the host's own result and shows first. A head that is not behind its base branch gets the waits alone.
