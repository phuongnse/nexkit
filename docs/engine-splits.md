# Splits of a work item

This page is for people who change what happens when a plan is too large or an agent runs out of time, or who add an event or an action. After reading it, they can find when an item is split and how a split ends.

[The states of a work item](engine-states.md) say what moves an item between states. Each event that leads to a split, and the action that files its parts, are listed in [events and actions](engine-events.md).

## Splits and time-outs

- **A split.** Under `autoWhenClean`, with `splits` on, a plan that is too large is split into all its parts when the item has no change. It is also split when the item has a change and the plan is the one a time-out asked for (`supersede`). A split withdraws the change, so nothing is left with no end. A person's approval of a plan that its split rules refuse, or of a plan for an item with a change, goes on as one change.
- **Refusals.** A split is refused for an item at `splitDepth` levels of parts, which waits for a person. It is also refused for a plan with more than `splitParts` parts, no parts, or a part titled as the item's own title or starting with it, ignoring case, spaces and end punctuation. Each of the last three is planned once more, and a second such plan waits for a person.
- **A plan too large that is not split.** When `splits` is off, or the item has a change and the plan is not the one a time-out asked for, the plan waits for a person (`approval`).
- **A split a writer stated.** A `partEnded` event may carry `stated`, the parts that a writer named for a split made by hand. It moves an item in `new`, `awaitingApproval` or `failed` with no change to `split` with those parts, when the ended part is one of them. The part's end counts at once, and the split ends as *A split's end* says. In any other state, on an item with a change, or when the part is not stated, the field changes nothing. An item that is already `split` keeps its own parts.
- **A split planned again.** With `reviseSplits`, `splits` and `autoWhenClean` on, a `writer` or `decides` person's `commented` or `textChanged` on an item in `split` that waits on its parts moves it to `planning` and runs one plan. The parts stay in the state. A `reader` or `outside` person starts nothing, and with the policy off a split item changes nothing.
- **A change that waits to plan a split again.** While a hold is on, or the parts are still being filed (`createParts` is pending), the change is only recorded in `waitingChange`. It plans once when the hold is released or the `createParts` result arrives. A change that comes during the new plan is gathered into one more plan, or waits for the release under a hold.
- **A part that ends meanwhile.** A part that ends while the item is in `planning`, or in any state other than `split` that is not final, is recorded. The split's end waits until the item is back in `split`.
- **A revised split.** A new plan that is too large and names parts revises the split in one `createParts`. A `split[]` entry is a listed part when its `part` is the id of a listed part (`str(part)`) that no earlier entry named. Any other entry is a new part, with its position in the plan as its key. The action holds only the added parts, each with the earlier added parts it needs (`needs`) and the listed parts it needs (`needsItems`). A revision does not check the first split's depth and repeated titles.
- **What a revision changes and drops.** The action always holds `change`, one entry for each open listed part that the plan marks `changed`, and `drop`, one entry for each open listed part that the plan leaves out. Parts that ended are never in `change` or `drop`, whatever the plan says, and parts that the plan keeps unchanged appear nowhere.
- **A plan that cannot revise.** A plan that is not too large, names no parts, changes nothing, leaves more than `splitParts` parts that are not dropped, or would list more than 10 parts files nothing. The item goes back to `split`, waits on its parts and asks a person with `approval` on the new plan, and no part changes. The same happens to a plan that a hold gathered a change into. If every part ended meanwhile, the split's end applies.
- **The result of a revision.** While the `createParts` is pending, the end of a part that is not listed is not kept, and the split cannot end. The result adds its parts to the list, and the item waits on them. A dropped part that the host kept open (`kept`) and that is still open asks a person once with `splitIncomplete`, naming every such part, with the first as `ref`. A change that waited, with no hold, plans first. A dropped part counts as ended when its `partEnded` arrives.
- **A reopened split.** A reopened item forgets the parts of its earlier split, so its next plan is not taken for a plan of that split.
- **A split's end.** Under `parentEnd` `whenPartAccepted`, a split ends as `accepted` once every part ended and one was accepted. Under `parentEnd` `person`, or when no part was accepted, a person decides (`splitIncomplete`).
- **An agent that runs out of time** in an implement or fix stage asks once for a split when
  `splits` is on, and the state records that it asked. Otherwise, the second time, or at
  `splitDepth` levels of parts, the item goes to `failed` for a person.

  A host says the item above a part already asked, with `splitAsked` in `created`. An item with a
  change asks too, after a fix round, and marks that plan `supersede`. If the plan is too large, the
  split rules apply and `withdrawChange` ends the change. Any other plan goes on as one change. The
  mark is dropped once a fix or implement run starts, or the item is split.
