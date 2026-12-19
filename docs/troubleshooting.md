# Troubleshooting

This page is for a person whose NexKit setup, command or run failed, stopped or did not start. After it, you know what a message or status means and what to do about it.

Start with these steps:

1. Run `nexkit doctor` in the repository. It names what is missing.
2. Open the run in the Actions tab. The summaries of the `agent` and `review` jobs show the result, the files changed and each command the agent ran. Their logs have one collapsible group for each tool call, with its output.
3. Download the artifacts of the stages that ran: `nexkit-agent`, `nexkit-checks` and `nexkit-review`. Each holds the exact prompt and the results. Unless `transcript` is off, it also holds the agent's redacted transcript: `transcript.md` to read, and `transcript.jsonl` with every event.

For what each mention says, and what to do when NexKit waits for a person, see [When a person is needed](needs-a-person.md).

## Setup

Setup covers what `nexkit status` and `nexkit doctor` report about the NexKit release that the workflow pins, and about the workflow file.

### "pins NexKit `vX.Y.Z`, so it runs from"

The installed `nexkit` is another release than the one the repository's workflow pins. It ran the pinned release, which judges the repository by the rules the pipeline runs (see [Local commands](commands.md#local-commands)). Its docs are in the folder it names. To run the installed release instead, pass `--own-release` or set `NEXKIT_OWN_RELEASE=1`.

### "cannot fetch NexKit"

