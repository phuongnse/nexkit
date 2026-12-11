# Splits of a work item

This page is for people who change what happens when a plan is too large or an agent runs out of time, or who add an event or an action. After reading it, they can find when an item is split and how a split ends.

[The states of a work item](engine-states.md) say what moves an item between states. Each event that leads to a split, and the action that files its parts, are listed in [events and actions](engine-events.md).

## Splits and time-outs

- **A split.** Under `autoWhenClean`, with `splits` on, a plan that is too large is split into all its parts when the item has no change. It is also split when the item has a change and the plan is the one a time-out asked for (`supersede`). A split withdraws the change, so nothing is left with no end. A person's approval of a plan that its split rules refuse, or of a plan for an item with a change, goes on as one change.
- **Refusals.** A split is refused for an item at `splitDepth` levels of parts, which waits for a person. It is also refused for a plan with more than `splitParts` parts, no parts, or a part titled as the item's own title or starting with it, ignoring case, spaces and end punctuation. Each of the last three is planned once more, and a second such plan waits for a person.
- **A plan too large that is not split.** When `splits` is off, or the item has a change and the plan is not the one a time-out asked for, the plan waits for a person (`approval`).
- **A split a writer stated.** A `partEnded` event may carry `stated`, the parts that a writer named for a split made by hand. It moves an item in `new`, `awaitingApproval` or `failed` with no change to `split` with those parts, when the ended part is one of them. The part's end counts at once, and the split ends as *A split's end* says. In any other state, on an item with a change, or when the part is not stated, the field changes nothing. An item that is already `split` keeps its own parts.
- **A split's end.** Under `parentEnd` `whenPartAccepted`, a split ends as `accepted` once every part ended and one was accepted. Under `parentEnd` `person`, or when no part was accepted, a person decides (`splitIncomplete`).
- **An agent that runs out of time** in an implement or fix stage asks once for a split when
  `splits` is on, and the state records that it asked. Otherwise, the second time, or at
  `splitDepth` levels of parts, the item goes to `failed` for a person.

  A host says the item above a part already asked, with `splitAsked` in `created`. An item with a
  change asks too, after a fix round, and marks that plan `supersede`. If the plan is too large, the
  split rules apply and `withdrawChange` ends the change. Any other plan goes on as one change. The
  mark is dropped once a fix or implement run starts, or the item is split.
