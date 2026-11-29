# D18. Every change to the state document raises its schema version

Status: **Proposed**

## Context

A host stores the state document for as long as its item lives. A change to the document's shape
meets documents that were stored before it, and a host cannot tell a document that is merely old
from one that is broken.

## Decision

- Every change to the state document raises its `schemaVersion`, with a step from the version
  before that the engine runs on a stored document before it answers.
- `tests/golden/state/v<N>/` keeps a document of each state for each schema version, and a test
  steps each one.
- A stored document that the schema refuses stops the item for a person. A host never builds the
  item's state again over it.
- The engine refuses a document of a later schema version, so a rolled-back engine never guesses.

The detail is in [Versions](../engine.md#versions) and [State](../how-it-works.md#state).

## Consequences

- Each change to the state document carries a step and goldens for the version it leaves.
- A stored item always moves on to the current version, and none of what it held is lost.
- A comment whose document is broken needs a person, who deletes it. The next run then stores the
  item's state again, as for an item with no state comment. An edit by hand cannot repair it: a
  state comment that someone other than the App changed counts for nothing, and the item keeps
  waiting for a person ([troubleshooting](../troubleshooting.md#a-comment-of-nexkit-was-changed-by-someone-else)).

## Alternatives

- **A change in place, with the state built again for a document that no longer fits.** A host
  would replace the stored document with a new one, which loses what the stored state held, such as
  its waits, its rounds and its cursor.
- **A tolerance for each old shape in the reader.** The reader keeps every field that was ever
  removed or renamed, and the schema no longer says what a document holds.
