# Testing

This page is for whoever works on NexKit, a person or an agent. After it, you know which check a
change adds to, which tests it must add, and when a check may take an exception. The commands are
in [AGENTS.md](../AGENTS.md#verify), and how a repository that uses NexKit runs its own checks is in
[the checks page](checks.md).

## Which check covers what

Each check owns one kind of mistake. The workflows under `.github/workflows/` run them on pull
requests and on `main`, and NexKit's rounds on this repository run the commands that `checks` in
`.nexkit/config.json` lists.

| Check | Where | What it covers |
| --- | --- | --- |
| Unit tests | `tests/test_*.py`, run by `python3 -m unittest discover -s tests -t .` | Each module's behaviour, most of it against `FakeGitHub`, with the standard library only. `tests/test_host.py` fails any `step` that NexKit's code asks for on a state that is not the item's stored one, the state the row's previous event gave, or the created state in memory while nothing is stored. `tests/test_cli.py` also reads the workflows and checks which job holds which token and secret. `tests/test_answers.py` reads every module outside `nexkit/engine/` except `nexkit/github.py`, which defines the writes, and fails on a write that no engine answer comes before, unless `NAMED` in `tests/answers.py` lists its function with a reason. `tests/test_dispatches.py` reads every module of `nexkit/` except `nexkit/github.py` and `nexkit/dispatches.py` and fails on a `.dispatch(` call whose function `OUTSIDE` in `nexkit/dispatches.py` does not name with a reason, and on a kind of `KINDS` that no call site names. `tests/test_host_decisions.py` reads every module of `nexkit/` outside `nexkit/engine/` and `nexkit/protocol/`. It fails on a function that reads a decision field of a stored state, calls the engine with policies it builds or changes, or keeps a round count itself, unless `ALLOWED` in `tests/host_decisions.py` names the function with a reason and its exact number of places. So the list only shrinks ([D20](decisions/d20-the-engine-makes-every-decision-about-a-work-item-and-a-host-only-reports-and-carries-out.md)). `tests/test_reasons_refused.py` finds every refusal of the engine in `nexkit/` with `tests/reasons.py`, fails on one with no cause, and follows the step that each cause's reply names on `FakeGitHub`. `tests/test_reasons_autopilot.py` finds each wait of `nexkit/autopilot.py` and the waits that `nexkit/host.py` builds for autopilot (`HOST_WAITS`). It follows the step that each wait names on `FakeGitHub`, and fails when that step meets the same wait again, when a wait has no case, or when a case has no wait. `tests/test_reasons_outcomes.py` sets up each outcome of `report.NEEDS_PERSON` through `report` on `FakeGitHub`, follows the steps of its mention, and fails when an outcome has no case. `tests/test_reasons_merge_rules.py` finds each (step, reason) pair that `nexkit/refusal.py` returns, sets up the rule on `FakeGitHub`, follows the step of the refused merge's mention, and fails when the pull request does not merge or `nexkit status` still lists the reason, and when a pair has no case or a case has no pair. `tests/test_reasons_engine_merge.py` sets up each merge path of `nexkit/report.py` that the engine refuses, on `FakeGitHub`, through `host.refused_parts`. It checks that the refusal names a step that works while the pull request is open. It follows each step that the refusal names: a merge, or a push followed by `/nexkit review`. It fails when a `person(` call or a `host.refused_parts` call has no case. `tests/test_reasons_merge_waits.py` finds each place of `nexkit/report.py` that stores a refused merge's step with `tests/reasons.py`, maps it to the cases that reach it, sets up the cause of each wait that no other reason test covers on `FakeGitHub`, follows the step of its mention, and fails when a command it names starts nothing, when `nexkit status` still lists the reason after a merge, and when a stored place has no case or a case has no place. `tests/test_reasons_command.py` sets up each state in which a writer's command starts nothing on `FakeGitHub`, with and without an open pull request, plays the command through `route`, follows the steps of the reply, and fails when a step meets the same reply again, and when a `person(` call of `host.command_refusal` or `host.refused_reason` has no case or a case has no call. `tests/test_reasons_scope.py` fails when a `person(` call, a `*_DO` step or a construction of `Refused` in `nexkit/` is covered by none of the reason test modules' `covers`, and when such a module defines none; it has no skip list, so a new reason anywhere fails until a module covers it. `tests/test_engine.py` reads every module outside `nexkit/engine/`, and `cli/nexkit`, and fails on an import of the engine. It also fails on any change to a budget of `BUDGETS` outside `end_round`, and plays every budget with every way that a round can end without running, failing when a budget, a field of an agent result or a kind of event is left out of its lists. `tests/test_shown.py` reads every module of `nexkit/` and fails on a call of a cutting helper, or a slice joined to a cut marker, that its allowed list does not name with a reason and a count. `tests/test_host.py` stops `report` at each GitHub call of a merging round and of a fix round, with a rate limit and with a server error, runs it again in the same run, and fails on a position whose outcome, state, comments, reviews or dispatches differ from an unstopped round, or that leaves a comment with the step to report a NexKit bug, unless `KNOWN` lists it, and on a listed position that passes or that the round no longer makes. `tests/test_host.py` also stops `report` at each GitHub call after a stage stop of a plan, implement and fix round, with a rate limit and with a server error. It plays the resume runs before and after the wait, and fails on a position that starts the command other than once after the wait, mentions someone or differs from an unstopped round, unless its `KNOWN` lists it, and on a listed position that passes or that the round no longer makes. `tests/test_publish.py` stops `publish` at each GitHub call of a plan, an implement and a fix round, with a rate limit and with a server error, and fails on a position that neither publishes nor ends as a transient stop, unless `KNOWN` lists it, and on a listed position that passes or that the round no longer makes. `tests/test_state_readers.py` finds every function of `nexkit/` that reads an item's stored state, with `ast`. It fails that read with a rate limit and with a server error, and fails on a reader that ends `Unfit` or leaves the step to report a NexKit bug, on a reader with no case, and on a case with no reader |
| Scenarios | `tests/test_scenarios.py` | Autopilot over many rounds and sweeps: every issue in scope is carried on or waits for a person, and budgets count as they should. Time that passes in a scenario also moves the clock that NexKit reads, so a time taken after a wait is later than any taken before it |
| Conformance | `tests/conformance/` | Each rule of the engine, as a case of events and the actions and state they must give; every policy value, event kind and action kind of the protocol's schemas has a case that plays it; the `sweep` call has its cases in `tests/conformance/sweeps/`; `scripts/conformance.py` writes the cases as one file and plays it against an engine |
| Prompt goldens | `tests/prompts/` | The prompt each stage writes on the GitHub host. A change to a prompt edits its golden by hand and says why. `NEXKIT_WRITE_PROMPTS=1` writes only a golden that does not exist yet |
| Application prompt goldens | `tests/app-prompts/`, read by `tests/test_apphost.py` | The plan, implement, fix and review prompts that the application host of `tests/apphost.py` gets from `nexkit-engine serve`, in its own words and workspace texts. Edited by hand like the goldens above, and `NEXKIT_WRITE_APP_PROMPTS=1` writes only a golden that does not exist yet |
| Agent schemas | `tests/golden/agent-schemas.json`, read by `tests/test_protocol.py` | The result schema each stage gives its agent |
| Random walks | `tests/walk.py`, a fixed sample in `tests/test_walk.py` | The engine against its invariants. Unit tests play a fixed sample of walks of seed 349 in a few seconds, some with an application's policies, and fail on a broken invariant that `KNOWN` does not list. The script plays longer walks, as many as its `--walks` option asks: the `walks` job of `ci.yml` and NexKit's `walks` check run it |
| Random walks of the GitHub host | `tests/host_walk.py`, a fixed sample in `tests/test_host_walk.py` | The GitHub host against the scenarios' rules. A walk plays random orders of writers' commands, pushes, base moves, merges, closed issues, holds, blocker marks, sweeps and scheduled runs through `Pipeline` on `FakeGitHub`, from a seed. Every walk's clock starts at one fixed time and moves on only as time passes in the walk, so a seed plays the same events in every run. Time moves on an hour, and the scheduled run may be lost. A dispatch of a resume, a step or a sweep may be lost too, which the job that sent it sends again, and a command run may never start. A run that the pipeline dispatched may also be replaced before it starts or cancelled after its round comment by a newer run in its issue's queue, may end without its report, or may lose its report to GitHub's rate limit. A rate limit may also leave the App too few API calls until a reset. Each run's agent, checks and review give a scripted result, which may be a usage-limit pause with or without a reset. After each step it checks that every issue in scope is carried on by a run or waits for a person, listed and mentioned, and that fix budgets count right. NexKit sees a push, a blocker mark or a lapse of time only at its next sweep, so the mention check waits until a sweep runs after one of them, and after a followed push. A sweep leaves a paused run alone, but after a scheduled run nothing may be stuck, even while runs are paused. It also flags a loop of dispatches and an exception of the host. It follows the steps that a person is asked for: the step that a mention names for an issue that waits for a person, and the step that a reply names to a command that started nothing. It does this sometimes, at a fixed rate. After an event a person also sometimes acts, from a generator of its own: a writer approves an open NexKit pull request, or ticks the plan's criterion that the review could not verify, and a go or fix review sometimes leaves that criterion unverifiable. GitHub's rate limit or a server error may stop the run that carries each action: the approval's `step` run, the tick's edit, or the confirmation's `step` run. A story names them as `approve:N[:error]` and `confirm:N[:edit|step][:error]`. The `step` rule fails when a command that the step names starts nothing, or when the issue still waits for the same reason with its stored state unchanged. A broken rule prints its seed, walk and steps, and `--walk W --seed S --show` plays that walk again. Unit tests play a fixed sample of walks of seed 1657, and fail on a broken rule that `KNOWN` does not list, on an event or result that no walk played, and on a sample that does not see an autopilot whose sweep skips an issue with no plan yet. A story of a usage-limit pause whose resume is lost must end stuck when the scheduled run starts nothing and no job sends the lost resume again, and must break no rule when the job does or the scheduled run resumes it. A story of a refused `/nexkit go` must break the `step` rule when its reply names a command that the engine refuses, and must break no rule with the real reply. A refused `/nexkit plan` whose reply names `/nexkit fix` must follow that reply and break no rule. A story in which GitHub's rate limit stops an approval's `step` run must leave the pull request unmerged, and the same story with no stop must merge it. The script plays 200 walks of seed 1657 by default, the walks that `KNOWN` covers: the `walks` job of `ci.yml` and NexKit's `walks` check run it after `tests/walk.py`. |
| Engine mutation check | `tests/mutants.py`, run by hand | Each mutant breaks one rule of the engine in a copy of the tree, and the conformance suite or the walker must see it. `tests/test_mutants.py` checks that each mutant still applies, since the check runs by hand |
| Protocol compatibility | `tests/golden/protocol/`, written by `scripts/protocol_freeze.py`, and `tests/golden/state/`, both read by `tests/test_protocol.py` | The schemas of the last released minor version, which the tree may change only as [versions](engine.md#versions) allows, and a state document of each state at each schema version, which the engine must read and answer at the current one. Whenever `tests/golden/protocol/` holds a copy of the schemas, the test compares the tree with it, and it proves its rules on copies it makes |
| Application host | `tests/apphost.py`, played by `tests/test_apphost.py` | A host other than GitHub that carries requests from plan to end, or to a wait for a person, over HTTP to `nexkit-engine serve` alone. After every step each action it carried out was pending, and each request that is not final has work, a wait, a hold or attention. It imports only the standard library, which a test checks with `ast`. A test fails on an action kind of the protocol that no scenario carried out |
| Lint | `scripts/lint.sh` | ruff on the Python code, and actionlint on the workflows |
| Caches | the jobs `cache-save` and `cache-restore` of `live.yml` | The composite action `.github/actions/restore-caches`, which the agent and verify jobs run. `cache-save` saves a cache as [caches](configuration.md#caches) says, and `cache-restore` checks that the action finds it and skips a missing one |
| Plugin | `claude plugin validate --strict .`, the `plugin` job of `live.yml` | The plugin's manifest and skills |
| Docs | `tests/test_docs.py` | Each check that rule 9 of [how the docs stay correct](writing-docs.md#how-the-docs-stay-correct) lists, one test each. A test compares that list with the file |
| The engine's image | `release.yml` | The image builds from the pinned base and gives every answer of the [conformance suite](engine.md#conformance) over HTTP. `update-image.yml` proposes a new base, and its pull request needs this check |
| Code scanning | `codeql.yml` | CodeQL on the Python code and the workflows |
| Smoke test | `scripts/smoke.py` | Real Claude Code at its pin, as [the smoke test](#the-smoke-test) says |
| Sandbox | `verify github` and `verify app` on the `verify` branch of `phuongnse/nexkit-sandbox`, run by the owner's session on a prerelease's tag | What only GitHub or a real host shows: issues carried through the GitHub pipeline by autopilot, and requests through an application host, each as named scenarios. [Releases](delivery.md#releases) says which item needs which |

## Rules for tests

These rules say what a change adds to the checks above, so that each check keeps owning its kind of
mistake. A plan and a review check a change against each of them.

- **A test for each behaviour.** Every behaviour that a change adds or changes has a test that fails
  without it, in the check that [the table](#which-check-covers-what) names for that kind of
  mistake.
- **The test of its kind.** A new automatic rule comes with a scenario in `tests/test_scenarios.py`,
  played over many rounds. A new or changed rule of the engine comes with a case in
  `tests/conformance/`, invariants in `tests/walk.py` and mutants in `tests/mutants.py`.
  `INVARIANTS` in that file says what each one guards, and names them: `schema`, `transition`,
  `outbox`, `carried`, `counts`, `budget`, `give-back`, `due`, `automatic`, `diagnosis`,
  `usage-limit`, `retry`, `lost`, `not-run`, `no-change-asked`, `hold`, `answers`, `questions`, `after-failure`, `split`,
  `parent-end`, `revise`, `trust`, `start`, `accept-conflict`, `sweep`, `required-checks`, `accept-behind`,
  `behind-checks`, `setup-update`, `base-end`, `accept-again`, `approvals`, `refusals`, `started`, `waiting`,
  `requirements`, `carrying` and `carried-recheck`.

  A rule that only the
  GitHub host observes comes with a unit test that fails when it is broken. A new workflow job
  extends `tests/test_cli.py`. A prompt change edits its golden, as the *Prompt goldens* rows of
  [the table](#which-check-covers-what) say.

A change that needs an exception to a check follows [Exceptions to a check](#exceptions-to-a-check)
instead.

## Exceptions to a check

A change adds no exception to a check and loosens none: no new entry in a walker's `KNOWN`, and
no rule of a check or of its test removed, narrowed or skipped. A change that needs one says why in
its pull request. A person decides it: the review's checklist leaves it to a person, starts
no fix round for it, and an approval of the reviewed commit by a person with write access accepts
it, as [the review checklist](configuration.md#review-checklist) says. On this repository the
owner decides such items and approves them ([Delivery](delivery.md#issues-and-pull-requests)).

## The smoke test

The smoke test runs every agent stage and the change check against real Claude Code, at the version that
`nexkit/__init__.py` pins, on a tiny repository, with no matrix of versions. It exercises the CLI's
real flags, event stream and structured results, which the unit tests replace with a fake. It runs
each stage through [the runner](engine-hosts.md#runners) and fails when the runner's result or
output does not fit the protocol's schemas. It needs a Claude login or credential,
`CLAUDE_CODE_OAUTH_TOKEN` in CI, and costs a real session, so it runs only when a change touches
what it covers.

Run it when changing `scripts/smoke.py`, `nexkit/engine/prompts/`, `nexkit/engine/prompt.py`,
`nexkit/textutil.py`, `nexkit/protocol/stages.py`, `nexkit/agent.py`, `nexkit/schema.py`,
`nexkit/change_check.py`, `nexkit/runtimes/` or a runtime's pin in `nexkit/__init__.py`.
`live.yml` runs it on such a pull request from a branch of this repository, never from a fork,
because a fork's pull request gets no secrets, and on the pull request of `update-agents.yml` for
the runtime it updates.

The other pins, of the image's base, the runner and Python, start no smoke test, and
neither does the pull request of `update-image.yml`, which dispatches `live.yml` with no runtime:
the image's base has its own check, `release.yml`. A ruleset on `main` requires its job, `smoke-claude-code`, which GitHub counts as
passed when `live.yml` skips it, so a pull request from a branch of this repository that breaks
real Claude Code does not merge. The reasons for keeping every pin in one source and testing only the pinned
versions are in [D14](decisions/d14-every-pin-has-one-source.md).

## Where the checks run on a pull request

This section says where each check runs, so that none runs twice on a pull request and none is
missed.

NexKit's checks, `test`, `lint` and `walks` in `.nexkit/config.json`, run on each pull request once,
as `nexkit/checks`: on NexKit's own pull requests, and on any other after a writer comments
`/nexkit review`, such as a hand-made change or the pull request of `update-agents.yml` or
`update-image.yml`. `ci.yml` runs them again only on `main`, when dispatched, and on a pull request
that changes `ci.yml`. It runs the checks' own commands, which a test in `tests/test_cli.py` keeps
equal. A check that fails as `main` does then waits for `main`'s fix, as
[Failing checks the default branch has](base-branch.md#failing-checks-the-default-branch-has) says.

`live.yml` runs on every pull request what no check job can: the smoke test, the caches' jobs and
the plugin's validation. The ruleset on `main` requires `nexkit/checks` and `smoke-claude-code`.

On each prerelease, the owner's session runs the sandbox's scenarios that its release pull request
names, as [Releases](delivery.md#releases) says.
