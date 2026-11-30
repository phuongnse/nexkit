# States, events and actions

This page is for people who change what happens next to a work item, or who add an event or an action. After reading it, they can find the state a step leads to and the rule that decides it. The calls, the state document and the sweep are in [the engine](engine.md). [Runners, policies and hosts](engine-hosts.md) say what a host brings.


## States

This section covers the states, their rules, and what sits beside a state. An item is always in one state, which the state document names. It also has a **change** or none, so a re-plan, a question or a failure keeps the change that exists. Policy values and defaults are in [What a host decides](engine-hosts.md#what-a-host-decides).

The usual path runs through these states:

1. `new`: a person or the sweep starts the item.
2. `planning`: an agent writes a plan.
3. `awaitingApproval`: the plan waits for approval or answers.
4. `working`: an agent makes the change.
5. `checking`: the host's checks run.
6. `reviewing`: a second agent, with no memory of the first, reviews the change.
7. `ready`: the change passed, and the accept policy decides.
8. `accepting`: the host accepts the change.
9. `accepted`: the change is in.

A failing check or review sends the item to `fixing` first.

| State | What happens | Next |
| --- | --- | --- |
| `new` | Waits to be started | `planning`, `working`, `checking`, and `fixing` for an item reopened with its change |
| `planning` | An agent writes a plan | `awaitingApproval`, `working` or `fixing`, `split`, `noChange`, `failed` |
| `awaitingApproval` | Waits for approval, or for answers to questions | `planning`, `working` or `fixing`, `split`, `noChange`, `dropped` |
| `working` | An agent makes the change | `checking`, `awaitingApproval`, `planning`, `noChange`, `failed` |
| `checking` | The host's checks run | `reviewing`, `fixing`, `ready`, `failed` |
| `reviewing` | A second agent reviews the change | `ready`, `accepting`, `fixing`, `failed` |
| `fixing` | An agent fixes failures and findings, or its round waits to start | `checking`, `awaitingApproval`, `planning`, `working`, `ready`, `failed` |
| `ready` | The change passed, or a person decides | `accepting`, `fixing`, `checking` |
| `accepting` | The host accepts the change | `accepted`, `ready`, `checking`, `fixing`, `working`, `failed` |
| `accepted` | The change is in | `new`, when a person reopens it |
| `split` | The parts carry the work | `accepted`, `dropped` |
| `noChange` | Nothing needs to change | `new`, when a person reopens it |
| `dropped` | A person ended the work | `new`, when a person reopens it |
| `failed` | A step failed, or a budget ran out. The change is kept, and a person decides, except on a merge or an emptied change | `planning` when a person asks, when a writer vouches after an untrusted stop, or when the failure policy plans an item with no change again; `fixing` and `checking` only when a person asks, or a writer vouches after an untrusted stop; `ready` when a writer vouches and no automatic fix round is left; `dropped` |

### Plans and questions

- **Approval leads to the change that exists.** An approved plan goes to `working` with no change, or to `fixing` with one. A plan with questions waits for answers, even on an item made with a plan.
- **A person decides a plan.** Under `planApproval` `person`, a person decides every plan: one that is too large or finds no change, a hand-made change, answers, or a clean plan. Under either policy, a person decides the plan an item is made with (`created`), since no agent of the engine wrote it. Under `planApproval` `autoWhenClean`, the engine decides a plan its own agent wrote:
  - A plan that is too large is split, or waits for a person, as [Splits and time-outs](#splits-and-time-outs) says.
  - Otherwise a plan with no change ends the item in `noChange`. One that needs paths only a person changes waits for that person. A clean plan is approved.
  - Questions wait for a person unless `answers` is `recommended` and every question has a recommended option. Then the engine answers and plans again, once in a row. If that plan asks again with no person acting since, a person decides (`askedAgain`). A recommended option that only closes the item is always a person's to pick. The answers count only for the plan they started, so a failed plan forgets them.
  - A person's comment on a plan that waits, on an item with no change, plans it again, since the plan did not hold what the comment says.
  - A person's comment while a clean plan's change has not begun, on an item with no change, cancels that change and plans again. The cancelled round counts nothing. Once `actionStarted` reports the run began, a comment changes nothing. The same holds for a comment on a bare request for a plan, on a change a person asked for, or on one that ran again after an error or a loss. A host that never reports the start plans again on such a comment until the run's result.
- **A writer's answer closes the item.** A writer's answer that picks the option that only closes the item drops it under either policy, with no agent run. With a change, the answer goes to the next plan. Any other answer, to a plan's questions or a round's, plans the item again. A person may answer a plan's questions whatever attention the plan names first.
- **A round that stops as blocked.** An implement or fix round that asks questions waits in `awaitingApproval` and keeps them. One whose change needs paths only a person changes waits for that person (`handMadeChange`), whatever it asks. One that neither asks nor needs such paths fails, for a person.
  - Under `afterFailure` `replan`, a person's comment, or the end of the blocking item, plans again an item with no change.
  - An implement round with no change that fails on an error, gives no result or one that does not fit, or cannot publish its change, fails with `roundFailed` and is planned again the same way. A time-out, a usage limit with no reset and a failed plan stay `failed`, and a comment does not plan them again.
  - Under `autoWhenClean`, with `answers` `recommended` and a recommended option for every question, the engine answers once in a row, as for a plan:
    - An implement round whose one question recommends only closing the item, with a finding that no change is needed, ends the item in `noChange`. With a change, a person closes it. Any other recommended option that only closes the item is a person's to pick (`closeRecommended`).
    - A recommended option that changes the item's scope, such as a split, plans the item again, and that round is not answered again. With a change, a person decides (`replanRecommended`).
    - Otherwise the round runs again with the answers.
  - Under `autoWhenClean`, a person's comment on questions the engine could not answer, on an item with no change, plans it again, since the round stopped where the plan did not say what the comment says. The end of the blocking item does the same. A comment on questions asked again lets the engine answer them again.

### Splits and time-outs

- **A split.** Under `autoWhenClean`, with `splits` on, a plan that is too large is split into all its parts when the item has no change. It is also split when the item has a change and the plan is the one a time-out asked for (`supersede`). A split withdraws the change, so nothing is left with no end. A person's approval of a plan that its split rules refuse, or of a plan for an item with a change, goes on as one change.
- **Refusals.** A split is refused for an item at `splitDepth` levels of parts, which waits for a person. It is also refused for a plan with more than `splitParts` parts, no parts, or a part titled as the item's own title or starting with it, ignoring case, spaces and end punctuation. Each of the last three is planned once more, and a second such plan waits for a person.
- **A plan too large that is not split.** When `splits` is off, or the item has a change and the plan is not the one a time-out asked for, the plan waits for a person (`approval`).
- **A split's end.** Under `parentEnd` `whenPartAccepted`, a split ends as `accepted` once every part ended and one was accepted. Under `parentEnd` `person`, or when no part was accepted, a person decides (`splitIncomplete`).
- **An agent that runs out of time** in an implement or fix stage asks once for a split when `splits` is on, and the state records that it asked. Otherwise, the second time, or at `splitDepth` levels of parts, the item goes to `failed` for a person. A host says the item above a part already asked, with `splitAsked` in `created`. An item with a change asks too, after a fix round, and marks that plan `supersede`. If the plan is too large, the split rules apply and `withdrawChange` ends the change. Any other plan goes on as one change. The mark is dropped once a fix or implement run starts, or the item is split.

### Rounds and their count

- **What follows checks and review.** The review runs after failing checks too, under `reviewAfterFailingChecks`. A review that requests changes, an `unmet` criterion or a failing check leads to a fix round. A blocking finding of an approving review does not. A fix round follows while `fixRounds` has one left. Then a person decides (`roundsUsedUp`): the item goes to `ready`, or to `failed` under `whenRoundsRunOut` `failed`.
- **A fix round that waits** waits while every failing check fails as the base branch does, until that failure ends (see *Wait*), and while a hold is on (see *Hold*). The checks' result names that failure with its item. A round that waited (`rounds.due`) runs only while `fixRounds`, as the host gives it then, has one left, and otherwise a person decides (`roundsUsedUp`). While it waits, a person's push and review request are checked, and a person's fix request runs that fix. The round that waited stops waiting, and none of these counts, since the checks and review that follow decide the next round.
- **A fix round that found the cause outside** left the change as it was, and is followed by no other. What still fails is a person's (`roundsUsedUp`), until a person's request starts work again.
- **Which rounds count.** Only an automatic fix round counts toward `fixRounds`: one the engine issues, or a `fix` request with `automatic` true that the host sends with `by` null for NexKit's own dispatch. Such a request counts and diagnoses like the engine's own round. A `fix` request without `automatic` is a person's and counts nothing. A round counts when its run is issued, since a round that never runs spends nothing. A fix round stopped before its review ends gives its count back, since its work was not judged. The engine stops it when a conflict round takes over or a person pushes while its agent runs, and the host may stop it (`stopped`). Once the round has published, a person's push keeps its count, since the push's checks judge the change. A round whose agent stopped by itself keeps its count.
- **Diagnosis rounds.** The checks keep a digest of each failing check's name and failure signature, at most 300 of them. When a check after a fix round fails with the signature it had before, the fix round did not find its cause, so the next automatic fix round looks into that cause first: its `runAgent` names those checks in `diagnose`, the first ten of them.
  - Checks after an implement round, a person's push or review request are no fix round's, so nothing repeats in them. A conflict round that resolves a conflict is a fix round, and its checks compare too. One that makes the change again starts a new change with no earlier checks to compare.
  - Only an automatic fix round diagnoses, and so does the same round run again after a wait. A person's fix round, a conflict round and a round the engine's answers run again name no check.
  - A fix round that waits for the base branch's failure forgets what repeated. A round whose change conflicts at its publish runs no checks, so the next checks have nothing to compare.
  - A diagnosis round that a hold keeps back diagnoses when it runs. The host's automatic fix request is not held back: it runs, counts and diagnoses under a hold.

### Changes and conflicts

- **Reconciling with the latest observation.** From every state that has a change, the engine reconciles the item with the latest observation after each event, once no publish, replace or update is on its way. A merged change goes to `accepted`. One that became empty, because the same change landed another way, goes to `noChange`. A version other than the engine's, such as a person's push, withdraws or cancels what acts on the old version and goes to `checking`, or follows the conflict policy when that version conflicts. A split parent keeps waiting for its parts, which carry its work.
- **Conflicts.** A conflict follows the conflict policy at once where nothing runs that it must wait for: in `ready` and `accepting`, and in `checking` when a conflict round can start (`resolve` or `redo` with rounds left), since those checks cannot lead to an accept. Otherwise the policy applies when the item would next go to its checks or be ready, and only if the latest observation still says the version conflicts. Meanwhile a question or a failure keeps its attention. A person is told of a conflict on a version once, and the item stays in `ready` for them even if the conflict clears without a push.
- **Conflict rounds count.** A round that resolves a conflict is no automatic fix round, though one whose change conflicts at its publish keeps its count. A conflict round counts toward `conflictRounds` alone. When no round is left, a conflict goes to a person in `ready`, so conflicts that keep coming never run agents without end.
- **Other observations.** An observation of another change changes nothing. A publish, replace or update that ends sets the change with the observation its result carries, so an observation of a replaced change never touches the new one. An item in `failed`, and one in `new` other than a review-only item that waits to start, take only a merge or an emptied change, so their attention stands. A new version waits in the observation until a person's request takes the item on, such as a review, a retry or a fix.
- **Checks on a branch behind its base** stop, and the branch is updated at once, when the latest observation says the current version is `behind` with no conflict. This applies while an update is left: under any conflict policy but `person`, with no hold, on a change that is not a person's own, and while `rounds.updates` is below `conflictRounds`. The engine cancels the checks, which gives back an automatic fix round's count, and answers `updateChange`. The item stays in `checking`, since the update's result goes to its checks again. Checks asked for in the same step are withdrawn instead. Otherwise the checks run to their end, and the merge's own `behind` refusal decides. A conflict wins over `behind`. A version a person pushed, once observed behind, is updated when it would be checked.
- **Review-only items.** The engine never plans, fixes, replaces or accepts a review-only item, a person's own change, and only checks and reviews it. Each review request takes it to `checking`. A drop, a merge or an emptied change ends the engine's work without closing it, since the change stays the person's. A review-only item that waits to start is checked at once when a push is observed. One a person reopened waits for their review request, which checks the pushed version.

### Accepts

- **A change that passes** is `ready`. A person confirms the criteria the review could not verify (`unverifiableCriterion`) and decides the checklist items only a person decides (`personChecklistItem`). Otherwise the `accept` policy decides, and a hold keeps the accept back until it ends.
- **A required check that fails at the accept** (`checkFailed`) leads to a fix round, which waits while the check fails as the base branch does, as the accept's result says.
- **Required checks not yet passed** (`waitingForChecks`) keep the item in `accepting`, with a wait for them (`requiredChecks`). A `wait` action ticks one hour later (`CHECKS_RETRY`), so no host ticks in a tight loop, and each tick retries the accept. The first refusal on a version is kept in `checksSince`, with its version and time, until the item leaves `accepting`. A start recorded for another version counts as missing. A tick more than six hours (`CHECKS_END`) after that start goes to `ready` with `acceptRefused`, so a person looks into checks that never end. The time is the tick's own, and a refusal never ends the wait. A branch behind its base is tried past those six hours while the conflict policy is not `person`, since an update brings checks that can pass.
- **Behind the base** (`behind`) is updated without an agent, while the conflict policy is not `person` and an update is left: `rounds.updates` is below `conflictRounds`. The engine answers `updateChange`, and the item stays in `accepting`. The update is the same change at a new version, so a successful result counts one update and goes to `checking`, as a publish does. Updates count apart from conflict rounds, and `conflictRounds` limits each. Under `person`, with no update left, or when the update fails, the item goes to `ready` with `acceptRefused`.
- **Refusals that wait for a person.** An accept refused as `headMoved`, `transient` or `needsPerson` goes to `ready` with `acceptRefused`, and one refused as `notAccepted` goes to `failed`. A host that read a newer version sends it as an observation before the refusal, which the engine checks as any push: the item goes to `checking`, the pending accept is cancelled, and the refusal changes nothing. A `headMoved` with no newer observation waits for a person.
- **Tried again when acceptable.** A refused accept that waits for a person is tried again once an observation of the current version says it is acceptable and does not conflict (`acceptable`). This applies in `ready` with `acceptRefused`, for an item that is not review-only and has no hold. The item goes to `accepting`, and the engine asks for the accept whatever the `accept` policy says, since the refusal held it back. A version refused while an observation said it was acceptable (`refusedAcceptable`) is not tried again, so each version is tried once.
- **A person's approval.** A person's approval of a change that waits for its accept (`changeApproved` in `ready` with attention `accept`, `acceptRefused` or `reopened`) accepts it under the `autoWhenPassed` accept policy. Under `person`, it changes nothing, since that person accepts it themselves. After `acceptRefused` or `reopened`, it is of any version. For `accept`, it is of the change's version. It also changes nothing while the latest observation says the change conflicts, or for an item that is only reviewed. Otherwise it goes to `accepting`, which a hold keeps back.

### Stops and limits

- **An untrusted edit stops a round or a merge.** Only the host sees who edited the item, so it reports the stop: a `runAgent` result with `untrusted` true, meaning the host stopped the run before its agent, or an accept refused as `untrusted`, which is not a refusal the host gave. The engine marks the item with attention `untrusted`: in `failed` for a round, in `ready` for a merge. An automatic fix round that stopped this way gives its count back, and a comment does not plan it again. A `trust` from a writer, sent after the stop, ends it. An item with no change plans again. An item with a change starts an automatic fix round, counted, and a stopped merge runs its checks and review again. Where no automatic fix round is left, a person decides (`roundsUsedUp`). A `trust` from anyone else, or on any other stop, changes nothing.
- **Drop and stop.** From every state that is not final, `dropRequested` goes to `dropped`, and the engine cancels the step that runs. A host's `stopped` event goes to `failed`.
- **A usage limit** waits for the reset its result gives. The same stage then runs again as the same round, counting nothing and diagnosing again if it did. A limit with no reset waits for a person in `failed`.
- **The item's budget** (`budgets.item`) that runs out goes to `failed` and keeps its change. It is checked where an implement, fix or review run would start, and where such a run stops without a usable result. Its attention says whether tokens or time ran out. A fix round the stop prevents counts nothing.
- **A transient error**, without a usage limit, runs the same stage again after each wait of `retryWaits` in turn, as the same round, which counts nothing and diagnoses again if it did. A wait of 0 runs it in the same step. After the last wait, the next transient stop goes to `failed` for a person, or to `roundFailed` for an implement round on an item with no change. The run count carries through one round's stages and starts afresh when a request is taken or a plan, implement or fix run starts. A person's `plan`, or `go` for an implement run, replaces such a wait, and the tick of the replaced wait changes nothing; so does a usage limit's wait.
- **A final item reopened** waits for a person, with attention, since its outcome was decided. One whose change went in or became empty starts again without it, with its rounds counted afresh.

### What sits beside the state

Three things sit beside the state, never in place of it:

- **Attention:** a person is needed, for the reason: a plan waits for its approval (`approval`); a question has no recommended answer (`question`); a plan asks again right after the engine answered it (`askedAgain`); a recommended answer only closes the item (`closeRecommended`); a recommended answer to a round changes the scope of an item with a change (`replanRecommended`); a plan is too large at the deepest level of parts (`splitDepth`); a second plan still has too many parts (`tooManyParts`), no parts (`noParts`) or parts titled by the item's title (`partTitles`); a change needs paths only a person changes (`handMadeChange`); a criterion the review could not verify (`unverifiableCriterion`); a checklist item only a person decides (`personChecklistItem`); a change waits for a person's accept (`accept`); a refused accept or a conflict (`acceptRefused`, about the change version for a conflict, and for required checks that did not pass in time); fix rounds used up (`roundsUsedUp`); a split not complete (`splitIncomplete`); a round blocked (`blocked`); a step failed, or an item ran out of tokens or time (`failed`); an implement round with no change failed on an error (`roundFailed`); an untrusted edit stopped a round (`untrusted`); a final item opened again (`reopened`); or an action the host lost (`outage`).
- **Hold:** nothing new starts by itself. The sweep's start waits, while a person's own request still runs. A step that runs finishes and records what it held back. A request that would lead to conflict-policy work is taken, but that work waits, so the item waits in `checking` until the hold ends. A hold does not stop a step that runs: a run paused at a usage limit, or after a transient stop, runs again at its tick. A due fix round, an accept, a conflict round and the start of lost work wait for the hold to end, and then start again. The round the conflict policy would start waits too, whatever rounds are left, with nothing running: the policy applies, with its count, once the hold ends. In `ready` and `accepting` it applies when the hold ends.
- **Wait:** the next step waits for something named: a request to start (`start`), a time, such as after a transient stop (`time`), a usage limit's reset (`usageLimit`), a blocking item (`blocker`), the parts of a split (`parts`), a base branch's failure (`baseFailure`), which waits on the item about that failure as the checks' or accept's result names it, or required checks before a merge (`requiredChecks`), whose first start is kept, as the accept rule above says. Each wait has a new id, which the event that ends it names. Only a wait for a time ends on a tick: `time`, `usageLimit` or `requiredChecks`. When a blocker, or the item about a base failure, closes, its waits end, and an item does not start while a blocker is open. Each open item that blocks a new item gives it a wait, as the Events table says. A host reports the base branch passing again, which ends the failure's wait, naming its item, though that item stays open. An end that comes before the engine recorded the wait changes nothing, so a host sends it again each time it finds the item closed, or the base passing, while the wait stands. When the last wait or hold on a state whose work does not run ends, that work starts again as the same round, which counts nothing, except that a fix round waiting to be issued is counted then. Checks or an accept starting again follow the latest observation first. A request to start does the same for a state that waits to start.

## Events

This section lists the events a host sends the engine, and when. A person's role is below the table.

| Event | Sent when |
| --- | --- |
| `created` | A work item is made, with its kind, its title and text, how deep a part it is, the open items that block it (`blockers`, at most 32, and none for a review-only item), for a part whether its item above already asked for a split (`splitAsked`), who does each stage and, for an item made with a plan, the plan |
| `textChanged`, `commented` | A work item's text is edited, which changes nothing, or a person writes on it, with their role: `decides`, `writer`, `reader` or `outside` |
| `requested` | A person or the sweep asks for something: `plan`, `planFromScratch`, `go`, `fix`, `review`, `retry`, `trust` or `start`, with a note, and the item's title and depth again when the host gives them. A `fix` with no person behind it and automatic true is the host's own round, which the engine counts, as [Rounds and their count](#rounds-and-their-count) says. A `trust` is taken as [Stops and limits](#stops-and-limits) and [Hosts](engine-hosts.md#hosts) say |
| `planApproved`, `answered`, `changesRequested`, `changeApproved`, `dropRequested` | A person decides: the plan, its questions, the change, a person-only checklist item or criterion on the change's version, or the end |
| `actionFinished` | An action ended, with its id, the change version and its result |
| `actionLost` | An action the host started never reported, with any tokens it is known to have used |
| `actionStarted` | The run of a pending agent run or checks began, naming the action |
| `changeObserved` | The host read the change: its version, and whether it conflicts, was merged, became empty or, when it says so, is behind its base or acceptable |
| `stopped` | The host stops the item, with the outcome |
| `held`, `released` | A hold was set, with the host's reason, which the engine neither reads nor keeps, or taken off |
| `blockerClosed`, `partEnded` | Work that this item waits for ended |
| `reopened` | A final item was opened again |
| `tick` | The time of a wait came, naming the wait |

**A person's role.** The host gives each person who acts one role. `decides` and `writer` are writers, and their answers and `trust` act as [Plans and questions](#plans-and-questions) and [Stops and limits](#stops-and-limits) say. A `reader`'s answer plans the item again, even when it picks that option. A comment from `outside` changes nothing: it plans nothing again, answers nothing again and keeps the engine's answers. A `reader` comments like any other person.

## Actions

This section lists the actions the engine asks a host to carry out, and what each returns.

| Action | The host | Its result |
| --- | --- | --- |
| `runAgent` | Runs a runner for a stage, see [runners](engine-hosts.md#runners); for a fix round, the checks it diagnoses first | The stage's result, tokens, a usage limit with its reset, a transient stop, or an untrusted stop before its agent |
| `publish` | Makes the agent's work the change, such as a commit on a new branch, or a draft | The change's id and version, or why it could not |
| `replaceChange` | Drops the change and starts a new one from what is current | The new change |
| `updateChange` | Brings the change up to date with the branch it was made on, without an agent: the same change at a new version | The change's id and new version, or why it could not |
| `runChecks` | Runs its checks on a version of the change | Each result, its failure signature, whether it matches a known base failure, and the item about that failure when every failing check matches it |
| `accept` | Accepts the change: a merge, or an accept of a draft | `accepted`, or refused with a kind: `transient`, `waitingForChecks`, `checkFailed`, `behind`, `headMoved`, `conflict`, `notAccepted`, `needsPerson` or `untrusted`; for `checkFailed`, the item about a base failure, as `runChecks` gives it |
| `createParts` | Makes the parts of a split, each blocked by the earlier parts it needs | The parts' ids |
| `withdrawChange` | Withdraws the change that a split replaces, such as closing it as superseded | Done |
| `close` | Ends the work item with its outcome | Done |
| `cancel` | Stops an action that runs | Done |
| `needPerson` | Tells the people who decide, once, with the reason and what they decide on (`ref`) | Done |
| `show` | Shows, where people read the work, a plan (`plan`), a review (`review`) or the answers the engine gave to a plan's or a round's questions (`answers`). The protocol also allows `round`, `stop` and `notice`, which the engine never asks for | Done |
| `wait` | Sends a `tick` naming the wait at its time | Done |

**One action at a time.** Every action has a `next` field, which the protocol allows to name another action's id or to be null. The engine sets it to null on every action it asks for. So a host carries out each action and sends its result on its own, as an `actionFinished` event.
