"""Command line entry point.

`init`, `doctor` and `status` are for people working in a repository. The other commands are the
steps of the reusable GitHub Actions pipeline and read their inputs from the environment.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

import nexkit

from . import __version__, python_error, python_supported, scaffold
from . import config as configuration
from .runtimes import DEFAULT_SECRET, RUNTIMES
from .status import MERGES

# The time a maintain job has for its work, beyond any wait for paused commands.
MAINTAIN_MINUTES = 15


def _output(**values):
    """Write step outputs for GitHub Actions (or print them when run locally)."""
    path = os.environ.get("GITHUB_OUTPUT")
    lines = []
    for key, value in values.items():
        text = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"))
        delimiter = f"EOF_{uuid.uuid4().hex}"
        lines.append(f"{key}<<{delimiter}\n{text}\n{delimiter}\n")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.writelines(lines)
    else:
        sys.stdout.writelines(lines)


def _shards():
    """What the `shards` job found for a round's sharded checks: {"counts", "skipped"}, or
    {} when no check is sharded or the job did not run."""
    try:
        found = json.loads(os.environ.get("NEXKIT_SHARDS") or "{}")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _decision():
    decision = json.loads(os.environ["NEXKIT_DECISION"])
    skipped = _shards().get("skipped")
    if skipped and isinstance(skipped, list) and os.environ.get("NEXKIT_CONFIG"):
        # Shards that the `shards` job found unaffected, beside the checks route skipped:
        # only shards, never another check.
        cfg = json.loads(os.environ["NEXKIT_CONFIG"])
        shards = {
            name
            for check in cfg.get("checks") or []
            if isinstance(check, dict) and isinstance(check.get("shards"), dict)
            for name in configuration.shard_names(check)
        }
        own = [s for s in skipped if isinstance(s, dict) and s.get("name") in shards]
        decision["skipped_checks"] = [*(decision.get("skipped_checks") or []), *own]
    return decision


def _as_app(cfg):
    """`cfg`, with what its GitHub App writes counted as NexKit's from now on."""
    from .state import use_app

    use_app(configuration.app_login(cfg))
    return cfg


def _config():
    # The configuration from `route`, with the run's profile already applied, and each
    # sharded check as the shards that the `shards` job counted.
    from .checks import expand

    cfg = configuration.validate(json.loads(os.environ["NEXKIT_CONFIG"]), layered=True)
    return _as_app(expand(cfg, _shards().get("counts")))


def _gh():
    from .github import GitHub

    return GitHub()


def cmd_init(args):
    from .app import AppError

    # Before anything else: a new App should not come from a run that then stops.
    if not args.force:
        scaffold.refuse_existing(args.repo)
    try:
        github_app, app_lines = scaffold.github_app(
            args.repo,
            slug=args.app_slug,
            app_id=args.app_id,
            key_file=args.app_private_key,
            name=args.app_name,
        )
    except AppError as exc:
        print(f"nexkit: {exc}", file=sys.stderr)
        return 1
    written = scaffold.init(
        args.repo,
        checks=args.check,
        setup=args.setup,
        model=args.model,
        kit_repo=args.kit_repo,
        kit_ref=args.kit_ref,
        force=args.force,
        check_timeouts=args.check_timeout,
        check_slow=args.check_slow,
        check_results=args.check_results,
        check_groups=args.check_group,
        check_unaffected=args.check_unaffected,
        parallel_checks=args.parallel_checks,
        notify=args.notify,
        evidence=args.evidence_artifact,
        after_workflows=args.after_workflow,
        watch_workflows=args.watch_workflow,
        last_label=args.last_in_milestone_label,
        github_app=github_app,
    )
    for path in written:
        print(f"wrote {path}")
    for line in app_lines:
        print(line)
    if args.last_in_milestone_label:
        line = scaffold.ensure_label(args.repo, args.last_in_milestone_label)
        if line:
            print(line)
    for line in scaffold.ensure_own_labels(args.repo):
        print(line)
    print(
        "Next: review the files, set the secret each agent in .nexkit/config.json names "
        f"(gh secret set {DEFAULT_SECRET}), commit both files to the default branch, "
        "then run 'nexkit doctor'."
    )
    return 0


def cmd_doctor(args):
    if bool(args.app_id) != bool(args.app_private_key):
        print("nexkit: --app-id and --app-private-key go together", file=sys.stderr)
        return 2
    findings = scaffold.doctor(args.repo, args.app_private_key, args.app_id)
    for ok, message in findings:
        print(f"{'✓' if ok else '✗'} {message}")
    return 0 if all(ok for ok, _ in findings) else 1


def cmd_status(args):
    from .github import GitHub, GitHubError
    from .status import collect, render, to_json

    repository = args.repository or scaffold.repository_of(args.repo)
    if not repository:
        print(
            "nexkit: cannot tell the GitHub repository; pass --repository OWNER/REPO",
            file=sys.stderr,
        )
        return 2
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or scaffold.gh_token()
    if not token:
        print("nexkit: sign in with 'gh auth login' or set GITHUB_TOKEN", file=sys.stderr)
        return 2
    gh = GitHub(repository=repository, token=token)
    try:
        cfg, source = _status_config(gh, args)
    except (configuration.ConfigError, GitHubError) as exc:
        # Without the configuration, NexKit's App and the trusted workflows are unknown, and
        # every judgement of trust would be wrong.
        print(f"nexkit: status judges nothing without a configuration: {exc}", file=sys.stderr)
        return 1
    progress = Progress(sys.stderr)
    try:
        data = collect(gh, _as_app(cfg), merges=args.merges, progress=progress)
    except GitHubError as exc:
        progress.close()
        print(f"nexkit: {exc}", file=sys.stderr)
        return 1
    progress.close()
    data["configuration"] = source
    print(to_json(data) if args.json else render(data))
    return 0


class Progress:
    """How far `nexkit status` got, on stderr: one line that changes on a terminal, a line
    for each step otherwise, such as in a log."""

    def __init__(self, stream):
        self.stream = stream
        self.terminal = stream.isatty()
        self.shown = False

    def __call__(self, text):
        if self.terminal:
            self.stream.write(f"\r\033[Kstatus: {text}…")
            self.shown = True
        else:
            self.stream.write(f"status: {text}\n")
        self.stream.flush()

    def close(self):
        if self.shown:
            self.stream.write("\r\033[K")
            self.stream.flush()
            self.shown = False


