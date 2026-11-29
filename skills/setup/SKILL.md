---
name: setup
description: Set up the NexKit pipeline in the current GitHub repository - choose check commands, install the config and workflow, add the agents' credentials and verify. Use when the user asks to install, configure or repair NexKit for a repository.
---

# Set up NexKit in this repository

NexKit adds one workflow (`.github/workflows/nexkit.yml`) and one config file
(`.nexkit/config.json`). Collaborators then drive work with issue comments:
`/nexkit plan`, `/nexkit go` and `/nexkit trust` on issues, and on NexKit pull requests
`/nexkit fix` and `/nexkit review`; `/nexkit review` also works on a person's own pull request.

The NexKit CLI ships with this plugin. Run it as
`python3 <base directory of this skill>/../../bin/nexkit` (Python 3.12 or newer; no
packages needed). If the installed Python is older, ask the user to install 3.12 first.
Below, `nexkit` means that command.

Work through these steps in order. Show the user what you will change before changing
files or repository settings, and wait for confirmation.

1. **Check prerequisites.** The current directory must be a git repository whose
   `origin` is on GitHub, and `gh auth status` must succeed. The pipeline runs on
   GitHub-hosted `ubuntu-24.04` runners.

2. **Find the setup and check commands.** Read the README, package manifests
   (`package.json`, `pyproject.toml`, `go.mod`, `*.csproj`, `Makefile`, ...) and existing
   CI workflows. Propose:
   - `setup`: commands that install dependencies on a fresh `ubuntu-24.04` runner
     (for example `npm ci`, `python3 -m pip install -r requirements.txt`).
   - `checks`: non-interactive commands that must pass before a change can merge, usually
     tests plus lint. They run without secrets or network credentials, so leave out
     anything that needs them. Each check needs a short lowercase name. A slow check that
     covers only part of the repository can skip itself when `NEXKIT_BASE_SHA` is set and
     none of its paths changed, or, in later rounds, none changed since
     `NEXKIT_CHECK_VERIFIED_SHA`, the last commit on which that check passed with its
     command and setup. Never compare with `NEXKIT_VERIFIED_SHA` instead: that round may
     not have run the check, or ran another command (see the configuration reference,
     Checks). Offer `"slow": true` for a check that takes many minutes, such as
     end-to-end tests: the agent then runs only the tests in it that its change touches,
     and NexKit runs it in full after each round. Suggest saying in CLAUDE.md or AGENTS.md
     how to run part of it (see the configuration reference, Slow checks).
   - `results` for a check that writes traces, screenshots, test reports or logs, such as
     an end-to-end suite: the folders or files where it writes them, relative to the
     repository root (for example `["test-results", "playwright-report"]`). When the check
     fails, NexKit keeps them, at most 50 MB per check job when the checks run in one job, or
     25 MB per job with parallel checks, and the next fix round reads them first (see the
     configuration reference, Result files of failing checks).
   - `unaffected_by` for a check that never reads whole parts of the repository, such as
     an integration suite that docs, workflows or another app cannot affect: globs of
     those paths (for example `["docs/**", "**/*.md", "web/**", "!web/package.json"]`; a
     `!` pattern takes paths back out, and the last pattern that matches decides). When
     NexKit brings a branch up to date and the update changed only such paths since the
     check passed, the check gets no runner. Leave out paths it may read, and `.nexkit/**`
     unless it depends on nothing there (see the configuration reference, Checks that a
     change cannot affect).
   - `parallel_checks` when two or more checks take many minutes each, such as integration
     and end-to-end suites: each check, or each `group` of checks, then runs in a job of its
     own at once, so a round takes about as long as its slowest job. Group the quick checks
     (build, lint, unit tests) into one job, since every job runs `setup` again (see the
     configuration reference, Parallel checks).
   - `shards` for a suite the repository already splits, such as one listed as `e2e-1`,
     `e2e-2`, `e2e-3`, when a script of its own can print how many shards keep each under
     a time budget: `{"name": "e2e", "run": "<command>", "shards": {"count": "<command
     that prints N>", "max": <n>}}`. Each shard gets `NEXKIT_SHARD=k/N`; the script reads
     it to pick its part (see the configuration reference, Parallel checks).
     `nexkit init` does not write `shards`. Add it to `.nexkit/config.json` after step 4.
   If the repository has no tests yet, say so: NexKit can still run, but it cannot verify
   changes until a check exists. Suggest adding a test command first.
   If setup downloads toolchains or many dependencies, offer `cache` entries (see the
   configuration reference, Caches): each has a `name`, `paths` outside the repository
   (`~/.npm`, `~/.gradle/caches`) and the `key_files` that decide the key, such as lock
   files. NexKit only restores them. The repository's own CI on the default branch saves
   them with one step before its setup, `uses: phuongnse/nexkit/cache@<the tag of the
   NexKit workflow>`, which reads the entries from the config, so they are stated once;
   offer that change to the CI workflow too. `nexkit init` does not write `cache`; add it
   to `.nexkit/config.json` after step 4.

