# Runners, policies and hosts

This page is for people who build a host or change a runner or a policy. After reading it, you know what a host gives the engine: a runner for each stage, a decision for each policy and a meaning for each of the engine's words. [The engine](engine.md) holds the calls, the state document, the sweep and the versions.

## Runners

A runner runs one agent session for one stage. Its contract is part of the protocol. `runAgent` gives it:

- the stage, the version of the change it starts from, and the stage's access, which the runner enforces: none for triage, read for plan and review, write for implement and fix;
- the prompt that `prompt` writes from the inputs it names, and the name of the stage's result schema, to which the host adds a checklist field and the names of triage's profiles, as `prompt`'s `checklist` and `profiles` say;
- the agent, model and effort, which are the stage's values in the `agents` policy, each null when the host gives none. The agent's fallbacks stay the runner's: it runs them in turn within the one action;
- the budget in tokens, time and model calls, a session id to ask the same session again, and for a fix round the checks it looks into first (`diagnose`).

Its result gives the stage's result (`output`), the tokens (`tokens`), the seconds (`seconds`), a usage limit with its reset (`limit`), a transient stop (`transient`), a time-out (`timedOut`), no result that fit (`noResult`), the error (`error`), the session's id (`session`) and the produced version (`changeVersion`). It also says whether an edit by someone without write access stopped it (`untrusted`), a fix round had nothing to do (`upToDate`), it never started (`notRun`, protocol 1.2), its comments ask for no change (`noChangeAsked`, protocol 1.7), or a fix run stopped in the runner's preparation (`setup`, protocol 1.5).

A limit on what work costs belongs where its facts are:

- **The runner** decides a limit on one session, since only it sees each model call. Its result says that the run stopped at it.
- **The engine** decides a limit on one item across its stages and rounds, since stopping an item is a move between states. The `budgets.item` policy gives the item's tokens, which count every run as input plus output, and its seconds, which count from the start of its change after a plan's approval, a request for changes, or a person's fix or retry. Each implement, fix or review run gets its stage's budget, lowered to what the item has left, and the item goes to `failed` once either runs out.
- **The host** decides a limit on many items or an account, such as a quota or who pays for a key. It refuses to start work or sends `stopped`.

A runner is one of two kinds:

