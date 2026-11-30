# Configuration reference

This page is for someone changing `.nexkit/config.json`. After it, you can find each setting, its default and its range, and set it.

NexKit reads the file from the repository's default branch on every run, so a pull request branch never changes its own run. Unknown keys are rejected. The runner, runtime versions and Python come from the NexKit release ([supported versions](setup.md#supported-versions)).

A complete configuration with every key at its default, except `agents`, `setup`, `checks` and `github_app`, which `nexkit init` writes:

```json
{
  "version": 1,
  "agents": {
    "claude": {"runtime": "claude-code", "provider": "anthropic", "oauth_token_secret": "CLAUDE_CODE_OAUTH_TOKEN"}
  },
  "agent": "claude",
  "model": "sonnet",
  "effort": null,
  "setup": ["npm ci"],
  "checks": [{"name": "test", "run": "npm test"}],
  "parallel_checks": false,
  "cache": [],
  "stages": {},
  "profiles": {},
  "default_profile": null,
  "review": {"checklist": []},
  "fix": {"max_auto_rounds": 2},
  "merge": {"auto": false, "after_workflows": []},
  "conflicts": {"auto_resolve": false, "max_rounds": 3},
  "usage_limit": {"resume": true, "retry_minutes": 60, "wait_minutes": 330},
  "retry": {"wait_minutes": [15, 30, 60]},
  "close_parent_issues": false,
  "autopilot": {
    "enabled": false,
    "scope": "milestone",
    "max_parallel": null,
    "answer": "never",
    "lost_after_minutes": 30,
    "watch_workflows": [],
    "trusted_workflows": [],
    "priority": ["nexkit:ci", "nexkit:dependabot", "nexkit:flaky"],
    "labels": {},
    "dependabot": null
  },
  "notify": [],
  "limits": {"setup_timeout_minutes": 30, "max_patch_mb": 5},
  "protected_paths": [".github/", ".nexkit/"],
  "transcript": true,
  "log": {"tool_output": "truncated"},
  "github_app": {
    "slug": "nexkit-acme",
    "app_id_secret": "NEXKIT_APP_ID",
    "private_key_secret": "NEXKIT_APP_PRIVATE_KEY"
  },
  "evidence": {"artifacts": []}
}
```

Write only the keys you change; an object's other keys keep their defaults.

Checks, autopilot, and merges and waits have their own pages: [Configuring checks](checks.md), [Configuring autopilot](autopilot.md) and [Merges, conflicts and waits](merges-and-waits.md).

## Every key and its default

### What runs and with which model

