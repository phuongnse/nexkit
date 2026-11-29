"""Agent runtimes and model providers, and the only places that list them.

An agent is a runtime paired with a provider and the provider's settings, declared in the
configuration with the names of the secrets it uses. Stages choose an agent by name.
"""

from __future__ import annotations

import json
import os

from .base import reserved
from .claude_code import CREDENTIALS, ClaudeCode
from .providers import Anthropic

RUNTIMES = {runtime.name: runtime for runtime in (ClaudeCode(),)}
PROVIDERS = {provider.name: provider for provider in (Anthropic(),)}
# The agent `nexkit init` writes, and that a configuration from before agents were declared
# adds to keep running on Claude.
DEFAULT_AGENT = {
    "runtime": ClaudeCode.name,
    "provider": Anthropic.name,
    "oauth_token_secret": CREDENTIALS[0],
}
# The secret that agent holds, and how it uses an API key instead.
DEFAULT_SECRET = CREDENTIALS[0]
API_KEY_HINT = f'"api_key_secret": "{CREDENTIALS[1]}" instead of oauth_token_secret'
# Runtimes and providers that earlier releases supported, and what to do instead.
REMOVED = {
    "codex": "NexKit 4.0.0 removed the codex runtime; run the stage on a claude-code agent",
    "azure-openai": "NexKit 4.0.0 removed the azure-openai provider, which only codex used",
}
# The secrets a Claude agent used before agents were declared; the pipeline still declares
# them, so a workflow that passes secrets one by one keeps working with those names.
DECLARED_SECRETS = CREDENTIALS
# route names the secrets a job's stages need in NAMES_VAR, and pipeline.yml reads each
# one by name into a numbered slot of the workflow that runs the job:
# SLOT_VAR % 1 … SLOT_VAR % SECRET_SLOTS.
NAMES_VAR = "NEXKIT_AGENT_SECRETS"
SLOT_VAR = "NEXKIT_AGENT_SECRET_%d"
SECRET_SLOTS = 8


def unpack_secrets(environ=os.environ):
    """Move the job's agent secrets from the pipeline's slots to their own names, so the
    rest of NexKit reads them like locally set variables. Unset ones stay unset."""
    names = json.loads(environ.get(NAMES_VAR) or "[]")
    for index in range(1, SECRET_SLOTS + 1):
        value = environ.pop(SLOT_VAR % index, "")
        if value and index <= len(names) and not reserved(names[index - 1]):
            environ[names[index - 1]] = value


def secret_names(environ=os.environ):
    """The names of every agent secret this job may hold."""
    names = json.loads(environ.get(NAMES_VAR) or "[]")
    return {*CREDENTIALS, *names}
