# GitHub's runner and what it observes

This page is for people who change the agent job or what the GitHub host sends the engine from GitHub. After reading it, you know how GitHub runs a stage's agent and which facts only GitHub shows. [The GitHub host](github-host.md) holds how an item's runs take and store events, and [its policies and settings](github-host-policies.md) hold what it decides.

## GitHub's runner

`nexkit agent` builds each stage's action from the configuration with `agent.action_for`, and
`agent.run_action` runs it. The agent job runs `nexkit agent` for the plan, implement and fix stages.
The review job runs it for the review stage.

Before any agent starts, `agent.run_action` refuses an action that does not fit the protocol, or that
names another agent, model, effort or access than the configuration gives the stage. The engine's
`runAgent` names those values because the host fills the `agents` policy from the configuration,
with the profile of the item's latest plan. For the plan stage they are null when there are
profiles, since triage chooses the profile in the plan's run.

Triage runs first, inside the plan's run, and only when the configuration has profiles. Triage saves
its `run.json` in `out/triage/`, and no `result.json` is saved there. Its result goes into the plan's
`result.json` under `triage`. Every other stage saves its `run.json` in `out/`, beside the stage's
`result.json`.

The runner is Claude Code, behind the `Runtime` and `Provider` classes in `nexkit/runtimes/`. Its
session and change version are null: the publish job makes the commit, and nothing asks the same
session again.

## What the GitHub host observes

Only GitHub shows these facts. The host checks some of them itself, and it sends the rest to the
engine, which decides from them.

The host checks these facts itself. Except for unfiled parts, it replies before the engine is asked,
so the stored state never hears the command:

- A pull request from a fork.
- A command other than `/nexkit review` on a person's own pull request.
- An unknown command.
- A person's command on a pull request while its implement round still runs.
- Parts that were never filed as sub-issues. After the engine answers a part's end, the host keeps
  the parent open with a note for a person.

The host sends these facts to the engine, as events or results:

- The reset that a usage limit gives.
- Lost runs, as `actionLost`. The count of losses is the stored one.
- A hold label, as `held`.
- A writer's vouch, as a `requested` event for `trust`.
- An edit after a vouch, as an `untrusted` result.
- Whether a pull request conflicts, is behind or is acceptable, which [the table of the GitHub host's page](github-host-words.md#the-engines-words-on-github) reads from GitHub's state.

[D20](decisions/d20-the-engine-makes-every-decision-about-a-work-item-and-a-host-only-reports-and-carries-out.md) is still Proposed. It expects a decision that a host still holds to move into the engine later.