| Key | Default | Meaning |
|---|---|---|
| `version` | `1` | Configuration format. Must be `1`. |
| `agents` | required | The agents the stages may use, with their runtime, provider and secrets. See [Agents](#agents). |
| `agent` | `"claude"` | The agent for every stage. It must name an entry of `agents` (see [Agents](#agents)). |
| `model` | `"sonnet"` | Model for every stage, as its runtime names it: for `claude-code`, an alias (`sonnet`, `opus`, `haiku`) or a full name. |
| `effort` | `null` | Reasoning effort for every stage; `null` is the runtime's default. See [Agents](#agents). |
| `setup` | `[]` | Shell commands that install dependencies, run before the agent and the checks. A service one starts in the background keeps running for both. |
| `checks` | `[]` | Commands that decide whether a change is acceptable, and where each writes its results. See [Checks](checks.md#checks). |
| `parallel_checks` | `false` | Run each check, or each `group`, in a job of its own. See [Parallel checks](checks.md#parallel-checks). |
| `cache` | `[]` | Caches to restore before `setup`. See [Caches](#caches). |
| `evidence.artifacts` | `[]` | CI artifacts to download for the agents, from the CI runs an issue names. See [Evidence from CI runs](checks.md#evidence-from-ci-runs). |
| `stages` | see [Stages](#stages) | Per-stage agent, model, effort and timeout. |
| `profiles` | `{}` | Stage settings for kinds of issues, chosen for each issue. See [Profiles](#profiles). |
| `default_profile` | `null` | The profile used when no plan chose one. Required with `profiles`. |

### What NexKit does by itself

| Key | Default | Meaning |
|---|---|---|
| `fix.max_auto_rounds` | `2` | Repair rounds NexKit may start by itself per pull request, from 0 to 10. Rounds people request do not count. See [Diagnosis rounds](failure-handling.md#diagnosis-rounds). |
| `merge.auto` | `false` | Merge (squash) when every check passes and the AI review approves. See [Automatic merge](merges-and-waits.md#automatic-merge). |
| `merge.after_workflows` | `[]` | Workflow files, like `["ci.yml"]`, that NexKit starts on the base branch after it merges. File names only, each listed once. `{"workflow": "ci.yml", "every": 5}` starts `ci.yml` once 5 commits reached the base branch since its latest run there, from 1 to 1000; a file name alone is `"every": 1`. See [Running a workflow every few merges](merges-and-waits.md#run-a-workflow-every-few-merges). |
| `conflicts.auto_resolve` | `false` | Start a fix round by itself when a NexKit pull request conflicts with its base branch. See [Conflicts with the base branch](merges-and-waits.md#conflicts-with-the-base-branch). |
| `conflicts.max_rounds` | `3` | Those rounds per pull request, from 1 to 10, apart from `fix.max_auto_rounds`. A behind branch's updates have the same limit, counted apart. |
| `usage_limit.resume` | `true` | Run the same command again after the usage limit resets. See [Usage limits](merges-and-waits.md#usage-limits). |
| `usage_limit.retry_minutes` | `60` | When the reset time is unknown, try again after this many minutes, from 1 to 1440. |
| `usage_limit.wait_minutes` | `330` | Wait for the reset when it is at most this many minutes away, from 0 to 330; `0` leaves it to the hourly schedule. |
| `retry.wait_minutes` | `[15, 30, 60]` | After a transient error, run the same command again after each wait in turn: at most 10 waits, each 0 to 330 minutes. See [Transient errors](merges-and-waits.md#transient-errors). |
| `close_parent_issues` | `false` | Close a parent issue when its last open sub-issue closes, if one was completed. See [Parent issues](merges-and-waits.md#parent-issues). |
| `autopilot.enabled` | `false` | Work through the open issues in scope without commands. See [Autopilot](autopilot.md#autopilot). |
| `autopilot.scope` | `"milestone"` | `"milestone"` takes the open issues of the earliest open milestone; `null` takes every open issue. |
| `autopilot.max_parallel` | `null` | Issues in scope with a run or an open pull request at once, from 1 to 100; `null` means no limit. |
| `autopilot.lost_after_minutes` | `30` | How long autopilot waits before restarting a command whose run it cannot read, from 5 to 1440. See [Commands autopilot starts](autopilot.md#commands-autopilot-starts). |
| `autopilot.answer` | `"never"` | `"recommended"` takes each question's recommended option, if every question has one; `"never"` leaves all to a person. |
| `autopilot.priority` | `["nexkit:ci", "nexkit:dependabot", "nexkit:flaky"]` | Labels, highest first, whose issues go before the others. See [Labels](autopilot.md#order-issues-and-steer-them-with-labels). |
| `autopilot.labels` | `{}` | `{"wave": N}` holds an issue until the lower waves of its milestone close; `{"hold": true}` makes autopilot start nothing for it. See [Labels](autopilot.md#order-issues-and-steer-them-with-labels). |
| `autopilot.trusted_workflows` | `[]` | Workflow files, such as `["docs-audit.yml"]`, whose issues autopilot takes. See [Issues from a workflow](autopilot.md#issues-from-a-workflow). |
| `autopilot.dependabot` | `null` | The lowest Dependabot alert severity that gets an issue: `"low"`, `"medium"`, `"high"` or `"critical"`. `null` opens none. See [Dependabot advisories](autopilot.md#dependabot-advisories). |
| `autopilot.watch_workflows` | `[]` | Workflow files, such as `["ci.yml"]`, whose default-branch runs autopilot watches. File names only, each listed once, and none also in `merge.after_workflows`. See [Watch CI on the default branch](autopilot.md#watch-ci-on-the-default-branch). |
| `notify` | `[]` | GitHub logins to mention when a run needs a person, such as `["owner"]`, each listed once. See [Mentions](merges-and-waits.md#mentions). |

### Limits and safety

| Key | Default | Meaning |
|---|---|---|
| `limits.setup_timeout_minutes` | `30` | Time each `setup` command may take, from 1 to 120. |
| `limits.max_patch_mb` | `5` | Largest change an implement or fix round may publish, in megabytes, from 1 to 50. |
| `protected_paths` | `[".github/", ".nexkit/"]` | Path prefixes the agent may not change. Both defaults are required; you may add more. |
| `review.checklist` | `[]` | Rules that every plan and review answers one by one. `{"text": …, "person": true}` marks one a person decides. See [Review checklist](#review-checklist). |
| `transcript` | `true` | Write the agent's transcripts (`transcript.jsonl`, `transcript.md`) into the `nexkit-agent` and `nexkit-review` artifacts. See [Logs and transcripts](#logs-and-transcripts). |
| `log` | `{"tool_output": "truncated"}` | How the agent and review jobs print tool calls. See [Logs and transcripts](#logs-and-transcripts). |
| `github_app` | none, required | The App NexKit acts as: its `slug` (in `github.com/apps/<slug>`), and the secrets that hold its id (`app_id_secret`) and private key (`private_key_secret`). See [The GitHub App](#the-github-app). |

## Caches

Without caches, every agent and `verify` job installs dependencies from scratch. With them, both restore each entry before `setup`, so `setup` adds only what changed. NexKit only restores them.

```json
"cache": [
  {"name": "npm", "paths": ["~/.npm"], "key_files": ["web/package-lock.json"]}
]
```

- `name`: short lowercase identifier, part of the key. Two names cannot be the same, or one another followed by `-`.
- `paths`: what to restore, as for `actions/cache`. Each path starts with `~/` or `/`; a `!` before it excludes. A path inside the repository would not land where your workflow saved it, since NexKit checks the repository out in a subdirectory. Cache what lives outside the repository: package manager caches (`~/.npm`, `~/.cargo/registry`), toolchains (`~/.rustup`, an SDK under `~`) and downloaded browsers (`~/.cache/ms-playwright`).
- `key_files`: patterns inside the repository, as for `hashFiles`, usually lock files. Their contents decide the key; `!` excludes.
- At most 8 entries. The agent job restores them for `go` and fix rounds; a plan runs no `setup`.

For each entry, NexKit looks up this key, or else restores the newest cache whose key starts with `nexkit-<runner.os>-<name>-`. With an older cache, `setup` installs what changed since:

```text
nexkit-<runner.os>-<name>-<hashFiles(key_files)>
```

Your base-branch workflow saves the caches with NexKit's action, which reads the entries from `.nexkit/config.json`. Add one step after the checkout and before your setup, at the tag your NexKit workflow uses:

```yaml
- uses: actions/checkout@v4
- uses: phuongnse/nexkit/cache@vX.Y.Z
- run: scripts/setup.sh
```

The action saves each entry at the end of a successful job when its key had no cache, on the base branch only, where NexKit can see it. Elsewhere it only restores, so your CI starts warm there too. For NexKit to find what it saves:

- The step comes before your setup, so the key files are hashed as committed.
- The job runs on the runner that [supported versions](setup.md#supported-versions) names, or on `ubuntu-latest`.
- With the checkout in a folder, name it with `repo:`. On a schedule, give the default branch with `base: main`, or the action only restores.

`nexkit doctor` reports a ✗ when `cache` is set and no workflow saves the caches. A hand-written `actions/cache` step that repeats an entry exactly also works, and a key that starts with `nexkit-<runner.os>-` passes doctor, which suggests the action instead.

NexKit never saves a cache itself: its agent and `verify` jobs run code the agent wrote, in the base branch's cache scope, where a saved cache would reach your CI too (see [Tokens and secrets](architecture.md#tokens-and-secrets)).

A miss is not a failure: neither a missing cache nor a failed restore fails a run. The *Restore caches* step lists each entry, with the key it looked for, as restored, restored from an older key, or missed.

## Review checklist

Rules that live only in CLAUDE.md or AGENTS.md rely on the agent's memory. `review.checklist` turns each rule into a question that needs an answer:

```json
"review": {
  "checklist": [
    "Every doc section the change makes false is fixed in the same change",
    "A new setting has a default that keeps today's behaviour",
    {"text": "The change adds no exception to a check and loosens none", "person": true}
  ]
}
```

- **The plan** states how it meets each item, in its *Checklist* section. A plan that leaves an item out is still posted, because the review decides.
- **The review** answers each item as `met`, `not_met` or `not_applicable`, with its evidence from the diff.
- **An item not met** requests changes as a blocking finding does, whatever verdict the review returned, so an automatic fix round addresses it, within `fix.max_auto_rounds`.
- **An item a person decides**, written `{"text": "...", "person": true}`, is one a fix cannot meet without undoing the change, such as one that accepts a risk. It is marked ⚖️ when not met and starts no fix round of its own, though blocking findings or failing checks beside it still start one. When nothing else blocks, the round ends `ready`, `nexkit/review` fails with "A person decides …", and `notify` hears once. A writer's approval of that commit accepts it. An approval of an older commit does nothing, and a new commit needs a new review and a new approval. See [Review](stages.md#review).
- **A review that leaves an item out** is incomplete: it gives no verdict, nothing merges, `nexkit/review` shows an error, and `/nexkit review` tries again.

Write each item as something an agent can check in the code and change, in at most 300 characters; a list holds at most 20. An item about what agents cannot change, such as the pull request's text or an approval, can never be met. A list stays short and covers more when each item names the doc, or the section, that holds a kind of rules, so a new rule goes into that doc, not into the list. An empty list leaves plans and reviews as they are.

## Agents

An agent is a runtime, the CLI that runs the tool loop, paired with a provider, which serves the model and authenticates it. Stages choose a declared agent by name. `nexkit init` declares `claude`, Claude Code with a Claude subscription token. Declare more, such as a second account for some stages:

```json
"agents": {
  "claude": {"runtime": "claude-code", "provider": "anthropic", "oauth_token_secret": "CLAUDE_CODE_OAUTH_TOKEN"},
  "team": {"runtime": "claude-code", "provider": "anthropic", "api_key_secret": "TEAM_ANTHROPIC_KEY"}
}
```

- An agent name is a short lowercase identifier. `runtime` and `provider` are required. The other keys are `fallback` (see [Fallback agents](#fallback-agents)) and the provider's settings.
- `agent` can be set at the top level, in a stage or in a profile's stage. Wherever it is set, `model` must be set next to it, since a model name means something only to its agent.
- Each runtime checks the settings of every stage it runs, in every profile. A setting it cannot honour, such as an unknown effort level, is a configuration error.

The runtimes and providers that NexKit supports and tests are:

| Runtime | Providers | `effort` |
|---|---|---|
| `claude-code` | `anthropic` | `low`, `medium`, `high`, `xhigh`, `max` |

Every runtime counts tokens the same way; see [Tokens](logs-and-artifacts.md#tokens).

| Provider | Settings | Secret |
|---|---|---|
| `anthropic` | none | Exactly one of `oauth_token_secret`, a Claude subscription token from `claude setup-token`, and `api_key_secret`, an Anthropic API key. Claude Code receives it under its own variable, whatever the secret's name. |

`claude-code` reports usage limits; see [Usage limits](merges-and-waits.md#usage-limits).

### Fallback agents

An agent can name other agents that take over at a usage limit, such as an Anthropic API key behind a Claude subscription:

```json
"agents": {
  "claude": {"runtime": "claude-code", "provider": "anthropic", "oauth_token_secret": "CLAUDE_CODE_OAUTH_TOKEN", "fallback": ["claude-api"]},
  "claude-api": {"runtime": "claude-code", "provider": "anthropic", "api_key_secret": "ANTHROPIC_API_KEY"}
}
```

- A stage starts on its own agent. Only a usage limit on that run starts it again, from the beginning, on the next agent of `fallback`. Each later run starts on the agent itself. When every agent is at its limit, the run pauses until the earliest reset (see [Usage limits](merges-and-waits.md#usage-limits)).
- Nothing else moves to a fallback: an error, a timeout or a `blocked` result ends the stage as usual.
- Before implement or fix starts again, NexKit resets the checkout to the setup baseline, or in a fix round to the base branch merge with its conflicts, dropping what the agent at its limit changed.
- Fallbacks use the same runtime. Only the stage's own agent's list counts.
- Each agent's run gets at most `timeout_minutes`. The stage gets `timeout_minutes` for each agent in the list, up to 340 minutes for a stage, and a fallback gets only what is left: with `timeout_minutes` 200 and one fallback, at most 140 minutes. A fallback with under a minute left is skipped, as are the agents after it.
- A fallback's secrets count toward the 8 per job, and `nexkit doctor` checks them. A fallback whose secret is unset is skipped, and the run summary says so.
- `fallback` is a non-empty list of other agents, each named once. It is rejected for a runtime that does not report usage limits.

The run comment names each stage's agent and model, for example "**Agents:** implement `claude-api` (`claude-sonnet-5-5`) after `claude` (`claude-sonnet-5-5`) hit its usage limit · review `claude` (`claude-opus-5-5`)".

### Settings and secrets

A provider declares its secret settings: keys, and anything that identifies your account, such as an endpoint. The configuration holds only each secret's name, in a key ending in `_secret`. Names may not start with `GITHUB_` or `NEXKIT_`, except that the `github_app` secrets may start with `NEXKIT_`, such as `NEXKIT_APP_ID`. The App's secrets may never start with `GITHUB_` or be an agent's secret. Values that are not secret names, such as a key pasted into the configuration, are rejected. `nexkit doctor` checks that each secret is set and that the workflow passes it. See [Secrets](security.md#secrets).

## Stages

Each stage can set its own agent, model, effort and timeout. Fix rounds use the `implement` settings.

```json
"stages": {
  "implement": {"model": "opus", "timeout_minutes": 45}
}
```

`triage` is a fourth stage, allowed only with `profiles`. Each stage accepts:

| Key | Meaning |
|---|---|
| `agent` | Overrides the top-level `agent` (see [Agents](#agents)). |
| `model` | Overrides the top-level `model`. |
| `effort` | Overrides the top-level `effort`. |
| `timeout_minutes` | Stop the agent after this long: plan 15, implement 45, review 20 and triage 5 by default; triage at most 30, other stages at most 340. |

## Profiles

Profiles let a repository use cheaper models on easy issues and stronger ones on hard issues, picked for each issue.

```json
"stages": {
  "triage": {"model": "claude-fable-5-1"}
},
"default_profile": "standard",
"profiles": {
  "standard": {"when": "Clear spec, one layer.", "stages": {"plan": {"model": "claude-opus-5-5"}, "implement": {"model": "claude-sonnet-5-5"}}},
  "hard": {"when": "Touches security or access control.", "stages": {"plan": {"model": "claude-fable-5-1"}, "implement": {"model": "claude-opus-5-5", "timeout_minutes": 60}}}
}
```

- A profile name is a short lowercase identifier. Its `when` text tells triage which issues belong in it. Optional `stages` takes the keys of the top-level `stages`, for `plan`, `implement` and `review`.
- Settings are layered: the top-level `agent`, `model` and `effort`, then `stages.<stage>`, then `profiles.<profile>.stages.<stage>`. What a profile leaves out comes from `stages`.
- `stages.triage` takes the top-level `agent`, `model` and `effort` unless it sets its own. A profile cannot set it, because triage runs before there is a profile.
- `default_profile` is used when no plan chose a profile and none is kept: `/nexkit go` without a plan, a plan that chose none, and a first plan whose triage failed. A later plan whose triage fails keeps the previous plan's profile (see [Triage](agents-and-profiles.md#profiles)). The cheapest profile is a safe choice, since a failure costs least.
- Write `when` in terms an issue shows: the system parts it touches and how clear the request is. Triage reads only the issue and its discussion.

### Writing profiles

- Order profiles by risk and novelty: the costlier a mistake, and the less the repository has done such work before, the stronger the profile.
- Keep the cheap profile's `when` narrow, naming only work the repository already does. Anything else goes to the stronger profile.
- Make plan and review at least as strong as implement.
- Say in `when` what a mistake would cost, not where the code is. Name no files or milestones; they go stale.
- Compare failures per profile: a cheap profile that fails more often than a stronger one has a `when` that is too wide. A failure is a round that stopped on an error, ran out of time or failed its checks.
- Look at the profiles again when a new kind of work starts and when new models come out, and check whether newer models make a profile's models out of date.

## Logs and transcripts

```json
"transcript": false,
"log": {"tool_output": "none"}
```

- `transcript`: `false` stops writing the transcripts, so the artifacts hold only the prompt, context, result and patch. Consider it for a public repository: anyone signed in to GitHub can download artifacts for 14 days.
- `log.tool_output`: `"truncated"` (default) prints each tool call as a collapsible group, with its input and the first and last 20 lines of its output. `"none"` prints one line per message and tool call, without output.

Both are redacted either way. See [Read a run's logs and artifacts](logs-and-artifacts.md) for what they hold.

## Secrets

`nexkit init` writes `secrets: inherit` into `.github/workflows/nexkit.yml`, so the pipeline reads each agent's secrets by the names in `.nexkit/config.json`. A job gets only the secrets of the agents its stages use, at most 8 per job (see [Secrets](security.md#secrets) and [Tokens and secrets](architecture.md#tokens-and-secrets)). An older workflow that lists secrets one by one can pass only `CLAUDE_CODE_OAUTH_TOKEN`, `ANTHROPIC_API_KEY`, `NEXKIT_APP_ID` and `NEXKIT_APP_PRIVATE_KEY`; `nexkit doctor` says when an agent or the App needs `secrets: inherit`.

| Secret | Required | Used by |
|---|---|---|
| The names an agent's `*_secret` keys give | for each agent a stage uses | Agent and review jobs, for that agent's stages. For `anthropic`: the subscription token (`claude setup-token`) or the API key. |
| The names `github_app` gives, such as `NEXKIT_APP_ID` and `NEXKIT_APP_PRIVATE_KEY` | yes | The step of each job that mints its write token, and nothing else. See [The GitHub App](#the-github-app). |

## The GitHub App

NexKit acts on GitHub only as a GitHub App. Its pushes and merges start your workflows, its runs send `workflow_run`, and it can change `.github/workflows/`, none of which the Actions token (`github.token`) may do. The App belongs to no person; its tokens expire within an hour. Each owner brings an App of their own.

`nexkit init` creates the first App with GitHub's manifest flow: your browser opens a page with the permissions below, you confirm the name, and the App id and private key go into the repository's secrets. Install the App at the link it prints. "NexKit" is taken, so the page proposes "NexKit <owner>", or choose a name with `nexkit init --app-name NAME`. Its comments show as `<slug>[bot]`.

Other repositories need the key set by hand, since GitHub shows a key only once.

1. Install the App on the repository, at `https://github.com/apps/<slug>/installations/new`.
2. Open the App's settings page, `https://github.com/settings/apps/<slug>` (or `https://github.com/organizations/<org>/settings/apps/<slug>`). The App ID is under *About*, and *Generate a private key* under *Private keys*. Do not use the installation page, `https://github.com/settings/installations/<id>`, which shows neither.
3. Run `nexkit init --app-id ID --app-private-key FILE`, which checks that the App is installed and sets both secrets. An App can hold several private keys, so a new one leaves the other repositories working.

An organization can set both as organization secrets once, then run `nexkit init --app-slug SLUG` in each repository. If either secret is missing, that command stops before it writes anything and prints the links and command above. When GitHub cannot say whether the secrets exist, it goes on, and `nexkit doctor` checks them later.

Each job asks for only the permissions it uses:

| Permission | Level | For |
|---|---|---|
| Actions | write | Starting rounds, sweeps and `merge.after_workflows`, and stopping rounds; reading runs |
| Checks | read | Failures of required checks and of default-branch runs |
| Contents | write | Pushing branches, merging pull requests |
| Issues | write | Comments, labels, reactions; opening and closing issues |
| Pull requests | write | Opening, updating and reviewing pull requests |
| Commit statuses | write | `nexkit/checks` and `nexkit/review` |
| Workflows | write | Pushing and merging changes to `.github/workflows/` |
| Dependabot alerts | read | Only with [`autopilot.dependabot`](autopilot.md#dependabot-advisories); `nexkit init` leaves it out. |

Each job that writes mints its installation token in a step of its own, with [`actions/create-github-app-token`](https://github.com/actions/create-github-app-token). [Tokens and secrets](architecture.md#tokens-and-secrets) lists the token each job holds. The `agent` and `review` jobs read with `github.token`, so the workflow file still grants read permissions.

`nexkit doctor` checks the settings, the secrets and the App's permissions. Only the App can say where it is installed, so `nexkit doctor --app-id ID --app-private-key FILE` also checks its installation; without that option, doctor says it could not tell. A run without `github_app`, or one that gets no token, stops at its start and says what to do.

- **Your CI runs what agents wrote.** NexKit's pushes start your `pull_request` and `push` workflows on code an agent wrote. Give them only what they need, with `permissions:` or a read-only default under *Settings → Actions → General*, as for a contributor's pull request. Their secrets are reachable from that code.
- **Comments of the Actions bot.** NexKit counts markers only in what its App wrote and no one else changed, so what the Actions bot wrote proves nothing. See [The Actions bot](security.md#the-actions-bot).

## Reviewing your own pull requests

NexKit's agents may not change `protected_paths`, so a change to `.github/` or `.nexkit/`,
such as a NexKit upgrade, is a person's pull request. Comment `/nexkit review` on it, from an
account with write access. NexKit runs its checks and its review on the head and sets
`nexkit/checks` and `nexkit/review`, and reviews the protected paths like any other code.
See [A person's pull request](stages.md#a-persons-pull-request).

A repository whose default-branch rules require those statuses needs no admin bypass: comment the command, read the review, and merge. A new commit needs the command again. The run never pushes, starts a fix round or merges, also with `merge.auto` on.

### CI that runs the same checks

Many CI workflows run on every push, as the only check of a person's branch. With `/nexkit review`, the `checks` commands then run twice: in CI and in NexKit's `verify`. `nexkit doctor` names each workflow whose `run` steps call a `checks` command and whose `push` trigger reaches branches other than the default and `nexkit/`, or whose `pull_request` trigger runs for pulls into the default branch. Let it run on the default branch only, and on a pull request only when it changes the workflow itself:

```yaml
on:
  push:
    branches: [main]
  pull_request:
    paths: [.github/workflows/ci.yml]
```

When the default branch's rules require that workflow's jobs, require `nexkit/checks` and `nexkit/review` instead. A workflow that runs other commands than `checks`, such as a deployment, needs no change, nor does a CodeQL scan (`github/codeql-action`).

## Workflow file

`nexkit init` writes `.github/workflows/nexkit.yml`, which calls `phuongnse/nexkit/.github/workflows/pipeline.yml` at a fixed release tag. Its triggers start NexKit for these events:

| Trigger | Starts NexKit for |
|---|---|
| `issue_comment` | A comment that starts with `/nexkit`, on an issue or a pull request. |
| `pull_request_review` | A writer's *Request changes* review, or an approval that merges a pull request GitHub refused to merge, on a `nexkit/` branch. See [Merge after a person's part](merges-and-waits.md#merge-after-a-persons-part). |
| `issues` | A closed issue (for `close_parent_issues` and `autopilot`), and an opened, reopened, milestoned, labelled or unlabelled issue (for `autopilot`). |
| `milestone` | A closed milestone (for `autopilot`, when the next one comes into scope). |
| `push` | A push to the default branch (for `conflicts.auto_resolve`). |
| `schedule` | An hourly run, for `usage_limit.resume`, `retry.wait_minutes`, `conflicts.auto_resolve` and `autopilot`. |
| `workflow_run` | A finished default-branch run of a workflow in `merge.after_workflows` or `autopilot.watch_workflows`, for `autopilot`. See [When a finished run is noticed](autopilot.md#when-a-finished-run-is-noticed). |
| `workflow_dispatch` | A run that a person starts by hand, or that NexKit starts with its `auto` input set, for automatic, conflict, resumed, retried and autopilot runs. |

With those settings off, these events start short runs that end at once, so remove the triggers you do not use. Issue and milestone events start a sweep, even with the `null` scope; only `autopilot.priority` and `autopilot.labels` need label events. Runs for one work item queue up: see [One run at a time](how-it-works.md#one-run-at-a-time).

The first job, `item`, names each run's work item: `nexkit item`, at the release tag, with a read-only token and no App key. `nexkit doctor` reports a workflow without it, as its runs may overlap.

To upgrade, change the three refs that [the upgrade steps](#upgrading-from-earlier-releases) name, or rerun `nexkit init --force --kit-ref vX.Y.Z` and restore your config. `nexkit doctor` reports a problem when the refs differ, and mentions a newer release without failing.

NexKit's pull requests come from `nexkit/issue-<number>` branches. The job's `if:` checks the branch for those reviews and approvals. A `/nexkit` comment gets through on any pull request, and `route` says what it does there.

## Upgrading from earlier releases

A person makes the upgrade in one pull request, as the workflow file and `.nexkit/` are protected:

1. Read the notes and changelog of every release after the pinned one; each lists its upgrade steps.
2. Pin the `uses:` ref, `nexkit_ref` and the `ref:` of the `item` job's checkout in the workflow file to the new tag.
3. Compare this page's tables and sections at the old and new ref, and set each new key or value the repository needs, such as its own CI workflow or artifact names.
4. Check that the workflow file grants every permission the release asks for.
5. Run `nexkit doctor` in the checkout of that pull request's branch, and fix every ✗ line. It runs the release the workflow now pins (see [Local commands](commands.md#local-commands)).
6. Comment [`/nexkit review`](#reviewing-your-own-pull-requests) on the pull request, which checks and reviews it.

A configuration from an earlier release that no longer fits is rejected, with what to change.

### Moving to the GitHub App

NexKit now writes only as a [GitHub App](#the-github-app), so an existing repository needs one to upgrade. Runs of the new release stop at their start without it, and `publish.push_token_secret` is refused.

Do this between rounds. NexKit no longer reads earlier releases' comments: a planned issue is planned again, a pull request starts its automatic rounds afresh, and a run under way is not picked up. Close the bug issues that autopilot opened as the Actions bot; the next failure opens a new one. Do not close the parts an earlier release created, each with planned work and an open pull request on its `nexkit/issue-<n>` branch. `nexkit status` lists them under *Needs a person*. [`/nexkit trust`](autopilot.md#vouching-for-an-issue) on a part makes autopilot carry it on; each part needs its own comment, even when a writer opened its parent.

1. Create the App once per owner. Run `nexkit init --force` in a clone and let it create the App, then restore your `.nexkit/config.json` and workflow file and keep only the new `github_app` block. By hand, create an App with the [permissions above](#the-github-app), no webhook, and *Only on this account*, and generate a private key.
2. Install the App on the repository.
3. Set the secrets, with `nexkit init --force --app-id ID --app-private-key FILE` or `gh secret set NEXKIT_APP_ID` and `gh secret set NEXKIT_APP_PRIVATE_KEY < key.pem`.
4. In `.nexkit/config.json`, remove `publish` and add `github_app`:

   ```json
   "github_app": {
     "slug": "<the App's slug>",
     "app_id_secret": "NEXKIT_APP_ID",
     "private_key_secret": "NEXKIT_APP_PRIVATE_KEY"
   }
   ```

5. In the workflow file, `permissions:` may shrink to `contents`, `issues`, `pull-requests`, `actions` and `checks`, all `read`, as `nexkit init` writes it. A workflow that lists secrets one by one passes `NEXKIT_APP_ID` and `NEXKIT_APP_PRIVATE_KEY`.
6. Delete what the App makes unnecessary: the `NEXKIT_PUSH_TOKEN` secret and the personal token behind it, each `nexkit-sweep` job, the workaround that left NexKit's branches out of your CI, and *Allow GitHub Actions to create and approve pull requests* if nothing else needs it.
7. Add the App to the bypass list of any rule that the Actions token passed by another way, and check the rules that restrict who may push.
8. Expect more of your own CI: pushes and pull requests by NexKit now start it. A workflow listed in `merge.after_workflows` also starts from a merge when it has a `push` trigger for the default branch, so remove one of the two. `nexkit doctor` names each such workflow by `branches`, by a `branches-ignore` that leaves the default branch out, or by no filter.

### Wave labels replace the last-in-milestone label in 7.0

NexKit 6.x could hold an issue until the rest of its milestone closed, with `autopilot.last_in_milestone_label`. NexKit 7.0 rejects a label name there and says what to set instead. `"last_in_milestone_label": null`, as the full example of 6.x showed, is still accepted and does nothing. Remove the key, and give the label a wave in `autopilot.labels`:

```json
"autopilot": {"labels": {"<label>": {"wave": 1}}}
```

Issues with that label then run side by side, so a higher wave orders them. See [Labels](autopilot.md#order-issues-and-steer-them-with-labels).

### Money limits removed

NexKit rejects `max_budget_usd` in every stage and profile stage, since it sets no money limit. Remove the key, and lower `timeout_minutes`, which limits each agent's run, where a stage needs a tighter limit. See [Stages](#stages).

### Label scope removed in 5.0

NexKit 4.x could limit autopilot to the open issues with one label (`"scope": "label"` with `autopilot.label`). NexKit 5.0 rejects both and says what to set instead. `"label": null`, as the full example of 4.x showed, is still accepted and does nothing. Set `autopilot.scope` to `null`, which takes every open issue ordered by *blocked by* relationships, or to `"milestone"`, and remove `autopilot.label`. Issues for CI failures no longer get a scope label.

### Codex removed in 4.0

NexKit 4.0 supports and tests only Claude Code, so an agent with `"runtime": "codex"` or `"provider": "azure-openai"` is rejected. Remove such agents from `agents`, and give each stage or profile that chose one a Claude agent and model, such as `"review": {"agent": "claude", "model": "claude-opus-5-5"}`, or drop `agent`. The Azure secrets are no longer read; delete them unless something else uses them.

### Agents are declared

Every agent is declared in `agents`, so the configuration shows every secret NexKit reads. A configuration without `agents` is rejected, with what to add:

```json
"agents": {
  "claude": {"runtime": "claude-code", "provider": "anthropic", "oauth_token_secret": "CLAUDE_CODE_OAUTH_TOKEN"}
}
```

With an Anthropic API key, write `"api_key_secret": "ANTHROPIC_API_KEY"` instead of `oauth_token_secret`.

### Keys renamed in 2.0

NexKit 1.10 and earlier had three of these keys at the top level. Each is now rejected with its new name:

| Before | Now |
|---|---|
| `"max_auto_fixes": 2` | `"fix": {"max_auto_rounds": 2}` |
| `"auto_merge": true` | `"merge": {"auto": true}` |
| `"after_merge_workflows": ["ci.yml"]` | `"merge": {"after_workflows": ["ci.yml"]}` |
