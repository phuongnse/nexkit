# When an agent hits a usage limit

This page is for a person running NexKit on a repository whose agent stopped at a usage limit. After reading it, you know which agent takes the stage, when the run resumes and what its comment shows.

## Usage limits

When an agent hits its usage limit, NexKit moves the stage to a fallback agent, or pauses the run. After the reset, the same command runs again.

### Fallback agents

When an agent stops because its account hit a usage limit that resets, in any stage (triage, plan, implement, fix or review), the stage starts again from the beginning on the agent's next [fallback agent](configuration.md#fallback-agents). Implement and fix start from the checkout the first agent found. A fallback without its secret is skipped, and so is one with less than a minute of the stage's time left. The run summary says which.

Without one left, the run is paused, not failed, until the earliest reset of the agents that stopped. The next run starts on the stage's own agent again, so a fallback runs only while the agent is at its limit.

Each runtime says whether it reports usage limits, from its CLI's own message. `claude-code` does. Claude subscriptions have session and weekly limits. A fallback uses the same runtime as its agent, so a runtime that does not report limits cannot have them.

### Resuming after the reset

After the reset, NexKit starts the same command again, once, with the same note. When the reset is at most `usage_limit.wait_minutes` away, the paused run starts a `resume` run that waits for it, in the `nexkit-resume` group. That run writes nothing on the issue. It sends each due command a `step` in its own group.

Its job may run for the longer of `usage_limit.wait_minutes` and the longest `retry.wait_minutes`, plus 15 minutes. So `wait_minutes` is at most 330: a GitHub-hosted job ends after six hours. It runs no agent and no repository code. It looks every ten minutes for due commands, also those that wait after a transient error, and for runs that pause meanwhile. Resets further away wait for the hourly `schedule`. The settings are in [Usage limits](merges-and-waits.md#usage-limits).

When NexKit cannot read the reset time, it tries again after `usage_limit.retry_minutes`, and says so. If that run stops at the limit again, it waits for a person. A limit that never resets cannot restart a run again and again.

A run that GitHub's rate limit stopped resumes the same way, after its reset. The run also waits for a reset of the App's API calls that a sweep gave it, then starts a sweep ([Calls left](autopilot.md#calls-left-of-githubs-api)). A run that starts after that reset does neither.

A review that stopped after its round published a commit resumes as `/nexkit review`, since the commit is already there. That run runs the checks again, and the engine decides the round on them, not on the checks of the paused round: a change whose checks now pass and whose review approves goes on without a fix round. A resumed round shows `(resumed)` and does not count toward `fix.max_auto_rounds`. If it hits the limit again, it pauses again.

### What the comment shows

The run's comment shows ⏸️, the CLI's message with the reset time, and when NexKit runs the command again. `nexkit/checks` and `nexkit/review` stay `pending`, and nothing is published from the stage that stopped. NexKit recognises the limit only from the CLI's own message, never from what the model wrote, so an issue about rate limits cannot pause a run.

Once the command runs again, the comment shows ⏭️ `continued` instead of ⏸️. It says how: resumed in a new run (linked), or replaced by a later command. A new command on the same issue or pull request replaces the paused one, which is then not resumed. When `/nexkit go` paused at its pull request's review, the issue's comment shows ⏭️ once a round starts on the pull request.

The paused run's comment holds the command, its note and the resume time in its hidden marker. That is all the state there is. The waiting run and the schedule look at run comments edited in the last eight days.
