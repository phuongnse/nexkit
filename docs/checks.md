# Configuring checks

This page is for someone who sets or changes a check in `.nexkit/config.json`. It is one page of the [configuration reference](configuration.md), and after it you can write a check, choose how checks run, and know what NexKit keeps and skips.

## Checks

A check is a command that decides whether a change is acceptable. The `checks` setting holds a list of them, such as:

```json
"checks": [
  {"name": "test", "run": "pytest -q", "timeout_minutes": 20},
  {"name": "lint", "run": "ruff check ."},
  {
    "name": "e2e",
    "run": "scripts/e2e.sh",
    "timeout_minutes": 40,
    "slow": true,
    "results": ["test-results", "artifacts/logs"]
  }
]
```

- `name`: a short lowercase identifier, shown in reports. Two checks cannot share a name.
- `run`: a Bash command run from the repository root with `pipefail`.
- `timeout_minutes`: default 15, at most 360. Once a check takes more than half its limit, raise the limit or speed up the suite, before rounds start to stop on it.

  A check or setup command ends when its shell exits, with the shell's exit code. A process it leaves running, such as a service that `setup` starts, keeps running. While such a process still holds the output, NexKit reads that output for at most 5 more seconds, then says so in the output. At the time-out, NexKit kills the process group and fails the command with exit code 124, keeping the output so far.

  It records that the command timed out, with its limit (`timeout_minutes`, or `limits.setup_timeout_minutes` for `setup`), as its failure: the failure signature is `timed out after N minutes`, the prompts and the round's comment say so, and the output's lines play no part. A command that exits with 124 by itself is an ordinary failure.

  A process that left the group, through `setsid`, `sudo` with a terminal or a daemon, is not killed.