3. **Choose the agents and models.** Default: the `claude` agent with `sonnet` for every
   stage. Mention that `opus` gives stronger results at a higher cost, and that each stage
   can be set separately in the config (see the configuration reference in the NexKit
   repository).
   If the user wants to save cost on easy issues, offer `profiles`: for example a cheap
   `standard` profile and a stronger `hard` one, each with a `when` text that describes
   its issues in terms an issue shows (the parts of the system it touches). Set
   `default_profile` to the cheapest one. A triage call then picks the profile at every
   `/nexkit plan`, the plan comment shows it, and a collaborator changes it with
   `/nexkit plan <request>`. `nexkit init` does not write profiles; add them to
   `.nexkit/config.json` after step 4.
   If the repository is public, say that anyone signed in to GitHub can read NexKit's
   logs and artifacts. NexKit redacts known secrets, but offer `"transcript": false` in
   the config to stop storing the agents' transcripts.
   NexKit supports and tests one runtime, Claude Code (`claude-code`). Do not offer other
   runtimes. An existing configuration with a `codex` agent is rejected since 4.0: remove
   the agent and give the stages that chose it a Claude agent and model.
   If the user has a second Claude credential, such as an Anthropic API key next to the
   subscription, offer it as a fallback: declare another `claude-code` agent,
   `"claude-api": {"runtime": "claude-code", "provider": "anthropic", "api_key_secret": "ANTHROPIC_API_KEY"}`,
   and add `"fallback": ["claude-api"]` to the `claude` agent. A stage then moves to it
   only when `claude` stops at a usage limit, and the next run starts on `claude` again.
   Say that the fallback's runs on an API key are billed per token, and that
   `timeout_minutes` limits each run.

4. **Set up the GitHub App and write the files.** NexKit writes only as a GitHub App, one per
   owner for all their repositories. Before the command, ask whether the owner already has one,
   and wait for the answer.
   - Without an App, the command creates one. It opens the browser, the user confirms the App's
     name, and it stores the App id and the private key as secrets, so never ask for them in the
     chat. The user installs the App on the repository in step 6.
   - With an App, the user first installs it on this repository. Then the command takes
     `--app-id ID --app-private-key FILE`, which checks the installation and sets both secrets.
     The id and a new key are on the App's settings page,
     `https://github.com/settings/apps/<slug>` (for an organization
     `https://github.com/organizations/<org>/settings/apps/<slug>`), not on its installation's
     page. With an organization's secrets, `--app-slug SLUG` is enough; it stops and says what to
     do when the repository cannot read them.

   Run the one command below with the App flags of the case above, or with neither when the App
   is to be created:
   `nexkit init --check "test=<command>" [--check "lint=<command>"] [--setup "<command>"] --model <model> [--app-id ID --app-private-key FILE | --app-slug SLUG]`
   For each check that needs more than a name and a command, add the flags that name it:
   `--check-timeout <name>=<minutes>`, `--check-slow <name>`,
   `--check-results <name>=<path>` once for each path,
   `--check-unaffected "<name>=<glob>"` once for each pattern of `unaffected_by`, in order
   and quoted, and with `--parallel-checks`, `--check-group <name>=<group>`. When the
   repository's CI workflows upload artifacts that explain a failure, such as end-to-end
   test results, add `--evidence-artifact <name>` for each, so plan, implement and fix rounds on an issue
   that names a failed run get them. For a sharded check that uploads one artifact per
   shard, such as `test-results-e2e-1` to `test-results-e2e-5`, give the shared start with
   a `*`: `--evidence-artifact "test-results-e2e-*"`.
   Show the generated `.nexkit/config.json` and `.github/workflows/nexkit.yml`. The config
   declares the `claude` agent with `"oauth_token_secret": "CLAUDE_CODE_OAUTH_TOKEN"`; if
   the user has an Anthropic API key instead, change it to
   `"api_key_secret": "ANTHROPIC_API_KEY"`. Every secret NexKit reads is named in the
   config this way. The workflow passes the pipeline `secrets: inherit`; keep it, because
   that is how the pipeline reads secrets by the names the config gives them. The
   workflow's first job, `item`, names the work item of each run for the queue that the
   commands on an issue and the rounds on its pull request wait in, so keep it.

