# The engine

This page is for people who build a host for NexKit's engine or change the engine. After reading it, you know what the engine decides, how a host runs it and stores its state, and how to check either against the conformance suite.

The engine decides what happens to a piece of work. Hosts store the work, carry out what the engine decides and show it to people.
[Hosts](engine-hosts.md#hosts) maps each host onto the engine's words. An application can be a
host too: one where a person asks an agent to change something the application holds, such as
its own configuration, and the work lives in the application's database. Other hosts, and other
agents, can follow without a change to the engine.

## Words

These are the engine's words for what every host has, so a rule reads the same for a forge and
for an application.

- **Work item:** one piece of work, such as a ticket in a tracker or a request in an application.
- **Change:** what the work item changes, such as a set of commits or a draft. It has an id and a
  version, such as a commit or a draft's revision, which moves each time the change does.
- **Stage:** what an agent session is for: triage, plan, implement, fix or review.
- **Action:** one thing the engine asks the host to do, such as running an agent or the checks.
- **Round:** an implement or fix stage with the checks and the review that follow it.

## The parts

A host author writes the host part, and may bring a runner of its own. The table says where each
part lives, so a host author knows what to write and what to take from this repository.

| Part | What it is | Where it lives |
| --- | --- | --- |
| Engine | The loop's decisions, as pure functions | This repository, in Python |
| Protocol | The events, actions, results and state document, as versioned JSON Schema | This repository, in `nexkit/protocol/` |
| Host | Stores the work and its state, sends events, carries out actions, tells people | Its own code, in its own language |
| Runner | Runs one agent session for one stage | This repository for agent CLIs; a host may bring its own |
| Conformance suite | Events and the actions and state they must give | This repository; each release attaches it as `nexkit-engine-conformance-<version>.json` |

A host never imports the engine's code. It runs the engine as a program, `nexkit-engine <call>`,
that reads one JSON request on standard input and writes one JSON answer, or runs
`nexkit-engine serve` beside it, which answers the same requests over HTTP. A host in any
language can therefore run it, and [D12](decisions/d12-a-host-runs-the-engine-as-a-program-or-over-http.md) gives the reasons.

- **Over HTTP**, `POST /<call>` takes the request as its body and answers with the same JSON
  text as standard input: status `200`, or `400` when the engine refuses the request. `serve`
  answers each request on its own and keeps nothing between them. It listens on `127.0.0.1:8080`
  unless `--host` and `--port` say otherwise. [When `serve` refuses a
  request](#when-serve-refuses-a-request) gives what else it reads and refuses.
- **Only for its host.** `serve` asks no one who they are, and does not limit how many clients
  connect or how slowly they send. Put it where only its host reaches it, such as the host's
  own machine or a private network beside it.
- **The image.** Each release publishes `ghcr.io/phuongnse/nexkit-engine:<version>`, built from the
  release's commit on `main`. It runs `serve` on port 8080 of the container. Its base is a Python
  image pinned by digest; every week a proposed change sets the digest its tag names now, when that
  moved, so the image takes the base's security fixes. A release never replaces an image: one whose
  version is already in the registry fails before it pushes.

  Each image carries an attestation of its build provenance, so a host can check the commit and
  workflow that built it with `gh attestation verify oci://ghcr.io/phuongnse/nexkit-engine:<version>
  --repo phuongnse/nexkit`. Every proposed change, push to `main` and release builds the image and
  plays the whole [conformance suite](#conformance) against it over HTTP; an answer that differs
  fails the build, so no such image is published.

## The engine

The engine answers three calls, each a pure function, and `describe`, which says which version
of the protocol it speaks (see [versions](#versions)):

- **`step(state, event) -> (state, actions)`** decides what happens to one work item. When a request
  or a conflict starts nothing, the answer says [why](engine-events.md#why-the-engine-starts-nothing).
  A fix run's `setup` stop on a head behind its base that starts no branch update also says
  [why](engine-events.md#why-the-engine-starts-no-branch-update).
- **`prompt(state, stage, inputs, policies, texts) -> (text, shortened, notRead, files)`** writes
  the prompt of a stage from the texts the host fetched for it, so the prompts and their rules
  stay in the engine while the host does the reading.
- **`sweep(items, running, limited, policies) -> (starts, waits)`** chooses which waiting work
  items start, and in what order.

All three read no network and no clock. Their only files are the engine's own package files: the
prompt templates and the protocol's schemas, which each request is checked against. The time is a
field of each event. They hold no secret and never see one.

The policies of the host come with every call, as the host's configuration reads at that moment.
The state keeps the policies that a running round started with, except `lostWaits`, `budgets` and
`agents`, which apply as the host gives them at each step. A round never keeps `parentEnd` or
`reviseSplits`, because only a split parent reads them and a parent is never in a round.

The states of a work item are in [the states of a work item](engine-states.md), and the events
and actions that move it between them are in [events and actions](engine-events.md). The runners,
the policies a host decides and the hosts are in [runners, policies and hosts](engine-hosts.md).

Every decision of the loop is the engine's: plans, questions and answers, splits, approval, fix and diagnosis rounds and how they are counted, the review's rules, budgets, retries after a transient stop, usage limits, holds, waits, and when a person is needed. A host only observes and carries out.

How a host fetches a stage's inputs, and what `prompt` reads and answers, are in [the prompt call](engine-prompt.md#the-prompt). How a host sends events and carries out actions that arrive more than once is in [a host's duties](engine-duties.md#events-and-actions-arrive-more-than-once).

### The state document

- **The host owns it.** The state document is versioned JSON that the host stores where its work
  lives and passes back with each call. The engine keeps nothing between calls, so a host
  restarts, scales and fails over without the engine.
- **It has a revision.** Each answer that changes the state raises the revision by one, and the
  host stores it only if the revision it read is still the stored one, as a compare-and-set, and a
  host whose write loses tries again as [a host's duties](engine-duties.md#events-and-actions-arrive-more-than-once)
  say. An answer that changes nothing, such as to a duplicate result, says so and gives the state
  back as it came, with no actions, so the host writes nothing.
- **It holds decisions and the history that the prompts show, not other prose.** The state keeps
  what the engine decides from: the state name, the change, questions, criteria and checklist
  outcomes, findings in short, failure signatures, counts, and the tokens and time its agents spent.

  It also keeps the history that the next fix and review prompts show: the latest fix rounds'
  records, each with its number, who started it, whether it diagnosed, its note, the agent's summary
  and cause, and the checks that still failed after it with their failure signatures, and the last
  review's round, version, verdict and findings with severity, location and body. Its findings are
  the newest review's and the previous ones it marked still open, which have no location. A
  finding stays until a review resolves it.

  A location is the host's own text for where a finding points, which the agent writes in the form
  that `locationForm` gives. The engine keeps it as it came, clipped, without reading it, and shows
  it to the next fix and review prompts, or shows "general" when it is empty. The question that the
  engine asks for an open conflict of a fix round starts with the conflict's location, clipped, in
  backticks.

  The engine records a fix round when its agent returns a result that is not blocked, and the checks
  after it complete the record. A round under way keeps who started it, whether it diagnoses and its
  note until then (`rounds.fixRound`). Other long texts, such as a plan's prose, check output, a
  discussion and evidence, stay with the host as texts that the state names, and reach the engine
  only in `prompt`.
- **It has a size.** The protocol sets the largest state document: 48,000 bytes as JSON in UTF-8
  with its keys sorted and no spaces, so that its base64 fits a text field of 65,536 characters.
  What results and events bring is bounded as it comes in.

  Each list keeps at most as many items as `maxItems` in its schema says: 10 questions of 6 options
  each, 20 protected paths, 10 split parts, each needing only earlier parts, 30 findings with the
  blocking ones first, 30 failure signatures, 300 failing checks, each kept as a 12-digit digest of
  its name and signature, 150 checks that repeated, and 50 criteria and 50 checklist answers with
  those a decision reads first. A split of more parts keeps none of them, only how many it named, so
  a split is never filed cut.

  Each text is clipped to what a person needs to read: a question at 1,500 characters, an option at
  500, the item's title and a part's at 256, a path at 300, a finding at 300, a finding's location
  at 300, a reason for a person at 1,000 and a check's name at 40, enough to compare failures by.

  The history is clipped as the prompts clip it: a note at 2,000 characters, a summary at 4,000, a
  cause at 2,000, a finding's body at 1,500 and the failure signature of a fix record at 200. The
  state keeps the latest 5 fix records, each with at most 30 failing checks, and the last review's
  30 findings, the new ones then the ones still open, in the reviewer's order, or the blocking ones
  first when there are more, with how many were left out. A long failure signature is kept as its hash, never cut, because rounds
  compare signatures.

  When a document would still pass the limit, the engine shortens texts that a person reads in full
  where the host keeps them, each to the most that fits, in this order: the suggestions and then the
  blocking findings, the questions and their options, the protected paths, the attention's text, and
  the names of repeated checks past the 10 that a diagnosis round looks into, which only the host
  keeps for people.

  Only then does it shorten the history: the last review's suggestions and then its blocking
  findings, the fix records' notes, summaries and causes and the note of the round under way, the
  check names, failure signatures and conflicting files of the fix records, and the locations of the
  last review's findings.

  If the document still does not fit, the oldest fix records leave out the checks that still failed
  after them, which a prompt then shows as unknown. It never shortens a count, a status, an id, a
  title or a signature, which decisions read, and a host that builds a first document keeps it the
  same way. The engine never answers a state that its own schema refuses, such as an outbox past its
  `maxItems` when a host never reports its actions: it refuses that event instead.
- **It is the truth.** A host may keep columns or markers that copy parts of it, for its own
  lists and pages, written in the same transaction, but the engine reads only the document.

## The sweep

Waits, holds and *blocked by* links live in each item's state, so `step` decides whether an item may
start. `sweep` only chooses among the items that may: it orders them by priority, group, wave and
age, applies how many items run at once and which accounts are at a usage limit, and answers the
items to start. The host sends each a `requested` event of the kind `start`.

`step` takes it only for an item that waits to start, with no blocker wait, and that does not only
review a person's change. In `new` with no hold, the start begins a plan. In a later state that is
not final, with nothing else holding its work back (a hold, attention, another wait or running
work), it drops the start wait and resumes that state's work. Every other start changes nothing, so
a late or repeated start is harmless.

A host that starts each item when it is made, as an application may, needs no sweep, but still sends
`blockerClosed` when a part's earlier part ends, and still observes every open change from time to
time.

The `sweep` call trusts its items. The host lists, oldest first, only the items that may start, and
gives each its `tags`, the rank of its group in the host's order (`group`, none when it has no
group), its wave within the group, whether other changes wait for it (`awaited`) and its account.

The call refuses only a request that breaks its schema or names one item twice. It orders the items
by the first of the `priority` tags that an item has, then by group with no group last, then by wave
among items of the same group, then by the order the host listed them in. An item with no group
ignores its wave.

Starts stay within `maxParallel`, counting the items that already run. Each start takes a place. An
`awaited` item starts even when the limit is reached, and its start is flagged `beyondLimit`. An
item on an account in `limited` never starts, takes no place, and waits even when it is awaited.
Each item that does not start gets a wait: `for` is `place` or `usageLimit`, and `running` is how
many items ran at that point, those that already ran and the starts before it. A host shows that
count as its own words say, such as "4 items are in progress".

## Conformance

`tests/conformance/` holds cases: a state, events in order, and the actions and state each must
give. Each case is a decision of the engine. What one host does on its own, which the engine does not decide, is tested by that host and has no case.

`tests/conformance/sweeps/` holds the cases of the `sweep` call: the items, the running count, the
limited accounts and the policies, and the exact starts and waits. A test sends each to
`nexkit-engine sweep` on standard input and to `POST /sweep`, and checks that both give the same
text, which fits the answer's schema.

A case may start from an example state of the protocol. After every call, the suite checks the
answer against the protocol, that the same request gives the same answer, and the outbox: every
action of the answer is pending, and an action leaves `pending` only with its result, its cancel or
its loss.

It also checks NexKit's rule: every item that is not final has an action that works on it
(`runAgent`, `runChecks`, `publish`, `accept`, `createParts`, `replaceChange`, `updateChange` or
`wait`), a wait, a hold or attention. The suite also checks that a fix round waits to be issued
(`rounds.due`) only in `fixing`.

The [random walker](testing.md#which-check-covers-what) checks that a round counts only when its
agent ran to its end or published. Its `give-back` and `counts` invariants check that rule and the
engine's other rules of rounds. A state keeps a round's questions only while they wait for answers:
in `awaitingApproval`, with attention naming them.

Across the cases, every transition of the [states table](engine-states.md#states) is played, no case
makes one that that table does not name for its policies and for whether the item had a change, and
an item is dropped from every state that is not final. The cases also play what the protocol's
schemas define, read from them: every value of each policy, every kind of event and action, and
every reason code of the `step` answer. The engine passes the suite here, and each host runs it
through its own adapter. A new rule of the engine comes with a case.

The cases are short forms that only the test runner reads. `python3 scripts/conformance.py build
OUT` writes the cases of both folders as one JSON file that anyone can read. It names the protocol's
version and NexKit's version. Each case has its name and its requests in order. A sweep case's name
starts with `sweeps/`. Each request is whole and comes with the exact text of the engine's answer, a
refusal's included. The file fits `nexkit/protocol/v1/conformance.schema.json`.

It is not committed, because it is large and carries NexKit's version. Build it when you need it, or
take the suite of the version you pin: each release attaches the file that its image passed as
`nexkit-engine-conformance-<version>.json`, which `gh release download v<version> --repo
phuongnse/nexkit --pattern 'nexkit-engine-conformance-*'` fetches.

`python3 scripts/conformance.py check FILE` plays a file against an engine. With `--url URL` it
sends each request to `POST URL/<call>`, as `nexkit-engine serve` answers. With `--program COMMAND`
it runs `COMMAND <call>` and writes the request on its standard input, as `nexkit-engine` reads it.
It prints each answer that differs from the file's, naming the case and the request's number, and
exits 1.

An answer differs when its text is not the file's, or when its status is not 200 or 0 for an answer
and 400 or 1 for a refusal. It exits 0 when every answer matches. A file that does not fit
`nexkit/protocol/v1/conformance.schema.json` makes `check` print its problems and exit 2, without
sending any request.

An engine written again in another language passes when it gives the same answers: the same text for
each request, refusals included, word for word. A host takes the requests as the inputs of its
adapter's tests and the answers as what its adapter carries out.

## Versions

- **Integers carry no fraction.** A field the protocol types as an integer refuses `60.0`, though
  JSON Schema 2020-12 takes it as one: the engine and NexKit count and index with these values,
  and so does every check of `schema.problems`, the agents' results included.
- **Two versions.** The protocol has a version, and the state document has a schema version of its
  own. Every change to the state document raises its schema version
  ([D18](decisions/d18-every-change-to-the-state-document-raises-its-schema-version.md)).

  The change that raises it adds a step, which the engine runs before it checks the request, and
  keeps the old schema, which a host checks a stored document of that version against.

  The state document is at schema version 9. Version 2 adds the optional `waitingChange`,
  version 3 adds the optional `requirementsChanged`, version 4 adds the optional `reviseSplits`
  under `policies`, version 5 (protocol 1.10) adds the optional `cause` under `attention`,
  version 6 (protocol 1.10) adds `githubLimit` to `waits[].for`, version 7 (protocol 1.10)
  adds the optional `toCount` and `conflictRound` under `rounds` and version 8 (protocol 1.10)
  adds `closeRefused` to `attention.cause` and version 9 adds the optional `partsStated`. A valid
  version 1 to 7 document is a version 8 one apart from its version.

  The engine sets `partsStated` when it takes a split that a writer stated. The step from 8 to 9 changes data: it sets it on a document that waits in `split` on
  its parts with none being filed, since an older document cannot say who made its split and a
  split taken as stated is never planned again. Any other document gets no flag.

  The earlier schemas are kept as
  `nexkit/protocol/v1/state.1.json`, `state.2.json`, `state.3.json`, `state.4.json`, `state.5.json`,
  `state.6.json`, `state.7.json` and `state.8.json`, and the step is `protocol.current_state`: it checks a document against its
  own schema and raises it one version at a time.

  The engine runs the step on the state of a `step` or `prompt` request, and NexKit's host when it
  reads a stored state comment. A document that breaks its own schema, such as a version 1 one that
  holds `waitingChange`, a version 2 one that holds `requirementsChanged`, a version 3 one whose
  policies hold `reviseSplits`, a version 4 one whose attention holds `cause`, a version 5 one
  that holds a `githubLimit` wait, a version 6 one whose rounds hold `toCount` or `conflictRound`,
  a version 7 one with cause `closeRefused` or a version 8 one with `partsStated`, is refused.

  The engine and a host check any other document against the current schema, so a document of a
  version that no step leads from, a later one included, is refused and an engine rolled back never
  guesses. A host that stores a document the schema refuses stops the item for a person and never
  builds its state again.

  `tests/golden/state/v<N>/` holds a stored document for every state of each schema version, and a
  test steps each one with a `tick`: the engine must read it and answer at the current version.

  The freeze check (next bullets) compares `state.schema.json` with the copy in
  `tests/golden/protocol/` only when its state schema version has not gone up since that copy. A
  change that raises the version leaves the state schema out of the check until a release writes
  the copy again. The golden documents' test holds the rule in the meantime, and a change that
  keeps the state schema version but breaks no golden is the review's to catch.
- **Major and minor.** Every message carries the protocol's major version, `"protocol": 1`.
  The release of NexKit 7.0 freezes it as 1.0. From 1.0 on, each additive change raises the
  minor version, and every field it adds carries `"x-since": "1.<minor>"` in its schema; a new
  value of a field is a new major version, below.
  `protocol.MINOR` in `nexkit/protocol/` is the one place the minor version lives, and `load`
  leaves `x-since` out, as it does `$comment`.
- **A test holds each released minor version.** `scripts/protocol_freeze.py` writes the schemas to
  `tests/golden/protocol/`: in the release of 7.0, and in each release that raises the minor
  version. Whenever that folder holds a copy, a test compares the tree with it.

  It allows a new optional property whose `x-since` is above the copy's minor version, and a changed
  `$comment`. It refuses every other change, a changed `description` or `default` included: a
  removed or renamed property, a new required one, a changed type, enum, `const` or limit, and a new
  or removed schema file, such as an event or action kind. `state.schema.json` instead needs a new
  state schema version. The script refuses to replace a copy that the tree breaks.
- **A host asks which version it talks to.** The `describe` call carries the major version the
  host speaks, and answers the protocol's major and minor version, the engine's own version and
  the calls it answers; an engine that does not serve that major version answers an error. A host
  calls it and refuses an engine whose minor version is below what the host needs.
- **A new optional field is a minor change.** Every reader ignores a field it does not know, so
  the schemas of events, actions, results, calls and policies leave out
  `additionalProperties: false`, and an engine or host that is older takes a message with a new
  field. Such a field must be one that a reader that ignores it still acts on correctly.
- **Anything a reader must act on is a new major version** of the protocol: a new action or event
  kind, because a reader cannot act on one it does not know, a new value of a field, a new
  required field, or a field whose absence changes what a reader does. A host refuses an answer
  with an action it does not know, and the engine's error names it. When version 2 comes, the
  engine still serves version 1 for one more NexKit major release, so hosts move on their own
  time.
- **The state document is closed.** Only the engine writes it, so its schema refuses a field it
  does not name, its copy of the policies included, and a new field is a new schema
  version of the state document. The one part that stays open is `pending`: each entry is an action as the
  engine answered it, so it follows the action's schema, and a new optional field of an action
  is the protocol's change, not the state's.
- **A host's first state document is the host's to build.** A host that had a loop of its own builds each open item's document from its records, within the protocol's schema and size (see [the state document](#the-state-document)). The engine then moves the item on from it as from any other.

## When `serve` refuses a request

This section gives what `serve` and the program read and refuse of a request, and how each refusal answers.

Both read the request as UTF-8 and refuse one that nests deeper than 64 arrays and objects. An error
answer names at most 20 ways in which a request breaks the protocol. On `SIGTERM` it exits at once:
a request in flight gets no answer, and its host sends it again, which the engine allows since it
keeps no state and answers a request the same each time.

`serve` refuses a body over the limit of its call, `MAX_BODY` or for `prompt` the larger
`MAX_BODIES`, without one `Content-Length` (zeros before its number do not count) or that stops
coming, a method other than `POST`, a call it does not know and a request that HTTP does not allow.

A host whose `prompt` request is over its limit sends the same request to `nexkit-engine prompt` on
standard input, which has no limit and answers it the same. Such a request holds only the input
kinds `runAgent` names, with diffs and outputs cut, so only whole texts and many comments make it
large. Each refusal is an error answer (`calls/error.schema.json`) with its own status.

## Why

The same loop runs wherever an agent changes something for a person: a plan the person can
read, the change, the checks, an independent review, fix rounds and an accept that a person or
a policy decides. A forge runs that loop on its work items and their changes. An application runs
it on a request and a draft of what the application holds, with no repository and no CI service.
Writing the loop twice gives two loops that drift apart, so each fix and each lesson has to be
made twice.

The engine holds the loop once. A host decides only where the work lives and how each step is
carried out.

The reasons for this split are in [D20](decisions/d20-the-engine-makes-every-decision-about-a-work-item-and-a-host-only-reports-and-carries-out.md). Why
the engine and its protocol assume no host and no kind of change, so that a change may be files
or records, is in [D16](decisions/d16-the-engine-assumes-no-host-and-no-kind-of-change.md).