- `slow`: default `false`. See [Slow checks](#slow-checks).
- `results`: files or folders, relative to the repository root, where the check writes its results, such as traces, screenshots, test reports and logs. Default `[]`, at most 20. See [Result files of failing checks](#result-files-of-failing-checks).
- `group`: with `parallel_checks`, the job the check runs in, a short lowercase identifier. Checks with the same `group` share a job. Without one, a check has a job of its own. See [Parallel checks](#parallel-checks).
- `unaffected_by`: globs of the paths the check never reads. Default `[]`, at most 50. In an automatic review, a check that passed earlier runs on no runner when every path changed since then is one it never reads. See [Checks that a change cannot affect](#checks-that-a-change-cannot-affect).
- `shards`: with `parallel_checks`, a `count` command that prints how many shards the check runs in when the round starts, and `max`, the most shards allowed. See [Parallel checks](#parallel-checks).

`nexkit init` writes each check from `--check NAME=COMMAND`, and its other fields, except `shards`, from flags that name the check: `--check-timeout NAME=MINUTES`, `--check-slow NAME`, `--check-results NAME=PATH`, repeated for each path, `--check-group NAME=GROUP` (see [Parallel checks](#parallel-checks)), and `--check-unaffected NAME=GLOB`, repeated for each pattern in order. Quote each glob, so the shell leaves `*` and `!` alone. No flag writes `shards`, so add it to `.nexkit/config.json` by hand after `nexkit init`. The example's `e2e` check comes from:

```sh
nexkit init --check "e2e=scripts/e2e.sh" --check-timeout e2e=40 --check-slow e2e   --check-results e2e=test-results --check-results e2e=artifacts/logs
```

Checks run in a separate job, on the exact commit NexKit published. That job has no secrets and a read-only token (see [Tokens and secrets](architecture.md#tokens-and-secrets)). With [`parallel_checks`](#parallel-checks), several such jobs run at once. A setup failure counts as a failed check. With no checks configured, NexKit can still run, but nothing verifies the change except the AI review.

Setup and check commands, like a sharded check's `count`, run without the files of the step that runs them (`GITHUB_OUTPUT`, `GITHUB_ENV`, `GITHUB_PATH`, `GITHUB_STATE` and `GITHUB_STEP_SUMMARY`). That keeps what a project's tests write there out of the job's summary, and away from the outputs and environment of the job's later steps. It stops accidental writes only: a command that searches the runner's temp folder can still find those files.

### Slow checks

The implement and fix prompts list the checks and ask the agent to run them before it finishes. A long suite, such as end-to-end tests, can use up the agent's time. Mark such a check `"slow": true`:

- The prompts list slow checks apart, as checks NexKit runs after the round.
- The agent does not run a slow check in full. It runs only the tests in it that cover its change or that failed, as narrowly as the repository allows.
- Say in the repository's instructions (CLAUDE.md or AGENTS.md) how to run part of a slow check, for example `scripts/e2e.sh <spec>`.
- NexKit's checks after the round run every check in full, slow or not.
- `checks_run` in the agent's result still lists what the agent ran.

With no check marked slow, the agent runs every check. The plan prompt lists every check either way.

### Parallel checks

By default, the `verify` job runs `setup` and then every check in turn. With `"parallel_checks": true`, the checks run in several jobs at once, so a round takes about as long as its slowest job plus `setup`:

```json
"parallel_checks": true,
"checks": [
  {"name": "build", "run": "npm run build", "group": "fast"},
  {"name": "lint", "run": "npm run lint", "group": "fast"},
  {"name": "test", "run": "npm test", "group": "fast"},
  {"name": "integration", "run": "scripts/integration.sh", "timeout_minutes": 40},
  {"name": "e2e", "run": "scripts/e2e.sh", "timeout_minutes": 40, "slow": true}
]
```

- Checks with the same `group` run in one job, in the order of `checks`. A check without a `group` runs in a job of its own, named after the check. The example has three jobs: `fast` (build, lint and test), `integration` and `e2e`. A group may take a check's name, and then that check joins it.
- Each job is a `verify` job, shown as `verify (<job>)`, with no secrets and a read-only token. It restores the [caches](configuration.md#caches), runs `setup` and then its own checks, all on the same published commit. Its time-out is `limits.setup_timeout_minutes` plus its own checks' `timeout_minutes`, plus 10 minutes.
- A `combine` job joins the results, so a round looks the same as with one job. It makes one `nexkit/checks` status and one `checks.json` in the order of `checks`. The failing checks' result files go under `results/<check>/`, and the fix prompt is the same. `combine` runs no repository code. Its run summary shows each job's result and time, and marks the job the run waited for (see [The run summary](logs-and-artifacts.md#the-run-summary)).
- A `setup` that fails in one job counts as a failed check, as with one job, and that job's checks do not run. A job that ended without a result, for example because its runner was lost, fails each of its checks, and the review does not run.
- Each job keeps its own share of [result files](#result-files-of-failing-checks). A passing job keeps nothing, so the artifact grows only with the number of failing jobs.
- With `parallel_checks` off, or when every check would run in the same job, a single `verify` job runs every check in turn. `group` is refused without `parallel_checks`.

Each job sets up the repository again, so parallel jobs use more runner minutes. They pay off when a few slow checks dominate the round. `nexkit init` writes the setting from `--parallel-checks`, and each `group` from `--check-group NAME=GROUP`.

A check that splits its own work can run in as many shards as a command says when the round starts, rather than being listed once per shard. For example, an end-to-end suite that its scripts split by measured durations:

```json
{"name": "e2e", "run": "scripts/e2e.sh", "timeout_minutes": 20,
 "shards": {"count": "node scripts/lib/e2e-shard.mjs --count", "max": 6}}
```

- A `shards` job runs `count` on the head the checks run on, before `setup`, so it may use only what the runner has and the repository's files. It has no secrets and a read-only token, like the `verify` jobs, and it gets their environment (`NEXKIT_BASE_SHA` and `NEXKIT_VERIFIED_SHA`). It may take 5 minutes per sharded check, and 10 minutes more for the job. If it fails as a whole, such as on a lost runner, it runs the command once more, as a `verify` job does.
- The last line `count` prints must be a whole number N from 1 to `max` (2 to 20). NexKit then runs `e2e-1` to `e2e-N`, each in a `verify` job of its own, with `NEXKIT_SHARD=k/N` in its environment, `k` from 1 to N. Each shard is a check of its own.

  It has its own status in the review and the round's comment, its own result files under `results/e2e-k/`, its own time-out (`timeout_minutes`), `unaffected_by` and `NEXKIT_CHECK_VERIFIED_SHA`. A shard gets that commit only from rounds that counted the same N, since another N splits the work otherwise. A fix round's prompt names the failed shard with its `NEXKIT_SHARD`.
- A `count` that fails, prints no number, or prints one outside 1 to `max` fails the check `e2e` with the end of its output, as a failing check does, and no shard runs. NexKit never guesses a number, so no test is left out silently.
- `shards` needs `parallel_checks`, and a sharded check has no `group`. A sharded check's name may be at most 36 characters. No other check may take the name of one of its shards, `e2e-1` to `e2e-<max>`. Shards listed by hand, one check each, need no `shards`.

NexKit compares the failing checks of a fix round with those of the checks before it, to find the ones that failed the same way. The next automatic fix round diagnoses those (see [Diagnosis rounds](failure-handling.md#diagnosis-rounds)).

The comparison reads at most the first 300 failing results of the checks before the round, which 15 checks of 20 shards each reach. A check whose failing result comes after those is not compared, so it never makes the next automatic fix round a diagnosis round. NexKit keeps at most 150 checks that repeated, and a diagnosis round looks into the first ten of them. The [engine's state document](engine.md#the-state-document) keeps these bounds, and [Rounds and their count](engine-rounds.md#rounds-and-their-count) says how a diagnosis round uses them.

### Result files of failing checks

How much of a failing check's output each agent reads is set out in [Agents](agents-and-profiles.md#agents). A failing end-to-end suite often leaves its real evidence in files instead. Name those files in `results`, and the next fix round's agent reads them before it runs anything. It does not run the slow suite again just to see the failure.

- When a check fails, the `verify` job copies the paths in its `results` that exist into the round's `nexkit-checks` artifact, under `results/<check>/<path>`. Paths that do not exist are skipped. A passing check keeps nothing, apart from the [flaky tests](#flaky-tests-of-passing-checks) it reads from its JUnit files, and neither does a check without `results`.
- Text files are redacted as the agent's output is (see [What is redacted](logs-and-artifacts.md#what-is-redacted)). Binary files, such as zip files and images, are kept as they are, because the `verify` job holds no secrets that could end up in them. Links are not followed, and a path that leads out of the repository is skipped.
- A round whose checks run in one job keeps at most 50 MB of result files, in the order of `checks`, then of each check's `results`, then of the file paths. With [parallel checks](#parallel-checks), each job keeps up to the larger of its even share of 50 MB and 25 MB, in the same order: 25 MB per job with two jobs or more. Files past the limit are left out.

  The `verify` job's run summary lists them, with the paths that were not found. Playwright traces of one failed test are often 15 to 20 MB, so keep `results` to the folders that explain a failure.
- The next fix round's `agent` job downloads that artifact to a folder outside the working tree. The fix prompt names the folder, and for each failing check, its folder and each file or folder it kept. When the artifact cannot be downloaded, for example because it expired after 14 days, the round runs without the files and its log says why.
- When a kept file is a JUnit XML report (a `.xml` file whose root is `testsuites` or `testsuite`), the check also records the test cases that failed or erred in it. Autopilot compares them with the default branch's failing tests (see [Failing checks the default branch has](base-branch.md#failing-checks-the-default-branch-has)).

Anyone who can read the run can download the artifact, like NexKit's other logs and artifacts (see [What is redacted](logs-and-artifacts.md#what-is-redacted)).

### Flaky tests of passing checks

A check may run a failed test again itself, as Playwright's `retries` and Maven Surefire's reruns do, and pass when the second try passes. NexKit would see only a passing check, so the `verify` job reads such tests from the check's JUnit files.

- A passing check's `.xml` files under its `results` are read for the test cases that failed and then passed when run again, the ones with a `<flakyFailure>` or `<flakyError>`. The job redacts them as it does the files of a failing check and keeps none. Each job reads no more `.xml` bytes than it keeps of result files, and a check records at most `FLAKY_TESTS_LIMIT` tests.
- A flaky test fails no check and starts no fix round. A test case that failed on every try still fails the check and is no flaky test. With [autopilot](autopilot.md#watch-ci-on-the-default-branch) on, the round records each flaky test on a `nexkit:flaky` issue, once for each test, run and attempt.
- A flaky test in a file that the pull request changed since its merge base is not recorded, because the base branch may not have the test. A test is in a changed file when the report's path and a changed path end with each other at a `/`, so a reporter's paths relative to a subfolder still match. A reporter that writes only a file's base name matches every changed file of that name, so some flaky tests are skipped.
- When the merge base is unknown, only a test whose report names no file is recorded.
- Playwright writes `<flakyFailure>` to its JUnit report only with `includeRetries` set, so without it no flaky test is recorded. Surefire writes it with `rerunFailingTestsCount`.

### Evidence from CI runs

```json
"evidence": {"artifacts": ["test-results-e2e-*", "performance-report"]}
```

An issue about a failing or flaky CI run, such as a `bug` issue that autopilot opened, is often answerable only from what that run left: a trace, a screenshot, the end of a log. The agent holds no GitHub token, so NexKit downloads that evidence before the agent runs.

- **Which runs.** The runs of this repository that the issue names. These are the runs that NexKit's own bug and flaky-run issues record in their markers, and the links to Actions runs, attempts and jobs in the issue's description and in comments by the repository's owner, members and collaborators. Links in comments by bots never count, so the run logs that NexKit's own comments link take no place.

  Runs of NexKit's own workflow, runs from a fork, runs of other repositories and other links are skipped wherever they are linked, and the log says which and why. At most the five named last of the runs that count. A run that GitHub cannot read still takes a place, and the log says what is missing.
- **What.** For each run and each attempt that failed: the last 2 MB of each failed job's log, and its error and warning annotations. A log that NexKit cut starts with a line that says so. Then the run's artifacts that `artifacts` lists, as the repository's CI workflows upload them. NexKit's own artifacts are not among them. Without `artifacts`, only logs and annotations.

  For each run, NexKit also says whether a newer run of the same workflow passed on the default branch since, and which one. It looks among the workflow's 20 latest runs there, without runs of pull requests and forks.
- **Which artifacts.** A name matches the artifact of that exact name. A name ending in `*` matches every artifact of the run whose name starts with the part before it. So `test-results-e2e-*` takes each shard's `test-results-e2e-1`, `test-results-e2e-2` and so on, however many shards the check has.

  `*` may only end a name. An artifact that several names match is downloaded once. The five runs and the 250 MB below bound a round's download, not the number of names. Artifacts are taken in the order the list names them, and those of one name in the order of their names, until the 250 MB are used.
- **Where.** The plan, implement and fix rounds' `agent` job downloads them, with `actions: read` and `checks: read`, to a folder outside the working tree, one folder per run. Text files are redacted like the result files of failing checks, and binary files are kept as they are. A round keeps at most 250 MB, more than a check job keeps of [result files](#result-files-of-failing-checks), since the folder is not uploaded again. What would go past it is left out. The plan agent, which may only read, may read that folder too.

  The hourly scheduled run also reads the `.xml` files of those artifacts, in memory, to find flaky tests in passing runs. It keeps nothing. [CI runs that NexKit records](ci-on-the-default-branch.md#flaky-runs) says which runs and how much.
- **The prompt** names the folder, and for each run, each file and artifact it holds and the newer run that passed since. It asks the agent to read them before anything else, so a plan starts from the cause the logs show rather than a guess. When a download fails, the round still runs. The prompt, the log of *Collect issue context* and the run summary say what is missing and why.
- **An outside failure that has passed.** When the evidence names an outside cause and a newer run passed, a plan or implement round may find that no change is needed (`no_change`). [When no change is needed](when-no-change-is-needed.md) shows that finding, and [Autopilot](autopilot.md#autopilot) says how the issue then closes.

`nexkit init --evidence-artifact NAME`, repeated for each name or pattern, sets `artifacts`.

### Skipping work that a change cannot affect

Setup and checks get `NEXKIT_BASE_SHA`: the merge base of the checked commit and the base branch. The checkout has that commit, in public and private repositories alike. In a fix round that merges the base branch, it is the merged base commit. It is unset, and the job log says why, when NexKit cannot work out the base. Outside NexKit it is always unset.

List the paths the pull request changed with this command:

```sh
{ git diff --name-only "$NEXKIT_BASE_SHA"; git ls-files --others --exclude-standard; }
```

The first part lists changed tracked files, committed or not. The second lists new files that are not committed yet, such as files the agent created while it works. Without it, a check would skip work it should run. Changes that the base branch made after the merge base are not listed.

Setup and checks also get `NEXKIT_VERIFIED_SHA`: the commit of the latest earlier round whose checks all passed. It is unset, and the job log says why, when no earlier round passed (always in the implement round) or the checkout lacks that commit. Against `NEXKIT_BASE_SHA`, a suite that the pull request touched once runs in every later round. Against `NEXKIT_VERIFIED_SHA`, it runs only when its paths changed since the last green round. List those paths the same way, with `NEXKIT_VERIFIED_SHA` in place of `NEXKIT_BASE_SHA`.

- NexKit reads the commit only from its own round comments, never from agent output or anyone else's comments.
- After a fix round that merged the base branch, the diff also lists the base branch's changes, so a check stays on the safe side.

Each check also gets `NEXKIT_CHECK_VERIFIED_SHA`, in its own environment only. Setup does not get it. It is the head of the latest earlier round of the pull request on which that check passed with the same `run` command and the same `setup` commands. It is unset, and the check's part of the job log says why, when no earlier round passed that check with this `run` and `setup`, or the checkout lacks the commit.

It counts rounds whose other checks failed. It also counts rounds that NexKit stopped in their checks or review because the base branch or the pull request's branch moved (`superseded`, see *Stopping a round in its checks or review* under [Work NexKit starts by itself](events-that-start-work.md#stopping-a-round-in-its-checks-or-review)). So after a stop or a failed round, a check whose paths did not change since it passed can skip its work while the others run again.

- A round's comment records which checks passed on its head. A stopped round records the checks whose jobs had finished when NexKit stopped it. That happens only with [`parallel_checks`](#parallel-checks), since the one job without it records its results when it ends. A check that failed, or never finished, gets no commit from that round.
- A check whose `run` changed gets no commit from rounds that ran another command. No check gets one from rounds that ran other `setup` commands, or that recorded none.
- The record has limits. A round's comment records at most the first 50 checks that passed, in the order of `checks`, and each shard counts as one check. NexKit reads at most 50 checks from all rounds together. When rounds recorded more, the checks first recorded in the earliest rounds drop out. For each check, NexKit keeps the commits of only its latest 3 commands, each `run` with its shard. Rounds that ran an older command give it nothing. A check past these limits gets no commit, so it runs in full, though it passed.
- The check decides what to skip. The round passes or fails as its checks exit, as it would without the variable. NexKit itself skips a check only by its [`unaffected_by`](#checks-that-a-change-cannot-affect).

Prefer `NEXKIT_CHECK_VERIFIED_SHA`, and fall back to `NEXKIT_BASE_SHA`. Never fall back to `NEXKIT_VERIFIED_SHA`. When the check's own variable is unset, because its `run` or `setup` changed or the check is new, the last round whose checks all passed never ran it this way. A check that compared with it would skip work that never passed.

- Skip work only when the variable it compares with, `NEXKIT_CHECK_VERIFIED_SHA` or `NEXKIT_BASE_SHA`, is set and none of the paths that work covers changed. Otherwise run it in full.
- Run every check in full on the base branch, for example in your own CI after a merge.

A round passes when each check exits 0, including checks that skipped work. Skip only what the listed paths cannot affect, since a wrong skip carries into every later round.

```sh
# Run the dev tooling smoke tests only when the change can affect them.
since="${NEXKIT_CHECK_VERIFIED_SHA:-${NEXKIT_BASE_SHA:-}}"
changed() {
  [ -n "$since" ] || return 0  # unknown base: run everything
  files=$(git diff --name-only "$since" &&
          git ls-files --others --exclude-standard) || return 0
  grep -qE "$1" <<< "$files"
}
if changed '^(docker/|compose\.yaml$|scripts/dev)'; then
  ./scripts/smoke-dev.sh
else
  echo "Dev tooling unchanged since $since: smoke tests skipped."
fi
```

### Checks that a change cannot affect

A check that skips its own work still holds a runner while NexKit checks out the repository and runs setup. A check that names the paths it never reads in `unaffected_by` gets no runner at all when every changed path is one of them:

```json
{
  "name": "integration",
  "run": "scripts/integration.sh",
  "unaffected_by": ["docs/**", "**/*.md", ".github/**", "web/**", "!web/package.json"]
}
```

`nexkit init` writes it from `--check-unaffected`, once for each pattern:

```sh
nexkit init --check "integration=scripts/integration.sh" --check-unaffected "integration=docs/**" --check-unaffected "integration=web/**" --check-unaffected "integration=!web/package.json"
```

- Paths are relative to the repository root. `*` matches any characters but `/`, and `?` one of them. `[abc]` and `[!abc]` match one character of a set. `**`, only as a whole path segment, matches any number of folders: `docs/**` is everything under `docs/`, and `**/*.md` is every Markdown file.
- A pattern that starts with `!` takes paths back out of the list. The last pattern that matches a path decides, as in the `paths` filters of GitHub Actions. A path that no pattern matches is one the check reads. The example lists everything under `web/` except `web/package.json`.
- NexKit refuses, and `nexkit doctor` says why:
  - a pattern that is empty
  - a pattern that is only `!`
  - a pattern that starts with `/`
  - a pattern that ends with `/`
  - `**` inside a segment
  - an empty, `.` or `..` segment
  - a `[` without its `]`
  - a `]` without its `[`
  - an empty `[]`
  - a range that runs backwards, such as `[z-a]`
  - a pattern longer than 200 characters
  - a list whose first pattern starts with `!`
  - a list that names a pattern twice
  - a list of more than 50 patterns

Only an **automatic `/nexkit review`** skips a check. That is the review after NexKit [brought the branch up to date](merges-and-waits.md#conflicts-with-the-base-branch), after a new commit while a merge waits, or its one more try. There, `route` knows the commit the checks would run on before any check job starts. A `/nexkit review` that a person comments runs every check. Implement and fix rounds get their commit after the check jobs are fixed, and run every check.

`route` compares the round's commit with the check's own record, for each check without `shards`. The record is the head of the latest round of the pull request on which the check passed with the same `run` and `setup` commands. When every path that changed between them, both names of a renamed file, is in the list, the check is skipped:

- Its job is left out of the check matrix. With [`parallel_checks`](#parallel-checks), a job of several checks is left out only when all of them are skipped. In a job that runs, a skipped check does not run either. When every check is skipped, no `verify` job runs, and the review still does.
- It counts as passed, and the round records it as passed on its head with its `run`, so the next round compares with the new head.
- The round's comment, the run summary and a notice annotation of the `route` job say "`integration` skipped: no path it reads changed since `41533e7`". The AI review's comment shows it as ⏭️.

At any doubt the check runs in full. That is so when no round passed it with this `run` and `setup`, such as a check added since. It is also so when the pass was not recorded because of the limits under [`NEXKIT_CHECK_VERIFIED_SHA`](#skipping-work-that-a-change-cannot-affect), when GitHub cannot compare the commits, when the round's commit does not descend from the recorded one (as after a force-push), or when GitHub lists 300 changed files, the most it lists. Here too NexKit never uses `NEXKIT_VERIFIED_SHA`, for the reason given [above](#skipping-work-that-a-change-cannot-affect).

`route` leaves a sharded check out, because it does not know how many shards the check has. The `shards` job decides for each shard instead, and only in an automatic review.

It skips a shard whose own record shows it unaffected: the head on which that shard passed with the same `run` and `k/N`. The job lists the changed paths with `git diff` in its own checkout, both names of a renamed file, so GitHub's comparison and its 300-file limit play no part. It runs the check's `count` command first, in that checkout, so repository code runs before it decides.

When the checkout lacks the recorded commit, the round's commit does not descend from it, or git fails, the shard runs in full. A skipped shard counts as passed, as any skipped check does, through `NEXKIT_SHARDS`.

`route` runs no repository code. It decides from the paths GitHub lists for the checks it skips. The `shards` job holds the same tokens as the check jobs (see [Tokens and secrets](architecture.md#tokens-and-secrets)), and its decision follows the repository's `count` command.

The list of paths comes from `.nexkit/config.json` on the default branch, like every setting, so a pull request cannot widen it for its own checks. A wrong list skips a check that should have run, in every later round. Keep `.nexkit/**` out of a list unless the check depends on nothing there: a change of `setup` gives the check a new record, but other settings do not.
