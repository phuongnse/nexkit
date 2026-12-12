import ast
import json
import re
import unittest
from pathlib import Path

import nexkit
from nexkit import config
from nexkit.runtimes import (
    DECLARED_SECRETS,
    NAMES_VAR,
    PROVIDERS,
    RUNTIMES,
    SECRET_SLOTS,
    SLOT_VAR,
    secret_names,
    unpack_secrets,
)
from nexkit.runtimes.base import AgentConfigError, Field, reserved
from nexkit.runtimes.claude_code import CREDENTIALS
from tests.support import CLAUDE, OTHER, TEAM, make_config, with_other_runtime


class RegistryTests(unittest.TestCase):
    def test_every_runtime_supports_known_providers_and_every_stage(self):
        for runtime in RUNTIMES.values():
            self.assertTrue(runtime.label and runtime.version and runtime.program, runtime.name)
            self.assertLessEqual(set(runtime.providers), set(PROVIDERS), runtime.name)

    def test_only_runtimes_name_runtimes_and_providers(self):
        # D7: what is specific to a CLI or provider lives in nexkit/runtimes/. The agent's own
        # name, such as `claude`, is the configuration's choice and is not one of these names.
        names = {
            *RUNTIMES,
            *PROVIDERS,
            *(key for provider in PROVIDERS.values() for key in provider.fields),
            *CREDENTIALS,
        }
        root = Path(nexkit.__file__).parent
        found = []
        for path in sorted(root.rglob("*.py")):
            if "runtimes" in path.relative_to(root).parts[:-1]:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    for name in sorted(names):
                        if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", node.value):
                            found.append(f"{path.relative_to(root.parent)}:{node.lineno} {name}")
        self.assertEqual(found, [], "only nexkit/runtimes/ may name a runtime or provider")

    def test_secret_fields_end_in_secret(self):
        for provider in PROVIDERS.values():
            for key, field in provider.fields.items():
                if field.kind == "secret":
                    self.assertTrue(key.endswith("_secret"), key)

    def test_reserved_names(self):
        for name in (
            "GITHUB_TOKEN",
            "GITHUB_ANYTHING",
            "NEXKIT_APP_ID",
            "NEXKIT_AGENT_SECRET_1",
        ):
            self.assertTrue(reserved(name), name)
        self.assertFalse(reserved("GPT_SOL_KEY"))

    def test_the_built_in_agent_needs_no_settings(self):
        cfg = config.validate({"agents": CLAUDE})
        agent = config.agent(cfg, "claude")
        self.assertEqual(
            PROVIDERS[agent["provider"]].secrets(agent), [("CLAUDE_CODE_OAUTH_TOKEN",)]
        )


class AnthropicTests(unittest.TestCase):
    def test_claude_code_gets_the_secret_under_its_own_variable(self):
        from nexkit.agent import stage_spec

        agent = {"runtime": "claude-code", "provider": "anthropic", "api_key_secret": "TEAM_KEY"}
        cfg = config.validate({"agents": {"claude": agent}})
        spec = stage_spec("plan", cfg, "/nonexistent")
        launch = RUNTIMES["claude-code"].launch(agent, spec, {"TEAM_KEY": "sk-ant-x"})
        self.assertEqual(
            launch.env,
            {"ANTHROPIC_API_KEY": "sk-ant-x", "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1"},
        )
        self.assertEqual(PROVIDERS["anthropic"].secrets(agent), [("TEAM_KEY",)])


class RemovedTests(unittest.TestCase):
    CODEX = {
        "runtime": "codex",
        "provider": "azure-openai",
        "endpoint_secret": "AZURE_OPENAI_ENDPOINT",
        "api_key_secret": "GPT_ASTRA_KEY",
    }

    def test_a_removed_runtime_says_what_to_do(self):
        raw = {"agents": {**CLAUDE, "astra": self.CODEX}}
        with self.assertRaisesRegex(
            config.ConfigError,
            "agents.astra.runtime must be one of claude-code: NexKit 4.0.0 removed the codex "
            "runtime; run the stage on a claude-code agent",
        ):
            config.validate(raw)

    def test_a_removed_provider_says_so(self):
        agent = {**TEAM, "provider": "azure-openai"}
        with self.assertRaisesRegex(
            config.ConfigError, "agents.team.provider: NexKit 4.0.0 removed the azure-openai"
        ):
            config.validate({"agents": {**CLAUDE, "team": agent}})


