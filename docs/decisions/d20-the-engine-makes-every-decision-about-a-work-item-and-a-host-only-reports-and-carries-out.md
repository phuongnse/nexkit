# D20. The engine makes every decision about a work item, and a host only reports and carries out

Status: **Proposed**

## Context

The same loop runs wherever an agent changes something for a person: a plan, a change, checks, a
review and an accept. Two copies of that loop would drift apart, and each fix would have to be
made twice.

D10 split that loop into an engine that decides what happens next to a work item and hosts that
decide where the work lives and how each step is carried out. The GitHub host read the second half
widely. Beside the engine's state it kept a second model of each item: counts of its own, outcomes
in its run comments that it chose the next step from, and a record of the commands autopilot
started. It also acted on engine answers it never stored, called the engine with policies changed
to steer the answer, and derived from the stored state the reason it told a person. Where the two
models disagreed, an item stopped with nothing running, or a person was told a step that did not
clear the wait. A second host, inside an application, would have had to copy each of these
decisions.

## Decision

- **The engine decides everything about a work item's next step.** That covers whether a round or
  a run starts, starts again or waits, every budget and count, every wait and its end, and the
  reason a person is told.
- **A host decides where the work lives and how an action is carried out on its platform.** It
  stores the work, reports what it sees as events and results, carries out the actions the engine
  emitted, by their ids, and tells people. What it sees includes closes, holds, lost and cancelled
  runs, limits and conflicts.
- **A host keeps no state of an item besides the engine's.** It keeps no counts of its own, decides
  on no outcome it wrote itself, acts on no answer it did not store, and sends no policy changed to
  steer an answer. It words the engine's reasons in its own words and derives none from the stored
  state. Its comments other than the stored state are for people to read.
- The engine's answers follow the JSON Schemas of its protocol, and conformance cases check them.

The detail is in [The engine: Why](../engine.md#why) and
[The engine and its hosts](../architecture.md#the-engine-and-its-hosts).

## Consequences

- A rule of the loop is changed once, and every host follows it.
- A host must send the events that the engine needs. What exists only on its platform reaches the
  engine as an event or a result. A fact that no event carries yet is a new event or result in the
  protocol, not a check in the host.
- A bug in what happens next to an item is fixed in the engine, even when it shows on one host.
- The GitHub host still holds decisions that this rules out. The milestone *The host only carries
  out* on the [roadmap](../roadmap.md) moves them into the engine, and until it ends a host change
  adds no new one.
- Each new host needs its own tests of how it carries out the engine's answers.

## Alternatives

- **Each host has its own loop.** Each host then fits its platform exactly, but the loops drift
  apart.
- **The host keeps gates around the engine's answers.** This was how the GitHub host read D10: a
  fix could land where the bug showed, often in a few lines. But the host's second model of each
  item drifts from the engine's, every gate must be copied into every other host, and the engine's
  conformance cases and random walks never check the gates.
