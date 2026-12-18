# Move an issue on by hand

This page is for a person with autopilot on who wants to move one issue on by a step without waiting for a sweep. After it, you can dispatch that step. [Configuring autopilot](autopilot.md) says what autopilot does with each issue.

## Move an issue on by hand

Dispatch `step` with the issue's number to move it on by one step:

```sh
gh workflow run nexkit.yml -f command=step -f number=<issue>
```

The run does what a sweep would send the issue, after reading it again. It changes nothing when the issue is closed, is a pull request, is out of scope or has no step to take. It runs in the issue's own queue and applies no `max_parallel`. After a split, it starts a sweep. It runs only with `autopilot.enabled` (see [Step runs](work-without-a-command.md#step-runs)).
