# Dependabot advisories

This page is for the owner who wants autopilot to open issues for Dependabot alerts. After it, you can turn that on and know what the issues hold and what the permission needs. [Configuring autopilot](autopilot.md) says how autopilot takes the issues it opens.

## Turn on Dependabot advisories

Autopilot can turn Dependabot alerts into issues, without a relay of your own:

```json
"autopilot": {"enabled": true, "dependabot": "high"}
```

Each sweep then opens one issue for each advisory of an open alert at or above that severity. It is opened as NexKit's App, in no milestone, with a marker of the advisory id. Its text names the advisory, the packages, their manifests and the patched versions, and mentions `notify`. Autopilot takes it in every scope, whatever `autopilot.priority` lists. It is labelled `bug` and `nexkit:dependabot`. `autopilot.priority` orders it by the higher-ranked of those two labels that the list names (see [Order issues and steer them with labels](autopilot.md#order-issues-and-steer-them-with-labels)).

- An advisory that an open issue marks gets no other issue, whatever its alerts.
- A sweep opens at most five, so the first sweep on a repository with old alerts stays short. The next sweeps open the rest. It reads the oldest 100 alerts of those severities.
- A split of such an issue keeps its parts in scope, without a milestone.
- The issue holds the advisory's summary, the packages, manifest paths and version ranges whole as quoted text, with `<` and `>` shown as `‹` and `›`. Its title holds only the packages, the advisory's id and its severity, such as `Dependabot: lodash (GHSA-aaaa-bbbb-cccc, high)`. A title past GitHub's 256 characters is cut at a word boundary and ends with "(cut: the issue's first line holds it whole)"; the body then opens with the whole title. The agent asks a person about a package with no patched version, so such a plan waits for one.
- A closed issue leads to no other for the same alerts, so a fix that an alert outlives is not repeated. A day after it closed, one comment on it mentions `notify`. Reopen the issue or dismiss the alerts. An alert no issue covered, such as one in another manifest, opens a new issue that links the closed one.

This takes the App's *Dependabot alerts: read* permission, which NexKit asks for only in a sweep with this setting and in a token of its own. `nexkit init` does not grant it: add it on the App's settings page and accept it on the installation (see [The GitHub App](configuration.md#the-github-app)).

Without the permission, or with alerts turned off for the repository, the sweep opens nothing and the rest of its work goes on. It leaves a `nexkit/dependabot` commit status on the default branch's tip. The status turns green once a sweep can read the alerts. `nexkit status` shows the status under *Needs a person*, and `nexkit doctor` reports it. The status belongs to one commit, so on a new tip nothing shows until the next sweep looks. `nexkit doctor` also asks GitHub whether alerts are on, and with `--app-id ID --app-private-key FILE` it checks the permission itself.
