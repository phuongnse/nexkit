# Architecture

This page is for the people and agents who change NexKit's code or workflows. After it, you know
which module, job, token or part of the engine a change touches. To learn what NexKit does on a
repository, read [How it works](how-it-works.md) first.

A *job* is one unit of a GitHub Actions workflow. The *App* is the GitHub App that a repository
installs for NexKit, and the pipeline writes on GitHub only as the App.

## The package

The package `nexkit/` holds everything NexKit runs, uses the Python standard library only and needs
Python 3.12 or later, for the reasons in [D8](decisions/d8-standard-library-only.md).
`cli/nexkit` runs every command, those a person runs and those of each pipeline job.
`cli/nexkit-engine` runs the engine's calls as a program that reads JSON on standard input. They
are not in `bin/`, since the repository is also the plugin, and claude.ai refuses a plugin with
files in its `bin/` folder.

| Module | Purpose |
|---|---|
| `__init__.py` | Version and pins |
| `__main__.py` | Runs `cli.py`, so that `python3 -m nexkit` works |
| `cli.py` | Every command, local and pipeline |
| `route.py` | `route`: event → action, authorization, `verified_sha` |
| `context.py`, `evidence.py`, `agent.py` | `agent` and `review`: the fetched inputs, the prompt request, CI evidence, agent run, patch |
| `publish.py` | `publish`: plan comment, commit, push, pull request, and the store of a round's results in the item's state |
| `checks.py`, `cache.py` | Setup and checks; the keys of cache restore |
| `report.py` | `report`: statuses, reviews, run and state comments, and what happens next |
| `state.py` | Pipeline state, kept in comments that the App writes |
| `progress.py` | Each run in its own comment, posted where the run started |
| `refusal.py` | Why GitHub refused a merge, and what a person does about it |
| `item_state.py` | Work items' state documents, in App comments, with the cursor of what the host took |
| `host.py`, `program.py` | The GitHub host's calls of the engine's `step` and `sweep`, and its taking of an item's events from their sources; the client that runs the engine program for them and for the agent step's `prompt` |
| `maintain.py`, `usage.py`, `autopilot.py` | Work after other events; runs paused at a usage limit; autopilot sweeps |
| `sweepreads.py` | The `maintain` sweep's saved reads: it finds the newest `nexkit-sweep-reads` artifact, loads it only when its run ran no repository code, and saves the sweep's reads |
| `dispatches.py` | The one sender of every dispatch of NexKit's own workflow: its table of kinds, the record of the runs it sent, and the dispatches of other workflows left outside it. Its `watch` checks the sweeps, `step` runs and waiting runs that a job sent, and sends a run that GitHub never started once more. `SECOND_LOSS` says what follows a second loss, and a sweep's step lost twice makes its issue wait for a person |
| `pauses.py` | The table of limit waits, keyed by a wait's `for`, and the texts that show them |
| `config.py`, `globs.py`, `scaffold.py`, `app.py` | Config schema and path globs; `nexkit init` and `doctor`; the GitHub App |
| `status.py`, `snapshot.py`, `pin.py`, `github.py`, `gitutil.py` | `nexkit status` and its batched reads; the pinned release; REST, GraphQL and git helpers |
| `schema.py`, `redact.py`, `runlog.py`, `textutil.py` | Result validation, secret removal, run log; the text limits and shortening that the host and the engine share |
| `change_check.py` | The change check of a fix round or a re-plan on writers' plain comments: its prompt, its result schema and its call, with no tools |
| `runtimes/` | Everything specific to one CLI or provider |
| `protocol/` | The engine's protocol as JSON Schemas, with examples; `size.py` bounds its state document; `keys.py` converts keys between the protocol's camelCase and snake_case; `stages.py` holds each stage's run state, access, inputs and diff limit |
| `engine/` | The engine: its calls in `__init__.py`, which defines them and sends each request to its call; states and moves in `machine.py`, which builds `Step` from one module for each concern: `plumbing.py` (steps every rule uses), `events.py` (the events that start or steer work), `plans.py` (plans, answers and splits), `rounds.py` (rounds, checks and reviews), `accepts.py` (accepts and conflicts with the base branch) and `again.py` (lost actions and runs again), with the constants and plain functions they share in `common.py`; prompts in `prompt.py` and `prompts/`; `sweep.py` (starts); `cli.py` and `__main__.py` (`nexkit-engine`) and `serve.py` |
| `templates/` | The caller workflow that `nexkit init` installs in a repository |

