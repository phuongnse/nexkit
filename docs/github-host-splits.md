# A revised split on GitHub

This page is for people who change how the GitHub host carries out a revised split. After reading it, you know what the host edits, files, closes and leaves alone when the engine revises a split, and what it tells the engine afterwards. [The GitHub host](github-host.md) holds its policies, and [Splits of a work item](engine-splits.md) holds the engine's rules.

## Carry out a revision

When the stored outbox holds a `createParts` that carries `drop`, the step is a `revise` step. The `step` run carries it out as the App, from the job that holds the App's token and runs no agent. The engine decides what to change, add and drop. The host only refuses to touch a part that ended, and keeps a part open when work on it is under way.

- **Changed parts** get the plan's new title and text. Their part marker and any Dependabot part marker stay first, and the agent's text follows through `inert_markers`. A comment on the part says what changed and links the new plan and the writer's change behind it. It holds links and fixed words, never the agent's text.
- **Added parts** are filed as a first split files them: sub-issues with the parent's milestone and labels, blocked by the new parts they need and by the existing parts they name.
- **Dropped parts** with no open NexKit pull request and no implement run under way close as not planned, with a comment that says why. One with either stays open, and so does its pull request. A comment says that a person decides.
- **Parts that ended**, merged or closed, and issues that autopilot did not file as parts of the parent, are never edited, reopened, commented on or reverted, even when the engine names them.

The parent gets a record comment that lists the parts changed, added, dropped and kept.

## Only a split autopilot filed is revised

With `reviseSplits` on, the host turns it off, before it asks the engine, for a parent whose stored state lists parts and none of whose sub-issues, open or closed, carries autopilot's part marker. A split made by hand with `/nexkit split` is such a parent: it has no part that NexKit may rewrite, so a writer's comment leaves it in `split`. A split that autopilot filed gets the policies as they are, and so does one whose parts are still being filed.

## A writer's change starts the new plan

For a parent with an open part that autopilot filed, `autopilot._assess` goes past its wait on the parts in two cases. The engine already moves the split: its stored state lists parts and is not `split`, or its outbox holds a plan run or a revision (`split_moving`). Or a writer changed the parent after its latest plan (`_writer_changed`). Someone who cannot write now, a bot and the App count for nothing.

The same two reads hold the merge of a part below the parent. `autopilot.split_above` applies them to each issue above a part, nearest first, while each link is a part that autopilot filed. The part's merge waits as `split_waiting` while any of them holds ([Automatic merge](merges-and-waits.md#automatic-merge)).

Otherwise the parent waits on its parts, and for a person when a revision kept a part open (`split_kept`).

## Tell the engine

Right after it carries a revision out, the host sends the engine the result of its `createParts`: the parts it filed, and in `kept` the dropped parts it left open. A kept part then asks a person at once (`splitIncomplete`). A first split is reported when one of its parts ends. It is also reported when a writer's change to the parent is sent while it is pending, and then it comes first, so that the engine plans the parent again instead of holding the change.

A revision that stopped partway runs again, and the sub-issues it filed before are found by their part marker, not filed twice. The end of a part reports the revision too, when its own report never ran. The App's edits of a part are no change of a person, so they start no re-plan.
