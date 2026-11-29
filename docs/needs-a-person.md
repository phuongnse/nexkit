# When a person is needed

This page says what each stop where NexKit waits for a person means, and what a person does there. It follows [Troubleshooting](troubleshooting.md), which covers setup, commands and runs, agents, and pull requests and merges.

## When NexKit waits for a person

At most of these stops NexKit mentions `notify`, and `nexkit status` lists the item under
*Needs a person* with its reason; a few are results a person should check. Each entry
says what the person who decides, or a session working for them, does (see [Who does
what](how-it-works.md#who-does-what)). Never guess a cause: a cause counts only when a run
log, a trace or a result file shows it.

### What a mention says

Every mention, and every reason under *Needs a person* in `nexkit status`, says three
things: what to do, why NexKit does not do it itself, and where to look. The mention for
each outcome of a run, and for an engine refusal, is:

| Outcome | `@owner a person is needed: …` | It also names |
|---|---|---|
| plan with questions | answer the plan's questions with `/nexkit plan <answers>`. The plan asks for decisions that are the owner's to make | every question, with its options |
| plan too large | split the issue by hand into parts that each fit one session, with the `request` skill, or make it smaller and comment the change on it. The plan says the issue is too large for one session | |
| plan finds no change | check the plan's finding, then close the issue, or comment `/nexkit plan <what still needs changing>`. The plan finds that no change is needed, and NexKit closes an issue by itself only with autopilot | |
| plan or round needs protected paths | make the change in the protected paths (…) by hand, as the plan says. Only a person changes protected paths | the paths |
| a recommended close | answer the questions: an answer that is the option to close the issue closes it as not planned. The agent recommends closing the issue, and NexKit closes it by itself only when that is a round's one recommendation, with its finding that no change is needed | |
| `agent_blocked` | answer the questions in the run's comment with `/nexkit plan <answers>`, or `/nexkit go <answers>` when they leave the plan as it is (on a pull request: with `/nexkit fix <answers>`). The agent stopped at a decision that is the owner's to make | every question, with its options |
| `agent_blocked`, on a pull request, a new plan recommended | answer with `/nexkit plan <answers>` on the issue to plan it anew, or with `/nexkit fix <answers>` on the pull request for an answer that keeps its scope. The agent stopped at a decision that is the owner's to make. Autopilot's wait and `nexkit status` give a different reason. The round recommends changing the issue's scope, which only a new plan carries out, and a new plan would leave the open pull request behind | every question, with its options |
| `agent_blocked`, nothing to answer | read why the agent stopped in the run's comment, then answer with `/nexkit go <instructions>` or `/nexkit plan <changes>` (on a pull request: read why the agent stopped in the round's comment, then comment `/nexkit fix <instructions>` on the pull request, or `/nexkit plan <changes>` on the issue to plan it anew). The agent stopped before it finished and asked no question, and NexKit never runs a blocked round again by itself | |
| `agent_error` | read the error in the run's comment and log, remove its cause, then post the command again. The run stopped on an error, and NexKit runs a command again by itself only after an error of the service, the network or the runner | the error |
| `agent_error`, out of time | comment `/nexkit plan` to split the issue into parts that each fit one session, or raise the stage's `timeout_minutes`. The agent ran out of time before it finished | |
| `agent_failed` | read the agent job's log for why it ended, then post the command again. The agent job ended without a result, so NexKit had nothing to go on | |
| `publish_failed` | read the publish job's log, remove the cause, then post the command again. NexKit could not publish the result | the error |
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
| NexKit's engine refused to decide | read why below, then carry the issue on with `/nexkit plan` or `/nexkit go`. NexKit's engine refused to decide its next step: see [below](#nexkits-engine-refused-to-decide-the-next-step) | the engine's refusal |
| `paused`, not resumed | post the command again once the usage limit has reset. The agent hit its usage limit, and NexKit does not resume this run | |
| `retry_waiting`, long past its time | post the command again, and check that NexKit's workflow has its `schedule` trigger. It was to run again after a transient error, and no run started it | the time it was to run |

Questions, checklist items to decide and criteria to confirm follow as a list, each whole,
as the run's or round's comment lists them, so that a person decides from the mention
alone. Only a list longer than `LISTED_LIMIT` (`nexkit/report.py`) characters ends early, at the end of a word, and the
mention then says that NexKit cut it to fit GitHub's limit on a comment and which comment
has it whole. `nexkit status` gives the same reason, with each item of a list on a line of
its own.

Text that an agent, GitHub or a person wrote, such as a question, an error or a path, is
quoted in a code span on one line, and a login such as an issue's author is named in a code
span too, so that a mention reaches only `notify`. Autopilot's own reasons follow the
same form, such as `read the issue, and comment /nexkit trust on it if you trust it.
Autopilot leaves it alone: opened by @someone, who cannot write to the repository`.

### Publishing failed after `/nexkit go`

Read the run's comment and the `publish` job's log. A server error, a rate limit or a
dropped connection is not the cause: `publish` already tried four times, and NexKit then
runs the command again after each wait of `retry.wait_minutes`. A run that stops that way
after the last wait ends as `retry_failed` (see [A run kept stopping on a transient
error](#a-run-kept-stopping-on-a-transient-error) and [Failure
handling](failure-handling.md#failure-handling)). When the base branch was force-pushed, the
same `/nexkit go` implements the plan again on it (see [the troubleshooting entry](troubleshooting.md#which-is-no-longer-on-main)). Otherwise find the cause,
such as a branch rule or a missing App permission, before posting `/nexkit go` again: it runs
the whole implement round again, and stops the same way while the cause stays.

### A question without a recommended option, or asked again

Answer every question in one comment, one short line each:

- A plan's questions, or those of a blocked `/nexkit go`: with autopilot, comment the
  answers on the issue, without a command; the next sweep plans again with them (see
  ["Autopilot waits after a `/nexkit go` that was blocked or failed"](troubleshooting.md#autopilot-waits-after-a-nexkit-go-that-was-blocked-or-failed)). Without
  autopilot, comment `/nexkit plan <answers>`, or for a blocked `/nexkit go` whose
  answers leave the plan as it is, `/nexkit go <answers>`. An option the comment marks
  *(needs a new plan)*, such as splitting the issue, always takes `/nexkit plan`.
- A blocked round on a pull request: `/nexkit fix <answers>`, or `/nexkit plan <answers>`
  on the issue for an option marked *(needs a new plan)*.

**To close the issue through an answer,** pick the option the comment marks *(NexKit
closes the issue as not planned)*: comment `/nexkit go <that option>` or `/nexkit plan
<that option>`, or with autopilot the option alone, in a comment of someone with write
access. Write it as its text, give or take case, quotes and a final full stop, or as its
number when NexKit asked one question, such as `/nexkit go 2`. NexKit closes the issue
as not planned, with a comment that quotes your answer and links the run or plan that
asked, and runs no agent. An answer that says more, such as the option and a condition,
goes to the next round as a note. While a NexKit pull request for the issue is open,
close both yourself. Agents offer closing only as such an option; a round on a pull
request never offers it.

When a question comes back after autopilot's answers, or after yours, the recommended
option did not settle it. Read what is new in the question and why, and answer from the
plan, the issue and the repository's docs, not with the same option again. When the
answer is to wait for another issue, mark the issue *blocked by* it, with its reason line
(see the [`request` skill](../skills/request/SKILL.md)); with autopilot, the issue is
planned again once that issue closes. A question that asks a person to download or attach
a CI run's files: see [Evidence from a CI run is
missing](#evidence-from-a-ci-run-is-missing).

### A run kept stopping on a transient error

NexKit already ran the command again after each wait of
[`retry.wait_minutes`](merges-and-waits.md#transient-errors), and the comment lists every error. Read them and the run logs.
When the cause has passed, for example the service answers again, post the same command
again. Otherwise wait until it has: another run now stops the same way. When the stops
were results that did not fit the schema, the cause is the model, not a service: post the
command again once, and if it stops the same way, use a stronger model for that stage.
When outages of a service the repository's `setup` downloads from often last longer than
the waits, add longer waits, such as `[15, 30, 60, 120, 240]`.

While a command still waits to run again, its comment shows ⏸️ with the time, and
`nexkit status` lists it as `retrying`: nobody needs to act. A command posted meanwhile
replaces the wait.

### No automatic fix rounds left

Read the failing checks' output and the result files in the round's `nexkit-checks`
artifact, or the review's findings. When the same check failed the same way in the last
rounds, ask for the cause first: `/nexkit fix Find the cause of the <check> failure from
the result files first, with evidence, then change code only for that cause.` Otherwise
post `/nexkit fix` with the review's blocking findings and its unmet criteria. When this
stop comes often, `fix.max_auto_rounds` may be too low.

### A round ended as `recheck_failed`

The fix round found a cause outside the code, and the checks failed again on the same
commit (see ["The agent finished without changing any
files"](troubleshooting.md#the-agent-finished-without-changing-any-files)). Check the service or registry that the finding names, in the run log.
When it works again, comment `/nexkit review`. When the result files show that the
failure comes from the code after all, post `/nexkit fix` with that evidence.

### A command got the reply that the implement round still runs

The command, or *Request changes* review, did not run. Post it again once the
`/nexkit go` run that opened the pull request has ended (see [One run at a
time](how-it-works.md#one-run-at-a-time)). With the workflow's `item` job, the run waits in
the queue instead, so this reply comes only from a workflow without it: run `nexkit doctor`.

### An issue closed as `no_change` that still needs a change

The run's or plan's comment holds the finding and its evidence. Check them, for example
that the failing test no longer fails on the default branch after the commit the finding
names, or, for a failure from outside the repository, that the logs name the outside
cause and that the run the comment links as *Passed since* ran the same jobs.
When the evidence contradicts the finding, reopen the issue and comment
`/nexkit plan <what still needs changing, with the evidence>`. A blocked round closes its
issue only when its one question's recommended option is the one its `closes` names, so a
round that recommended waiting, such as for a pull request that is not merged, never
closes it.

### A pull request closed as `already_on_base` whose change is not on the base branch

NexKit closes a pull request this way only when GitHub shows it changes no file against
its base branch, so whatever it changed, its base branch has now. The round's comment
names the commit that brought the change when NexKit can tell one. When the issue still
needs a change, for example because that commit fixed only part of a CI failure, reopen
the issue and comment `/nexkit plan <what still needs changing, with the evidence>`.

### Conflict rounds used up

The pull request had `conflicts.max_rounds` automatic conflict rounds, and no more start
by themselves. Read the last one: when it was blocked on a choice, answer it with
`/nexkit fix <decisions>`. Otherwise comment `/nexkit fix` yourself, with any rule the
conflict needs, such as which side's numbering to keep. A round that ended as
`conflicting` is the same case: its commit conflicted with the base branch, so its checks
and review did not run, and no conflict round was left to start.

### A round ended as `stop_failed`

The base branch moved while the round ran its checks, so that they could not lead to a
merge, and NexKit stopped the round, but the round that should follow did not start: the
comment says why, such as an update of the branch that GitHub refused. Comment `/nexkit
fix` when the pull request conflicts with its base branch, otherwise `/nexkit review`
after merging the base branch into it.

### A round needs a manual merge

The merge the round needs, for a conflict in a protected path, is one NexKit cannot publish,
so the round stopped before its agent (see [the troubleshooting entry](troubleshooting.md#conflicts-with-main-in-protected-paths)):

1. Merge the base branch into the pull request's branch yourself, in a separate worktree,
   and resolve the conflicts.
2. Run the repository's `setup` and `checks` commands locally.
3. Push to the branch, then comment `/nexkit review`.

### An implement or fix round ran out of time again

NexKit asked for one split plan already, and a part inherits the time-outs of the issues
above it (see [Parts of a split](autopilot.md#parts-of-a-split)). Do not split it again blindly.
Read the plan, the run log and the result files in the round's `nexkit-checks` artifact.
When they show why the round did not finish, comment
`/nexkit plan <the cause, with the evidence, and the smallest change that removes it>`.
When they show no cause, find it first, for example by running the slow check locally;
then split the issue by hand with the `request` skill, or comment a smaller plan. NexKit
does not split an issue again once it is at the deepest level of parts that
[Parts of a split](autopilot.md#parts-of-a-split) allows; split it by hand.

### A plan is too large again

Autopilot already planned once more after a plan that was too large and suggested no
parts, suggested parts titled like the issue, or suggested more parts than a plan may suggest (see
[Parts of a split](autopilot.md#parts-of-a-split)), and the second plan did the same; or the issue is at the
deepest level of parts that Autopilot allows, where NexKit splits no further. Read the plan: its *What changes* and implementation notes
usually show the steps. Split the issue by hand into parts that each fit one session, with
the [`request` skill](../skills/request/SKILL.md), or make the issue smaller and comment
the change on it, which with autopilot plans it again. At that deepest level the scope
was set levels above, so split it by hand, or implement it yourself. File each part as a
sub-issue of the issue: it reads every issue above it, as NexKit's parts do, so link
rather than copy the rules they hold.

### A diagnosis round stopped as `blocked`

It found no cause in the evidence (see [Diagnosis
rounds](failure-handling.md#diagnosis-rounds)). Do not pick a cause without evidence. Read
what it found, the run log, the result files and the CI evidence the round downloaded;
its *Collect issue context* log lists it. When they show the cause, post
`/nexkit fix <the cause, with the evidence>`. Otherwise answer its question, or find the
cause first.

### A round failed because of its plan

When the run log or the result files show that the plan asked for the wrong thing, change
the plan as [Changing a plan](stages.md#change-a-plan) says. For a
`/nexkit go` that stopped, comment the change on the issue: with autopilot, the next sweep
plans again with it; without, comment `/nexkit plan <what to change>`. On a pull request,
post `/nexkit fix <what to change>`.

### The plan's change is in protected paths

NexKit rejects a change to a protected path (see ["The change modifies protected
paths"](troubleshooting.md#the-change-modifies-protected-paths)). A plan whose change needs one says so under *Needs a
hand-made change*, and autopilot starts no `/nexkit go` for it; a `/nexkit go` or fix
round that finds it needs one stops as `blocked` with the paths, and autopilot answers
none of its questions. A person makes the change by hand, exactly as the plan says, in a
pull request that closes the issue. NexKit's checks do not run on a pull request it did
not open, so run the repository's checks before merging it. When the plan also changes
code outside the protected paths, make the protected part first, then comment
`/nexkit plan` so the plan covers only the rest.

### The plan comment says triage failed

The plan ran on the previous plan's profile, or on `default_profile` (see
[Profiles](agents-and-profiles.md#profiles)). When that profile is wrong for the issue, comment
`/nexkit plan Use the <profile> profile`.

### The plan names a profile that no longer exists

The round stopped before any job ran. Comment `/nexkit plan`, so that triage chooses a
profile that exists, then post the command that stopped again. Read the new plan before
you post `/nexkit go`: it may differ.

### A usage-limit pause with an unknown reset time

NexKit does not resume it (see the [usage limit entry](troubleshooting.md#the-agent-stopped-at-the-accounts-usage-limit)). Comment the command
again after the reset.

### Every run misses a cache

The *Restore caches* step lists each entry as missed. Check that a workflow on the default
branch uses [NexKit's cache action](configuration.md#caches), which `nexkit doctor` says,
and that it succeeds: it saves only at the end of a successful job. Its log says whether a
run saves or only restores. Hand-written `actions/cache` steps must repeat each entry's paths
and key files in the same order; the action needs none of that.

### A checklist item waits for a person's decision

The review found a [checklist item that a person decides](configuration.md#review-checklist)
not met, such as a change that accepts a risk. No fix round starts for it, since a fix
cannot meet it without undoing the change. Read the item and the review's evidence in the
round's comment. To accept it, approve the pull request: NexKit turns `nexkit/review` green
on that commit and, with `merge.auto`, merges it; with it off, merge it yourself. Approve
the commit the round reviewed; after a new commit, wait for its review and approve again. An
approval of a commit that is no longer the head merges nothing.
To reject it, comment `/nexkit fix <what to change>`, or close the pull request.

### A review gave no answer for a checklist item

A review must answer every item of [`review.checklist`](configuration.md#review-checklist),
so it gave no verdict and nothing merged. Comment `/nexkit review`. When it happens again,
read the item in the run's prompt: an item that says two things at once or that the diff
cannot show is hard to answer, so reword it.

### The review job errored

NexKit already ran the review again after the waits of `retry.wait_minutes`, after a
transient error or a review that left no result. The round's comment says why. Comment
`/nexkit review` to try again, unless it names an authentication error that NexKit does not treat
as transient: fix the review agent's secret first, since another try stops the same way (see ["The AI review did not complete"](troubleshooting.md#the-ai-review-did-not-complete)).

### The automatic merge was refused

The round's comment says why, and NexKit handles the refusals that pass (see
["Automatic merge was not possible"](troubleshooting.md#automatic-merge-was-not-possible)). While a pull request
waits for required checks (`merge_waiting`), a required check that fails gets an
automatic fix round and a new commit gets `/nexkit review`, so nobody needs to post
either. It waits for a person only:

- when a required check failed and no automatic fix round is left: see [No automatic fix
  rounds left](#no-automatic-fix-rounds-left);
- when the checks neither passed nor failed within the time that
  [Autopilot](autopilot.md#autopilot) gives them: find out why from their
  runs, for example a workflow that never started on the branch, start it again, and
  comment `/nexkit review` once they can pass;
- when its issue left autopilot's scope, since only sweeps try the merge again: merge it
  yourself, or bring the issue back into the scope.

For any other rule, the round's comment and the mention say what unblocks the merge, under
**What unblocks it**. No merge by hand is needed after that: an approval by someone with
write access sends a `step` run that merges the pull request in the issue's queue, after
the rounds and commands already there, and with autopilot, a sweep sends a `step` run
that merges it once GitHub reports it as mergeable, such as after a rule changed (see [Merge after a
person's part](merges-and-waits.md#merge-after-a-persons-part)). An approval starts nothing while the workflow's
`pull_request_review` trigger lets only *Request changes* reviews through: update it as
`nexkit init` writes it, which `nexkit doctor` checks. NexKit reads the base branch's rules, the pull request's reviews,
files and conversations, and the repository's merge settings, and names:

- **a code owner's review**: the files that need it, each with its lines added and removed
  and its owners from the base branch's `CODEOWNERS`, leaving out a file whose owner
  approved; a code owner approves the pull request. NexKit's App cannot review its own
  pull request. A team counts as not approved, since NexKit cannot tell who is in it;
- **required approvals**: how many the rule wants and how many there are;
- **a review that requests changes**: its reviewer approves or dismisses it;
- **open review conversations**: resolve them;
- **a draft, a merge queue, signed commits, a required deployment, or squash merges turned
  off**: the step each needs.

Classic branch protection, which NexKit's token may not read, is named from GitHub's
review decision and its words. Any other refusal quotes GitHub's answer: merge the pull
request yourself or change the rule.

### An approved pull request has criteria the review could not verify

Check each listed criterion as [Reviewing a pull
request](how-it-works.md#reviewing-a-pull-request) says. When a test or a check could
show it, comment `/nexkit fix Add tests that show these criteria, so the review can
verify them: <criteria>`. When nothing can, the person who decides confirms it from the
diff and the check results, then merges.

### A run kept ending without a report

A sweep marked the run as ended without a report and started it again, as
[Runs that never end](work-without-a-command.md#runs-that-never-end) says, and each run ended the same
way; or it was a person's command, which NexKit never starts again (see [Runs that never
end](work-without-a-command.md#runs-that-never-end)). Read the workflow runs for why they ended, such as
cancelled runs, lost runners or jobs that GitHub never created, and check
[githubstatus.com](https://www.githubstatus.com) for an outage of GitHub Actions. Once
Actions works again, post the same command once more. When it ends without a report
again, find the cause in the Actions run before you try again.

### NexKit's engine refused to decide the next step

NexKit's engine decides what an issue or pull request does next. When it refuses to decide,
NexKit gives this reason: "read why below, then carry the issue on with `/nexkit plan` or
`/nexkit go`. NexKit's engine refused to decide its next step: `…`". The reason shows in
mentions, and in `nexkit status` under *Needs a person*, for issues and their pull requests.

Read the quoted refusal. When it names a NexKit comment that someone else changed, see
[A comment of NexKit was changed by someone else](#a-comment-of-nexkit-was-changed-by-someone-else).
Otherwise comment `/nexkit plan` to plan the issue again, or `/nexkit go` when its plan still
holds. If that command stops on the same refusal, report a NexKit issue with the refusal, as
for "NexKit stopped on <exception>" under [Agents](troubleshooting.md#nexkit-stopped-on-exception).

### A command or round did not start

Autopilot starts again a command that never ran, and a run that a round started, as [*A command
starts once*](work-without-a-command.md#a-command-starts-once) and [*Runs that never end*](work-without-a-command.md#runs-that-never-end)
say. These starts cost no agent time when GitHub creates no job. When the last start does not
run either, the issue waits for a person, with a reason that says GitHub created no job or
ended the runs without a report, as in an outage of GitHub Actions (see ["Autopilot does not
start an issue"](troubleshooting.md#autopilot-does-not-start-an-issue)). Read the dispatched run in the Actions tab, or the reply on the
issue or pull request, for why it did not run, such as a refusal by
`route`, a run cancelled in the queue, or [an outage](https://www.githubstatus.com). Once
the cause is gone, post the command yourself, once.

### Evidence from a CI run is missing

NexKit downloads the evidence of the CI runs that an issue names (see [Evidence from CI
runs](checks.md#evidence-from-ci-runs)), so never answer a question by
downloading or attaching a run's files. Read the round's *Collect issue context* log:

- When the run was not named, post the command again with the CI run's link in its note,
  such as `/nexkit fix <run link>` or `/nexkit plan <run link>`. Link the CI workflow's run, not a NexKit run: NexKit's
  own runs never count.
- When the download failed for a transient reason, post the command again.
- When the artifacts expired, the evidence is gone: reproduce the failure, or decide
  without it.

### Autopilot leaves an issue alone

Run `nexkit status`, which gives the reason (see ["Autopilot does not start an
issue"](troubleshooting.md#autopilot-does-not-start-an-issue)). Autopilot never takes an issue opened by someone without write
access by itself, because its text would drive an implement session. A person with write
access reads it as untrusted text, and comments
[`/nexkit trust`](autopilot.md#vouching-for-an-issue) on it when they trust it.

An issue that a workflow opened needs its workflow in `autopilot.trusted_workflows` and a
marker that checks out. The reason names what failed: a workflow that is not listed, a run
that does not exist, ran on another branch, was started by a pull request or was not running
when the issue was opened, or an edit by someone without write access. Fix the workflow or
the setting for the issues it opens next, and comment `/nexkit trust` on this one once you
have read it: see [Issues from a workflow](autopilot.md#issues-from-a-workflow).

An issue that a writer vouched for is left alone again after an edit by someone without write
access. Read what changed, and comment `/nexkit trust` again if you trust it.

### A comment of NexKit was changed by someone else

The reason under *Needs a person* names who changed which comment of NexKit's, on the issue
or on its pull request. GitHub lets anyone with write access, and any token, edit the App's
comments, so NexKit reads the markers of a comment only when, by its edit history, no one
but the App ever changed it. Autopilot starts, merges and fixes nothing for the item while
such a comment is there, since its state, run or answers records may not be NexKit's.

Read the comment and its history. Then either:

- Delete the comment, which hands the item back to autopilot. When it is the pull request's
  state comment, the state starts again from nothing, including the count of automatic fix
  rounds, so check that `fix.max_auto_rounds` still bounds what you want. When it is the
  item's `### NexKit state` comment, the next run of the item stores its first state again, as a
  new work item, and nothing from the old comment is kept. Until then, NexKit takes none of the item's comments,
  reviews or labels.
- Carry the item on yourself with `/nexkit` commands. They ignore the changed comment.

`/nexkit trust` does not clear it: it vouches for an issue's text, not for NexKit's records.

### An issue in a later wave does not start

`nexkit status` names the open issues of lower waves in its milestone that it waits for
(see [Labels](autopilot.md#order-issues-and-steer-them-with-labels)). Each carries on by itself or
waits for a person, listed under *Needs a person*; once they are closed it starts. Without a
milestone it never starts: give it one, or take the label off.

### An issue or pull request shows as `held`

A label with `"hold": true` is on the issue, so autopilot starts nothing for it, and its
pull request gets no automatic round or merge. Remove the label when the issue may go on:
the next sweep starts what the hold kept back.

### An issue is blocked by an issue outside the scope

Autopilot does not work on the blocker, so the issue waits. With the `"milestone"` scope,
bring the blocker into the scope by giving it the scope's milestone. With `null`, only a
blocker in another repository is outside the scope: finish it there. Or remove the
*blocked by* relationship when the issue does not really need it.

### A parent's parts all closed and none was completed

NexKit leaves the parent open, since nothing it asked for was delivered (see [Parent
issues](merges-and-waits.md#parent-issues)). Decide whether the parent is done: close it, or
open new parts for what is left.

### A parent has fewer sub-issues than its plan lists parts

Autopilot split the parent, but its latest plan lists more parts than it has sub-issues:
a split that stopped partway, such as when GitHub refused to create a part, a split that an
older release filed cut to the most parts a plan may suggest, or a part a person unlinked. NexKit leaves the
parent open, with a comment of both counts, so it never closes with work left out. Compare
the plan's *Suggested split* with the sub-issues. Open each part that is missing as a
sub-issue of the parent, with the [`request` skill](../skills/request/SKILL.md), or close
the parent once its work is done.

### A CI issue says no job failed

The run failed with no failed job: GitHub never created some of its jobs, which the record
names, or the run failed before any job did. NexKit ran its jobs again once and it
failed the same way, or another run did the same within the day. Check
[githubstatus.com](https://www.githubstatus.com) for an outage of GitHub Actions at the
run's time, and the run's page for GitHub's reason, such as a workflow file error, before
you look for a cause in the repository. When it was an outage, close the issue as not
planned. When the workflow file is the cause, a person fixes it, since `.github/` is
protected.

### A CI issue holds records of several failures

An issue for a run whose failures would open more issues than autopilot opens for one run, or one from an older
release that holds every failure of a workflow, can hold records of several failures
while its plan and pull request cover only some (see [Flaky
runs](ci-on-the-default-branch.md#flaky-runs)). Before it closes, account for every record as one of:

- fixed by a named commit, whose change matches the failure's message or log line;
- tracked by an issue of its own. When no issue covers it, open one in the CI issue's
  milestone, if it has one, from the record's run, job, attempt and failure annotation
  (`gh api repos/{owner}/{repo}/check-runs/<job id>/annotations` names the failing test,
  its file and line). Guess no cause: ask for the cause, with evidence, first. Link the
  run and the job in the issue, so NexKit hands their evidence to its rounds;
- an outside failure, such as a lost runner or an unreachable package source, named as
  such.

When a record matches none of these and its evidence is gone, say so in the new issue
instead of guessing. Do this through new issues, not comments on the CI issue while a
NexKit run for it is queued or running.
