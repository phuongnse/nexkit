# NexKit

**Turn GitHub issues into reviewed, tested pull requests with coding agents.**

NexKit is a GitHub Actions pipeline plus a Claude Code plugin. A collaborator asks for a
plan on an issue, approves it, and NexKit implements the change on a branch, runs the
project's checks, has a separate agent session review the result and opens a pull
request. A person decides whether to merge.

```mermaid
flowchart LR
    issue["Issue"] -->|"/nexkit plan"| plan["Plan comment"]
    plan -->|"/nexkit go"| implement["Agent implements"]
    implement --> pr["Pull request"]
    pr --> checks["Project checks"]
    checks --> review["Agent reviews"]
    review -->|"checks pass, approved"| human["Ready for a human to merge"]
    review -->|"problems found"| fix["Automatic fix round (bounded)"]
    fix --> checks
    human -.->|"/nexkit fix ..."| fix
```

## Why NexKit

Running a coding agent in GitHub Actions is easy. Trusting what it merges is harder. NexKit
adds what is missing around the agent:

- **A plan before code.** The agent posts a plan with its decisions and acceptance criteria,
  and implementation starts only from a plan.
- **Your checks, then a second opinion.** NexKit runs the project's own checks, and a fresh
  agent session reviews the diff against the plan. Failures go back to the agent for a
  bounded number of fix rounds.
