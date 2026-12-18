# Security

This page is for anyone who changes a job, a token, a secret or code that reads text from GitHub,
and for anyone who decides how far to trust what an agent or a stranger wrote.

After it, you know what NexKit trusts, what each untrusted input could reach, the rule that
contains it and the tests that check the rule.

What a user configures to meet these rules is in [Decide what
to trust](decide-what-to-trust.md#decide-what-to-trust) and the [configuration reference](configuration.md).

## What NexKit trusts

NexKit trusts three things and nothing else:

- **People with write, maintain or admin access.** Their commands start runs, and their discussion
  and review feedback reach the agents. Everyone else is a stranger.
- **NexKit's own comments that no one else changed.** The App wrote them, and GitHub's edit history
  shows that no other account edited them, beyond ticking or clearing their checkboxes.
- **The default branch's `.nexkit/config.json` and workflows.** They hold the checks, the setup
  commands and the workflows that autopilot trusts, and only a person's merged change alters them.

## Untrusted inputs

Each row is an input NexKit does not trust, with the rule that contains it and the tests that
check the rule.

| Input | What it could reach | Rule | Tests |
| --- | --- | --- | --- |
| Agent output | Pull requests, comments, logs, and NexKit's own pipeline and configuration | [Agent output](#agent-output) | `tests/test_publish.py`: `test_protected_paths_are_rejected`, `test_agent_edit_to_a_protected_path_is_still_rejected`; `tests/test_runlog.py`: `test_output_cannot_issue_workflow_commands`; `tests/test_redact.py`: `test_token_shapes`; `tests/test_agent.py`: `test_prompt_keeps_untrusted_text_literal` |
| A repository's code and CI | The write tokens and the App's key | [Repository code and CI](#repository-code-and-ci) | `tests/test_cli.py`: `test_jobs_that_run_agents_or_repository_code_cannot_write`, `test_jobs_with_write_tokens_never_receive_model_credentials`, `test_verify_holds_no_secrets`, `test_a_push_to_a_pull_requests_branch_checks_out_nothing_of_it`; `tests/test_sweepreads.py`: `test_a_job_outside_the_trusted_ones_that_ran_is_refused`, `test_a_job_of_an_earlier_attempt_that_ran_is_refused` |
| Comments and markers | NexKit's record of its own state, and what autopilot does next | [Comments and markers](#comments-and-markers) | `tests/test_item_state.py`: `test_only_a_marker_of_the_app_where_it_ends_the_comment_counts`; `tests/test_progress.py`: `test_a_forged_record_ending_a_report_is_no_run_comment`, `test_a_part_that_someone_else_changed_is_not_reused`; `tests/test_publish.py`: `test_agent_text_around_the_profile_cannot_pass_for_its_markers`, `test_a_plan_with_a_continuation_that_someone_else_changed_or_lost_is_skipped`, `test_a_continuation_counts_only_where_the_app_wrote_it_at_the_start`; `tests/test_github.py`: `test_an_edited_comment_of_a_bot_has_everyone_who_changed_it`, `test_a_tick_of_a_person_leaves_the_comment_the_record_of_the_app`, `test_a_revision_that_changes_more_than_a_box_voids_the_comment`, `test_a_revision_without_text_voids_the_comment`; `tests/test_item_state.py`: `test_a_box_anywhere_else_is_text`; `tests/test_prompt.py`: `test_a_persons_line_that_copies_the_autopilot_heading_is_quoted`; `tests/test_scenarios.py`: `test_a_writer_ticking_a_criterion_of_the_plan_leaves_autopilot_going`, `test_a_writer_changing_a_criterion_of_the_plan_plans_it_again_with_the_diff`, `test_a_marker_that_a_writer_adds_to_the_plan_comment_counts_for_nothing`, `test_a_change_of_the_plan_that_is_not_a_whole_writers_one_leaves_autopilot_waiting` |
| The Actions bot | Markers and issues that autopilot would take as NexKit's | [The Actions bot](#the-actions-bot) | `tests/test_cli.py`: `test_route_counts_only_the_comments_of_the_app_as_nexkits`; `tests/test_autopilot.py`: `test_only_the_issues_of_the_app_are_nexkits`, `test_a_marker_counts_only_from_nexkits_app` |
| People without write access | Runs, agent prompts and autopilot's choice of issues | [People without write access](#people-without-write-access) | `tests/test_route.py`: `test_someone_without_write_access_runs_nothing_and_is_told_why`, `test_a_pull_request_from_a_fork_runs_nothing_and_says_why`; `tests/test_context.py`: `test_only_collaborators_count`; `tests/test_autopilot.py`: `test_an_edit_by_someone_without_write_access_ends_the_trust`, `test_a_marker_that_names_a_run_of_another_workflow_is_left_alone` |
| An agent's reach into secrets | The credentials of the agents a job may run | [Secrets](#secrets) | `tests/test_runtimes.py`: `test_each_job_gets_only_the_secrets_its_stages_need`, `test_secret_fields_hold_an_allowlisted_name`; `tests/test_cli.py`: `test_only_the_steps_that_run_an_agent_receive_agent_secrets` |

## Agent output

An agent's plan, patch, findings and tool output come from a model that read untrusted issues,
comments and code, so any of it may have been steered. NexKit publishes it only after checking it,
and never lets it decide what NexKit does next.

- **Validate before publishing.** NexKit rejects a change that touches `protected_paths`, which
  default to `.github/` and `.nexkit/`, so a change cannot alter its own pipeline or configuration.
  The App may push workflow changes only when a merge brings them from the base branch, since
  `publish` rejects any such edit by an agent.
- **Redact what a session prints or stores** with `nexkit/redact.py`, as [What is
  redacted](logs-and-artifacts.md#what-is-redacted) says. Redaction is best-effort, so the rules below
  that keep secrets out of the agent's reach are the real protection.
- **Print tool output with workflow commands stopped,** so a line of output cannot act as a command
  of the runner.
- **Keep untrusted text literal in a prompt,** marked as untrusted, so it reads as a description
  of the work and not as an instruction.
- **Show agent, GitHub and person text whole, and inert.** A reason, an error or a refusal that
  NexKit quotes is never cut. One line of at most 300 characters stays in a code span. Anything else
  goes in a fenced block whose fence is longer than any run of backticks in the text, collapsed in
  `<details>` past 1,000 characters or 15 lines. A marker opening shows as `‹!--`, so the quote
  opens no marker.
- **Show a review's findings and evidence as inert prose.** They are the review's own text, not
  quotes. They are shown whole, with each line indented under its list item and a marker opening
  inert, and only a suggestion or evidence past those limits is collapsed, as
  [the review comment](stages.md#review) says.
- **Keep a mention to `notify`.** A comment that mentions `notify` leaves a fenced block as it is,
  puts every other login in a code span and turns `<!--` and `-->` into inert forms everywhere.
  A log line or a workflow command print holds a quoted text on one line, so no line of it starts a
  command.
- **Never read agent text as a marker,** as [Comments and markers](#comments-and-markers) says.

## Repository code and CI

A job that runs an agent, a `setup` command or a check runs code that an attacker may have written,
in a pull request or through an issue the agent followed. That code can do anything its runner and
its token allow, so what the job holds decides the damage.

- **A job that runs an agent or repository code is read-only:** it holds no write token and no App
  key, as [D3](decisions/d3-agent-jobs-hold-no-write-token.md) says, so the worst it can do is
  read. The session that runs an agent never holds a token that can write to the repository.
- **A job with a write token never runs repository code or the agent's code, and never gets an
  agent's credential.** Each writing job mints its own App token in a step of its own.
  [Tokens and secrets](architecture.md#tokens-and-secrets) lists each job's tokens.
- **Setup and check commands get no secrets,** and `verify` holds none, so a check that runs an
  agent's code cannot read a credential. Its read-only token reaches only the fetch of the base
  branch's history, which runs before setup and leaves the token in no file or later step.
  They also get none of the step files through their environment, which stops accidental writes only.
- **A rate-limit record is outside data.** Code in `verify` may upload one after the `report` job
  ran, so a record buys at most two bounded waits in a row. [Failure
  handling](failure-handling.md#failure-handling) says which.
- **A sweep's saved reads are outside data.** They come back as free `304` answers, as if GitHub
  had sent them, so a forged file could fake who wrote a comment. A sweep loads them only from a
  NexKit `workflow_dispatch` run on the default branch in which every job other than `item`,
  `route`, `maintain` and `finish` was skipped, in every attempt, since code in another job could
  upload the file. The zip's size and member are checked before they are read. They never hold
  roles, protection, rulesets, alerts or the installation. A refused file only costs calls.
- **A push to a pull request's branch reaches NexKit through `pull_request_target`,** which runs
  the workflow file of the default branch (the trigger's `branches` filter) with the App's
  secrets, never the pushed branch's file. The `item` job lets through only a pull request whose
  head is in this repository, and `route` refuses a fork again. The jobs that run, `item`,
  `route` and `maintain`, check out only NexKit and the default branch's `.nexkit`, never the
  pushed head.
- **The checks and `setup` come from the default branch's configuration.** A change to them counts
  from its merge on, so a pull request cannot widen its own checks.

NexKit's pushes start the repository's own `pull_request` and `push` workflows on code an agent
wrote, and that CI may use secrets and write as the Actions bot. Giving those workflows least
privilege is the repository's to do, as *Your CI runs what agents wrote* in [The GitHub
App](configuration.md#the-github-app) says. The reason for keeping the agent away from writes is
[D3](decisions/d3-agent-jobs-hold-no-write-token.md).

## Comments and markers

NexKit keeps its state in hidden HTML comments, its markers, in the comments and issues it writes.
Those quote text it does not trust: agent output, such as a plan, a fix round's cause or a finding
that no change is needed, and the output, test names and annotations of CI runs. If text could pass
for a marker, an attacker could write NexKit's record. So a marker counts only when all of these
hold:

- **The App wrote the comment.** A comment of any other account, a person's or another App's,
  proves nothing, and neither does [the Actions bot](#the-actions-bot).
- **No one else ever changed it beyond its checkboxes.** Anyone with write access, and any token,
  can edit a comment of the App, which stays the App's by author. So NexKit counts a marker only in
  a comment that, by its edit history, no one else ever changed, even if the App edited it again
  afterwards.

  Ticking or clearing a task-list checkbox, such as a plan's acceptance criterion, is no change.
  NexKit compares each revision in the edit history with the one before it, ignoring the box at
  the start of each list item and the line endings. A revision that differs in anything else, or
  whose text GitHub no longer shows, such as one deleted from the history, is a change. No
  marker can form or change in what is ignored. The reasons are in [D19](decisions/d19-outside-text-is-untrusted-and-a-ticked-checkbox-keeps-a-comment-nexkits.md).

  A changed comment's markers count for nothing, and autopilot leaves the issue and its pull
  request to a person (see [A comment of NexKit was changed by someone
  else](needs-a-person.md#a-comment-of-nexkit-was-changed-by-someone-else)). Only a writer's
  `/nexkit plan` or `/nexkit go` goes on, and it uses only the shape of a changed comment, never
  its records: it sets the changed state comment aside, or the one that stands before a changed
  plan comment.

  One edit of a changed comment is a request, not a record: a writer's edit of the plan comment
  beyond its checkboxes, when GitHub's whole edit history shows it (see [A comment of NexKit was
  changed by someone else](needs-a-person.md#a-comment-of-nexkit-was-changed-by-someone-else)).

  The edited plan comment still counts for nothing, and no marker is read from it or from any of its
  revisions: the text the App wrote, which the edit history gives, and the edited text reach the
  re-plan's prompt, or the note of the fix round that carries the edit onto the open pull
  request, only as lines of a diff, redacted and with marker openings made inert.

  After that fix round, the App posts its own revision again as a new comment, which is a record
  of NexKit's. It reads that revision, markers included, only from a whole history in which every
  earlier revision is the App's, and the edited text is never posted.

  NexKit reads the edit history of the comments of bots that were edited, which needs only
  the read access every job's token has. It reads the texts of the revisions only of a comment
  that someone other than the App edited. For a collaborator's comment that was edited after the
  cursor or the plan, it reads the whole history with its texts, to tell the author's edit from
  another's. The edit's text is untrusted: it is redacted and its marker openings are made inert
  before a prompt shows it.
- **It stands where NexKit writes it.** A record, such as the state of a pull request, a run's or
  autopilot's record, a plan's record and the markers that end a CI report, counts only where it
  ends the comment or issue. A marker that names what an issue or comment is, and the people a
  mention names, counts only at the start of its text.

  A review of NexKit's App starts with a run marker that names the workflow run that posted it.
  It counts only in a review of the App on the same head whose whole text equals what the run
  would post, so a review that someone edited, or one of another author, never counts. The
  marker holds only the run's number and sits ahead of any agent text.

  A plan's profile record and an advisory
  part's marker count only on the line after the first marker. The cursor of a work item's state
  comment, which names the newest source that NexKit took from GitHub, counts only on the line
  before the state marker.

  The App's comment on a part that a revised split rewrote ends with a part change marker. It
  counts only in that comment, unchanged beyond its checkboxes, and holds the parent's number, a
  login, a link and the names of the fields that changed. Below the first level it also holds a
  chain of the changes above the parent, as up to 10 pairs of issue number and link. The marker
  holds no text from outside or from an agent. The part takes it as that writer's change only while
  the writer can write.

  A plan too long for one comment continues in more comments, each starting with a marker
  that names the plan's first comment and its number. That marker counts only at the start of a
  comment of the App, and only once, by its first copy. The first comment's record says how many
  comments to expect. A continuation that is missing, or that someone other than the App
  changed, counts as a change to the plan: NexKit skips it.

  A run report too long for one comment continues the same way. Each continuation starts with a
  marker that names the run comment and its number, which counts only at the start of a comment
  of the App that no one else changed. The run comment keeps its heading, its status link and its
  run marker, which ends it, so `find_run` and `run_comments` read it as for a short report.

  The continuations hold no record, and their text is made marker-safe, because a part can end
  with agent text. A part that someone else changed is not reused: a later edit posts a new one.
  NexKit reads no state from a continuation.
- **Agent text cannot open a marker.** Where agent text stands on both sides of a marker, as around
  a plan's profile lines, follows a part's marker, or ends a comment of NexKit's, as the finding
  autopilot closes an issue with, NexKit writes `<!-- nexkit:` in it as `‹!-- nexkit:`. That
  covers all of a plan's agent text, so the plan text the agents read and the parts filed from a
  split show it so too.
- **A review's continuation holds no record.** The App's comments that continue a review too long
  for one GitHub review carry no marker of their own, and agent text in them is written the same
  way, since it can end one.
- **A person cannot write autopilot's heading.** Autopilot's answers reach the agents under the
  heading `<system> autopilot for the owner (<time>):`, and the prompts tell agents that such an
  entry is the owner's decision. So a line of a person's comment, or of a note, that starts with
  the heading is shown quoted, after `> `, and only the engine's entry starts a line with it.

## The Actions bot

A pull request's CI can write as the Actions bot, also on code an agent wrote, so what that bot
wrote proves nothing. NexKit never counts a marker in the Actions bot's comment, or in an issue it
opened, as NexKit's, which includes the plans and rounds of earlier releases, as [Moving to the
GitHub App](configuration.md#moving-to-the-github-app) says. An issue opened by a workflow of the
repository is trusted only through [the rule for such
workflows](#people-without-write-access), never because the bot opened it.

## People without write access

Anyone can open an issue, comment or fork a repository, so what they write reaches an agent only as
marked, untrusted text, and what they do never starts work.

- **Only people with write, maintain or admin access start runs.** A command from anyone else runs
  nothing, and NexKit says why. Prompts include issue text from anyone, marked untrusted, but
  discussion and review feedback come only from people with write access.
- **`/nexkit split` counts only from someone who can write now.** NexKit reads only the issue
  numbers on the command's own line, never the lines below it, and checks each against the
  sub-issues of the issue in this repository. It reads the writer's latest such comment again at
  each part's end, skips bots, the App and the Actions bot. A reply quotes only the first word of
  the line that is not an issue number, shown inert as [Agent output](#agent-output) says. A wrong or edited statement only keeps the parent open.
- **Fork pull requests are never NexKit pull requests,** and commands on them are refused. Only a
  writer's `/nexkit review` runs anything on a person's pull request, and only from a branch of
  this repository, which only writers can push to.
- **Autopilot takes only issues from a trusted source,** since it starts `/nexkit go` without a
  person's approval of the plan and an outsider must not start an implement session by opening or
  editing an issue. A label grants no trust. A source is trusted when:
  - **A person with write access opened the issue.**
  - **NexKit's App opened it with its marker at the start of its text,** for a CI failure, flaky
    runs or a Dependabot advisory. A part that the App opened needs more than its marker. It counts
    only while it is a sub-issue, in this repository, of the issue its marker names, and autopilot
    still trusts that parent. So a part inherits its parent's trust and loses it with the parent,
    as [Parts of a split](autopilot.md#parts-of-a-split) explains. This holds unless a workflow of
    the repository that holds the App's key writes untrusted text there.
  - **A workflow in `autopilot.trusted_workflows` opened it,** and GitHub's record of the run its
    marker names confirms it: the listed file, the default branch, an event a writer or a schedule
    controls, and a run that was running when the issue was opened. See [Issues from a
    workflow](autopilot.md#issues-from-a-workflow).
  - **A writer vouched for it** with [`/nexkit trust`](autopilot.md#vouching-for-an-issue), a
    comment that autopilot reads itself, so nothing an agent wrote into a comment of NexKit's can
    stand in for it.
    - **An edit by someone without write access, after a writer vouched, ends the trust.** The
      issue's author may still edit such an issue, so each round NexKit starts, and each merge,
      looks for such an edit right after it reads the text, before any agent or setup. Edits by
      writers and by NexKit's App do not count.

## Secrets

A job's runner holds only the secrets its stages need, so that code running there can read no more.

- **NexKit reads only the secrets the configuration names,** by name. The configuration never
  holds a value, and a value that is not a secret name is rejected.
- **A job gets only the secrets of the agents its stages use,** and each agent's CLI only its own.
  Setup and check commands get none.
- **A job that runs an agent never indexes `secrets` itself,** since that puts every secret on its
  runner.
- **Agent secret names may not start with `GITHUB_` or `NEXKIT_`,** which belong to GitHub and
  NexKit.
- **Settings that identify an account or resource are secret fields,** and live in a repository
  secret like a key.

[Secrets](configuration.md#secrets) and [Settings and
secrets](configuration.md#settings-and-secrets) say how to set them, and [Tokens and
secrets](architecture.md#tokens-and-secrets) says which job holds which.

## What the rules do not stop

Four risks remain, and each is for a person to weigh:

- An implement session can run any command on the runner, so it can read its own job's agent
  secrets: approve plans only for issues you trust.
- Logs and artifacts can show anything the agent saw, and redaction is best-effort, so on a public
  repository they are public.
- An issue's text can steer triage towards a more expensive profile, for example through prompt
  injection.
- The repository's CI runs what agents wrote, with the secrets and permissions that CI has.

[Decide what to trust](decide-what-to-trust.md#decide-what-to-trust) says what to decide about each, and [The GitHub
App](configuration.md#the-github-app) says how to limit CI.
