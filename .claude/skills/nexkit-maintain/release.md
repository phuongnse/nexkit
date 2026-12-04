# Release a version

A release follows [Releases](../../../docs/delivery.md#releases). The session prepares the release
pull request and stops there. It never merges, pushes a tag or runs `gh release create`, because an
agent does the work and [NexKit on this repository](../../../docs/delivery.md#nexkit-on-this-repository)
leaves those steps to the owner.

1. Open the release pull request with every item that
   [Releases](../../../docs/delivery.md#releases) lists for it. Go through the whole list, since some
   items apply only to some releases.
2. Move the finished rows in the same pull request. List the open milestones with
   `gh api 'repos/{owner}/{repo}/milestones?state=open'`. For each one except *Releases and upkeep*
   whose `open_issues` is 0, move its row under *Done* in [the roadmap](../../../docs/roadmap.md),
   with the version in *Since*.
3. Stop. Give the owner the steps that remain, as commands to run after the merge, with the
   release notes written to a file:

   ```sh
   gh release create vX.Y.Z --target <merge commit> --title 'NexKit X.Y.Z' --notes-file <file>
   gh api -X PATCH repos/{owner}/{repo}/milestones/<n> -f state=closed
   ```

   Add the last command once for each milestone that step 2 moved.
