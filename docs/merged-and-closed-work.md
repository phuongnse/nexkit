# Merged and closed work

This page is for people whose NexKit pull requests merge or close. After it, you know what NexKit does after a merge, which branches of closed work it deletes, and what happens when a person closes an issue or a pull request while its round runs.

## After the merge

After an automatic merge, NexKit closes the issue that the pull request implements, unless GitHub closed it first through the pull request's `Closes` line. Before it closes the issue, NexKit comments that it merged the pull request, with the merge commit. GitHub's close can land while NexKit closes the issue, and GitHub then refuses NexKit's close. NexKit reads the issue again. A closed issue counts as closed, parents included, with nothing left for a person. Any other failed close is named in the round's comment, which asks a person to close the issue.

When the repository's *Automatically delete head branches* setting (`delete_branch_on_merge`, under **Settings → General → Pull Requests**) is on, NexKit deletes the pull request's head branch, if GitHub has not. It deletes only a `nexkit/issue-<number>` branch of this repository, never the base branch. It keeps a branch that an open pull request targets or another comes from, since deleting it would close that pull request. When the delete fails, the round's comment says why and that the branch stays. The merge and the issue's close stay. With the setting off, every branch stays.

### Branches of closed work

NexKit deletes the branches of work it closes without a merge, and a sweep takes the rest. The same setting and the same guards apply when NexKit closes its own pull request without merging it. These cases are `already_on_base`, a pull request that a split superseded, and one whose issue autopilot closed because the plan after a round found that no change is needed.

NexKit keeps a branch that another open pull request comes from, as it does after a merge. A person who closes a NexKit pull request leaves its branch. So does an issue that closes while its pull request stays open, as `merge_issue_closed` does, for a person to decide.

Each sweep then picks up what is left. It deletes up to three `nexkit/issue-<number>` branches whose issue is closed and whose pull requests are all closed or merged. It keeps a branch that an open pull request targets, and one with no pull request. It also keeps one that moved after its pull request ended, since nothing else holds those commits. GitHub can restore any other from its pull request. A branch it could not delete gets one comment on its issue that says why, and stays until a person acts.

## An issue closed while its round runs

NexKit checks that the issue is open when a command starts, and checks again before it acts on the issue. When a person closed the issue while a plan or `/nexkit go` ran, `publish` pushes no branch, opens no pull request and posts no plan. The run's comment says that the issue closed while the round ran and that nothing was published (outcome `issue_closed`). Nobody is mentioned, and autopilot starts no further round for the issue. When the issue is reopened, it waits for a person, since nothing changed since `/nexkit go` started.

NexKit still holds that round as running, so it starts no command for the issue. The person deletes the `### NexKit state` comment of the issue, which NexKit stores again with the item's next run, then comments `/nexkit plan`.

A pull request whose issue is closed is never merged automatically. The round's comment says so, and the pull request stays open for a person to merge or close (outcome `merge_issue_closed`). `notify` mentions its people.

Every merge first reads the pull request itself. One that a person merged or closed first may have closed its issue through its `Closes` line. It ends the round as `pull_closed`, and nobody is mentioned. A merge that GitHub refused because one landed while NexKit tried also ends as `pull_closed`. A pull request reopened after such a round waits for a person. Reopening it starts nothing by itself, and an approval merges it only while the item still waits for its merge. The person pushes a new commit to it and comments `/nexkit review`.

A NexKit pull request that a person closes after its round, with no merge, leaves its issue waiting for a person. NexKit still holds the item as ready and starts no command for it. The person reopens the pull request, or deletes the `### NexKit state` comment of the issue and comments `/nexkit plan`, or closes the issue.
