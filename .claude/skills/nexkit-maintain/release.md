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
   `verify app`.
4. Run the sandbox scenarios the table names on the head, and record which ran.
5. Stop. Give the owner the `--missing` command to run again right before the merge, and the
   scenario to run again for any new item that is not `unit`. Give the owner too the steps that
   remain, as a command to run after the merge, with the release notes written to a file:

   ```sh
   gh release create vX.Y.Z --target <merge commit> --title 'NexKit X.Y.Z' --notes-file <file>
   ```
