# Plan, implement, fix and review

This page is for people who use NexKit on a repository. After it, you know what each stage of a run may read and change, what it publishes, and how to change a plan.

| Stage | Agent may | Publishes | Read |
|---|---|---|---|
| Plan | Read the checkout and never change it | A plan comment on the issue | [Plan](#plan) |
| Implement and fix | Change files on a disposable runner | A branch and a pull request, or commits on the pull request | [Implement and fix](#implement-and-fix) |
| Review | Read the checkout and never change it | The pull request review and the `nexkit/review` status | [Review](#review) |
| A person's pull request | Read the checkout and never change it | The review and both statuses, never a push or a merge | [A person's pull request](#a-persons-pull-request) |

What each stage can see and change is set out in [Agents](agents-and-profiles.md#what-each-stage-can-see-and-change). What a run's jobs are, and what you see during one, is in [How it works](how-it-works.md). What NexKit does after a merge, and when a person closes an issue or a pull request, is in [Merged and closed work](merged-and-closed-work.md).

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

- Before `/nexkit go`, or after a `/nexkit go` that stopped, comment the change on the issue, so the next plan holds it. With autopilot, a collaborator's comment after the latest plan, or after the stopped `/nexkit go`, makes NexKit plan again. Without autopilot, comment `/nexkit plan`. This also changes an answer that autopilot gave.
- With autopilot, a writer's edit of the issue's title or text, or of their own comment on it, after the latest plan works like a comment, so NexKit plans again before `/nexkit go`. An edited comment counts as a new one, even if posted before the plan. The run comment names the editor and links the edit, and *Since the last plan* shows it as a line diff. An edit starts nothing when it changes only whitespace, Markdown formatting or checkboxes, or comes from a bot, someone without write access or, for a comment, someone but its author.
- With autopilot, a writer's edit of the plan comment beyond its checkboxes, before `/nexkit go`, works like a comment too: NexKit plans again, and *Since the last plan* shows a line diff from the text NexKit wrote, taken from GitHub's edit history. Its markers are never read, and the new plan comment takes its place.
  [Some edits still wait for a person](needs-a-person.md#a-comment-of-nexkit-was-changed-by-someone-else).
- A change that comes while a plan or implement round runs waits for the round to end. The round's run comment says so in a **Change:** line, naming who changed it and linking the change. With autopilot, one more plan follows the round, however many changes came, unless the round opened a pull request, where a fix round carries the change on, as the bullet on `/nexkit go` says. Changes made while a hold label is on start nothing, and one plan follows when the label is removed.
- A writer's change of requirements while a fix or review round of the pull request runs waits for the round to end too. The round's comment on the pull request says so in a **Change:** line, naming who changed what and linking it. With autopilot, one fix round carries the change on after this round and revises the plan's criteria. Without autopilot, `/nexkit fix <change>` on the pull request carries it on. A comment from someone who cannot write, a command and the App's edits give no line.
- Without autopilot, nothing plans again by itself after a change. NexKit's next reply on the issue, to a person who can write, while the issue is open, no run is pending and no pull request is open, says that the issue changed since its plan and that `/nexkit plan` plans it again. The run comment of a `/nexkit go` on such an issue says it too, and that the round implements the plan as it was.
- Without autopilot, while the pull request is open, a writer's change of requirements starts nothing. NexKit's next reply on the issue or the pull request, to a person who can write, while no run is pending, names the change and says that `/nexkit fix <change>` on the pull request carries it on and revises the plan's criteria. A fix round that carried the change on ends the line. A reply to a `/nexkit fix` on the pull request never has it.
- NexKit adds 👀 to each comment it takes as a change, also one that waits for a running round. Deleting a comment does not undo its change: comment the new rule instead.
- Once `/nexkit go` has started, post the change on the pull request as `/nexkit fix <change>`. The fix round decides which acceptance criteria the change adds, changes or drops, and NexKit rewrites the plan's *Acceptance criteria* to match, as [Implement and fix](#implement-and-fix) says.
- With autopilot, while the pull request is open, a writer's edit of the issue or of their own comment, or a plain comment on the issue or the pull request, starts one such fix round by itself, with what changed as its note. Its run comment names who changed what, and the line under the revised criteria names the writer. It counts no automatic round. Changes that come while a round runs get one round after it. A comment that asks for no change, such as a question, still starts a round.
- So does a writer's edit of the plan comment beyond its checkboxes, made after the pull request opened. The round's note is a line diff from the text NexKit wrote, taken from GitHub's edit history. The round sees the plan and criteria as NexKit wrote them, so it decides which criteria the edit adds, changes or drops. The run comment says that the writer edited the plan and links the plan comment.
- After that round publishes, NexKit posts a new plan comment from the text it wrote, with the round's revised criteria and a line that names the writer. The edited comment is set aside, and the review checks the new comment's criteria. Nothing is posted for an edit made after the round was dispatched, which the round never read: one more round carries it on. [Some edits still wait for a person](needs-a-person.md#a-comment-of-nexkit-was-changed-by-someone-else).
- After the pull request merged or the issue closed, nothing carries a change on. Open a new issue for it. With autopilot, a writer's comment or edit then gets one reply that says so: see [A change after the merge or the close](merged-and-closed-work.md#a-change-after-the-merge-or-the-close).
- State only the changes. A re-plan keeps what no newer comment changes, so accepted choices need no comment. Write one short line per change, with the exact values, names and rules, and link what the issue or the docs already say. For example: `Change: limit 2,000 characters; trim before saving; no new endpoint.`
- To change the profile, comment `/nexkit plan Use the <profile> profile` (see [Profiles](agents-and-profiles.md#profiles)).
- After the re-plan, check that *Since the last plan* lists every change that was asked for, and that nothing else changed without a reason.
- Use `/nexkit plan from scratch` only when the plan has gone wrong, and see [Plan](#plan) for what it drops. First comment every choice to keep.

## Implement and fix

The implement round writes the change for an approved plan, with full access to a disposable runner. A fix round changes an open pull request for the feedback it has.

The implement prompt holds the plan, the issue and the discussion from collaborators. The fix prompt shows no discussion. It shows the feedback instead: the failing check output, the required checks that failed so that GitHub refused the merge, blocking review findings (a fix that a person starts with `/nexkit fix` shows the open suggestions too), and collaborators' review comments on the current commit. It also shows the earlier fix rounds, the note, the plan and the issue.

Each prompt asks the agent to run the checks before it finishes. For a [slow check](checks.md#slow-checks), it asks only for the tests that cover the change or that failed, since NexKit runs every check after the round.

The agent must return `done` or `blocked`. A `blocked` result needs a non-empty `blocker`, unless it asks a question or, in a fix round, lists an open conflict. A result with neither does not fit, and NexKit treats it so: see [a result that does not fit](agents-and-profiles.md#a-result-that-does-not-fit). The run's comment shows the `blocker`, so a person reads why the agent stopped. A blocked or failed session publishes nothing.

If the change must modify a protected path, the agent leaves that path unchanged and stops as `blocked`, with the paths in `protected`. Autopilot answers none of those questions, and a person decides. [The plan's change is in protected paths](needs-a-person-plans.md#the-plans-change-is-in-protected-paths) says what the person does.

When the failing checks of the last round kept [result files](checks.md#result-files-of-failing-checks), `route` puts the id of the run that recorded them in the decision. The fix round's `agent` job downloads that run's `nexkit-checks` artifact to a folder under `$RUNNER_TEMP`, outside the working tree. The prompt names that folder, and for each failing check its folder and the files and folders it kept. It asks the agent to read them before it runs anything.

A download that fails, for example because the artifact expired, never fails the round. The prompt then has no such section, and the *Collect issue context* log says why.

Every fix round's prompt also lists the pull request's earlier fix rounds, from the state comment. For each round, it gives whether it was automatic or a person asked for it, its note, the fix agent's summary and cause, and the checks that still failed after it, each with its failure signature (see [Diagnosis rounds](failure-handling.md#diagnosis-rounds)). The agent is told not to repeat a change that did not help.

Besides `summary`, a fix result has `cause`: the cause of the failures the round addressed, with the evidence that shows it, such as trace, log or output lines, or an empty string. It also has `cause_outside`: whether that cause lies outside the code. Only an automatic round after failing checks uses `cause_outside` (see [Failing checks the base branch fixed](base-branch.md#failing-checks-the-base-branch-fixed)). The round's comment and commit message show a cause when there is one, and so does the next review's *Previous round* section.

A fix round that a person's note started, such as `/nexkit fix Allow names up to 200 characters`, or that autopilot started to carry a writer's change on, also shows the plan's acceptance criteria and asks which of them the note adds, changes or drops. When the note changes any, the fix result lists the whole revised criteria in `acceptance_criteria`, each untouched criterion word for word. When it changes none, as "fix the typo in the error message" does, the list is empty or left out.

Failing checks and review findings are no change of requirements, so a round without a note, such as an automatic one, shows no criteria and revises none.

After the round pushes its commit, NexKit's App rewrites the *Acceptance criteria* of the issue's latest plan comment with the revised list. A line under the list names who asked, links their comment and counts the criteria changed, added and dropped. A criterion that the list keeps word for word keeps its tick, and a new or changed one starts unticked, so the review checks it again.

The plan comment stays NexKit's record, so autopilot and commands go on as before. A list that equals the plan's criteria, or no list, leaves the comment as it is. A rewrite that would pass a comment's size limit, or a GitHub call that fails, only warns, since the commit is already pushed, and the review goes on checking the plan's earlier criteria.

When the base branch moves during a round, [When the base branch moves](base-branch.md) says what happens.

### The pull request NexKit opens

NexKit builds the pull request description from the implement result, in this order: *Summary* (two or three sentences, also the commit message), *What changed* (in behaviour), *How it is tested*, and, only when needed, *Outside the plan* and *Notes for the reviewer*. A fix round's summary becomes its commit message.

The new pull request also gets the issue's labels, except those that `autopilot.labels` gives `"hold": true`, and its milestone. A hold describes the issue, so it stays there. A failure to add them only warns, since the pull request already exists. Later rounds leave labels and milestone to people. Autopilot takes only issues, so its scope's milestone on the pull request changes nothing.

## Review

The review reads the pull request with read-only access, like the plan. It returns `approve` or `request_changes`. It gives a status for each acceptance criterion, with the test that covers it and the evidence. Its findings are marked `blocking` or `suggestion`. It checks the criteria as the plan comment holds them when the round starts, so criteria that a [fix round revised](#implement-and-fix) are the ones it checks. It answers each item of the [`review.checklist`](configuration.md#review-checklist). The prompt tells the reviewer not to block on things the implementer cannot change, such as PR text or CI files.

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

Every review is a fresh session, so the reviewer stays independent of the agent that wrote the code. When the pull request already has a NexKit review, the prompt adds a *Previous round* section. It holds that review's findings, as the [state comment](state.md#state) keeps them, with the earlier findings still open. The state comment says how many were left out of a longer review, and the reviewer reports only on those listed.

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
