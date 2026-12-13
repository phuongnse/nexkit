# Plans and rounds that need no change

This page is for people who want to know when NexKit closes an issue without a change. After it, you know what a plan or an implement round writes when no change is needed, and what NexKit does with that finding.

## When no change is needed

A plan or an implement round may find that the issue needs no change, and it says so in `no_change`. For example, a commit on the base branch already fixed the failure. Or a CI failure came from outside the repository, such as a download host that refused requests, and a newer run of the workflow passed on the default branch. The evidence names that cause and the run that passed since. A `no_change` with no text, once quotes and whitespace are removed, such as `""`, is no finding. The plan or round then goes on as with an empty string.

A plan that finds no change is needed writes the finding in `no_change`. With autopilot, the issue closes with it.

An implement agent that finds no change is needed writes the finding and its evidence in `no_change`, and changes nothing. The run's comment adds a link to each run that passed since. If the issue, the plan or the discussion says to stop without a change in that case, the agent returns `done`. NexKit then opens no pull request, closes the issue as completed, and the run's comment shows the finding (outcome `no_change`).

Otherwise the agent returns `blocked` with a question whose recommended option is to close the issue. The question names that option in `closes`, and [autopilot](work-without-a-command.md#autopilot) answers it by closing the issue.

A round blocked for any other reason leaves `no_change` empty. A round that changed files and returned `done` is a change, whatever `no_change` holds. NexKit publishes it as usual, adds the text to the pull request's *Notes for the reviewer*, shows it in the round's comment as a note from the implement agent, and keeps the issue open. Only a round that changed no file closes the issue with its finding.
