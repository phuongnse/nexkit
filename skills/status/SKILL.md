---
name: status
description: Show the state of NexKit work in the current GitHub repository - issues being planned or implemented, open NexKit pull requests and what each waits for, recent automatic merges and what needs a person - and suggest the next action. Use when the user asks what NexKit is doing, why a run stopped, or to pick up NexKit work in a new session.
---

# Show NexKit status

This page is for a person or agent who asks what NexKit is doing, or why a run stopped. After it,
you know each item's state and next action. Change nothing.

The NexKit CLI ships with this plugin. Run it as `python3 <base directory of this skill>/../../cli/nexkit`
(Python 3.12 or newer). Below, `nexkit` means that command.

The plugin can differ from the repository's release. When
`.github/workflows/nexkit.yml` pins another release, the CLI runs that one and says on stderr
which release and folder it uses. Then read that folder's docs, not the ones linked here.
If it says the workflow runs NexKit's code from another repository, ask the user whether to trust
that repository. If so, run again with `NEXKIT_KIT_REPOSITORY=<that repository>` set.

1. **Snapshot.** Run `nexkit status --json` in the repository. It reads GitHub with the `gh` login
   and judges with the `.nexkit/config.json` on the default branch, as the pipeline does. It warns
   on stderr when the checkout's file differs. `--local-config` previews the checkout's file
   instead. It returns:
   - `repository`: the repository it read, as `OWNER/REPO`.
   - `configuration`: the path of the configuration it judged with, and whether it came from the
     default branch, with that branch's name, or from the checkout with `--local-config`.
   - `issues`: open issues NexKit worked on, each with a `state` (`planning`, `planned` with the plan's link and profile, `implementing`, `paused` with its `resume_at`, `retrying` with its `retry_at`, `failed`, `in_pull_request`, `implemented`) and the link to its last run comment.
   - `pull_requests`: open NexKit pull requests, each with a `state` (`running`, `ready`, `blocked`, `failing`, `conflicting`, `merge_refused`, `merge_waiting`, `paused` with its `resume_at`, `retrying` with its `retry_at`, `failed`, `waiting`, `held`), the round and the link to its last round. A `held` one has an issue that a label holds (see [Labels](../../docs/autopilot.md#order-issues-and-steer-them-with-labels)). A `waiting` one has `waits_for`, the `bug` or split issue it waits for (none if unknown), and its `reason` (see [Failing checks the default branch has](../../docs/base-branch.md#failing-checks-the-default-branch-has)). It needs nobody unless it is in `needs_person`.
   - `recent_merges`: pull requests NexKit merged, newest first, with the state of each `merge.after_workflows` run.
   - `recent_closed`: pull requests NexKit closed without merging because their base branch already held their change, newest first, with the `outcome` (`already_on_base`: their issue closed as completed) and the `commit` that brought it, when known.
   - `needs_person`: only the items whose stored state names a reason for a person, each with what to do and why NexKit does not do it itself. The round's comment holds the rest. An entry of kind `setting`, about a setting rather than an item, has no number. So does kind `workflow`: a disabled or silent schedule.
   - `schedule`: the workflow's `state`, `last_scheduled_run` and `problem`.
   - `autopilot`, only with `autopilot.enabled`: the scope, `max_parallel`, and for each open issue in scope what the next sweep does with it, a `state` (`start` with its `command`, `split`, `revise`, `close`, `merge`, `active`, `waits`, `held`) and the `reason`. It also lists open issues with a wave label and no milestone that the milestone scope leaves out, as `waits`, which need no person (see [Labels](../../docs/autopilot.md#order-issues-and-steer-them-with-labels)).

     `split`, `revise`, `close` and `merge` say that the sweep files or revises the plan's parts, closes the issue or merges its pull request. Leave a `held` issue's label unless the user asks, since a person chose the hold.

   Rely on these states, not comment text. Do not post a command for a `planning`, `implementing` or `running` item. A `paused` item resumes by itself after its `resume_at`, unless it is also in `needs_person` ([Usage limits](../../docs/usage-limits.md#usage-limits)). A `retrying` item stopped on a transient error and runs its command again by itself at `retry_at` ([Transient errors](../../docs/merges-and-waits.md#transient-errors)). Posting the command meanwhile replaces that wait. A run comment that shows ⏭️ `continued` was carried on by a later run.

2. **Why a run stopped.** For a failed item, open its link, then run `gh run view <id> --log-failed`. In the agent or review job log, with the default `log.tool_output` of `truncated`, each tool call is a group titled `[mm:ss #turn] ▸ Tool …`, and failed calls appear as warnings. With `none`, each call is one plain `▸ Tool …` line ([Logs and transcripts](../../docs/configuration.md#logs-and-transcripts), [Open a run and read its log](../../docs/logs-and-artifacts.md#open-a-run-and-read-its-log)).

   The `transcript.md` in the `nexkit-agent` or `nexkit-review` artifact (`gh run download <id> -n nexkit-agent`) holds the whole conversation. An *Artifact not found* annotation on `report` means that the stage ran but stopped before it uploaded its artifact.

3. **Next actions.** Start with `needs_person`. Each reason starts with what to do. For details, find its stop in [When NexKit waits for a person](../../docs/needs-a-person.md#when-nexkit-waits-for-a-person), or for a plan [here](../../docs/needs-a-person-plans.md#when-a-plan-waits-for-a-person), and suggest what it says. For a `waits` or `held` autopilot issue, see [When autopilot waits](../../docs/autopilot-waits.md), or the stop above for a reason it has no entry for.

   Examples: the answers to a plan's questions, `/nexkit fix <instructions>` for another round or to answer a blocked conflict, or `/nexkit review` after a manual change is pushed, also on a person's pull request, such as one that changes a protected path.

   For a pull request that is ready to merge, suggest the checks in [Reviewing a pull request](../../docs/how-it-works.md#reviewing-a-pull-request). For a change to a plan, see [Changing a plan](../../docs/change-a-plan.md#change-a-plan). To see a plan, read its newest comment (`gh issue view <n> --comments`): it names the profile, each stage's models and why triage chose them.

   With autopilot on, do not post `/nexkit plan` or `/nexkit go` on an issue whose autopilot state is `start` or `active`: autopilot starts it or already did. Nor suggest one for what autopilot does by itself after a comment ([Autopilot](../../docs/autopilot.md#autopilot)). To make autopilot look again at once, for example after a *blocked by* change, start a sweep:
   `gh workflow run nexkit.yml -f command=autopilot -f number=autopilot`.