5. **Add the agents' credentials** as repository secrets. With a Claude Pro or Max
   subscription, the user runs `claude setup-token` in their own terminal (in this
   session they can type `! claude setup-token`), then
   `gh secret set CLAUDE_CODE_OAUTH_TOKEN`. With an API key instead:
   `gh secret set ANTHROPIC_API_KEY`, which a `claude-api` fallback also needs next to
   the subscription token. Never ask the user to paste a token or key into the chat, or to
   put one in `.nexkit/config.json`: the config holds only the secret's name.

6. **Install the GitHub App and check it.** A new App is installed on the repository at the
   link that `nexkit init` printed. Run `nexkit doctor`; only with the key file
   (`nexkit doctor --app-id ID --app-private-key FILE`) can it check the installation.
   To change the App later, run `nexkit init --force` with the App flags and every flag from
   step 4. `--force` rewrites `.nexkit/config.json` from the flags alone, so repeat every flag,
   redo the settings added after step 4, and do not expect hand edits to the config to survive.

7. **Automatic merges.** The repository's own CI runs on NexKit's pull requests and on its
   merges, as for a person's. If the user wants `"merge": {"auto": true}`, say that branch
   protection still applies, also to the App, and that a pull request whose review could
   not verify an acceptance criterion waits for a person. To save runners, offer to take a
   costly CI workflow's `push` trigger off for the default branch and list it in
   `merge.after_workflows` (for example `["ci.yml"]`, or
   `nexkit init --after-workflow ci.yml`) so NexKit starts them after each merge; each one
   needs a `workflow_dispatch` trigger, which is a change the user makes to that workflow
   file. When a CI workflow runs the commands of `checks` on every branch, `/nexkit review`
   runs them again on a person's pull request, and `nexkit doctor` says so: offer to let
   that workflow run on the default branch only, with a `paths` filter of its own file for
   pull requests, and to require `nexkit/checks` instead of its jobs (see *Reviewing your
   own pull requests* in the configuration docs).

   If the repository's agent instructions hold rules that every pull request must meet,
   such as docs that change with the code, offer `"review": {"checklist": ["<rule>"]}`:
   every plan and review answers each item, and an item not met requests changes. Keep
   each item to something an agent can check and change in the code. A rule that only a
   person may waive, such as one about accepting a risk, is
   `{"text": "<rule>", "person": true}`: NexKit starts no fix round for it and merges
   once a person approves the pull request.

   Offer `"notify": ["<login>"]` so the user gets a GitHub notification when a run needs
   a person, for example a plan with questions or a pull request ready to merge.

   With `merge.auto`, also offer `"conflicts": {"auto_resolve": true}`: NexKit then merges
   the base branch into its pull requests that start to conflict, by itself.

   If the repository splits large issues into sub-issues and a parent means only the sum
   of its parts, offer `"close_parent_issues": true`: NexKit then closes a parent when its
   last sub-issue closes and at least one was completed.

   If the user wants NexKit to work through the issues without posting commands, offer
   `"autopilot": {"enabled": true}`. It plans each ready issue of the earliest open
   milestone, starts `/nexkit go` on a plan with no questions that is not too large, and
   moves on when an issue closes; `"scope": null` takes every open issue instead, in
   every milestone and without one, so *blocked by* relationships alone order the work
   across milestones. Say that it skips their approval of each plan. It takes only
   issues from these sources: people with write access open them; NexKit opens them itself
   (for CI failures, Dependabot advisories and flaky runs); a workflow in `"trusted_workflows"`
   opens them; or they are parts that it splits from an issue it takes. A writer lets it take
   any other issue by commenting `/nexkit trust` on it (see *Vouching for an issue* in the
   autopilot docs). Say also that it stops on questions,
   blocked or failed runs and mentions `notify` (after a stopped `/nexkit go`, a person's
   comment or a blocker that closes lets it plan again), so recommend setting `notify` with it
   (`nexkit init --notify <login>`, or `"notify": ["<login>"]`). `"max_parallel": <n>` limits how many
   issues are in progress at once; without it, every ready issue starts. It pairs with
   `merge.auto`, `conflicts.auto_resolve`, `close_parent_issues` and `notify`. With
   `"answer": "recommended"`, it also answers the questions of plans and blocked rounds
   with the option NexKit recommends, when every question has one, and waits for a person
   when the round after its answers asks again; it splits plans that
   are too large into sub-issues either way. With `merge.after_workflows`, it also runs a
   failed CI run on the default branch once more and, if it fails again, opens a `bug`
   issue that it plans first; runs that passed only when run again are recorded on their
   own `bug` issue, which autopilot by default plans after CI failure and Dependabot issues.
   Then also add the `workflow_run` trigger that names those workflows by their `name:` (`nexkit init --after-workflow` writes it), so a
   failure is noticed within minutes.
   If running CI on the default branch after every merge costs too much runner time, for
   example when the rules want pull requests up to date so a merge only repeats checks
   that just passed, offer `"autopilot": {"watch_workflows": ["ci.yml"]}` instead of
   `merge.after_workflows` for that workflow (`nexkit init --watch-workflow ci.yml`):
   autopilot watches its runs on the default branch the same way, but NexKit does not
   start it, so a `schedule` such as a nightly run, or a push, does. Add its
   `name:` to the `workflow_run` trigger too. Say that a
   failure on the default branch is then found at its next scheduled run.
   When GitHub delays or drops its scheduled runs, or the user wants CI tied to the work
   that lands, offer an entry that runs it every few merges instead, such as
   `{"workflow": "ci.yml", "every": 5}` in `merge.after_workflows`: NexKit starts it once
   that many commits reached the default branch since its latest run there, whatever
   started that run, and never while one is queued or in progress. It needs the
   `workflow_dispatch` trigger like every entry there.
   When an issue such as a docs sweep must run after the rest of its milestone, offer
   `nexkit init --last-in-milestone-label LABEL`, which gives that label wave 1 in
   `autopilot.labels` and creates it; for more steps, such as a journey before the docs
   sweep, offer labels of waves 1 and 2. When a person's `bug` issues must not wait behind
   the milestone, offer `"priority": ["nexkit:ci", "nexkit:dependabot", "bug",
   "nexkit:flaky"]`, and a label with `"hold": true` to hold an issue back.
   When the repository relays Dependabot alerts to issues by a script of its own, or wants
   them worked on, offer `"autopilot": {"dependabot": "high"}` instead: each sweep opens one
   issue per advisory at or above that severity. Say that the App then needs the *Dependabot
   alerts: read* permission, which the user adds on its settings page and accepts on the
   installation, and that alerts must be on.
   A command that autopilot started and that never ran starts again as soon as its
   workflow run ended, or after `"lost_after_minutes"` (30 by default) when that run
   cannot be read, then 30, 60 and 120 minutes after its last start.
   After the commit, start the first sweep with
   `gh workflow run nexkit.yml -f command=autopilot -f number=autopilot`.

8. **Commit to the default branch.** Comment events only run workflows from the default
   branch. Commit both files (directly or through a pull request, as the user prefers).

9. **Verify.** Run `nexkit doctor` and fix every ✗ line. Then suggest a first trial:
   open a small, well-defined issue and comment `/nexkit plan`.
