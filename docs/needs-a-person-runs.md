# When a run's result needs a person

Read this page when a run's result stopped an item: a failed publish, a question that waits for an answer, a run that kept hitting transient errors, or a review that gave no answer. Below, find the stop that matches the item and follow its step.

For the other stops, see [When a person is needed](needs-a-person.md#when-nexkit-waits-for-a-person).

## When a run's result waits for a person

### Publishing failed after `/nexkit go`

Read the quoted error and the `publish` job's log. A server error, rate limit or dropped connection is not the cause, since `publish` already retries or waits for a near reset, and NexKit runs the command again after each wait of `retry.wait_minutes` (see [A run kept stopping on a transient error](#a-run-kept-stopping-on-a-transient-error)).

Find the cause, such as a branch rule, a missing App permission or a base branch that was force-pushed (see [the troubleshooting entry](troubleshooting.md#which-is-no-longer-on-main)). Then comment `/nexkit plan` once autopilot's sweep lets the stopped run go. Without autopilot, first delete the issue's `### NexKit state` comment. A `/nexkit go` is refused until then.

### A question without a recommended option, or asked again

Answer every question in one comment, one short line each:

- A plan's questions, or a blocked `/nexkit go`'s: with autopilot, comment the answers on the issue, and the next sweep plans again with them (see [Autopilot waits after a `/nexkit go` that was blocked or failed](troubleshooting.md#autopilot-waits-after-a-nexkit-go-that-was-blocked-or-failed)). Without autopilot, comment `/nexkit plan <answers>`, or for a blocked `/nexkit go` whose answers leave the plan as it is, `/nexkit go <answers>`. An option marked *(needs a new plan)*, such as splitting the issue, always takes `/nexkit plan`.
- A blocked round on a pull request: `/nexkit plan <answers>` on the issue, as `/nexkit fix` is refused then.

To close the issue through an answer, pick the option marked *(NexKit closes the issue as not planned)*, and comment `/nexkit go <that option>` or `/nexkit plan <that option>`. With autopilot, the option alone also works, from someone with write access. Write it as its text, give or take case, quotes and a final full stop, or as its number when NexKit asked one question, such as `/nexkit go 2`.

NexKit then closes the issue as not planned, with a comment that quotes the answer and links the run or plan that asked, and runs no agent. An answer that says more goes to the next round as a note.

While a NexKit pull request for the issue is open, close both yourself. Agents offer closing only as such an option; a round on a pull request never offers it.

When a question comes back, the recommended option did not settle it. Read what is new in it and why, and answer from the plan, the issue and the docs, not with the same option again. To wait for another issue, mark the issue *blocked by* it, with its reason line (see the [`request` skill](../skills/request/SKILL.md)). With autopilot, it is planned again once that issue closes.

With autopilot, a writer can instead comment an option marked *(waits for #N to close)* alone ([how](autopilot-waits.md#an-answer-waits-for-an-issue-it-names)). A question that asks you to download or attach a CI run's files is answered as [Evidence from a CI run is missing](needs-a-person.md#evidence-from-a-ci-run-is-missing) says.

### A run kept stopping on a transient error

NexKit already ran the command again after each wait of [`retry.wait_minutes`](merges-and-waits.md#transient-errors), and the comment lists every error. Read them and the run logs. When the cause has passed, post the same command again. After a `/nexkit go` with no pull request, comment `/nexkit plan` instead, since `/nexkit go` is refused once the run has failed. Otherwise wait, since another run stops the same way. After the last wait, the run ends as `retry_failed`.

When the stops were results that did not fit the schema, the cause is the model: post the command once more, and if it stops the same way, use a stronger model for that stage. When a service that the repository's `setup` downloads from has outages longer than the waits, add longer waits, such as `[15, 30, 60, 120, 240]`.

While the command waits, its comment shows ⏸️ with the time, and `nexkit status` lists it with a `time` wait and that time. Nobody needs to act. A command posted meanwhile replaces the wait.

### A checklist item waits for a person's decision

The review found a [checklist item that a person decides](configuration.md#review-checklist) not met, such as a change that accepts a risk. No fix round starts for it, since a fix cannot meet it without undoing the change. Read the item and the review's evidence in the round's comment.

To accept it, approve the commit the round reviewed. NexKit then turns `nexkit/review` green and, with `merge.auto`, merges the pull request. With it off, merge it yourself. After a new commit, wait for its review and approve again: an approval of a commit that is no longer the head merges nothing. To reject it, comment `/nexkit fix <what to change>`, or close the pull request.

### A review gave no answer for a checklist item

A review must answer every item of [`review.checklist`](configuration.md#review-checklist), so this one gave no verdict and nothing merged. Comment `/nexkit review`. When it happens again, read the item in the run's prompt. An item that says two things at once, or that the diff cannot show, is hard to answer, so reword it.

### The review job errored

NexKit already ran the review again after the waits of `retry.wait_minutes`, after a transient error or a review that left no result. The round's comment says why. Comment `/nexkit review` to try again, unless the comment names an authentication error that NexKit does not treat as transient. Fix the review agent's secret first, since another try stops the same way (see [The AI review did not complete](troubleshooting.md#the-ai-review-did-not-complete)).
