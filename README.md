# NexKit

**An engine that carries an AI agent's work from request to accepted change: it decides every step (plan, change, checks, review, fix rounds, accept) through a versioned protocol, so any application can host it with any agent runtime. A GitHub host and a Claude Code runner come with it.**

The engine only decides. A host runs it as a program, `nexkit-engine <call>`, or over HTTP with `nexkit-engine serve`, which the image `ghcr.io/phuongnse/nexkit-engine:<version>` also runs. The protocol's major version is 1, and the `describe` call answers its minor version, as [Versions](docs/engine.md#versions) says. Each release attaches the protocol's conformance suite, `nexkit-engine-conformance-<version>.json`. A host stores the work and carries out the engine's actions. A runner runs one agent session for one stage. Neither is tied to GitHub or Claude Code. Read [The engine](docs/engine.md).

```mermaid
flowchart LR
    request["Request"] --> plan["Plan"]
    plan -->|"approval"| change["Change"]
    change --> checks["Checks"]
    checks --> review["Review"]
    review -->|"passed"| accept["Accept"]
    review -->|"findings or failing checks"| fix["Fix round (bounded)"]
    fix --> checks
```

## Quick start

There are two ways in: build a host on the engine, or use the GitHub host that comes with NexKit.

### Build a host

Run the engine's image, or its program, and read [Runners, policies and hosts](docs/engine-hosts.md). For example, an application keeps its records in its database, and its agent works only through the tools of an MCP server. Its host stores each request and carries out the engine's actions.

```text
docker run --rm -p 127.0.0.1:8080:8080 ghcr.io/phuongnse/nexkit-engine:<version>
```

This publishes the port on 127.0.0.1 only, since the engine's server asks no one who they are. Then send each call as a `POST` to `http://127.0.0.1:8080/<call>`.

### Use the GitHub host

The GitHub host comes with NexKit as a plugin for Claude Code. Install the plugin once:

```text
/plugin marketplace add phuongnse/nexkit
/plugin install nexkit@nexkit
```

Then open Claude Code in your repository and run `/nexkit:setup`. To set up without the plugin, see [Set up by hand](docs/setup.md#set-up-by-hand).

## Use it

A host starts a work item when someone requests it, and a plan stage proposes a plan. A person approves the plan, or the `planApproval` policy does. An implement stage makes the change. Then the host runs the checks and a review stage. Failing checks or review findings start a fix round, up to the `fixRounds` policy. A person accepts the change, or the `accept` policy does. [The states of a work item](docs/engine-states.md#states) lists each step.

On the GitHub host, a person sends these as comments:

- `/nexkit plan` on an issue: the agent posts a plan for you to approve.
- `/nexkit go` on an issue: the agent implements the latest plan, and NexKit opens a pull request.
- `/nexkit fix` on NexKit's pull request: another round that uses the failing checks and your instructions.
- `/nexkit review` on a pull request: run the checks and the review again.

On the GitHub host, NexKit runs as a GitHub Actions pipeline on your repository. A person merges each approved pull request, or NexKit merges it once its checks and review pass, with [`merge.auto`](docs/merges-and-waits.md#automatic-merge) on.

[Commands](docs/commands.md) lists every command, in a comment and on your machine.

## Where to go

| You want to | Read |
|---|---|
| Build a host | [The engine](docs/engine.md) and [Runners, policies and hosts](docs/engine-hosts.md) |
| Use the GitHub host | [How it works](docs/how-it-works.md), [Commands](docs/commands.md) and [a run's logs and artifacts](docs/logs-and-artifacts.md) |
| Run it on a repository | [Set up a repository](docs/setup.md) and the [configuration reference](docs/configuration.md) |
| Find why a run stopped | [Troubleshooting](docs/troubleshooting.md), [When a person is needed](docs/needs-a-person.md) and [When autopilot waits](docs/autopilot-waits.md) |
| Work on NexKit | [AGENTS.md](AGENTS.md) and [the docs map](docs/README.md) |

## Built with NexKit

- **[Axis](https://github.com/phuongnse/axis)**: a platform where a business builds its own
  applications through configuration. Its owner decides what to build, and NexKit's GitHub host:
  - Plans and implements each open issue, and asks the owner only when a decision is needed.
  - Gives risky changes, such as to stored data or security, a stronger model.
  - Has the review check each change against Axis's own rules.
  - Runs every test a change can affect, in parallel.
  - Merges each change once its checks and review pass.

## License

[MIT](LICENSE)
