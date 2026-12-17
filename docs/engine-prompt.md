# The prompt call

This page is for people who build a host that runs agents through the engine, or who change what a prompt reads. After reading it, you know what a host fetches for each stage, the words and texts it gives `prompt`, and what the call answers.

For the call's signature and its purity, see [The engine](engine.md#the-engine).

## The prompt

`runAgent` names the inputs its stage reads, by kind, and the host fetches each before it calls
`prompt`:

| Input | What the host fetched |
| --- | --- |
| `item` | The work item's title and text, its change, whether it is a person's change reviewed as its own item, and what the change did outside the plan. A host that holds the plan's acceptance criteria sends them, in order, as `criteria` (protocol 1.6), and a fix round with a note shows them |
| `discussion` | The comments on the item and on its change, oldest first, each a person's comment, a note on a command or the answers a policy gave, and what people said on the change's version: their reviews and their comments on a line. The host leaves out what nobody it trusts wrote |
| `notes` | The note of the request that started the stage |
| `plan`, `previousPlan` | The approved plan; for a new plan, the latest one, where it falls in the discussion and the profile it used |
| `checks` | The checks' results, with the end of each output, the required checks that refused an accept, each with the host's words for why it refused and what the check is, and the checks a diagnosis round looks into, each with the failure it repeated. A check that ran out of time has its limit in `timedOutMinutes` (protocol 1.9), and the prompts say it timed out |
| `linked` | The texts the item links to, the items it was split from with their discussions, and each link not read, with why in the host's words. The host bounds how many it lists |
| `evidence` | What the host kept of the runs the item names, with the host's own description: its `name` for the heading ("the CI runs") and a paragraph on where the files are and what they hold, each run's files, what is missing from it and its `since` text, which says whether a newer run passed, and the most bytes the host keeps; and the result files of failing checks, with the host's note on how much its checks keep of them. The engine writes no word about the kind of evidence |
| `parts`, `split` | The earlier parts of the same split that a part relies on. `runAgent` names only `parts`: the host sends `split` (protocol 1.6) with it, the item's own parts in order, each with its id, title, text and state (`open`, `openChange` for an open change, `merged` or `closed`), at most ten, which a plan of an item that was split uses to revise its split. It is null or left out for an item that is not split |
| `diff` | The change, `text`, against its `base`, the branch it goes onto. Its `since` is the change since the last review (null when the host cannot show it). `merged` is the merge of the base that the newest fix record made, with the files it conflicted in. A fix round's `merging` holds the base's `version` that it merges in and the files. `sides` holds, in those conflicted files, the base's changes and then the change's, or null when the host cannot show them. The review prompt shows each side cut short. When `sides` is null, the prompt says the sides are not in the host's `workspaceName` and asks the agent to read the files directly |
| `workspace` | The checks, each with its `name` and `run`, whether it is `slow`, and whether only the host can run it (`hostOnly`): the implement and fix prompts list such a check as one the system runs after the round, and ask the agent to run none of them. A check's optional `shards` object sets `shards.max`. The prompts that list checks say the system runs that check in up to `shards.max` shards, each with `NEXKIT_SHARD=k/N`. Also what only a person changes (`protected`), the host's texts on how the agent sees and edits the change, and, for a host whose agents cannot write tests, `reviewSees` (protocol 1.8): what its review can see |

