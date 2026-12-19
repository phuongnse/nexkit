# When an agent hits a usage limit

This page is for a person running NexKit on a repository whose agent stopped at a usage limit. After reading it, you know which agent takes the stage, when the run resumes and what its comment shows.

## Usage limits

When an agent hits its usage limit, NexKit moves the stage to a fallback agent, or pauses the run. After the reset, the same command runs again.

### Fallback agents

When an agent stops because its account hit a usage limit that resets, in any stage (triage, plan, implement, fix or review), the stage starts again from the beginning on the agent's next [fallback agent](configuration.md#fallback-agents). Implement and fix start from the checkout the first agent found. A fallback without its secret is skipped, and so is one with less than a minute of the stage's time left. The run summary says which.

Without one left, the run is paused, not failed, until the earliest reset of the agents that stopped. The next run starts on the stage's own agent again, so a fallback runs only while the agent is at its limit.

Each runtime says whether it reports usage limits, from its CLI's own message. `claude-code` does. Claude subscriptions have session and weekly limits. A fallback uses the same runtime as its agent, so a runtime that does not report limits cannot have them.

### Resuming after the reset

After the reset, NexKit starts the same command again, once, with the same note. The paused run starts a `resume` run that waits for it, in the `nexkit-resume` group, however far away the reset is. That run writes nothing on the issue. It sends each due command a `step` in its own group.

Its job may run for the longer of `usage_limit.wait_minutes` and the longest `retry.wait_minutes`, plus 15 minutes. So `wait_minutes` is at most 330: a GitHub-hosted job ends after six hours. It runs no agent and no repository code. It looks every ten minutes for due commands, also those that wait after a transient error, and for runs that pause meanwhile. 

A reset further away than one run waits, such as a weekly limit, is waited for too. Each `resume` run waits until the first command comes due or until its own end. Then it sends the steps for what is due. When a paused command is still to come, it starts the next `resume` run. The chain ends when no paused command is left.

Each `resume` run holds a runner the whole time, which is billed on private repositories, so a weekly limit can cost days of runner time. With `usage_limit.wait_minutes` at 0, a usage limit waits for the hourly `schedule` instead. The job that sent a `resume` run sends it once more when GitHub never started it. The `schedule` starts one that GitHub never started twice. The settings are in [Usage limits](merges-and-waits.md#usage-limits).

A `resume` run that GitHub's rate limit or a server error stops does not end with a traceback. It waits in its job and tries once more. For a rate limit with a reset at most 45 minutes away, it waits for that reset. For a server error, or a rate limit with no known reset, it waits 5 minutes.

If the second try fails too, or the reset is farther away, the job ends with a line in its log, and a sweep or the schedule carries on. Sending a step twice does no harm, since a command starts only once. Any other refusal, such as a missing permission, still fails the job.

A sweep also starts a `resume` run when a paused command is more than 15 minutes past its resume time and still paused, so the hourly `schedule` is not the only safety net. A live `resume` run resumes a due command within its ten-minute look, so after 15 minutes no such run carries it. The sweep starts one run for all such commands, and it resumes them at once.

The sweep's log and `nexkit status` say that the command was due at that time, and `nexkit status` shows a stored wait whose time has passed as "due since". This holds for issues in [autopilot's scope](autopilot.md), and not with `usage_limit.wait_minutes` at 0 and no `retry.wait_minutes`. A paused command that is still to come is left to its `resume` run.

When NexKit cannot read the reset time, it tries again after `usage_limit.retry_minutes`, and says so. If that run stops at the limit again, it waits for a person. A limit that never resets cannot restart a run again and again.

A writer's `/nexkit review`, `plan`, `go` or `fix` comment that GitHub's rate limit stops anywhere in `route`, with `usage_limit.resume` on, writes nothing, whatever the reset, and `route` ends without an error. The `maintain` job of the same run sleeps until a reset at most 45 minutes away, with no GitHub call, checks that the author can write (someone who cannot gets `route`'s usual reply) and routes the comment again. A farther or unknown reset is not slept for.

The engine then stores a `githubLimit` wait that ends at the reset, or `usage_limit.retry_minutes` after the stop when GitHub gave no reset, and counts no budget. The job posts a paused run comment with the table's line below, marked `limited: route`. For an unknown reset, the line says that NexKit could not read when the limit resets.

After a sleep, the job sends a `step` that resumes the command as the writer's `(resumed)` command. Otherwise it starts the run that waits for paused commands, unless `usage_limit.wait_minutes` is 0, and that run or the hourly schedule resumes the command once the wait ends.

The command starts once. If the limit stops that start too, the writer gets the reply to comment the command again, and no sweep starts it a third time. With `usage_limit.resume` off, a *Request changes* review and NexKit's own dispatches, the writer gets that reply at the first stop.

A run whose `report` GitHub's rate limit stopped, and that did not wait for the reset in the job ([Failure handling](failure-handling.md#failure-handling)), pauses and resumes the same way as a usage limit, after its reset: the engine stores a `githubLimit` wait for it, which the table below shows and resumes like a usage limit's. The run also waits for a reset of the App's API calls that a sweep gave it, then starts a sweep ([Calls left](autopilot.md#calls-left-of-githubs-api)). A run that starts after that reset does neither.

A review that stopped after its round published a commit resumes as `/nexkit review`, since the commit is already there. That run runs the checks again, and the engine decides the round on them, not on the checks of the paused round: a change whose checks now pass and whose review approves goes on without a fix round. A resumed round shows `(resumed)` and does not count toward `fix.max_auto_rounds`. If it hits the limit again, it pauses again.

### What the comment shows

The run's comment shows ⏸️, the CLI's message with the reset time, and when NexKit runs the command again. `nexkit/checks` and `nexkit/review` stay `pending`, and nothing is published from the stage that stopped. NexKit recognises the limit only from the CLI's own message, never from what the model wrote, so an issue about rate limits cannot pause a run.

Every text of a limit's pause comes from one table, keyed by the `for` of the wait, in `nexkit/pauses.py`: the ⏸️ line, the pending status, the "Resumed" note and the **Why** of the round that runs again. It has a row for the usage limit and one for GitHub's API rate limit. The resumed round shows `(resumed)`, and its **Why** names the limit that stopped it, as "NexKit started it again after the usage limit reset" or "NexKit started it again after GitHub's API rate limit reset". A new limit is one new `for` value and one row.

While `report` waits in its job for GitHub's rate limit, because the reset is known and at most 65 minutes away, the round comment shows the same ⏸️ line from the table. `report` makes one try to write it, before the job goes on to its wait, and the run's marker stays `running`, so a sweep still finds the run if the wait fails.

When GitHub refuses the write, as it may when the limit leaves NexKit no call, the comment shows ⏳ until `report` runs again. That `report` rewrites the round comment, and the line goes away. A reset that is unknown or farther away gets no line from the job: a sweep pauses that run, as above.

Once the command runs again, the comment shows ⏭️ `continued` instead of ⏸️. It says how: resumed in a new run (linked), or replaced by a later command. A new command on the same issue or pull request replaces the paused one, which is then not resumed. When `/nexkit go` paused at its pull request's review, the issue's comment shows ⏭️ once a round starts on the pull request.

The paused run's comment holds the command, its note and the resume time in its hidden marker. That is all the state there is. The waiting run and the schedule look at run comments edited in the last eight days.
