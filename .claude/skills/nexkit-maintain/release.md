# Release a version

A release follows [Releases](../../../docs/delivery.md#releases). The session prepares the release
pull request, runs the sandbox on each prerelease and opens the pin's pull request. It never
merges, pushes a tag or runs `gh release create`, because an agent does the work and
[NexKit on this repository](../../../docs/delivery.md#nexkit-on-this-repository) leaves those steps
to the owner.

1. Open the release pull request with every item that
   [Releases](../../../docs/delivery.md#releases) lists for it. Go through the whole list, since some
   items apply only to some releases.
2. Run `git fetch origin --tags`, then `python3 scripts/release_notes.py --missing X.Y.Z`. Put the
   output in the description, and add each listed commit to the entry, or to *Left out* in both the
   description and the entry's `<!-- Left out: #N, <sha> -->` comment. After the entry is committed,
   put the output of `python3 scripts/release_notes.py X.Y.Z --at HEAD` in the description. About a
   commit whose place is unclear, into the entry or reverted on `main`, ask the owner in a comment
   on the release pull request.
3. Write the table of how each item is proven: `unit`, or a named scenario of `verify github` or
   `verify app`. Leave a column for the run of each scenario on the prerelease. For a later
   prerelease, the table holds the whole entry.
4. Stop. Give the owner the `--missing` command to run again right before the merge, and the
   commands to run after it, with the release notes written to a file:

   ```sh
   python3 scripts/release_notes.py X.Y.Z-rc.N --at <merge commit> > <file>
   gh release create vX.Y.Z-rc.N --prerelease --target <merge commit> --title 'NexKit X.Y.Z-rc.N' --notes-file <file>
   ```

   The notes command refuses while a commit is in neither the entry nor its *Left out* comment. A
   refusal names the commits, which the owner's `--missing` run explains. Open the release pull
   request that adds them, and give the owner its merge commit.

5. On the owner's word that the prerelease is published, run the scenarios that the table names on
   its tag, and link each run in the table's column of the pull request's description. A failure
   is fixed on `main` and ships as the next prerelease, through a release pull request that changes
   only the entry.
6. Once each item is proven on the last prerelease and no open issue says it was shown on it, give
   the owner the release, on the same commit, with the notes of
   `python3 scripts/release_notes.py X.Y.Z --at vX.Y.Z-rc.N`:

   ```sh
   gh release create vX.Y.Z --target <commit of the last prerelease> --title 'NexKit X.Y.Z' --notes-file <file>
   ```

   Then open the pull request that [moves the pin](pin.md) to it, whose merge and milestone commands
   end the release.
