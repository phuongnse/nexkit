# Move the pin

NexKit's own workflow is pinned to a release or a prerelease, and only the owner moves the pin: to
each prerelease once it is published, and to the release once it is published on the last
prerelease's commit, as [Releases](../../../docs/delivery.md#releases) says. The change is under
`.github/`, so a session makes it as a hand-made change.

1. On the owner's word that the prerelease or the release is published, follow
   [Make a hand-made change](hand-made.md) and upgrade `.github/workflows/nexkit.yml` to its tag,
   as
   [Upgrading from earlier releases](../../../docs/configuration.md#upgrading-from-earlier-releases)
   says. Move to the tag only the refs that page names, and leave the refs of other actions,
   which are pinned to commits, as they are. Carry out the upgrade steps of each
   release after the pinned one, wherever they act; a release has the steps of its prereleases. Then run `nexkit doctor`.
2. List in the pull request each upgrade step that a session cannot carry out, such as accepting
   an App permission on the installation or stopping a scheduled session, for the owner.
3. Hand the merge to the owner, as
   [NexKit on this repository](../../../docs/delivery.md#nexkit-on-this-repository) says.
4. After the merge of a release's pin, find the milestones that the release left open: run
   `gh api 'repos/{owner}/{repo}/milestones?state=open'` again. Take each milestone whose row is
   under *Done* in [the roadmap](../../../docs/roadmap.md) and whose `open_issues` is 0, but not
   *Releases and upkeep*. Give the owner this
   command:

   ```sh
   gh api -X PATCH repos/{owner}/{repo}/milestones/<n> -f state=closed
   ```

   A parent issue that is still open closes by
   [the parent-issue rules](../../../docs/merges-and-waits.md#parent-issues).
