# The workflow file

This page is for someone who changes `.github/workflows/nexkit.yml`. After it, you know which events
start NexKit, and how to upgrade the file's refs.

## Workflow file

`nexkit init` writes `.github/workflows/nexkit.yml`, which calls `phuongnse/nexkit/.github/workflows/pipeline.yml` at a fixed release tag. Its triggers start NexKit for these events:

| Trigger | Starts NexKit for |
|---|---|
| `issue_comment` | A comment that starts with `/nexkit`, on an issue or a pull request, and, for `merge.auto`, a person's edit of a plan comment of NexKit's: the `item` job's `if:` lets through only an edit by a sender that is not a bot, of a comment that starts with the plan's marker, and the edit joins the group `nexkit-criteria-<issue>`. See [Merging after a writer's tick](events-that-start-work.md#merging-after-a-writers-tick). |
| `pull_request_review` | A writer's *Request changes* review, or an approval that merges a pull request GitHub refused to merge, on a `nexkit/` branch. See [Merge after a person's part](merges-and-waits.md#merge-after-a-persons-part). |
| `pull_request_target` | A push to the branch of an open pull request of this repository into the default branch, so that the round that still checks or reviews the old head stops. The `item` job's `if:` lets through only a pull request whose head is in this repository, so a fork's push starts nothing, and the run joins the group `nexkit-pushed-<pr>`. The `branches` filter makes only the default branch's copy of the workflow run. See [Stopping a round in its checks or review](events-that-start-work.md#stopping-a-round-in-its-checks-or-review). |
| `issues` | A closed issue (for `close_parent_issues` and `autopilot`), and an opened, reopened, milestoned, labelled or unlabelled issue (for `autopilot`). |
| `milestone` | A closed milestone (for `autopilot`, when the next one comes into scope). |
| `push` | A push to the default branch (for `conflicts.auto_resolve`). |
| `schedule` | An hourly run, for `usage_limit.resume`, `retry.wait_minutes`, `conflicts.auto_resolve` and `autopilot`. |
| `workflow_run` | A finished default-branch run of a workflow in `merge.after_workflows` or `autopilot.watch_workflows`, for `autopilot`. See [When a finished run is noticed](autopilot.md#when-a-finished-run-is-noticed). |
| `workflow_dispatch` | A run that a person starts by hand, or that NexKit starts with its `auto` input set, for automatic, conflict, resumed, retried and autopilot runs. |

With those settings off, these events start short runs that end at once, so remove the triggers you do not use. Issue and milestone events start a sweep, even with the `null` scope; only `autopilot.priority` and `autopilot.labels` need label events. Runs for one work item queue up: see [One run at a time](how-it-works.md#one-run-at-a-time).

The first job, `item`, names each run's work item: `nexkit item`, at the release tag, with a read-only token and no App key. `nexkit doctor` reports a workflow without it, as its runs may overlap.

To upgrade, change the three refs that [the upgrade steps](configuration.md#upgrading-from-earlier-releases) name, or rerun `nexkit init --force --kit-ref vX.Y.Z` and restore your config. `nexkit doctor` reports a problem when the refs differ, and mentions a newer release without failing.

NexKit's pull requests come from `nexkit/issue-<number>` branches. The job's `if:` checks the branch for those reviews and approvals. A `/nexkit` comment gets through on any pull request, and `route` says what it does there.
