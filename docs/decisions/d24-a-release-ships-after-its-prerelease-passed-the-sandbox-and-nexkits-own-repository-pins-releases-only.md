# D24. A release ships after its prerelease passed the sandbox, and NexKit's own repository pins releases only

Status: **Proposed**

## Context

[D23](https://github.com/phuongnse/nexkit/blob/050c78553db04451a531047dc1787ba48b6b8b53/docs/decisions/d23-a-release-ships-only-after-its-prerelease-ran-on-nexkits-own-repository.md)
made NexKit's own repository the beta of each release. But that repository is where NexKit is
built. A prerelease that breaks the pipeline stops the tool that would fix it. A raised schema
version of the state document also keeps the pin from moving back. NexKit is an application like
any that uses it, and the sandbox is the stage built to show it before a release.

7.5.0's prereleases ran here because issues that 7.4.0 left stuck needed their fix: a patch for
production, not a beta. That cycle also showed gaps in the steps around a release:

- The release pull request moved a roadmap row that the docs audit moved back.
- The proofs on the prerelease had no place once the pull request had merged.
- Each version needed one pin pull request for each prerelease and one more for the release, on
  the same commit.

## Decision

- **NexKit works this repository's issues itself, pinned to a release, never a prerelease or
  `main`.** A session outside NexKit takes only issues labelled `hand-made`. It never merges,
  pushes a tag or releases. Only the owner tags, releases and moves the pin.
- **Every release first ships as a prerelease:** a tag of the release's version with a numbered
  suffix, on a commit of `main` whose code already holds that version. Its image is published,
  and GitHub marks it as a prerelease.
- **The sandbox is the stage before a release.** The owner's session runs its scenarios on the
  prerelease's tag. A failure is fixed on `main` and ships as the next prerelease.
- **The release is the last prerelease, promoted:** once each item of the entry is proven on it,
  by the repository's tests or by a sandbox scenario run on its tag, and no open issue says it
  was shown on it, the release's tag goes on the same commit.
- **Then every repository moves its pin to the release, this one too, in one pull request.** A
  failure that real use shows is fixed as a patch release through the same steps. The fix adds
  the scenario or walk that shows its kind, so the sandbox shows the next case before a release.

The detail is in [NexKit on this repository](../delivery.md#nexkit-on-this-repository) and
[Releases](../delivery.md#releases).

## Consequences

- This repository runs only code that passed the sandbox, with one pin pull request per release.
- The sandbox shows only what its scenarios reach, so a failure that only real use shows, such as
  GitHub's rate limit under load, reaches every repository with the release. Its patch adds the
  scenario that was missing.
- A release that fails here stops NexKit's own issues until its patch is released. Sessions still
  work `hand-made` issues meanwhile, and the pin never moves back past a raised schema version.
- Through a prerelease, `main` already holds a version that has no release yet. The plugin, which
  runs from `main`, and the install line of the setup page name its tag before it exists, so a
  new setup in that time fails until the release is published.
- The release workflow and the pin check still accept a prerelease tag, which the sandbox runs.

## Alternatives

- **Keep D23: this repository runs each prerelease for a day.** Its proof is real work, but the
  repository that builds NexKit becomes its test bed, and a broken prerelease stops the fix.
- **Release first, then run the sandbox.** Every repository gets code that nothing showed.
- **Keep the pin on the last prerelease after the release.** It saves a pull request, but this
  repository then pins a tag that no other repository runs.