- **Agents never hold a token that can write.** An agent edits a working tree. NexKit
  validates the result and commits it in a separate job, as
  [Tokens and secrets](docs/architecture.md#tokens-and-secrets) explains.
- **It keeps going without you.** With autopilot it works through the open issues by
  itself, and it stops only where a person must decide.

## Built with NexKit

- **[Axis](https://github.com/phuongnse/axis)**: a platform where a business builds its own
  applications through configuration. Its owner decides what to build, and NexKit:
  - Plans and implements each open issue, and asks the owner only when a decision is needed.
  - Gives risky changes, such as to stored data or security, a stronger model.
  - Has the review check each change against Axis's own rules.
  - Runs every test a change can affect, in parallel.
  - Merges each change once its checks and review pass.

## Supported versions

Everything the pipeline installs is pinned to the version NexKit was tested with, so a
release never changes underneath you. New agent versions still arrive quickly: a weekly
job proposes the newest stable version of each runtime, CI tests it with the real CLI, and
a new NexKit release ships it.

| Dependency | Supported | Tested |
|---|---|---|
| Platform | GitHub and GitHub Actions | |
| Runner | GitHub-hosted `ubuntu-24.04` | `ubuntu-24.04` |
| Claude Code | the version pinned in [`nexkit/__init__.py`](nexkit/__init__.py), installed by the pipeline | that version, with a live smoke test |
| Python for NexKit in the pipeline | 3.12, installed without changing your project's Python | 3.12 |
| Python for the `nexkit` CLI on your machine | 3.12 or newer | 3.12 |

Your project's own commands (`setup`, `checks`) use whatever tools they install on
`ubuntu-24.04`.

## What you need

- A GitHub repository with a test or lint command that can run on `ubuntu-24.04`.
- A credential for each agent, stored as a repository secret that `.nexkit/config.json`
  names. `nexkit init` declares one agent, `claude`: Claude Code with a Claude Pro or Max
  subscription token from `claude setup-token` in `CLAUDE_CODE_OAUTH_TOKEN`; an Anthropic
  API key works too.
- Optionally, more agents for some stages, such as a second Claude account or an API key
  that takes over at a usage limit (see [Agents](docs/configuration.md#agents)). Claude
  Code is the one runtime NexKit supports and tests today.
- No server or self-hosted runner. Everything runs on GitHub-hosted runners, which are
  free for public repositories.

## Set up a repository

### With Claude Code

Install the plugin once:

```text
/plugin marketplace add phuongnse/nexkit
/plugin install nexkit@nexkit
```

Then open Claude Code in your repository and run `/nexkit:setup`. It finds your test
commands, creates the GitHub App that NexKit acts as, writes the two NexKit files, helps you
add the secret and runs `nexkit doctor`.

### By hand

```sh
pipx install git+https://github.com/phuongnse/nexkit@v6.13.1   # or run bin/nexkit from a clone;
                                         # one install serves every repository: Local
                                         # commands says which release each command runs
cd your-repository
nexkit init --check "test=npm test" --check "lint=npm run lint" --setup "npm ci"
                                         # opens your browser to create the GitHub App, then
                                         # install it on the repository at the link it prints
claude setup-token                       # copy the token it prints
gh secret set CLAUDE_CODE_OAUTH_TOKEN    # paste it when asked
git add .nexkit .github/workflows/nexkit.yml && git commit -m "Add NexKit" && git push
nexkit doctor
```

With an Anthropic API key instead, run `gh secret set ANTHROPIC_API_KEY` and change
`oauth_token_secret` to `"api_key_secret": "ANTHROPIC_API_KEY"` in `.nexkit/config.json`.
The workflow that `nexkit init` writes passes the pipeline `secrets: inherit`, so it can
read each secret by the name the configuration gives it.

The workflow must be on the default branch, because GitHub only runs comment-triggered
workflows from there.

NexKit acts on GitHub as a GitHub App of your own: one App per owner, for all their
repositories. Plain `nexkit init` creates a new App, so don't run it in another repository.
Install the same App there, then run `nexkit init --app-id ID --app-private-key FILE` with a
new private key of the App: it checks the installation and sets both secrets. An organization
that holds the two secrets once runs `nexkit init --app-slug SLUG` instead. See
[The GitHub App](docs/configuration.md#the-github-app).

## Use it

| Where | Comment | What happens |
|---|---|---|
| Issue | `/nexkit plan [notes]` | The agent reads the code and posts a plan for you to approve: what changes, the decisions it made, risks and acceptance criteria, with the implementation notes collapsed. Run it again after answering questions or asking for changes: it revises the latest plan and says what changed. |
| Issue | `/nexkit go [notes]` | The agent implements the latest plan. NexKit opens a pull request, runs the checks and reviews it. |
| Issue | `/nexkit trust` | Vouch for an issue that [autopilot](docs/autopilot.md#autopilot) leaves alone, such as one a workflow or someone without write access opened. Autopilot then takes it, and the parts of its split, until someone without write access edits it. |
| NexKit PR | `/nexkit fix [instructions]` | Another implementation round using the failing checks, review findings and your instructions. When the pull request conflicts with its base branch, the round merges the base branch and resolves the conflicts, or asks you to decide the ones that need a choice. |
| NexKit PR | `/nexkit review` | Re-run the checks and the AI review, for example after you pushed a commit. |
| NexKit PR | *Request changes* review | Same as `/nexkit fix`, with your review as the instructions. |
| NexKit PR | *Approve* review | A writer's approval of the commit the review checked accepts the [checklist](docs/configuration.md#review-checklist) items a person decides: `nexkit/review` turns green, and the round's comment says who accepted them. This works with or without `merge.auto`. With `merge.auto`, an approval also merges a pull request whose merge GitHub refused, such as for a code owner's review, on the head its checks and review passed. No merge by hand is needed. |
| Your PR | `/nexkit review` | Run the checks and the AI review on a pull request of your own, from a branch of this repository, and set `nexkit/checks` and `nexkit/review`. NexKit pushes nothing to it and never merges it. |

Only people with write access can run commands. When checks fail or the review finds a
blocking problem, NexKit starts up to `fix.max_auto_rounds` repair rounds by itself
(default 2), then stops and asks for a person. Each run gets its own NexKit comment right
after the command, with a link to its log: it shows the run in progress, then its result,
the tokens its agents used and the next step. Pull requests also get `nexkit/checks` and
`nexkit/review` commit statuses, which you can make required in branch protection.

Merging is up to you unless you set `"merge": {"auto": true}`. NexKit then merges approved
pull requests itself, closes their issues and can start your CI on the base branch
afterwards; see [Automatic merge](docs/merges-and-waits.md#automatic-merge). With
`"conflicts": {"auto_resolve": true}` it also merges the base branch into its pull requests
that start to conflict. When an agent hits its account's usage limit, NexKit moves the
stage to the agent's [fallback agents](docs/configuration.md#fallback-agents), if it has
any, or pauses and continues after the reset.

With `"autopilot": {"enabled": true}`, nobody needs to post the commands: NexKit plans each
ready issue of the current milestone, or every open issue with `"scope": null`, starts
`/nexkit go` on a plan that needs nobody and moves on when an issue closes, driven by
GitHub events. It stops where a person is needed, such as a plan with questions; see [Autopilot](docs/autopilot.md#autopilot).

## Local commands

| Command | What it does |
|---|---|
| `nexkit init` | Writes `.nexkit/config.json` and `.github/workflows/nexkit.yml`. |
| `nexkit doctor` | Checks the repository's setup: config, workflow triggers and NexKit ref, each agent's secrets and that the workflow passes them, permissions. Mentions a newer NexKit release. |
| `nexkit status` | Lists the open NexKit issues and pull requests with what each waits for and a link to its last run, recent merges by NexKit and pull requests it closed without merging, the items that need a person and why, and with autopilot what its next sweep does with each issue in scope. It reads NexKit's hidden markers and changes nothing. It judges with the `.nexkit/config.json` on the default branch, as the pipeline does, and warns when the checkout's differs; `--local-config` previews the checkout's. |

`nexkit COMMAND --help` lists the options of each command.

The commands use the GitHub CLI's login (`gh auth login`) or `GITHUB_TOKEN`.

One installed `nexkit` serves every repository, whatever release each pins. `nexkit doctor`
and `nexkit status` judge a repository by the rules of the release that the checkout's
`.github/workflows/nexkit.yml` pins in `nexkit_ref` (the checkout around the current
directory, or `--repo`), so when that is another release they run it. They fetch it once
from `phuongnse/nexkit` into `~/.cache/nexkit/releases` (`$XDG_CACHE_HOME`, or
`%LOCALAPPDATA%` on Windows, when set), say on stderr which release runs and from which
folder, and reuse it after. A branch, such as `main`, is looked up each time and fetched
again when it moved. They fetch only a release tag or a branch, by its full ref, never a
commit or a pull request's ref, which anyone could have added: for such a `nexkit_ref` they
say so and run the installed release. `--own-release`, or `NEXKIT_OWN_RELEASE=1`, runs the
installed release instead; `nexkit init` always does. When the workflow's
`nexkit_repository` names another repository, such as a fork, they fetch and run nothing
unless you name it in `NEXKIT_KIT_REPOSITORY=OWNER/REPO`: otherwise cloning a repository
and running `nexkit status` would run whatever code it points at.

## Configuration

`.nexkit/config.json`, written by `nexkit init`:

```json
{
  "version": 1,
  "agents": {
    "claude": {"runtime": "claude-code", "provider": "anthropic", "oauth_token_secret": "CLAUDE_CODE_OAUTH_TOKEN"}
  },
  "agent": "claude",
  "model": "sonnet",
  "setup": ["npm ci"],
  "checks": [
    {"name": "test", "run": "npm test"},
    {"name": "lint", "run": "npm run lint"}
  ],
  "fix": {"max_auto_rounds": 2},
  "merge": {"auto": false},
  "github_app": {
    "slug": "nexkit-acme",
    "app_id_secret": "NEXKIT_APP_ID",
    "private_key_secret": "NEXKIT_APP_PRIVATE_KEY"
  }
}
```

Agents, models and time limits can be set per stage, and per profile: a triage step
reads each issue and picks a profile, so hard issues get stronger models than easy ones.
Caches that your CI saves on the default branch can be restored before `setup`. See the
[configuration reference](docs/configuration.md).

## Learn more

- [The docs](docs/README.md): a map of every doc, with what it holds and when to read it.
- [How it works](docs/how-it-works.md): who does what, the jobs of a run, permissions, logs and state.
  Its stages, autopilot, agents and failures have pages of their own:
  [stages](docs/stages.md), [work without a command](docs/work-without-a-command.md),
  [agents and profiles](docs/agents-and-profiles.md) and [failure handling](docs/failure-handling.md).
- [Configuration reference](docs/configuration.md)
- [The engine](docs/engine.md): the engine and hosts planned for NexKit 7.
- [Troubleshooting](docs/troubleshooting.md)
- [When a person is needed](docs/needs-a-person.md): what each stop where NexKit waits for a person means.
- [Roadmap](docs/roadmap.md): NexKit's features, one milestone each, done and under way.
- [Changelog](CHANGELOG.md)

## Develop NexKit

Python 3.12 or newer, standard library only. [AGENTS.md](AGENTS.md) has the code layout,
the rules to keep and the commands that verify a change; [Delivery](docs/delivery.md) says how
issues, pull requests and releases are done, and [Testing](docs/testing.md) what each check
covers. The live smoke test
(`scripts/smoke.py`) costs a few cents and needs a Claude login. To try your working copy's
`status` or `doctor` in a repository that pins another ref, such as `main`, pass
`--own-release`: otherwise `bin/nexkit` runs the pinned release.
[D8](docs/decisions/d8-standard-library-only.md) says why NexKit uses only the standard library.

## License

[MIT](LICENSE)
