# Events and actions

This page is for people who add an event or an action, or who build how a host sends events and carries out actions. After reading it, they know when each one is sent or carried out, and what each returns. [The states of a work item](engine-states.md) say which state each event moves, and [the engine](engine.md) holds the calls.

## Events

This section lists the events a host sends the engine, and when. A person's role is below the table.

| Event | Sent when |
| --- | --- |
| `created` | A work item is made, with its kind, its title and text, how deep a part it is, the open items that block it (`blockers`, at most 32, and none for a review-only item), for a part whether its item above already asked for a split (`splitAsked`), who does each stage and, for an item made with a plan, the plan |
| `textChanged`, `commented` | A work item's text is edited, or a person writes on it. An edit by a writer acts as a comment ([Plans and questions](engine-states.md#plans-and-questions)), and any other edit changes nothing. A host sends one for each part that a revised split rewrites, as from the writer whose change led to the revision, so that the part follows it as it follows a writer's edit. A change that comes during a plan or implement round on an item with no change, and cancels nothing, is recorded in `waitingChange` with the time of the first. Under automatic approval it starts one plan when the round ends, and during a hold only the record is made ([Plans and questions](engine-states.md#plans-and-questions)). On an item with a change, a `writer` or `decides` person's event is a change of requirements, which the state records in `requirementsChanged` with the time of the first change that no round carries yet. A `reader` or `outside` person's event, and any event on a review-only, merged or emptied item, records nothing. While the record stands the engine asks for no accept: it cancels a pending one, and the item waits in `ready` with `accept` and the cause `requirementsUncarried` in its attention and its `needPerson`, which no approval or tick ends. Under `autoWhenClean` with no hold, an item in `ready` or `accepting`, or in `fixing` with a round that waits to start, starts one fix round at once. It is a person's round: it counts toward no `fixRounds` and replaces the round that waits. During a round the change waits for that round's review, where a person's round replaces a counted one, and changes meanwhile make one round. Only an implement or fix round started for a person carries the change, and its publish clears it even when the version is unchanged. The engine's own rounds, for findings, failed checks or a conflict, leave it waiting. A change that comes after the carrying round began is kept as `next` for the round after, and one that comes before is in that round's note. A carrying round that ends with `noChangeAsked` drops the change it carried, and a change kept as `next` starts its own round. A carrying round that ends with no publish (blocked, failed, `upToDate`, `notRun` or cancelled) starts no other, and a person's `changesRequested` or `fix` request carries the change on. Under `person` approval, and in `failed`, `new`, `planning` and `awaitingApproval`, the change is only recorded. A split ends it. On an item in `split` that waits on its parts, a `writer` or `decides` person's event plans it again when `reviseSplits` is on, and during a hold or while the parts are filed it is only recorded ([Splits and time-outs](engine-splits.md#splits-and-time-outs)); a `reader` or `outside` person's event changes nothing. The event names the person with their role: `decides`, `writer`, `reader` or `outside` |
| `requested` | A person or the sweep asks for something: `plan`, `planFromScratch`, `go`, `fix`, `review`, `retry`, `trust` or `start`, with a note, and the item's title and depth again when the host gives them. A `fix` with no person behind it and automatic true is the host's own round, which the engine counts, as [Rounds and their count](engine-rounds.md#rounds-and-their-count) says. A `trust` is taken as [Stops and limits](engine-states.md#stops-and-limits) and [Hosts](engine-hosts.md#hosts) say |
| `planApproved`, `answered`, `changesRequested`, `changeApproved`, `dropRequested` | A person decides: the plan, its questions, the change, a person-only checklist item or criterion on the change's version, or the end |
| `actionFinished` | An action ended, with its id, the change version and its result |
| `actionLost` | An action the host started never reported, with any tokens it is known to have used and, for agent work or checks that a limit stopped, the limit's reset (`limit`, protocol 1.3) and which limit it was (`limit.for`, `usageLimit` or `githubLimit`, protocol 1.10), and `startAgain` to let a person's lost agent work or checks start again under `lostWaits` (protocol 1.4) |
| `actionStarted` | The run of a pending agent run or checks began, naming the action |
| `changeObserved` | The host read the change: its version, and whether it conflicts, was merged, became empty or, when it says so, is behind its base or acceptable |
| `stopped` | The host stops the item, with the outcome |
| `held`, `released` | A hold was set, with the host's reason, which the engine neither reads nor keeps, or taken off. When it is taken off while a change waits on an item with no change, one plan starts in place of the resumed work. It cancels the engine's own go that has not begun, and plans an item that waits in `awaitingApproval` under `autoWhenClean`, or that failed after a blocked or failed implement round, or that `afterFailure` plans again. A go that a person asked for runs, and any other failure, an untrusted stop included, waits for a person. A split item that revises splits and waits on its parts plans again. On an item with a change, it starts the one fix round for changes that came during the hold |
| `blockerClosed` | Work that this item waits for ended |
| `partEnded` | A part of this item's split ended. It may carry `stated` (protocol 1.1), the parts that a writer named for a split made by hand, as [Splits and time-outs](engine-splits.md#splits-and-time-outs) says. The end of a listed part that arrives while the item is in `planning`, or in another state that is neither `split` nor final, is recorded, and the split's end waits until the item is back in `split`. While a revision's `createParts` is pending, the end of a part that is not listed is not kept, and the split's end waits for the result |
| `reopened` | A final item was opened again. It forgets the parts of its earlier split |
| `tick` | The time of a wait came, naming the wait |

**Times.** The engine reads `event.at` in one form: `YYYY-MM-DDTHH:MM:SSZ` in UTC, with an optional fraction of one to nine digits before the `Z`. It cuts the fraction off and never rounds it, so `23:59:59.999Z` stays on its day. Any other form, such as an offset like `+07:00`, a bare date or a 60th second, gets an error answer that names `event.at`, and `serve` answers 400. Every time the engine writes is whole seconds with a `Z`. It does not check the times in a `prompt` call's discussion.

**A person's role.** The host gives each person who acts one role. `decides` and `writer` are writers, and their answers and `trust` act as [Plans and questions](engine-states.md#plans-and-questions) and [Stops and limits](engine-states.md#stops-and-limits) say. A `reader`'s answer plans the item again, even when it picks that option. A comment from `outside` changes nothing: it plans nothing again, answers nothing again and keeps the engine's answers. A `reader` comments like any other person, though only a writer's edit or comment is a change of requirements.

## Actions

This section lists the actions the engine asks a host to carry out, and what each returns.

| Action | The host | Its result |
| --- | --- | --- |
| `runAgent` | Runs a runner for a stage, see [runners](engine-hosts.md#runners); for a fix round, the checks it diagnoses first | The stage's result, tokens, a usage limit with its reset, a transient stop, or an untrusted stop before its agent, a fix round that had nothing to do, because the change merges cleanly into its base, a run that never started and that no run will carry out (`notRun`, protocol 1.2), a plan run or fix round whose comments ask for no change, found before its agent ran or by the fix agent (`noChangeAsked`, protocol 1.7), or a fix run that stopped in `setup`, before its agent (`setup`, protocol 1.5), which comes with a transient stop |
| `publish` | Makes the agent's work the change, such as a commit on a new branch, or a draft | The change's id and version, or why it could not |
| `replaceChange` | Drops the change and starts a new one from what is current | The new change |
| `updateChange` | Brings the change up to date with the branch it was made on, without an agent: the same change at a new version | The change's id and new version, or why it could not |
| `runChecks` | Runs its checks on a version of the change | Each result, its failure signature, whether it matches a known base failure, and the item about that failure when every failing check matches it |
| `accept` | Accepts the change: a merge, or an accept of a draft | `accepted`, or refused with a kind: `transient`, `waitingForChecks`, `checkFailed`, `behind`, `headMoved`, `conflict`, `notAccepted`, `needsPerson` or `untrusted`; for `checkFailed`, the item about a base failure, as `runChecks` gives it |
| `createParts` | Makes the parts of a split, each blocked by the earlier parts it needs. A revision of a split (protocol 1.6) also names existing parts that a new part needs (`needsItems`), parts to rewrite (`change`) and open parts to close (`drop`). The engine sends a revision when `reviseSplits` is on: it always carries `change` and `drop`, even when both are empty, and a first split carries neither | The parts' ids, and for a revision the dropped parts that the host left open because they have an open change (`kept`) |
| `withdrawChange` | Withdraws the change that a split replaces, such as closing it as superseded | Done |
| `close` | Ends the work item with its outcome | Done, or the refusal the host met (`refused`, protocol 1.10) |
| `cancel` | Stops an action that runs | Done |
| `needPerson` | Tells the people who decide, once, with the reason and what they decide on (`ref`) | Done |
| `show` | Shows, where people read the work, a plan (`plan`), a review (`review`) or the answers the engine gave to a plan's or a round's questions (`answers`). The protocol also allows `round`, `stop` and `notice`, which the engine never asks for | Done |
| `wait` | Sends a `tick` naming the wait at its time | Done |

**One action at a time.** Every action has a `next` field, which the protocol allows to name another action's id or to be null. The engine sets it to null on every action it asks for. So a host carries out each action and sends its result on its own, as an `actionFinished` event.

## Why the engine starts nothing

A `step` answer to a request, a request for changes or a conflict observation may say why it started nothing. It carries `reason` (protocol 1.10), one of the codes below, when it holds no `runAgent` or `runChecks` for a `requested` or `changesRequested` event, or no `runAgent` or `replaceChange` for a `changeObserved` event whose `conflicts` is true. No other answer carries it, so a host that ignores it works as before.

When the reason is `running` or `notStarted`, the answer also carries `waitFor` (protocol 1.10): a copy of the first pending `runAgent` or `runChecks` of the answered state. The engine picks the first code that applies: `duplicate`, `ended`, `reviewOnly`, for a conflict `held`, `conflictsToPerson` or `conflictRoundsUsed`, then `running` or `notStarted`, then the cause of the refusal. `wrongState` is the one for any cause not listed.

| Reason | The engine started nothing because |
| --- | --- |
| `duplicate` | The event's id is one of `recentEvents`. |
| `ended` | The item is final. |
| `reviewOnly` | A review-only item never takes the event: any request but `review` and `retry`, a request for changes, or a conflict. |
| `running` | The item holds an agent run or checks that have started, named by `waitFor`. |
| `notStarted` | The item holds an agent run or checks that no host has started, named by `waitFor`. |
| `openChange` | A plan or go reached an item that has a change. |
| `changeMissing` | A fix, a review or a request for changes reached an item with no change. |
| `otherPlan` | A go names a plan other than the one that waits. |
| `held` | A hold keeps back a start, or a conflict round. |
| `blocked` | A blocker keeps the item from starting. |
| `conflictRoundsUsed` | A conflict found no conflict round left. |
| `conflictsToPerson` | The conflict policy `person` leaves the conflict to a person. |
| `wrongState` | Any other cause, such as a state that takes no such request. |

## Why the engine starts no branch update

The `step` answer to the `actionFinished` of a fix run that stopped in `setup` says why it asked for no update of the branch from its base. It carries `updateWithheld` (protocol 1.10) when the version is observed `behind` its base and the answer holds no `updateChange`. The field is left out when the update starts, when the version is not observed behind, and on every other answer. A merged, empty or stale observation counts as not behind. A host that ignores it works as before.

The engine gives the first reason that applies, in this order:

| `updateWithheld` | The engine started no update because |
| --- | --- |
| `conflicts` | The observation shows a conflict with the base branch. |
| `conflictPolicy` | The conflict policy is `person`, which is `conflicts.auto_resolve` off. |
| `updatesUsedUp` | No update is left under `conflictRounds`. |
| `hold` | A hold is on the item. |
| `ranAgain` | A run again after a transient stop was already used. |
| `noRetry` | `retryWaits` is empty. |

The reason explains one answer and is not kept in the state. A host words it and checks none of it. When the stop also spent the item's budget, the answer carries no reason.
