# Decide what to trust

This page is for people who run NexKit on a repository. After it, you know which trust choices are yours.

## Decide what to trust

This section lists the choices that remain with whoever runs NexKit on a repository. What NexKit trusts is in [Security](security.md).

- Treat `/nexkit go` like running a script that the issue describes. Approve plans only for issues whose content you trust, since the implement session can read the secrets its job holds (see [What the rules do not stop](security.md#what-the-rules-do-not-stop)).
- With [profiles](configuration.md#profiles), an issue's text can steer triage towards a more expensive profile. Requests in the issue do not count as a person's request, and the plan comment shows the profile before anyone comments `/nexkit go`.
- Logs and artifacts can show anything the agent saw, and redaction is best-effort (see [What is redacted](logs-and-artifacts.md#what-is-redacted)). On a public repository, treat them as public, and consider `transcript` and `log.tool_output` ([Logs and transcripts](configuration.md#logs-and-transcripts)).
- Add to `protected_paths` the paths that no agent may change, beyond `.github/` and `.nexkit/`, which are required (see the [configuration reference](configuration.md)).
- List in `autopilot.trusted_workflows` only workflows whose output you would act on unread (see [Issues from a workflow](autopilot.md#issues-from-a-workflow)). Vouch for any other issue that autopilot should take with [`/nexkit trust`](autopilot.md#vouching-for-an-issue).

The reasons are in [D19](decisions/d19-outside-text-is-untrusted-and-a-ticked-checkbox-keeps-a-comment-nexkits.md) and [D5](decisions/d5-agents-cannot-change-the-pipeline.md).
