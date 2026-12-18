# The states of a work item

This page is for people who change what happens next to a work item, or who add an event or an action. After reading it, they can find the state a step leads to and the rule that decides it.

The calls, the state document and the sweep are in [the engine](engine.md). How a plan is split, and what happens to an item that runs out of time, are in [splits and time-outs](engine-splits.md#splits-and-time-outs). How rounds count, and when a fix round waits, are in [rounds and their count](engine-rounds.md). [Runners, policies and hosts](engine-hosts.md) say what a host brings. The events a host sends and the actions the engine asks for are in [events and actions](engine-events.md).


## States

An item is always in one state, which the state document names. It also has a **change** or none, so a re-plan, a question or a failure keeps the change that exists. Policy values and defaults are in [What a host decides](engine-hosts.md#what-a-host-decides).

The usual path runs through `new`, `planning`, `awaitingApproval`, `working`, `checking`, `reviewing`, `ready`, `accepting` and `accepted`. A failing check or review sends the item to `fixing` first. A second agent with no memory of the first reviews the change in `reviewing`.

| State | What happens | Next |
| --- | --- | --- |
| `new` | Waits to be started | `planning`, `working`, `checking`, and `fixing` for an item with a change, on a person's go or fix request; `split` when a part of a split that a writer stated ends |
| `planning` | An agent writes a plan | `awaitingApproval`, `working` or `fixing`, `split`, `noChange`, `failed` |
| `awaitingApproval` | Waits for approval, or for answers to questions | `planning`, `working` or `fixing`, `split`, `noChange`, `dropped` |
| `working` | An agent makes the change | `checking`, `awaitingApproval`, `planning`, `noChange`, `failed`, and `fixing` on a person's go that takes over a conflict round that waits to run again after the change was made again |
| `checking` | The host's checks run | `reviewing`, `fixing`, `ready`, `failed` |
| `reviewing` | A second agent reviews the change | `ready`, `accepting`, `fixing`, `failed` |
| `fixing` | An agent fixes failures and findings, or its round waits to start | `checking`, `awaitingApproval`, `planning`, `working`, `ready`, `accepting`, `failed` |
| `ready` | The change passed, or a person decides | `accepting`, `fixing`, `checking` |
| `accepting` | The host accepts the change | `accepted`, `ready`, `checking`, `fixing`, `working`, `failed` |
| `accepted` | The change is in | `new`, when a person reopens it |
| `split` | The parts carry the work | `planning`, when a writer changes the item while it waits on its parts, with splits revised; `accepted`, `dropped` |
| `noChange` | Nothing needs to change | `new`, when a person reopens it |
| `dropped` | A person ended the work | `new`, when a person reopens it |
| `failed` | A step failed, or a budget ran out. The change is kept, and a person decides, except on a merge or an emptied change | `planning` when a person asks, when a writer vouches after an untrusted stop, when the failure policy plans an item with no change again, or when a hold ends while a change waits; `fixing` and `checking` only when a person asks, or a writer vouches after an untrusted stop; `ready` when a writer vouches and no automatic fix round is left; `split` on an item with no change, when a part of a split that a writer stated ends; `dropped` |

### Plans and questions

- **Approval leads to the change that exists.** An approved plan goes to `working` with no change, or to `fixing` with one. A plan with questions waits for answers, even on an item made with a plan.
- **A person decides a plan.** Under `planApproval` `person`, a person decides every plan: one that is too large or finds no change, a hand-made change, answers, or a clean plan. Under either policy, a person decides the plan an item is made with (`created`), since no agent of the engine wrote it. Under `planApproval` `autoWhenClean`, the engine decides a plan its own agent wrote:
  - A plan that is too large is split, or waits for a person, as [Splits and time-outs](engine-splits.md#splits-and-time-outs) says.
  - Otherwise a plan with no change ends the item in `noChange`. One that needs paths only a person changes waits for that person. A clean plan is approved.
  - Questions wait for a person unless `answers` is `recommended` and every question has a recommended option. Then the engine answers and plans again, once in a row. If that plan asks again with no person acting since, a person decides (`askedAgain`). A recommended option that only closes the item is always a person's to pick. The engine's answers count only for the plan they started: a plan that ends without a result, such as one that fails, forgets them, and the next plan's questions are answered again.
  - A person's comment on a plan that waits, on an item with no change, plans it again. So does an edit of the item's text by a `writer` or `decides` person, which acts as a comment does in every case below. An edit by a `reader` or `outside` person changes nothing.
  - A person's comment while a clean plan's change has not begun, on an item with no change, cancels that change and plans again. The cancelled round counts nothing. Once `actionStarted` reports the run began, a comment or an edit cancels nothing. The same holds for a comment on a bare request for a plan, on a change a person asked for, or on one that ran again after an error or a loss. A host that never reports the start plans again on such a comment until the run's result.
  - An edit of the item's text by a `writer` or `decides` person, unlike a comment, also cancels a go that a person asked for while its run has not begun, and plans again. The cancelled round counts nothing. A go that ran again after an error or a loss stays.
  - A change that comes during a plan round, or during an implement round that it did not cancel, on an item with no change, is recorded in the state's optional `waitingChange` with the time it came. A change is a writer's edit or a comment from anyone but `outside`. This holds whatever the approval policy, a hold or a usage limit. A later change keeps the first time.
  - Every plan run clears `waitingChange`, and a move into a final state ends it. Under `autoWhenClean`, with no hold and no change, a waiting change starts one plan. It starts when a plan's result arrives, shown and not approved, split or closed, or when an implement round ends blocked, with no change, a refused publish or an error. A usage limit or transient stop keeps it, and under `person` nothing starts.
  - During a hold, a change that would plan the item only records `waitingChange`, and a plan's result waits for a person.
- **A writer's answer closes the item.** A writer's answer that picks the option that only closes the item drops it under either policy, with no agent run. With a change, the answer goes to the next plan. Any other answer, to a plan's questions or a round's, plans the item again. A person may answer a plan's questions whatever attention the plan names first.
- **A round that stops as blocked.** An implement or fix round that asks questions waits in `awaitingApproval` and keeps them. One whose change needs paths only a person changes waits for that person (`handMadeChange`), whatever it asks. One that neither asks nor needs such paths fails, for a person.
  - Under `afterFailure` `replan`, a person's comment, a writer's edit, or the end of the blocking item, plans again an item with no change.
  - An implement round with no change that fails on an error, gives no result or one that does not fit, or cannot publish its change, fails with `roundFailed` and is planned again the same way. A time-out, a usage limit with no reset and a failed plan stay `failed`, and a comment does not plan them again.
  - Under `autoWhenClean`, with `answers` `recommended` and a recommended option for every question, the engine answers once in a row, as for a plan:
    - An implement round whose one question recommends only closing the item, with a finding that no change is needed, ends the item in `noChange`. With a change, a person closes it. Any other recommended option that only closes the item is a person's to pick (`closeRecommended`).
    - A recommended option that changes the item's scope, such as a split, plans the item again, and that round is not answered again. With a change, a person decides (`replanRecommended`).
    - Otherwise the round runs again with the answers.
  - Under `autoWhenClean`, a person's comment on questions the engine could not answer, on an item with no change, plans it again, since the round stopped where the plan did not say what the comment says. The end of the blocking item does the same. A comment on questions asked again lets the engine answer them again.

### Changes and conflicts

- **Reconciling with the latest observation.** From every state that has a change, the engine reconciles the item with the latest observation after each event, once no publish, replace or update is on its way. A merged change goes to `accepted`. One that became empty, because the same change landed another way, goes to `noChange`. A version other than the engine's, such as a person's push, withdraws or cancels what acts on the old version and goes to `checking`, or follows the conflict policy when that version conflicts. A split parent keeps waiting for its parts, which carry its work.
- **Conflicts.** A conflict follows the conflict policy at once where nothing runs that it must wait
  for: in `ready` and `accepting`, and in `checking` when a conflict round can start (`resolve` or
  `redo` with rounds left), since those checks cannot lead to an accept.

  Otherwise the policy applies when the item would next go to its checks or be ready, and only if
  the latest observation still says the version conflicts. Meanwhile a question or a failure keeps
  its attention. A person is told of a conflict on a version once, and the item stays in `ready` for
  them even if the conflict clears without a push.
- **Conflict rounds count.** A round that resolves a conflict is no automatic fix round, though one whose change conflicts at its publish is counted when it publishes. A conflict round counts toward `conflictRounds` alone, and only when it ends.
  - The engine marks it `rounds.conflictRound` while it runs, and counts it in `rounds.conflicts` when its agent gives a result: the fix result under `resolve`, or the implement result after the change is made again under `redo`. A result of its own counts, an error, a time-out, no result, output that does not fit and blocked included.
  - A conflict round that ends without a run counts nothing. That covers one lost until `outage`, stopped on transient errors after the last wait or at a usage limit with no reset, never started (`notRun`), stopped as untrusted or ended as `upToDate`. It covers also one that a person's push or request takes over before its agent gave a result.
  - A new conflict round starts only while `conflicts` is below `conflictRounds`: the round under way is not in that count.
  - When no round is left, a conflict goes to a person in `ready`.
- **Where a round is counted.** The engine counts every budget in one place, `end_round`, when a round ends, and only when the round ran. The budgets are `rounds.counted`, `rounds.conflicts` and `rounds.updates`. The host only reports how a round ended and counts nothing itself. A round that never ran, was cancelled, stopped on a transient error or paused at a limit counts toward no budget.
- **A fix round with nothing to do.** A fix round whose host found, before the agent ran, that the change merges cleanly into its base (`upToDate`) ends with nothing to do. It clears the conflict observed on the version and counts no fix round, so an automatic round is not counted. A conflict round counts no conflict round either, since its agent never ran. The item goes to `ready` when the last review was of this version, did not request changes, left no criterion unmet and saw no failing check. Otherwise it goes to its checks.
- **An agent run that never started (protocol 1.2).** A result with `notRun` says the host found that a run never started and that no run will carry it out. `notRun` is read before every other field of the result.
  - The engine undoes the round: `rounds.started` goes back by one, a fix round's record is dropped and an automatic fix round is not counted. A conflict round that never started counts nothing in `rounds.conflicts`.
  - A fix run goes to `ready` when it would for a fix round with nothing to do, and the accept, the conflict policy or a person's decision follows as usual.
  - In every other case, and for every other stage, the item goes to `failed` and a person is asked with `failed`: the run never started. A person's request, such as a fix, then carries it on.
  - A `notRun` result for a run that has started is an engine error, and nothing changes.
- **A round whose comments ask for no change (protocol 1.7).** A result with `noChangeAsked` says the host found, before the round's agent ran or from the fix agent's own result that changed no files, that the comments that started a plan or a fix round ask for no change. It is read right after `notRun`, and it is valid for a run that has started.
  - A fix round that carries a change of requirements is undone as `notRun` undoes it: `rounds.started` goes back by one, its record is dropped and no round is counted, so an automatic round is not counted. The change it carried is dropped too. A later change (`next`) stays and starts its own fix round. The item goes to `ready` when the last review passed this version, and otherwise to its checks, as after a fix round with nothing to do. The conflict observed stays as it is.
  - A plan run takes the stored plan again and posts no new plan. A clean plan under automatic approval starts its change again, and a plan that waited for a person waits again. An item that was split goes back to `split` and waits on its parts, with no new parts and no question to a person. A change that came while the plan ran still plans the item once more.
  - A plan run on an item with no stored plan goes to `failed`, and a person is asked with `failed`.
  - On any other run, and on a fix round that carries no change of requirements, it is an engine error, and nothing changes.
- **Other observations.** An observation of another change changes nothing. A publish, replace or update that ends sets the change with the observation its result carries, so an observation of a replaced change never touches the new one, even when the new one keeps its id and version. An item in `failed`, and one in `new` other than a review-only item that waits to start, take only a merge or an emptied change, so their attention stands. A new version waits in the observation until a person's request takes the item on, such as a review, a retry or a fix.
- **Checks on a branch behind its base** stop, and the branch is updated at once, when the latest
  observation says the current version is `behind` with no conflict. This applies while an update is
  left: under any conflict policy but `person`, with no hold, on a change that is not a person's
  own, and while `rounds.updates` is below `conflictRounds`.

  The engine cancels the checks, which ends an automatic fix round without counting it, and answers
  `updateChange`. The item stays in `checking`, since the update's result goes to its checks again.
  Checks asked for in the same step are withdrawn instead. Otherwise the checks run to their end,
  and the merge's own `behind` refusal decides. A conflict wins over `behind`. A version a person
  pushed, once observed behind, is updated when it would be checked.
- **A fix that stops in `setup`** (protocol 1.5), before its agent, is a transient stop that gets an
  update first. The engine answers `updateChange` when the version is observed `behind` with no
  conflict, the conflict policy is not `person`, no hold is on, an update is left, a run again is
  left (`retryWaits` is not empty) and no run again is used yet. With no run again left, the stop
  fails the item as any transient stop does. When the version is observed `behind` and no update
  starts, the answer names the first condition that failed as
  [`updateWithheld`](engine-events.md#why-the-engine-starts-no-branch-update) (protocol 1.10).

  A new version counts one update and one run again and the fix runs again, as the person's when it
  was theirs. A later version goes to `checking`. A refusal counts no update and gets the first
  wait. A lost update goes to `failed` with `outage`.
- **Review-only items.** The engine never plans, fixes, replaces or accepts a review-only item, a person's own change, and only checks and reviews it. Each review request takes it to `checking`. A drop, a merge or an emptied change ends the engine's work without closing it, since the change stays the person's. A review-only item that waits to start is checked at once when a push is observed. One a person reopened waits for their review request, which checks the pushed version.

### Accepts

- **A change that passes** is `ready`. A person confirms the criteria the review could not verify (`unverifiableCriterion`) and decides the checklist items only a person decides (`personChecklistItem`). Otherwise the `accept` policy decides, and a hold keeps the accept back until it ends.
- **A required check that fails at the accept** (`checkFailed`) leads to a fix round, which waits while the check fails as the base branch does, as the accept's result says.
- **Required checks not yet passed** (`waitingForChecks`) keep the item in `accepting`, with a wait
  for them (`requiredChecks`). A `wait` action ticks one hour later (`CHECKS_RETRY`), so no host
  ticks in a tight loop, and each tick retries the accept.

  The first refusal on a version is kept in `checksSince`, with its version and time, until the item
  leaves `accepting`. A start recorded for another version counts as missing. A tick more than six
  hours (`CHECKS_END`) after that start goes to `ready` with `acceptRefused`, so a person looks into
  checks that never end. The time is the tick's own, and a refusal never ends the wait. A branch
  behind its base is tried past those six hours while the conflict policy is not `person`, since an
  update brings checks that can pass.
- **Behind the base** (`behind`) is updated without an agent, while the conflict policy is not `person` and an update is left: `rounds.updates` is below `conflictRounds`. The engine answers `updateChange`, and the item stays in `accepting`. The update is the same change at a new version, so a successful result counts one update and goes to `checking`, as a publish does. Updates count apart from conflict rounds, and `conflictRounds` limits each. Under `person`, with no update left, or when the update fails, the item goes to `ready` with `acceptRefused`.
- **Refusals that wait for a person.** An accept refused as `headMoved`, `transient` or `needsPerson` goes to `ready` with `acceptRefused`, and one refused as `notAccepted` goes to `failed`. A host that read a newer version sends it as an observation before the refusal, which the engine checks as any push: the item goes to `checking`, the pending accept is cancelled, and the refusal changes nothing. A `headMoved` with no newer observation waits for a person.
- **Tried again when acceptable.** A refused accept that waits for a person is tried again once an
  observation of the current version says it is acceptable and does not conflict (`acceptable`).
  This applies in `ready` with `acceptRefused`, for an item that is not review-only and has no hold
  or change of requirements. The item goes to `accepting`, and the engine asks for the accept
  whatever the `accept` policy says, since the refusal held it back.

  A version refused while an observation said it was acceptable (`refusedAcceptable`) is not tried
  again. The engine drops `refusedAcceptable` with the version, so a
  new version may be tried.
- **A person's approval.** A person's approval of a change that waits for its accept (`changeApproved` in `ready` with attention `accept`, `acceptRefused` or `reopened`) accepts it under the `autoWhenPassed` accept policy. Under `person`, it changes nothing, since that person accepts it themselves. After `acceptRefused` or `reopened`, it is of any version. For `accept`, it is of the change's version. It also changes nothing while the latest observation says the change conflicts, or for an item that is only reviewed. Otherwise it goes to `accepting`, which a hold keeps back.
- **A change of requirements.** A writer's edit or comment on an item with a change is recorded in `requirementsChanged`. While it stands, the engine asks for no accept, and the item waits in `ready` with `accept`. Under `autoWhenClean` with no hold, one fix round that a person asked for, counted toward no `fixRounds`, carries it onto the change. The engine's own rounds leave it waiting. A round that ends with `noChangeAsked` drops the change it carried instead. [Events](engine-events.md#events) says when each change records and starts it.
- **An uncarried change of requirements.** While no round carries a change of requirements, the engine's `needPerson` and the stored attention have reason `accept` and the optional cause `requirementsUncarried` (protocol 1.10). It says that only a person's fix request or a review that requests changes carries the change on, and no approval does. A host takes its words for the wait from the cause and works nothing out from the state.
- **A refused close.** A `close` result with `refused` repeats the close and stores `failed` with cause `closeRefused` and one `needPerson`. A result without it clears both.

### Stops and limits

- **An untrusted edit stops a round or a merge.** Only the host sees who edited the item, so it
  reports the stop: a `runAgent` result with `untrusted` true, meaning the host stopped the run
  before its agent, or an accept refused as `untrusted`, which is not a refusal the host gave. The
  engine marks the item with attention `untrusted`: in `failed` for a round, in `ready` for a merge.

  An automatic fix round that stopped this way is not counted, and a comment does not plan it
  again. A `trust` from a writer, sent after the stop, ends it. An item with no change plans again.

  An item with a change starts an automatic fix round, counted when it ends, and a stopped merge runs its checks
  and review again. Where no automatic fix round is left, a person decides (`roundsUsedUp`). A
  `trust` from anyone else, or on any other stop, changes nothing.
- **Drop and stop.** From every state that is not final, `dropRequested` goes to `dropped`, and the engine cancels the step that runs. A host's `stopped` event goes to `failed`.
- **A limit that ends by itself** (`usageLimit` and `githubLimit`, named by the wait's `for`) waits for the reset that the host reports. The same stage then runs again as the same round, counting nothing and diagnosing again if it did. The host shows each such wait the same way. A review then starts again under [the rule for a review that starts again](#stops-and-limits). A limit with no reset waits for a person in `failed`, and an automatic fix round that was running ends first without a count, since nothing judged it.
- **The item's budget** (`budgets.item`) that runs out goes to `failed` and keeps its change. It is checked where an implement, fix or review run would start, and where such a run stops without a usable result. Its attention says whether tokens or time ran out. A fix round the stop prevents counts nothing.
- **A transient error**, without a usage limit, runs the same stage again after each wait of
  `retryWaits` in turn, as the same round, which counts nothing and diagnoses again if it did. A
  wait of 0 runs it in the same step. A review then starts again under [the same rule](#stops-and-limits). After the last wait, the next transient stop goes to `failed` for a person, or to `roundFailed` for an implement round on an item with no change. An automatic fix round ends first without a count, since nothing judged it.

  A fix run's `setup` stop on a branch behind its base is updated first (*Changes and conflicts*).

  The run count carries through one round's stages and starts afresh when a request is taken or a
  plan, implement or fix run starts. A person's `plan`, or `go` for an implement run, replaces such
  a wait, and so does a `fix` or `review` request for a review run. The tick of the replaced
  wait changes nothing; so does a usage limit's wait.
- **A review that starts again** asks for its round's checks first, whatever held it back: a usage limit, a transient error, a hold or any other wait. The checks run again, so the round is decided on them, not on the checks that ran before the wait. The exception is a review restarted after a lost run, which runs at once. A finished checks result clears the count of losses. Otherwise a review whose run is always lost would loop instead of reaching a person.
- **A final item reopened** waits for a person, with attention, since its outcome was decided. One whose change went in or became empty starts again without it, with its rounds counted afresh.

### What sits beside the state

Three things sit beside the state:

- **Attention:** a person is needed, for the reason:
  - a plan waits for its approval (`approval`);
  - a question has no recommended answer (`question`);
  - a plan asks again right after the engine answered it (`askedAgain`);
  - a recommended answer only closes the item (`closeRecommended`);
  - a recommended answer to a round changes the scope of an item with a change
    (`replanRecommended`);
  - a plan is too large at the deepest level of parts (`splitDepth`);
  - a second plan still has too many parts (`tooManyParts`), no parts (`noParts`) or parts titled by
    the item's title (`partTitles`);
  - a change needs paths only a person changes (`handMadeChange`);
  - a criterion the review could not verify (`unverifiableCriterion`);
  - a checklist item only a person decides (`personChecklistItem`);
  - a change waits for a person's accept (`accept`);
  - a refused accept or a conflict (`acceptRefused`, about the change version for a conflict, and
    for required checks that did not pass in time);
  - fix rounds used up (`roundsUsedUp`);
  - a split not complete, or dropped parts that the host kept open (`splitIncomplete`, about the first kept part);
  - a round blocked (`blocked`);
  - a step failed, or an item ran out of tokens or time (`failed`);
  - an implement round with no change failed on an error (`roundFailed`);
  - an untrusted edit stopped a round (`untrusted`);
  - a final item opened again (`reopened`);
  - an action the host lost (`outage`).
- **Hold:** nothing new starts by itself. The sweep's start waits, while a person's own request
  still runs. A step that runs finishes and records what it held back. A request that would lead to
  conflict-policy work is taken, but that work waits, so the item waits in `checking` until the hold
  ends.

  A hold does not stop a step that runs: a run paused at a usage limit, or after a transient stop,
  runs again at its tick. A due fix round, an accept, a conflict round and the start of lost work
  wait for the hold to end, and then start again. A review that starts again asks for its checks
  first ([Stops and limits](#stops-and-limits)). The round the conflict policy would start waits
  too, whatever rounds are left, with nothing running: the policy applies, with its count, once the
  hold ends.

  A hold's end may start one plan when a change waits on an item with no change
  ([Events](engine-events.md#events)).
- **Wait:** the next step waits for something named: a request to start (`start`), a time, such as
  after a transient stop (`time`), a usage limit's reset (`usageLimit`), GitHub's API rate limit's reset (`githubLimit`), a blocking item
  (`blocker`), the parts of a split (`parts`), a base branch's failure (`baseFailure`), which waits
  on the item about that failure as the checks' or accept's result names it, or required checks
  before a merge (`requiredChecks`), whose first start is kept, as the accept rule above says.

  The run that waits for the reset of a limit that stopped lost work (`usageLimit` or
  `githubLimit`) waits for the hold to end only while earlier lost work of the round still counts.

  Each wait has a new id, which the event that ends it names. Only a wait for a time ends on a tick:
  `time`, `usageLimit`, `githubLimit` or `requiredChecks`. When a blocker, or the item about a base failure,
  closes, its waits end, and an item does not start while a blocker is open. Each open item that
  blocks a new item gives it a wait, as the [Events table](engine-events.md#events) says.

  A host reports the base branch passing again, which ends the failure's wait, naming its item,
  though that item stays open. An end that comes before the engine recorded the wait changes
  nothing, so a host sends it again each time it finds the item closed, or the base passing, while
  the wait stands. That end issues no fix round: the item is checked again, and a head observed
  behind its base is updated first.

  When the last wait or hold on a state whose work does not run ends, that work starts again as the
  same round, which counts nothing. A fix round waiting to be issued is issued then, and counted when it ends.
  Checks or an accept starting again follow the latest observation first. A request to start does
  the same for a state that waits to start. A review whose wait or hold ends asks for its checks
  first, as [Stops and limits](#stops-and-limits) says.
