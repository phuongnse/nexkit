# Release a version

A release follows [Releases](../../../docs/delivery.md#releases). The session prepares the release
pull request and stops there. It never merges, pushes a tag or runs `gh release create`, because an
agent does the work and [NexKit on this repository](../../../docs/delivery.md#nexkit-on-this-repository)
leaves those steps to the owner.

1. Open the release pull request with every item that
   [Releases](../../../docs/delivery.md#releases) lists for it. Go through the whole list, since some
   items apply only to some releases.
2. Run `git fetch origin --tags`, then `python3 scripts/release_notes.py --missing X.Y.Z`. Put the
   output in the description, and add each listed commit to the entry or to *Left out*. About a
   commit whose place is unclear, into the entry or reverted on `main`, ask the owner in a comment
   on the release pull request.
3. Write the table of how each item is proven: `unit`, or a named scenario of `verify github` or
   `verify app`. Leave a column for the proof on the prerelease, which the owner fills in with the
   run of real work or the sandbox run on its tag.
4. Run the sandbox scenarios the table names on the head, and record which ran.
5. Move the finished rows in the same pull request. List the open milestones with
   `gh api 'repos/{owner}/{repo}/milestones?state=open'`. For each one except *Releases and upkeep*
   whose `open_issues` is 0, or whose every open issue waits for the pin, move its row under *Done*
   in [the roadmap](../../../docs/roadmap.md), with the release that first had the feature in
   *Since*.

   An issue waits for the pin when it, or its open pull request, says it can merge only once the
   pin moves to this release. A parent issue waits when each of its open sub-issues waits, at any
   depth. To check, list a milestone's open issues, the pull requests that mention one, and a
   parent's sub-issues:

   ```sh
   gh issue list --milestone '<title>' --state open --json number,title,body
   gh pr list --state open --search '<n> in:body' --json number,body
   gh api repos/{owner}/{repo}/issues/<n>/sub_issues
   ```

6. Stop. Give the owner the `--missing` command to run again right before the merge, and the
   scenario to run again for any new item that is not `unit`. Give the owner too the steps that
   remain, as commands to run after the merge, with the release notes written to a file. First the
   prerelease, with the notes of `python3 scripts/release_notes.py X.Y.Z-rc.1`, whose links and
   refs name its own tag, then [the pin](pin.md) to it; for a later prerelease, the next
   `-rc.<N>`:

   ```sh
   gh release create vX.Y.Z-rc.1 --prerelease --target <merge commit> --title 'NexKit X.Y.Z-rc.1' --notes-file <file>
   ```

   Then, once the prerelease meets the conditions of
   [Releases](../../../docs/delivery.md#releases), the release on the same commit, with the notes
   of `python3 scripts/release_notes.py X.Y.Z`, and the milestones:

   ```sh
   gh release create vX.Y.Z --target <commit of the last prerelease> --title 'NexKit X.Y.Z' --notes-file <file>
   gh api -X PATCH repos/{owner}/{repo}/milestones/<n> -f state=closed
   ```

   Add the last command once for each milestone that step 5 moved. For one that waits for the pin,
   say that the owner runs it only after [the pin's pull request](pin.md) has merged and the
   milestone's `open_issues` is 0.
