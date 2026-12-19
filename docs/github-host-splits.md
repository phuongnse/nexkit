# A revised split on GitHub

This page is for people who change how the GitHub host carries out a revised split. After reading it, you know what the host edits, files, closes and leaves alone when the engine revises a split, and what it tells the engine afterwards. [The GitHub host's policies](github-host-policies.md) hold its settings, and [Splits of a work item](engine-splits.md) holds the engine's rules.

## Carry out a revision

When the stored outbox holds a `createParts` that carries `drop`, the step is a `revise` step. The `step` run carries it out as the App, from the job that holds the App's token and runs no agent. The engine decides what to change, add and drop. The host only refuses to touch a part that ended, and keeps a part open when work on it is under way.

- **Changed parts** get the plan's new title and text. Their part marker and any Dependabot part marker stay first, and the agent's text follows through `inert_markers`. A comment on the part says what changed and links the new plan and the writer's change. It holds links and fixed words, never the agent's text. It ends with a `nexkit:part-change` marker. The marker names the parent, the writer, a link to the writer's change, the fields that changed (`title`, `text`) and, below the first level, a chain of changes. It holds nothing else. See [A changed part follows the change](#a-changed-part-follows-the-change).
- **Added parts** are filed as a first split files them: sub-issues with the parent's milestone and labels, blocked by the new parts they need, by the existing parts they name, and by the open issues outside the split that they name as `prerequisites`, after the same checks as a first split.
- **Dropped parts** with no open NexKit pull request and no implement run under way close as not planned, with a comment that says why. One with either stays open, and so does its pull request. A comment says that a person decides.
- **Parts that ended**, merged or closed, and issues that autopilot did not file as parts of the parent, are never edited, reopened, commented on or reverted, even when the engine names them.

The parent gets a record comment that lists the parts changed, added, dropped and kept.

## Only a split autopilot filed is revised

The host sends `reviseSplits` as the configuration gives it, and the engine decides.

When it takes a split that a writer stated with `/nexkit split` (`partEnded` with `stated`), it records `partsStated` in the parent's state and never plans that split again: it has no part that NexKit may rewrite, so a writer's comment leaves it in `split`. A split that the engine made is planned again as the policies say, and so is one whose parts are still being filed. The host reads no sub-issue for this. A stored state of schema version 8 that waits in `split` on its parts counts as stated, since it cannot say who made its split ([versions](engine.md#the-state-document)).

## A writer's change starts the new plan

For a parent with an open part that autopilot filed, `autopilot._assess` goes past its wait on the parts in two cases. The engine already moves the split: its stored state lists parts and is not `split`, or its outbox holds a plan run or a revision (`split_moving`). Or a writer changed the parent after its latest plan (`_writer_changed`). Someone who cannot write now, a bot and the App count for nothing.

The same two reads hold the merge of a part below the parent. `autopilot.split_above` applies them to each issue above a part, nearest first, while each link is a part that autopilot filed, and it stops at the first closed issue, which holds nothing. The part's merge waits as `split_waiting` while any of them holds ([Automatic merge](merges-and-waits.md#automatic-merge)).

Otherwise the parent waits on its parts, and for a person when a revision kept a part open (`split_kept`).

## Tell the engine

Right after it carries a revision out, the host sends the engine the result of its `createParts`: the parts it filed, and in `kept` the dropped parts it left open. A kept part then asks a person at once (`splitIncomplete`). A first split is reported when one of its parts ends. It is also reported when a writer's change to the parent is sent while it is pending, and then it comes first, so that the engine plans the parent again instead of holding the change.

A revision that stopped partway runs again, and the sub-issues it filed before are found by their part marker, not filed twice. The end of a part reports the revision too, when its own report never ran.

## A changed part follows the change

The App's edit of a part is no change of a person. So the host sends the engine a `textChanged` for each part that a revision rewrites, as from the writer whose change led to it, and the part follows the rules for a writer's edit of its text. The part's own run reads the marker comment as the `part-change-<comment id>` source and sends the event.

- With no pull request, the part is planned again with its new text before `/nexkit go`, also when its plan waited for a person. The run comment says "#P changed, so this part changed", names the writer and links the parent's change.
- With an open pull request, the plan's criteria are revised and a fix round carries the change on. The pull request does not merge before that round has.
- A part that the revision did not change gets no marker comment, and starts nothing.

A part that is itself split is planned again in the same way and revises its own split. The change passes down level by level, to the deepest part, and only the changed branch runs. A change spends at most one re-plan for each level of that branch.

The marker holds an optional `chain`: the changes above its parent, top first, each as an issue number and a link. The first level has none. A part's re-plan adds its own step, and its revision writes the chain into the marker of each part it rewrites. So the chain grows by one step for each level.

The chain holds at most 10 steps, the highest `autopilot.max_depth`. Each step names another issue, and each link has no whitespace and none of `<>()[]`. Below the first level, `cause` links the App's comment on the parent.

Below the first level, the run comment of the re-plan names the chain, such as "#5 changed, so part #6 changed, so part #8 changed", and each step links its change. A link that is not on this repository's page is left out, and the line is redacted and opens no marker. The reason of a fix round on a deeper part's pull request names the chain in words. When autopilot's record of a part's re-plan is lost, the parts below it show the first-level wording.

The writer comes from autopilot's record of the parent's re-plan. When the record holds none, it is the newest change of a writer on the parent after its previous plan. When there is none, the part gets no marker and a warning, and follows nothing.

The marker comment starts nothing when someone changed it beyond its checkboxes, when the App did not write it, when the issue is no part that autopilot filed of the parent it names, or when the writer it names can no longer write when the part takes the event. The part's text diff comes from GitHub's edit history of the part, never from the marker.
