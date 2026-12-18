# D23. A release ships only after its prerelease ran on NexKit's own repository

Status: **Agreed**

## Context

NexKit's own repository runs a pinned release and never `main`, so that a session and NexKit never
work the same issue and a version proves itself before NexKit runs it on its own work. But a
release became stable for every repository the moment it was tagged. Its proof was the unit tests
and the sandbox scenarios, never a run of real work. And no rule said when a release "runs well
elsewhere", so the pin could stay behind `main`. NexKit then filed issues for failures that `main`
had already fixed.

A release can also raise the state document's schema version. A pin moved back to an earlier
release then refuses every document stored since, so a broken release cannot be rolled back. It is
fixed by a later one.

## Decision

- **NexKit works this repository's issues itself, pinned to a release or a prerelease, never
  `main`.** A session outside NexKit takes only issues labelled `hand-made`. It never merges,
  pushes a tag or releases. Only the owner tags, releases and moves the pin.
- **Every release first ships as a prerelease:** a tag of the release's version with a numbered
  suffix, on a commit of `main` whose code already holds that version. Its image is published,
  and GitHub marks it as a prerelease, which no repository gets unless its owner names it.
- **The owner moves this repository's pin to the prerelease, and the sandbox runs its scenarios on
  it.** A failure that the prerelease shows is fixed on `main` and ships as the next prerelease,
  never by moving the pin back.
- **The release is the last prerelease, promoted:** once that prerelease meets the exit criterion
  that [Releases](../delivery.md#releases) names, the release's tag goes on the same commit, so
  the code that ships is the code that ran. What `main` merged after it ships in the next release.

The detail is in [NexKit on this repository](../delivery.md#nexkit-on-this-repository) and
[Releases](../delivery.md#releases).

## Consequences

- A change runs on real work before any repository that pins a release gets it, and a release that
  ships has run on NexKit's own repository first.
- A fix reaches this repository at the next prerelease, not the next release, so the pin stays
  close to `main`.
- Each version is tagged at least twice: one prerelease or more, then the release on the last
  one's commit. The release workflow and the pin check must accept a prerelease tag.
- Through a prerelease, `main` already holds a version that has no release yet. The plugin, which
  runs from `main`, and the install line of the setup page name its tag before it exists, so a
  new setup in that time fails until the release is published.
- NexKit's own work runs on code that no other repository has proven. A failure stops NexKit's own
  issues until the next prerelease. Sessions still work `hand-made` issues meanwhile.

## Alternatives

- **Release first, then move the pin once the release runs well elsewhere.** Every repository
  gets the code before it has run on real work, and "runs well" has no criterion.
- **A prerelease that carries its own version in the code.** Each prerelease then needs a pull
  request of its own, and the release is a later commit than the one that ran.
- **Pin this repository to a commit of `main`.** Changes arrive soonest, but every merge reaches
  NexKit's own work unproven, and no version names what ran.
- **A separate beta branch.** It needs its own merges and backports, for the same proof that a
  prerelease tag gives.