`github.py` remembers the ETag and body of each read for the life of one command, and asks again
with `If-None-Match`, so that an unchanged answer comes back as `304 Not Modified`, which GitHub
leaves out of the rate limit. A write through the client makes it forget everything it remembered,
except that a workflow dispatch forgets only what it read under `actions/`.

A GraphQL query is a read that is never remembered, apart from the two that name who edited a
NexKit comment or an issue. Their answers are kept while the `updated_at` of the comment or issue,
from a REST answer, is unchanged, so a changed item asks again by itself. Each pipeline command
ends with one log line of the calls it spent, those answered `304` and what each rate limit has
left. The local commands print none.

`save_reads` writes what a command read, with each answer's ETag and body and the editors answers
it used, to a file. `load_reads` in a later command makes those reads conditional, so that
unchanged ones cost no charged call. The file holds only this repository's reads that the command
made, so closed items drop out.

The file leaves out collaborator roles, branch protection, rulesets, Dependabot alerts and the
installation, and `load_reads` drops them from a file too. A file that is missing, broken, of
another version, repository or API host loads nothing. Loading trusts the file: the caller checks
where it came from.

In the `maintain` job, a sweep loads the file that the previous sweep saved, when that sweep's run
passes the check in [Repository code and CI](security.md#repository-code-and-ci), and saves its own
to the path in `NEXKIT_SWEEP_READS`, also when it fails. The job's last step uploads that file as
the `nexkit-sweep-reads` artifact, with no token, and a failed upload never fails the sweep. No
other job loads, saves or uploads the reads, and the alerts client never saves.

A second line lists the calls that GitHub charged by kind of request, and leaves out the `304`
answers. A kind is the method and the path, with numbers, shas, refs, the workflow file, file
paths and logins replaced, as in `GET issues/{n}/comments`. A GraphQL query is `POST graphql`,
with its operation name when it has one. A command that spent no charged call prints no such line.

`scripts/` holds the scripts that maintain NexKit itself:

| Script | Purpose |
|---|---|
| `smoke.py` | The smoke test: every agent stage and the change check against a real agent runtime |
| `agent_version.py` | Shows or updates the pin of each agent runtime, for `update-agents.yml` |
| `image_digest.py` | Shows or updates the pin of the image's base, for `update-image.yml` |
| `release_notes.py` | Prints a version's release notes, read with `--at` at a commit, or with `--missing` the commits on `main` that neither its changelog entry nor the entry's *Left out* comment cites |
| `docs_audit.py` | The docs audit: reads the docs against the code and turns findings into issues |
| `conformance.py` | Writes the engine's conformance suite as one file, and plays it against an engine |
| `protocol_freeze.py` | Copies the protocol's schemas to `tests/golden/protocol/`, for a test |
| `lint.sh` | ruff and actionlint at their pins |

`tests/` holds the checks that [Testing](testing.md) describes.

Two composite actions handle the caches that `cache` in `.nexkit/config.json` names, and
`cache.py` gives both the same keys. [`restore-caches/action.yml`](../.github/actions/restore-caches/action.yml)
only restores them, in the agent and verify jobs, and never saves. [`cache/action.yml`](../cache/action.yml)
is the action that a repository's own workflow uses to save them on the base branch, as
[Caches](configuration.md#caches) says.

[`fetch-history/action.yml`](../.github/actions/fetch-history/action.yml) completes the history of
a shallow checkout and fetches the base branch, with no other branch and no tag, in the `publish`,
`shards`, `verify` and `review` jobs and a fix round's `agent` job. Those jobs read only the commit
they checked out, its history and the base branch.

## The workflows and their jobs

Each repository that uses NexKit runs one caller workflow, `nexkit/templates/workflow.yml`, which
`nexkit init` installs as `.github/workflows/nexkit.yml`. Its `item` job names the work item that
an event belongs to: an issue with its NexKit pull request, or a person's pull request. Its one
step, the action [`item`](../item/action.yml), runs NexKit's code from its own copy, with no App
key and no checkout. It reads numbers and branch names. Its
`nexkit` job calls [`pipeline.yml`](../.github/workflows/pipeline.yml), NexKit's reusable workflow,
in a concurrency group of the item, so one run at a time works on each item, as [One run at a
time](how-it-works.md#one-run-at-a-time) says.

`pipeline.yml` runs the jobs of one run, except `agent` and `review`, which run in two workflows
of their own, `pipeline-agent.yml` and `pipeline-review.yml`. A job that reads a secret by a name
known only at run time gets every secret on its runner, so `pipeline.yml` reads the agents' secrets
in its call to those two workflows, off the runner, and passes them as numbered slots.

```mermaid
flowchart LR
    route --> agent --> publish --> shards --> verify --> combine --> review --> report --> finish
    route --> maintain
```

Each arrow means that the job after it waits for the job before it. `report` also waits for every
job before it, and `finish` runs only when `report` did not finish. `maintain` is not part of a
round: it waits for `route` only and runs for the events and commands that `route` sends to it.

With
`parallel_checks`, one `verify` job runs for each check job, all at once. Jobs that do not apply to
a command are skipped. `route` also takes the item's waiting events from their sources
(`host.take`) at the start of each run in the item's group, so every job waits for that. It adds
👀 to a collaborator's comment, new or edited, whose answer changed the state or joined a change
that waits for a round. The sweep's step run does the same, and a preview adds none.
[One run, ten jobs](how-it-works.md#one-run-ten-jobs) says what each job does and lists
every trigger of `maintain`.

Before `report` sends the end of a pull request's round, it also takes the writers' comments and
edits from while the round ran, so the engine decides that end with them.
It leaves the first command, review or label change for that event's own run.

## Tokens and secrets

This section says which token and secrets each job of the pipeline holds: the jobs of
`pipeline.yml` and of the two workflows it calls. The rules and their reasons, such as that a job
that runs an agent or repository code holds no write token and no App key, are in [Repository
code and CI](security.md#repository-code-and-ci) and [Secrets](security.md#secrets), and
[D3](decisions/d3-agent-jobs-hold-no-write-token.md) gives the reason. The *Job token* column is the
job's `permissions:`, which its `GITHUB_TOKEN` gets. The *App token* column is the permissions the
job asks the App for when it mints a token.

NexKit's own repository also runs jobs that maintain
it, such as releases, pin updates and the docs audit. Those that write use `github.token` and never
read the App's key, as [D13](decisions/d13-the-pipeline-writes-as-the-app-and-maintenance-jobs-with-the-actions-token.md)
says. Each such job's `permissions:` is its token, and [Releases](delivery.md#releases) says what
the release jobs write.

| Workflow | Job | Job token | App token | Secrets |
|---|---|---|---|---|
| `pipeline.yml` | `route` | `contents: read` | `actions: read`, `contents: read`, `issues: write`, `pull-requests: write`, `statuses: write` | The App's id and key, which `github_app` names |
| `pipeline.yml` | `agent` | `actions: read`, `checks: read`, `contents: read`, `issues: read`, `pull-requests: read` | none | The agents' secret slots, `AGENT_SECRET_1` to `AGENT_SECRET_8` |
| `pipeline.yml` | `publish` | `contents: read` | `contents: write`, `issues: write`, `pull-requests: write`, `workflows: write` | The App's id and key, which `github_app` names |
| `pipeline.yml` | `shards` | `contents: read` | none | none |
| `pipeline.yml` | `verify` | `contents: read` | none | none |
| `pipeline.yml` | `combine` | `actions: read`, `contents: read` | none | none |
| `pipeline.yml` | `review` | `contents: read`, `issues: read`, `pull-requests: read` | none | The agents' secret slots, `AGENT_SECRET_1` to `AGENT_SECRET_8` |
| `pipeline.yml` | `report` | `contents: read` | `actions: write`, `checks: read`, `contents: write`, `issues: write`, `pull-requests: write`, `statuses: write`, `workflows: write` | The App's id and key, which `github_app` names |
| `pipeline.yml` | `maintain` | `contents: read`, `issues: read`, `pull-requests: read` | `actions: write`, `checks: read`, `contents: write`, `issues: write`, `pull-requests: write`, `statuses: write`, `workflows: write`, `vulnerability-alerts: read` | The App's id and key, which `github_app` names |
| `pipeline.yml` | `finish` | `contents: read` | `actions: write` | The App's id and key, which `github_app` names |
| `pipeline-agent.yml` | `agent` | `actions: read`, `checks: read`, `contents: read`, `issues: read`, `pull-requests: read` | none | The agents' secret slots, `AGENT_SECRET_1` to `AGENT_SECRET_8` |
| `pipeline-review.yml` | `review` | `contents: read`, `issues: read`, `pull-requests: read` | none | The agents' secret slots, `AGENT_SECRET_1` to `AGENT_SECRET_8` |

The agent does not commit or push: it edits the working tree, and `publish` turns the edits into a
commit. The facts that only this page holds:

- Each writing job mints its own App token with only the permissions it needs. Only the minting
  step gets the App's key, and the token expires within an hour.
- `maintain` waits for paused commands with its read-only token and mints the App's token after the
  wait, so the token lasts for the work. It mints a second token, with `vulnerability-alerts: read`
  to read Dependabot alerts, only with `autopilot.dependabot` and only for an autopilot sweep.
- `maintain` also waits in its job when GitHub's rate limit or a server error stops the run that waits for paused commands: until a reset at most 45 minutes away, else 5 minutes, and then it tries once more. It has minted its App token before it sleeps, as below.
- `maintain` also waits, for at most 45 minutes, for the reset of a rate limit that stopped a writer's comment command in `route`. It has minted its App token before it sleeps, which lasts an hour, so a longer wait would need a change to the workflow. The sleep makes no GitHub call. A farther or unknown reset is not waited for in the job: it has the engine store the wait and leaves the resume to the run that waits for paused commands or the hourly schedule.
- `report` waits for GitHub's rate limit with no token and then mints a second App token with the same
  permissions, so the token lasts for the rest of the round.
- Jobs that run the agent's code restore caches but never save one, so nothing they produce
  reaches later runs.
- `report`'s token holds `contents: write` in every run, and `report` never pushes with git. It
  uses the write for four things:
  - With `merge.auto` on, merging an approved pull request. With `conflicts.auto_resolve` also on,
    it updates a branch that is behind its base, through GitHub's update-branch call, which adds a
    merge commit.
  - With `conflicts.auto_resolve` on, updating a branch that is behind its base the same way after
    a fix round's `setup` failed on it, so that the round runs again on the new head.
  - Closing a pull request whose base branch already holds its change. A fix round does this
    whatever `merge.auto` says.
  - Deleting a NexKit head branch after its pull request merges or closes, when the repository
    deletes head branches on merge. A branch that another pull request uses stays.

Which secrets a run reads is in [Settings and secrets](configuration.md#settings-and-secrets).

## State

NexKit keeps no state outside GitHub, because a run can start again or beside another run, so each
item's state must sit where every run reads it: in comments on the issue and the pull request, in
commit statuses, and in the Actions artifacts of NexKit's own runs, which can expire. [What NexKit
stores](state.md#state) says what each comment holds, and [the state
document](engine.md#the-state-document) is the state the engine decides from.

`state.py` keeps the pipeline's state in the App's comments. `item_state.py` keeps each work item's
state document in one App comment, with the cursor that names the newest source the host took from
GitHub. `progress.py` writes the pipeline's state comment, and `autopilot.py` autopilot's record
comment, only on the state its writer read. `host.py` stores an open item's first state, takes its
events from their sources after that cursor and stores the engine's answers through `item_state.py`.

## The engine and its hosts

The engine decides what happens to a work item, and a host carries those decisions out. The GitHub
host, `nexkit/host.py`, stores the work and its state on GitHub, sends events to the engine, carries
out the engine's answers and tells people. [The engine](engine.md) describes the whole design.

```mermaid
flowchart LR
    GitHub["GitHub host: nexkit/host.py, context.py"]
    Program["Program: cli/nexkit-engine and its serve mode"]
    Engine["Engine: nexkit/engine/"]
    Protocol["Protocol: nexkit/protocol/"]
    Runner["Runner: agent.run_action in nexkit/agent.py"]
    Agents["Agent CLIs, such as Claude Code"]
    Suite["Conformance suite: tests/conformance/"]

    GitHub -->|"step, sweep and prompt, as JSON on standard input"| Program
    Program -->|"the same calls, as JSON"| Engine
    Engine -->|"answers follow its schemas"| Protocol
    Suite -->|"checks the answers of"| Engine
    GitHub -->|"runs a session"| Runner
    Runner --> Agents
```

The engine answers four calls. `describe` tells a host the protocol version (major and minor) the
engine speaks, the engine's version and its calls ([Versions](engine.md#versions)). `step` decides
what happens to one work item, `prompt` writes a stage's prompt from the texts the host fetched,
and `sweep` chooses which waiting items start. [The engine](engine.md#the-engine) defines each
call.

The `nexkit-engine` program runs these calls for a host that reads JSON, one request on standard
input and one answer on standard output, and `nexkit-engine serve` answers them over HTTP. The
protocol in `nexkit/protocol/` holds the JSON Schemas of the events, actions and state that pass
between a host and the engine. The conformance suite in `tests/conformance/` holds cases, each an
event with the answers it must give, and checks the engine against them.
`scripts/conformance.py` can also write the suite as one file for other engines and hosts, as
[Conformance](engine.md#conformance) says.

The GitHub host runs only the program, for `step`, `sweep` and `prompt`, and does not call
`describe`. Like any host, it imports none of the engine's code, as [the
parts](engine.md#the-parts) says, and a test in `tests/test_engine.py` reads every module outside
`nexkit/engine/`, and `cli/nexkit`, and fails on an import of the engine.

`host.step`, the sweep and
the agent step's `prompt` each send one JSON request through `nexkit/program.py`, which runs
`python -P -m nexkit.engine <call>` with the host's own Python and the same installed package.
The program's environment holds only `PATH`, `PYTHONPATH` and `LANG`, so no token or secret of the
job reaches it, and `-P` keeps the working folder, which may hold a repository's code, off its
import path.

A program that is missing, crashes or runs past its timeout counts as an engine
refusal: the item waits for a person, as when the engine itself refuses. When the program gives no
prompt, the round ends with an error result and runs no agent, and triage falls back to its
previous or default profile. The host sends `step` every decision that moves an item and gives it
what only GitHub shows, as [What the GitHub host
observes](github-host-runner.md#what-the-github-host-observes) says.

A runner runs one agent session for one stage. For agent CLIs such as Claude Code, it is
`agent.run_action` in `nexkit/agent.py`.

[The parts](engine.md#the-parts) lists each part and where it lives, and
[The GitHub host](github-host.md) maps GitHub onto the engine's words, and
[Hosts](engine-hosts.md#hosts) says what any host gives. The reasons for splitting the engine from its hosts are in
[D20](decisions/d20-the-engine-makes-every-decision-about-a-work-item-and-a-host-only-reports-and-carries-out.md).

## The plugin

The plugin lets a person set up NexKit and work with it from Claude Code. Its manifests are
`.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json`, and its skills, under
`skills/`, carry out the tasks that [How it works](how-it-works.md) describes:

- [`setup`](../skills/setup/SKILL.md) sets NexKit up on a repository.
- [`request`](../skills/request/SKILL.md) writes issues for NexKit.
- [`status`](../skills/status/SKILL.md) says what NexKit is doing on a repository.

The maintenance skills under `.claude/skills/` serve work on NexKit itself.
[`nexkit-docs-audit`](../.claude/skills/nexkit-docs-audit/SKILL.md) reads the docs against the code,
and [`nexkit-maintain`](../.claude/skills/nexkit-maintain/SKILL.md) carries out the owner's session
on this repository as [Delivery](delivery.md) describes. `claude plugin validate --strict .` checks
the manifests and the skills ([the checks](testing.md#which-check-covers-what)).