- **The host's words.** The call's `words` object names, as the host's people see them, what the
  prompts say in place of one host's own:
  - `item`, the work item in a sentence ("request R-42");
  - `itemHeading`, the item as a heading ("Request R-42");
  - `itemKind` and `itemKinds`, the noun in the rules and its plural ("request", "requests");
  - `change`, the change with its id ("draft 3"), "" when the item has none;
  - `changeKind` ("draft");
  - `source`, where people wrote the texts, and `readers`, where they read the agent's text ("in the
    app");
  - `approve` and `fixRound`, the words that approve a plan and ask for a fix round;
  - `commands`, the commands people write on the item, with their noun;
  - `systemName`, the name the agents know the system that runs their work by ("Ledger"), used at
    the start of a sentence and before 's;
  - `idMark`, what the host writes before another item's id ("" for a bare id such as `r4`);
  - `projectKind`, the noun for the project the change belongs to, after "the" or "this"
    ("application").

  Each is a string of at most 200 characters, and every field is required. The engine refuses a
  stage's prompt without `words` and names the missing field, as in `request.words is missing`; a
  call with `unfit` needs none.

  The words sit outside the `<untrusted>` tags, as the host's own text, so a host builds them only
  from its own fixed text and ids, never from what people wrote. The engine breaks `item` and
  `changeKind` at their last space where a template breaks a line inside them, so a host's prompts
  keep the line breaks they had. [A host's own page](github-host-policies.md#policies-and-settings) gives its
  words.
- **What only a person changes.** The `workspace` input's `protected` is a list of the host's own
  text, one string for each thing an agent may not change, such as a path or a record. The plan
  prompt lists them. The implement and fix prompts state their rules about them only when the list
  holds anything. The engine keeps them without reading them. A plan,
  implement or fix result names what the change needs of them `protected`, a list of the same kind.

  When a plan holds one, is not too large and finds that a change is needed, or when a blocked
  implement or fix round holds one, the item waits for a person to make the change by hand. The
  state document keeps a plan's list in `plan.protected`. The engine refuses a `workspace` without
  `protected` and names the missing field.
- **The host's workspace text.** The `workspace` input's `text` object holds the host's own
  sentences on how the agent sees and edits the change. Each replaces one span of a line in the
  plan, implement, fix and review prompts, a review of a person's change included, and in the
  sections about a merge of the base and the round before.
  - `location`, where the agent works ("working through the application's tools on request R-12");
  - `reviewLocation`, what the review sees ("The review sees draft 3 as it is now.");
  - `candidate`, the version the checks ran on ("the candidate draft");
  - `instructions`, where the project's instructions are ("(the application's style notes)");
  - `saving`, the rule on how the agent's edits are kept, a whole sentence;
  - `leftovers`, the rule on what the agent leaves behind, a whole sentence;
  - `summaryUse`, what the agent's summary becomes ("the draft's note");
  - `checksOn`, where the checks ran ("run on this exact draft");
  - `diffHeading`, the heading of the diff ("Changes against");
  - `pipeline`, what runs the checks ("the application's validation rules");
  - `pipelineFiles` and `pipelineFile`, what a person's change to it touches, in the plural and with
    an article ("validation rules", "a validation rule");
  - `protectedExample`, an example of what `protected` lists;
  - `protectedKind` and `protectedKinds`, the noun for one thing only a person changes and its
    plural ("setting", "settings"), where the engine puts "a" or "an" before the noun itself;
  - `personChange`, where a person's change is ("in this draft").

  The fix stage reads the same `instructions`, `saving`, `leftovers` and `summaryUse`, and these:
  - `fixLocation`, where the fix agent works, which ends before the change's name ("working through
    the application's tools on");
  - `earlierWork`, a sentence that the change already holds earlier work ("The draft already holds
    earlier edits.");
  - `mergeRule`, the rule against merging by hand, a whole sentence;
  - `versionKind` ("version") and `baseKind` ("published request"), the nouns for one version of the
    change and for what it is merged with, which the fix prompt, the merge sections, the review's
    previous round and the plan and implement prompts' description of `no_change` use ("version
    3a4b5c6", "merged the published request");
  - `mergeInto` ("into the draft, without saving it"), `lastMerged` ("this draft last took it in")
    and `mergeUndo` ("do not discard or publish it."), how the base was merged, when it last reached
    the change and how the agent leaves a merge in place;
  - `sideHistory`, how the agent sees what each side changed in a conflicted file, a whole sentence;
  - `sideNote`, a sentence that a side's note is not an answer;
  - `conflictRule`, the rule on what a resolved conflict leaves, a whole sentence ("Leave each
    conflicted field with one value.");
  - `otherVersions`, a sentence for a review after no fix round ("Any later versions were saved
    without a fix round.");
  - `workspaceName`, where the agent reads the change, which the engine's notes name when a version
    or a diff is not there ("this draft's history");
  - `locationForm`, how the agent writes where a review finding or an open conflict of a fix
    round points, after "`location` is" in the review and fix prompts ("the record and its field,
    such as `form Customer › field Phone`, or an empty string when it is about no record").

  Each is a string of at most 500 characters, and every field is required in every call with a
  `workspace`. A text holds no line break, except `mergeRule`, `conflictRule` and `sideHistory`:
  each is one sentence that a template wraps over two lines, and a host whose text spans lines
  indents each further line by two spaces, as the bullet it sits in does.

  The engine refuses a call whose `workspace` has no `text`, or lacks one of its texts, and names
  the missing field, as in `request.inputs.workspace.text.location is missing`. The texts sit
  outside the `<untrusted>` tags, as the host's own text, so a host builds them only from its own
  fixed text, never from what people wrote. [A host's own
  page](github-host-policies.md#policies-and-settings) gives its texts.

  The engine does not read a version: the prompts show it whole, or its first `versionLength`
  characters when the `workspace` gives that optional number (7 for a commit), and a host whose
  versions are not commits gets the diff since the last review and the merge sections as it sends
  them.
- **What the review sees, for a host whose agents cannot write tests.** The `workspace` input's
  optional `reviewSees` (protocol 1.8) is one sentence of the host's own fixed text, at most 500
  characters with no line break, on what its review can see of a change besides the checks'
  results, such as the app's `the draft's records, which the review reads through the
  application's tools`. A host sends it only when its agents cannot write tests.

  The plan prompt then asks for criteria the review can check from that sentence or from a
  project check, in place of a test in the change, and drops its advice to reproduce a flaky
  failure in a test. It still asks the plan to name in `risks` what nothing can show. The
  implement prompt no longer asks to add or update tests. The review and fix prompts do not change.

  A host that leaves `reviewSees` out, as the GitHub host does, gets a test in the change, the
  flaky-test advice and the tests rule. As the workspace texts, it sits outside the `<untrusted>`
  tags, so a host builds it only from its own fixed text, never from what people wrote. The engine
  refuses one over 500 characters and names `request.inputs.workspace.reviewSees`.
- **Autopilot's answers.** An `answers` entry of the discussion is shown under the heading
  `<systemName> autopilot for the owner (<at>):`. When the discussion holds one, the plan, implement
  and fix prompts add a rule outside the untrusted tags: the answers are the owner's decisions, as
  binding as a person's, and the agent follows them without asking again. The fix prompt, which
  shows no discussion, lists those entries in a section of its own. A line of a person's comment
  that starts with the heading is shown quoted, so only the engine's entry carries it.
- **What a stage needs.** Every stage needs `item`, and every stage but triage `workspace`.
  Implement, fix and review need `plan`, which is null when the item has none, and fix and review
  need `diff`. The engine refuses a call without them.
- **Earlier rounds come from the state.** The fix and review prompts read the fix records and the
  last review from the request's `state`, and a request without one shows none. The newest fix
  record is the round a review follows, and `diff.merged` holds the merge of the base that it made.
  The last review holds the findings of the newest review and the previous findings that it marked
  still open. A host that does not keep the state builds one for each call from what it stores.

  The fix prompt of an automatic round shows the last review's blocking findings only when that
  review read the change's current version, `change.version`. A fix round that a person started
  (`rounds.fixRound.auto` false) shows every open finding of the last review, suggestions as well as
  blocking ones, each with its severity. When that review read another version, the heading says
  "of an earlier version", and the prompt tells the agent to check each finding against the current
  code first. A state without `rounds.fixRound` keeps the rule of an automatic round.
- **Limits.** The engine applies them: how much of each text and block a prompt keeps, how many
  comments, and in what order. A text that a prompt keeps only the start of, or leaves out, goes
  whole to a file in the folder that `texts` names, an absolute path outside the working tree, POSIX
  or Windows, where the agent reads it.

  The engine names the file of an item or a linked change from the host's noun for it (`itemKind`,
  or `changeKind` for a change) and its id, such as `request-12.md`. A comment keeps its own name,
  such as `comment-4.md`.

  The engine adds a short hash when the name holds a character a file name cannot, such as the
  space in a noun like "pull request", so two names never share a file. So the texts come whole.

  A diff, its `since` and a merge's `sides` come cut to what a prompt shows of them, and the schema
  refuses more. A failing check's `output` is what the host sent, within the schema's limit. The fix
  and review prompts show the end of the output and the lines that report a failure. The engine
  writes the output to a file in the folder that `texts` names, and the prompt names that file.
- **The answer** holds the prompt, the texts it shortened or left out, the links it lists as not
  read, and the files with their texts, which the host writes before the agent runs. A host
  that writes them first checks that each path is inside its `texts` folder, and writes none
  when one is not.
- **Policies.** Beside the host's policies, the call reads its own, as its schema names them:
  `checklist`, the items the plan and the review answer; `noChange`, the findings that show a plan
  or implement stage that no change is needed, one to five texts, each with its own line breaks,
  under a bullet that the engine writes and, for the implement stage, after a count that it writes
  ("Two findings count"); and `profiles`, the profiles triage chooses from, each with its `when` as
  a string.

  The plan prompt names `splitParts`, the most parts it asks for, or 10 without it.

  A plan needs `budgets.implement.seconds` as an integer, from the protocol's `budgets` policy, and
  the engine refuses one without it. It also refuses a plan or implement call without `noChange`, as
  in `request.policies.noChange is missing`.
- **A result that did not fit.** With `unfit`, why a session's result did not fit its schema, the
  call writes the prompt that asks the same session for its result alone. That prompt holds only
  the engine's own words, the same for every host, so the call needs no `words`.
