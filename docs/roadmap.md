# Roadmap

This page is for anyone who needs a feature's milestone or the work under way. After it, you can
tell what is done, what is in progress and where to follow it.

Each feature has one milestone on GitHub, open while the feature is planned or under way and closed
when it is done. *Releases and upkeep* stays open for the work on NexKit itself. Which issues a
milestone holds, and the labels of the rest, are in
[Delivery](delivery.md#labels-and-milestones). What each release changed is in the
[changelog](../CHANGELOG.md).

## Done

*Since* is the release that first had each feature.

| Milestone | What it delivers | Since |
| --- | --- | --- |
| [Review](https://github.com/phuongnse/nexkit/milestone/9?closed=1) | An independent review of each round: findings, a status for each acceptance criterion, the repository's review checklist, and `/nexkit review` of a person's pull request | 1.0 |
| [Checks](https://github.com/phuongnse/nexkit/milestone/10?closed=1) | `setup` and checks with caches, the paths a pull request changed, slow checks, parallel jobs and shards, result files, and skipping what has not changed | 1.0 |
| [Fix rounds and CI failures](https://github.com/phuongnse/nexkit/milestone/11?closed=1) | Bounded automatic fix rounds and diagnosis rounds, CI evidence, and issues for CI failures and flaky runs on the default branch | 1.0 |
| [Merge and conflicts](https://github.com/phuongnse/nexkit/milestone/12?closed=1) | Automatic merge and merges GitHub refused, conflict rounds, keeping a pull request up to date with its base, closing issues and parent issues after a merge | 1.9 |
| [Agents and runtimes](https://github.com/phuongnse/nexkit/milestone/14?closed=1) | Profiles that choose models for each issue; agents as a runtime and a provider, with fallbacks; usage limits; runs again after transient stops | 1.7 |
| [Autopilot](https://github.com/phuongnse/nexkit/milestone/13?closed=1) | Autopilot through every open issue: sweeps, priority, waves and holds, answers and splits, lost runs, and what waits for a person | 4.1 |
| [GitHub App and security](https://github.com/phuongnse/nexkit/milestone/15?closed=1) | Jobs that keep the agent away from writes, secrets named in the configuration, redaction, markers, and writes only as the repository's GitHub App | 1.0 |
| [Setup, status and skills](https://github.com/phuongnse/nexkit/milestone/16?closed=1) | `nexkit init`, `doctor` and `status`, the release the CLI runs, the plugin's skills and the docs for people | 1.0 |
| [Foundation](https://github.com/phuongnse/nexkit/milestone/18?closed=1) | NexKit's own repository, brought to the standard it asks of the repositories it runs on | 6.13 |
| [Engine and hosts](https://github.com/phuongnse/nexkit/milestone/1?closed=1) | The loop's decisions in one engine that any host runs, as [The engine](engine.md) describes, and the GitHub host running only through it | 7.0 |

## Under way

| Milestone | What it delivers | Status |
| --- | --- | --- |
| [Releases and upkeep](https://github.com/phuongnse/nexkit/milestone/17) | Release pull requests, runtime pin updates, docs sweeps, the docs audit, decisions, delivery rules, the review checklist, NexKit's own `.nexkit/config.json` and maintenance skills, and NexKit's own tests and CI: every change to how NexKit is built and kept that no other row names | Always open |
| [Commands and rounds](https://github.com/phuongnse/nexkit/milestone/8) | `/nexkit plan`, `go` and `fix` and their rounds; publishing a change as a pull request; a comment for each run with its progress; the state comment; what an agent reads of its issue | Open |
| [The host only carries out](https://github.com/phuongnse/nexkit/milestone/19) | The GitHub host's decisions about a work item moved into the engine, as [D20](decisions/d20-the-engine-makes-every-decision-about-a-work-item-and-a-host-only-reports-and-carries-out.md) says: one count of each budget, the reasons a person is told, the actions the host carries out by their ids, and the runs it reports lost, with a test that keeps new decisions out of the host | Open |

## Later

- Hosts beyond GitHub, such as an application whose users ask an agent to change what the
  application holds, as [Why](engine.md#why) describes. Each runs the same engine.
