# Documentation

This map is for anyone who looks for a doc of NexKit. After it, you know which page to open for
what you want. Each topic has one home, and other docs link to it. What goes in which doc, and how
the docs stay true, is in [writing the docs](writing-docs.md).

## Where to start

| You want to | Start with | Then |
| --- | --- | --- |
| Understand NexKit | The [README](../README.md) | [How it works](how-it-works.md) and the [roadmap](roadmap.md) |
| Set NexKit up on a repository | [Set up a repository](setup.md), or the `setup` skill | The [configuration reference](configuration.md), [The GitHub App](configuration.md#the-github-app) first |
| Find why a run stopped or waits | [Troubleshooting](troubleshooting.md), [When a person is needed](needs-a-person.md) and [When autopilot waits](autopilot-waits.md) | [When a run fails](failure-handling.md#failure-handling) |
| Work on NexKit | [AGENTS.md](../AGENTS.md) | [Architecture](architecture.md), [security](security.md), [Delivery](delivery.md), [testing](testing.md), [writing the docs](writing-docs.md), [the engine](engine.md) and the [roadmap](roadmap.md) |

## Using NexKit

For people who set NexKit up on a repository and work with it there.

| Doc | What it holds | Read it when |
| --- | --- | --- |
| [Set up a repository](setup.md) | What NexKit needs, the setup with the plugin and by hand, the configuration `nexkit init` writes and the supported versions | You set NexKit up on a repository |
| [Commands](commands.md) | Every command, in a comment and on your machine, and which release a local command runs | You want to know what a command does |
| [How it works](how-it-works.md) | Who does what, the jobs of a run and what you see during a run | You want to know what NexKit does on your repository, and why |
| [What NexKit stores](state.md) | The comments, markers and artifacts that keep NexKit's state, how the pull request's state comment fits GitHub's limit, how writers race, and the outcomes a run records | You read a run's marker or `nexkit status --json`, or want to know what an outcome means |
| [Decide what to trust](decide-what-to-trust.md) | The choices that remain with whoever runs NexKit on a repository: approving plans, profiles, logs, protected paths and trusted workflows | You set NexKit up, or approve a plan, and want to know what to trust |
| [Read a run's logs and artifacts](logs-and-artifacts.md) | A run's log, its run summary and tokens, the artifacts each stage keeps and what is redacted from them | You want to see what an agent or a check did in a run, or download its prompt, transcript or check output |
| [Plan, implement, fix and review](stages.md) | What every agent writes, the plan, implement and fix and the review | You want to know what a stage does, what it reads and what it publishes |
| [Plans and rounds that need no change](when-no-change-is-needed.md) | What a plan or an implement round writes when the issue needs no change, and what NexKit does with that finding | You want to know why NexKit closed an issue, or a round changed no file |
| [Change a plan](change-a-plan.md) | Changing a plan before and after `/nexkit go`: comments, edits, `/nexkit fix`, the change check, and what carries a change on | You want NexKit to plan or build something other than its latest plan |
| [Merged and closed work](merged-and-closed-work.md) | What NexKit does after a merge, the branches of closed work it deletes, and an issue or pull request closed while its round runs | A pull request merged or closed, or an issue closed while NexKit worked on it |
| [When the base branch moves](base-branch.md) | What a round does when its base branch moves: merging the new tip, conflicts, failing checks the base branch fixed or the default branch has, and a pull request brought up to date | A pull request conflicts, waits for the default branch, or NexKit merged its base branch into it or closed it |
| [Events that start work](events-that-start-work.md) | The events that start a run without a command, and what each does | You want to know why NexKit closed a parent, merged after an approval, started a conflict round or stopped a round |
| [Work NexKit starts by itself](work-without-a-command.md) | Autopilot's sweeps and steps | You want to know what autopilot does next |
| [When an agent hits a usage limit](usage-limits.md) | The fallback agents, how a paused run resumes after the reset and what its comment shows | An agent stopped at a usage limit, or a run shows ⏸️ |
| [CI runs that NexKit records](ci-on-the-default-branch.md) | The CI runs on the default branch that autopilot records, the `bug` and flaky-run issues it opens for them, and what their reports hold | A CI run on the default branch failed, or autopilot opened a `bug` or `nexkit:flaky` issue for it |
| [Titles of CI issues](ci-issue-titles.md) | How NexKit words the title of an issue for a CI failure, and the title each kind of failure gets | You read or change the title of a `bug` or `nexkit:flaky` issue |
| [Agents and profiles](agents-and-profiles.md) | The agents that run each stage and the profiles that choose them | You choose agents, or want to know which agent a stage uses |
| [When a run fails](failure-handling.md) | What NexKit does for each failure and which failures it retries | You want to know whether NexKit retries a failure, and when |
| [Configuration reference](configuration.md) | Every setting of `.nexkit/config.json`, its default and what it does; the GitHub App; upgrading | You change a setting, or upgrade NexKit |
| [A person's pull request](a-persons-pull-request.md) | What `/nexkit review` does on a pull request that NexKit did not open, and what it leaves alone | You comment `/nexkit review` on a pull request of your own, or want to know why a command is refused there |
| [Your own pull requests](own-pull-requests.md) | Running `/nexkit review` on a pull request of your own, and CI that runs the same checks as NexKit | You open a pull request of your own that NexKit should check |
| [The workflow file](workflow-file.md) | `.github/workflows/nexkit.yml`: the events that start NexKit, the first job, and upgrading its refs | You set up or upgrade the workflow file, or want to know which event starts a run |
| [Checks](checks.md) | The checks of a repository: slow, parallel and sharded checks, result files, evidence from CI runs, skipping work | You set or change a check |
| [Autopilot](autopilot.md) | Turning autopilot on, its scope, order, labels, trust and answers, CI on the default branch, issues from a workflow, `/nexkit trust` | You turn autopilot on or change what it takes |
| [Move an issue on by hand](move-an-issue-on-by-hand.md) | Dispatching `step` to move one issue on by a step | You want autopilot to act on an issue before the next sweep |
| [Dependabot advisories](dependabot-advisories.md) | Turning on the issues that autopilot opens for Dependabot alerts, what they hold, and the permission they need | You want autopilot to open issues for Dependabot alerts |
| [Merges and waits](merges-and-waits.md) | Automatic merge, parent issues, mentions, conflicts with the base branch, usage limits and transient errors | You let NexKit merge, or change how it waits and whom it tells |
| [Troubleshooting](troubleshooting.md) | Setup, commands and runs, agents, and pull requests and merges: what to do when they fail | A run failed or stopped, or setup or a command does not work |
| [When a person is needed](needs-a-person.md) | What each stop where NexKit waits for a person means, and what to do | NexKit mentioned you, or `nexkit status` lists an item under *Needs a person* |
| [When a plan needs a person](needs-a-person-plans.md) | What each stop of a plan means, such as a plan that is too large again, a change in protected paths, a failed triage or a profile that no longer exists, and what to do | NexKit mentioned you about a plan, or `nexkit status` lists a plan under *Needs a person* |
| [When a run's result needs a person](needs-a-person-runs.md) | What each stop of a run's result means, such as a failed publish, a question without a recommended option, a run that kept stopping on a transient error, a checklist item that waits for a decision or a review that gave no answer, and what to do | NexKit mentioned you about a run's result, or `nexkit status` lists it under *Needs a person* |
| [When a round of a pull request stops](needs-a-person-rounds.md) | What each stop of a round means, such as no automatic fix rounds left, conflict rounds used up, a manual merge, a round that ran out of time again or a run that misses a cache, and what to do | NexKit mentioned you about a round, or `nexkit status` lists a round under *Needs a person* |
| [When autopilot waits](autopilot-waits.md) | Why autopilot leaves an issue, a parent or a CI issue waiting, and what unblocks it | Autopilot is on and an issue does not move, or `nexkit status` shows it as `waits` or `held` |
| [Security](security.md) | What NexKit trusts, and for each input it does not, what an attacker could reach, the rule that contains it and the tests that check it | You decide how far to trust an input, or change a job, a token or a secret |

The plugin's skills, under `skills/`, carry out these tasks step by step: `setup` sets NexKit up,
`request` writes issues for it, and `status` says what NexKit is doing.

## Working on NexKit

For people, and agents, who change NexKit itself.

| Doc | What it holds | Read it when |
| --- | --- | --- |
| [Architecture](architecture.md) | How NexKit is built: the package and its modules, the workflows and their jobs, tokens and secrets, state, the engine and its hosts, and the plugin | You change a module, a job, or what a job holds |
| [The engine](engine.md) | The engine's words, its parts and how a host runs it, its calls, the state document, the sweep, conformance, versions and `serve`'s refusals | You build a host, or change a decision of the loop or the protocol |
| [The prompt call](engine-prompt.md) | What a host fetches for each stage, the host's words and workspace texts, a prompt's limits, policies and answer | You build how a host runs agents, or change a prompt's inputs, words or texts |
| [A host's duties](engine-duties.md) | How a host sends events and carries out actions that arrive more than once: event ids, cursors, observations, lost work, the outbox and `actionStarted` | You build how a host takes events and carries out actions, or change how the engine takes repeats |
| [The states of a work item](engine-states.md) | The states of a work item and what moves it between them, attention, holds and waits | You change what happens next to a work item, or add an event or action |
| [Rounds and their count](engine-rounds.md) | Which rounds count toward `fixRounds`, when a fix round waits, and when it diagnoses a repeated failure | You change how rounds count, or add a round |
| [Splits of a work item](engine-splits.md) | When a plan is split into parts, what refuses a split, how a split ends and what happens when an agent runs out of time | You change how an item is split or what a time-out leads to |
| [Events and actions](engine-events.md) | The events a host sends the engine and the actions the engine asks for, with their results | You add an event or action, or build how a host sends events and carries out actions |
| [Runners, policies and hosts](engine-hosts.md) | The runners and their contract, the policies a host decides, and what a host gives the engine, with an application as example | You change a runner, a policy or what a host does |
| [The GitHub host](github-host.md) | How an item's runs take and store events on GitHub, and how the host stores the engine's answers | You change `nexkit/host.py` or a job of the GitHub host |
| [The GitHub host's policies and settings](github-host-policies.md) | The policy and setting that the GitHub host gives the engine for each decision a host makes | You change a setting of the GitHub host, or read what GitHub decides for the engine |
| [The engine's words on GitHub](github-host-words.md) | Which GitHub object each word of the engine stands for, such as a work item, a change, the state, events and actions | You read what an engine word means on GitHub, or change how the host maps it |
| [A revised split on GitHub](github-host-splits.md) | How the GitHub host rewrites, files, closes and keeps the parts of a split that the engine revises, and tells the engine | You change how the host carries out a revised split |
| [GitHub's runner and what it observes](github-host-runner.md) | How GitHub runs a stage's agent, and which facts only GitHub shows that the host checks itself or sends to the engine | You change the agent job or what the host sends from GitHub |
| [Roadmap](roadmap.md) | NexKit's features, one milestone each, done and under way | You need a feature's milestone or the work under way |
| [Delivery](delivery.md) | Which issue a session takes, pull requests, labels and milestones, NexKit on this repository, changing a rule, and releases | You take an issue, open a pull request, change a rule or prepare a release |
| [Testing](testing.md) | Which check covers what, the rules for tests, exceptions to a check and the smoke test | You add a test, or change what a check covers |
| [Decisions](decisions.md) | The choices behind NexKit's rules, each with its reasons, one file per decision, listed in the index | You change a rule, or make a choice that is costly to undo |
| [Writing the docs](writing-docs.md) | What goes in which doc, decisions, style, structure, and how the docs stay correct | You write or change any doc |
