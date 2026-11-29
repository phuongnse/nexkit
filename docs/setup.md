# Set up a repository

This page is for a person who sets NexKit up on a repository. After it, NexKit runs there: it plans, implements, checks and reviews the issues you ask it to.

## What you need

- A GitHub repository with a test or lint command that can run on `ubuntu-24.04`.
- A credential for each agent, stored as a repository secret that `.nexkit/config.json`
  names. `nexkit init` declares one agent, `claude`: Claude Code with a Claude Pro or Max
  subscription token from `claude setup-token` in `CLAUDE_CODE_OAUTH_TOKEN`; an Anthropic
  API key works too.
- Optionally, more agents for some stages, such as a second Claude account or an API key
  that takes over at a usage limit (see [Agents](configuration.md#agents)). Claude
  Code is the one runtime NexKit supports and tests today.
- No server or self-hosted runner. Everything runs on GitHub-hosted runners, which are
  free for public repositories.

## Set up with Claude Code

Install the plugin once:

```text
/plugin marketplace add phuongnse/nexkit
/plugin install nexkit@nexkit
```

Then open Claude Code in your repository and run `/nexkit:setup`. It finds your test
commands, creates the GitHub App that NexKit acts as, writes the two NexKit files, helps you
add the secret and runs `nexkit doctor`.

## Set up by hand

```sh
pipx install git+https://github.com/phuongnse/nexkit@v6.13.1   # or run bin/nexkit from a clone
cd your-repository
nexkit init --check "test=npm test" --check "lint=npm run lint" --setup "npm ci"
                                         # opens your browser to create the GitHub App, then
                                         # install it on the repository at the link it prints
claude setup-token                       # copy the token it prints
gh secret set CLAUDE_CODE_OAUTH_TOKEN    # paste it when asked
git add .nexkit .github/workflows/nexkit.yml && git commit -m "Add NexKit" && git push
nexkit doctor
```

One install of `nexkit` serves every repository, and [Which release a local command runs](commands.md#which-release-a-local-command-runs) says which release each command runs there.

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
[The GitHub App](configuration.md#the-github-app).

## The configuration nexkit init writes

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
[configuration reference](configuration.md).

## Supported versions

Everything the pipeline installs is pinned to the version NexKit was tested with, so a
release never changes underneath you. New agent versions still arrive quickly: a weekly
job proposes the newest stable version of each runtime, CI tests it with the real CLI, and
a new NexKit release ships it.

| Dependency | Supported | Tested |
|---|---|---|
| Platform | GitHub and GitHub Actions | |
| Runner | GitHub-hosted `ubuntu-24.04` | `ubuntu-24.04` |
| Claude Code | the version pinned in [`nexkit/__init__.py`](../nexkit/__init__.py), installed by the pipeline | that version, with a live smoke test |
| Python for NexKit in the pipeline | 3.12, installed without changing your project's Python | 3.12 |
| Python for the `nexkit` CLI on your machine | 3.12 or newer | 3.12 |

Your project's own commands (`setup`, `checks`) use whatever tools they install on
`ubuntu-24.04`.
