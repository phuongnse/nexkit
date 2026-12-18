# D18. Every change to the state document raises its schema version

Status: **Proposed**

## Context

A host stores the state document for as long as its item lives. A change to the document's shape
meets documents that were stored before it, and a host cannot tell a document that is merely old
from one that is broken.

## Decision

- Every change to the state document raises its `schemaVersion`. The change that raises it adds
  a step from the version before, which the engine runs on a stored document before it checks it,
  and keeps the schema of the version it leaves, which a host checks a stored document of that
  version against.
- The engine and a host read a document of an earlier version only through the steps from it to
  the current one. A document of a version that no step leads from, or of a later version, is
  refused, so a rolled-back engine never guesses.
- `tests/golden/state/v<N>/` keeps a document of each state for each schema version, and a test
  steps each one, so a change that refuses a stored document fails. When the copy in
  `tests/golden/protocol/` holds the current state schema version, a test also refuses a change to
  the state schema that keeps that version.
- A stored document that the schema refuses stops the item for a person. A host never builds the
  item's state again over it.

The detail is in [Versions](../engine.md#versions) and [State](../state.md#state).

## Consequences

- Each change to the state document carries a step, the schema of the version it leaves and
  goldens for that version.
- A stored item of a version that a step leads from moves on to the current version, and none of
  what it held is lost.
- A change that raises the state schema version leaves the state schema out of the freeze test
  until a release writes the copy at that version. A change that keeps that version and fits every
  golden, such as a new optional field, passes the tests until then, so its review has to catch it.
- A comment whose document is broken needs a person, who deletes it. The next run then stores the
  item's state again, as for an item with no state comment. An edit by hand cannot repair it: a
  state comment that someone other than the App changed is ignored, and the item keeps waiting
  for a person ([troubleshooting](../needs-a-person.md#a-comment-of-nexkit-was-changed-by-someone-else)).

## Alternatives

- **A change in place, with the state built again for a document that no longer fits.** A host
  would replace the stored document with a new one, which loses what the stored state held, such as
  its waits, its rounds and its cursor.
- **A tolerance for each old shape in the reader.** The reader keeps every field that was ever
  removed or renamed, and the schema no longer says what a document holds.