class MultiAgentTests(unittest.TestCase):
    """Several agents, each with its own secret: each job gets only the secrets it needs."""

    RAW = {
        "agents": {**CLAUDE, "team": TEAM},
        "stages": {"triage": {"agent": "team", "model": "haiku"}},
        "default_profile": "claude",
        "profiles": {
            "claude": {
                "when": "x",
                "stages": {"implement": {"model": "opus", "effort": "max"}},
            },
            "team": {"when": "y", "stages": {"implement": {"agent": "team", "model": "sonnet"}}},
        },
    }

    def test_jobs_validate_the_layered_configuration_again(self):
        cfg = config.validate(self.RAW)
        for name in cfg["profiles"]:
            layered = config.with_profile(cfg, name)
            again = config.validate(json.loads(json.dumps(layered)), layered=True)
            self.assertEqual(again, layered, name)

    def test_each_job_gets_only_the_secrets_its_stages_need(self):
        cfg = config.validate(self.RAW)
        plan = [cfg, *(config.with_profile(cfg, name) for name in cfg["profiles"])]
        claude, team = ["CLAUDE_CODE_OAUTH_TOKEN"], ["TEAM_KEY"]
        self.assertEqual(config.secret_names(plan, ["plan", "triage"]), sorted([*claude, *team]))
        self.assertEqual(config.secret_names(plan, ["plan"]), claude)
        other = config.with_profile(cfg, "team")
        self.assertEqual(config.secret_names([other], ["implement"]), team)
        self.assertEqual(config.secret_names([other], ["review"]), claude)

    def test_one_job_holds_at_most_the_slots(self):
        agents = {f"a{n}": {**TEAM, "api_key_secret": f"KEY_{n}"} for n in range(8)}
        profiles = {
            name: {"when": "x", "stages": {"plan": {"agent": name, "model": "m"}}}
            for name in agents
        }
        with self.assertRaisesRegex(config.ConfigError, "The plan stage can need 9 agent secrets"):
            raw = {"agents": {**CLAUDE, **agents}, "profiles": profiles, "default_profile": "a0"}
            config.validate(raw)

    def test_a_fix_round_holds_the_secrets_of_its_change_check_within_the_slots(self):
        # Five secrets for the implement agent and its fallbacks, four for triage's: each job
        # alone fits the slots, but a fix round that carries comments needs both.
        big = {f"big{n}": {**TEAM, "api_key_secret": f"BIG_{n}"} for n in range(5)}
        tri = {f"tri{n}": {**TEAM, "api_key_secret": f"TRI_{n}"} for n in range(4)}
        big["big0"] = {**big["big0"], "fallback": [f"big{n}" for n in range(1, 5)]}
        tri["tri0"] = {**tri["tri0"], "fallback": [f"tri{n}" for n in range(1, 4)]}
        raw = {
            "agents": {**CLAUDE, **big, **tri},
            "stages": {
                "implement": {"agent": "big0", "model": "m"},
                "triage": {"agent": "tri0", "model": "m"},
            },
            "profiles": {"p": {"when": "x", "stages": {}}},
            "default_profile": "p",
        }
        with self.assertRaisesRegex(config.ConfigError, "The fix stage can need 9 agent secrets"):
            config.validate(raw)
        # Without the fallbacks of the implement agent, the two fit.
        raw["agents"]["big0"].pop("fallback")
        config.validate(raw)

    def test_a_plan_holds_the_secrets_of_its_change_check_within_the_slots(self):
        # Five secrets for the plan agent and its fallbacks, and four for the top-level agent,
        # which the check runs without profiles: a plan that comments started needs both.
        big = {f"big{n}": {**TEAM, "api_key_secret": f"BIG_{n}"} for n in range(5)}
        top = {f"top{n}": {**TEAM, "api_key_secret": f"TOP_{n}"} for n in range(4)}
        big["big0"] = {**big["big0"], "fallback": [f"big{n}" for n in range(1, 5)]}
        top["top0"] = {**top["top0"], "fallback": [f"top{n}" for n in range(1, 4)]}
        raw = {
            "agents": {**CLAUDE, **big, **top},
            "agent": "top0",
            "model": "m",
            "stages": {"plan": {"agent": "big0", "model": "m"}},
        }
        with self.assertRaisesRegex(config.ConfigError, "The plan stage can need 9 agent secrets"):
            config.validate(raw)
        raw["agents"]["big0"].pop("fallback")
        config.validate(raw)

    def test_without_profiles_the_change_check_runs_the_top_level_agent(self):
        raw = {"agents": {**CLAUDE, "team": TEAM}, "agent": "team", "model": "m", "stages": {}}
        cfg = config.validate(raw)
        self.assertNotIn("triage", cfg["stages"])
        checker = config.with_check(cfg)
        self.assertEqual(config.stage(checker, "triage")["agent"], "team")
        self.assertEqual(config.stage_minutes(checker, "triage"), 5)
        self.assertEqual(config.secret_names([checker], ["fix", "triage"]), ["TEAM_KEY"])
        # The check's agent counts as used, so its runtime is installed and its secret asked for.
        self.assertIn("team", config.agents_used(cfg))
        self.assertIs(config.with_check(checker), checker)

    def test_stages_may_run_on_another_runtime(self):
        with with_other_runtime():
            cfg = make_config(
                agents={"other": OTHER}, stages={"review": {"agent": "other", "model": "m"}}
            )
            self.assertEqual(config.runtimes(cfg), ["claude-code", "other"])
            self.assertEqual(config.secret_names([cfg], ["review"]), ["OTHER_KEY"])


