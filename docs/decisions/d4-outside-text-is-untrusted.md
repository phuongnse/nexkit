# D4. Outside text is untrusted

Status: **Agreed**

## Context

Agent output, comments and CI output come from people and programs that NexKit does not control.
Such text can carry secrets, steer an agent, or imitate a record that NexKit wrote.

## Decision

- NexKit checks each agent result against its stage's schema before it publishes anything.
- Everything that a session prints or stores passes through `nexkit/redact.py`. Tool output is
  printed with workflow commands stopped.
- NexKit reads one of its markers only in an App comment that no one else changed, and only where
  NexKit writes it. Where agent text stands next to a marker that NexKit writes, NexKit writes
  `<!-- nexkit:` in it as `‹!-- nexkit:`, so it cannot open one.
- Discussion and review feedback count only from collaborators.

The detail is in [Agent output](../security.md#agent-output),
[Comments and markers](../security.md#comments-and-markers),
[People without write access](../security.md#people-without-write-access) and
[What is redacted](../logs-and-artifacts.md#what-is-redacted).

## Consequences

- Text in a comment or an agent's output cannot change NexKit's behaviour by imitating its record.
- Redaction is best effort. It cannot know every secret, so real secrets must stay out of the
  agent's environment.
- On a public repository, the logs and artifacts are open to anyone signed in to GitHub, as [What is redacted](../logs-and-artifacts.md#what-is-redacted) explains.

## Alternatives

- Trust agent output as written. It is simpler, but a session could then publish a forged plan or
  approval.
