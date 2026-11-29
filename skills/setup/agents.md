# Choose optional agent settings

This page is for step 3 of [setup](SKILL.md). Offer these settings only when the repository or the
user needs them. Each one links the page that says what NexKit does with it.

## Profiles for easy issues

To save cost on easy issues, offer profiles, which give cheaper models to easy issues. Offer a
cheap `standard` profile and a stronger `hard` one, each with a `when` text that describes its
issues in terms an issue shows. Set `default_profile` to the cheapest one. `nexkit init` does not
write profiles, so add them to `.nexkit/config.json` after step 4. Triage picks a profile at every
`/nexkit plan`, the plan comment shows it, and `/nexkit plan <request>` changes it. See
[Profiles](../../docs/agents-and-profiles.md#profiles) and the [configuration](../../docs/configuration.md#profiles).

## Transcripts of a public repository

If the repository is public, say that anyone signed in to GitHub can read its logs and artifacts.
Offer `"transcript": false` to stop storing the agents' transcripts. See
[Logs and transcripts](../../docs/configuration.md#logs-and-transcripts).

## A fallback for a second credential

If the user has a second Claude credential, such as an API key next to the subscription, offer it
as a fallback. Declare another `claude-code` agent,
`"claude-api": {"runtime": "claude-code", "provider": "anthropic", "api_key_secret": "ANTHROPIC_API_KEY"}`,
and add `"fallback": ["claude-api"]` to the `claude` agent. Say that runs on the API key are billed
per token, and that `timeout_minutes` limits each run. See
[Fallback agents](../../docs/configuration.md#fallback-agents).
