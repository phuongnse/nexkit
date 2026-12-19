# Decisions

This page is for anyone who changes a rule or makes a choice that is costly to undo. After it, you
can find the decision that shapes a rule, with its status.

Each decision has its own file in the `decisions/` folder. [Writing the docs](writing-docs.md#decisions) says what a decision is, what each
status means, how a superseded decision is listed and when a change needs one.

| Decision | Title | Status |
| --- | --- | --- |
| [D1](decisions/d1-state-lives-only-on-github.md) | State lives only on GitHub | Agreed |
| D2 | NexKit writes only as the App | Superseded by [D13](decisions/d13-the-pipeline-writes-as-the-app-and-maintenance-jobs-with-the-actions-token.md), [last text](https://github.com/phuongnse/nexkit/blob/98397c7f45cc0e5cc09efb2c76673005074e0c97/docs/decisions/d2-nexkit-writes-only-as-the-app.md) |
| [D3](decisions/d3-agent-jobs-hold-no-write-token.md) | Agent jobs hold no write token | Agreed |
| D4 | Outside text is untrusted | Superseded by [D19](decisions/d19-outside-text-is-untrusted-and-a-ticked-checkbox-keeps-a-comment-nexkits.md), [last text](https://github.com/phuongnse/nexkit/blob/51434e2c6b690822e49ee9ddb97ad0b0667345e9/docs/decisions/d4-outside-text-is-untrusted.md) |
| [D5](decisions/d5-agents-cannot-change-the-pipeline.md) | Agents cannot change the pipeline | Agreed |
| D6 | Agent errors never retry | Superseded by [D15](decisions/d15-agent-errors-and-blocked-results-never-retry-automatically.md), [last text](https://github.com/phuongnse/nexkit/blob/b67a4b38aa93bad08b76f8307f21e85d532eb737/docs/decisions/d6-agent-errors-never-retry.md) |
| [D7](decisions/d7-one-tested-runtime-claude-code.md) | One tested runtime, Claude Code | Agreed |
| [D8](decisions/d8-standard-library-only.md) | Standard library only | Agreed |
| D9 | Pins live in one place | Superseded by [D14](decisions/d14-every-pin-has-one-source.md), [last text](https://github.com/phuongnse/nexkit/blob/65f09a6257f73e9982a687224abb4472bd4c5bbb/docs/decisions/d9-pins-live-in-one-place.md) |
| D10 | An engine decides, hosts carry out | Superseded by [D20](decisions/d20-the-engine-makes-every-decision-about-a-work-item-and-a-host-only-reports-and-carries-out.md), [last text](https://github.com/phuongnse/nexkit/blob/8ce1eb0d2a7ef3be64facf80fb7f1a275aa402f8/docs/decisions/d10-an-engine-decides-hosts-carry-out.md) |
| D11 | NexKit works its own issues on a release | Superseded by [D24](decisions/d24-a-release-ships-after-its-prerelease-passed-the-sandbox-and-nexkits-own-repository-pins-releases-only.md), [last text](https://github.com/phuongnse/nexkit/blob/502f38c3b8edfaae17db7817aba65b0f560cd801/docs/decisions/d11-nexkit-works-its-own-issues-on-a-release.md) |
| [D12](decisions/d12-a-host-runs-the-engine-as-a-program-or-over-http.md) | A host runs the engine as a program or over HTTP | Agreed |
| [D13](decisions/d13-the-pipeline-writes-as-the-app-and-maintenance-jobs-with-the-actions-token.md) | The pipeline writes as the App, and maintenance jobs with the Actions token | Agreed |
| [D14](decisions/d14-every-pin-has-one-source.md) | Every pin has one source | Proposed |
| [D15](decisions/d15-agent-errors-and-blocked-results-never-retry-automatically.md) | Agent errors and blocked results never retry automatically | Proposed |
| [D16](decisions/d16-the-engine-assumes-no-host-and-no-kind-of-change.md) | The engine assumes no host and no kind of change | Agreed |
| D17 | The state document changes in place until the engine is stable | Superseded by [D18](decisions/d18-every-change-to-the-state-document-raises-its-schema-version.md), [last text](https://github.com/phuongnse/nexkit/blob/7478ad4a7787fc35feb005ceaed7e717c560880b/docs/decisions/d17-the-state-document-changes-in-place-until-the-engine-is-stable.md) |
| [D18](decisions/d18-every-change-to-the-state-document-raises-its-schema-version.md) | Every change to the state document raises its schema version | Proposed |
| [D19](decisions/d19-outside-text-is-untrusted-and-a-ticked-checkbox-keeps-a-comment-nexkits.md) | Outside text is untrusted, and a ticked checkbox keeps a comment NexKit's | Proposed |
| [D20](decisions/d20-the-engine-makes-every-decision-about-a-work-item-and-a-host-only-reports-and-carries-out.md) | The engine makes every decision about a work item, and a host only reports and carries out | Proposed |
| [D21](decisions/d21-a-fix-for-one-case-of-a-kind-goes-through-the-kinds-one-mechanism.md) | A fix for one case of a kind goes through the kind's one mechanism | Agreed |
| [D22](decisions/d22-every-stop-of-a-persons-action-is-shown-to-them-with-why-and-the-step-to-take.md) | Every stop of a person's action is shown to them, with why and the step to take | Agreed |
| D23 | A release ships only after its prerelease ran on NexKit's own repository | Superseded by [D24](decisions/d24-a-release-ships-after-its-prerelease-passed-the-sandbox-and-nexkits-own-repository-pins-releases-only.md), [last text](https://github.com/phuongnse/nexkit/blob/050c78553db04451a531047dc1787ba48b6b8b53/docs/decisions/d23-a-release-ships-only-after-its-prerelease-ran-on-nexkits-own-repository.md) |
| [D24](decisions/d24-a-release-ships-after-its-prerelease-passed-the-sandbox-and-nexkits-own-repository-pins-releases-only.md) | A release ships after its prerelease passed the sandbox, and NexKit's own repository pins releases only | Agreed |
| [D25](decisions/d25-work-is-recorded-before-its-dispatch-and-the-sweep-alone-sends-again-what-no-run-carries-out.md) | Work is recorded before its dispatch, and the sweep alone sends again what no run carries out | Agreed |
