# Rounds and their count

This page is for people who change how a round counts, or who add a round. After reading it, they know which rounds count toward `fixRounds`, and when a fix round waits or diagnoses. [The states of a work item](engine-states.md) say what each state does.

- **What follows checks and review.** The review runs after failing checks too, under `reviewAfterFailingChecks`. A review that requests changes, an `unmet` criterion or a failing check leads to a fix round. A blocking finding of an approving review does not. A fix round follows while `fixRounds` has one left. Then a person decides (`roundsUsedUp`): the item goes to `ready`, or to `failed` under `whenRoundsRunOut` `failed`.
- **A fix round that waits** waits while every failing check fails as the base branch does, until
  that failure ends (see [Wait](engine-states.md#what-sits-beside-the-state)), and while a hold is on (see [Hold](engine-states.md#what-sits-beside-the-state)). The checks' result names that
  failure with its item.

  A round that waited (`rounds.due`) runs only while `fixRounds`, as the host gives it then, has one
  left, and otherwise a person decides (`roundsUsedUp`). While it waits, a person's push and review
  request are checked, and a person's fix request runs that fix. The round that waited stops
  waiting, and none of these counts, since the checks and review that follow decide the next round.
- **A fix round that found the cause outside** left the change as it was, and is followed by no other. What still fails on that version is a person's (`roundsUsedUp`), until a person's request starts work on it again. A round that carried a change of requirements sets no such mark.
- **Which rounds count.** Only an automatic fix round counts toward `fixRounds`: one the engine
  issues, or a `fix` request with `automatic` true that the host sends with `by` null for NexKit's
  own dispatch. Such a request counts and diagnoses like the engine's own round. A `fix` request
  without `automatic` is a person's and counts nothing.

  A round counts when its run is issued. A fix round
  stopped before its review ends gives its count back, since its work was not judged. The engine
  stops it when a conflict round takes over or a person pushes while its agent runs, and the host
  may stop it (`stopped`). Once the round has published, a person's push keeps its count, since the
  push's checks judge the change. A round whose agent stopped by itself keeps its count.

  A round that was never judged gives its count back where it ends for a person. That covers a
  round lost until a person decides (`outage`), one stopped on transient errors after the last
  wait, and one stopped at a usage limit with no reset. The engine ends every automatic round in
  one method, `end_round`: it keeps the count of a round that ran and gives back that of one that
  did not, and no other code lowers the count.

  A round marked `rounds.toCount` holds no count yet: `end_round` counts it once when it ran, and
  counts nothing when it did not.
- **Diagnosis rounds.** The checks keep a digest of each failing check's name and failure signature, at most 300 of them. When a check after a fix round fails with the signature it had before, the fix round did not find its cause, so the next automatic fix round looks into that cause first: its `runAgent` names those checks in `diagnose`, the first ten of them.
  - Checks after no fix round, such as an implement round, a person's push or review request, keep only the checks that repeated and fail the same way again. A conflict round that resolves a conflict is a fix round, and its checks compare too. One that makes the change again has no earlier checks to compare.
  - Only an automatic fix round diagnoses, and so does the same round run again after a wait. A person's fix round, a conflict round and a round the engine's answers run again name no check.
  - A fix round that waits for the base branch's failure forgets what repeated. A round whose change conflicts at its publish runs no checks, so the next checks have nothing to compare.
  - A diagnosis round that a hold keeps back diagnoses when it runs. The host's automatic fix request is not held back: it runs, counts and diagnoses under a hold.
