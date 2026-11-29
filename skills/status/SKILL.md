---
name: status
description: Show the state of NexKit work in the current GitHub repository - issues being planned or implemented, open NexKit pull requests and what each waits for, recent automatic merges and what needs a person - and suggest the next action. Use when the user asks what NexKit is doing, why a run stopped, or to pick up NexKit work in a new session.
---

# Show NexKit status

Change nothing. The NexKit CLI ships with this plugin; run it as
`python3 <base directory of this skill>/../../bin/nexkit` (Python 3.12 or newer). Below,
`nexkit` means that command.

The plugin can be newer or older than the repository's release; states and advice match
that release. The CLI sees to that: when `.github/workflows/nexkit.yml` pins another
release, it fetches and runs that one, and says on stderr which release runs and from
which folder. Then read the docs in that folder, not the plugin's linked below. When
it says instead that the workflow runs NexKit's code from another repository, ask the user
whether to trust that repository; if so, run it again with
`NEXKIT_KIT_REPOSITORY=<that repository>` set.

1. **Snapshot.** Run `nexkit status --json` in the repository. It reads GitHub with the
   `gh` login, judges with the `.nexkit/config.json` on the default branch, as the
   pipeline does, whatever branch the checkout is on, and warns on stderr when the
   checkout's file differs; `--local-config` previews the checkout's instead. On a large
   repository, give it a minute before you take it for stuck; stderr shows progress. It
   returns:
   - `repository`: the repository it read, as `OWNER/REPO`.
   - `configuration`: the path of the configuration it judged with, and whether it came
     from the default branch, with that branch's name, or from the checkout with
     `--local-config`.
   - `issues`: open issues NexKit worked on, each with a `state` (`planning`, `planned`
     with the plan's link and profile, `implementing`, `paused` with its `resume_at`,
     `retrying` with its `retry_at`, `failed`, `in_pull_request`, `implemented`) and the link
     to its last run comment.
   - `pull_requests`: open NexKit pull requests, each with a `state` (`running`, `ready`,
     `blocked`, `failing`, `conflicting`, `merge_refused`, `merge_waiting`, `paused` with its
     `resume_at`, `retrying` with its `retry_at`, `failed`, `waiting`, `held`), the round and
     the link to its last round. A `held` one
     has an issue that a label holds (see *Labels* under
     [Autopilot](../../docs/autopilot.md#autopilot)), which only a person releases. A `waiting` pull
     request has `waits_for`, the autopilot `bug` issue it waits for, and the `reason`
     (see *Failing checks the default branch has* under
     [Stages](../../docs/stages.md#stages)). Like a `merge_waiting` one, it needs
     nobody unless it is also in `needs_person`.
   - `recent_merges`: pull requests NexKit merged, newest first, with the
     state of each `merge.after_workflows` run.
   - `recent_closed`: pull requests NexKit closed without merging, newest first, with the
     `outcome` (`already_on_base`: the base branch already held their change, so their
     issue closed as completed) and the `commit` that brought the change, when known.
   - `needs_person`: only the items that need a person, with the reason: what to do, why
     NexKit does not do it itself, and what to look at, such as a question,
     failing checks or files a code owner reviews. An entry about a setting rather
     than an item, of kind `setting`, has no number.
   - `autopilot`, only with `autopilot.enabled`: the scope, `max_parallel`, and for each
     open issue in scope what the next sweep does with it, a `state` (`start` with its
     `command`, `split`, `close`, `merge`, `active`, `waits`, `held`) and the `reason`. It
     also lists open issues with a wave label and no milestone that the milestone scope
     leaves out, as `waits` that need no person (see *wave* under
     [Autopilot](../../docs/autopilot.md#autopilot)). `split`, `close` and `merge` say that
     the sweep files the plan's parts, closes the issue, or merges its pull request. Do not
     take the label off a `held` issue unless the user asks: holding it was a person's choice.
   Rely on these states, not comment text: they come from NexKit's
   markers. Do not post a command for a `planning`, `implementing` or `running` item; it
   would queue behind the running one. A `paused` item resumes by itself after its
   `resume_at`, unless it is also in `needs_person` (see
   [Usage limits](../../docs/work-without-a-command.md#usage-limits)). A `retrying` item stopped on
   a transient error and runs its command again by itself at `retry_at` (see [Transient
   errors](../../docs/merges-and-waits.md#transient-errors)); posting the command meanwhile
   replaces that wait. A run comment showing ⏭️ `continued` was carried on by a later run.

2. **Why a run stopped.** For an item that failed, open its link, then run
   `gh run view <id> --log-failed` for the details. In the agent or review job log, with
   `log.tool_output` at its default `truncated`, each tool call is a group titled
   `[mm:ss #turn] ▸ Tool …`, and failed calls appear as warnings. With `none`, each call is
   one plain `▸ Tool …` line, with no group or warning (see
   [Logs and transcripts](../../docs/configuration.md#logs-and-transcripts)). The
   `transcript.md` in the `nexkit-agent` or `nexkit-review` artifact
   (`gh run download <id> -n nexkit-agent`) has the whole conversation. An *Artifact not
   found* annotation on `report` means that stage ran but stopped before uploading.

3. **Next actions.** Start with `needs_person`. Each reason starts with what to do; for
   details, find its stop in
   Troubleshooting, [When NexKit waits for a
   person](../../docs/troubleshooting.md#when-nexkit-waits-for-a-person), and suggest what
   it says, for example the answers to a plan's questions, `/nexkit fix <instructions>`
   for another round or to answer a blocked conflict, or `/nexkit review` after pushing a
   manual change, also on a person's pull request, such as one for a protected path. For a pull
   request that is ready to merge, suggest the checks in [Reviewing a pull
   request](../../docs/how-it-works.md#reviewing-a-pull-request); for a change to a plan,
   [Changing a plan](../../docs/stages.md#stages). To see a plan, read the newest
   plan comment (`gh issue view <n> --comments`): it names the profile, each stage's models
   and why triage chose them. With autopilot on, do not post `/nexkit plan` or
   `/nexkit go` on an issue whose autopilot state is `start` or `active`: autopilot starts
   it or already did. Nor suggest one for what autopilot does by itself after a comment
   (see the configuration's [Autopilot](../../docs/autopilot.md#autopilot)). To make autopilot look again at once, for example after a
   *blocked by* change, start a sweep:
   `gh workflow run nexkit.yml -f command=autopilot -f number=autopilot`.
