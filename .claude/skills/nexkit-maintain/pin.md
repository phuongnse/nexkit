# Move the pin

NexKit's own workflow is pinned to a release, never a prerelease, and only the owner moves the pin:
to each release once it is published, as [Releases](../../../docs/delivery.md#releases) says. The
change is under `.github/`, so a session makes it as a hand-made change.

1. On the owner's word that the release is published, follow
   [Make a hand-made change](hand-made.md) and upgrade `.github/workflows/nexkit.yml` to its tag,
   as
   [Upgrading from earlier releases](../../../docs/configuration.md#upgrading-from-earlier-releases)
   says. Move to the tag only the refs that page names, and leave the refs of other actions,
   which are pinned to commits, as they are. Carry out the upgrade steps of each
   release after the pinned one, wherever they act. Then run `nexkit doctor`.
2. List in the pull request each upgrade step that a session cannot carry out, such as accepting
   an App permission on the installation or stopping a scheduled session, for the owner.
3. List in the pull request the milestones that the release closes: run
   `gh api 'repos/{owner}/{repo}/milestones?state=open'` and take each one but
   *Releases and upkeep* whose open issues are none, or only those that this pull request closes
   and the parents above them. Give the owner one command for each, to run after the merge:

   ```sh
   gh api -X PATCH repos/{owner}/{repo}/milestones/<n> -f state=closed
   ```

   The docs audit then moves each one's row under *Done* in
   [the roadmap](../../../docs/roadmap.md). A parent issue that is still open closes by
   [the parent-issue rules](../../../docs/merges-and-waits.md#parent-issues).
4. Hand the merge to the owner, as
   [NexKit on this repository](../../../docs/delivery.md#nexkit-on-this-repository) says.
