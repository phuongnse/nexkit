# Configuring autopilot

This page is for the owner who turns autopilot on, or who changes what it takes. After it, you can set autopilot up, choose its scope and order, and see what it does with each issue. [Work NexKit starts by itself](work-without-a-command.md#autopilot) says how its sweeps decide and the [configuration reference](configuration.md) gives every default.

## Autopilot

Autopilot works through the open issues in scope without commands, so nobody needs to post `/nexkit plan` or `/nexkit go`. It starts the one command that moves each issue on. The block lists every `autopilot` key with its default, except that `enabled` is shown turned on.

```json
"autopilot": {
  "enabled": true,
  "scope": "milestone",
  "max_parallel": null,
  "answer": "never",
  "lost_after_minutes": 30,
  "max_parts": 10,
  "max_depth": 3,
  "watch_workflows": [],
  "trusted_workflows": [],
  "priority": ["nexkit:ci", "nexkit:dependabot", "nexkit:flaky"],
  "labels": {},
  "dependabot": null
}
```

### Turn on autopilot

1. Set `"enabled": true` and choose a `scope`. The default, `milestone`, takes the earliest open milestone (see [Choose the scope](#choose-the-scope)).
2. Set `notify` to say whom NexKit mentions when it needs a person (see [Mentions](merges-and-waits.md#mentions)).
3. Pair autopilot with [automatic merge](merges-and-waits.md#automatic-merge) (`merge.auto`), [conflict resolution](merges-and-waits.md#conflicts-with-the-base-branch) (`conflicts.auto_resolve`) and [parent closing](merges-and-waits.md#parent-issues) (`close_parent_issues`). Without `merge.auto`, an issue moves on only when a person merges its pull request.
4. Start a sweep, a run that looks at every issue in scope:

```sh
gh workflow run nexkit.yml -f command=autopilot -f number=autopilot
```

Sweeps then run by themselves, as [What starts a sweep](work-without-a-command.md#what-starts-a-sweep) lists. They run one at a time, with no agent and no agent credential. A sweep asked for while another waits to start replaces it in the queue, so many requests lead to one more sweep. The workflow must listen to the events that start them, as `nexkit init` writes it, and to `workflow_run` ([When a finished run is noticed](#when-a-finished-run-is-noticed)). `nexkit doctor` warns when it does not. Commands that autopilot starts show as `/nexkit plan (autopilot)`, and a person can still post any command.

To move one issue on by a step before the next sweep, see [Move an issue on by hand](move-an-issue-on-by-hand.md).

### What autopilot does with each issue

This table gives the outcome for each state of an open issue in scope, at each sweep.

| The issue | Autopilot |
|---|---|
| Ready, with no plan | Starts `/nexkit plan`. |
| Plan has no questions and is not too large | Starts `/nexkit go`. |
| Plan names issues to close first (`prerequisites`) | Waits for them, then starts `/nexkit go` ([how](autopilot-waits.md#a-plan-waits-for-an-issue-it-names)). |
| Plan's change needs protected paths (`protected`) | Nothing: a person makes the change by hand, and `notify` is mentioned. |
| Plan finds that no change is needed (`no_change`) | Closes the issue as completed, with the finding and the run that passed since. |
| Collaborators commented, or a writer edited the issue's title or text, their comment or the plan comment, after the plan | Starts `/nexkit plan` again with their changes. When only plain comments came, the plan's job first runs the [change check](change-a-plan.md#change-a-plan): a question or a thanks runs no plan agent and posts no plan, and autopilot goes on from the plan it has. An edit by someone who cannot write, by a bot, or that changes only whitespace, Markdown formatting or checkboxes starts nothing, and a plan comment with an incomplete edit history waits for a person. |
| Plan is too large and suggests a split | Creates the parts as sub-issues, in order, and closes the open pull request as superseded (see [Parts of a split](#parts-of-a-split)). |
| Plan has questions, all with a recommended option | With `answer: "recommended"`: posts the answers and starts `/nexkit plan` again. |
| Blocked `/nexkit go` or fix round, all with a recommended option | With `answer: "recommended"`: posts the answers and starts `/nexkit go` or `/nexkit fix` with them. |
| Blocked `/nexkit go`, and a recommended option changes the scope (`replans`) | With `answer: "recommended"`: starts `/nexkit plan` with the answers. A fix round with such an option waits for a person. |
| Blocked `/nexkit go`, and a recommended option waits for an open issue (`waits_for`) | With `answer: "recommended"`: marks the issue *blocked by* it, and starts `/nexkit go` once it closes ([how](autopilot-waits.md#an-answer-waits-for-an-issue-it-names)). |
| Answers asked again, and no person commented since | Nothing: a person decides, and `notify` mentions them. |
| Blocked `/nexkit go` finds no change needed, and its question recommends its `closes` option | With `answer: "recommended"`: closes the issue as completed, with the finding. |
| Blocked, and a recommended option only closes the issue, other than as the row above says | Nothing: a person answers, and `nexkit status` lists it under *Needs a person*. |
| Blocked, because its change needs protected paths | Nothing: a person makes that change, and `notify` is mentioned. |
| Plan's parts are titled like the issue | Creates no parts, and starts `/nexkit plan` once more with a note naming those titles. |
| Plan is too large and suggests no parts | Starts `/nexkit plan` once more, asking for parts that each fit one session. A second such plan waits for a person. |
| Plan splits it into more than `autopilot.max_parts` parts, ten by default | Creates no parts, and starts `/nexkit plan` once more, asking for fewer, larger parts. A second such plan waits for a person. Autopilot never files a split cut. |
| Blocked or failed `/nexkit go`, not for running out of time, and something changed since its round started. A change is a collaborator's comment, other than with a command, a writer's edit of the issue's title or text or of their own comment, or an issue that blocks it closed, such as one a person marked as its blocker after the round asked to wait for it. | Starts `/nexkit plan`, so the plan holds the change. Otherwise it waits for a person. A blocker that closed before the round started changes nothing. |
| `/nexkit go` or fix round ran out of time | Starts `/nexkit plan` once, asking for parts that each fit one session. When that plan does not split the issue and needs nobody, starts `/nexkit go`, or `/nexkit fix` on its pull request. |
| Parent whose sub-issues are all closed | With `close_parent_issues`, NexKit closes it, unless a person must decide: no sub-issue completed, a parent whose stored state was written before it had sub-issues, or its only completed one is past the first ten. Without the setting, a person closes it. Its own plan, when it finds no change, closes it. |
| A writer changes an issue that autopilot split, after its plan | Plans it again once, then revises its parts (see [Parts of a split](#parts-of-a-split)). Changes that start nothing above start nothing here, nor does any change to a split made by hand. |
| Parent whose plan, from before autopilot filed its parts, lists more parts than it has sub-issues | Nothing: a person opens the missing parts or closes the parent. NexKit does not close it when its sub-issues close. |
| In a wave above 0, with an issue of a lower wave in its milestone open | Nothing yet: it starts once they are closed (see [Labels](#order-issues-and-steer-them-with-labels)). |
| On hold | Nothing: no plan, no `/nexkit go`, no round and no merge (see [Labels](#order-issues-and-steer-them-with-labels)). |
| A label of `autopilot.priority`, such as `nexkit:ci` | Goes first, in the list's order, and is in scope without a milestone. |
| Anything else that needs a person | Nothing: a person decides, and `notify` mentions them once. `nexkit status` lists it under *Needs a person* (see [People stay in charge](work-without-a-command.md#people-stay-in-charge)). |
| Running or paused, or its pull request is open and NexKit carries it on | Nothing: the run, or the pull request's automatic rounds, carry it on. |
| Approved pull request, and GitHub refused the merge until checks pass | Tries the merge again, and merges once they pass. A failing required check gets an automatic fix round within `fix.max_auto_rounds`, unless the default branch fails the same way while its bug issue is open. A new commit gets `/nexkit review`. Checks that neither pass nor fail within six hours wait for a person. |
| Pull request waits for a bug issue about the default branch | Nothing while that workflow fails and the issue is open. Then it starts its review (see [Watch CI on the default branch](#watch-ci-on-the-default-branch)). |
| The last issue in scope closed | Mentions `notify` once, that the milestone is done, and asks a person to close it. With `null`, the same for each finished milestone, without asking a person to close it, while the other milestones go on (see [Done notices](work-without-a-command.md#done-notices)). |

### Choose the scope

The scope decides which open issues autopilot takes, and it never touches one outside.

- **`milestone`** (the default) takes the open issues of the earliest open milestone: by due date, then the oldest, skipping milestones with no issues. When all its issues are closed, autopilot stops there until a person closes the milestone. It never starts the next milestone by itself.
- **`null`** takes every open issue, in every milestone and without one. Then the *blocked by* relationships alone decide what starts. To hold an issue back, do not open it yet.

**Changing the scope.** Work under way is not stopped, and an open pull request keeps its automatic fix and conflict rounds. Three things then wait for a person: an approved pull request whose merge waits for checks, since only sweeps retry that merge and they look at the scope alone; a pull request that waits for a `bug` issue about the default branch, since only sweeps end that wait; and an issue in scope that a blocker outside it holds. Issues that left the scope stay open until they are in scope again.

### Order issues and steer them with labels

The order decides which ready issue starts first. The settings below can change that order, or make an issue wait or hold.

- **Order.** Issues with a label of `autopilot.priority` go first, in the list's order, and an issue with several takes the highest. By default those are NexKit's own issues: `bug` issues for CI failures, then [Dependabot advisories](dependabot-advisories.md), then flaky runs. Then, with `null`, come the issues of each open milestone in the milestone scope's order, then those without one. Each group is oldest first. With `max_parallel`, an earlier milestone's issues start first.
- **Ready.** An issue is ready when no issue that blocks it (GitHub's *blocked by* relationships) is open. Sub-issue order does not count, and text such as "Depends on #12" is not read. A parent issue is not planned itself: its sub-issues are, unless a writer changes it (see [Parts of a split](#parts-of-a-split)). Mark *blocked by* only for a real prerequisite, since an unneeded mark slows the work. Touching the same files is no reason, since NexKit resolves conflicts. The [`request` skill](../skills/request/SKILL.md) has the rules.
- **Labels.** Each label is declared once in `autopilot.labels`:

  ```json
  "autopilot": {
    "priority": ["nexkit:ci", "nexkit:dependabot", "bug", "nexkit:flaky"],
    "labels": {
      "journey":           {"wave": 1},
      "last-in-milestone": {"wave": 2},
      "on-hold":           {"hold": true}
    }
  }
  ```

  - **`priority`** lists labels, highest first. Ready issues with a listed label go first. A listed label also puts an issue in scope without a milestone, or outside the earliest one, so a person's `bug` issue does not wait behind the milestone. `nexkit init` creates the labels of NexKit's own issues, `nexkit:ci`, `nexkit:dependabot` and `nexkit:flaky`. Each sweep adds them to open NexKit issues that lack them, and until then an issue counts by its marker. `[]` puts NexKit's issues with the rest.
  - **`wave`** is a number, 0 for an issue whose labels set none, and the highest counts. An issue of wave N runs once every issue of a lower wave in its milestone is closed, as each sweep reads. So later issues and the parts of a split count without any *blocked by* mark. Issues of one wave run side by side.

    An issue never waits for an issue above it, or for one that a person marked as *blocked by* it, an issue above it, or an issue of its wave or a higher one, so nothing waits in a circle. An issue with a wave and no milestone waits for a person under `null` or with a `priority` label. Otherwise it is outside the scope. `nexkit status` says what each waiting issue waits for.
  - **`hold`** makes autopilot start nothing for an issue with the label: no plan, no `/nexkit go`, no automatic fix or conflict round, and no merge of its pull request. A round already running finishes, also after a transient error or the usage limit, and ends as `held`, with what it kept back. A round that cannot read the label holds too.

    Removing the label starts a sweep, which takes the issue again and starts what was kept back: the automatic fix round within `fix.max_auto_rounds`, the merge, the conflict round, or `/nexkit review` when the pull request got a new commit or stopped conflicting. A held issue takes no place within `max_parallel` once no run on it is under way, and a person's own commands still run. `nexkit status` shows the pull request as held by a label.

    Releasing a hold needs autopilot to take the issue. The pull request NexKit opens for the issue does not get the label.
  - **Labels never grant trust.** Anyone with triage access can add one, so trust stays with markers, authors and [`/nexkit trust`](#vouching-for-an-issue).

  `nexkit doctor` reports a label in `priority` or `labels` that the repository lacks, since no issue can carry it, and one spelled otherwise, since NexKit compares labels exactly. GitHub creates NexKit's own labels the first time NexKit uses them.

### Which issues autopilot trusts

Autopilot skips a person's approval of the plan, so the issue text drives an implement session, which can read the secrets of its job. It takes only issues that a writer opened, since only writers can edit them, and those that NexKit or a [trusted workflow](#issues-from-a-workflow) opened. A writer can vouch for any other issue with [`/nexkit trust`](#vouching-for-an-issue). `nexkit status` shows the issues it leaves alone and why. Parts inherit the trust of their parent (see [Parts of a split](#parts-of-a-split)).

### Run several issues at once

`max_parallel` limits how many issues autopilot works on at once. Its default is `null`.

A paused run is carried by the [waiting runs](usage-limits.md#resuming-after-the-reset), however far away its reset is, even a weekly one. They hold a runner while they wait, which is billed on private repositories.

- **`max_parallel`.** An issue counts while a run on it is running or paused, while its pull request is open and needs nobody, and while a command that autopilot started has not run yet. An issue that waits for a person does not count. A bug issue for a CI failure that pull requests wait for, and each of its parts, starts even at the limit, since only it ends their wait. With `null`, every ready issue starts at once.

### Calls left of GitHub's API

Before a sweep starts a command, it reads how many API calls the App has left, which costs no call. With fewer than `ROUND_CALLS` in `nexkit/autopilot.py`, it starts nothing, so no round spends agent time and then cannot publish. Each issue it would have started waits for no person and counts toward no budget, and its reason gives the reset time in UTC.

With `usage_limit.resume` on and the reset at most `usage_limit.wait_minutes` away, the sweep starts the `resume` run that [waits for paused commands](usage-limits.md#resuming-after-the-reset), and gives it the reset time. That run waits for the reset, without spending any of the App's calls, and then starts a sweep, which starts the command. Only one such run waits for a reset: a run that starts after its reset does nothing.

With `usage_limit.resume` off, or a reset further away than `usage_limit.wait_minutes`, the first sweep after the reset starts the command, which is usually the hourly `schedule`. A person's command, a resumed run and the rounds that a run starts itself are not checked. `nexkit status` reads the calls left of the token it runs with, so it shows this wait only when that token is short, such as the App's.

### What a sweep reads and what it costs

A sweep reads the issues in scope with their comments and events, NexKit's pull requests and their checks, workflow runs, and the CI of watched workflows. When an earlier sweep saved its reads, it loads them first. It then costs a few fixed calls, plus the calls of what changed, since GitHub answers an unchanged read with a free `304`. Otherwise it costs one call for each read. Each job's log lists its charged calls by kind.

### Let autopilot answer questions

`answer` decides whether autopilot answers questions itself. The default, `never`, leaves every question to a person.

- **Answers.** Plans, and implement and fix rounds that stop as `blocked`, mark the recommended option of each question `(recommended)`. With `answer: "recommended"`, autopilot answers only when every question has one. It posts the answers in a NexKit comment. The plan, implement and fix prompts tell agents to follow each answer as the owner's decision and never to ask it again. When it answers, or splits an issue, `notify` is not mentioned.
- **Once in a row.** If the plan or round its answers started asks again, and no person has commented on the issue or its pull request since, it waits for a person.
- **Outside action.** The prompts never recommend an option that needs a person to act outside NexKit, such as downloading files, so such a question waits at once. A change that needs protected paths (`protected`) gets no answer and no `/nexkit go`. Only paths that really are protected count.
- **Closing.** When a blocked `/nexkit go` finds that no change is needed (its `no_change`), and its one question recommends the option that closes the issue (its `closes`), autopilot starts no other round. It closes the issue as completed, with the finding in a comment. A round whose recommended answer is to wait or do more is answered like any blocked round.
- **Replans.** An option that changes the scope, such as splitting the issue or doing other work first, is named in `replans`. A blocked `/nexkit go` that recommends one gets `/nexkit plan` with the answers, and that plan's `/nexkit go` counts as the round its answers started. A blocked fix round with such an option waits for a person. Work that no issue holds yet is a replan, so autopilot never waits for a missing issue.
- **Waits.** An option that waits for an open issue is named in `waits_for` and marked *(waits for #N to close)*. Autopilot's or a writer's pick of it for a blocked `/nexkit go` marks the issue *blocked by* that issue ([how](autopilot-waits.md#an-answer-waits-for-an-issue-it-names)).
- **Closing option.** An option that only closes the issue closes it as not planned when a person picks it, with `/nexkit go`, `/nexkit plan` or a plain comment. No agent runs. Autopilot never picks it without a round's finding.

The marker comment, the other bots' comments and the counting of replans are in [Answers and splits](work-without-a-command.md#answers-and-splits). [A question without a recommended option, or asked again](needs-a-person-runs.md#a-question-without-a-recommended-option-or-asked-again) says what a person does.

### Commands autopilot starts

Autopilot starts one command for each state of an issue, and keeps one comment on the issue that names the last command, with its note and run.

A command that did not run, such as one `route` refused, starts again at once, then 30, 60 and 120 minutes after its last start. When the fifth start does not run either, the issue waits for a person. A person's own command waits for a person. [A command starts once](work-without-a-command.md#a-command-starts-once) and [Runs that never end](work-without-a-command.md#runs-that-never-end) give the details. [Replaced sweeps and lost steps](work-without-a-command.md#replaced-sweeps-and-lost-steps) covers a dispatch that names no run.

`autopilot.lost_after_minutes` is how long a sweep waits when it cannot read the command's workflow run, how long a run that a round started next may go unstarted, and how long an item's state may hold an agent run that never started before a sweep lets it go (see [A stored agent run that never started](work-without-a-command.md#a-stored-agent-run-that-never-started)). It takes 5 to 1440 minutes.

### Watch CI on the default branch

Two settings make autopilot watch a workflow on the default branch. `merge.after_workflows` starts the workflow after each merge and has autopilot watch it. `autopilot.watch_workflows` only watches: its runs come from the workflow's own triggers, such as a `schedule`, a `push` or `workflow_dispatch`. Choose the second when a run after every merge mostly repeats work. A run every few hours gives the same watch at a fraction of the runner time:

```yaml
# .github/workflows/ci.yml
on:
  pull_request:
  schedule:
    - cron: "17 */4 * * *"
  workflow_dispatch:
```

```json
"autopilot": {"enabled": true, "watch_workflows": ["ci.yml"]}
```

The cost is time: a failure is found at the next run, not after the merge that caused it. Until then no `bug` issue is open. `nexkit doctor` warns when a listed file is missing, or has no `schedule`, `push` or `workflow_dispatch` trigger. A workflow is in one of the two lists, not both.

When the latest run of a watched workflow fails, its failed jobs run once more, never more often. When a later attempt fails too, autopilot opens a `bug` issue in scope, labelled `nexkit:ci`. That issue mentions `notify`, and by default goes before every other issue, since `autopilot.priority` lists `nexkit:ci` first.

A pull request that fails the same way waits for it as `waiting`, without using `fix.max_auto_rounds`. Once the workflow passes on the default branch again, or the issue closes, a sweep starts `/nexkit review`. The records, and the runs that are not recorded, are in [CI on the default branch](ci-on-the-default-branch.md#ci-on-the-default-branch).

A check fails the same way when the first line of its `run` is the command of a failed step, such as `scripts/test.sh` in both. When both name failing tests, every test failing in the check must have failed there too. The check names its tests from the JUnit XML files in `results`, and annotations name the rest. So a test reporter that writes JUnit files and annotates failures gets the fix round at once, with `checks: read` as `nexkit init` writes it. See [Failing checks the default branch has](base-branch.md#failing-checks-the-default-branch-has).

**Flaky runs.** Each failure in a [flaky run](ci-on-the-default-branch.md#flaky-runs) gets one `bug` issue, labelled `nexkit:flaky`, which mentions `notify` and is planned after the `nexkit:ci` and Dependabot issues. A run whose failures would open more than five issues records them on one issue for the run instead. The hourly run also records the flaky tests that passing runs' evidence artifacts hold: see [the flaky tests of a passing run](ci-on-the-default-branch.md#flaky-runs).

**Flaky tests of passing checks.** With autopilot on, a round of a pull request also records each test that failed and then passed when its passing check ran it again (see [Flaky tests of passing checks](checks.md#flaky-tests-of-passing-checks)). The record goes on the test's `nexkit:flaky` issue, titled with the base branch, and links the pull request and the round's attempt. A flaky test fails no check and starts no fix round, and a test in a file the pull request changes is left out.

### When a finished run is noticed

Autopilot notices a finished run within minutes, through a `workflow_run` trigger. It names each workflow of `merge.after_workflows` and `autopilot.watch_workflows` by its `name:`, or by its path when it has none. `nexkit init --after-workflow FILE` and `--watch-workflow FILE` write the trigger with those names. Without those flags, `nexkit init` writes it as a comment. `nexkit doctor` says when one is missing:

```yaml
on:
  workflow_run:
    workflows: [CI]
    types: [completed]
    branches: [main]
```

The `nexkit` job's `if` must let `"workflow_run"` through, as `nexkit init` writes it. Every finished run requests a sweep, so an issue the workflow opened with the Actions token, which sends no `issues` event, is planned within minutes. The group `nexkit-autopilot` merges them. GitHub sends it for NexKit's own runs too. Without it, the end of the next NexKit run notices a finished run, or else the hourly schedule.

### Parts of a split

Each part is a sub-issue that takes the issue's milestone and labels, so it runs in the same wave. Parts that autopilot creates are trusted, since they start with a NexKit marker and are sub-issues of a trusted issue. A part whose own plan is too large is split again. [Limits on parts](work-without-a-command.md#limits-on-parts) sets the limits: a part inherits the time-outs of the issues above it, a part titled like its parent gets no part, and parts go at most `autopilot.max_depth` levels deep, three by default.

A part may name open issues outside the split that it needs (`prerequisites`) and waits for them ([which count](autopilot-waits.md#a-part-waits-for-an-outside-issue-it-names)).

A writer's change to an issue that autopilot split plans it once more, and the parent's next step carries out the new plan's revision of its parts. [Answers and splits](work-without-a-command.md#answers-and-splits) says how.

No open part merges while an open split issue above it is moving: planned again, revised, or changed by a writer after its plan. A closed issue holds nothing, and the walk up ends there. A running round finishes, and only its merge waits (`split_waiting`). Sweeps try the merge again once nothing above is moving, and parts that the revised split did not change merge as before. See [Automatic merge](merges-and-waits.md#automatic-merge).

A part that the revision rewrites follows the change as if the writer had edited it. Before `/nexkit go`, it is planned again, also when its plan waited for a person. With an open pull request, a fix round revises its criteria and carries the change on, and the pull request does not merge before then. A part left as it is starts nothing. [A revised split on GitHub](github-host-splits.md#a-changed-part-follows-the-change) says how the host sends it.

A rewritten part that is itself split is planned again and revises its own split, so the change passes down. Only the changed branch runs. Below the first level the run comment names and links each change above the part.

A plan whose change needs a protected path puts that change in its own part when the rest can merge first. Only that part waits for a hand-made change ([the plan's change is in protected paths](needs-a-person-plans.md#the-plans-change-is-in-protected-paths)).

After a time-out, the plan says why the round did not finish. For a failure whose cause was not found, the first part finds the cause before the change. With profiles, triage chooses that part's profile.

### Issues from a workflow

A workflow can file work. `github-actions[bot]` as an author proves little, since any workflow of the repository can write as it, also on a pull request. So autopilot leaves such issues alone, unless the setting lists the workflow:

```json
"autopilot": {"trusted_workflows": ["docs-audit.yml"]}
```

The default is `[]`. `nexkit doctor` reports each listed file that is not under `.github/workflows`. A listed workflow writes a marker as the first line of the issue's text, with its file name and its run:

```yaml
- run: |
    body="<!-- nexkit:workflow docs-audit.yml $GITHUB_RUN_ID -->
    $(cat findings.md)"
    gh issue create --title "Docs audit: stale sections" --body "$body"
  env:
    GH_TOKEN: ${{ github.token }}
```

The marker counts only on the first line, so quoted text cannot forge it. The workflow file is under `.github/`, which `protected_paths` keeps from the agents and your rules keep for writers, so a run of it on the default branch is as trusted as a writer. NexKit checks that through the API. It takes an issue opened as `github-actions[bot]`, or as NexKit's [App](configuration.md#the-github-app) by a workflow that holds its token, when its marker names a run that:

- belongs to a listed workflow file, the one the marker names;
- ran on the default branch of this repository;
- was started by a schedule, a push, a writer's `workflow_dispatch`, or NexKit's own dispatch of a workflow in `merge.after_workflows`, never by a pull request;
- was running when the issue was opened.

The check proves that the run opened the issue, not what its text says. An implement session reads that text, so list only workflows whose output you would act on unread. An edit of the title or text by anyone but a writer or a workflow of the repository makes autopilot leave the issue alone too. An issue that fails any check waits for a person, and `nexkit status` says which one.

GitHub starts no workflow for an issue opened with `github.token`, so the next sweep takes it: at the hourly schedule, or sooner when a sweep is dispatched. Parts of a split of such an issue are trusted like the issue.

### Vouching for an issue

An issue that autopilot leaves alone waits for a person, and `nexkit status` lists it under *Needs a person* with the command. A person with write access who has read the issue comments on it:

```text
/nexkit trust
```

Autopilot then takes the issue at the next sweep, like one a writer opened. That covers an issue someone without write access opened, one from a workflow that `autopilot.trusted_workflows` does not list, or a part of an earlier release.

- The comment is the record, read at each sweep. It counts only from someone with write access at that sweep, never from a bot, and only on the issue itself. The same comment from anyone else changes nothing, and NexKit says why.
- The command takes no note. Words after it, on its line or below, could say the opposite, so that comment vouches for nothing, and NexKit's reply shows the text, whole and inert, and asks for the command alone.
- It covers the issue as the writer read it. An edit of its title or text by anyone but a writer or NexKit's App after the comment makes autopilot leave the issue alone again. `nexkit status` names who edited it. Commenting the command again vouches for the new text. A bot's edit counts too.
- A sweep is not the only check. Each round that NexKit started looks for such an edit right after it reads the text, so its agent never acts on it. The round ends as `agent_untrusted`, or as `merge_untrusted` for a merge, and gives its automatic round back.

  Commenting the command again starts the same work. When the stopped round was a fix round and no automatic fix round is left under `fix.max_auto_rounds`, the comment starts nothing: the pull request waits for a person, who comments `/nexkit fix`. A round a person started with a command goes on, since that person answers for the text.
- Parts that autopilot creates from a split inherit the trust, and lose it with the issue. A part not opened by NexKit's App inherits nothing, so it needs the comment itself.
- With autopilot off, the command says so and does nothing.
