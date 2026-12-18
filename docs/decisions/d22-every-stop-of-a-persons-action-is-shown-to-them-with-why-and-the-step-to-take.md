# D22. Every stop of a person's action is shown to them, with why and the step to take

Status: **Proposed**

## Context

A person's action passes through several jobs, and GitHub can stop any of them: its rate limit, a
server error, a run it never starts. Some stops ended with nothing the person could see. The job
failed, its log held the reason, and the issue or pull request looked as if NexKit had never seen
the action. One even asked again for an approval the person had already given.

Bugs in NexKit and outages of GitHub will happen. What makes them costly is a person who cannot
tell a stop from a slow run, and does not know whether to wait, act or report it.

## Decision

- **Every action of a person that NexKit takes up ends in something that person sees where they
  acted:** a command, an approval, a confirmation of criteria or an edit of a plan. It sees a run
  that carries the action, a reply, a line on the round's comment or a mention.
- **A stop says what happened and why,** and then either the step that carries the work on, or
  that nothing is needed and when the work goes on by itself.
- **A step that NexKit names works in the item's state,** and NexKit never asks for an action that
  the person already took.
- **A person is mentioned only when they must act.** A stop that ends by itself shows its line in
  place and mentions no one.
- **A test checks it:** the GitHub host's random walks fail when a person's action ends with
  nothing that person can see. A review checklist item does not.
- What each failure shows is in [Failure handling](../failure-handling.md#failure-handling).

## Consequences

- Each new way to stop needs its words and its step, through the one table of its kind, as
  [D21](d21-a-fix-for-one-case-of-a-kind-goes-through-the-kinds-one-mechanism.md) says.
- When GitHub accepts no write at all, as when the App has no API calls left, the job waits for
  the reset where it can, then carries the action on or says why it stopped.
- People read more lines on comments, and fewer job logs.

## Alternatives

- **The reason in the job log only.** It costs nothing to write, but a person must find the run
  and read its log to learn that anything stopped.
- **A mention for every stop.** The person sees each one, but most stops end by themselves, and a
  mention for each teaches people to ignore mentions.
