# Write each issue

This page is for step 3 of [request](SKILL.md). It says what each issue holds, so that NexKit can
plan and implement it in one session.

- A title that states the outcome, such as "Reject empty passwords at sign-up".
- **Context**: what exists today, with file paths when known. Name the parts and concepts that the
  change touches in the issue's own words, since triage reads only the issue and its discussion.
  Link a comment or an issue of this repository that holds a needed rule, rather than copy it.
  NexKit gives the linked texts to the plan, implement, fix and review agents, and of a linked
  issue only its text, so link the comment itself when the rule is in a discussion. The parts of
  a split also read the issues above them
  ([Texts an issue links to](../../docs/agents-and-profiles.md#texts-an-issue-links-to)).
- **Expected behaviour**: concrete and observable.
- **Acceptance criteria**: two to five checks that a test in the change or a project check can
  show. NexKit's review runs nothing, so a manual probe is not a criterion. For a flaky failure,
  ask for a test that reproduces the cause every time.

  An issue that covers every case of
  something needs a criterion whose test finds the cases from the code, not from a fixed list,
  and fails on a case that is not covered, so a case that a later issue adds cannot be left out
  unnoticed.

  When the work may prove unneeded, say when to stop with no change, such as "If a commit already
  fixed it, close the issue with that evidence". NexKit then closes the issue with its finding
  ([No change needed](../../docs/stages.md#when-no-change-is-needed)). A criterion never asks for
  fewer words, or a word count to reach by shortening text: a page that must meet a size limit
  splits, as [Structure](../../docs/writing-docs.md#structure) says. Criteria state code behaviour
  only, never approvals or pull request text.
- **Out of scope**, when helpful.
