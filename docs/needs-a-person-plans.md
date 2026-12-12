# When a plan needs a person

This page is for a person whom NexKit mentioned about a plan, or whom `nexkit status` lists under *Needs a person* for one. After it, you know what each stop of a plan means and what to do.

For the other stops, see [When a person is needed](needs-a-person.md#when-nexkit-waits-for-a-person).

## When a plan waits for a person

### A plan is too large again

Autopilot already planned once more after a plan that was too large. That plan suggested no parts, or parts titled like the issue, or more parts than a plan may suggest (see [Parts of a split](autopilot.md#parts-of-a-split)), and the second plan did the same. Or the issue is at the deepest level of parts that autopilot allows, where NexKit splits no further.

Read the plan's *What changes* and implementation notes, which usually show the steps. Split the issue by hand into parts that each fit one session, with the [`request` skill](../skills/request/SKILL.md), or make it smaller and comment the change, which with autopilot plans it again, or comment `/nexkit plan <the change>`.

File each part as a sub-issue of the issue, then comment `/nexkit split` on the issue, with the parts' numbers or alone to take every sub-issue it has. NexKit then records the split and closes the issue once its parts are closed, as [Closing parent issues](work-without-a-command.md#closing-parent-issues) says.

A part reads every issue above it, as NexKit's parts do, only when someone with write access files it, so link rather than copy the rules. At the deepest level, the scope was set levels above, so split it by hand or implement it yourself.

### A diagnosis round stopped as `blocked`

It found no cause in the evidence (see [Diagnosis rounds](failure-handling.md#diagnosis-rounds)). Do not pick a cause without evidence. Read what it found, the run log, the result files and the CI evidence that the round downloaded, which its *Collect issue context* log lists. When they show the cause, post `/nexkit fix <the cause, with the evidence>`. Otherwise answer its question, or find the cause first.

### A round failed because of its plan

When the run log or the result files show that the plan asked for the wrong thing, change the plan as [Changing a plan](change-a-plan.md#change-a-plan) says. For a `/nexkit go` that stopped, comment the change on the issue: with autopilot, the next sweep plans again with it; without, comment `/nexkit plan <what to change>`. On a pull request, post `/nexkit fix <what to change>`.

### The plan's change is in protected paths

NexKit rejects a change to a protected path (see [The change modifies protected paths](troubleshooting.md#the-change-modifies-protected-paths)). A plan whose change needs one says so under *Needs a hand-made change*, and autopilot starts no `/nexkit go` for it. A `/nexkit go` or fix round that finds the need stops as `blocked`, with the paths, and autopilot answers none of its questions.

A person makes the change by hand, exactly as the plan says, in a pull request that closes the issue. That person runs the repository's checks before merging it, since NexKit's checks do not run on a pull request it did not open. When the rest of the work can merge first, a plan puts the protected change in its own part, so only that part waits for you. When a plan kept them together, make the protected part first, then comment `/nexkit plan`, so the plan covers only the rest.

### The plan comment says triage failed

The plan ran on the previous plan's profile, or on `default_profile` (see [Profiles](agents-and-profiles.md#profiles)). When that profile is wrong for the issue, comment `/nexkit plan Use the <profile> profile`.

### The plan names a profile that no longer exists

The round stopped before any job ran. Comment `/nexkit plan`, so that triage chooses a profile that exists, then post the command that stopped again. Read the new plan before you post `/nexkit go`, since it may differ.