def _status_config(gh, args):
    """(configuration, where it comes from) for `nexkit status`: the one on the default
    branch, which the pipeline uses, read through the API; with `--local-config`, the
    checkout's. A checkout whose file differs from the default branch's gets a warning."""
    path = configuration.CONFIG_PATH
    if args.local_config:
        return configuration.load(args.repo), {"path": path, "from": "checkout"}
    branch = gh.default_branch()
    text = gh.file_text(path, branch)
    if text is None:
        raise configuration.ConfigError(
            f"{path} is not on `{branch}`; commit it there, or pass --local-config to use "
            "this checkout's"
        )
    where = f"the {path} on `{branch}`"
    raw = configuration.parse(text, where)
    try:
        cfg = configuration.validate(raw)
    except configuration.ConfigError as exc:
        raise configuration.ConfigError(f"{where} is not valid: {exc}") from None
    local = Path(args.repo) / path
    if local.is_file():
        try:
            same = configuration.parse(local.read_text(encoding="utf-8")) == raw
        except (configuration.ConfigError, OSError, UnicodeDecodeError):
            same = False
        if not same:
            print(
                f"warning: {path} in this checkout differs from the one on `{branch}`; status "
                f"judges with the one on `{branch}`, as the pipeline does (--local-config "
                "uses this checkout's)",
                file=sys.stderr,
            )
    return cfg, {"path": path, "from": "default_branch", "branch": branch}


def _refused_dispatch(args, decision, inputs):
    """(decision, config) for a sweep after `route` refused a command that NexKit started
    by itself, with autopilot on, or None. The sweep waits for this run to end, then finds
    that the command never ran and starts it once more, instead of an hourly sweep finding
    it later."""
    from .maintain import enabled
    from .route import auto_kinds

    if decision["action"] != "none" or not inputs:
        return None
    if not auto_kinds(inputs.get("auto")) - {"false"}:
        return None
    if inputs.get("command") in ("autopilot", "resume"):
        return None
    run_id = os.environ.get("GITHUB_RUN_ID") or ""
    try:
        cfg = configuration.load(args.repo)
    except configuration.ConfigError:
        return None
    if not run_id.isdigit() or not enabled("lost", cfg):
        return None
    found = {"action": "maintain", "task": "lost", "after": int(run_id)}
    number = str(inputs.get("number") or "")
    if number.isdigit():
        # So that the task can store the refusal in autopilot's record of the command.
        found["number"] = int(number)
    return {**found, "reason": decision["reason"]}, cfg


def cmd_app(args):
    """The names of the App's secrets, for the step that mints `route`'s token. A run that
    has no App stops here: without a token it cannot even reply. `--no-token` says what to
    do when GitHub gave no token."""
    if args.no_token:
        print(f"::error::{configuration.NO_TOKEN}")
        return 1
    try:
        found = configuration.read_app(args.repo)
    except configuration.ConfigError as exc:
        print(f"::error::{exc}")
        return 1
    _output(**{key: found[key] for key in configuration.APP_SECRETS})
    return 0


def _take(gh, cfg, event_name, event):
    """Take the events of the work item whose group this run joins from their sources
    (`host.take`), before the run's own work, so that a command whose run GitHub replaced is
    answered by the run that ran
    (docs/github-host.md#take-and-store-events-one-at-a-time). An open item with no state
    comment first stores its first state as a new work item
    (`host.store_created`). A run in a group of its own takes nothing. The engine refusing an
    event, a state comment that someone else changed (a writer's `/nexkit plan` or `/nexkit go`
    then sets it aside in `route`, and stores the first state again), a state that cannot be
    stored, or GitHub failing while the sources are read, only warns: the run goes on. Raises
    `item_state.Moved` when every write lost. Gives what `host.take` stored,
    [(event, actions, why)], for `route` to carry out the run's own command from, or None when
    nothing was taken."""
    from . import host, item_state
    from .github import GitHubError
    from .route import limited_handover, queue_item

    number = queue_item(gh, event_name, event)
    if number is None:
        return None
    try:
        if host.store_created(gh, cfg, number):
            print(f"Stored the first state of #{number} as a new work item.")
        taken = host.take(gh, cfg, number)
    except (host.Refused, item_state.StateError, GitHubError) as exc:
        if isinstance(exc, GitHubError) and limited_handover(
            event_name, event, exc, cfg, datetime.now(UTC)
        ):
            # A writer's command that GitHub's rate limit stopped: the run waits for the reset
            # in its `maintain` job (`route_event`), and goes on with no state of the item here.
            raise
        print(f"::warning::Could not take the events of #{number} from their sources: {exc}")
        return None
    print(f"Took {len(taken)} event(s) of #{number} from their sources.")
    return taken