- **An agent CLI in a workspace:** the agent works on files, and the host publishes them. This repository's is [one host's runner](github-host-runner.md#githubs-runner).
- **A model with tools:** the agent works only through the tools the host offers for the stage, such as an MCP server. A host that keeps its users' keys implements it itself, so that a key never leaves the host. Its agents usually cannot write tests, so such a host names what its review can see in the `workspace` input's `reviewSees` (protocol 1.8), and its plans ask for criteria the review can check from that, not for a test ([the prompt](engine-prompt.md#the-prompt)).

The engine never sees a secret, and each runner gets only its own provider's. A usage limit belongs to an account or a key: the item waits for the reset, and the sweep starts no item on that account until then.

**One result schema for each stage.** The protocol holds each stage's result schema: triage with the profile it chooses and its reason, the plan with its questions, split and no-change finding, the implement and fix result, and the review with its verdict, criteria (`met`, `unmet`, `unverifiable`), findings (`blocking`, `suggestion`), checklist answers and earlier findings' resolutions. Every runner returns these shapes.

## What a host decides

A host gives the engine its policies in its configuration. Each has a default, which `policies.schema.json` names, as the first column below does. These settings are not policies:

- **Start** is the host's: it sends `requested` when a person or its sweep starts an item, and calls `sweep` only when it starts items itself.
- **Checklist and profiles** are the `prompt` call's policies: `checklist` is the items the plan and the review answer, and `profiles` the profiles triage chooses from. The plan prompt also names the implement stage's time from `budgets` and the most parts it asks for from `splitParts`, which is 10 when the host sends none. `noChange` is the findings that show a plan or implement stage that no change is needed, which the engine refuses a plan or implement call without.
- **Evidence, words, workspace text and what only a person changes** are the host's own words for
  the prompts, which the engine reads in place of any host's own. It refuses a stage prompt without
  the words (`words`), and a `workspace` without its `text`. It refuses none for lack of evidence,
  and triage needs no workspace.

  The evidence is the evidence's name and description, each run's `since` text, the note on what its
  checks keep of result files, and why the host refused each required check. The words (`words`)
  name the work item, the change, where people write and read, the commands, the system and the mark
  before another item's id.

  The workspace's `text` says how the agent sees and edits the change, `locationForm` how it writes
  where a finding or conflict points, and `protected` names each thing an agent may not change. A
  result that names a protected thing waits for a person to make the change. [The
  prompt](engine-prompt.md#the-prompt) holds each.
- **`maxParallel` and `priority`** are the `sweep` call's policies: the most items that run at once, and the tags that go first. Neither is in `policies.schema.json`, so no state document keeps them.
- **Usage limits** are in the `runAgent` result's `limit` with its `reset`, which is null when the host does not resume, and in the `sweep` call's `limited`.

| Policy | Values | An application, for example |
| --- | --- | --- |
| Plan approval (`planApproval`) | `person`, `autoWhenClean` | `person`, always |
| Answers (`answers`) | `never`, `recommended`; the engine answers only with `autoWhenClean` | `never` |
| Review after failing checks (`reviewAfterFailingChecks`) | `always`, `onlyAfterPassing` | `onlyAfterPassing` |
| Accept (`accept`) | `person`, `autoWhenPassed` | `autoWhenPassed` only when the application and the request allow it, else the person who sent it |
| Fix rounds (`fixRounds`) | 0–10 | 3; the rounds a person requests or retries count nothing |
| When fix rounds run out (`whenRoundsRunOut`) | `person`, `failed` | `person`: the draft is ready with its open findings |
| Conflicts (`conflicts`, `conflictRounds`) | `person`, `resolve`, `redo`, by who accepted; the most rounds that resolve or redo, 1–10 | The agent's accept: `redo` on a new draft. A person's accept: the person asks to make it again |
| Budgets (`budgets`) | Tokens, seconds and model calls per stage; tokens and seconds per item | Tokens and time per request, model calls per stage |
| Retries (`retryWaits`) | Waits in minutes after a transient stop, at most 10, each 0–330 | The lease of a claimed request |
| Lost work (`lostWaits`) | Waits in minutes before lost agent work or checks start again, at most 10, each 0–330; a person after the last, or after one more start when its agent ran; a person's work waits for a person unless the host sends `startAgain` on the lost action (protocol 1.4), as an application does when its own lease on a session ended; work lost at a limit waits for its reset instead ([duties](engine-duties.md#events-and-actions-arrive-more-than-once)) | None |
| Agents (`agents`) | Agent, model and effort per stage, each a string or null; fallbacks stay the runner's | The model the request names |
| Splits (`splits`, `splitParts`, `splitDepth`) | Off or on, with the most parts, 1–10, and the depth, 1–10; the re-plan for fewer parts, no parts or repeated titles happens only with `autoWhenClean`, and a person's approval of a split that these rules refuse goes on as one change | On: the person approves the split |
| A parent's end (`parentEnd`) | `whenPartAccepted`, `person`: whether the parent ends once every part ended and one was completed, or a person decides (`splitIncomplete`); a host that leaves it out gets `whenPartAccepted` | `whenPartAccepted`: the parent ends when its parts end |
| Revised splits (`reviseSplits`) | Off or on: a writer's change to a split item that waits on its parts plans it again, with `splits` and `autoWhenClean` on, and the new plan adds, changes and drops its parts in one `createParts`, or waits for a person in `split` when it cannot. A split that a writer stated is never planned again, whatever this says ([Splits and time-outs](engine-splits.md#splits-and-time-outs)). A round's stored policies leave it out | Off |
| After a failure (`afterFailure`) | `person`, `replan`: whether an item that failed because its round was blocked with nothing to answer, or because its implement round failed on an error, with no change, is planned again after a person's comment or the end of an item that blocks it | `person` |

The engine decides which fix rounds count against `fixRounds`, as [Rounds and their count](engine-rounds.md#rounds-and-their-count) says.

**Someone else may do a stage.** `created` says who does each stage: the engine's runners, a
person, or an outside app that writes the plan and the change through the host. An item made
with its plan starts in `awaitingApproval`. A stage done outside ends with `actionFinished` for
the action the engine waits for, as a runner's would, under the host's rules of trust. The
engine always does the review, because `actors.review` takes only `engine`. So it also reviews
a change that it made itself. The engine keeps `actors` in the state document and decides
nothing by it.

## Hosts

Each host maps its platform onto the engine's words. The table says what a host gives for each, with an application as an example. [One host's page](github-host.md) maps a forge onto them.

| | What a host gives | An application, for example |
| --- | --- | --- |
| Work item | What a person asks work on, or a person's own change to review | A request that a person sends |
| Change | The proposed work, its version naming its content | A draft, its version its newest revision |
| Where the state lives | One place only the host writes | The request's row in the application's database |
| Events from | The host's events, commands and schedule | The application's routes, tools and workers |
| Runs actions in | Where an action is carried out | The application's worker |
| A run begins | `actionStarted` before any agent runs; the action runs only while the state still holds it | The worker, when it takes the action |
| Checks | The host's checks of the change | The application's own validation and tests |
| Accept | How the host publishes a change | The application's own accept of the draft |
| People who decide | `notify`: whom the host asks | The person who sent the request |
| Tells people | How the host tells them | A notification |
| Tags and group in the sweep | The tags that rank items, and their group | A request's team or release |
| Hold | A reason to leave an item alone | The application's own reason |
| Version | What names a change's content | The draft's newest revision |
| Observed conflict | The change no longer applies | The draft no longer applies to the latest release |
| Observed merge | The change was published outside the engine | The draft was published outside the engine |
| Observed as empty | The change differs from its base by nothing | The draft changes nothing any more |
| Observed as behind | The change is on an older base; left out when not | The draft was made on an older release |
| Observed as acceptable | The change would be accepted now; left out when not | The draft would be accepted now |
| Observes on | A move of the change's base, each sweep, an accept's report, a command | A change of the draft or the release; its worker, from time to time |
| A change closed unmerged | Not an observation: the host tells a person, who drops the item or asks for the work again | The draft was discarded: the requester is told, and drops it or asks again |
| Part | A work item filed for one step of a split | A request for one step of a split |
| Blocker | Work that the item waits for | A request that the item waits for |
| Trust | Whom the host lets ask for changes, by its own check | A person whom the application lets ask |
| Event ids | A stable id for each event, from its source's number and kind, never a text | The delivery's id with the kind, such as `<delivery>:<kind>` |
| Cursor | Where the host has taken events up to | A column beside the request's state |
| State size | The state document as one text within [its bound](engine.md#the-state-document) | A text field that holds the whole document |
| State for `prompt` | The state document, passed on with each call | The request's state row |
| Stopped | A `stopped` event: an agent the host may not run, or work its rules stop | A refused key, or a disabled person |
| Session limit | The seconds one session may run | The runner's own limit |
| Runner | What runs an agent for a stage | A model with tools that the application runs itself, so that no key leaves it |
| One event at a time | Each event of an item is handled in turn | The request's row, locked while its event is handled |
| One writer of the state | Only the current event's handler writes the state, which stands for a compare-and-set | The same row lock |

[`tests/apphost.py`](../tests/apphost.py) is the example of an application host. It reaches the
engine only over HTTP, stores each request's state in a row and carries out only pending actions.
[`tests/test_apphost.py`](../tests/test_apphost.py) plays it against `nexkit-engine serve`. The host keeps
a clock that sends `tick` when a wait's time comes, makes parts that each start once every part they
need has closed, and carries out every action kind, which a test checks. It also keeps each prompt
it gets: the plan, implement, fix and review prompts of one request are kept as goldens in
`tests/app-prompts/`, as [Testing](testing.md#which-check-covers-what) says.
