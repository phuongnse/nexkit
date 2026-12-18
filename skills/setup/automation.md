# Choose automation settings

This page is for step 7 of [setup](SKILL.md). Each setting is optional: offer only those that fit
the repository, and say what each does. Each section links the page that says what NexKit does.

## Merge automatically

Offer `"merge": {"auto": true}` when the user wants approved pull requests merged. Say that branch
protection still applies, also to the App, and that a pull request whose review could not verify
a criterion waits for a person ([Automatic merge](../../docs/merges-and-waits.md#automatic-merge)).

## Run costly CI after each merge

The repository's own CI runs on NexKit's pull requests and merges, as for a person's
([The GitHub App](../../docs/configuration.md#the-github-app)). To save runner time, take a costly
workflow's `push` trigger off the default branch, and list it in `merge.after_workflows`, such as
`["ci.yml"]`, or with `nexkit init --after-workflow ci.yml`. The workflow then needs a
`workflow_dispatch` trigger, which the user adds to its file.

To run it every few merges, offer `{"workflow": "ci.yml", "every": 5}` in that list. It also needs
`workflow_dispatch`. Offer it when GitHub delays or drops scheduled runs, or when CI should follow
the work that lands ([Running a workflow every few merges](../../docs/merges-and-waits.md#run-a-workflow-every-few-merges)).

## Run CI on a person's pull requests once

When a CI workflow runs the `checks` commands on every branch, `/nexkit review` runs them again on
a person's pull request. `nexkit doctor` says so. Offer to let that workflow run on the default
branch only, with a `paths` filter on its own file for pull requests, and to require
`nexkit/checks` instead of its jobs ([Reviewing your own pull requests](../../docs/own-pull-requests.md#reviewing-your-own-pull-requests)).

## Check the rules that every pull request meets

If the agent instructions hold rules that every pull request must meet, such as docs that change
with the code, offer `"review": {"checklist": ["<rule>"]}`. Each plan and review answers every item,
and an item not met requests changes. Keep each item to something an agent can check and change.

A rule that only a person may waive, such as one about accepting a risk, is
`{"text": "<rule>", "person": true}`. NexKit starts no fix round for it, and merges once a person
approves ([Review checklist](../../docs/configuration.md#review-checklist)).

## Notify people

Offer `"notify": ["<login>"]`, or `nexkit init --notify <login>`, so the user gets a GitHub
notification when a run needs a person ([Mentions](../../docs/merges-and-waits.md#mentions)).

## Resolve conflicts by itself

With `merge.auto`, offer `"conflicts": {"auto_resolve": true}`. NexKit then merges the base branch
into its pull requests that start to conflict
([Conflicts with the base branch](../../docs/merges-and-waits.md#conflicts-with-the-base-branch)).

## Close parent issues

If a parent issue means only the sum of its sub-issues, offer `"close_parent_issues": true`. NexKit
then closes a parent when its last sub-issue closes and at least one was completed
([Parent issues](../../docs/merges-and-waits.md#parent-issues)).

## Turn on autopilot

Offer `"autopilot": {"enabled": true}` when the user wants issues worked through without commands.
Autopilot plans each ready issue of the earliest open milestone, starts `/nexkit go` on a plan with
no questions that is not too large, and moves on when an issue closes. It skips a person's approval
of each plan ([Autopilot](../../docs/autopilot.md#autopilot)).

`"scope": null` takes every open issue, in every milestone and without one, so *blocked by*
relationships alone order the work across milestones.

Autopilot takes issues that people with write access open, that NexKit opens itself (CI failures,
Dependabot advisories, flaky runs), that a workflow in `"trusted_workflows"` opens, and parts it
splits. A writer lets it take any other issue with `/nexkit trust`
([Vouching for an issue](../../docs/autopilot.md#vouching-for-an-issue),
[Issues from a workflow](../../docs/autopilot.md#issues-from-a-workflow)).

Autopilot stops on questions, blocked runs and failed runs, and mentions `notify` then. After a
stopped `/nexkit go`, a person's comment or a blocker that closes lets it plan again. So recommend
setting `notify` with it.

Order and limits:
- `"max_parallel": <n>` limits how many issues are in progress at once. Without it, every ready
  issue starts. It pairs with `merge.auto`, `conflicts.auto_resolve`, `close_parent_issues` and
  `notify`.
- `"answer": "recommended"` answers the questions of plans and blocked rounds with the recommended
  option, when every question has one. It waits for a person when the round after its answers asks
  again. Either way, it splits a plan that is too large into sub-issues.
- `"max_parts": <n>` (default 10) is the most parts that autopilot files for a split, and
  `"max_depth": <n>` (default 3) the deepest level of parts that it splits, each from 1 to 10. Offer
  them only to a user who wants smaller splits ([Limits on
  parts](../../docs/work-without-a-command.md#limits-on-parts)).
- To put a person's `bug` issues first, offer
  `"priority": ["nexkit:ci", "nexkit:dependabot", "bug", "nexkit:flaky"]`. The default is the same
  list without `bug`. A label with `"hold": true` holds an issue back.
- For a docs sweep that must follow its milestone, `nexkit init --last-in-milestone-label LABEL`
  gives that label wave 1 in `autopilot.labels` and creates it. For more steps, offer labels of
  waves 1 and 2 ([Autopilot](../../docs/autopilot.md#autopilot)).

## CI on the default branch for autopilot

With `merge.after_workflows`, autopilot runs a failed CI run on the default branch once more. If it
fails again, it opens a `bug` issue and plans it first. Add the `workflow_run` trigger that names
those workflows by their `name:`; `nexkit init --after-workflow` writes it, so a failure is noticed
within minutes ([Autopilot](../../docs/autopilot.md#autopilot)).

If CI on the default branch after every merge costs too much, offer
`"autopilot": {"watch_workflows": ["ci.yml"]}`, or `nexkit init --watch-workflow ci.yml`, instead.
Autopilot then watches its runs, but NexKit does not start it, so a schedule or a push does. Add its
`name:` to `workflow_run` too. A failure is then found at the next scheduled run.

## Dependabot alerts

Offer `"autopilot": {"dependabot": "high"}` when the repository relays Dependabot alerts or wants
them worked on. Each sweep opens one issue per advisory at or above that severity. The App then
needs the *Dependabot alerts: read* permission, which the user adds on its settings page and accepts
on the installation. Alerts must be on ([Dependabot advisories](../../docs/dependabot-advisories.md)).

## Retries of a stopped command

A command that autopilot started and that never ran starts again as soon as its workflow run ended.
If that run cannot be read, it starts after `"lost_after_minutes"`, 30 by default, then 30, 60 and
120 minutes after its last start. After the fifth start, the issue waits for a person
([Work NexKit starts by itself](../../docs/work-without-a-command.md#autopilot)). A run that GitHub
created no job for is the exception: it starts only once more, and a second loss makes the issue
wait for a person.

## Start the first sweep

After the commit (step 8), start the first sweep with
`gh workflow run nexkit.yml -f command=autopilot -f number=autopilot`.
