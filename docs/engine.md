# The engine

This page is for whoever writes a host for NexKit's engine, or runs the engine beside one. After
reading it, you know what the engine decides, what a host must do, and how to check either against
the conformance suite.

NexKit 7 splits NexKit into an **engine** that decides what happens to a piece of work, and
**hosts** that store the work, carry out what the engine decides and show it to people.
[Hosts](engine-hosts.md#hosts) maps each host onto the engine's words. An application can be a
host too: one where a person asks an agent to change something the application holds, such as
its own configuration, and the work lives in the application's database. Other forges, and other
agents, can follow without a change to the engine.

## Why

The same loop runs wherever an agent changes something for a person: a plan the person can
read, the change, the checks, an independent review, fix rounds and an accept that a person or
a policy decides. A forge runs that loop on its work items and their changes. An application runs
it on a request and a draft of what the application holds, with no repository and no CI service.
Writing the loop twice gives two loops that drift apart, so each fix and each lesson has to be
made twice.

The engine holds the loop once. A host decides only where the work lives and how each step is
carried out.

The reasons for this split are in [D10](decisions/d10-an-engine-decides-hosts-carry-out.md). Why
the engine and its protocol assume no host and no kind of change, so that a change may be files
or records, is in [D16](decisions/d16-the-engine-assumes-no-host-and-no-kind-of-change.md).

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
language can therefore run it, and the engine could be written again in another language
without a change to any host, as long as the conformance suite passes.
[D12](decisions/d12-a-host-runs-the-engine-as-a-program-or-over-http.md) gives the reasons.

- **Over HTTP**, `POST /<call>` takes the request as its body and answers with the same JSON
  text as standard input: status `200`, or `400` when the engine refuses the request. Both read
  the request as UTF-8 and refuse one that nests deeper than 64 arrays and objects. An error
  answer names at most 20 ways in which a request breaks the protocol. `serve` answers each
  request on its own and keeps nothing between them. On `SIGTERM` it exits at once: a request
  in flight gets no answer, and its host sends it again, which the engine allows since it keeps
  no state and answers a request the same each time. It refuses a body over the limit of its
  call, `MAX_BODY` or for `prompt` the larger `MAX_BODIES`, without one `Content-Length` (zeros
  before its number do not count) or that stops coming, a method other than `POST`, a call it
  does not know and a request that HTTP does not allow. A host whose `prompt` request is over its
  limit sends the same request to `nexkit-engine prompt` on standard input, which has no limit
  and answers it the same. Such a request holds only the input kinds `runAgent` names, with
  diffs and outputs cut, so only whole texts and many comments make it large. Each refusal is an
  error answer (`calls/error.schema.json`) with its own status. It listens on `127.0.0.1:8080`
  unless `--host` and `--port` say otherwise.
- **Only for its host.** `serve` asks no one who they are, and does not limit how many clients
  connect or how slowly they send. Put it where only its host reaches it, such as the host's
  own machine or a private network beside it.
- **The image.** Each release publishes `ghcr.io/phuongnse/nexkit-engine:<version>`, built from
  the release's commit on `main`. It runs `serve` on port 8080 of the container. Its base is a
  Python image pinned by digest; every week a proposed change sets the digest its tag names now, when that moved, so the image takes the base's security fixes. A release never
  replaces an image: one whose version is already in the registry fails before it pushes.
  Each image carries an attestation of its build provenance, so a host can check the commit
  and workflow that built it with
  `gh attestation verify oci://ghcr.io/phuongnse/nexkit-engine:<version> --repo phuongnse/nexkit`.
  Every proposed change, push to `main` and release builds the image and plays the whole
  [conformance suite](#conformance) against it over HTTP; an answer that differs fails the build,
  so no such image is published.

## The engine

The engine answers three calls, each a pure function, and `describe`, which says which version
of the protocol it speaks (see [versions](#versions)):

- **`step(state, event) -> (state, actions)`** decides what happens to one work item.
- **`prompt(state, stage, inputs, policies, texts) -> (text, shortened, notRead, files)`** writes
  the prompt of a stage from the texts the host fetched for it, so the prompts and their rules
  stay in the engine while the host does the reading.
- **`sweep(items, running, limited, policies) -> (starts, waits)`** chooses which waiting work
  items start, and in what order.

All three read no network and no clock. Their only files are the engine's own package files: the
prompt templates and the protocol's schemas, which each request is checked against. The time is a
field of each event. They hold no secret and never see one. The policies of the host come with
every call, as the host's configuration reads at that moment, and the state keeps the ones that a
running round started with, but `lostWaits`, `budgets` and `agents`, which apply as the host gives
them at each step.

The states of a work item, and the events and actions that move it between them, are in [states,
events and actions](engine-states.md). The runners, the policies a host decides and the hosts are in
[runners, policies and hosts](engine-hosts.md).

### The prompt

`runAgent` names the inputs its stage reads, by kind, and the host fetches each before it calls
`prompt`:

| Input | What the host fetched |
| --- | --- |
| `item` | The work item's title and text, its change, whether it is a person's change reviewed as its own item, and what the change did outside the plan |
| `discussion` | The comments on the item and on its change, oldest first, each a person's comment, a note on a command or the answers a policy gave, and what people said on the change's version: their reviews and their comments on a line. The host leaves out what nobody it trusts wrote |
| `notes` | The note of the request that started the stage |
| `plan`, `previousPlan` | The approved plan; for a new plan, the latest one, where it falls in the discussion and the profile it used |
| `checks` | The checks' results, with the end of each output, the required checks that refused an accept, each with the host's words for why it refused and what the check is, and the checks a diagnosis round looks into, each with the failure it repeated |
| `linked` | The texts the item links to, the items it was split from with their discussions, and each link not read, with why in the host's words. The host bounds how many it lists |
| `evidence` | What the host kept of the runs the item names, with the host's own description: its `name` for the heading ("the CI runs") and a paragraph on where the files are and what they hold, each run's files, what is missing from it and its `since` text, which says whether a newer run passed, and the most bytes the host keeps; and the result files of failing checks, with the host's note on how much its checks keep of them. The engine writes no word about the kind of evidence |
| `parts` | The earlier parts of the same split that a part relies on |
| `diff` | The change against its base, its `since` the last review (null when the host cannot show it), the merge of the base that the newest fix record made, and the files a merge conflicted in. A fix round's `merging` holds the base's `version` that it merges in and the files |
| `workspace` | The checks the agent can run, what only a person changes (`protected`), and the host's texts on how the agent sees and edits the change |

- **The host's words.** The call's `words` object names, as the host's people see them, what the
  prompts say in place of one host's own: `item`, the work item in a sentence ("request R-42");
  `itemHeading`, the item as a heading ("Request R-42"); `itemKind` and `itemKinds`, the noun in
  the rules and its plural ("request", "requests"); `change`, the change with its id ("draft 3"),
  "" when the item has none; `changeKind` ("draft"); `source`, where people wrote the texts, and
  `readers`, where they read the agent's text ("in the app"); `approve` and `fixRound`, the words
  that approve a plan and ask for a fix round; `commands`, the commands people write on the
  item, with their noun; `systemName`, the name the agents know the system that runs their work
  by ("Ledger"), used at the start of a sentence and before 's; and `idMark`, what the host
  writes before another item's id ("" for a bare id such as `r4`); and `projectKind`, the noun
  for the project the change belongs to, after "the" or "this" ("application"). Each is a string of at most 200 characters, and every field is
  required. The engine refuses a stage's prompt without `words` and names the missing field, as
  in `request.words is missing`; a call with `unfit` needs none. The words sit outside the
  `<untrusted>` tags, as the host's own text, so a host builds them only from its own fixed text
  and ids, never from what people wrote. The engine breaks `item` and `changeKind` at their last
  space where a template breaks a line inside them, so a host's prompts keep the line breaks
  they had. [A host's own page](github-host.md#policies-and-settings) gives its words.
- **What only a person changes.** The `workspace` input's `protected` is a list of the host's own
  text, one string for each thing an agent may not change, such as a path or a record. The
  plan, implement and fix prompts list them, and the engine keeps them without reading them. A
  plan, implement or fix result names what the change needs of them `protected`, a list of the
  same kind. When a plan holds one, is not too large and finds that a change is needed, or when
  a blocked implement or fix round holds one, the item waits for a person to make the change by
  hand. The state document keeps a plan's list in `plan.protected`. The engine refuses a `workspace` without `protected` and names the missing
  field.
- **The host's workspace text.** The `workspace` input's `text` object holds the host's own
  sentences on how the agent sees and edits the change. Each replaces one span of a line in the
  plan, implement, fix and review prompts, a review of a person's change included, and in the
  sections about a merge of the base and the round before. `location`, where the agent works
  ("working through the application's tools on request R-12"); `reviewLocation`, what the review
  sees ("The review sees draft 3 as it is now."); `candidate`, the version the checks ran on
  ("the candidate draft"); `instructions`, where the project's instructions are ("(the
  application's style notes)"); `saving`, the rule on how the agent's edits are kept, a whole
  sentence; `leftovers`, the rule on what the agent leaves behind, a whole sentence;
  `summaryUse`, what the agent's summary becomes ("the draft's note"); `checksOn`, where the
  checks ran ("run on this exact draft"); `diffHeading`, the heading of the diff ("Changes
  against"); `pipeline`, what runs the checks ("the application's validation rules");
  `pipelineFiles` and `pipelineFile`, what a person's change to it touches, in the plural and
  with an article ("validation rules", "a validation rule"); `protectedExample`, an example of
  what `protected` lists; `protectedKind` and `protectedKinds`, the noun for one thing only a
  person changes and its plural ("setting", "settings"), where the engine puts "a" or "an"
  before the noun itself; and `personChange`, where a person's change is ("in this draft"). The fix
  stage reads the same `instructions`, `saving`, `leftovers` and `summaryUse`, and these:
  `fixLocation`, where the fix agent works, which ends before the change's name ("working
  through the application's tools on"); `earlierWork`, a sentence that the change already holds
  earlier work ("The draft already holds earlier edits."); `mergeRule`, the rule against merging
  by hand, a whole sentence; `versionKind` ("version") and `baseKind` ("published request"), the
  nouns for one version of the change and for what it is merged with, which the fix prompt, the
  merge sections, the review's previous round and the plan and implement prompts' description of
  `no_change` use ("version 3a4b5c6", "merged the published
  request"); `mergeInto` ("into the draft, without saving it"), `lastMerged` ("this draft last
  took it in") and `mergeUndo` ("do not discard or publish it."), how the base was merged, when
  it last reached the change and how the agent leaves a merge in place; `sideHistory`, how the
  agent sees what each side changed in a conflicted file, a whole sentence; `sideNote`, a
  sentence that a side's note is not an answer; `conflictRule`, the rule on what a resolved
  conflict leaves, a whole sentence ("Leave each conflicted field with one value."); `otherVersions`, a sentence for a review after no
  fix round ("Any later versions were saved without a fix round."); `workspaceName`, where
  the agent reads the change, which the engine's notes name when a version or a diff is not
  there ("this draft's history"); and `locationForm`, how the agent writes where a review finding
  or an open conflict of a fix round points, after "`location` is" in the review and fix prompts ("the record and its field, such as `form
  Customer › field Phone`, or an empty string when it is about no record"). Each is a string of at most 500 characters, and every field is
  required in every call with a `workspace`. A text holds no line break, except `mergeRule`, `conflictRule`
  and `sideHistory`: each is one sentence that a template wraps over two lines, and a host whose
  text spans lines indents each further line by two spaces, as the bullet it sits in does. The
  engine refuses a call whose `workspace` has no `text`, or lacks one of its texts, and names the
  missing field, as in `request.inputs.workspace.text.location is missing`. The texts sit outside
  the `<untrusted>` tags, as the host's own text, so a host builds them only from its own fixed
  text, never from what people wrote. [A host's own page](github-host.md#policies-and-settings) gives its texts.
  The engine does not read a version: the prompts show it whole, or its first `versionLength`
  characters when the `workspace` gives that optional number (7 for a commit), and a host whose
  versions are not commits gets the diff since the last review and the merge sections as it
  sends them.
- **What a stage needs.** Every stage needs `item`, and every stage but triage `workspace`.
  Implement, fix and review need `plan`, which is null when the item has none, and fix and review
  need `diff`. The engine refuses a call without them.
- **Earlier rounds come from the state.** The fix and review prompts read the fix records and the
  last review from the request's `state`, and a request without one shows none. The newest fix
  record is the round a review follows, and `diff.merged` holds the merge of the base that it made.
  The fix prompt shows the last review's blocking findings only when that review read the change's
  current version, `change.version`. A host that does not keep the state builds one for each call from what it stores.
- **Limits.** The engine applies them: how much of each text and block a prompt keeps, how many
  comments, and in what order. A text that a prompt keeps only the start of, or leaves out, goes
  whole to a file in the folder that `texts` names, an absolute path outside the working tree,
  POSIX or Windows, where the agent reads it. The engine names the file of an item or a linked
  change from the host's noun for it (`itemKind`, or `changeKind` for a change) and its id, such
  as `request-12.md`. A comment keeps its own name, such as `comment-4.md`. It adds a short hash when
  the name holds a character a file name cannot, such as the space in a noun like "pull
  request", so two names never share a file. So the texts come whole, but a diff and a check's output come cut to what
  a prompt shows of them, and the schema refuses more.
- **The answer** holds the prompt, the texts it shortened or left out, the links it lists as not
  read, and the files with their texts, which the host writes before the agent runs. A host
  that writes them first checks that each path is inside its `texts` folder, and writes none
  when one is not.
- **Policies.** Beside the host's policies, the call reads its own, as its schema names
  them: `checklist`, the items the plan and the review answer; `noChange`, the findings that
  show a plan or implement stage that no change is needed, one to five texts, each with its own
  line breaks, under a bullet that the engine writes and, for the implement stage, after a count
  that it writes ("Two findings count"); and `profiles`, the profiles triage chooses from, each
  with its `when` as a string. A plan needs `budgets.implement.seconds` as an integer, from the
  protocol's `budgets` policy, and the engine refuses one without it. It also refuses a plan or
  implement call without `noChange`, as in `request.policies.noChange is missing`.
- **A result that did not fit.** With `unfit`, why a session's result did not fit its schema, the
  call writes the prompt that asks the same session for its result alone.

Every decision of the loop is the engine's: plans, questions and answers, splits, approval, fix and diagnosis rounds and how they are counted, the review's rules, budgets, retries after a transient stop, usage limits, holds, waits, and when a person is needed. A host only observes and carries out.

### The state document

- **The host owns it.** The state document is versioned JSON that the host stores where its work
  lives and passes back with each call. The engine keeps nothing between calls, so a host
  restarts, scales and fails over without the engine.
- **It has a revision.** Each answer that changes the state raises the revision by one, and the
  host stores it only if the revision it read is still the stored one, as a compare-and-set, and a
  host whose write loses tries again as [a host's duties](#events-and-actions-arrive-more-than-once)
  say. An answer that changes nothing, such as to a duplicate result, says so and gives the state
  back as it came, with no actions, so the host writes nothing.
- **It holds decisions and the history that the prompts show, not other prose.** The state keeps
  what the engine decides from: the state name, the change, questions, criteria and checklist
  outcomes, findings in short, failure signatures, counts, and the tokens and time its
  agents spent. It also keeps the history that the next fix and review prompts show: the latest
  fix rounds' records, each with its number, who started it, whether it diagnosed, its note, the
  agent's summary and cause, and the checks that still failed after it with their failure
  signatures, and the last review's round, version, verdict and findings with severity, location
  and body. A location is the host's own text for where a finding points, which the agent writes in
  the form that `locationForm` gives. The engine keeps it as it came, clipped, without reading it,
  and shows it to the next fix and review prompts, or shows "general" when it is empty. The question that the engine asks for an open conflict of a fix round starts with the conflict's location, clipped, in backticks. The engine records a fix round when its agent returns a result that is not blocked, and
  the checks after it complete the record. A round under way keeps who started it, whether it
  diagnoses and its note until then (`rounds.fixRound`). Other long texts, such as a plan's prose,
  check output, a discussion and evidence, stay with the host as texts that the state names, and
  reach the engine only in `prompt`.
- **It has a size.** The protocol sets the largest state document: 48,000 bytes as JSON in UTF-8
  with its keys sorted and no spaces, so that its base64 fits a text field of 65,536 characters. What results and events bring is bounded as it comes in. Each list keeps at most as
  many items as `maxItems` in its schema says: 10 questions of 6 options each, 20 protected paths,
  10 split parts, each needing only earlier parts, 30 findings with the blocking ones first, 30
  failure signatures, 300 failing checks, each kept as a 12-digit digest of its name and signature,
  150 checks that repeated, and 50 criteria and 50 checklist answers with those a decision reads
  first. A split of more parts keeps none of them, only how many it named, so a split is never filed
  cut. Each text is clipped to what a person needs to read: a question at 1,500 characters, an option at 500,
  the item's title and a part's at 256, a path at 300, a finding at 300, a finding's location at 300, a reason for a person at
  1,000 and a check's name at 40, enough to compare failures by. The history is clipped as the
  prompts clip it: a note at 2,000 characters, a summary at 4,000, a cause at 2,000, a finding's
  body at 1,500 and the failure signature of a fix record at 200. The state keeps the latest 5 fix
  records, each with at most 30 failing checks, and the last review's 30 findings, in the
  reviewer's order, or the blocking ones first when there are more, with how many were left out.
  A long failure signature is kept as its hash, never cut, because rounds compare signatures.
  When a document would still pass the limit, the engine shortens texts that a person reads in full
  where the host keeps them, each to the most that fits, in this order: the findings, the questions
  and their options, the protected paths, the attention's text, and the names of repeated checks
  past the 10 that a diagnosis round looks into, which only the host keeps for people. Only
  then does it shorten the history: the last review's suggestions and then its blocking findings,
  the fix records' notes, summaries and causes and the note of the round under way, the check
  names, failure signatures and conflicting files of the fix records, and the locations of the
  last review's findings. If the document still does not fit, the oldest fix records leave out the
  checks that still failed after them, which a prompt then shows as unknown. It never shortens a
  count, a status, an id, a title or a signature, which decisions read, and a host that builds a
  first document keeps it the same way. The engine never answers a state that its own schema refuses, such as an outbox past its
  `maxItems` when a host never reports its actions: it refuses that event instead.
- **It is the truth.** A host may keep columns or markers that copy parts of it, for its own
  lists and pages, written in the same transaction, but the engine reads only the document.

### Events and actions arrive more than once

The protocol is built for delivery at least once, in any order a host's queues give it.

- **Every event has an id**, the same each time the host sends that event again and different
  for every other event. One delivery from the host's source may give several events for one item, so an id
  names the event, such as `<delivery>:<kind>`. The state keeps the ids of the 20 latest events
  that changed it, and the engine takes an event whose id it holds as a duplicate that changes
  nothing.
  A host that takes events from its sources keeps a cursor beside the state, with the time and the event id of the newest source it took. It answers only the sources after the cursor, since `recentEvents` keeps the ids of events that changed the state, and run results would push a source's id out of it. The cursor moves past a source even when its answer changed
  nothing, in a write of its own on the same revision, so that an old remark is never answered later
  on a state that moved on. Another writer's write keeps it.
- **A person's decision names what it decides on.** `planApproved`, and a `go`, name the plan by
  its text's ref; `answered` names the questions by the ref that asked them, as the state's
  attention has it: a plan's text ref, or a round's agent action; `changeApproved` names the change
  and its version. A decision on a plan, questions or a version that is no longer the item's changes
  nothing. The host names what the person acted on: the plan or questions they replied to, or the
  latest ones shown to them before they acted, and the version they saw; never what the state
  holds when the host handles the event, which would make a late decision look current.
- **The host observes the change, and the engine reconciles.** A host does not report what
  happened to a change but what the change is: `changeObserved` gives its version, whether it
  conflicts with what it was made on, and whether it was merged or became empty, as the host
  reads them while it handles the event. Only when they are true, it also gives whether the
  change is behind the base it was made on (`behind`) and whether the host's accept of it would
  be accepted now (`acceptable`). The state keeps both, and they decide when the engine updates a
  behind branch and when it tries an accept again, as [States](engine-states.md#states) says. A
  host sends one whenever something may have changed,
  such as a push, a move of the base, a merge or a sweep, and may send one at any time. The state
  keeps the latest observation, and after each event the engine reconciles the item with it,
  even after an event that changes nothing else, so the next observation, or a repeated one,
  mends one that was lost. A failed item waits for a person, and a split parent waits for its
  parts, whatever is observed, but for a merge or an emptied change.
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
    engine waits for, so the host reads the change when it handles that action's result and
    carries the observation in the result. A result with a change and `observed` null leaves the
    item with no observation, so nothing reconciles until the next one; a change that the host
    finds closed unmerged is sent so, and the host tells a person, as
    [the host's own page](github-host.md#the-engines-words-on-github) says for a change closed unmerged; the engine's work
    on the change goes on until that person decides. The
    engine refuses a result whose observation names another change; the host then reports the
    action lost, which fails the item for a person. An accept may be observed as merged before
    its result: the engine then cancels it, and a host treats the cancel of an action that
    already finished as done.
- **Every action has an id**, and the result event of an action carries that id and the action's
  own change version: the one it acts on, or null for an action that has none, such as `publish`
  or an agent started with no change. The version an agent produced is in its result. The state
  records the actions it waits for, and the engine ignores a result whose action it no longer
  waits for, such as one it cancelled when the change moved on. A step that runs twice, a late
  result after a cancel, and a run started again after it was lost are then each harmless.
  An id is never one that a pending action has, since a host that stores several events as one
  revision hands the next event a state that is still at the revision before them.
  A result for an action that is still pending names the version that action acts on; one that
  names another is an error the engine refuses.
- **Leaving a state cancels its work.** An item that moves on cancels the actions of the state it
  left that still run, such as its checks when a person pushes to the change, so their late
  results find nothing pending. One it asked for earlier in the same step is withdrawn from the
  answer instead, since the host never got it. A lost action that only tells, shows, waits,
  ends the item or withdraws its change is carried out again under a new id while it still stands: a lost notice is not sent again
  once attention has another reason or is about something else. A lost agent run or lost checks
  that the engine started by itself, in the state that runs them, start again as the same round,
  which counts nothing again, after each wait of `lostWaits` in turn: a wait of 0 in the same
  step, another at its tick. After the last wait the item goes to `failed` for a person
  (`outage`), and its text says how often the work was lost. A lost run whose event reports
  tokens spent had its agent run, so it starts only once more. The count goes in `again` and
  starts afresh when a request is taken or work other than a `wait` finishes. Work that a person
  started, and the rest of that round, which carries `by: "person"` on its actions, waits for a
  person at once when lost, and so does a run of a person's that waits after a usage limit or a
  transient stop. A lost publish, replace, update, accept or parts creation moves the item to
  `failed` and asks a person (`outage`), since the engine never repeats such a write on its own.
  So does every lost agent run or checks run under the default `lostWaits`, which is empty.
- **The state is an outbox.** Each action the engine answered stays in the state, whole, as
  pending until its result arrives, the engine cancels it, or the host reports it lost. A host
  that crashed between storing the state and carrying out its actions carries out the pending
  ones when it starts again, from the state alone. A late result of a cancelled action changes
  nothing, so the result of the `cancel` says what the cancelled action spent. A notice to a
  person stays pending only while the item's attention says it: when attention changes, the
  engine cancels a notice it answered earlier, or withdraws one of the same answer, so every
  pending action is still one to carry out.
- **Every action can be repeated.** A host carries out an action with the same id once: parts
  already filed are not filed again, and a person already told is not told again.
- **A host reports when a run begins.** It sends `actionStarted` with the action's id when the run
  of a pending `runAgent` or `runChecks` begins. The engine marks the action `started`. A repeat,
  an unknown id or another kind of action changes nothing. A comment never cancels a run that
  began.

## The sweep

Waits, holds and *blocked by* links live in each item's state, so `step` decides whether an item
may start. `sweep` only chooses among the items that may: it orders them by priority, group,
wave and age, applies how many items run at once and which accounts are at a usage limit,
and answers the items to start. The host sends each a `requested` event of the kind `start`.
`step` takes it only for an item that waits to start, with no blocker wait, and that does not
only review a person's change. In `new` with no hold, the start begins a plan. In a later state
that is not final, with nothing else holding its work back (a hold, attention, another wait or
running work), it drops the start wait and resumes that state's work. Every other start changes
nothing, so a late or repeated start is harmless. A host that starts each item when it is made, as
an application may, needs no sweep, but still sends `blockerClosed` when a part's earlier part
ends, and still observes every open change from time to time.

The `sweep` call trusts its items. The host lists, oldest first, only the items that may start,
and gives each its `tags`, the rank of its group in the host's order (`group`, none when it has no
group), its wave within the group, whether other changes wait for it (`awaited`) and its account.
The call refuses only a request that breaks its schema or names one item twice. It orders the items
by the first of the `priority` tags that an item has, then by group with no group last, then by
wave among items of the same group, then by the order the host listed them in. An item with no
group ignores its wave.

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
action of the answer is pending, and an action leaves `pending` only with its result, its cancel
or its loss. It also checks NexKit's rule: every item that is not final has an action that works
on it (`runAgent`, `runChecks`, `publish`, `accept`, `createParts`, `replaceChange`, `updateChange` or `wait`), a
wait, a hold or attention. The suite also checks that a fix round waits to be issued
(`rounds.due`) only in `fixing`. The [random walker](testing.md#which-check-covers-what) checks that
a round counts only when its agent ran to its end or published. Its `give-back` and `counts`
invariants check that rule and the engine's other rules of rounds. A state keeps a round's
questions only while they wait for answers: in `awaitingApproval`, with attention naming them.
Across the cases,
every transition of the [states table](engine-states.md#states) is played, no case makes one that
that table does not name for its policies and for whether the item had a change, and an item is
dropped from every state that is not final. The cases also play everything the protocol's schemas
define, which the suite reads from them: every value of each policy, every kind of event and every
kind of action. The engine passes the suite in this repository, and each
host runs it through its own adapter. A new rule of the engine comes with a case.

The cases are short forms that only the test runner reads. `python3 scripts/conformance.py build OUT`
writes the cases of both folders as one JSON file that anyone can read. It names the protocol's
version and NexKit's version. Each case has its name and its requests in order. A sweep case's name
starts with `sweeps/`. Each request is whole and comes with the exact text of the engine's
answer, a refusal's included. The file fits
`nexkit/protocol/v1/conformance.schema.json`. It is not committed, because it is large and carries
NexKit's version. Build it when you need it, or take the suite of the version you pin: each release
attaches the file that its image passed as `nexkit-engine-conformance-<version>.json`, which
`gh release download v<version> --repo phuongnse/nexkit --pattern 'nexkit-engine-conformance-*'`
fetches.

`python3 scripts/conformance.py check FILE` plays a file against an engine. With `--url URL` it sends
each request to `POST URL/<call>`, as `nexkit-engine serve` answers. With `--program COMMAND` it runs
`COMMAND <call>` and writes the request on its standard input, as `nexkit-engine` reads it. It prints
each answer that differs from the file's, naming the case and the request's number, and exits 1. An
answer differs when its text is not the file's, or when its status is not 200 or 0 for an answer and
400 or 1 for a refusal. It exits 0 when every answer matches. A file that does not fit
`nexkit/protocol/v1/conformance.schema.json` makes `check` print its problems and exit 2, without
sending any request.

An engine written again in another language passes when it gives the same answers: the same text for
each request, refusals included, word for word. A host takes the requests as the inputs of its
adapter's tests and the answers as what its adapter carries out.

## Versions

- **Integers carry no fraction.** A field the protocol types as an integer refuses `60.0`, though
  JSON Schema 2020-12 takes it as one: the engine and NexKit count and index with these values,
  and so does every check of `schema.problems`, the agents' results included.
- **Two versions.** The protocol has a version, and the state document has a schema version of
  its own. Every change to the state document raises its schema version ([D18](decisions/d18-every-change-to-the-state-document-raises-its-schema-version.md)).
  The change that raises it adds a step, which the engine runs before it checks the request, and
  keeps the old schema, which a host checks a stored document of that version against. The engine
  and a host check any other document against the current schema, so a document of a version that
  no step leads from, a later one included, is refused and an engine rolled back never guesses. A
  host that stores a document the schema refuses stops the item for a person and never builds its
  state again. `tests/golden/state/v<N>/` keeps a document of each state for each schema version,
  and a test steps each one with a `tick`: the engine must read it and answer at the current
  version. Until the copy that the next bullets describe exists, the golden documents' test holds
  the rule, and a change that keeps the version but breaks no golden is the review's to catch.
- **Major and minor.** Every message carries the protocol's major version, `"protocol": 1`.
  The release of NexKit 7.0 freezes it as 1.0. From 1.0 on, each additive change raises the
  minor version, and every field it adds carries `"x-since": "1.<minor>"` in its schema; a new
  value of a field is a new major version, below.
  `protocol.MINOR` in `nexkit/protocol/` is the one place the minor version lives, and `load`
  leaves `x-since` out, as it does `$comment`.
- **A test holds each released minor version.** `scripts/protocol_freeze.py` writes the schemas to
  `tests/golden/protocol/`: in the release of 7.0, and in each release that raises
  the minor version. Whenever that folder holds a copy, a test compares the tree with it. It
  allows a new optional property whose `x-since` is above the copy's minor version, and a changed
  `$comment`. It refuses every other change, a changed `description` or `default` included: a
  removed or renamed property, a new required one, a changed type, enum, `const` or limit, and a
  new or removed schema file, such as an event or action kind. `state.schema.json` instead needs a
  new state schema version. The script refuses to replace a copy that the tree breaks.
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