def limited_minutes(decision):
    """The whole minutes from the time `route` saw GitHub's rate limit to its reset, for the
    `maintain` job that sleeps for it: none for a reset that had passed, that is unknown or that
    is farther than `route.LIMITED_WAIT`, which the job does not sleep for."""
    from .route import LIMITED_WAIT
    from .usage import parse_iso

    reset, at = parse_iso(decision["reset"]), parse_iso(decision["at"])
    if not reset or not at or reset - at > LIMITED_WAIT:
        return 0
    return max(0, int((reset - at).total_seconds() // 60))


def held_minutes(decision):
    """The whole minutes that the `maintain` job sleeps for a hand-over of `route.HELD`: those to
    GitHub's rate limit reset (`limited_minutes`), or `route.HELD_WAIT` when GitHub gave none."""
    from .route import HELD_WAIT

    if decision["rate_limited"] and decision["reset"]:
        return limited_minutes(decision)
    return int(HELD_WAIT.total_seconds() // 60)


def route_event(gh, loaded, problem, event_name, event):
    """(decision, configuration) for the run's own event: it takes the item's events
    (`_take`), routes the event and applies the profile and the skipped checks, which
    `cmd_route` then carries out. The configuration is None for a decision that starts nothing.
    A writer's comment command that GitHub's rate limit stops anywhere in it, with a reset that
    the run waits for (`route.limited_stop`), gives the decision that hands it to the `maintain`
    job of this run (`route.limited_handover`), with the loaded configuration, and writes
    nothing: GitHub refuses calls until the reset. Any other error is raised, as before. Raises
    `item_state.Moved` when every write of the item's state lost."""
    from .github import GitHubError
    from .route import config_error, limited_handover, route, skip_unaffected, with_profile

    cfg = None
    try:
        taken = _take(gh, loaded, event_name, event) if loaded else None
        decision = route(
            gh,
            event_name,
            event,
            event.get("inputs") or {},
            cfg=loaded,
            taken=taken,
            problem=problem,
        )
        if decision["action"] != "none":
            if problem:
                decision = {
                    "action": "none",
                    "reason": config_error(problem),
                    "reply_to": decision.get("target"),
                }
            else:
                decision, cfg = with_profile(gh, decision, loaded)
                decision = skip_unaffected(gh, decision, cfg)
    except GitHubError as exc:
        handed = limited_handover(event_name, event, exc, loaded, datetime.now(UTC))
        if handed is None:
            raise
        print(f"::warning::GitHub's rate limit stopped this command, which waits for it: {exc}")
        return handed, loaded
    return decision, cfg


def cmd_route(args):
    from . import item_state, progress
    from .checks import all_skipped, check_jobs, check_matrix, sharded
    from .github import GitHubError
    from .maintain import TASKS, enabled, longest_reach
    from .route import HELD, LIMITED, parse_command

    gh = _gh()
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    # First, since `route` reads NexKit's comments, which its App wrote.
    loaded, problem = None, None
    try:
        loaded = _as_app(configuration.load(args.repo))
    except configuration.ConfigError as exc:
        problem = exc
    minted = os.environ.get("NEXKIT_APP_SLUG")
    if loaded and minted and minted != loaded["github_app"]["slug"]:
        # NexKit would not recognise its own comments, so no state would count.
        print(
            f"::error::github_app.slug is {loaded['github_app']['slug']}, but the App's key "
            f"belongs to {minted}; correct {configuration.CONFIG_PATH}"
        )
        return 1
    try:
        decision, cfg = route_event(gh, loaded, problem, os.environ["GITHUB_EVENT_NAME"], event)
    except item_state.Moved:
        print(
            "::error::Every write of the item's state lost to another; its events stay at "
            "their source for the next run."
        )
        return 1
    if decision["action"] == "maintain" and not enabled(decision["task"], cfg):
        keys = " and ".join(TASKS[decision["task"]])
        reply = decision.get("reply_to")
        decision = {"action": "none", "reason": f"Nothing to do: {keys} off", "reply_to": reply}
    print(json.dumps(decision, indent=2))
    if decision["action"] == "none" and decision.get("reply_to"):
        reason = decision["reason"]
        if loaded and not problem:
            # Without autopilot, the reply says when the issue changed since its plan, but only
            # where a writer's `/nexkit plan` would work: on an open issue, to a person who can
            # write (a reply never names a command that the same cause refuses).
            reason += _change_notice(
                gh,
                loaded,
                decision["reply_to"],
                reply=True,
                actor=_actor(event),
                item=_queue_item(gh, event),
                command=parse_command((event.get("comment") or {}).get("body"))[0],
            )
        try:
            gh.comment(decision["reply_to"], reason)
        except GitHubError as exc:
            print(f"Could not reply: {exc}", file=sys.stderr)
    if decision.get("also_reply"):
        # The reply to the run's own command, which this run did not start.
        try:
            gh.comment(decision["also_reply"]["to"], decision["also_reply"]["reason"])
        except GitHubError as exc:
            print(f"Could not reply: {exc}", file=sys.stderr)
    refused = _refused_dispatch(args, decision, event.get("inputs"))
    if refused:
        decision, cfg = refused
        print(f"Starting an autopilot sweep after this run: {decision['reason']}")
    if decision["action"] == "maintain":
        # A run that waits for paused commands needs the wait and time to start them.
        waits = decision["task"] == "resume"
        minutes = longest_reach(cfg) + MAINTAIN_MINUTES if waits else MAINTAIN_MINUTES
        if decision["task"] == LIMITED:
            # The job sleeps until a near reset (`maintain.limited_command`), and a minute more.
            minutes = MAINTAIN_MINUTES + limited_minutes(decision) + 1
        elif decision["task"] == HELD:
            # The job sleeps until the reset or `HELD_WAIT` (`held_action`), and a minute more.
            minutes = MAINTAIN_MINUTES + held_minutes(decision) + 1
        _output(action="maintain", decision=decision, config=cfg, maintain_timeout=str(minutes))
        return 0
    if decision["action"] == "none":
        _output(action="none", decision=decision, config={})
        return 0
    # The run comment says why the run started; no GitHub read here stops the run.
    decision["started_by"] = progress.started_by(gh, decision)
    if decision["action"] == "implement" and not decision.get("pr") and loaded:
        # A `/nexkit go` implements the plan as it was: without autopilot, its run comment says
        # when the issue changed after that plan.
        decision["changed"] = _change_notice(gh, loaded, decision["issue"])
    progress.start(gh, decision)
    _show_skipped(decision)
    # Each stage may run on its agent and then on each fallback in turn.
    agent_minutes = configuration.stage_minutes(cfg, decision["action"])
    if decision["action"] == "plan" and cfg["profiles"]:
        # Triage chooses the profile inside the job, so allow for the longest plan.
        longest = max(
            configuration.stage_minutes(configuration.with_profile(cfg, name), "plan")
            for name in cfg["profiles"]
        )
        agent_minutes = configuration.stage_minutes(cfg, "triage") + longest
    # Each job receives only the secrets of the agents it may run: an agent that can run
    # any command can read whatever its job holds. A plan may use any profile's agent.
    if decision["action"] == "plan":
        variants = [cfg, *(configuration.with_profile(cfg, name) for name in cfg["profiles"])]
        stages = ["plan", *([configuration.TRIAGE] if cfg["profiles"] else [])]
        if decision.get("commented"):
            # A plan that comments started alone may first run the change check, by triage's
            # agent and within triage's time.
            variants = [configuration.with_check(variant) for variant in variants]
            stages = ["plan", configuration.TRIAGE]
            agent_minutes += configuration.stage_minutes(
                configuration.with_check(cfg), configuration.TRIAGE
            )
    elif decision["action"] == "fix" and decision.get("requirements"):
        # A round that carries a change of requirements may first run the change check, by
        # triage's agent and within triage's time.
        checker = configuration.with_check(cfg)
        agent_minutes += configuration.stage_minutes(checker, configuration.TRIAGE)
        variants, stages = [checker], ["fix", configuration.TRIAGE]
    else:
        variants, stages = [cfg], [decision["action"]]
    setup_minutes = cfg["limits"]["setup_timeout_minutes"]
    _output(
        action=decision["action"],
        decision=decision,
        config=cfg,
        head=decision.get("head") or "",
        base=decision["base"],
        branch=decision["branch"],
        agent_ref=decision["branch"] if decision["action"] == "fix" else decision["base"],
        # Setup runs before the agent and before the checks; the rest is for the job's steps.
        agent_timeout=str(agent_minutes + setup_minutes),
        review_timeout=str(configuration.stage_minutes(cfg, "review") + 30),
        # One verify job, or one for each job of parallel checks, each with its time-out,
        # without the jobs whose checks route skipped; none when it skipped every check.
        check_matrix=check_matrix(cfg, decision.get("skipped_checks")),
        skip_verify="true" if all_skipped(cfg, decision.get("skipped_checks")) else "false",
        parallel_checks="true" if check_jobs(cfg) else "false",
        # Sharded checks get their matrix from the `shards` job, which counts them.
        count_shards="true" if sharded(cfg) else "false",
        # Each `count` may take its five minutes, after a checkout of every commit.
        shards_timeout=str(10 + 5 * len(sharded(cfg))),
        agent_secrets=configuration.secret_names(variants, stages),
        review_secrets=configuration.secret_names([cfg], ["review"]),
    )
    return 0


def _actor(event):
    """The login of the person that the event's reply answers: the comment's author, else the
    event's sender, or None when the event names no one."""
    person = (event.get("comment") or {}).get("user") or event.get("sender") or {}
    return person.get("login")


def _queue_item(gh, event):
    """The work item whose queue this run is in (`route.queue_item`), or None when it has none or
    GitHub cannot be read: no GitHub read here stops the run."""
    from .github import GitHubError
    from .route import queue_item

    try:
        return queue_item(gh, os.environ["GITHUB_EVENT_NAME"], event)
    except GitHubError as exc:
        print(f"::warning::Could not find the item of this run: {exc}", file=sys.stderr)
        return None


def _change_notice(gh, cfg, number, reply=False, actor=None, item=None, command=None):
    """What `host.change_notice` says about work item `number`, after a blank line for a reply,
    or "" when it says nothing or GitHub cannot be read: no GitHub read here stops the run.
    A reply goes to `number`, which is its `item`'s pull request when they differ (a NexKit pull
    request belongs to its issue, which holds the state), and gets it only while the step it
    names works for its reader: the item is open and the `actor` it answers, when there is one,
    can write. A reply to a `/nexkit fix` (`command`) on the pull request gets none: the line
    names `/nexkit fix`, which that person just posted."""
    from . import host
    from .github import GitHubError

    item = number if item is None else item
    if reply and command == "fix" and item != number:
        return ""
    try:
        if reply and gh.issue(item).get("state") != "open":
            return ""
        if reply and actor and not gh.can_write(actor):
            return ""
        notice = host.change_notice(gh, cfg, item, gh.comments(item), reply=reply)
    except GitHubError as exc:
        print(f"::warning::Could not look for a change to #{item}: {exc}", file=sys.stderr)
        return ""
    return f"\n\n{notice}" if notice and reply else notice


def _show_skipped(decision):
    """A notice annotation and the run summary's lines for each check that route skipped,
    so the run's page shows what did not run."""
    from .checks import skipped_line, skipped_names
    from .redact import Redactor
    from .runlog import command_data, write_summary

    names = skipped_names(decision.get("skipped_checks"))
    if not names:
        return
    lines = [skipped_line(name, since) for name, since in names.items()]
    for line in lines:
        print(f"::notice title=NexKit skipped a check::{command_data(line)}", flush=True)
    text = "\n".join(f"- {line}" for line in lines)
    write_summary(f"### NexKit checks: skipped\n\n{text}\n", Redactor())


def cmd_item(args):
    from .route import work_item

    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    item = work_item(_gh(), os.environ["GITHUB_EVENT_NAME"], event)
    if item is not None:
        _output(item=item)
    return 0


# Seconds to wait before each further try of an agent CLI's installer.
INSTALL_WAITS = (10, 30)


def _install(command):
    import subprocess
    import time

    for wait in (*INSTALL_WAITS, None):
        try:
            # From the home directory, so nothing in the checkouts can change the install.
            subprocess.run(command, cwd=Path.home(), check=True)
            return
        except subprocess.CalledProcessError as error:
            if wait is None:
                raise
            print(
                f"warning: the install failed with exit status {error.returncode}. "
                f"Trying again in {wait} seconds.",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(wait)


def cmd_install_agents(args):
    for name in args.runtime or configuration.runtimes(_config()):
        runtime = RUNTIMES[name]
        commands, bin_dir = runtime.install()
        print(f"Installing {name} {runtime.version}", flush=True)
        for command in commands:
            _install(command)
        path = os.environ.get("GITHUB_PATH")
        if path:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(f"{bin_dir}\n")
    return 0


def cmd_context(args):
    from .context import gather
    from .report import workflow_file

    decision = _decision()
    if args.pr:
        decision["pr"] = int(args.pr)
    fix_result = None
    if args.fix_result and Path(args.fix_result).is_file():
        fix_result = json.loads(Path(args.fix_result).read_text())
    # Also without evidence: the configuration names the App whose comments this reads.
    cfg = _config() if os.environ.get("NEXKIT_CONFIG") else None
    context = gather(
        _gh(),
        decision,
        stage=args.stage,
        fix_result=fix_result,
        results=args.results,
        ci=args.evidence,
        cfg=cfg if args.evidence else None,
        workflow=workflow_file(os.environ.get("GITHUB_WORKFLOW_REF", "")),
    )
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "context.json").write_text(json.dumps(context, indent=2))
    return 0


def cmd_agent(args):
    import traceback

    from .redact import Redactor
    from .runlog import stopped, summary, write_summary
    from .runtimes import unpack_secrets

    # Before anything reads the environment: setup, the redactor and the agent's CLI.
    unpack_secrets()
    decision = _decision()
    stage = args.stage or decision["action"]
    out = Path(args.out)
    try:
        return _agent(args, decision, stage, out)
    except Exception as exc:
        # Without a result the round could only say that the job left none.
        redact = Redactor()
        print(stopped(redact(traceback.format_exc()).rstrip()), flush=True)
        result = {
            "stage": stage,
            "status": "error",
            "error": redact(f"NexKit stopped on {type(exc).__name__}: {exc}"),
        }
        (out / "result.json").write_text(json.dumps(result, indent=2))
        write_summary(summary(result, []), redact)
        return 0


def _agent(args, decision, stage, out):
    from . import change_check
    from .agent import (
        action_for,
        conflicts_with_base,
        finished,
        head_moved_result,
        merge_alone,
        on_base,
        run_action,
        up_to_date,
    )
    from .checks import find_commits, setup
    from .gitutil import git
    from .redact import Redactor
    from .runlog import summary, write_summary

    cfg = _config()
    base = decision["base"]
    context = json.loads((out / "context.json").read_text())
    if context.get("untrusted"):
        # Before setup and any agent: a person reads the new text first.
        result = {"stage": stage, "status": "untrusted", "error": context["untrusted"]}
        (out / "result.json").write_text(json.dumps(result, indent=2))
        print(json.dumps(result, indent=2))
        return 0
    if stage == "review" and context.get("pull_head"):
        # Before the agent: a head that moved on since the checkout is reviewed by the next round.
        moved = head_moved_result(git(args.repo, "rev-parse", "HEAD").strip(), context["pull_head"])
        if moved:
            (out / "result.json").write_text(json.dumps(moved, indent=2))
            print(moved["error"])
            write_summary(summary(moved, []), Redactor())
            return 0
    if stage in ("fix", "plan") and context.get("change_check"):
        # Before setup, triage and any repository code: a question or a thanks costs no round.
        checked = change_check.ask(context["change_check"], cfg, out)
        result = change_check.outcome(checked, stage)
        if result:
            (out / "result.json").write_text(json.dumps(result, indent=2))
            (out / "run.json").write_text(json.dumps(finished(result, stage), indent=2))
            print(json.dumps(result, indent=2))
            return 0
        print(
            f"The change check ended as `{checked.get('status')}`, so the comments count as a "
            "change and the round runs."
        )
    commits = None
    # The base branch already holds the change, such as one another pull request landed
    # since the round was started, so its merge would leave nothing to fix or review.
    result = on_base(args.repo, base) if stage == "fix" else None
    if result is None and stage == "fix" and decision.get("conflicts"):
        if not conflicts_with_base(args.repo, base):
            # Git merges cleanly. When GitHub still reports a conflict, which git's
            # rename-aware merge does not have, the merge alone is what gets published.
            if context.get("reported_conflict"):
                result = merge_alone(args.repo, base, out, cfg)
                if result:
                    (out / "run.json").write_text(json.dumps(finished(result, "fix"), indent=2))
            # Otherwise another round or a person resolved it since this round was started.
            result = result or up_to_date(base)
    if result:
        (out / "result.json").write_text(json.dumps(result, indent=2))
        print(json.dumps(result, indent=2))
        return 0
    if stage in ("implement", "fix"):
        commits = find_commits(args.repo, decision)
        redact = Redactor()
        failed = setup(cfg, args.repo, redact, commits)
        if failed:
            result = {
                "stage": stage,
                "status": "error",
                "error": f"Setup command `{failed['run']}` failed with exit code "
                f"{failed['exit_code']}:\n```\n{failed['output'][-2000:]}\n```",
                # A registry or mirror that was down: one more try costs a setup, not an
                # agent run. `report` stops early when the failure repeats the run before's
                # (docs/merges-and-waits.md#transient-errors).
                "transient": True,
                "setup": {
                    "run": failed["run"],
                    "exit_code": failed["exit_code"],
                    "output": failed["output"][-2000:],
                },
            }
            (out / "result.json").write_text(json.dumps(result, indent=2))
            write_summary(summary(result, []), redact)
            return 0
    triage = None
    if stage == "plan" and cfg["profiles"]:
        triage, _ = run_action(
            action_for("triage", cfg),
            context,
            cfg,
            args.repo,
            out,
            previous=decision.get("previous_profile"),
        )
        if triage["status"] == "paused":
            # The plan would stop at the same limit; it runs again after the reset.
            keys = ("status", "error", "limit", "resume_at", "reset_known")
            result = {"stage": stage, **{key: triage[key] for key in keys}, "triage": triage}
            (out / "result.json").write_text(json.dumps(result, indent=2))
            print(json.dumps(result, indent=2))
            return 0
        cfg = configuration.with_profile(cfg, triage["profile"])
    checks = None
    if args.checks:
        from .checks import with_skipped

        # No file when route skipped every check, so no `verify` job ran.
        path = Path(args.checks)
        found = json.loads(path.read_text()) if path.is_file() else None
        checks = with_skipped(cfg, found, decision.get("skipped_checks"))
    # The change a fix or review starts from; none when the checkout has no commit to read.
    version = None
    if stage in ("fix", "review"):
        version = git(args.repo, "rev-parse", "--verify", "-q", "HEAD", ok=(0, 1, 128)).strip()
    result, _ = run_action(
        action_for(stage, cfg, version or None),
        context,
        cfg,
        args.repo,
        out,
        checks=checks,
        base=decision["base"],
        commits=commits,
        triage=triage,
    )
    print(json.dumps({k: v for k, v in result.items() if k != "output"}, indent=2))
    return 0


def cmd_carry(args):
    """In the review job, before any agent: whether the review that approved the commit
    the round's head merged the base branch into holds for the head (`carried`)."""
    from .agent import carried_review

    decision = _decision()
    approved = decision.get("carry_from") or ""
    carried, why = carried_review(args.repo, decision["base"], approved)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "carry.json").write_text(json.dumps({"from": approved, "carried": carried, "why": why}))
    if carried:
        # What report reads as this round's review: no agent ran, so no tokens.
        result = {
            "stage": "review",
            "status": "carried",
            "carried": approved,
            "tokens": {"input": 0, "cached": 0, "output": 0},
        }
        (out / "result.json").write_text(json.dumps(result, indent=2))
        print(f"The review of {approved[:7]} carries over: the change is the one it approved.")
    else:
        print(f"The review runs again: {why}.")
    _output(carried="true" if carried else "false")
    return 0


def cmd_checks(args):
    from .checks import find_commits, run_checks

    decision = _decision()
    commits = find_commits(args.repo, decision)
    heads, skipped = decision.get("check_heads"), decision.get("skipped_checks")
    results = run_checks(
        _config(), args.repo, args.out, commits, group=args.group, heads=heads, skipped=skipped
    )
    passed = all(r["passed"] for r in results)
    print(f"{len(results)} checks, {'all passed' if passed else 'some failed'}")
    return 0


def cmd_shards(args):
    """Count the shards of each sharded check on the round's head, in a job without
    secrets, since `count` is repository code: the check matrix of the expanded checks,
    and what the jobs after it read as NEXKIT_SHARDS."""
    from .checks import (
        all_skipped,
        check_jobs,
        check_matrix,
        count_shards,
        expand,
        find_commits,
        skip_shards,
    )
    from .gitutil import git

    decision, cfg = _decision(), _config()
    counts = count_shards(cfg, args.repo, find_commits(args.repo, decision))
    expanded = expand(cfg, counts)
    head = git(args.repo, "rev-parse", "HEAD").strip()
    skipped = skip_shards(expanded, decision, args.repo, head)
    every = [*(decision.get("skipped_checks") or []), *skipped]
    for item in skipped:
        print(f"`{item['name']}` skipped: no path it reads changed since `{item['since'][:7]}`.")
    _output(
        check_matrix=check_matrix(expanded, every),
        skip_verify="true" if all_skipped(expanded, every) else "false",
        parallel_checks="true" if check_jobs(expanded) else "false",
        shards={"counts": counts, "skipped": skipped},
    )
    return 0


def cmd_combine_checks(args):
    from .checks import combine, jobs_summary
    from .redact import Redactor
    from .runlog import write_summary

    skipped = _decision().get("skipped_checks") if os.environ.get("NEXKIT_DECISION") else None
    cfg = _config()
    results = combine(cfg, args.parts, args.out, skipped)
    passed = all(r["passed"] for r in results)
    print(f"{len(results)} checks, {'all passed' if passed else 'some failed'}")
    run, jobs, error = _run_jobs()
    write_summary(jobs_summary(cfg, args.parts, skipped, run, jobs, error=error), Redactor())
    return 0


def _run_jobs():
    """(this run attempt, its jobs, None), or the error of reading them: (None, None,
    error). Nothing to read outside GitHub Actions."""
    from .github import GitHubError

    run_id, attempt = os.environ.get("GITHUB_RUN_ID"), os.environ.get("GITHUB_RUN_ATTEMPT")
    if not run_id or not os.environ.get("GITHUB_REPOSITORY"):
        return None, None, None
    attempt = attempt or 1
    try:
        gh = _gh()
        return gh.run_attempt(run_id, attempt), gh.every_attempt_job(run_id, attempt), None
    except GitHubError as error:
        return None, None, str(error)


def cmd_cache(args):
    from .cache import plan, report, saves

    if args.save:
        # In a workflow of the repository, which has the configuration in its checkout.
        cfg = configuration.load(args.repo)
        event, ref = os.environ.get("GITHUB_EVENT_NAME"), os.environ.get("GITHUB_REF_NAME")
        save = saves(event, ref, args.base)
        print(f"Caches: {', '.join(e['name'] for e in cfg['cache']) or 'none'}")
        print(f"Saves them at the end of the job: {'yes' if save else 'no, it only restores'}")
        _output(
            **plan(cfg, args.repo, os.environ.get("RUNNER_OS", "Linux")),
            save="true" if save else "false",
        )
        return 0
    cfg = _config()
    if args.report:
        for line in report(cfg, json.loads(os.environ.get("NEXKIT_CACHE_STEPS") or "{}")):
            print(line)
        return 0
    print(f"Caches to restore: {', '.join(e['name'] for e in cfg['cache']) or 'none'}")
    _output(**plan(cfg, args.repo, os.environ.get("RUNNER_OS", "Linux")))
    return 0


def cmd_publish(args):
    from .publish import WAITS, run_job

    decision = _decision()
    out = Path(args.artifacts)
    result = json.loads((out / "result.json").read_text())
    context = json.loads((out / "context.json").read_text())
    gh = _gh()
    gh.waits = WAITS
    cfg = _config()
    outcome = run_job(gh, decision, result, context, cfg, args.repo, out)
    # A head that conflicts with the base branch's tip cannot merge: no checks or review.
    conflicts = "true" if outcome.get("conflicts") else ""
    _output(
        result=outcome,
        head=outcome.get("head") or "",
        pr=str(outcome.get("pr") or ""),
        conflicts=conflicts,
    )
    return 0


def _watch(gh, cfg):
    """Check the sweeps, steps and waiting runs this job sent, and send a lost one once more.
    A run lost twice that `dispatches.SECOND_LOSS` fails on fails the job. A step lost twice
    makes its issue wait for a person, which needs `cfg`."""
    from . import dispatches

    try:
        lines = dispatches.watch(gh, cfg=cfg)
    except dispatches.Lost as exc:
        for line in exc.lines:
            print(line)
        raise
    for line in lines:
        print(line)


def cmd_report(args):
    from .autopilot import record_rate_limit, show_rate_limit
    from .github import GitHubError
    from .report import report

    gh = decision = None
    try:
        gh = _gh()
        decision = _decision()
        cfg = _config()
        outcome = report(
            gh,
            decision,
            cfg,
            json.loads(os.environ.get("NEXKIT_NEEDS") or "{}"),
            args.artifacts,
            workflow_ref=os.environ.get("GITHUB_WORKFLOW_REF", ""),
            default_branch=os.environ.get("NEXKIT_DEFAULT_BRANCH") or gh.default_branch(),
        )
    except GitHubError as exc:
        # The job still fails; the record, which the job uploads, tells a later sweep when
        # the limit resets (`autopilot._rate_limit`).
        if exc.rate_limited:
            record_rate_limit(exc)
            if gh is not None and decision is not None:
                show_rate_limit(gh, decision, exc)
        raise
    print(json.dumps(outcome, indent=2))
    _watch(gh, cfg)
    return 0


def cmd_report_wait(args):
    from .autopilot import wait_for_rate_limit

    if wait_for_rate_limit():
        _output(waited="true")
        return 0
    print(
        "report failed and did not wait for a rate limit: a sweep handles any rate limit "
        "it recorded."
    )
    return 1


def cmd_maintain(args):
    from .github import GitHub
    from .maintain import calls_reset, maintain, wait_for_paused
    from .report import workflow_file
    from .runlog import stopped
    from .sweepreads import load, save

    gh = _gh()
    if args.wait:
        cfg = _config()
        # The note of the dispatch, where a sweep that held back its starts for lack of calls
        # put the reset. The reusable workflow's event is the caller's dispatch.
        path = os.environ.get("GITHUB_EVENT_PATH")
        event = json.loads(Path(path).read_text()) if path else {}
        note = str((event.get("inputs") or {}).get("note") or "")
        wait_for_paused(gh, cfg, calls=calls_reset(note, cfg, datetime.now(UTC)))
        return 0
    # Apart from the job's token: an App without the permission gets no such token.
    token = os.environ.get("NEXKIT_ALERTS_TOKEN")
    decision = _decision()
    workflow = workflow_file(os.environ.get("GITHUB_WORKFLOW_REF", ""))
    ref = os.environ.get("NEXKIT_DEFAULT_BRANCH") or gh.default_branch()
    # Only a sweep keeps its reads from one job to the next, and never the alerts client's.
    cfg = _config()
    sweep = decision.get("task") == "sweep"
    path = os.environ.get("NEXKIT_SWEEP_READS") if sweep else None
    if sweep:
        print(stopped(load(gh, workflow, ref)), flush=True)
    try:
        lines = maintain(
            gh,
            decision,
            cfg,
            workflow=workflow,
            ref=ref,
            alerts=GitHub(token=token) if token else None,
        )
        for line in lines:
            print(line)
        _watch(gh, cfg)
    finally:
        if path:
            print(stopped(save(gh, path)), flush=True)
    return 0


def cmd_finish(args):
    from .autopilot import after_unreported
    from .report import workflow_file

    gh = _gh()
    cfg = _config()
    lines = after_unreported(
        gh,
        cfg,
        workflow_file(os.environ.get("GITHUB_WORKFLOW_REF", "")),
        os.environ.get("NEXKIT_DEFAULT_BRANCH") or gh.default_branch(),
        os.environ["GITHUB_RUN_ID"],
    )
    for line in lines:
        print(line)
    _watch(gh, cfg)
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog="nexkit", description=nexkit.__doc__.splitlines()[0])
    parser.add_argument("--version", action="version", version=f"nexkit {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="Install NexKit configuration and workflow in a repository")
    p.add_argument("--repo", default=".", help="Repository root (default: current directory)")
    p.add_argument(
        "--app-id",
        metavar="ID",
        help="Use this GitHub App instead of creating one; needs --app-private-key",
    )
    p.add_argument(
        "--app-private-key", metavar="FILE", help="The private key of the App in --app-id"
    )
    p.add_argument(
        "--app-name",
        metavar="NAME",
        help="The name of the App that init creates, unique across GitHub (default: NexKit OWNER)",
    )
    p.add_argument(
        "--app-slug",
        metavar="SLUG",
        help="Use this App, whose secrets are set already, such as an organization's",
    )
    p.add_argument("--check", action="append", default=[], metavar="NAME=COMMAND")
    p.add_argument(
        "--check-timeout",
        action="append",
        default=[],
        metavar="NAME=MINUTES",
        help="timeout_minutes of the check NAME",
    )
    p.add_argument(
        "--check-slow",
        action="append",
        default=[],
        metavar="NAME",
        help="Mark the check NAME slow: agents run only the tests their change touches",
    )
    p.add_argument(
        "--check-results",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="A file or folder where the check NAME writes results; repeat for more",
    )
    p.add_argument(
        "--parallel-checks",
        action="store_true",
        help="Run each check, or each --check-group, in a job of its own, at once",
    )
    p.add_argument(
        "--check-group",
        action="append",
        default=[],
        metavar="NAME=GROUP",
        help="With --parallel-checks, run the check NAME in the job GROUP with the others in it",
    )
    p.add_argument(
        "--check-unaffected",
        action="append",
        default=[],
        metavar="NAME=GLOB",
        help="A path glob the check NAME never reads (unaffected_by); repeat for more, in order",
    )
    p.add_argument("--setup", action="append", default=[], metavar="COMMAND")
    p.add_argument(
        "--notify",
        action="append",
        default=[],
        metavar="LOGIN",
        help="Mention LOGIN when a run needs a person; repeat for more",
    )
    p.add_argument(
        "--evidence-artifact",
        action="append",
        default=[],
        metavar="NAME",
        help="An artifact of CI runs that plan, implement and fix rounds download, or the "
        "start of several names followed by *; repeat for more",
    )
    p.add_argument(
        "--after-workflow",
        action="append",
        default=[],
        metavar="FILE",
        help="A workflow file, such as ci.yml, to start after a merge (merge.after_workflows); "
        "repeat for more",
    )
    p.add_argument(
        "--watch-workflow",
        action="append",
        default=[],
        metavar="FILE",
        help="A workflow file, such as nightly.yml, whose runs on the default branch autopilot "
        "watches but NexKit does not start (autopilot.watch_workflows); repeat for more",
    )
    p.add_argument(
        "--last-in-milestone-label",
        metavar="LABEL",
        help="The label of an issue that runs after the rest of its milestone, a label of "
        "wave 1 in autopilot.labels; init creates it when it is missing",
    )
    p.add_argument(
        "--model",
        default=configuration.DEFAULTS["model"],
        help="Model for every stage of the `claude` agent (default: %(default)s)",
    )
    p.add_argument("--kit-repo", default=scaffold.KIT_REPOSITORY)
    p.add_argument("--kit-ref", default=None, help=f"Default: v{__version__}")
    p.add_argument("--force", action="store_true", help="Overwrite existing files")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("doctor", help="Check a repository's NexKit setup")
    p.add_argument("--repo", default=".")
    p.add_argument("--app-id", metavar="ID", help="The App's id, with --app-private-key")
    p.add_argument(
        "--app-private-key",
        metavar="FILE",
        help="The App's private key, to check the App and its installation on this repository",
    )
    p.add_argument(
        "--own-release",
        action="store_true",
        help="Run this release, not the one .github/workflows/nexkit.yml pins",
    )
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("status", help="List open NexKit work and what each item waits for")
    p.add_argument("--repo", default=".", help="Repository root (default: current directory)")
    p.add_argument("--repository", help="OWNER/REPO (default: the 'origin' remote)")
    p.add_argument("--json", action="store_true", help="Print JSON")
    p.add_argument(
        "--merges", type=int, default=MERGES, help=f"Recent merges to show (default {MERGES})"
    )
    p.add_argument(
        "--local-config",
        action="store_true",
        help="Judge with this checkout's .nexkit/config.json, to preview a change (default: "
        "the one on the default branch, which the pipeline uses)",
    )
    p.add_argument(
        "--own-release",
        action="store_true",
        help="Run this release, not the one .github/workflows/nexkit.yml pins",
    )
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("app", help="(pipeline) Name the secrets of the GitHub App")
    p.add_argument("--repo", default="repo")
    p.add_argument("--no-token", action="store_true", help="Say why a run got no token")
    p.set_defaults(func=cmd_app)

    p = sub.add_parser("route", help="(pipeline) Decide the action for the current event")
    p.add_argument("--repo", required=True, help="Checkout of the default branch")
    p.set_defaults(func=cmd_route)

    p = sub.add_parser(
        "item", help="(pipeline) Name the work item of this event, for the concurrency group"
    )
    p.set_defaults(func=cmd_item)

    p = sub.add_parser("install-agents", help="(pipeline) Install the runtimes the config uses")
    p.add_argument(
        "--runtime", action="append", choices=list(RUNTIMES), help="Install this one instead"
    )
    p.set_defaults(func=cmd_install_agents)

    p = sub.add_parser("context", help="(pipeline) Collect GitHub context for an agent")
    p.add_argument("--out", required=True)
    p.add_argument("--pr", default="", help="Pull request number when it was just created")
    p.add_argument("--stage", choices=["review"], help="Default: the decision's action")
    p.add_argument("--fix-result", help="This run's fix result.json, for the review stage")
    p.add_argument("--results", help="The downloaded nexkit-checks artifact, for a fix round")
    p.add_argument(
        "--evidence", help="Where an implement or fix round downloads the CI runs the issue names"
    )
    p.set_defaults(func=cmd_context)

    p = sub.add_parser("agent", help="(pipeline) Run an agent stage")
    p.add_argument("--repo", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--stage", choices=["plan", "implement", "fix", "review"])
    p.add_argument("--checks", help="checks.json for the review stage")
    p.set_defaults(func=cmd_agent)

    p = sub.add_parser(
        "carry", help="(pipeline) Whether an approved review holds after a base branch update"
    )
    p.add_argument("--repo", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_carry)

    p = sub.add_parser("checks", help="(pipeline) Run setup and checks on a candidate")
    p.add_argument("--repo", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--group", default="", help="Only the checks of this parallel check job")
    p.set_defaults(func=cmd_checks)

    p = sub.add_parser("shards", help="(pipeline) Count the shards of sharded checks")
    p.add_argument("--repo", required=True)
    p.set_defaults(func=cmd_shards)

    p = sub.add_parser("combine-checks", help="(pipeline) Join the results of parallel check jobs")
    p.add_argument("--parts", required=True, help="Each check job's artifact, in a folder")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_combine_checks)

    p = sub.add_parser("cache", help="(pipeline) Name the caches to restore, or log the result")
    p.add_argument("--repo", default="repo", help="Checkout, relative to the workspace")
    p.add_argument("--report", action="store_true", help="Log what the restore steps found")
    p.add_argument("--save", action="store_true", help="Plan the steps of the cache action")
    p.add_argument("--base", default="", help="With --save, the branch that saves the caches")
    p.set_defaults(func=cmd_cache)

    p = sub.add_parser("publish", help="(pipeline) Commit, push and open pull requests")
    p.add_argument("--repo", required=True)
    p.add_argument("--artifacts", required=True)
    p.set_defaults(func=cmd_publish)

    p = sub.add_parser("maintain", help="(pipeline) Work that follows events, without an agent")
    p.add_argument("--wait", action="store_true", help="Only wait for paused commands to come due")
    p.set_defaults(func=cmd_maintain)

    p = sub.add_parser("report", help="(pipeline) Report results and schedule the next round")
    p.add_argument("--artifacts", required=True)
    p.set_defaults(func=cmd_report)

    p = sub.add_parser(
        "report-wait", help="(pipeline) Wait for the GitHub rate limit that stopped report"
    )
    p.set_defaults(func=cmd_report_wait)

    p = sub.add_parser("finish", help="(pipeline) Start a sweep after a run that did not report")
    p.set_defaults(func=cmd_finish)
    return parser


# The commands a person runs: they print no line of GitHub's rate limit.
LOCAL_COMMANDS = ("init", "doctor", "status")


def main(argv=None):
    if not python_supported(sys.version_info):
        print(python_error(sys.version_info), file=sys.stderr)
        return 2
    from . import github, pin, runlog

    argv = sys.argv[1:] if argv is None else list(argv)
    pinned = pin.run(argv)
    if pinned is not None:
        return pinned
    args = build_parser().parse_args(argv)
    try:
        with github.counting() as usage:
            try:
                return args.func(args)
            finally:
                # What the command spent of GitHub's rate limits, also when it failed. The
                # local commands print none, so that `status --json` stays JSON.
                if args.command not in LOCAL_COMMANDS and usage.calls:
                    text = usage.line()
                    if usage.kinds_line():
                        text += "\n" + usage.kinds_line()
                    print(runlog.stopped(text), flush=True)
    except (configuration.ConfigError, FileExistsError) as exc:
        print(f"nexkit: {exc}", file=sys.stderr)
        return 2