class SlotTests(unittest.TestCase):
    def test_unpack_moves_slots_to_their_names(self):
        names = ["TEAM_GATEWAY", "TEAM_KEY", "UNSET_ONE"]
        environ = {NAMES_VAR: json.dumps(names), "KEEP": "1"}
        environ.update({SLOT_VAR % i: "" for i in range(1, SECRET_SLOTS + 1)})
        environ.update({SLOT_VAR % 1: "https://gateway.example.com", SLOT_VAR % 2: "key"})
        unpack_secrets(environ)
        self.assertEqual(
            environ,
            {
                NAMES_VAR: json.dumps(names),
                "KEEP": "1",
                "TEAM_GATEWAY": "https://gateway.example.com",
                "TEAM_KEY": "key",
            },
        )
        self.assertEqual(secret_names(environ), {*DECLARED_SECRETS, *names})

    def test_reserved_names_are_never_unpacked(self):
        environ = {NAMES_VAR: '["NEXKIT_APP_ID"]', SLOT_VAR % 1: "token"}
        unpack_secrets(environ)
        self.assertNotIn("NEXKIT_APP_ID", environ)


class FieldTests(unittest.TestCase):
    def check(self, field, value):
        field.check(value, "agents.x.key")

    def test_secret_fields_hold_an_allowlisted_name(self):
        secret = Field("secret")
        self.check(secret, "ANTHROPIC_API_KEY")
        self.check(secret, "GPT_SOL_KEY")
        with self.assertRaisesRegex(AgentConfigError, "the config holds only its name"):
            self.check(secret, "sk-ant-api03-abcdefghijklmnop")
        for name in ("GITHUB_TOKEN", "NEXKIT_APP_ID", "NEXKIT_FUTURE"):
            with self.assertRaisesRegex(AgentConfigError, "reserved for GitHub and NexKit"):
                self.check(secret, name)

    def test_url_fields(self):
        url = Field("url", hosts=(".gateway.example.net", "example.com"))
        for good in ("https://acme.gateway.example.net", "https://example.com/"):
            self.check(url, good)
        bad = [
            "http://acme.gateway.example.net",
            "https://user:pw@acme.gateway.example.net",
            "https://acme.gateway.example.net/openai",
            "https://acme.gateway.example.net?x=1",
            "https://acme.gateway.example.net#x",
            "https://evil.com",
            "https://gateway.example.net.evil.com",
            "https://sub.example.com",
            None,
        ]
        for value in bad:
            with self.subTest(value=value), self.assertRaises(AgentConfigError):
                self.check(url, value)

    def test_string_fields(self):
        with self.assertRaisesRegex(AgentConfigError, "non-empty string"):
            self.check(Field("str"), " ")


if __name__ == "__main__":
    unittest.main()
