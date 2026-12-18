# The engine's words on GitHub

This page is for people who change `nexkit/host.py` or read what the engine's words mean on GitHub. After reading it, you know which GitHub object each word of the engine stands for, such as a work item, a change and a state. [The GitHub host](github-host.md) holds the events, and [its policies and settings](github-host-policies.md) hold the policies.

## The engine's words on GitHub

This section maps the engine's words onto GitHub.

| Engine word | GitHub |
| --- | --- |
| Work item | An issue, or a person's pull request for a review-only item |
| Change | A pull request on `nexkit/issue-<n>`, its version a commit |
| Where the state lives | One comment of NexKit's App on the work item, ending with the marker `nexkit:item-state` |
| Events from | GitHub's events, commands and the hourly schedule |
| Runs actions in | Workflow runs, a round as one run |
| A run begins | The route job of NexKit's own dispatch that carries a pending action sends `actionStarted` before any agent runs, and carries the action out only while the stored state still holds it. The route job of a person's comment or review that starts an implement or fix round sends it too |
| Checks | The repository's `checks` |
| Accept | A squash merge |
| People who decide | `notify` |
| Tells people | A mention |
| Tags and group in the sweep | An issue's labels; the index of its milestone among the open milestones by due date |
| Hold | A hold label, whose name is the reason. Adding one counts only when autopilot takes the issue, and removing one always |
| Version | The pull request's head commit, its `head.sha` (`headRefOid` in a snapshot's GraphQL query) |
| Observed conflict | `mergeable` is false (`mergeable_state` is `dirty`). While `mergeable` is null, as just after a push, the host reads again before it sends; a merged pull request keeps it null, and its observation says `conflicts` false |
| Observed merge | The pull request's `merged`, which needs no `mergeable` |
| Observed as empty | No file differs between the base and the head |
| Observed as behind | `mergeable_state` is `behind`, and after a move of the base branch the base branch's rules want pull requests up to date while the head lacks its tip; left out of an observation when it is not |
| Observed as acceptable | `mergeable_state` is `clean`, `unstable` or `has_hooks`; left out of an observation when it is not. The sweep sends it for a pull request whose merge GitHub refused, so that the engine tries the merge again; a merge's report sends it before a refusal while GitHub calls the head mergeable, so that the engine does not try that head again |
| Observes on | A push to the base branch, for each open change (the push run); each sweep; a merge's report; a command's run in the item's group |
| A change closed unmerged | Not an observation: the host tells a person, who drops the item or asks for the work again |
| Part | A sub-issue of the work item it was split from |
| Blocker | Work that the item waits for, named by its *blocked by* links |
| Trust | A writer's vouch, as [vouching for an issue](autopilot.md#vouching-for-an-issue) says |
| Event ids | The ids of the sources the cursor takes: `comment-<id>` for a comment; `review-<id>`; `issue-event-<id>` from the issue events API, which also names a change of an issue's title; `edit-<seconds>` for a change of an issue's text, `plan-edit-<seconds>` for a writer's change of the plan comment and `comment-edit-<seconds>` for an edit of a comment, `part-change-<comment id>` for the App's comment on a part that a revised split rewrote, where `<seconds>` is the Unix time of the edit, since GitHub gives it no number; `dispatch-<run id>`; `dispatch-<run id>-started` for the start of a dispatched run; `<event id>-started`, which is `comment-<id>-started` or `review-<id>-started`, for the start of an implement or fix round that a person's comment or review began; and `run-<run id>` for an agent's result, so that the publish job, the report job and the sweep give one result the same id. A source's id is built only from GitHub's number, or for an edit its time, never from a text, and a comment and a review with one number stay apart by kind. The host also names the events it builds itself, such as an observation, a tick or a stop, from a pull request's number, its head commit, the stored revision, an action's id, a run's id, a count or a time. `nexkit/host.py` holds each format |
| Cursor | A hidden line before the state marker, with the time and the event id of the newest source taken |
| State size | The state document as base64 in one comment, of at most 65,536 characters (`TEXT_LIMIT`) |
| State for `prompt` | Built from the pull request's state comment |
| Stopped | Stops a run for an agent it may not run, a change already on the base branch, or checks that the base branch's move stopped |
| Session limit | `stages.*.timeout_minutes`, the seconds one session may run |
| Runner | `nexkit agent`, in the agent job and the review job, runs `agent.run_action` on the action that `agent.action_for` builds from the configuration, as [GitHub's runner](github-host-runner.md#githubs-runner) says |
| One event at a time | One concurrency group for each issue, which takes each event of the item in turn, as [Take and store events one at a time](github-host.md#take-and-store-events-one-at-a-time) says |
| One writer of the state | The item's concurrency group is the state comment's only writer, which stands for the compare-and-set, as [Take and store events one at a time](github-host.md#take-and-store-events-one-at-a-time) says |

What exists only because of GitHub stays in the GitHub host: the GitHub App, statuses, branch clean-up, watching CI and flaky runs, Dependabot, shards, artifacts, carrying a review over a base merge, and up-to-date rules. Each reaches the engine as an event or a result. A failure the base branch has is a `runChecks` result. A branch behind its base is an `accept` refused as `behind`, or an observation sent while its checks run or with a fix round's `setup` stop. The engine answers with an `updateChange`, which the host carries out by merging the base into the branch.
