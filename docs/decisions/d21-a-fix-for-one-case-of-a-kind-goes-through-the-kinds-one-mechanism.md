# D21. A fix for one case of a kind goes through the kind's one mechanism

Status: **Proposed**

## Context

Many of NexKit's failures are cases of one kind: a stop that ends by itself, such as a usage limit,
GitHub's rate limit or a transient error; a GitHub failure at one call of a job; a wait for a
person; a budget; a reason the engine refuses a request. Each case of such a kind was paused, shown
and resumed by code and text of its own.

So each new case was fixed where it showed. GitHub's rate limit, for one, broke NexKit at three
places in turn: while a job read the stored state, at one call of a report, and in a writer's
command, which then waited for the writer while a usage limit paused and resumed by itself.

Each got a fix of its own. One fix named the same failure at the next call and left it open, and a
resumed round told people "usage limit" for every limit. Nothing asked a plan or a review to look
for the kind, so the next plan for one more case fixed only that case again.

## Decision

- **A plan names the kind of a bug or change that is one case of a kind,** and the change goes
  through the one mechanism that handles every case of it. When that mechanism decides something
  about a work item, it is in the engine, as
  [D20](d20-the-engine-makes-every-decision-about-a-work-item-and-a-host-only-reports-and-carries-out.md)
  says.
- **When no such mechanism exists yet, the plan says so,** and either adds it or files the issue
  that adds it.
- **A test walks every case of the kind,** and a new case with no entry fails it.
- Plans and reviews check this through `review.checklist`. The rule is in
  [Issues and pull requests](../delivery.md#issues-and-pull-requests).

## Consequences

- A new case of a kind is one entry, such as a value and a table row, not a new path.
- The behaviour of every case changes in one place, and the test over the kind shows the cases
  that a change leaves out.
- Plans may be larger, and are split.

## Alternatives

- **A fix per case.** It is smaller at first, but each case drifts from the others: the fix leaves
  known holes at the next case, and people read a wording that fits another case.
