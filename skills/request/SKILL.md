---
name: request
description: Turn an idea into small, well-scoped GitHub issues that the NexKit pipeline can plan and implement, with the sub-issues, blocked-by relationships and milestone that NexKit's autopilot reads. Use when the user wants to request a change, file work for NexKit, break a large feature or a milestone into issues, or check whether work is ready to start.
---

# Request a change through NexKit

This page is for a person who wants NexKit to make a change. After it, the user has issues that
one agent session can finish and test, with the milestone and *blocked by* relationships that
autopilot reads. Issue size decides whether a run succeeds, since NexKit implements one issue per
session.

1. **Understand the change.** Ask what should behave differently and how the user would check
   it. Read the relevant code, so the issue names real files, commands and behaviour.

2. **Size it.** A good issue changes one behaviour, touches a handful of files and can be
   verified by the project's tests. Split a bigger
   idea into parts, each useful on its own and each leaving the default branch working when merged
   alone ([Automatic merge](../../docs/merges-and-waits.md#automatic-merge)). The list order is not
   a dependency; step 5 says when a part waits.

3. **Write each issue** as [Write each issue](issues.md) says: a title that states the outcome,
   its context, expected behaviour, acceptance criteria and, when helpful, what is out of scope.

4. **Check autopilot.** Read `.nexkit/config.json`. With `autopilot.enabled`, NexKit takes the
   open issues of the earliest open milestone (`autopilot.scope` `"milestone"`, the default), or
   every open issue (`null`), by milestone in due-date order, then those without one. It takes
   only the issues it trusts ([Vouching for an issue](../../docs/autopilot.md#vouching-for-an-issue));
   an issue opened by someone with write access is trusted. Give each issue its milestone, and ask
   the user which one when unclear ([GitHub commands](github.md)).

   With `null`, an issue starts as
   soon as it is open and nothing blocks it, so open only issues that may start. Autopilot starts
   nothing for an issue with a label that `"hold": true` gives
   ([Autopilot](../../docs/autopilot.md#autopilot)). A pull request takes its issue's milestone and
   labels, except those with `"hold": true` ([The pull request NexKit opens](../../docs/stages.md#the-pull-request-nexkit-opens)), so give each
   issue the labels its change should carry.

5. **Decide what waits for what.** Mark an issue *blocked by* another open issue when, and only
   when:
   - its acceptance criteria check behaviour that the other issue delivers, such as each step of
     a journey and the step before it; or
   - it needs something new that the other issue adds: code, an API, a schema, a test helper or
     a lint rule that its checks will meet. When two open issues need the same new thing, one
     builds it and the other waits for it.

   An issue that must run after the rest of its milestone, such as a docs sweep, needs no marks
   when `autopilot.labels` gives a label a `wave`. Give it the label of a higher wave. New issues
   and the parts of a split then hold it back by themselves. A label
   that the repository lists in `autopilot.priority` puts an issue first, also without a
   milestone. `bug` counts only once the repository lists it there
   ([Autopilot](../../docs/autopilot.md#autopilot)).

   Touching the same files, or a tidier order, is no reason to wait. A fix round merges the base
   branch, and only `conflicts.auto_resolve` starts it by itself
   ([Conflicts with the base branch](../../docs/merges-and-waits.md#conflicts-with-the-base-branch)).
   Nor is a new case of something that another issue covers in every case: that issue's test
   finds it. Keep marks narrow: an unneeded one slows the work.

   Check each new issue against every open issue in autopilot's scope, or every open issue
   without autopilot ([GitHub commands](github.md)), not only this request's other parts. Give each mark its own line, `Depends on #N: <what this issue uses from #N>`. A mark
   that no line explains is not made, though the marks that autopilot makes when it splits a plan
   need no line. An issue that needs something that no open issue adds, and the code lacks, waits
   until an issue for that thing exists.

6. **Check that the work is ready** when you break down a milestone or a large request. Sort
   each thing the work needs: already in the code; being built by an open issue, which the new
   issue waits for; or built by nobody, which this work includes or waits for. Before creating
   anything, report *ready*, *ready with waits* (which issues wait for which) or *not ready*
   (what must exist first). Then show the drafts and adjust them with the user.

7. **Create the issues and their relationships.** NexKit and autopilot read GitHub's own
   relationships, never text such as "Depends on #12". Create each issue, sub-issue and
   *blocked by* mark that step 5 allows, with the commands in [GitHub commands](github.md). Add
   an issue's relationships right after creating it, since with autopilot opening an issue starts
   a sweep. Write the `Depends on #N: …` line beside each relationship, never in its place.
   Issues without a *blocked by* mark can run at the same time. NexKit does not check how
   issues are written.

   After you file sub-issues of an issue that NexKit planned already, a writer comments
   `/nexkit split` on it, with their numbers or none for every sub-issue. Without it, a person
   closes it.

8. **Start the pipeline.** With autopilot on, the user does nothing for an issue that autopilot
   takes: it plans the issue once nothing blocks it, and starts `/nexkit go` on a plan that needs
   nobody. Autopilot leaves untrusted issues to a person, and held ones until a person
   removes the label that holds each. A writer who has read one comments `/nexkit trust`
   ([Vouching for an issue](../../docs/autopilot.md#vouching-for-an-issue)). `nexkit status`
   lists untrusted issues under *Needs a person* and shows held ones as `held`
   ([Autopilot](../../docs/autopilot.md#autopilot)).

   Without autopilot,
   and only if the user wants to, comment `/nexkit plan` on each issue that nothing blocks
   ([GitHub commands](github.md)). A person with write access then reviews the plan and comments
   `/nexkit go` to implement it.
