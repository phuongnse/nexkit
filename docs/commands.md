# Commands

This page is for a person who works with NexKit on a repository. After it, you know each command you can comment on GitHub and each command you can run on your machine.

## Comment commands

| Where | Comment | What happens |
|---|---|---|
| Issue | `/nexkit plan [notes]` | The agent reads the code and posts a plan for you to approve: what changes, the decisions it made, risks and acceptance criteria, with the implementation notes collapsed. Run it again after answering questions or asking for changes: it revises the latest plan and says what changed. |
| Issue | `/nexkit go [notes]` | The agent implements the latest plan. NexKit opens a pull request, runs the checks and reviews it. |
| Issue | `/nexkit trust` | Vouch for an issue that [autopilot](autopilot.md#autopilot) leaves alone, such as one a workflow or someone without write access opened. Autopilot then takes it, and the parts of its split, until someone without write access edits it. |
| NexKit PR | `/nexkit fix [instructions]` | Another implementation round using the failing checks, review findings and your instructions. When the pull request conflicts with its base branch, the round merges the base branch and resolves the conflicts, or asks you to decide the ones that need a choice. |
| NexKit PR | `/nexkit review` | Re-run the checks and the AI review, for example after you pushed a commit. |
| NexKit PR | *Request changes* review | Same as `/nexkit fix`, with your review as the instructions. |
| NexKit PR | *Approve* review | A writer's approval of the commit the review checked accepts the [checklist](configuration.md#review-checklist) items a person decides: `nexkit/review` turns green, and the round's comment says who accepted them. This works with or without `merge.auto`. With `merge.auto`, an approval also merges a pull request whose merge GitHub refused, such as for a code owner's review, on the head its checks and review passed. No merge by hand is needed. |
| Your PR | `/nexkit review` | Run the checks and the AI review on a pull request of your own, from a branch of this repository, and set `nexkit/checks` and `nexkit/review`. NexKit pushes nothing to it and never merges it. |

Only people with write access can run commands. When checks fail or the review finds a
blocking problem, NexKit starts up to `fix.max_auto_rounds` repair rounds by itself
(default 2), then stops and asks for a person. Each run gets its own NexKit comment right
after the command, with a link to its log: it shows the run in progress, then its result,
the tokens its agents used and the next step. Pull requests also get `nexkit/checks` and
`nexkit/review` commit statuses, which you can make required in branch protection.

Merging is up to you unless you set `"merge": {"auto": true}`. NexKit then merges approved
pull requests itself, closes their issues and can start your CI on the base branch
afterwards; see [Automatic merge](merges-and-waits.md#automatic-merge). With
`"conflicts": {"auto_resolve": true}` it also merges the base branch into its pull requests
that start to conflict. When an agent hits its account's usage limit, NexKit moves the
stage to the agent's [fallback agents](configuration.md#fallback-agents), if it has
any, or pauses and continues after the reset.

With `"autopilot": {"enabled": true}`, nobody needs to post the commands: NexKit plans each
ready issue of the current milestone, or every open issue with `"scope": null`, starts
`/nexkit go` on a plan that needs nobody and moves on when an issue closes, driven by
GitHub events. It stops where a person is needed, such as a plan with questions; see [Autopilot](autopilot.md#autopilot).

## Local commands

| Command | What it does |
|---|---|
| `nexkit init` | Writes `.nexkit/config.json` and `.github/workflows/nexkit.yml`. |
| `nexkit doctor` | Checks the repository's setup: config, workflow triggers and NexKit ref, each agent's secrets and that the workflow passes them, permissions. Mentions a newer NexKit release. |
| `nexkit status` | Lists the open NexKit issues and pull requests with what each waits for and a link to its last run, recent merges by NexKit and pull requests it closed without merging, the items that need a person and why, and with autopilot what its next sweep does with each issue in scope. It reads NexKit's hidden markers and changes nothing. It judges with the `.nexkit/config.json` on the default branch, as the pipeline does, and warns when the checkout's differs; `--local-config` previews the checkout's. |

`nexkit COMMAND --help` lists the options of each command.

The commands use the GitHub CLI's login (`gh auth login`) or `GITHUB_TOKEN`.

### Which release a local command runs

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

To try your working copy's `status` or `doctor` in a repository that pins another ref, such
as `main`, pass `--own-release`: otherwise `bin/nexkit` runs the pinned release.
