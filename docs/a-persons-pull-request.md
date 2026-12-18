# A person's pull request

This page is for a person who comments `/nexkit review` on a pull request that NexKit did not open. After it, you know what the review does, what it leaves alone and when the command is refused.

## A person's pull request

NexKit reviews a person's pull request, but it never pushes to it or merges it. A change to `protected_paths`, such as a NexKit upgrade, is a person's pull request, and those are the changes that matter most to review. So `/nexkit review`, from someone with write access, also works on a pull request that NexKit did not open, from a branch of this repository.

The run is the review round of a NexKit pull request, shown as `review (person)`. Its `verify` job runs `setup` and the checks on the head, as the configuration on the default branch says, without secrets. Then the `review` job reviews it. Both statuses are set on that head.

- It pushes nothing, starts no fix or conflict round, and never merges, also with `merge.auto` on. A round whose review gave a verdict ends as `person_reviewed`, whatever the checks and the review found, and nobody is mentioned. The review says that a person makes any change. A review that gave none ends as on any pull request: it runs again after a transient error, after the waits of `retry.wait_minutes`, and otherwise `notify` hears of it.
- The reviewer gets no plan. It judges the change against the pull request's title and description. It reviews `.github/`, `.nexkit/` and every other protected path like any other code, since a person wrote them. With no plan there are no acceptance criteria. NexKit drops any the reviewer still gives, so none blocks the review or waits for a person.
- When the change touches `.nexkit/config.json`, `route` also reads that file at the head through the API, and loads it as `nexkit doctor` does, with NexKit's own code. Nothing of the head runs, and the checks still come from the default branch's configuration.

  NexKit reads its configuration only from the default branch, so a file it refuses would stop every command once it merged, the one on the pull request that corrects it included. Such a file fails `nexkit/checks`, whose description and the round's comment name the error, whatever the checks and the review found, so the pull request cannot merge where the rules require that status. A file that loads changes nothing in the round. When GitHub does not answer, the status fails too, and says so.
- The state comment keeps the review, so the next `/nexkit review` sees its findings.
- `/nexkit fix` is refused there. A pull request that changes no file has nothing to review. A pull request from a fork runs nothing, since its checks would run code that nobody with write access pushed. Each reply says why.
- Autopilot and `nexkit status` leave such a pull request out. Each review takes a new comment, so a new commit needs `/nexkit review` again, unless it is pushed while a round checks or reviews: that round stops and NexKit starts the review of the new head (see [Stopping a round in its checks or review](events-that-start-work.md#stopping-a-round-in-its-checks-or-review)). No sweep looks after a run lost on the way. Its comment says running, and both statuses stay `pending`, also where the rules require them, until a writer comments the command again.
