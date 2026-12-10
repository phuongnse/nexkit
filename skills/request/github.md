# GitHub commands for issues and their relationships

This page is for step 7 of [request](SKILL.md). It gives the commands that create issues, the
sub-issues of a split and the *blocked by* relationships that NexKit and autopilot read.

Create each issue with `gh issue create --title ... --body-file ... [--milestone ...] [--label ...]`.

The API takes a database id, not an issue's number. For a split, add each part to its parent as
a sub-issue, in order:

```sh
id=$(gh api repos/{owner}/{repo}/issues/<part> --jq .id)
gh api -X POST repos/{owner}/{repo}/issues/<parent>/sub_issues -F sub_issue_id="$id"
```

For each *blocked by* mark, use the id of the blocking issue:

```sh
id=$(gh api repos/{owner}/{repo}/issues/<blocking issue> --jq .id)
gh api -X POST repos/{owner}/{repo}/issues/<issue>/dependencies/blocked_by -F issue_id="$id"
```

If either endpoint returns 404, check the issue number and the database id. When both are right,
the GitHub server has no such API, as on some older GitHub Enterprise Server versions. NexKit
then reads no *blocked by* marks there. So open a waiting issue only after the issue it waits for
has merged.

To read the milestones of the repository, and to pick one for an issue:

```sh
gh api repos/{owner}/{repo}/milestones --jq '.[].title'
```

To comment a plan on an issue that nothing blocks, without autopilot:

```sh
gh issue comment <n> --body "/nexkit plan"
```

To name the sub-issues of an issue that you split by hand after NexKit planned it, so that the
issue closes with them (leave out the numbers to take every sub-issue it has):

```sh
gh issue comment <n> --body "/nexkit split #<a> #<b> #<c>"
```

NexKit reads the numbers only from the line that holds the command, so put them on it. The lines
below are a free comment that it does not read, and its reply says so.

To list the open issues, which the check against every open issue reads:

```sh
gh issue list --state open --limit 500
```
