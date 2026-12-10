# D19. Outside text is untrusted, and a ticked checkbox keeps a comment NexKit's

Status: **Proposed**

## Context

Agent output, comments and CI output come from people and programs that NexKit does not control.
Such text can carry secrets, steer an agent, or imitate a record that NexKit wrote.

A person who ticks a task-list checkbox in a comment of the App, such as a plan's acceptance
criteria, makes GitHub edit that comment as them. If every edit voided the comment, a tick would
stop the item that the comment belongs to.

## Decision

- NexKit checks each agent result against its stage's schema before it publishes anything.
- Everything that a session prints or stores passes through `nexkit/redact.py`. Tool output is
  printed with workflow commands stopped.
- NexKit reads one of its markers only in an App comment that no one else changed beyond the state
  of its task-list checkboxes, and only where NexKit writes it. Where agent text stands next to a
  marker that NexKit writes, NexKit writes `<!-- nexkit:` in it as `‹!-- nexkit:`, so it cannot
  open one.
- A change counts as only a checkbox when each revision in the comment's GitHub edit history equals
  the one before it, once the box at the start of each list item and the line endings are
  ignored. A revision whose text GitHub does not show counts as a change.
- Discussion and review feedback count only from collaborators.

The detail is in [Agent output](../security.md#agent-output),
[Comments and markers](../security.md#comments-and-markers),
[People without write access](../security.md#people-without-write-access) and
[What is redacted](../logs-and-artifacts.md#what-is-redacted).

## Consequences

- Text in a comment or an agent's output cannot change NexKit's behaviour by imitating its record.
- A person can tick and clear checkboxes in NexKit's comments without stopping the item. A marker is
  a fixed string or base64 on one line, so toggling a box cannot form or change one.
- NexKit reads the text of each revision of a comment that someone other than the App edited, which
  costs one more request for such a comment.
- Redaction is best effort. It cannot know every secret, so real secrets must stay out of the
  agent's environment.
- On a public repository, the logs and artifacts are open to anyone signed in to GitHub, as [What is redacted](../logs-and-artifacts.md#what-is-redacted) explains.

## Alternatives

- Trust agent output as written. It is simpler, but a session could then publish a forged plan or
  approval.
- A digest that the App writes into the comment. The editor who ticks a box could rewrite the digest
  too, so only GitHub's own history shows the text the App wrote.
- Keep every edit as voiding the comment. It is the safest rule, but a tick of a checkbox then stops
  the item and needs a person to carry it on.
