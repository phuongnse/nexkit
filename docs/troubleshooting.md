# Troubleshooting

Start with `nexkit doctor` in the repository, then the NexKit run in the Actions tab. The
summary of the `agent` and `review` jobs shows the result, the files changed and each
command the agent ran; their logs have one collapsible group per tool call with its output.
Each stage that runs uploads its artifact (`nexkit-agent`, `nexkit-checks`, `nexkit-review`)
with the exact prompt, the results and, unless `transcript` is off, the agent's redacted
transcript: `transcript.md` to read, `transcript.jsonl` with every event. What each mention says, and what to do when NexKit waits for a person, is on [When a person is needed](needs-a-person.md).

## Setup

**`nexkit status` or `nexkit doctor`: "… pins NexKit vX.Y.Z, so it runs from …".** The
installed `nexkit` is another release than the one the repository's workflow pins, so it
ran the pinned release, which judges the repository by the rules the pipeline runs (see
[Local commands](commands.md#local-commands)). Its docs are in the folder it names. To
run the installed release instead, pass `--own-release` or set `NEXKIT_OWN_RELEASE=1`.

**"cannot fetch NexKit … from …".** The pinned release could not be fetched: no network,
or a `nexkit_ref` that names no tag or branch there. Fix the ref, or pass `--own-release`
to run the installed release.

**"… pins NexKit as …, which is no release tag or branch, so this NexKit … runs".** The
`nexkit_ref` is a commit, a pull request's ref or an expression. Anyone can add a commit
or a pull request to a repository's network, so the CLI never fetches one, and runs the
installed release. Pin a release tag, as `nexkit init` writes it.

**"… runs NexKit's code from OWNER/REPO at REF, not from phuongnse/nexkit".** The workflow's
`nexkit_repository` names another repository, such as a fork, and NexKit runs another
repository's code only when you name it. If you trust it, set
`NEXKIT_KIT_REPOSITORY=OWNER/REPO`; otherwise pass `--own-release`.

**`nexkit doctor`: "Set 'concurrency' on the 'nexkit' job".** With `concurrency` at the top of
the workflow, a plain comment's run joins the group too, and it can cancel a waiting command.
Move the `concurrency` block in `.github/workflows/nexkit.yml` into the `nexkit` job, as
`nexkit init` writes it.

**`nexkit doctor`: "has no 'item' job for the concurrency group".** In a workflow without
the `item` job, a command on an issue and a round on its pull request wait in two
queues, so they can run at once. Copy the `item` job and the `nexkit` job's `needs: item`
and concurrency group from the workflow `nexkit init` writes into
`.github/workflows/nexkit.yml`, with all three refs at one tag. Do this only once the
workflow pins a release that has `nexkit item`: with an older one the job fails and every
run is skipped.

**`nexkit doctor`: "calls the pipeline at …, but nexkit_ref is …" or "but its 'item' job
checks out …".** Not all three refs were changed: the `uses:` ref, `nexkit_ref` and the
`ref:` of the `item` job's checkout. The jobs check out NexKit's code at those refs, so
they would run the code of another release than the pipeline. Set all three to the same
tag.

**`nexkit doctor`: "does not give the pipeline …".** A pipeline job asks for a permission that
`.github/workflows/nexkit.yml` does not give, and GitHub then starts no run of the workflow at
all. The check compares the workflow's `permissions:` with the ones `nexkit init` writes today,
and names each one missing. For example, without `checks: read` autopilot cannot read the
annotations that name the failures of flaky runs. Add each permission named under
`permissions:`, as `nexkit init` writes it.

### The GitHub App

NexKit [acts as a GitHub App](configuration.md#the-github-app). Without a working App a run
cannot write anything on GitHub, not even a reply, so what went wrong shows only in the
Actions tab, as an error on the `route` job.

**"github_app is not set".** Run `nexkit init`, which creates the App, or follow
[Moving to the GitHub App](configuration.md#moving-to-the-github-app).

**"publish.push_token_secret is gone".** `publish` is not a setting: NexKit writes on GitHub as its App. Remove `publish`
and follow [Moving to the GitHub App](configuration.md#moving-to-the-github-app).

**"NexKit could not get a token from its GitHub App".** One of these:

- **The App is not installed on the repository.** Install it at
  `https://github.com/apps/<slug>/installations/new`. `nexkit doctor --app-id ID --app-private-key FILE`
  checks this.
- **A secret is missing or wrong.** Set the secrets that `github_app` names, with
  `nexkit init --force --app-id ID --app-private-key FILE`. A workflow that lists secrets one
  by one must pass them too.
- **A permission is missing.** A job asks only for what it needs, but GitHub refuses a token
  for more than the App has. Grant it on the App's *Permissions* page, then accept the change
  on the installation, which GitHub asks for each time permissions grow. `nexkit doctor` names
  what is missing.

**"github_app.slug is …, but the App's key belongs to …".** The configuration names another
App than the secrets. NexKit would not recognise its own comments, so the run stops. Correct
`github_app.slug`.

**`nexkit doctor`: "Could not read the App" or "Could not tell whether … is installed".**
GitHub shows a private App, such as the one `nexkit init` creates, to no person's token, and
only the App may ask where it is installed. Pass `--app-id ID --app-private-key FILE`, with
the id from the App's settings page and a private key you generate there; it needs
`openssl`. This is not a problem, and doctor still passes.

**A skipped `nexkit` check on a NexKit pull request.** NexKit's review is a review by its
App, which sends `pull_request_review` like anyone's, and the NexKit workflow skips it. The
check shows that run; it never fails and needs nothing.

**`nexkit doctor`: "NexKit vX.Y.Z is available".** A newer release exists. This is not a
problem, and doctor still passes: upgrade when you choose to, with the steps in that
release's notes.

**"NexKit configuration error: …".** NexKit replies with this on the command when
`.nexkit/config.json` on the default branch is invalid; run `nexkit doctor` locally to see
the same message. Some of them:

- **"agents is required".** The configuration is from before agents were declared. Add the
  `agents` block that the message shows (see
  [Agents are declared](configuration.md#agents-are-declared)).
- **"… runtime must be one of claude-code: NexKit 4.0.0 removed the codex runtime …".**
  The configuration still declares a Codex agent. Remove it and give its stages a Claude
  agent (see [Codex removed in 4.0](configuration.md#codex-removed-in-40)).
- **"autopilot.scope "label" is gone …" or "autopilot.label is gone …".** NexKit 5.0
  removed the label scope. Set `autopilot.scope` to `null` or `"milestone"` and remove
  `autopilot.label` (see [Label scope removed in
  5.0](configuration.md#label-scope-removed-in-50)).
- **"provider must be one of …".** That runtime does not support the provider. The
  [Agents](configuration.md#agents) table lists the pairs NexKit supports.
- **"names that start with GITHUB_ or NEXKIT_ are reserved".** An agent's secret has a
  name GitHub or NexKit uses. Store it under another name and change the `*_secret` key.
- **"github_app.…: … is an agent's secret".** The App's secrets must be secrets of their
  own, because agents never hold what can write.
- **"… does not report usage limits, so a fallback would never run".** Remove `fallback`
  from that agent.
- **"… must use the … runtime too".** A fallback agent runs the stage's `model` and
  `effort`, so it must use the same runtime as the agent.
- **"… NexKit passes at most 8 to one job".** The agents a job may run, with their
  fallbacks (and for a plan with profiles, every profile's plan agent), need too many
  secrets. Use fewer agents, or agents that share secrets.

While the configuration on the default branch is invalid, NexKit refuses every command,
`/nexkit review` on the pull request that corrects it included, so that pull request gets
no `nexkit/checks` or `nexkit/review` status. Where the rules require them, someone with
the right to bypass them merges it; NexKit works again from that merge on.

**`nexkit/checks` fails with "NexKit would refuse .nexkit/config.json: …".** The pull
request is a person's, it changes `.nexkit/config.json`, and NexKit would refuse the file
at its head with that error. Merged, it would stop every command as above. `/nexkit review`
reads the file through the API and loads it as `nexkit doctor` does, whatever the checks
and the review found; the round's comment gives the whole message. Correct the file, run
`nexkit doctor` on the branch, push, and comment `/nexkit review` again. "NexKit could not
read .nexkit/config.json" means GitHub did not answer: comment `/nexkit review` again.

**Setup failed.** The `setup` commands must work on a fresh runner of the image NexKit pins
(`RUNNER` in `nexkit/__init__.py`) without secrets. Run them in a clean container to reproduce.

## Commands and runs

**Nothing happens after a `/nexkit` comment.** The workflow file must be on the default
branch. The comment's first line must start with `/nexkit`. Edited comments are ignored;
post a new one.

**A command never got 👀.** Another command replaced it while it waited. The run that ran
starts it when that run has nothing else to start, so wait for the running command to finish.
If it still has no 👀 then, post it again. See
[One run at a time](how-it-works.md#one-run-at-a-time).

**"needs write access".** The commenter must be a collaborator with write, maintain or
admin permission.

**"Unable to download artifact(s): Artifact not found" on `report`.** `report` only
downloads the artifacts of stages that ran, so a stage ran but stopped before its upload
step, for example because the run was cancelled. Open that stage's log. The run's comment
and statuses are still set, without that stage's results. See
[which artifacts each command produces](logs-and-artifacts.md#download-an-artifact).

**"Artifact not found" on *Download check results* in the `agent` job.** A fix round
downloads the `nexkit-checks` artifact of the run whose failing checks kept
[result files](checks.md#result-files-of-failing-checks). Artifacts expire (see [how long NexKit
keeps them](logs-and-artifacts.md#download-an-artifact)), so a round started later runs without those files; the step does not fail the round,
and the *Collect issue context* log says that the prompt has no section about them.

## Agents

**"No secret for the `<name>` agent".** Add the secret that the agent's configuration
names as a repository secret: for `oauth_token_secret`, the token from
`claude setup-token`; for `api_key_secret`, an Anthropic API key.
`.github/workflows/nexkit.yml` must pass it to the pipeline with `secrets: inherit`, as
`nexkit init` writes it; an older workflow that lists secrets one by one can pass only
`CLAUDE_CODE_OAUTH_TOKEN`, `ANTHROPIC_API_KEY`, `NEXKIT_APP_ID` and
`NEXKIT_APP_PRIVATE_KEY`. `nexkit doctor` checks this. A [fallback agent](configuration.md#fallback-agents) without its secret does
not fail the stage: it is skipped, and the run summary says so. Secrets are not available
to runs triggered from forks.

**Claude stopped with "401" or "authentication_error".** The secret the agent names does
not hold a working credential: a subscription token from `claude setup-token` that has
expired or was revoked, or an API key that was deleted or has no credit. Set the secret
again and comment the command again.

**"… returned a result that does not fit the … schema" or
"stopped (error_max_structured_output_retries)".** The agent finished, but its structured
result lacks a field or has one of the wrong type. NexKit handles it by itself (see [A
result that does not fit](agents-and-profiles.md#agents)): a field whose empty value means the
same as leaving it out takes that value, and otherwise NexKit asks the same session for its
result alone, keeping its changes, and goes on when that result fits. When it does not,
NexKit runs the command again, as after a transient error. A person is needed only when the
run after the last wait of `retry.wait_minutes` stops the same way (see [A run kept
stopping on a transient error](needs-a-person.md#a-run-kept-stopping-on-a-transient-error)): run the command
again, and if it keeps happening with one model, use a stronger one for that stage.

**The agent timed out.** The issue is probably too large. Without
autopilot, ask for a new plan and use its suggested split; or raise `timeout_minutes` for
the `implement` stage. With fallback agents, each agent's run gets `timeout_minutes`,
within one stage deadline for all of them.
With autopilot on, an implement or fix agent that ran out of time leads to one new plan that
asks for a split; a second time waits for you, and so does a part of an issue that already
asked for one. A plan that is too large but suggests no parts is planned once more with a
note that asks for parts; when the second plan suggests none either, see [A plan is too
large again](needs-a-person.md#a-plan-is-too-large-again).

**Autopilot waits after a `/nexkit go` that was blocked or failed.** Answer in a comment on
the issue, or mark the issue the round waits for as its blocker (GitHub's *blocked by*):
the next sweep after your comment, or after that blocker closes, starts `/nexkit plan` by
itself, so the plan holds the change. You need not post the command. The run's comment says
why the agent stopped, in its `blocker` or its questions. A round that ran out
of time follows the rules above instead.

**Autopilot does not start an issue.** Run `nexkit status`: its *Autopilot* section says,
for each open issue in scope, what the next sweep does and why an issue waits, such as
another issue that blocks it (GitHub's *blocked by*; "Depends on" text does not count), an author without write
access, `max_parallel`, or a question without a recommended option. Every issue that
waits for a person is also listed under *Needs a person*, and does not count toward
`max_parallel`. With the default `autopilot.scope`, an issue outside the earliest open
milestone is not in scope; `null` takes every open issue. A command that
autopilot started but that never ran starts again a few times, and then the issue waits for
you (see [A command or round did not start](needs-a-person.md#a-command-or-round-did-not-start)). To sweep
again at once:
`gh workflow run nexkit.yml -f command=autopilot -f number=autopilot`.

**⏸️ "The agent stopped at the account's usage limit" or "Every agent stopped at its usage
limit".** The account behind the agent's secret, such as a Claude subscription, used up its
session or weekly limit, and so did each of its
[fallback agents](configuration.md#fallback-agents). To keep working through a limit, add
a fallback, such as an Anthropic API key behind a subscription. NexKit runs the same
command again after the reset time shown:

- When the reset is at most `usage_limit.wait_minutes` away, a dispatched NexKit run with
  the command `resume` waits for it in the Actions tab. Otherwise the hourly `schedule`
  trigger in `.github/workflows/nexkit.yml` picks it up, which GitHub can delay by hours.
- If nothing happens after the reset, look for that run and its log, check that the
  trigger is there (`nexkit doctor` warns when it is not) and that scheduled workflows are
  not disabled for the repository.
- To continue earlier, or with another note, comment the command yourself; it replaces the
  paused one, whose comment then shows ⏭️.
- When the comment says "The reset time is unknown" and asks you to comment the command
  after the reset, NexKit will not resume it by itself: a resumed run stopped at the limit
  again without a reset time.

**"The AI review did not complete: …".** The round's comment and the `nexkit/review`
status say why the review stopped. When it is a 401, 403 or another authentication error,
another `/nexkit review` stops the same way: fix the review agent's secret first, or point
the review at another agent in `.nexkit/config.json`. A 403 that never reached the API,
such as Cloudflare's challenge page for the runner's IP address, is not one: NexKit runs
the review again after the waits of
[`retry.wait_minutes`](merges-and-waits.md#transient-errors). A timeout or a review that returned
no verdict can be tried again with `/nexkit review`.

**"The agent finished without changing any files".** The implement or fix agent found
nothing to change; the comment says what it found. When an automatic fix round after
failing checks names a cause outside the code, such as a package registry or a service
that failed while a check ran (`cause_outside`), NexKit does not stop: it runs the checks
and the review once more on the same commit, within the same automatic round, and merges
or reports as usual when they pass. When they fail again, the round ends as
`recheck_failed` and waits for a person, and the mention gives the agent's finding. Check
the service, then comment `/nexkit review`, or `/nexkit fix <instructions>` if the
failure does come from the code.

**"Note from the implement agent" in a round's comment.** The implement agent changed
files and also wrote text in `no_change`, which is only for a finding that the issue needs
no change, in a round that changes nothing. A round that changed files is a change, so
NexKit published it, put the text under *Notes for the reviewer* in the pull request, and
kept the issue open. Read the note with the review: it is often a remark such as "every
planned change was made". When it does say that the issue needs no change, close the pull
request and the issue yourself.

**"NexKit stopped on <exception>".** An error in NexKit itself, and another try usually
stops the same way. The job's log has the traceback; please report it as a NexKit issue.

## Pull requests and merges

**My repository's CI runs too often on NexKit's work.** NexKit's pushes, pull requests and
merges start your workflows, as a person's do. To save runners on the default branch, take
a costly workflow's `push` trigger off for it and list it in `merge.after_workflows` with
`every`, or give it a `schedule` and list it in `autopilot.watch_workflows` (see
[Running a workflow every few merges](merges-and-waits.md#run-a-workflow-every-few-merges) and
[Autopilot](autopilot.md#autopilot)).

**A check was skipped, or ran when it could have been skipped.** A round's comment says
"`name` skipped: no path it reads changed since `abc1234`" for each check that its
[`unaffected_by`](checks.md#checks-that-a-change-cannot-affect) let NexKit skip,
and the `route` job's summary and notices say the same. A check that should have run
means its list names a path the check reads: take that path out, and comment
`/nexkit review`, which runs every check. A check runs in full in implement and fix
rounds, in a `/nexkit review` that a person comments, in its first round after its `run`
or `setup` changed or after an upgrade, after a force-push, and when the update changed as many files as
GitHub's comparison of two commits can list, or more (`COMPARE_FILES` in `nexkit/route.py`).

**A pull request waits for a bug issue and starts no fix round.** Its checks fail only in
commands that also fail on the default branch, in a workflow of `merge.after_workflows`
or `autopilot.watch_workflows` whose `bug` issue autopilot opened (outcome `ci_waiting`, state `waiting` in
`nexkit status`), and only in tests that fail there too, or, where neither side names
failing tests, in none. Fixing that issue fixes the pull request too, so NexKit waits
instead of fixing the same failure in every pull request. The wait ends by itself once the
workflow passes on the default branch again, or the `bug` issue is closed: the next sweep
starts one automatic fix round that merges the default branch. If the failure is the pull
request's own after all, comment `/nexkit fix <instructions>` on it. A check names its
failing tests when its `results` hold JUnit XML, and the default branch does when its
failed jobs have error annotations that name tests. When only one side names tests, the
failures differ and the pull request gets the usual round. When neither does, the command
alone decides, so a pull request that breaks another test in the same script also waits.
To tell the two apart, name the check's JUnit output in its `results` and let your CI's
test reporter annotate failures.
A pull request whose checks are not compared this way, because your CI runs its commands
differently from NexKit's checks, gets the usual fix rounds (see [Failing checks the default branch has](base-branch.md#failing-checks-the-default-branch-has)).

**"The change modifies protected paths".** The agent edited `.github/` or `.nexkit/`, or a
path you added to `protected_paths`. Make those changes yourself, then use `/nexkit fix`.

**"Automatic merge was not possible".** GitHub refused the merge, and the comment gives
its reason. NexKit handles the refusals that pass: a base branch that moved meanwhile is
tried again, required checks that have not passed yet are waited for by autopilot's
sweeps (`merge_waiting`), a branch that must be up to date is updated and checked
again with `conflicts.auto_resolve`, also when GitHub only says that its required checks
are "expected" while it reports the pull request as behind its base branch, and reviewed again only when its own change differs, and a branch that someone pushed to after the round
checked it ("Head branch was modified") gets `/nexkit review` on its new head. A required
check that failed, at the first try or while the merge waits, gets an automatic fix round
within `fix.max_auto_rounds`, and while the merge waits, a new commit on the branch gets
`/nexkit review`. What is left
is a rule that needs a person, such as a required approval, required checks that neither
passed nor failed within the time that [What autopilot does with each issue](autopilot.md#what-autopilot-does-with-each-issue) gives them, or a
required check that failed with no automatic fix
round left. Merge the pull request yourself, comment `/nexkit fix` on it, or change the
rule (see [Rules that block a merge](merges-and-waits.md#rules-that-block-a-merge)).

**"Could not start `ci.yml`" after an automatic merge.** The merge happened; only the
workflow did not start. Check that `.github/workflows/ci.yml` exists on the base branch
and has a `workflow_dispatch` trigger whose required inputs all have a `default`;
`nexkit doctor` checks both in your working copy. To run it for this merge, use *Run workflow* on the base branch in
the Actions tab.

**A new NexKit pull request is behind `main`.** Something was merged into the base branch
while the agent worked. NexKit opens the pull request on the commit the agent started
from, so the work is not lost. When it conflicts, `conflicts.auto_resolve` starts a
conflict round by itself; without it, comment `/nexkit fix` to merge the base branch and
resolve the conflicts.

**"The agent started from …, which is no longer on `main`".** The base branch was
rewritten (for example force-pushed) while the agent worked, so the commit the change is
built on is gone from it. Comment `/nexkit go` to implement the plan again on the current
base branch.

**"Conflicts with `main` that need your decision".** The pull request conflicts with its
base branch, and some conflicts need a choice that the plan, the issue and your notes do
not settle. Answer every question in one comment: `/nexkit fix` followed by your
decisions. The next round merges the base branch again and follows your note.

**A pull request still conflicts with `main` with `conflicts.auto_resolve` on.** Every
sweep, and the end of every NexKit run, starts the conflict round of a pull request that
GitHub reports as conflicting while no round of it is queued or running, once for each
commit of `main` and each round of the pull request that ended since; while GitHub has
not worked out mergeability yet, the next sweep asks again (see *Resolving conflicts*
under [Work NexKit starts by itself](work-without-a-command.md#resolving-conflicts)). So a conflict that stays
has one of these reasons: the latest round is blocked on a conflict that needs your
decision, which you answer with `/nexkit fix`; `conflicts.max_rounds`
rounds are used up; or the conflict needs a manual merge (see [A round needs a manual merge](needs-a-person.md#a-round-needs-a-manual-merge)). The `maintain` job's
log lists what each check did.

**"conflicts with `main` in protected paths".** NexKit cannot publish this merge, and the
round stopped before its agent ran. Merge the base branch into the pull request yourself,
push, and comment `/nexkit review`.
