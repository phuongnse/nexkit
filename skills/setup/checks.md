# Choose per-check settings

This page is for step 2 of [setup](SKILL.md), when a check needs more than a name and a command.
Each section says when to offer its setting and which `nexkit init` flag writes it. The linked page
says what NexKit does with it.

## Time-outs

Offer `timeout_minutes` when a check needs more than its default of 15 minutes, at most 360. Flag:
`--check-timeout NAME=MINUTES` ([Checks](../../docs/checks.md#checks)).

## Slow checks

Offer `"slow": true` for a check that takes many minutes, such as end-to-end tests. The agent then
runs only the tests in it that its change touches, and NexKit runs the whole check after each round.
Suggest saying in CLAUDE.md or AGENTS.md how to run part of it. Flag: `--check-slow NAME`
([Slow checks](../../docs/checks.md#slow-checks)).

## Result files

Offer `results` for a check that writes traces, screenshots, test reports or logs, such as
`["test-results", "playwright-report"]`, relative to the repository root. When the check fails,
NexKit keeps them for the next fix round, within the limits of
[Result files of failing checks](../../docs/checks.md#result-files-of-failing-checks). Flag:
`--check-results NAME=PATH`, once for each path.

## Checks that a change cannot affect

Offer `unaffected_by` for a check that never reads whole parts of the repository, such as an
integration suite that docs, workflows or another app cannot affect. Give globs of those paths,
such as `["docs/**", "**/*.md", "web/**", "!web/package.json"]`. A `!` pattern takes paths back
out, and the last pattern that matches a path decides.

Leave out paths the check may read, and
`.nexkit/**` unless the check depends on nothing there. When NexKit brings the branch up to date
and only such paths changed since the check passed, the check gets no runner. Flag:
`--check-unaffected "NAME=GLOB"`, once for each pattern, in order and quoted
([Checks that a change cannot affect](../../docs/checks.md#checks-that-a-change-cannot-affect)).

## Skipping work inside a check

A check may skip work that the change cannot affect. It skips only when `NEXKIT_BASE_SHA` is set and
none of the paths that the work covers changed. In later rounds it compares with
`NEXKIT_CHECK_VERIFIED_SHA`, the last commit on which that check passed with its command and setup
([Skipping work that a change cannot affect](../../docs/checks.md#skipping-work-that-a-change-cannot-affect)).

## Parallel checks

Offer `"parallel_checks": true` when two or more checks take many minutes each, such as integration
and end-to-end suites. Each check, or each group of checks, then runs in its own job at once, so a
round takes about as long as its slowest job. Group the quick checks (build, lint, unit tests) into
one job, since every job runs `setup` again. Flags: `--parallel-checks`, and `--check-group NAME=GROUP`
for each check in a group ([Parallel checks](../../docs/checks.md#parallel-checks)).

## Shards

Offer `shards` for a suite the repository already splits, such as `e2e-1` to `e2e-3`, when a script
can print how many shards keep each under a time budget:
`{"name": "e2e", "run": "<command>", "shards": {"count": "<command that prints N>", "max": <n>}}`.
Each shard gets `NEXKIT_SHARD=k/N`, which the script reads to pick its part. It needs
`parallel_checks`. `nexkit init` does not write `shards`, so add it to `.nexkit/config.json` after
step 4 ([Parallel checks](../../docs/checks.md#parallel-checks)).

## Caches

Offer `cache` when setup downloads toolchains or many dependencies. Each entry has a `name`, `paths`
outside the repository (`~/.npm`, `~/.gradle/caches`) and the `key_files` that decide its key, such
as lock files. NexKit only restores caches. The repository's own CI on the default branch saves them
with one step before its setup, `uses: phuongnse/nexkit/cache@<the tag of the NexKit workflow>`,
which reads the entries from the config. Offer that change to the CI workflow too. `nexkit init`
does not write `cache`, so add it after step 4 ([Caches](../../docs/configuration.md#caches)).

## Evidence from CI runs

Offer `--evidence-artifact NAME` when the repository's CI uploads artifacts that explain a failure,
such as end-to-end test results. The plan, implement and fix rounds of an issue that names a failed
run then get them. For a sharded check with one artifact per shard, such as `test-results-e2e-1` to
`test-results-e2e-5`, give the shared start with a `*`: `--evidence-artifact "test-results-e2e-*"`.
Repeat the flag for each name ([Evidence from CI runs](../../docs/checks.md#evidence-from-ci-runs)).
