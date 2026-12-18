---
name: setup
description: Set up the NexKit pipeline in the current GitHub repository - choose check commands, install the config and workflow, add the agents' credentials and verify. Use when the user asks to install, configure or repair NexKit for a repository.
---

# Set up NexKit in this repository

This page is for a person who can change the repository's settings and secrets. After its steps,
NexKit adds one workflow (`.github/workflows/nexkit.yml`) and one config file
(`.nexkit/config.json`). Collaborators then comment `/nexkit plan`, `/nexkit go` and
`/nexkit trust` on issues, and `/nexkit fix` and `/nexkit review` on NexKit's pull requests.
`/nexkit review` also works on a person's own pull request.

Run the NexKit CLI that ships with this plugin as
`python3 <base directory of this skill>/../../cli/nexkit`. It needs Python 3.12 or newer and no
packages. If the installed Python is older, ask the user to install that version or a newer one
first. Below, `nexkit` means that command. Show the user what you will change before you change
files or repository settings, and wait for confirmation.

1. **Check prerequisites.** The current directory must be a git repository whose `origin` is on
   GitHub, and `gh auth status` must succeed. The pipeline runs on GitHub-hosted `ubuntu-24.04`
   runners.

2. **Find the setup and check commands.** Read the README, the package manifests
   (`package.json`, `pyproject.toml`, `go.mod`, `*.csproj`, `Makefile`, ...) and the CI workflows.
   Propose:
   - `setup`: commands that install dependencies on a fresh `ubuntu-24.04` runner, such as
     `npm ci` or `python3 -m pip install -r requirements.txt`.
   - `checks`: non-interactive commands that must pass before a change can merge, usually tests
     plus lint. Each has a short lowercase name. Checks run with no secrets, so leave out
     anything that needs them ([Checks](../../docs/checks.md#checks)).

   If the repository has no tests yet, say so. NexKit can still run, but it cannot verify
   changes until a check exists, so suggest adding a test command first.

   For a check that is slow, writes result files, runs beside others or skips work that a change
   cannot affect, read [checks.md](checks.md) and offer its settings. A check that skips its own
   work compares with `NEXKIT_CHECK_VERIFIED_SHA`, never with `NEXKIT_VERIFIED_SHA`, which can name
   a round that never ran that check ([Skipping work that a change cannot affect](../../docs/checks.md#skipping-work-that-a-change-cannot-affect)).

3. **Choose the agents and models.** The default is the `claude` agent with `sonnet` for every
   stage. Mention that `opus` is stronger and costs more, and that each stage can be set apart
   in the config ([Stages](../../docs/configuration.md#stages)). NexKit supports and tests one
   runtime, Claude Code (`claude-code`), so offer no other. A `codex` agent in an existing config
   is rejected: remove it, and give its stages a Claude agent and model
   ([Codex removed in 4.0](../../docs/configuration.md#codex-removed-in-40)).

   Offer the optional settings in [agents.md](agents.md) where they fit: profiles for cheaper
   models on easy issues, the transcript setting for a public repository, and a fallback agent
   for a second Claude credential.

4. **Set up the GitHub App and write the files.** NexKit writes only as a GitHub App, one per
   owner for all their repositories. Before the command, ask whether the owner already has one,
   and wait for the answer.
   - Without an App, the command creates one: it opens the browser, the user confirms the name,
     and it stores the App id and private key as secrets. Never ask for them in the chat. The user
     installs the App on the repository in step 6.
   - With an App, the user installs it on this repository first. The command then takes
     `--app-id ID --app-private-key FILE`, which checks the installation and sets both secrets.
     The id and a new key are on the App's settings page, `https://github.com/settings/apps/<slug>`
     (for an organization, `https://github.com/organizations/<org>/settings/apps/<slug>`), not on
     the installation's page. With an organization's secrets, `--app-slug SLUG` is enough. The
     command stops and says what to do when the repository cannot read them.

   Run one command with the App flags of the case above, or with neither when the App is to be
   created:
   `nexkit init --check "test=<command>" [--check "lint=<command>"] [--setup "<command>"] --model <model> [--app-id ID --app-private-key FILE | --app-slug SLUG]`
   A check that needs more than a name and a command takes the flags in [checks.md](checks.md).

   Show the generated `.nexkit/config.json` and `.github/workflows/nexkit.yml`. The config declares
   the `claude` agent with `"oauth_token_secret": "CLAUDE_CODE_OAUTH_TOKEN"`. With an API key,
   change it to `"api_key_secret": "ANTHROPIC_API_KEY"`. The config names secrets,
   never values. Keep the workflow's `secrets: inherit`, so the pipeline
   reads secrets by those names, its `pull_request_target` trigger for pushes to pull
   request branches, and its first job, `item`, which names each run's work item.

5. **Add the agents' credentials** as repository secrets. With a Claude Pro or Max subscription,
   the user runs `claude setup-token` in their own terminal (in this session they can type
   `! claude setup-token`), then `gh secret set CLAUDE_CODE_OAUTH_TOKEN`. With an API key instead,
   run `gh secret set ANTHROPIC_API_KEY`, which a `claude-api` fallback also needs. Never ask the
   user to paste a token or key into the chat, or to put one in `.nexkit/config.json`.

6. **Install the GitHub App and check it.** A new App is installed on the repository at the link
   that `nexkit init` printed. Run `nexkit doctor`. Only with the key file,
   `nexkit doctor --app-id ID --app-private-key FILE`, can it check the installation.

   To change the App later, run `nexkit init --force` with the App flags and every flag from
   step 4. `--force` rewrites `.nexkit/config.json` from the flags alone, so repeat every flag,
   redo the settings added after step 4, and expect hand edits to the config to be lost.

7. **Offer the optional automation settings.** Automatic merges, autopilot and the other settings
   that let NexKit work without commands are in [automation.md](automation.md). Read it when the
   user wants any of them, offer only those that fit the repository, and say what each does.

8. **Commit to the default branch.** Comment events only run workflows from the default branch.
   Commit both files, directly or through a pull request, as the user prefers.

9. **Verify.** Run `nexkit doctor` and fix every ✗ line. Then suggest a first trial: open a small,
   well-defined issue and comment `/nexkit plan`.
