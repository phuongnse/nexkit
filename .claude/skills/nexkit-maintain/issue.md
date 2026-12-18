# Write an issue

An issue for NexKit's own repository follows
[Issues and pull requests](../../../docs/delivery.md#issues-and-pull-requests). The plugin's
[request skill](../../../skills/request/SKILL.md) says how to size and write the text, which issues
it is *blocked by*, and how to create the sub-issues and the *blocked by* relationships with
`gh api`. Follow it, and add these steps.

1. **Give it its milestone and labels** as
   [Labels and milestones](../../../docs/delivery.md#labels-and-milestones) says. Take the rows of
   [the roadmap](../../../docs/roadmap.md) and the labels of `gh label list`. When the milestone
   that the rule finds is closed, reopen it with
   `gh api -X PATCH repos/{owner}/{repo}/milestones/<n> -f state=open`. Then say in the issue's
   text that its pull request moves that milestone's row from *Done* to *Under way*, as the same
   section says.
2. **Decide whether NexKit may take it.** Autopilot on this repository takes every open issue the
   moment it opens, but not those with a hold label, as
   [NexKit on this repository](../../../docs/delivery.md#nexkit-on-this-repository) says. When
   NexKit must not take the issue, such as a change under `.github/` or `.nexkit/`, label it
   `hand-made` in the create command (`gh issue create --label hand-made ...`), never afterwards,
   since autopilot may take it as it opens. A session takes it as
   [Make a hand-made change](hand-made.md) says.
3. **File a failure seen on the pinned version only once it is shown on `main`.** NexKit's own
   workflow runs a pinned version, which may lack fixes that `main` has. Show the failure on `main`
   first, with a test or a sandbox run, and say in the issue where it was shown, as
   [Issues and pull requests](../../../docs/delivery.md#issues-and-pull-requests) says.
