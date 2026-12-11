# Plan, implement, fix and review

This page is for people who use NexKit on a repository. After it, you know what each stage of a run may read and change, what it publishes, and how to change a plan.

| Stage | Agent may | Publishes | Read |
|---|---|---|---|
| Plan | Read the checkout and never change it | A plan comment on the issue | [Plan](#plan) |
| Implement and fix | Change files on a disposable runner | A branch and a pull request, or commits on the pull request | [Implement and fix](#implement-and-fix) |
| Review | Read the checkout and never change it | The pull request review and the `nexkit/review` status | [Review](#review) |
| A person's pull request | Read the checkout and never change it | The review and both statuses, never a push or a merge | [A person's pull request](#a-persons-pull-request) |

What each stage can see and change is set out in [Agents](agents-and-profiles.md#what-each-stage-can-see-and-change). What a run's jobs are, and what you see during one, is in [How it works](how-it-works.md).

## What every agent writes

Every agent gets the same writing guide, because people read what agents write. It asks for plain English, short sentences and one idea per bullet. It asks them to write for a person who knows the project but not this change. It asks for what changes in behaviour, and why, before any class, file or method name.

Agents return fields, and NexKit adds the headings, so every plan, review and pull request description has the same layout.

## Plan

The plan stage reads the issue, its discussion and the texts it links. It posts a plan as a comment marked `<!-- nexkit:plan -->`. The latest plan is the one that `/nexkit go` implements. The part a person approves comes first, and the detail for the implementing agent is collapsed:

```markdown
## Plan
One or two sentences: what changes and why.

**Profile: hard**: plan `claude` (`opus`) · …  only with profiles: each stage's agent and model, why, and how to change it

### Since the last plan   only on a re-plan: revised or started over, and what changed
### No change needed      only when the evidence shows the issue needs none; the finding, and the run that passed since
### Needs a hand-made change  only when the change needs protected paths, which a person changes
### What changes          up to six bullets about behaviour
### Decisions to check    choices the issue did not settle, each with a short reason
### Risks and limits      what could go wrong or is left out
### Acceptance criteria   one check each, at most about 30 words
### Checklist             how the plan meets each [review checklist](configuration.md#review-checklist) item
### Questions             only when answers would change the work; options, one marked (recommended)
### Suggested split       only when the work is too large for one session: at most `autopilot.max_parts` parts, ten by default, each saying which earlier parts it needs

<details><summary>Implementation notes</summary>
Files, signatures, commands: the detail the implementing agent needs.
</details>
```

Empty sections are left out. The implementing agent and the reviewer receive the whole comment, including the implementation notes, but not the profile lines.

A comment holds at most 65,536 characters on GitHub. A longer plan continues in more comments, and no text is cut. The first comment holds the plan's start, a line that says how many comments follow, and the record, which counts them. Each further comment says "Plan, part k of n", links the first comment, and holds the next part of the text.

NexKit reads such a plan as one text, with every part joined: the agents, the reviewer, a re-plan and a plan that another issue links get the whole plan. A plan in one comment looks as it always did.

A `<details>` block or a code block that a break falls in is closed at the end of one comment and opened again at the start of the next, so that each comment shows correctly. The comments show hidden lines that name what NexKit added there, and NexKit takes it out when it joins them.

The continuation comments are NexKit's own: if one is missing, or someone other than NexKit's App changed one, NexKit skips the plan, as it skips a plan whose first comment someone changed ([Comments and markers](security.md#comments-and-markers)). A plan whose record alone leaves no room for its start in the first comment is not posted: its run fails and a person decides. Plans that earlier releases posted keep the `[…]` they were cut with.

A plan for an issue that names CI runs gets the same [evidence of those runs](checks.md#evidence-from-ci-runs) as the implement round. So it starts from the cause the logs show.

The plan prompt lists the protected paths. A plan whose change must modify them lists them in `protected`, and only paths that really are protected count. The comment then says that a person makes that change by hand, and autopilot starts no `/nexkit go` ([the plan's change is in protected paths](needs-a-person-plans.md#the-plans-change-is-in-protected-paths)).

When the other files can merge first without breaking anything, the plan marks the work too large instead. It splits off one part that holds only the protected change and what goes with it, such as its test. The other parts go on by themselves, and only that part waits for a person ([parts of a split](autopilot.md#parts-of-a-split)). When the change cannot be kept apart, the plan stays one issue and lists the paths. That is the case when the rest is useless without it, or when the issue already holds only the protected change.

Each acceptance criterion is something the review can verify from what it sees: a test in the change, or a project check's result on the candidate commit. Steps that only the implementing agent can run, such as running a test several times, putting the cause back or a manual probe, go to the implementation notes.

After each review of a NexKit pull request, NexKit ticks the box of each criterion the review marked `met` and clears every other box, so the plan comment shows what the review verified. The boxes and the review's criteria match by position. When their counts differ, no box changes. The edit changes only the boxes, so the comment stays NexKit's record, and it starts no plan, round or merge.

A writer can tick a criterion the review marked `unverifiable`, to confirm it. NexKit reads who ticked each box, and when, from the plan comment's edit history on GitHub. The tick stays on the current head when it was made after that head's latest round started, which is when its round comment was posted. NexKit clears every other tick at its next edit:

- a tick by someone without write access;
- a tick made before the head's latest round started;
- a tick on an older plan comment, since only the issue's latest plan counts;
- a tick of a criterion whose text changed after the tick;
- a tick on a criterion the review marked `met`, `unmet` or anything else.

A writer who clears a tick withdraws the confirmation. With `merge.auto` on, the tick that leaves every criterion the review could not verify confirmed on the current head merges a `ready` pull request that has no checklist item for a person to decide, as an approval does. A writer approves the pull request instead when the round has such items, when the head moved or when a criterion is still unconfirmed. The tick works only in a repository whose [workflow file](workflow-file.md#workflow-file) passes edits of NexKit's plan comments through.

For a failure that happens only at times, the plan prefers a test that reproduces the cause on every run, such as one that forces the delay or the race. Repeated passes do not show that the cause is gone. A behaviour that no test or check can show is named under the risks, so a person knows to confirm it.

A re-plan revises the latest plan. The agent gets that plan and the discussion since it. It keeps what nothing asks to change and applies what the discussion and the note ask for. Where the issue now differs from the plan, the issue wins. A note that asks for a plan from scratch, such as `/nexkit plan from scratch`, makes the agent plan again without the latest plan's choices. *Since the last plan* says which happened, and lists each decision, acceptance criterion or scope item that was added, changed or removed.

## When no change is needed

A plan or an implement round may find that the issue needs no change, and it says so in `no_change`. For example, a commit on the base branch already fixed the failure. Or a CI failure came from outside the repository, such as a download host that refused requests, and a newer run of the workflow passed on the default branch. The evidence names that cause and the run that passed since. A `no_change` with no text, once quotes and whitespace are removed, such as `""`, is no finding. The plan or round then goes on as with an empty string.

A plan that finds no change is needed writes the finding in `no_change`. With autopilot, the issue closes with it.

An implement agent that finds no change is needed writes the finding and its evidence in `no_change`, and changes nothing. The run's comment adds a link to each run that passed since. If the issue, the plan or the discussion says to stop without a change in that case, the agent returns `done`. NexKit then opens no pull request, closes the issue as completed, and the run's comment shows the finding (outcome `no_change`).

Otherwise the agent returns `blocked` with a question whose recommended option is to close the issue. The question names that option in `closes`, and [autopilot](work-without-a-command.md#autopilot) answers it by closing the issue.

A round blocked for any other reason leaves `no_change` empty. A round that changed files and returned `done` is a change, whatever `no_change` holds. NexKit publishes it as usual, adds the text to the pull request's *Notes for the reviewer*, shows it in the round's comment as a note from the implement agent, and keeps the issue open. Only a round that changed no file closes the issue with its finding.

## Change a plan

Every change to a plan goes into the plan or the round that implements it. The plan is the contract: it holds the acceptance criteria that the review checks the pull request against, and it is the record a later reader looks at. A change that lives only in a follow-up issue is missing from both.

- Before `/nexkit go`, or after a `/nexkit go` that stopped, comment the change on the issue, so the next plan holds it. With autopilot, a collaborator's comment after the latest plan, or after the stopped `/nexkit go`, makes NexKit plan again. Without autopilot, comment `/nexkit plan`. This is also how to change an answer that autopilot gave.
- With autopilot, a writer's edit of the issue's title or text after the latest plan works like a comment: NexKit plans again before `/nexkit go`. The re-plan's run comment names who edited the issue and links it, and *Since the last plan* shows a text edit as a line diff. An edit that changes only whitespace, Markdown formatting or checkboxes starts nothing. Neither does an edit by someone without write access, or by a bot.
- With autopilot, a writer's edit of their own earlier comment on the issue, after the latest plan, counts as a new comment, also for a comment posted before the plan. NexKit plans again, the run comment says that they edited their comment and links it, and *Since the last plan* shows the edit as a line diff. An edit starts nothing when someone other than the comment's author made it, when its author cannot write now, or when it changes only whitespace, Markdown formatting or checkboxes. Nor does an edit of a bot's comment or of a `/nexkit` command.
- NexKit adds 👀 to each comment it takes as a change to the plan, new or edited, also one that waits for a running round. A comment that changes nothing gets none, such as one from someone outside the repository.
- A change that comes while a plan or implement round runs waits for the round to end. The round's run comment says so in a **Change:** line, naming who changed the issue and linking the change. With autopilot, one more plan follows the round, however many changes came, unless the round opened a pull request, where `/nexkit fix <change>` carries the change on. Changes made while a hold label is on start nothing, and one plan follows when the label is removed.
- Without autopilot, nothing plans again by itself after a change. NexKit's next reply on the issue, to a person who can write, while the issue is open, no run is pending and no pull request is open, says that the issue changed since its plan and that `/nexkit plan` plans it again. The run comment of a `/nexkit go` on such an issue says it too, and that the round implements the plan as it was.
- Deleting a comment does not undo its change, since the plan already holds it. To undo a change, comment the new rule instead.
- Once `/nexkit go` has started, post the change on the pull request as `/nexkit fix <change>`.
- State only the changes. A re-plan keeps what no newer comment changes, so choices accepted as they are need no comment. Write one short line per change, with the exact values, names and rules, and nothing that the issue or the docs already say: link them instead. For example: `Change: limit 2,000 characters; trim before saving; no new endpoint.`
- To change the profile, comment `/nexkit plan Use the <profile> profile` (see [Profiles](agents-and-profiles.md#profiles)).
- After the re-plan, check that *Since the last plan* lists every change that was asked for, and that nothing else changed without a reason.
- Use `/nexkit plan from scratch` only when the plan has gone wrong, and see [Plan](#plan) for what it drops. First comment every choice to keep.

## Implement and fix

The implement round writes the change for an approved plan, with full access to a disposable runner. A fix round changes an open pull request for the feedback it has.

The implement prompt holds the plan, the issue and the discussion from collaborators. The fix prompt shows no discussion. It shows the feedback instead: the failing check output, the required checks that failed so that GitHub refused the merge, blocking review findings, and collaborators' review comments on the current commit. It also shows the earlier fix rounds, the note, the plan and the issue.

Each prompt asks the agent to run the checks before it finishes. For a [slow check](checks.md#slow-checks), it asks only for the tests that cover the change or that failed, since NexKit runs every check after the round.

The agent must return `done` or `blocked`. A `blocked` result needs a non-empty `blocker`, unless it asks a question or, in a fix round, lists an open conflict. A result with neither does not fit, and NexKit treats it so: see [a result that does not fit](agents-and-profiles.md#a-result-that-does-not-fit). The run's comment shows the `blocker`, so a person reads why the agent stopped. A blocked or failed session publishes nothing.

If the change must modify a protected path, the agent leaves that path unchanged and stops as `blocked`, with the paths in `protected`. Autopilot answers none of those questions, and a person decides. [The plan's change is in protected paths](needs-a-person-plans.md#the-plans-change-is-in-protected-paths) says what the person does.

When the failing checks of the last round kept [result files](checks.md#result-files-of-failing-checks), `route` puts the id of the run that recorded them in the decision. The fix round's `agent` job downloads that run's `nexkit-checks` artifact to a folder under `$RUNNER_TEMP`, outside the working tree. The prompt names that folder, and for each failing check its folder and the files and folders it kept. It asks the agent to read them before it runs anything.

A download that fails, for example because the artifact expired, never fails the round. The prompt then has no such section, and the *Collect issue context* log says why.

Every fix round's prompt also lists the pull request's earlier fix rounds, from the state comment. For each round, it gives whether it was automatic or a person asked for it, its note, the fix agent's summary and cause, and the checks that still failed after it, each with its failure signature (see [Diagnosis rounds](failure-handling.md#diagnosis-rounds)). The agent is told not to repeat a change that did not help.

Besides `summary`, a fix result has `cause`: the cause of the failures the round addressed, with the evidence that shows it, such as trace, log or output lines, or an empty string. It also has `cause_outside`: whether that cause lies outside the code. Only an automatic round after failing checks uses `cause_outside` (see [Failing checks the base branch fixed](base-branch.md#failing-checks-the-base-branch-fixed)). The round's comment and commit message show a cause when there is one, and so does the next review's *Previous round* section.

When the base branch moves during a round, [When the base branch moves](base-branch.md) says what happens.

### The pull request NexKit opens

NexKit builds the pull request description from the implement result, in this order: *Summary* (two or three sentences, also the commit message), *What changed* (in behaviour), *How it is tested*, and, only when needed, *Outside the plan* and *Notes for the reviewer*. A fix round's summary becomes its commit message.

The new pull request also gets the issue's labels, except those that `autopilot.labels` gives `"hold": true`, and its milestone. A hold describes the issue, so it stays there. A failure to add them only warns, since the pull request already exists. Later rounds leave labels and milestone to people. Autopilot takes only issues, so its scope's milestone on the pull request changes nothing.

## Review

The review reads the pull request with read-only access, like the plan. It returns `approve` or `request_changes`. It gives a status for each acceptance criterion, with the test that covers it and the evidence. Its findings are marked `blocking` or `suggestion`. It answers each item of the [`review.checklist`](configuration.md#review-checklist). The prompt tells the reviewer not to block on things the implementer cannot change, such as PR text or CI files.

A criterion is `met` or `unmet` when the diff, its tests or the check results show either. It is `unverifiable` when they show neither, such as a step only the implementing agent could run. NexKit decides from the criteria as well as the verdict:

- An `unmet` criterion counts as changes requested, whatever the verdict. `nexkit/review` fails, and the criterion goes to the next fix round as a blocking finding. It starts an automatic fix round while `fix.max_auto_rounds` remain.
- An approved round with an `unverifiable` criterion never merges by itself, even with `merge.auto` on. `nexkit/review` succeeds, so a person can merge by hand. The round's comment lists the criteria to confirm, and `notify` mentions its people.
- After each review, NexKit ticks the plan's boxes of the criteria marked `met` and clears the others, as [the plan](#plan) describes. A writer's tick of an `unverifiable` criterion stays on the current head, and NexKit clears every other tick. Only a writer's tick that completes the confirmations can merge the pull request, as [the plan](#plan) describes. Any other tick starts nothing and decides nothing.
- A [checklist item that a person decides](configuration.md#review-checklist) that is not met is no finding and starts no fix round. When nothing else blocks, the round ends `ready` without a merge. `nexkit/review` fails until a writer approves that commit. The approval accepts the items, turns the status green and, with `merge.auto`, merges the pull request.

The pull request review starts with what a person must act on:

```markdown
### NexKit review: changes requested
One or two sentences: the main reason for the verdict.

**Things to look at**         findings, blocking first, with file and line
**Previous findings**         what happened to each earlier finding (later rounds)
**Acceptance criteria**       ✅ met, ❌ unmet or ❔ unverifiable, and the covering test
**Checklist**                 ✅ met, ❌ not met, ➖ not applicable or ⚖️ not met, a person decides, for each [review checklist](configuration.md#review-checklist) item
**Checks**: ✅ `test`

<details><summary>Evidence</summary>
file:line references and assertions for each criterion, checklist item and previous finding
</details>
```

A finding or a piece of evidence is shown whole. One past the [collapse limit of a quoted text](security.md#agent-output) goes in a collapsed block under its list item, so the list stays short to read.

The reviewer judges the code against the same requests the implementing agent followed. Its prompt has the plan, the issue and the discussion from collaborators on the issue and the pull request. That includes the notes on `/nexkit` commands, such as `/nexkit go Keep the old endpoint`. It also gets the *Outside the plan* section of the pull request description: what the implementing agent did that the plan did not ask for, and why.

A deviation whose reason holds, such as a change a collaborator asked for while approving the plan, is not a finding. A deviation without a reason, or with one that the plan, the issue and the discussion do not support, is.

Every review is a fresh session, so the reviewer stays independent of the agent that wrote the code. When the pull request already has a NexKit review, the prompt adds a *Previous round* section. It holds that review's findings, as the [state comment](state.md#state) keeps them. The state comment says how many were left out of a longer review, and the reviewer reports only on those listed.

The *Previous round* section also holds each fix round since then, with the note that started it and the fix agent's summary, which may reject a finding with a reason. And it holds the diff from the reviewed commit to the current one, next to the full diff.

The reviewer first returns a `resolution` for each earlier finding (`resolved`, `unresolved` or `rejection_accepted`) with evidence. It does not raise an accepted rejection again. It treats changes asked for in a note as in scope, and it adds new blocking findings only for real defects. It also repeats each earlier finding's severity, so the pull request review can list the resolutions with these marks:

| Mark | Meaning |
|---|---|
| 🛑 Blocking, unresolved | A blocking finding that is still open. It blocks the merge. |
| 💡 Suggestion, still open | A suggestion that is still open. It does not block the merge. |
| ✅ resolved | The code now handles the finding. |
| 🤝 rejection accepted | A fix round rejected the finding, and the reviewer agrees. |

🛑 marks only blocking findings, in *Things to look at* and in *Previous findings*.

After a fix round that merged the base branch, the diff since the reviewed commit leaves out the changes the merge brought from the base branch. It starts from git's own merge of the reviewed commit with the merged base commit.

When this run's fix round merged the base branch and the merge had conflicts, the prompt also has a *Merge* section. It holds the conflicted files and what each side changed in them before the merge. The reviewer checks that both sides survived in each file. A dropped side is a blocking finding, unless a person's note asked for it. A merge without conflicts adds no *Merge* section.

## A person's pull request

NexKit reviews a person's pull request, but it never pushes to it or merges it. A change to `protected_paths`, such as a NexKit upgrade, is a person's pull request, and those are the changes that matter most to review. So `/nexkit review`, from someone with write access, also works on a pull request that NexKit did not open, from a branch of this repository.

The run is the review round of a NexKit pull request, shown as `review (person)`. Its `verify` job runs `setup` and the checks on the head, as the configuration on the default branch says, without secrets. Then the `review` job reviews it. Both statuses are set on that head.

- It pushes nothing, starts no fix or conflict round, and never merges, also with `merge.auto` on. A round whose review gave a verdict ends as `person_reviewed`, whatever the checks and the review found, and nobody is mentioned. The review says that a person makes any change. A review that gave none ends as on any pull request: it runs again after a transient error, after the waits of `retry.wait_minutes`, and otherwise `notify` hears of it.
- The reviewer gets no plan. It judges the change against the pull request's title and description. It reviews `.github/`, `.nexkit/` and every other protected path like any other code, since a person wrote them. With no plan there are no acceptance criteria. NexKit drops any the reviewer still gives, so none blocks the review or waits for a person.
- When the change touches `.nexkit/config.json`, `route` also reads that file at the head through the API, and loads it as `nexkit doctor` does, with NexKit's own code. Nothing of the head runs, and the checks still come from the default branch's configuration.

  NexKit reads its configuration only from the default branch, so a file it refuses would stop every command once it merged, the one on the pull request that corrects it included. Such a file fails `nexkit/checks`, whose description and the round's comment name the error, whatever the checks and the review found, so the pull request cannot merge where the rules require that status. A file that loads changes nothing in the round. When GitHub does not answer, the status fails too, and says so.
- The state comment keeps the review, so the next `/nexkit review` sees its findings.
- `/nexkit fix` is refused there. A pull request that changes no file has nothing to review. A pull request from a fork runs nothing, since its checks would run code that nobody with write access pushed. Each reply says why.
- Autopilot and `nexkit status` leave such a pull request out. Each review takes a new comment, so a new commit needs `/nexkit review` again. No sweep looks after a run lost on the way. Its comment says running, and both statuses stay `pending`, also where the rules require them, until a writer comments the command again.

## After the merge

After an automatic merge, NexKit closes the issue that the pull request implements, unless GitHub closed it first through the pull request's `Closes` line. Before it closes the issue, NexKit comments that it merged the pull request, with the merge commit. GitHub's close can land while NexKit closes the issue, and GitHub then refuses NexKit's close. NexKit reads the issue again. A closed issue counts as closed, parents included, with nothing left for a person. Any other failed close is named in the round's comment, which asks a person to close the issue.

When the repository's *Automatically delete head branches* setting (`delete_branch_on_merge`, under **Settings → General → Pull Requests**) is on, NexKit deletes the pull request's head branch, if GitHub has not. It deletes only a `nexkit/issue-<number>` branch of this repository, never the base branch. It keeps a branch that an open pull request targets or another comes from, since deleting it would close that pull request. When the delete fails, the round's comment says why and that the branch stays. The merge and the issue's close stay. With the setting off, every branch stays.

### Branches of closed work

NexKit deletes the branches of work it closes without a merge, and a sweep takes the rest. The same setting and the same guards apply when NexKit closes its own pull request without merging it. These cases are `already_on_base`, a pull request that a split superseded, and one whose issue autopilot closed because the plan after a round found that no change is needed.

NexKit keeps a branch that another open pull request comes from, as it does after a merge. A person who closes a NexKit pull request leaves its branch. So does an issue that closes while its pull request stays open, as `merge_issue_closed` does, for a person to decide.

Each sweep then picks up what is left. It deletes up to three `nexkit/issue-<number>` branches whose issue is closed and whose pull requests are all closed or merged. It keeps a branch that an open pull request targets, and one with no pull request. It also keeps one that moved after its pull request ended, since nothing else holds those commits. GitHub can restore any other from its pull request. A branch it could not delete gets one comment on its issue that says why, and stays until a person acts.

## An issue closed while its round runs

NexKit checks that the issue is open when a command starts, and checks again before it acts on the issue. When a person closed the issue while a plan or `/nexkit go` ran, `publish` pushes no branch, opens no pull request and posts no plan. The run's comment says that the issue closed while the round ran and that nothing was published (outcome `issue_closed`). Nobody is mentioned, and autopilot starts no further round for the issue. When the issue is reopened, it waits for a person, since nothing changed since `/nexkit go` started.

NexKit still holds that round as running, so it starts no command for the issue. The person deletes the `### NexKit state` comment of the issue, which NexKit stores again with the item's next run, then comments `/nexkit plan`.

A pull request whose issue is closed is never merged automatically. The round's comment says so, and the pull request stays open for a person to merge or close (outcome `merge_issue_closed`). `notify` mentions its people.

Every merge first reads the pull request itself. One that a person merged or closed first may have closed its issue through its `Closes` line. It ends the round as `pull_closed`, and nobody is mentioned. A merge that GitHub refused because one landed while NexKit tried also ends as `pull_closed`. A pull request reopened after such a round waits for a person. Reopening it starts nothing by itself, and an approval merges it only while the item still waits for its merge. The person pushes a new commit to it and comments `/nexkit review`.

A NexKit pull request that a person closes after its round, with no merge, leaves its issue waiting for a person. NexKit still holds the item as ready and starts no command for it. The person reopens the pull request, or deletes the `### NexKit state` comment of the issue and comments `/nexkit plan`, or closes the issue.
