# Working on NexKit

This page is for anyone, a person or an agent, who changes NexKit. What NexKit is lives in the
[README](README.md). Read [How it works](docs/how-it-works.md) before changing behaviour,
[Architecture](docs/architecture.md) for how the parts are built,
[Delivery](docs/delivery.md) before taking an issue, and [Testing](docs/testing.md) for the
checks.

## Verify

```sh
python3 -m unittest discover -s tests -t .
scripts/lint.sh                            # ruff and actionlint at their pins
python3 tests/walk.py --walks 1000         # the engine's random walks, as CI runs them
python3 tests/host_walk.py --walks 200     # the GitHub host's random walks
claude plugin validate --strict .
python3 scripts/smoke.py [--program PATH]  # real Claude Code: docs/testing.md#the-smoke-test says when
```

## Layout

The code lives in the package `nexkit/`, which each job runs through `cli/nexkit` (standard
library only, [D8](docs/decisions/d8-standard-library-only.md), Python 3.12+). The reusable
workflow `.github/workflows/pipeline.yml` and the other workflows call it, and the plugin
(`.claude-plugin/`, `skills/`) sets up repositories. [Architecture](docs/architecture.md)
describes the reusable workflows and their jobs, the tokens and secrets that each job holds,
and the plugin. Read [the package](docs/architecture.md#the-package) to find a module, and
[the workflows and their jobs](docs/architecture.md#the-workflows-and-their-jobs) before you change a job.

## Rules

- Jobs that run an agent or repository code have read-only tokens and no App key. Jobs with write
  tokens never run repository code or get an agent credential. `tests/test_cli.py` checks every
  workflow; extend it for new jobs. See [Tokens and secrets](docs/architecture.md#tokens-and-secrets)
  and [Repository code and CI](docs/security.md#repository-code-and-ci) and
  [D3](docs/decisions/d3-agent-jobs-hold-no-write-token.md).
- NexKit's pipeline writes on GitHub only as the App. Each writing job mints its own token. Each
  write must leave the run it starts nothing to do. The exception is the jobs that maintain
  NexKit's own repository: they run no repository code, hold no secret and write with
  `github.token`. See [One run, ten jobs](docs/how-it-works.md#one-run-ten-jobs),
  [Releases](docs/delivery.md#releases) and
  [D13](docs/decisions/d13-the-pipeline-writes-as-the-app-and-maintenance-jobs-with-the-actions-token.md).
- Agent output is untrusted: validate it before publishing, redact what a session prints or stores
  with `redact.py`, and print tool output with workflow commands stopped. Markers count only in the
  App's comments that no one else changed beyond their checkboxes, never the Actions bot, and only
  where NexKit writes them. See [Agent output](docs/security.md#agent-output) and
  [Comments and markers](docs/security.md#comments-and-markers) and
  [D19](docs/decisions/d19-outside-text-is-untrusted-and-a-ticked-checkbox-keeps-a-comment-nexkits.md).
- State lives only on GitHub: comments, issue texts, commit statuses and Actions artifacts of
  NexKit's own runs. See [State](docs/state.md#state) and
  [D1](docs/decisions/d1-state-lives-only-on-github.md).
- An agent error or `blocked` result starts no automatic round, apart from what autopilot answers or
  splits. Check failures and review findings start rounds up to `fix.max_auto_rounds`, and conflicts
  with the base branch up to `conflicts.max_rounds`. A transient error, or a result that never fits
  the schema, runs again after its waits. See [Failure
  handling](docs/failure-handling.md#failure-handling) and
  [D15](docs/decisions/d15-agent-errors-and-blocked-results-never-retry-automatically.md).
- Every issue in autopilot's scope is carried on by an existing run, or waits for a person who
  sees why. A command starts again only after a change, a transient error or a limit's reset, or
  when GitHub never ran it or lost its report. A new automatic rule needs a scenario in
  `tests/test_scenarios.py`. See [Autopilot](docs/work-without-a-command.md#autopilot),
  [Failure handling](docs/failure-handling.md#failure-handling) and
  [D25](docs/decisions/d25-work-is-recorded-before-its-dispatch-and-the-sweep-alone-sends-again-what-no-run-carries-out.md).
- Automatic actions check their needs before they spend agent time, and budgets count only rounds
  that ran to their end or published. See [Autopilot](docs/work-without-a-command.md#autopilot),
  [States](docs/engine-states.md#states) and [Conformance](docs/engine.md#conformance).
- A fix for one case of a kind goes through the kind's one mechanism, which a test walks. See
  [Issues and pull requests](docs/delivery.md#issues-and-pull-requests) and
  [D21](docs/decisions/d21-a-fix-for-one-case-of-a-kind-goes-through-the-kinds-one-mechanism.md).
- Prompts judge code behaviour, never what an agent cannot change, such as PR text or workflows. A
  person's pull request may change workflows, but `/nexkit review` there never pushes, starts a
  round or merges. See [Reviewing your own pull
  requests](docs/own-pull-requests.md#reviewing-your-own-pull-requests) and
  [D5](docs/decisions/d5-agents-cannot-change-the-pipeline.md).
- A config key, command or prompt contract changes together with its tests, docs and skills. See
  [How the docs stay correct](docs/writing-docs.md#how-the-docs-stay-correct).
- `tests/prompts/` holds the GitHub host's prompt goldens. A prompt change edits its golden by hand
  and says why. `NEXKIT_WRITE_PROMPTS=1` writes only a golden that does not exist yet. See [Which check covers what](docs/testing.md#which-check-covers-what).
- `nexkit/__init__.py` holds every pin the pipeline installs: the agent runtimes, the image's base,
  the runner and Python. Workflows repeat only the runner and Python, as copies a test keeps equal
  to it. Tests use no matrix. `update-agents.yml` and `update-image.yml` each propose an update that
  needs its own check. See [The smoke test](docs/testing.md#the-smoke-test) and
  [D14](docs/decisions/d14-every-pin-has-one-source.md).
- Everything specific to a CLI or provider lives in `runtimes/` behind `Runtime` and `Provider`; no
  other code branches on runtime names. Settings that identify an account or resource are secret
  fields. See [Agents](docs/agents-and-profiles.md#agents), [Secrets](docs/security.md#secrets) and
  [D7](docs/decisions/d7-one-tested-runtime-claude-code.md).
- NexKit reads only the secrets the configuration names, and a job that runs an agent never indexes
  `secrets` itself, since that puts every secret on its runner. Agent secret names may not start
  with `GITHUB_` or `NEXKIT_`. See [Secrets](docs/security.md#secrets) and
  [D3](docs/decisions/d3-agent-jobs-hold-no-write-token.md).
- A session outside NexKit takes only `hand-made` issues, and never merges, pushes a tag or
  releases. See [NexKit on this repository](docs/delivery.md#nexkit-on-this-repository) and
  [D24](docs/decisions/d24-a-release-ships-after-its-prerelease-passed-the-sandbox-and-nexkits-own-repository-pins-releases-only.md).
