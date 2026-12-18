# Your own pull requests

This page is for a person who opens a pull request of their own on a repository that uses NexKit, or who sets up its CI. After it, you can run `/nexkit review` on that pull request, and you know what NexKit does to it and what it leaves alone.

## Reviewing your own pull requests

NexKit's agents may not change `protected_paths`, so a change to `.github/` or `.nexkit/`,
such as a NexKit upgrade, is a person's pull request. Comment `/nexkit review` on it, from an
account with write access. NexKit runs its checks and its review on the head and sets
`nexkit/checks` and `nexkit/review`, and reviews the protected paths like any other code.
See [A person's pull request](a-persons-pull-request.md#a-persons-pull-request).

A repository whose default-branch rules require those statuses needs no admin bypass: comment the command, read the review, and merge. A new commit pushed while a round checks or reviews stops that round and starts the review of the new head, as [stopping a round in its checks or review](events-that-start-work.md#stopping-a-round-in-its-checks-or-review) says. A commit pushed after the round ended needs the command again. The run never pushes, starts a fix round or merges, also with `merge.auto` on.

### CI that runs the same checks

Many CI workflows run on every push, as the only check of a person's branch. With `/nexkit review`, the `checks` commands then run twice: in CI and in NexKit's `verify`. `nexkit doctor` names each workflow whose `run` steps call a `checks` command and whose `push` trigger reaches branches other than the default and `nexkit/`, or whose `pull_request` trigger runs for pulls into the default branch. Let it run on the default branch only, and on a pull request only when it changes the workflow itself:

```yaml
on:
  push:
    branches: [main]
  pull_request:
    paths: [.github/workflows/ci.yml]
```

When the default branch's rules require that workflow's jobs, require `nexkit/checks` and `nexkit/review` instead. A workflow that runs other commands than `checks`, such as a deployment, needs no change, nor does a CodeQL scan (`github/codeql-action`).
