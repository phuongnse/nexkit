# GitHub's runner and what it observes

This page is for people who change the agent job or what the GitHub host sends the engine from GitHub. After reading it, you know how GitHub runs a stage's agent and which facts only GitHub shows. [The GitHub host](github-host.md) holds how an item's runs take and store events, and [its policies and settings](github-host-policies.md) hold what it decides.

## GitHub's runner

The agent job builds each stage's action from the configuration with `agent.action_for`, and
`agent.run_action` runs it. Before any agent starts, it refuses an action that does not fit the
protocol, or that names another agent, model, effort or access than the configuration gives the
stage. The engine's `runAgent` names those values because the host fills the `agents` policy from
the configuration, with the profile of the item's latest plan. For the plan stage they are null when
there are profiles, since triage chooses the profile in the plan job.

The runner is Claude Code, behind the `Runtime` and `Provider` classes in `nexkit/runtimes/`. It
saves its result as `run.json`, beside the stage's `result.json`. Its session and change version are
null: the publish job makes the commit, and nothing asks the same session again.

## What the GitHub host observes

Only GitHub shows these facts, so the host gives them to the engine as they are, and the engine decides from them.

- Which reset a usage limit gives, and what counts as a lost run. The count of losses is the stored one.
- Whether a pull request conflicts, is behind or is acceptable, which [the table of the GitHub host's page](github-host-words.md#the-engines-words-on-github) reads from GitHub's state.
- A hold label, a fork, a writer's vouch, an edit after a vouch, a person's own pull request and an unknown command.
- Parts that were never filed as sub-issues, and an implement round that still runs.
