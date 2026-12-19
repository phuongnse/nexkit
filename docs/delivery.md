# Delivery

This page is for a person or an agent who works on NexKit. After it, you can take an issue, open
and label a pull request, tell apart your work and NexKit's on this repository, change a rule, and
make a release. Issues, pull requests and their links hold the state of this work, never a local
note.

## Issues and pull requests

An issue holds one change, and its pull request carries it out.

- A pull request closes at most one issue, with one closing keyword. One that does only part of
  its issue says "Part of #N", lists what is left under *Left for #N*, and writes "#N stays
  open". A closing keyword closes its issue even inside a negation, so never write "does not
  close #N".
- A pull request that builds on one not merged yet branches from it, targets its branch, and
  says near the top "Stacked on #N: review and merge that first." Pull requests are
  squash-merged. After a squash merge, the next pull request merges `main` into its branch,
  without a rebase, so that its reviewed commits stay, and then targets `main`.
- A session's next work is the open `hand-made` issues, in a milestone or in none, that no open
  issue blocks (GitHub's blocked-by). A blocking issue with an open pull request counts as done,
  and the work stacks on that pull request. Take the lowest number, unless the owner names another.
- A bug or change that is one case of a kind, such as a stop that ends by itself, a GitHub
  failure at one call, a wait for a person, a budget or a refusal reason, goes through the one
  mechanism that handles every case of that kind, and a test walks every case. Its plan names the
  kind, and when no such mechanism exists, adds it or files the issue that does. See
  [D21](decisions/d21-a-fix-for-one-case-of-a-kind-goes-through-the-kinds-one-mechanism.md).
- A failure seen while NexKit's own workflow runs its pinned version is filed as a NexKit bug only
  once it is shown on `main`, since `main` may have fixed it already. The issue says where it was
  shown: the run on the pinned version, and the test or the sandbox run on `main`.
- A question for the owner is a comment on the issue it concerns, and work goes on with the issues
  that do not depend on it.
- Code, commits, issues and pull requests are in English. Issues, pull requests and code comments
  may name a product that uses NexKit as context. Which products the docs may name is in [Reference
  pages](writing-docs.md#reference-pages).
- Every plan and review answers the checklist, `review.checklist` in `.nexkit/config.json`. Each
  item names one doc, the one section of it, or the Agreed decisions, that holds rules a review
  checks in the diff, and no rule is named by two items. Each says in a sentence what it covers
  and asks the review to check the diff against each of its rules.

  A new item is due only for such
  a doc that no item names and no test or script checks: a new rule in a doc that an item names adds
  no item, and a rule that a test or a script can check is checked there. An item that only the
  owner decides, such as one that accepts a risk, is marked `person`, and its rules have a section
  that no other item names.

## Labels and milestones

Milestones group the work by feature and labels say its kind, so the [roadmap](roadmap.md) and a
search on GitHub find every piece of a feature.

- **An issue's milestone follows one test, taken in these steps.**
  1. **No milestone, for these kinds:**

     | Label | Kind |
     | --- | --- |
     | `nexkit:ci`, `nexkit:flaky`, `nexkit:dependabot` | NexKit's issues for a failure of CI on `main`, a flaky test, a Dependabot advisory |
     | `bug` | A fix of what a released NexKit already has |
     | `docs-audit` | An issue that the [docs audit](writing-docs.md#how-the-docs-stay-correct) opens |

  2. **The milestone whose roadmap row names what the issue builds or changes,** in its *What it
     delivers*: its features, and the fixes and follow-ups of that work. When that milestone is
     closed, the issue reopens it, and its row moves from *Done* to *Under way*.
  3. **A part of a split or a follow-up takes its parent's milestone,** since it builds part of
     the same work.
  4. **Otherwise *Releases and upkeep*,** which always stays open. It takes every issue that no
     other row names, such as a release pull request, a pin update, a docs sweep or NexKit's own
     tests and CI.
- Every issue and pull request carries at least one label of its kind (`enhancement`, `bug`,
  `refactor`, `process` or `documentation`) and every other label whose description on GitHub fits
  it, such as `security`. A release pull request carries `release` in place of a label of its
  kind, and one that updates a pin `dependencies`.
- A pull request that closes an issue carries that issue's labels, but for the holds `on-hold` and
  `hand-made`, and takes its milestone when the issue has one: NexKit sets them on the pull requests
  it opens, and a session sets them on its own. A release pull request takes *Releases and
  upkeep*. Any other pull request that closes no issue takes the milestone test of its change.

Each kind label means:

| Kind label | What it means |
| --- | --- |
| `enhancement` | A new feature, or a change to one |
| `bug` | A fix of what a released NexKit already has |
| `refactor` | One concern moved to one shared mechanism, which keeps its behaviour |
| `process` | A change to how NexKit is built that no other row names |
| `documentation` | A change to the docs, or a test that keeps a doc's list equal to the code, that no other row names |

The labels of NexKit's issues and of the docs audit's issues are in the table above.

## NexKit on this repository

NexKit works this repository's issues itself, so a session and NexKit never work the same issue,
and it runs a release here only once the sandbox has shown it. The reasons are in
[D24](decisions/d24-a-release-ships-after-its-prerelease-passed-the-sandbox-and-nexkits-own-repository-pins-releases-only.md).

- NexKit works this repository's issues itself (`.nexkit/config.json`), pinned to a release, never
  a prerelease or `main`. Autopilot takes every open issue but those labelled `on-hold` or `hand-made`, and merges
  its own pull requests once their checks and review pass. An issue labelled `urgent` starts
  before the others, after those for a CI failure or a Dependabot advisory, at the next free place
  within `max_parallel`.
- A session outside NexKit takes only `hand-made` issues, those that change `.github/` or
  `.nexkit/` among them. It never merges.
- No agent pushes a tag or releases: the owner does, and moves the pin to each release, as
  [Releases](#releases) says.

## Changing a rule

A lesson, such as one from an incident, can become a rule or a change to how work is done. This
section says where that change goes, so that AGENTS.md and the review checklist do not grow with
each lesson.

- **Amend before you add.** The rule's home is the section or decision that
  [What goes where](writing-docs.md#what-goes-where) names. Change its text first, and follow
  [Decisions](writing-docs.md#decisions) for a change to a decision.
- **Check it by a test where one can.** [Rules for tests](testing.md#rules-for-tests) says when a
  test checks a rule. A checklist item is added only as
  [Issues and pull requests](#issues-and-pull-requests) allows.
- **Change AGENTS.md by amending or linking only.** Keep the change within
  [Structure](writing-docs.md#structure), which sets AGENTS.md's word limits.
- **Label a decision or an AGENTS.md change `hand-made`.** The owner's session takes it, and the
  owner agrees to it. NexKit takes the rest.

## Releases

A release is a pull request of its own, so a feature's pull request never conflicts with another's
over the version or the changelog.

- Feature pull requests change neither the version nor `CHANGELOG.md`.
- A release pull request sets the version in `nexkit/__init__.py`, `pyproject.toml`,
  `.claude-plugin/plugin.json`, the protocol example
  `nexkit/protocol/v1/examples/calls/describe.answer.json` and the `pipx install` line of `docs/setup.md`,
  and adds a `## X.Y.Z` changelog entry, ending with `### Upgrade` steps when the configuration,
  caller workflow or permissions must change. Its description holds the output of
  `python3 scripts/release_notes.py X.Y.Z --at HEAD`, run after the entry is committed.
- Everything merged on `main` before the release pull request ships, since its tags go on that
  pull request's merge commit. The description
  also holds the output of `python3 scripts/release_notes.py --missing X.Y.Z`. Each commit it lists
  joins the entry, or goes under *Left out* with its reason, such as a change to this repository's
  `.nexkit/config.json` alone. A *Left out* commit is named in the entry's comment
  `<!-- Left out: #1685, cc1093e -->` by its number, or by its sha when it has none. The notes omit
  that comment. A change that must not ship is reverted on `main` before the release.
- The description marks each item of the entry as proven by the repository's own tests (`unit`), or
  by a named scenario of `verify github` or `verify app`, and leaves a column for the run of that
  scenario on the prerelease. Both live on the `verify`
  branch of `phuongnse/nexkit-sandbox`: `verify github` carries issues through the GitHub pipeline
  with autopilot, and `verify app` carries requests through an application host. Only a change that
  only GitHub or a real host shows needs the sandbox.
- A change the sandbox must show, and that no scenario reaches, first gets a check in the scenario
  whose run passes through its path. A new scenario comes only when no run reaches the path, and the
  description says why in one sentence.
- The release closes each milestone except *Releases and upkeep* that has no open issue, or whose
  only open issues can merge only once NexKit's own pin moves to this release, with the parent
  issues above them. The owner closes it after the release's pin has merged, and the docs audit
  then moves its row under *Done* in [the roadmap](roadmap.md). The release pull request moves no
  row.
- The release pull request of 7.0, and each later one that raises `protocol.MINOR`, also runs
  `python3 scripts/protocol_freeze.py` and commits `tests/golden/protocol/`, the copy of the
  protocol's schemas that a test compares with the tree ([versions](engine.md#versions)).
- After the merge, the owner writes the notes with
  `python3 scripts/release_notes.py X.Y.Z-rc.1 --at <merge commit>`. It refuses while a commit is in
  neither the entry nor its *Left out* comment. Those commits join the entry through a release pull
  request that changes only the entry, and the prerelease goes on its merge commit.
- The owner publishes the prerelease `vX.Y.Z-rc.1` (titled `NexKit X.Y.Z-rc.1`) on that commit
  with those notes, marked as a prerelease. The owner's session runs the
  scenarios that the description names on the prerelease's tag, and links each run in the
  description's column. No pin moves to a prerelease.
- A failure that the prerelease shows is fixed on `main`. A release pull request that changes only
  the entry, with the commits merged since, then ships the next prerelease, `-rc.2` and on, on its
  merge commit. Its description holds the table of the whole entry, which the session fills in on
  the new prerelease.
- The owner publishes the release `vX.Y.Z` (titled `NexKit X.Y.Z`) on the commit of the last
  prerelease, with the notes of `python3 scripts/release_notes.py X.Y.Z --at vX.Y.Z-rc.N`, once that
  prerelease meets two conditions:
  1. Each item of the entry is proven on it: by `unit`, or by the sandbox scenario that the last
     release pull request names, run on the prerelease's tag and linked there.
  2. No open issue says that it was shown on this prerelease.

  Then the session opens the pull request that moves this repository's pin to the release, which
  the owner merges. It lists the commands that close the milestones above. The owner runs them after the merge, which ends the
  release.
- A failure that a release shows in real use, here or in another repository, ships its fix in a
  patch release, through a release pull request and its prereleases like any other. That fix
  comes with a sandbox scenario or a walk that plays its kind of failure.
- Publishing a release or a prerelease runs `release.yml`, which builds `Dockerfile`, publishes the
  engine's image `ghcr.io/phuongnse/nexkit-engine:X.Y.Z`, or `X.Y.Z-rc.N` for a prerelease, and
  attaches the [conformance suite](engine.md#conformance) that the image passed. It refuses a tag
  that is not `v` and the version in `nexkit/__init__.py`, with `-rc.<N>` or without, a
  prerelease that GitHub does not mark as one, a release that it marks as one, and a commit that is
  not on `main`.

  Every pull request builds and checks
  the image the same way, without publishing it. Its `publish` job pushes the image with
  `github.token` and `packages: write`, since a GitHub App gets no access to packages, and its
  `attach` job then uploads the suite with `github.token` and `contents: write`. Like NexKit's
  other maintenance jobs, they run no repository code, as
  [D13](decisions/d13-the-pipeline-writes-as-the-app-and-maintenance-jobs-with-the-actions-token.md)
  says.
