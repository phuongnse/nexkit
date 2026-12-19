# Agents and profiles

This page is for a person who chooses agents or profiles, or who wants to know which agent runs a stage and what it reads. After reading it, you can pick agents and profiles and know what each stage can see and change.

## Agents

An agent runs each stage. It is a runtime, the CLI that NexKit starts, paired with a provider, which serves the model (see [Agents](configuration.md#agents)). NexKit builds the prompt, starts the CLI with it, reads the CLI's event stream for the log and transcript, and checks the structured result against the stage's schema itself before anything is published. Claude Code is the one runtime NexKit supports, for the reasons in [D7](decisions/d7-one-tested-runtime-claude-code.md). Everything specific to one CLI lives in `nexkit/runtimes/`, and no other code branches on a runtime's name.

### What each stage can see and change

The access of each stage is the same for every runtime:

| Stage | Access | Claude Code |
|---|---|---|
| triage, change check | none: an empty working directory | no tools |
| plan, review | read the checkout, never change it | `Read`, `Grep`, `Glob` |
| implement, fix | anything on the disposable runner, which holds only a read-only GitHub token | every tool, permissions bypassed, background tasks off |

The levels define what an agent can affect, not a set of tools. A runtime added later meets each level in its own way and documents how here. A run ends when the agent ends its turn, so Claude Code runs with background tasks off: a check started in the background would end the run without a result. When Claude Code accepts a result but does not repeat it at the end, NexKit uses the result it accepted.

### What an agent reads

| Input | What the agent gets |
|---|---|
| Issue body | The whole body, up to the 65,536 characters GitHub keeps in a body or a comment. |
| Collaborators' comments | Each comment whole: in the discussion, the notes on `/nexkit` commands and, in a fix round, the review comments on the current commit. The latest 30 comments of each discussion, shown oldest first. Each block holds at most 80,000 characters, which the latest comments fill first. |
| Older comments | Past the 80,000 characters, the first 1,000 characters of a comment, with a note of how many it has and where the rest is. Comments older than the latest 30 are left out, with a note of how many and where. |
| Linked texts | See [Texts an issue links to](#texts-an-issue-links-to). |
| Check output | See [Output of a failing check](#output-of-a-failing-check). |

NexKit writes each whole text it shortens, and the comments it leaves out, to `texts/` beside `context.json`, outside the working tree, before the agent starts. The prompt's section *Texts this prompt shortened* names each one, and the agent reads them rather than ask a person. The run's comment says which texts were shortened or left out, so a person who answers the agent knows why it asks. Triage has no tools to read a file with, so it keeps only the start of each shortened text, and only the number of comments it leaves out.

### Texts an issue links to

The agent holds no GitHub token, so it cannot open a link. NexKit reads the linked texts for it before the agent starts. The plan, implement, fix and review prompts show them in their section *Texts the issue links to*:

- **The issues a part was split from.** A part gets the text and the collaborators' discussion of the issue it was split from, and of each issue above it, up to the root, root first. Where they differ, the nearer issue decides, and the part's own text decides over all.

  Each step up counts when the sub-issue is a part that NexKit's App filed, or an issue that someone who can write opened, such as a part split by hand past the depth autopilot splits to (see [limits on parts](work-without-a-command.md#limits-on-parts)), or an issue a writer put under an epic. An issue someone else opened, or one whose text only claims to be a part, reads no issue above, and its prompt says so.

  An issue above counts when NexKit or someone who can write wrote its text, or a writer vouched for it. A round that NexKit started stops when someone without write access edited it after the vouch, as for the issue itself.
- **Linked comments.** Each comment of this repository that the issue's body, the issues it was split from, or a collaborator's comment on any of them links to. That is a link such as `https://github.com/<owner>/<repo>/issues/12#issuecomment-345`, or a bare anchor such as `(#issuecomment-345)`. A comment that the issue's own discussion shows is not repeated, except in the fix prompt, which shows no discussion. A comment of an issue above is shown once, as linked. A part's text links the plan that split it, so a part reads the plan of each issue above it.
- **Linked issues and pull requests.** The text of each issue or pull request of this repository that those texts link to, such as `#12` or `https://github.com/<owner>/<repo>/issues/12`. Only its text counts: a comment of its discussion counts only when it is linked itself.

Links count outside code only, as GitHub links them, on the server the workflow runs on. NexKit tries at most 20 linked comments and 10 linked issues or pull requests, in the order they were linked, each once. Only texts of collaborators count, and so do NexKit's own plans and issues, which the agents read without NexKit's markers and the records for people.

Every link NexKit did not read is listed under *Links NexKit did not read*, with why, up to 30 of them and then how many more.

NexKit gives one of these reasons:

- a link to another repository
- a review comment, which NexKit does not read
- a discussion, which NexKit does not read
- a comment, issue or pull request that no collaborator wrote
- an issue above this one whose text no collaborator wrote and no writer vouched for
- a NexKit plan whose continuation is missing or was changed
- a parent issue that does not have this issue as a part that NexKit or a writer opened
- an issue that this issue's text names as the one it was split from, when NexKit did not make that split
- a link past the limits
- a text that could not be read

A plan split over several comments is read whole or not at all, because a part alone would give the agent an incomplete plan.

When the work depends on one of them and nothing the agent has settles it, the plan asks a question with no recommended option. An implement or fix round stops blocked with one, so a person answers and autopilot does not.

The review checks the change against the rules the texts set, and flags a listed text that may hold one. The round's comment says what NexKit read for the agents (*Read for the agent*) and what it did not (*Linked but not read*), and so do the log and the run summary.

The linked texts keep at most 80,000 characters, the first linked whole first. The texts and discussions of the issues above share another 80,000 characters, the nearest first. Each text is at most 65,536 characters, and past that each text and comment keeps its start. Every text kept only in part is whole in `texts/`. Triage does not read them.

### Output of a failing check

NexKit keeps the last 12,000 characters of each check's output, and before them the first 20 lines that report a failure (they contain `fail`, `error`, `✘` or `✗`, in any case, as for a [failure signature](failure-handling.md#failure-handling), and not a line that only counts zero of them, such as `0 Error(s)`). Each kept line is cut at 300 characters, so a failure that a long teardown follows is not lost.

The fix prompt shows the last 6,000 characters of a failing check's output, and the review prompt the last 3,000, from the start of a line, so the summary that test runners print at the end is there. Before that end, each shows the failing lines kept from before the last 12,000 characters first: at most 20 in the fix prompt and 10 in the review prompt.

When a prompt does not show all that NexKit kept, NexKit writes it to `texts/` too. The check's section names the file and says whether it holds the whole output or only what NexKit kept. The kept part is less when the state comment had to shorten it to fit GitHub's limit (see [State](state.md#state)). The run's comment does not list these files, since no person wrote them.

### A result that does not fit

An agent may finish its work and still give no result that fits the stage's schema. For example, the result leaves out a field, or Claude Code turns it down as often as it allows (`error_max_structured_output_retries`). A field whose empty value means the same as leaving it out takes that empty value instead: `questions`, `blocker`, `outside_plan`, `reviewer_notes`, `protected`, `no_change`, `too_large`, `split`, `prerequisites`, `cause`, `cause_outside`, `acceptance_criteria`, `no_change_asked`, `already_done` or `open_conflicts`. A blocked implement or fix result with an empty `blocker`, and no question or open conflict to answer, does not fit either, because a blocked result must say why it stopped.

Otherwise NexKit asks the same session once for its result alone, saying what was wrong. It leaves the working tree as the agent left it, so an implement or fix round keeps its change. That request gets at most 10 minutes of the time the stage has left, and the log and `result-again/` in the agent's artifact show it. A result that fits then goes on as usual.

When the session gives no fitting result, runs out of that time, or the runtime cannot continue a session, the stage stops as after a transient error, not as work that ran out of time. It runs again after its waits (see [Transient errors](merges-and-waits.md#transient-errors)). Claude Code keeps each session under an id that NexKit gives it, on the runner's disk, or on a person's machine in Claude Code's own session store when NexKit runs there, such as in the smoke test.

### How secrets reach an agent

The repository's workflow passes the pipeline `secrets: inherit`. `route` works out which agents each job may run and names their secrets. For the `agent` job, those are the secrets of its stage's agent and its fallback agents. For a plan, they include triage and the plan of every profile, since triage chooses one in the job. For a plan or a fix round that comments alone started, they also include the secrets of the [change check](#the-change-check)'s agent. For the `review` job, they are the secrets of the review's agent and its fallback agents.

The job reads each named secret into one of 8 slots, and NexKit gives it back its name. Names that start with `GITHUB_` or `NEXKIT_` are never read. Within the job, each CLI process gets an environment without any agent secret, plus the ones its provider names. Setup and check commands get none. Keys are never put on a command line or in a file.

Filtering limits what each process inherits, but it is not a wall inside a job: an agent that runs commands may see every secret its job holds, including another agent's when that agent may run in the same job, as [D3](decisions/d3-agent-jobs-hold-no-write-token.md) and [Secrets](security.md#secrets) explain.

## Profiles

With `profiles` in the configuration (see the [configuration reference](configuration.md#profiles)), each issue runs on one profile, which sets the models and limits of its stages.

### How triage chooses a profile

Every `/nexkit plan` starts with a triage call in the `agent` job. It is one agent session with no access to the repository, run in an empty directory so the repository's agent settings do not load. Triage reads the issue, the collaborators' discussion including the notes on earlier `/nexkit` commands, the note on this command, each profile with its `when` text, and the previous plan's profile. It returns a profile name and a reason, and it decides in this order:

1. A collaborator's request in the discussion or the note wins; the latest one counts. A request in the issue itself does not, because anyone can write the issue.
2. Otherwise a re-plan keeps the previous plan's profile, so the profile does not change unless someone asks.
3. Otherwise triage picks the profile whose `when` text fits the issue.

The plan then runs with the profile's settings. Triage has its own run summary, with its own tokens.

### The change check

A fix round that carries only writers' plain comments onto an open pull request starts with a change check in the `agent` job, before setup and any repository code ([Change a plan](change-a-plan.md#change-a-plan)). So does a plan that autopilot started again only because of such comments before `/nexkit go`, before triage. It is one agent session like triage: no tools, an empty working directory, and the comments fenced as untrusted text. It returns whether the comments ask for a change and a short reason.

With profiles, the check runs on the `stages.triage` agent, model and effort. Without profiles, it runs on the top-level `agent`, `model` and `effort`, so that agent's runtime is installed and its secret is asked for even when no stage uses it. Either way it has triage's time-out, 5 minutes by default. Only a round of these kinds gets the check agent's secrets and minutes, and no job may need more than 8 secrets with them. Any failure of the check lets the fix round or the plan run.

When the check lets a fix round run, its fix agent may still find that the comments ask for no change, such as a question. It answers in `summary`, changes no files and returns `no_change_asked: true` in its result. The round then ends as when the check finds no change: it counts no round and drops the carried change. The run comment quotes the agent's summary. Any other fix round that changes no files still fails, with three exceptions:

- A round that merged the base branch publishes the merge alone, as [failing checks the base branch fixed](base-branch.md#failing-checks-the-base-branch-fixed) explains.
- An automatic round after failing checks that merged nothing and names a cause outside the code (`cause_outside`) runs the checks and the review once more on the same commit.
- A round that [finds the branch already does the change](change-a-plan.md#change-a-plan) ends without an error.

NexKit gives every runtime the result schema without `$schema`, `$id`, `$comment` and `x-since`, which Claude Code's `--json-schema` refuses.

### When triage fails

At a usage limit with no [fallback agent](configuration.md#fallback-agents) left, the plan does not run, since it would stop at the same limit. The run pauses as at any [usage limit](merges-and-waits.md#usage-limits), and triage runs again with the command.

After an error, a timeout or an unknown profile name, the plan goes on with the previous plan's profile, or with `default_profile` when there is none. The plan comment says that triage failed. A profile chosen only as that default is not kept on the next re-plan: triage chooses again.

### Changing a plan's profile

The plan comment shows the profile, the models it uses for plan, implement and review, the reason, and how to change it. To change it, say which profile in a comment and comment `/nexkit plan`, or comment `/nexkit plan <request>`, for example `/nexkit plan Use the hard profile`. There is no other way to change a profile, so the plan comment always shows the profile its rounds run on.

### Which profile a round uses

`route` reads the latest plan's profile when the run starts and passes it, with the profile's settings, to every job of the run. `/nexkit go`, fix rounds, automatic rounds and `/nexkit review` all use it. With no plan, or with a plan from before profiles were configured, they use `default_profile`. `/nexkit go` without a plan does not run triage.

When the plan names a profile that is no longer in the configuration, the round stops before any job runs and asks for a re-plan. It never falls back to another profile.

### Planning again while a pull request is open

A re-plan of an issue whose pull request is open is refused while that pull request is ready, or while a round runs on it. NexKit writes the reply, not the engine. When the engine says that the issue has a change, the reply names the pull request and says to use `/nexkit fix` there, or to close the pull request to start over. While a round runs or has not started, the reply names that run instead.

While the issue waits to start or for plan approval, after a round failed, or while a plan or implement round waits to run again after a stop or a usage limit, `/nexkit plan` plans again with the pull request open. The round that follows the new plan fixes that pull request. It does not open another.

### Job timeouts

A stage may run for its `timeout_minutes` once for each agent of its [fallback list](configuration.md#fallback-agents), at most 340 minutes. The `agent` job adds `limits.setup_timeout_minutes`, and `review` adds time for its own steps. For a plan, `route` does not know the profile yet, so the `agent` job allows for the triage call and the longest plan of all profiles. A fix round that carries writers' comments, and a plan that comments alone started, add the change check's minutes.
