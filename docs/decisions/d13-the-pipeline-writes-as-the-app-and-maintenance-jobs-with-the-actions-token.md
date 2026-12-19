# D13. The pipeline writes as the App, and maintenance jobs with the Actions token

Status: **Agreed**

## Context

The pushes, pull requests and issues that GitHub's Actions token makes start no workflow. The
token can still dispatch a workflow, which asks GitHub to run one by name. It cannot change files
under `.github/workflows/`. A GitHub App's writes count like a person's, so they start workflows
and may change workflow files. NexKit's pipeline needs both, so it needs an identity that can do
them.

NexKit's own repository also runs jobs that maintain it: they publish the engine's image,
attach its conformance suite to the release, propose pin updates, file the docs audit's issues
and upload code scanning results. None of them
needs to start a workflow by its write or to change a workflow file. An App's private key acts on
every repository where the App is installed, and it does not expire.

## Decision

- NexKit's pipeline writes on a repository only as that repository's GitHub App.
- Each job that writes mints its own token, with only the permissions that job needs. The token
  expires within an hour.
- The jobs that maintain NexKit's own repository write with `github.token`. They run no
  repository code, hold no secret and never read the App's key.

The detail is in [The GitHub App](../configuration.md#the-github-app),
[Releases](../delivery.md#releases) and
[Issues from a workflow](../autopilot.md#issues-from-a-workflow).

## Consequences

- Pushes and merges by the pipeline start the repository's workflows, as a person's would.
- Each owner creates an App of their own. NexKit publishes no shared App, so no shared private
  key exists.
- Each further repository of a personal account needs the App's key set again, which is one more
  step to do.
- The pull requests and issues of the maintenance jobs start no workflow. So the update jobs
  dispatch what must follow: `update-agents.yml` dispatches the live smoke test on its branch, and
  `update-image.yml` dispatches its build and check, `release.yml`, and `live.yml` with no runtime,
  which reports the smoke test as skipped. NexKit's checks, which `main` requires, run on these
  pull requests only when a writer comments `/nexkit review`, as
  [Where the checks run](../testing.md#where-the-checks-run-on-a-pull-request) says. Autopilot's
  sweep takes the issues the audit opens.
- A broken action in a maintenance job reaches at most this repository, and only while its job
  runs.
- A test fails when a job of the pipeline's workflows can write with `github.token`, and when a
  job that can holds a secret or an App token.

## Alternatives

- A shared App that NexKit's author publishes. It would need its private key in one place for
  every repository that uses it.
- The Actions token for the pipeline. It is simpler, but its pushes and merges start no workflow,
  and it cannot change workflow files. The pipeline needs writes that start workflows and change
  those files.
- An App token for the maintenance jobs too. Their pull requests and issues would start
  workflows by themselves. But each of those jobs would hold the App's key, so a broken action in
  one of them could act on every repository where the App is installed, for as long as the key
  is valid. The package registry takes no App token either, so publishing the image would still
  write with `github.token`.
