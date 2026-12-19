# Read a run's logs and artifacts

This page is for people who use NexKit on a repository and want to see what a run did. After it,
they can find a stage's log and summary, download its artifacts and know what is redacted.

The usual path:

1. [Open a run and read its log](#open-a-run-and-read-its-log).
2. [Read the run summary](#the-run-summary).
3. [Download an artifact](#download-an-artifact).

## Open a run and read its log

The run link in a NexKit comment opens the Actions run, whose `agent` and `review` jobs show the
agent's work.

Each agent message is a line, `· text` (first 240 characters). A CLI or NexKit notice, such as a move
to a fallback agent, is a line, `! text`: "! The `claude` agent stopped at
its usage limit; running the implement stage on `claude-api`". Each tool call is a collapsible
group, printed when its result arrives:

```text
[03:12 #14] ▸ Bash scripts/e2e.sh --timeout 600       <- group title; expand for the rest
  Input:
  command: scripts/e2e.sh --timeout 600
  description: Run the end-to-end tests

  Result: error
  <first and last 20 lines of the output, at most 4,000 characters>
Warning: Bash failed: 2 tests failed
```

The title gives the time since the agent started, the turn, the tool and a detail. The group
holds the input, with long values shortened as the output is, whether the result is an error, and
the output. A failed call adds a warning with its first line. A call still running at the session's
end shows `no result`.

Tool output is printed between `::stop-commands::` markers with a random token, so text from the
repository or the agent cannot set outputs, add masks or create annotations. The model's thinking is
never printed. With `log.tool_output: "none"`, the log has one line per message and per tool call
instead (`▸ Tool detail`, 200 characters).

## The run summary

A job's summary says what it did.

When failing checks name result files, the `verify` job's summary says how many it kept, and lists
the paths not found and the files the size limit left out.

At the end of the `agent` and `review` jobs, a summary gives the stage's result (done, blocked,
paused or error), its duration, its tokens when counted, and a review's verdict:

```text
### NexKit review: done

| Result | Duration | Tokens | Verdict |
|---|---|---|---|
| done | 3m 41s | 1.24M in (1.1M cached), 15.2k out | approve |

**Agent:** review `claude` (`claude-opus-5-5`), claude-code on anthropic
```

Below it come the agent, with its runtime, provider, model and profile when profiles are used. After
a move to a [fallback agent](configuration.md#fallback-agents), a table gives each agent's run, with
its model, result (`usage limit`, or `skipped` and why), duration and tokens when counted. Then come
why the stage stopped, the files that conflicted in a fix round that merged the base branch, the
files changed (including what the merge brought), each command the agent ran, whole, and whether it
failed, and a review's findings.

A review whose approval [carries over](base-branch.md#a-pull-request-brought-up-to-date) runs no agent and writes no summary. Its job log prints one line that says it carries over.

With [`parallel_checks`](checks.md#parallel-checks), the `combine` job's summary shows the round's
checks as a whole, from the Actions API and each `checks.json`. It gives the run's time so far, the
wait before its first job, and the time from the first check job's start to the last one's end.

Then one row per check job, longest first: its result, its time and its check time, without `setup`
and the cache restore. A job that ended last without being the first row, as after a runner wait, is
marked with how late it started. A failed, cancelled or result-less job is listed too, with what
happened. A job whose checks `route` skipped all ran on no runner and has no row. If the Actions API
cannot be read, the times are `N/A` and the summary says why.

```text
### NexKit check jobs

The run so far: **29m 07s**; waited **11m 51s** before its first job started; check jobs: **15m 50s** from the first start to the last end.

| Check job | Result | Time | Checks |
|---|---|---|---|
| `e2e-4` | passed | 15m 13s | 14m 02s |
| `integration-5` (ended last: started 6m 40s late) | passed | 9m 10s | 7m 31s |
| `test-2` | 1 of 3 failed | 8m 56s | 6m 50s |
| `smoke-1` | cancelled, no result | 5m 49s | N/A |
```

The run comment names each stage's agent and model:

"**Agents:** triage `claude` (`claude-opus-5-5`) · plan `claude-api` (`claude-opus-5-5`) after `claude`
(`claude-opus-5-5`) hit its usage limit"

## Tokens

Tokens are the one usage number NexKit shows. They count the same way for every runtime: input
(cached input included), its cached part, and output (reasoning included), over every model the run
used. Each runtime converts what its CLI reports. NexKit shows no cost, since runtimes do not all
report one, and on a subscription it is not what you pay.

A count shows only when known, and a total only when every run in it has one, as for a fallback
stage or a round's implement and review. `N/A` marks a missing value: in a round's Tokens cell in
its run comment, in a fallback row whose run has no count, or in another empty cell, such as a
review's verdict. The run summary has no Tokens column when its stage has no count.

## Download an artifact

The stages' artifacts are kept 14 days. Each stage that runs uploads its artifact, even when it
fails. Download one with `gh run download <id> -n <name>`. What each holds:

| Artifact | Contains |
|---|---|
| `nexkit-agent`, `nexkit-review` | `prompt.md` (the exact prompt), `context.json`, `texts/` (each prompt text [shortened or left out](agents-and-profiles.md#agents), and each failing check's whole kept output), `result.json`, `run.json` (the [runner's](engine-hosts.md#runners) result, built from the redacted `result.json`), `changes.patch` (implement and fix), and with `transcript` on: `transcript.jsonl` (the CLI's event stream, with thinking) and `transcript.md` (the conversation in order, without thinking, with tool calls shortened as in the log). A plan with profiles adds `triage/` with the triage call's `prompt.md` and transcripts; its result is in the plan's `result.json`, and the runner's in `triage/run.json`. A fallback agent's transcripts are in `agent-<name>/` (for triage, `triage/agent-<name>/`). |
| `nexkit-checks` | `checks.json`: each check's command, exit code, the last 12,000 characters of its output (`output`) and the first 20 lines before them that report a failure (`failure_lines`, when there are any). `results/<check>/`: the files that each failing check names in [`results`](checks.md#result-files-of-failing-checks), text files redacted, at most 50 MB per round; with [`parallel_checks`](checks.md#parallel-checks), at most the larger of each job's even share of 50 MB and 25 MB per job. The next fix round's `agent` job downloads this artifact. With [`parallel_checks`](checks.md#parallel-checks), each check job uploads its own part as `nexkit-checks-<group>`, named by its check group, with `checked.json`, the commit it checked, and `combine` joins them into this one. |
| `nexkit-rate-limit` | `limit.json`: `{"reset": ...}`, when the GitHub rate limit that stopped `report` resets, or `null` when GitHub's answer did not say. `report` uploads it only when it fails and did not wait for the reset, or failed again after it ([Failure handling](failure-handling.md#failure-handling)), and it is kept 2 days. A sweep reads it to pause the run until the reset. |
| `nexkit-sweep-reads` | `nexkit-sweep-reads.json`: the reads of a sweep, with each answer's ETag. The `maintain` job uploads it after each sweep, also when the sweep failed, and it is kept 1 day. The next sweep loads it after [its provenance check](security.md#repository-code-and-ci), so that an answer that did not change costs no charged call. |

Whenever the review job checks whether an approval [carries over](base-branch.md#a-pull-request-brought-up-to-date), `nexkit-review` also holds `carry.json`. It has `from` (the approved commit), `carried` (`true` or `false`) and `why` (the reason the review runs again, empty when it carries over). When the review carries over, `nexkit-review` holds only `carry.json` and a `result.json` with status `carried` and zero tokens.

When the pull request's head moved on after the review job checked out its commit, no review agent runs ([the review job's read](events-that-start-work.md#stopping-a-round-in-its-checks-or-review)). `nexkit-review` then holds `context.json` and a `result.json` with status `moved`, zero tokens and both shas, and no `run.json`.

`report` downloads only the artifacts of stages that ran, so each command reads:

| Command | Artifacts `report` reads |
|---|---|
| `plan` | `nexkit-agent` |
| `go`, `fix` (and automatic rounds) | `nexkit-agent`; `nexkit-checks` and `nexkit-review` once a commit was published |
| `review` | `nexkit-checks` when a check ran; `nexkit-review` once the checks finished or were all skipped |

A skipped stage adds no annotation. An *Artifact not found* error on `report` means a stage stopped
before its upload, such as when it was cancelled. `report` still sets the statuses and edits the
comment without that stage's results.

## What is redacted

Everything NexKit prints or stores from an agent's session passes through `nexkit/redact.py`: log
lines, both transcripts, `result.json`, `run.json`, the run summary, the output of `setup` in the
agent job, and the text files that failing checks keep in `results`. Binary files are kept as they
are. It replaces what it finds with `***`:

- the values of every agent secret (see [Secrets](configuration.md#secrets)), of
  `GITHUB_TOKEN`, which holds the App's token in the jobs that write, and of every
  environment variable whose name contains
  `TOKEN`, `SECRET`, `KEY`, `PASSWORD` or `CREDENTIAL` (values of 8 characters or more),
  also URL-encoded or base64-encoded;
- Anthropic keys (`sk-ant-…`), OpenAI keys (`sk-…`, `sk-proj-…`, `sk-svcacct-…`,
  `sk-admin-…`), GitHub tokens (`ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_`, `github_pat_`),
  JWTs (`eyJ…`), `Authorization:` and `Bearer` header values and PEM private key blocks
  (`-----BEGIN … PRIVATE KEY-----`);
- `password=` and `pwd=` values in connection strings and the password in
  `scheme://user:password@host`, in any case.

Git SHAs, UUIDs, hashes and other ordinary text stay as they are. Plans, pull request text and
review findings published from `result.json` are redacted too, but the patch is never changed.

Redaction is best-effort: a value split across lines, transformed, or not shaped like a known token
passes through. GitHub masks exact secret values in job logs, but not in artifacts.
**On a public repository, anyone signed in to GitHub can read the logs and download the artifacts.**
So keep real secrets out of the agent's environment, and consider `"transcript": false`, which stops
writing both transcripts. The real protection is the job separation: the jobs that run agents have no write token and no
credentials besides the agents' (see [Tokens and secrets](architecture.md#tokens-and-secrets)).
