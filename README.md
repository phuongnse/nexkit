# NexKit

**Turn GitHub issues into reviewed, tested pull requests with coding agents. NexKit's engine decides each step of plan, change, checks and review; its GitHub host carries them out.**

NexKit runs as a GitHub Actions pipeline on your repository. A person merges each approved pull request, or NexKit merges it once its checks and review pass, with [`merge.auto`](docs/merges-and-waits.md#automatic-merge) on.

```mermaid
flowchart LR
    issue["Issue"] -->|"/nexkit plan"| plan["Plan comment"]
    plan -->|"/nexkit go"| implement["Agent implements"]
    implement --> pr["Pull request"]
    pr --> checks["Project checks"]
    checks --> review["Agent reviews"]
    review -->|"checks pass, approved"| ready["Ready to merge"]
    ready -->|"a person, or merge.auto"| merged["Merged"]
    review -->|"problems found"| fix["Automatic fix round (bounded)"]
    fix --> checks
    ready -.->|"/nexkit fix ..."| fix
```

## Quick start

Install the plugin once:

```text
/plugin marketplace add phuongnse/nexkit
/plugin install nexkit@nexkit
```

Then open Claude Code in your repository and run `/nexkit:setup`. To set up without the
plugin, see [Set up by hand](docs/setup.md#set-up-by-hand).

## Use it

- `/nexkit plan` on an issue: the agent posts a plan for you to approve.
- `/nexkit go` on an issue: the agent implements the latest plan, and NexKit opens a pull request.
- `/nexkit fix` on NexKit's pull request: another round that uses the failing checks and your instructions.
- `/nexkit review` on a pull request: run the checks and the review again.

[Commands](docs/commands.md) lists every command, in a comment and on your machine.

## Where to go

| You want to | Read |
|---|---|
| Use NexKit | [How it works](docs/how-it-works.md), [Commands](docs/commands.md) and [a run's logs and artifacts](docs/logs-and-artifacts.md) |
| Run it on a repository | [Set up a repository](docs/setup.md) and the [configuration reference](docs/configuration.md) |
| Find why a run stopped | [Troubleshooting](docs/troubleshooting.md), [When a person is needed](docs/needs-a-person.md) and [When autopilot waits](docs/autopilot-waits.md) |
| Work on NexKit | [AGENTS.md](AGENTS.md) and [the docs map](docs/README.md) |

## Built with NexKit

- **[Axis](https://github.com/phuongnse/axis)**: a platform where a business builds its own
  applications through configuration. Its owner decides what to build, and NexKit:
  - Plans and implements each open issue, and asks the owner only when a decision is needed.
  - Gives risky changes, such as to stored data or security, a stronger model.
  - Has the review check each change against Axis's own rules.
  - Runs every test a change can affect, in parallel.
  - Merges each change once its checks and review pass.

## License

[MIT](LICENSE)