The pinned release could not be fetched or has no launcher: there is no network, the `nexkit_ref` names no tag or branch, or it ends "it has no cli/nexkit" and names a release before 7.2.0, which kept its launcher in `bin/`. Fix the ref, move the pin to 7.2.0 or later (see [Upgrading from earlier releases](configuration.md#upgrading-from-earlier-releases)), or pass `--own-release` to run the installed release.

### "which is no release tag or branch"

The `nexkit_ref` is a commit, a pull request's ref or an expression. Anyone can add a commit or a pull request to a repository's network, so the CLI never fetches one and runs the installed release. Pin a release tag, as `nexkit init` writes it.

### "runs NexKit's code from OWNER/REPO"

The workflow's `nexkit_repository` names another repository, such as a fork. NexKit runs another repository's code only when you name it. If you trust it, set `NEXKIT_KIT_REPOSITORY=OWNER/REPO`. Otherwise pass `--own-release`.

### "Set 'concurrency' on the 'nexkit' job"

With `concurrency` at the top of the workflow, a plain comment's run joins the group too, and it can cancel a waiting command. Move the `concurrency` block in `.github/workflows/nexkit.yml` into the `nexkit` job, as `nexkit init` writes it.

### "has no 'item' job for the concurrency group"

In a workflow without the `item` job, a command on an issue and a round on its pull request wait in two queues, so they can run at once. Copy the `item` job, the `nexkit` job's `needs: item` and its concurrency group from the workflow `nexkit init` writes into `.github/workflows/nexkit.yml`, with every ref at one tag. Do this only once the workflow pins a release that has `nexkit item`. With an older release the job fails and every run is skipped.

### "calls the pipeline at" with another `nexkit_ref` or item ref

Not all refs were changed: the `uses:` ref of the `nexkit` job, `nexkit_ref`, and the `uses:` ref of the `item` job's action. The jobs run NexKit's code at those refs, so they would run the code of another release than the pipeline. Set them all to the same tag.

### "does not use NexKit's item action"

The `item` job names the work item with steps of its own, such as the job of a release before 7.2.0, which checked NexKit out and ran it. Make `uses: phuongnse/nexkit/item@<tag>` the job's only step, as `nexkit init` writes it.

### "does not give the pipeline"

A pipeline job asks for a permission that `.github/workflows/nexkit.yml` does not give, and GitHub then starts no run of the workflow at all. The check compares the workflow's `permissions:` with the ones `nexkit init` writes today, and names each one missing. For example, without `checks: read` autopilot cannot read the annotations that name the failures of flaky runs. Add each permission named under `permissions:`, as `nexkit init` writes it.

### The GitHub App

NexKit [acts as a GitHub App](configuration.md#the-github-app). Without a working App a run cannot write anything on GitHub, not even a reply, so the error shows only in the Actions tab, on the `route` job.

#### "github_app is not set"

Run `nexkit init`, which creates the App. Or follow [Moving to the GitHub App](configuration.md#moving-to-the-github-app).

#### "publish.push_token_secret is gone"

`publish` is not a setting: NexKit writes on GitHub as its App. Remove `publish` and follow [Moving to the GitHub App](configuration.md#moving-to-the-github-app).

#### "NexKit could not get a token from its GitHub App"

The message has one of these causes:

| Cause | What to do |
| --- | --- |
| The App is not installed on the repository. | Install it at `https://github.com/apps/<slug>/installations/new`. `nexkit doctor --app-id ID --app-private-key FILE` checks this. |
| A secret is missing or wrong. | Set the secrets that `github_app` names, with `nexkit init --force --app-id ID --app-private-key FILE`. A workflow that lists secrets one by one must pass them too. |
| A permission is missing. | A job asks only for what it needs, but GitHub refuses a token for more than the App has. Grant the permission on the App's *Permissions* page, then accept the change on the installation, which GitHub asks for each time permissions grow. `nexkit doctor` names what is missing. |

#### "the App's key belongs to another App"

The message names `github_app.slug` and the App whose key the secrets hold. The configuration names another App than the secrets. NexKit would not recognise its own comments, so the run stops. Correct `github_app.slug`.

#### "Could not read the App" or "Could not tell whether installed"

GitHub shows a private App, such as the one `nexkit init` creates, to no person's token. Only the App may ask where it is installed. Pass `--app-id ID --app-private-key FILE`, with the id from the App's settings page and a private key you generate there. It needs `openssl`. This is not a problem, and doctor still passes.

#### A skipped `nexkit` check on a NexKit pull request

NexKit's review is a review by its App. The App sends `pull_request_review` like anyone's, and the NexKit workflow skips that run. The check never fails and needs nothing.

### "NexKit `vX.Y.Z` is available"

A newer release exists. This is not a problem, and doctor still passes. Upgrade when you choose to, with the steps in that release's notes.

### "NexKit configuration error"

NexKit replies with this on the command when `.nexkit/config.json` on the default branch is invalid. Run `nexkit doctor` locally to see the same message. Some messages and their fixes:

| Message | What to do |
| --- | --- |
| "agents is required" | The configuration is from before agents were declared. Add the `agents` block that the message shows (see [Agents are declared](configuration.md#agents-are-declared)). |
| "… runtime must be one of claude-code: NexKit 4.0.0 removed the codex runtime …" | The configuration still declares a Codex agent. Remove it, and give its stages a Claude agent (see [the upgrade notes](configuration.md#codex-removed-in-40)). |
| "autopilot.scope "label" is gone …" or "autopilot.label is gone …" | Set `autopilot.scope` to `null` or `"milestone"`, and remove `autopilot.label` (see [the upgrade notes](configuration.md#label-scope-removed-in-50)). |
| "provider must be one of …" | That runtime does not support the provider. The [Agents](configuration.md#agents) table lists the pairs NexKit supports. |
| "names that start with GITHUB_ or NEXKIT_ are reserved" | An agent's secret has a name that GitHub or NexKit uses. Store it under another name, and change the `*_secret` key. |
| "github_app.…: … is an agent's secret" | The App's secrets must be secrets of their own, because agents never hold what can write. |
| "… does not report usage limits, so a fallback would never run" | Remove `fallback` from that agent. |
| "… must use the … runtime too" | A fallback agent runs the stage's `model` and `effort`, so it must use the same runtime as the agent. |
| "… NexKit passes at most 8 to one job" | The agents a job may run, with their fallbacks (and, for a plan with profiles, every profile's plan agent), need too many secrets. Use fewer agents, or agents that share secrets. |

While the configuration on the default branch is invalid, NexKit refuses every command. That includes `/nexkit review` on the pull request that corrects it, so that pull request gets no `nexkit/checks` or `nexkit/review` status. Where the rules require them, someone with the right to bypass them merges it. NexKit works again from that merge on.

### "NexKit would refuse .nexkit/config.json"

This is the message of a failed `nexkit/checks` status, which is set only on a person's pull request that changes `.nexkit/config.json`, whatever the checks and the review found. NexKit would refuse the file at its head with that error. Merged, the file would stop every command, as above. `/nexkit review` loads the file through the API, as `nexkit doctor` does, and the round's comment gives the whole message. Correct the file, run `nexkit doctor` on the branch, push, and comment `/nexkit review` again.

A message too long for the status's 140 characters ends there with "(cut: the run holds it whole)".

"NexKit could not read .nexkit/config.json" means GitHub did not answer. Comment `/nexkit review` again.

### Setup failed

The `setup` commands must work on a fresh runner of the image NexKit pins (`RUNNER` in `nexkit/__init__.py`), without secrets. Run them in a clean container to reproduce.

## Commands and runs

This section covers a `/nexkit` comment that does nothing or is refused, a workflow that is disabled or has no scheduled runs, and a run whose report or artifacts are missing.

### Nothing happens after a `/nexkit` comment

The workflow file must be on the default branch. The comment's first line must start with `/nexkit`. Edited comments are ignored, so post a new one.

### "GitHub disabled nexkit.yml ... after 60 days without activity"

GitHub disables the workflows of a public repository that had no activity for 60 days. While `nexkit.yml` is disabled, no command, round, sweep or scheduled run starts. `nexkit doctor` and `nexkit status` say so. Enable it with `gh workflow enable nexkit.yml --repo OWNER/REPO` or on the workflow's page in the repository's *Actions* tab. Work that waited on the schedule then carries on at the next scheduled run.

### "Someone disabled nexkit.yml"

A person with write access turned the workflow off, so nothing of NexKit starts, as in the entry above. Enable it again the same way. `status` lists it under *Needs a person* until then.

### "No scheduled run of nexkit.yml since"

The workflow is active, but GitHub started no scheduled run for three schedule intervals: three hours for the default hourly `cron` line. GitHub drops scheduled runs under load. A wait that ends only on the schedule, such as a usage limit's reset or a retry wait, then waits longer. Sweeps still start at the end of every NexKit run and on issue events. To start one now, run `gh workflow run nexkit.yml --repo OWNER/REPO -f command=autopilot -f number=autopilot`. If the line keeps coming, check the `cron` line in `.github/workflows/nexkit.yml` on the default branch: GitHub runs a schedule only from there.

### A command never got the eyes reaction

Another command replaced it while it waited. The run that ran starts it when that run has nothing else to start, so wait for the running command to finish. If it still has no eyes reaction then, post it again. See [One run at a time](how-it-works.md#one-run-at-a-time).

### "needs write access"

The commenter must be a collaborator with write, maintain or admin permission.

### "Unable to download artifact(s)" on `report`

`report` downloads only the artifacts of stages that ran. A stage that ran but stopped before its upload step, for example because the run was cancelled, has none. Open that stage's log. The run's comment and statuses are still set, without that stage's results. See [which artifacts each command produces](logs-and-artifacts.md#download-an-artifact).

### "Artifact not found" on *Download check results*

A fix round downloads the `nexkit-checks` artifact of the run whose failing checks kept [result files](checks.md#result-files-of-failing-checks). Artifacts expire (see [how long NexKit keeps them](logs-and-artifacts.md#download-an-artifact)), so a round started later runs without those files. The step does not fail the round. The *Collect issue context* log says that the prompt has no section about them.

## Agents

This section covers an agent that cannot start or cannot finish: its secret, its credential, its result, its time and its usage limit.

### "No secret for the `<name>` agent"

Add the secret that the agent's configuration names as a repository secret. For `oauth_token_secret`, use the token from `claude setup-token`. For `api_key_secret`, use an Anthropic API key. `.github/workflows/nexkit.yml` must pass it to the pipeline with `secrets: inherit`, as `nexkit init` writes it. A workflow from an older `nexkit init` that lists secrets one by one can pass only `CLAUDE_CODE_OAUTH_TOKEN`, `ANTHROPIC_API_KEY`, `NEXKIT_APP_ID` and `NEXKIT_APP_PRIVATE_KEY`. `nexkit doctor` checks this. A [fallback agent](configuration.md#fallback-agents) without its secret does not fail the stage: it is skipped, and the run summary says so. Secrets are not available to runs triggered from forks.

### Claude stopped with "401" or "authentication_error"

The secret the agent names does not hold a working credential. It is a subscription token from `claude setup-token` that has expired or was revoked, or an API key that was deleted or has no credit. Set the secret again, and comment the command again.

### "returned a result that does not fit the `<stage>` schema"

NexKit shows this when the agent finished, but its structured result lacks a field or has one of the wrong type. NexKit shows "stopped (error_max_structured_output_retries)" instead when Claude Code gives up on a result that fits the schema after its retries.

NexKit handles either case itself, as [a result that does not fit](agents-and-profiles.md#a-result-that-does-not-fit) says. When the result still does not fit, NexKit runs the command again, as after a transient error. A person is needed only when the run after the last wait of `retry.wait_minutes` stops the same way (see [a run kept stopping on a transient error](needs-a-person-runs.md#a-run-kept-stopping-on-a-transient-error)). Then run the command again. If it keeps happening with one model, use a stronger model for that stage.

### The agent timed out

The issue is probably too large. Without autopilot, ask for a new plan and use its suggested split, or raise `timeout_minutes` for the `implement` stage. With [fallback agents](configuration.md#fallback-agents), each agent's run gets `timeout_minutes`, within one stage deadline for all of them.

With autopilot on, an implement or fix agent that ran out of time leads to one new plan that asks for a split. A second time waits for you (see [limits on parts](work-without-a-command.md#limits-on-parts)). When a plan is too large and suggests no parts, see [a plan is too large again](needs-a-person-plans.md#a-plan-is-too-large-again).

### Autopilot waits after a `/nexkit go` that was blocked or failed

Answer in a comment on the issue, or mark the issue the round waits for as its blocker (GitHub's *blocked by*). The next sweep after your comment, or after that blocker closes, starts `/nexkit plan` by itself, so the plan holds the change. You need not post the command. The run's comment says why the agent stopped, in its `blocker` or its questions. A round that ran out of time follows the rules above instead.

### "Autopilot does not start an issue"

Run `nexkit status`. Its *Autopilot* section says, for each open issue in scope, what the next sweep does and why an issue waits. Reasons include another issue that blocks it (GitHub's *blocked by*; "Depends on" text does not count), an author without write access, `max_parallel`, too few calls left of GitHub's API for a round, or a question without a recommended option. For that wait, see [Calls left](autopilot.md#calls-left-of-githubs-api). Issues that wait for a person are also listed under *Needs a person*, and do not count toward `max_parallel`.

With the default `autopilot.scope`, an issue outside the earliest open milestone is not in scope. `null` takes every open issue. A command that autopilot started but that never ran starts again a few times, then the issue waits for you (see [a command or round did not start](autopilot-waits.md#a-command-or-round-did-not-start)). To sweep again at once, run `gh workflow run nexkit.yml -f command=autopilot -f number=autopilot`.

### "The agent stopped at the account's usage limit"

The account behind the agent's secret, such as a Claude subscription, used up its session or weekly limit. The message "Every agent stopped at its usage limit" means each of its [fallback agents](configuration.md#fallback-agents) did too. To keep working through a limit, add a fallback, such as an Anthropic API key behind a subscription. The rules are in [usage limits](merges-and-waits.md#usage-limits). NexKit runs the same command again after the reset time shown:

- A dispatched NexKit run with the command `resume` waits for it in the Actions tab, however far away the reset is. Each such run waits for at most `usage_limit.wait_minutes` and starts the next. When GitHub never started one, the job that sent it sends it once more. With `usage_limit.wait_minutes` at 0, or when GitHub never started it twice, the hourly `schedule` trigger in `.github/workflows/nexkit.yml` picks it up, which GitHub can delay by hours.
- If nothing happens after the reset, look for that run and its log. Check that the trigger is there (`nexkit doctor` warns when it is not), and that scheduled workflows are not disabled for the repository.
- To continue earlier, or with another note, comment the command yourself. It replaces the paused one, whose comment then shows ⏭️.
- When the comment asks you to comment the command after the reset, NexKit does not resume it by itself. It waits for your command. That happens when `usage_limit.resume` is `false`, or when a run that NexKit resumed without a known reset time stopped at the limit again. The second case keeps a limit that never resets from starting a run every hour. The comment gives the reset time when the agent reported one, and otherwise says "The reset time is unknown."

### "The AI review did not complete"

The round's comment and the `nexkit/review` status say why the review stopped. A reason too long for the status's 140 characters ends there with "(cut: the run holds it whole)", and the round's comment gives it. When it is a 401, 403 or another authentication error, another `/nexkit review` stops the same way. Fix the review agent's secret first, or point the review at another agent in `.nexkit/config.json`.

A 403 that never reached the API, such as Cloudflare's challenge page for the runner's IP address, is not an authentication error. NexKit runs the review again after the waits of [`retry.wait_minutes`](merges-and-waits.md#transient-errors). A timeout, or a review that returned no verdict, can be tried again with `/nexkit review`.

### "The agent finished without changing any files"

The implement or fix agent found nothing to change. The comment says what it found.

A fix round that carries only writers' plain comments does not end here when its agent says that the comments ask for no change, such as a question. It ends as "no change asked": it counts no round, and the pull request goes on as before the comments. Its comment quotes the agent's answer.

A fix round that autopilot started to carry a writer's change does not end here either when its agent finds that the branch already does what the change asks and returns `already_done: true`. NexKit revises the plan's criteria from the agent's result, runs the checks and the review again on the same commit and goes on as after any carry round. A person's `/nexkit fix` and a round after findings or failing checks end here with no change.

When an automatic fix round after failing checks names a cause outside the code, such as a package registry or a service that failed while a check ran (`cause_outside`), NexKit runs the checks and the review once more on the same commit. It does so within the same automatic round, and merges or reports as usual when they pass. When they fail again, the round ends as `recheck_failed` and waits for a person.

The mention gives the agent's finding. Check the service, then comment `/nexkit review`. Or comment `/nexkit fix <instructions>` if the failure does come from the code. See [failing checks the base branch fixed](base-branch.md#failing-checks-the-base-branch-fixed).

### "Note from the implement agent" in a round's comment

The implement agent changed files and also wrote text in `no_change`. That field is only for a finding that the issue needs no change, in a round that changes nothing. A round that changed files is published as a change, so NexKit put the text under *Notes for the reviewer* in the pull request and kept the issue open.

Read the note with the review. It is often a remark such as "every planned change was made". When it does say that the issue needs no change, close the pull request and the issue yourself.

### "NexKit stopped on `<exception>`"

An error in NexKit itself stopped the run. Another try usually stops the same way. The job's log has the traceback. Please report it as a NexKit issue.

## Pull requests and merges

This section covers the checks, pull requests and merges that NexKit opens, updates or refuses.

### My repository's CI runs too often on NexKit's work

NexKit's pushes, pull requests and merges start your workflows, as a person's do. To save runners on the default branch, take a costly workflow's `push` trigger off for it and list it in `merge.after_workflows` with `every`. Or give it a `schedule` and list it in `autopilot.watch_workflows`. See [running a workflow every few merges](merges-and-waits.md#run-a-workflow-every-few-merges) and [autopilot](autopilot.md#autopilot).

### "`name` skipped: no path it reads changed since `abc1234`"

A round's comment gives this for each check that its [`unaffected_by`](checks.md#checks-that-a-change-cannot-affect) list lets NexKit skip, and the `route` job's summary says the same. A check that should have run means its list names a path the check reads. Take that path out, then comment `/nexkit review`, which runs every check.

A check runs in full in implement and fix rounds. It also runs in full in a `/nexkit review` that a person comments, and in its first round after its `run` or `setup` changed or after an upgrade. It runs in full after a force-push, and when the update changed as many files as GitHub's comparison of two commits can list, or more (`COMPARE_FILES` in `nexkit/route.py`).

### A pull request waits for a bug issue

Its checks fail only in commands, and tests, that also fail on the default branch. The commands run in a workflow of `merge.after_workflows` or `autopilot.watch_workflows` whose `bug` issue autopilot opened. The outcome is `ci_waiting`, and `nexkit status` shows the item's stored state with a wait that names the `bug` issue.

NexKit waits instead of fixing the same failure in every pull request. The wait ends once the workflow passes on the default branch again, or the `bug` issue is closed. Then the next sweep checks and reviews the pull request again, with no fix round counted, after it updates a head that is behind from the default branch. If the failure is the pull request's own after all, comment `/nexkit fix <instructions>` on it.

A check names its failing tests when its `results` hold JUnit XML. The default branch does when its failed jobs have error annotations that name tests. When only one side names tests, the usual round runs. When neither does, the command alone decides, so a pull request that breaks another test in the same script also waits. To tell them apart, name the check's JUnit output in its `results` and let your CI's test reporter annotate failures. Pull requests whose checks are not compared this way get the usual fix rounds (see [failing checks the default branch has](base-branch.md#failing-checks-the-default-branch-has)).

### "The change modifies protected paths"

The agent edited `.github/` or `.nexkit/`, or a path you added to `protected_paths`. Make those changes yourself, then use `/nexkit fix`.

### "Automatic merge was not possible"

GitHub refused the merge, and the comment gives its reason. NexKit handles the refusals that pass, as [automatic merge](merges-and-waits.md#automatic-merge) describes:

- A base branch that moved is tried again.
- Required checks that have not passed yet are waited for by autopilot's sweeps (`merge_waiting`). Without those sweeps, the outcome is `merge_refused`.
- A branch that must be up to date is updated and checked again with `conflicts.auto_resolve`. This also holds when GitHub says the required checks are "expected" while the pull request is behind its base branch. The pull request is reviewed again only when its own change differs.
- A branch that someone pushed to after the round checked it ("Head branch was modified") gets `/nexkit review` on its new head, and a sweep sends that review again when GitHub refuses to start it. When NexKit could not read the new head, or the pull request still shows the checked head, the mention says to push a commit to the branch, then comment `/nexkit review`.
- A required check that failed gets an automatic fix round within `fix.max_auto_rounds`. While the merge waits, a new commit on the branch gets `/nexkit review`.

What is left needs a person: a required approval, required checks that neither passed nor failed in the time [autopilot gives each issue](autopilot.md#what-autopilot-does-with-each-issue), or a required check that failed with no automatic fix round left. Merge the pull request yourself, comment `/nexkit fix` on it, or change the rule (see [rules that block a merge](merges-and-waits.md#rules-that-block-a-merge)).

### "Could not start `ci.yml`" after an automatic merge

The merge happened. Only the workflow did not start. Check that `.github/workflows/ci.yml` exists on the base branch, and that it has a `workflow_dispatch` trigger whose required inputs all have a `default`. `nexkit doctor` checks both in your working copy. To run it for this merge, use *Run workflow* on the base branch in the Actions tab.

### A new NexKit pull request is behind `main`

Something was merged into the base branch while the agent worked. NexKit opens the pull request on the commit the agent started from, so the work is not lost. When it conflicts, `conflicts.auto_resolve` starts a conflict round by itself. Without it, comment `/nexkit fix` to merge the base branch and resolve the conflicts.

### "which is no longer on `main`"

The base branch was rewritten (for example, force-pushed) while the agent worked. The commit the change is built on is gone from it. NexKit opened no pull request. The issue takes a new plan, as [Publishing failed after `/nexkit go`](needs-a-person-runs.md#publishing-failed-after-nexkit-go) says.

### "Conflicts with `main` that need your decision"

The pull request conflicts with its base branch. Some conflicts need a choice that the plan, the issue and your notes do not settle. Answer every question in one comment on the issue: `/nexkit plan` followed by your decisions. `/nexkit fix` is refused while the round waits for answers.

### A pull request still conflicts with `main` with `conflicts.auto_resolve` on

Every sweep, and the hourly schedule, starts the conflict round of a pull request that GitHub reports as conflicting, unless a round of it is queued or running. It starts once for each commit of `main` and each round of the pull request that ended since. While GitHub has not worked out mergeability yet, the next sweep asks again (see [resolving conflicts](events-that-start-work.md#resolving-conflicts)).

So a conflict that stays has one of three reasons:

- The latest round is blocked on a conflict that needs your decision. Answer it with `/nexkit plan <decisions>` on the issue.
- The `conflicts.max_rounds` rounds are used up.
- The conflict needs a manual merge (see [a round needs a manual merge](needs-a-person-rounds.md#a-round-needs-a-manual-merge)).

The `maintain` job's log lists what each check did.

### "conflicts with `main` in protected paths"

NexKit cannot publish this merge, and the round stopped before its agent ran. Merge the base branch into the pull request yourself, push, and comment `/nexkit review`. See [conflicts in protected paths](base-branch.md#conflicts-in-protected-paths).
