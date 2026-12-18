# Rounds and their count

This page is for people who change how a round counts, or who add a round. After reading it, they know which rounds count toward `fixRounds`, and when a fix round waits or diagnoses. [The states of a work item](engine-states.md) say what each state does.

- **What follows checks and review.** The review runs after failing checks too, under `reviewAfterFailingChecks`. A review that requests changes, an `unmet` criterion or a failing check leads to a fix round. A blocking finding of an approving review does not. A fix round follows while `fixRounds` has one left. Then a person decides (`roundsUsedUp`): the item goes to `ready`, or to `failed` under `whenRoundsRunOut` `failed`.
- **A fix round that waits** waits while every failing check fails as the base branch does, until
  that failure ends (see [Wait](engine-states.md#what-sits-beside-the-state)), and while a hold is on (see [Hold](engine-states.md#what-sits-beside-the-state)). The checks' result names that
  failure with its item.

  A base branch's failure waits whatever the count, since its end issues no fix round: the item is
  checked again instead, and the checks and review that follow decide the next round. Any other
  round that waited (`rounds.due`) runs only while `fixRounds`, as the host gives it then, has one
  left, and otherwise a person decides (`roundsUsedUp`). While it waits, a person's push and review
  request are checked, and a person's fix request runs that fix. The round that waited stops
  waiting, and none of these counts, since the checks and review that follow decide the next round.
- **A fix round that found the cause outside** left the change as it was, and is followed by no other. What still fails on that version is a person's (`roundsUsedUp`), until a person's request starts work on it again. A round that carried a change of requirements sets no such mark.
- **Which rounds count.** Only an automatic fix round counts toward `fixRounds`: one the engine
  issues, or a `fix` request with `automatic` true that the host sends with `by` null for NexKit's
  own dispatch. Such a request is marked and diagnoses like the engine's own round. A `fix` request
  without `automatic` is a person's and counts nothing.

  A round counts when it ends, not when its run is issued. The engine marks the round under way
  `rounds.toCount` when it issues the run, and `rounds.counted` stays as it was while the round
  runs. A round that ran counts once, when it ends: when its checks or review judge it, when a
  conflict round or a person's request takes over after it published, or when its agent stopped by
  itself with a result. That covers an error, a time-out, no result, output that does not fit and
  blocked.

  A round that was stopped before its review ends counts nothing, since its work was not judged.
  The engine stops it when a conflict round takes over or a person pushes while its agent
  runs, and the host may stop it (`stopped`). Once the round has published, a person's push counts
  it, since the push's checks judge the change.

  A round that never ran counts nothing, and neither does one that ended without a judgment. That
  covers a round that waits to run again, such as after a lost run under a hold, when NexKit's own
  or a person's request takes it over. It covers also a round lost until a person decides
  (`outage`), one stopped on transient errors after the last wait, and one stopped at a usage
  limit with no reset. A round that GitHub never ran and then ran again counts once, when the
  second run ends.

  A round that waits to run again after a transient stop, a usage limit with a reset or a lost run
  counts nothing when the host stops the item (`stopped`), and when a person pushes before the
  round published. Cancelling the wait ends the round as cancelling the run it waits for does.

  The engine ends every round in one method, `end_round`, which is the only code that changes a
  budget, each of which `BUDGETS` in `nexkit/engine/common.py` names: `counted`, `conflicts` and
  `updates`. It adds one to `counted` for a `toCount` round that ran, and nothing for one that did
  not. A branch update goes through it too: an update whose result brings a new version adds one to
  `updates`, and an update ends no marker.

  A conflict round goes through the same method. The engine marks it `rounds.conflictRound`
  when it starts, under `resolve` or `redo`, and counts it in `conflicts` only when its agent
  gives a result, whether a fix, an error, a time-out, no result, output that does not fit or
  blocked.

  A conflict round that ends without a run counts nothing, by the same endings as an automatic
  fix round. So does one that the engine or a person takes over before its agent gives a result.
  `conflicts < conflictRounds` still decides whether a new round starts.

  A state stored before version 7 may hold `rounds.automatic` instead: its round was counted when
  it started. `end_round` keeps that count when the round ran and takes it back when it did not.
  The engine no longer sets `automatic`.
- **Diagnosis rounds.** The checks keep a digest of each failing check's name and failure signature, at most 300 of them. When a check after a fix round fails with the signature it had before, the fix round did not find its cause, so the next automatic fix round looks into that cause first: its `runAgent` names those checks in `diagnose`, the first ten of them.
  - Checks after no fix round, such as an implement round, a person's push or review request, keep only the checks that repeated and fail the same way again. A conflict round that resolves a conflict is a fix round, and its checks compare too. One that makes the change again has no earlier checks to compare.
  - Only an automatic fix round diagnoses, and so does the same round run again after a wait. A person's fix round, a conflict round and a round the engine's answers run again name no check.
  - A fix round that waits for the base branch's failure forgets what repeated. A round whose change conflicts at its publish runs no checks, so the next checks have nothing to compare.
  - A diagnosis round that a hold keeps back diagnoses when it runs. The host's automatic fix request is not held back: it runs, is marked to count and diagnoses under a hold.
