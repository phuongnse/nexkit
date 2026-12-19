# CI runs that NexKit records

This page is for a person who finds a `bug` or `nexkit:flaky` issue that NexKit opened for a CI run. After reading it, you know which runs NexKit records, what the issue's report holds, and why one failure has one issue. The sweeps that do this are described in [Work NexKit starts by itself](work-without-a-command.md#autopilot).

## CI on the default branch

Each sweep looks at the completed runs on the default branch of each workflow in `merge.after_workflows` and `autopilot.watch_workflows`, whatever started them, and at every attempt of each. It looks at the latest run, the runs of the last day and the runs a `bug` issue reports, among the newest 100. Runs of pull requests do not count, nor runs from a fork, whose head branch can have the same name.

When the latest run failed in its first attempt, its failed jobs run once more, with those GitHub never created. NexKit never runs them a third time, which would hide failures. It never runs an overtaken run again, which could deploy an old commit over a newer one.

When a later attempt fails too, autopilot opens a `bug` issue in scope (without a milestone with `null`). Its marker names the workflow. It is labelled `nexkit:ci`, and `autopilot.priority` orders it by that label. By default that puts it before other issues (see [Order issues and steer them with labels](autopilot.md#order-issues-and-steer-them-with-labels)). Its report lists the failed jobs and steps of every failed attempt, and the failures their error annotations name.

It also lists the last lines of the failed step's output, redacted, and links the job's whole log after each excerpt. Each line is whole and an excerpt starts at a line. Only a line longer than the whole excerpt shows its end, after a note that its start is cut. Test names, files, step names, annotation messages and the names of the jobs GitHub never created are shown whole too: a long message goes in a block under its item.

The step an excerpt shows is the first whose command failed or ran out of time, or else the first with an error, and never a post step or cleanup. When neither exists, the report shows the end of the log before the post steps, and says so. A log without steps shows its end. NexKit reads the last 64 MB of a longer log, and says it cut it.

A report, in the issue or a comment, always fits GitHub's 65,536 characters, with its markers whole. When the whole report does not fit, the log excerpts share what is left, each at most as long as the others. When it does not fit even without them, each job lists fewer error annotations, then each attempt lists fewer failed jobs. A shortened report says what it left out, and the run's links lead to all of it. A round on the issue downloads the evidence of the runs its marker records (see [Evidence from CI runs](checks.md#evidence-from-ci-runs)).

Each report holds a marker with its commit, so a commit is reported once. A newer failing commit adds a comment to the open issue. With no open issue, a failure on a commit from before the commit that closed the workflow's last issue is a comment on that closed issue, since that merge fixed it. A failure on that commit or a later one opens a new issue.

When a later attempt of a reported run passes, autopilot says which attempt passed, in a comment on that issue. Each report also records the commands that failed in the run's latest failed attempt, and the tests its failed jobs' error annotations name. Pull requests that fail the same way wait on them.

A pull request whose round fails only checks that fail as the default branch does starts no fix round and counts none. It ends `ci_waiting` with a short comment that names the failing checks and this issue. Once the workflow passes again or the issue closes, a sweep reviews the pull request again (see [Failing checks the default branch has](base-branch.md#failing-checks-the-default-branch-has)).

## Flaky runs

A run whose latest attempt passed after a failed one is a flaky run, and so is an older run that failed when a newer run had started. Each is recorded under each of its failures, with one `bug` issue in scope per failure.

The issue is titled by the failure in plain words (see [Titles of CI issues](ci-issue-titles.md#titles-of-ci-issues)). Its marker names the workflow and a key for the failure, and for a test, a key built from the test's name and file. It is labelled `nexkit:flaky`, and ordered by its place in `autopilot.priority`. By default that order is `nexkit:ci`, then `nexkit:dependabot`, then `nexkit:flaky`.

The error annotations of a failed job name its failures. A failure that an annotation names, such as a test, gets one issue in each workflow it fails in. A test whose open issue a JUnit report opened, as described below, is the exception. Records of that test from every workflow go on that issue, because that issue covers the test in any workflow or check. A step that fails the same way in several jobs or workflows counts as one failure, not one per job, and gets one issue, as [Titles of CI issues](ci-issue-titles.md#titles-of-ci-issues) describes.

Each record names the commit, the run, and the job, file and line, and message where the failure showed in each failed attempt, all whole. A later record of the same failure is a comment on its issue while that is open. Once it closes, a new issue opens that links it.

A test that failed and then passed when its check ran it again in a pull request's round is recorded on the same issues, titled with the base branch (see [Flaky tests of passing checks](checks.md#flaky-tests-of-passing-checks)).

A run whose failures would open more than five issues, likely one cause such as a broken runner, records them on one issue for the run instead. Failures that have an issue still get their records there. Every report ends with a marker that lists the run attempts it covers, so a sweep reads no attempt that a marker covers.

Sweeps run at least hourly, so the day they look back covers a missed sweep. A sweep reads the open issues NexKit opened, and those updated within that day, at most 1,000 of each, to know which runs are recorded. A record is written after its run started, so its issue was updated since. [When a finished run is noticed](autopilot.md#when-a-finished-run-is-noticed) says which finished runs start a sweep.

A run that passed in its first attempt can hold a flaky test too: a test that failed and then passed when its check ran it again. A JUnit report marks it with `<flakyFailure>` or `<flakyError>`. The hourly scheduled run reads the `.xml` files in the artifacts that [`evidence.artifacts`](checks.md#evidence-from-ci-runs) names, for each workflow in `merge.after_workflows` and `autopilot.watch_workflows`. It records each such test on an issue of its test, with the workflow as its source. Without `evidence.artifacts`, nothing is downloaded.

Only runs that passed on the default branch are read. They must have finished since the previous scheduled run was created, less a margin of 10 minutes, and at most a day back. A run that this run missed is not read again, for example when the hourly run failed or the repository has no `schedule` trigger. A sweep downloads no artifact.

An artifact is downloaded whole, and one past the 250 MB that a run may use is skipped. Each `.xml` file is at most 5 MB, and a run's files at most 50 MB. A file with a `<!DOCTYPE` is skipped, and the text is redacted before it is read. A run whose artifacts hold no flaky test writes nothing and reads no issue. A run read again inside the margin writes no second record.

A run whose failures all came with no failed job is not recorded when it passed on a rerun, or a newer run overtook it. That happens when GitHub never created some of its jobs, or the run failed before any job did. The sweep's log says so, since no code of the repository explains such a failure.

When another run of the workflow did the same within the day, each such run is recorded as a flaky run. A run that GitHub refuses to run again is recorded at once. An attempt with no failed job is named by its workflow, and its record says to look for an outage of GitHub Actions first.

