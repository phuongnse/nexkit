# Commands

This page is for a person who works with NexKit on a repository. After it, you know each command you can comment on GitHub and each command you can run on your machine.

## Comment commands

You steer NexKit by commenting on an issue or a pull request, so this table says what each comment starts and where it works. Only people with write access can run commands.

| Where | Comment | What happens |
|---|---|---|
| Issue | `/nexkit plan [notes]` | The agent reads the code and posts a plan for you to approve: what changes, the decisions it made, risks and acceptance criteria, with the implementation notes collapsed. Run it again after answering questions or asking for changes: it revises the latest plan and says what changed. |
| Issue | `/nexkit go [notes]` | The agent implements the latest plan. NexKit opens a pull request, runs the checks and reviews it. |
| Issue | `/nexkit trust` | Vouch for an issue that [autopilot](autopilot.md#autopilot) leaves alone, such as one a workflow or someone without write access opened. Autopilot then takes it, and the parts of its split, until someone without write access edits it. Post it alone: with any text after it, on its line or below, it vouches for nothing, and NexKit's reply shows that text, inert. |
| Issue | `/nexkit split [#n ...]` | Name the sub-issues that make up a split you made by hand, such as at the deepest level of [parts](work-without-a-command.md#limits-on-parts) or after the issue was planned. With no numbers it takes every sub-issue the issue has now. NexKit reads the numbers only from the line that holds the command; the lines below it are a free comment, such as a signature that a tool added, and the reply says when it did not read such text. It replies with the parts it took, or says it took every sub-issue, records the split when the first of them closes, and closes the issue by the rules of [Closing parent issues](events-that-start-work.md#closing-parent-issues). It stores nothing and says why for a number that is not a sub-issue of this issue in this repository, a repeated number, or more than ten parts. For other text on the command's line it names the first word that is not an issue number and gives an example. An open sub-issue that you do not name keeps the issue open. |
| NexKit PR | `/nexkit fix [instructions]` | Another implementation round using the failing checks, review findings and your instructions. When the pull request conflicts with its base branch, the round merges the base branch and resolves the conflicts, or asks you to decide the ones that need a choice. |
| NexKit PR | `/nexkit review` | Re-run the checks and the AI review, for example after you pushed a commit. |
| NexKit PR | *Request changes* review | Same as `/nexkit fix`, with your review as the instructions. |
| NexKit PR | *Approve* review | A writer's approval of the commit the review checked accepts the [checklist](configuration.md#review-checklist) items a person decides: `nexkit/review` turns green, and the round's comment says who accepted them. This works with or without `merge.auto`. With `merge.auto`, an approval also merges a pull request whose merge GitHub refused, such as for a code owner's review, on the head its checks and review passed. No merge by hand is needed. |
| Your PR | `/nexkit review` | Run the checks and the AI review on a pull request of your own, from a branch of this repository, and set `nexkit/checks` and `nexkit/review`. NexKit pushes nothing to it and never merges it. |

Each run gets its own NexKit comment right after the command, with a link to its log: it
shows the run in progress, then its result, the tokens its agents used and the next step.
Pull requests also get `nexkit/checks` and `nexkit/review` commit statuses, which you can
make required in branch protection.

Some work goes on without a command:

- **Fix rounds**: when checks fail or the review finds a blocking problem, NexKit starts repair rounds itself, up to `fix.max_auto_rounds`, then asks for a person ([Failure handling](failure-handling.md#failure-handling)).
- **Merges**: with `merge.auto` on, NexKit merges a pull request once its checks and review pass, and closes its issue ([Automatic merge](merges-and-waits.md#automatic-merge)).
- **Conflicts**: with `conflicts.auto_resolve` on, NexKit starts the conflict round on each of its pull requests that conflicts with its base branch ([Resolving conflicts](events-that-start-work.md#resolving-conflicts)).
- **Usage limits**: when an agent hits its usage limit, a [fallback agent](usage-limits.md#fallback-agents) takes the stage, or the run pauses until the reset when none is left ([Usage limits](usage-limits.md#usage-limits)).
- **Autopilot**: with `autopilot.enabled` on, NexKit starts the commands that move each issue on, and stops where a person is needed ([Autopilot](autopilot.md#autopilot)).

## Local commands

These commands run on your machine. Use them to set a repository up, check its setup and see what NexKit is doing there. `nexkit init` also changes the repository on GitHub.

| Command | What it does |
|---|---|
| `nexkit init` | Plain init creates NexKit's GitHub App with GitHub's manifest flow in your browser, and sets its secrets, unless `.nexkit/config.json` already names an App. `--app-id` with `--app-private-key` uses an App that exists and is installed on the repository, and sets its secrets. `--app-slug` uses an App whose secrets are already set, and stops before it writes anything when the repository lacks them. Then init writes `.nexkit/config.json` and `.github/workflows/nexkit.yml`, and creates NexKit's own labels and the `--last-in-milestone-label` label when the repository lacks them. See [The GitHub App](configuration.md#the-github-app). |
| `nexkit doctor` | Checks the repository's setup: config, workflow triggers and NexKit ref, each agent's secrets and that the workflow passes them, permissions. Says when GitHub or a person disabled the workflow, or when no scheduled run has come for three schedule intervals. Mentions a newer NexKit release. |
| `nexkit status` | Lists the open NexKit issues and pull requests with what each waits for and a link to its last run, recent merges by NexKit and pull requests it closed without merging because their base branch already held their change, the items that need a person and why, and with autopilot what its next sweep does with each issue in scope. It lists a disabled workflow and a silent schedule under the items that need a person, and `--json` gives the workflow's state and its last scheduled run as `schedule`. It reads NexKit's hidden markers and changes nothing. It judges with the `.nexkit/config.json` on the default branch, as the pipeline does, and warns when the checkout's differs; `--local-config` previews the checkout's. The plain output wraps a long title onto more lines under its column and never cuts it; `--json` gives the same data unchanged. |

`nexkit COMMAND --help` lists the options of each command.

`nexkit init` and `nexkit doctor` need the GitHub CLI installed and signed in with `gh auth login`. Without it, `doctor` skips its GitHub checks, and `init` cannot set the App's secrets. `nexkit status` reads `GH_TOKEN` or `GITHUB_TOKEN` before it asks the GitHub CLI for its login, so either variable is enough.

### Which release a local command runs

One installed `nexkit` serves every repository that pins 7.2.0 or later. `nexkit doctor` and
`nexkit status` judge a repository by the rules of the release that the checkout's
`.github/workflows/nexkit.yml` pins in `nexkit_ref` (the checkout around the current directory, or
`--repo`), so when that is another release they run it. They fetch it once from `phuongnse/nexkit`
into `~/.cache/nexkit/releases` (`$XDG_CACHE_HOME`, or `%LOCALAPPDATA%` on Windows, when set), say
on stderr which release runs and from which folder, and reuse it after.

A branch, such as `main`, is looked up each time and fetched again when it moved. A prerelease's
tag, `vX.Y.Z-rc.N`, is fetched as a release, also of the installed version, since its code may
differ. They fetch only a release tag or a branch, by its full ref, never a commit or a pull request's ref, which anyone could
have added: for such a `nexkit_ref` they say so and run the installed release. `--own-release`, or
`NEXKIT_OWN_RELEASE=1`, runs the installed release instead; `nexkit init` always does.

When the workflow's `nexkit_repository` names another repository, such as a fork, they fetch and run
nothing unless you name it in `NEXKIT_KIT_REPOSITORY=OWNER/REPO`: otherwise cloning a repository and
running `nexkit status` would run whatever code it points at.

To try your working copy's `status` or `doctor` in a repository that pins another ref, such
as `main`, pass `--own-release`: otherwise `cli/nexkit` runs the pinned release.
