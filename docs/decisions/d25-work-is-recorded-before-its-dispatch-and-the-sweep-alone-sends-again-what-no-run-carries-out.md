# D25. Work is recorded before its dispatch, and the sweep alone sends again what no run carries out

Status: **Proposed**

## Context

NexKit runs only on GitHub Actions. A run hands work on with a `workflow_dispatch`: a sweep, a
`step`, a waiting run, a command's start, the next round. GitHub loses some of these as part of
how Actions works, not as rare faults:

- A concurrency group keeps one waiting run, so a third run replaces the waiting one.
- GitHub sometimes ends a dispatch as a completed run that lists no job.
- Scheduled runs come late or not at all, and GitHub disables the schedule of a public repository
  after 60 days with no activity.
- An event can stop reaching the workflow: `pull_request_target` now needs an Actions policy on
  public repositories, and its runs end in `startup_failure` without one.

Since 7.0, 19 issues were about a dispatched run that GitHub never ran, or that ended without its
report. Only 3 were about the schedule itself. Each kind of dispatch got its own way to notice a
loss: the sender's watch of about 3 minutes, the sweep that follows its sender,
`autopilot.lost_after_minutes`, a rule per kind for a second loss, and the hourly schedule as the
last resort. Events and jobs of many kinds start a sweep, each its own way. Each new loss was fixed where it
showed, and the next loss came from a path the fix did not cover.

The owner wants every piece of work to run, never to be lost and never to wait long. A run need not
start at an exact time. NexKit stays on Actions alone, with no service outside it.

## Decision

- **Work is recorded before it is sent.** Each command, round or step that a run hands on is in
  the item's stored state on GitHub, as [D1](d1-state-lives-only-on-github.md) says, before its
  dispatch. A dispatch only asks for an early start, so a lost one loses no work.
- **The sweep is the one mechanism that sends again what no run carries out.** It compares the
  recorded work with the runs that exist and asks the engine what to start, as
  [D20](d20-the-engine-makes-every-decision-about-a-work-item-and-a-host-only-reports-and-carries-out.md)
  says, with one rule for every kind of dispatch, as
  [D21](d21-a-fix-for-one-case-of-a-kind-goes-through-the-kinds-one-mechanism.md) says. No sender
  watches its own dispatch. A sweep never starts an agent's error or `blocked` result again, as
  [D15](d15-agent-errors-and-blocked-results-never-retry-automatically.md) says.
- **Every source of a sweep only requests one,** in the group `nexkit-autopilot`. Requests made
  while a sweep waits become that one sweep, which reads everything. A job that opens an issue with
  the Actions token requests one too, since GitHub delivers no `issues` event for it.
- **One waiting run holds every timed wait:** a usage limit's reset, a wait after a transient error
  or an outage, and a dispatch that GitHub has not answered yet. It is the `resume` chain that usage
  limits use, extended to these waits.
- **No event is needed for correctness.** An event only makes work start sooner. A round reads its
  pull request's head itself before its review and before it reports, so a push to that branch
  needs no trigger.
- **The hourly schedule is a heartbeat only.** `doctor` and `nexkit status` say when it has not run
  for hours, or when GitHub disabled the workflow.
- **A walk checks it.** It loses each kind of dispatch in each way: replaced in its group, ended
  with no job, never answered, or ended without its report. It finds that the work starts again
  with no person, or waits for a person who is told why.

## Consequences

- A loss of any kind is handled in one place, and a new kind of dispatch is one entry that the walk
  covers.
- A loss is noticed at the next sweep: at the end of any NexKit run, when the waiting run's next
  wait ends, or on the schedule. That can be later than a sender's own watch noticed it.
- The waiting run holds a runner while it waits, which is billed on private repositories. With
  `usage_limit.wait_minutes` at 0 there is no waiting run, and timed waits end on the schedule.
- The open issues about lost dispatches are rewritten as the issues that build this decision. The
  push trigger leaves the workflow template, and NexKit's own workflow takes the template's change.

## Alternatives

- **A service outside GitHub that starts runs on time.** It would start runs more reliably, but it
  is one more thing to host, secure and pay for. The owner chose Actions alone.
- **A more frequent schedule.** It costs runner time on every run, and GitHub drops scheduled runs
  under load whatever their frequency.
- **A fix for each way a dispatch is lost.** That is how NexKit got here: each fix left the next
  path open.
- **Enabling `pull_request_target` by an Actions policy.** It would widen what a trigger that runs
  with the base repository's secrets accepts, on every repository that uses NexKit.
