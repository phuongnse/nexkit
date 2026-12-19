# A host's duties

This page is for people who build a host or change how the engine takes repeated events and actions. After reading it, you know how a host sends events, observes a change, carries out actions and recovers lost work, so the engine's answers stay true.

[The state document](engine.md#the-state-document) says how a host stores its revision with compare-and-set.

## Events and actions arrive more than once

The protocol is built for delivery at least once, in any order a host's queues give it.

- **Every event has an id**, the same each time the host sends that event again and different for
  every other event. One delivery from the host's source may give several events for one item, so an
  id names the event, such as `<delivery>:<kind>`. The state keeps the ids of the 20 latest events
  that changed it, and the engine takes an event whose id it holds as a duplicate that changes
  nothing.

  A host that takes events from its sources keeps a cursor beside the state, with the time and the
  event id of the newest source it took. It answers only the sources after the cursor, since
  `recentEvents` keeps the ids of events that changed the state, and run results would push a
  source's id out of it.

  The cursor moves past a source even when its answer changed nothing, in a write of its own on the
  same revision, so that an old remark is never answered later on a state that moved on. Another
  writer's write keeps it.
- **A person's decision names what it decides on.** `planApproved`, and a `go`, name the plan by its
  text's ref; `answered` names the questions by the ref that asked them, as the state's attention
  has it: a plan's text ref, or a round's agent action; `changeApproved` names the change and its
  version. A decision on a plan, questions or a version that is no longer the item's changes
  nothing.

  The host names what the person acted on: the plan or questions they replied to, or the latest ones
  shown to them before they acted, and the version they saw; never what the state holds when the
  host handles the event, which would make a late decision look current.
- **The host observes the change, and the engine reconciles.** A host does not report what happened
  to a change but what the change is: `changeObserved` gives its version, whether it conflicts with
  what it was made on, and whether it was merged or became empty, as the host reads them while it
  handles the event.

  `changeObserved` also gives, only when true, whether the change is behind the base it was made
  on (`behind`) and whether the host's accept of it would be accepted now (`acceptable`). The state
  keeps both, and they decide when the engine updates a behind branch and when it tries an accept
  again, as [States](engine-states.md#states) says. A host sends one whenever something may have
  changed, such as a push, a move of the base, a merge or a sweep, and may send one at any time.

  The state keeps the latest observation, and after each event the engine reconciles the item with
  it, even after an event that changes nothing else, so the next observation, or a repeated one,
  mends one that was lost. A failed item waits for a person, and a split parent waits for its parts,
  whatever is observed, but for a merge or an emptied change.
- **A host's duties make the latest observation the truth.**
  - It handles one item's events one at a time, in the order it handles them, and stores each
    answer with the revision's compare-and-set. When its write loses, it reads the state again and
    handles the event again, reading the change again for an observation rather than sending the
    old one. When every try loses, the run fails and the event stays at its source, past the
    cursor, for the next run to take once.
  - It reads an observation while it handles the event, never from a payload that waited in a
    queue, and from a read that sees every write the host made itself, such as the change itself rather than a cached copy. A stale read would take the change back to a version it
    left.
  - It sends an observation only when it knows each field. While a forge still computes whether
    the change conflicts, the host waits and reads again, for a bounded time such as a few
    minutes, since the item's other events wait meanwhile; then it sends no observation, or a
    result with `observed` null, and observes again later. A merged change needs no reading of
    conflicts: the host sends `conflicts` false.
  - It observes every open change from time to time, such as on each sweep, since only a next
    observation mends one that was lost. After a reopen it observes the change, since a final
    item takes no observation.
  - Its own actions change the change outside that order. A publish or a replace is the one the
    engine waits for, so the host reads the change when it handles that action's result and carries
    the observation in the result.

    A result with a change and `observed` null leaves the item with no observation, so nothing
    reconciles until the next one; a change that the host finds closed unmerged is sent so, and the
    host tells a person, as [the host's own page](github-host-words.md#the-engines-words-on-github) says
    for a change closed unmerged; the engine's work on the change goes on until that person decides.

    The engine refuses a result whose observation names another change; the host then reports the
    action lost, which fails the item for a person. An accept may be observed as merged before its
    result: the engine then cancels it, and a host treats the cancel of an action that already
    finished as done.
- **Every action has an id**, and the result event of an action carries that id and the action's own
  change version: the one it acts on, or null for an action that has none, such as `publish` or an
  agent started with no change. The version an agent produced is in its result.

  The state records the actions it waits for, and the engine ignores a result whose action it no
  longer waits for, such as one it cancelled when the change moved on. A step that runs twice, a
  late result after a cancel, and a run started again after it was lost are then each harmless.

  An id is never one that a pending action has, nor one that the item held when the step began,
  even when the step takes that action back, such as a lost run that starts again. A host that
  stores several events as one revision hands the next event a state that is still at the revision
  before them, so the next id could be one of an earlier event's action.

  A host may name the event of a loss after the lost action's id. A restart that took that id again
  would make a later loss an event the engine has already seen, and it would drop it.

  A result for an action that is still pending names the version that action acts on; one that
  names another is an error the engine refuses.
- **Leaving a state cancels its work.** An item that moves on cancels the actions of the state it
  left that still run, such as its checks when a person pushes to the change, so their late results
  find nothing pending. One it asked for earlier in the same step is withdrawn from the answer
  instead, since the host never got it.

  A lost action that only tells, shows, waits, ends the item or withdraws its change is carried out
  again under a new id while it still stands: a lost notice is not sent again once attention has
  another reason or is about something else.

  A lost agent run or lost checks that the engine started by itself, in the state that runs them,
  start again as the same round, which counts nothing again, after each wait of `lostWaits` in turn:
  a wait of 0 in the same step, another at its tick.

  After the last wait the item goes to `failed` for a person (`outage`), and its text says how often
  the work was lost. An automatic fix round is not counted then, since nothing judged it. A lost run whose event reports tokens spent had its agent run, so it starts
  only once more. The count goes in `again` and starts afresh when a request is taken or work other
  than a `wait` finishes.

  Work that a person started, and the rest of that round, which carries `by: "person"` on its
  actions, waits for a person at once when lost, and so does a run of a person's that waits after a
  usage limit or a transient stop, unless the event carries a limit's reset (below) or `startAgain`.
  A branch update of a person's round carries no `by` of its own, and keeps the round a person's:
  the checks that follow it carry `by: "person"` again.

  A host may send `startAgain: true` on `actionLost` (protocol 1.4) when it wants a person's lost
  agent run or lost checks of the state that runs them to start again. They start again as the same
  round after each wait of `lostWaits`, as the engine's own lost work does, and stay the person's:
  the action carries `by: "person"` again, a person's fix round stays not automatic and the approved
  plan stays approved. A person decides after the last wait (`outage`). The flag changes nothing for
  other lost actions, which fail as before, and a `limit` on the event takes precedence.

  A lost agent run or lost checks of the state that runs them, whoever started it, whose event
  carries `limit` with the reset of a limit that stopped it, waits for that reset as after a usage
  limit. It counts no loss and no round, whatever `lostWaits` holds, and at the tick the same stage
  or the same checks run again, as the person's when a person started them. A `limit` on any other
  lost action, or on work of another state, changes nothing.

  The limit may name `for`, `usageLimit` or `githubLimit` (protocol 1.10), and the wait is of that
  kind: `usageLimit` when `for` is missing. A `githubLimit` wait pauses and resumes as a
  `usageLimit` one does.

  A lost publish, replace, update, accept or parts creation moves the item to `failed` and asks a
  person (`outage`), since the engine never repeats such a write on its own. So does every lost
  agent run or checks run under the default `lostWaits`, which is empty, unless the event carries a
  limit's reset (above).
- **The state is an outbox.** Each action the engine answered stays in the state, whole, as pending
  until its result arrives, the engine cancels it, or the host reports it lost. A host that crashed
  between storing the state and carrying out its actions carries out the pending ones when it starts
  again, from the state alone. A late result of a cancelled action changes nothing, so the result of
  the `cancel` says what the cancelled action spent.

  A notice to a person stays pending only while the item's attention says it: when attention
  changes, the engine cancels a notice it answered earlier, or withdraws one of the same answer, so
  every pending action is still one to carry out.
- **Every action can be repeated.** A host carries out an action with the same id once: parts
  already filed are not filed again, and a person already told is not told again.
- **A host reports when a run begins.** It sends `actionStarted` with the action's id when the run
  of a pending `runAgent` or `runChecks` begins. The engine marks the action `started`. A repeat,
  an unknown id or another kind of action changes nothing. A comment never cancels a run that
  began. A writer's change that comes after a carrying round began waits for the round after it,
  so a host reports the start of every implement and fix round, a person's too.
