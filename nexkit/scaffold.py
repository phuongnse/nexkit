"""`nexkit init` and `nexkit doctor`: install and check a repository's NexKit setup."""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path
from urllib.parse import quote

from . import __version__, app, autopilot
from . import config as configuration
from .github import alerts_off
from .globs import branch_matches
from .route import BRANCH_PREFIX
from .runtimes import DECLARED_SECRETS, DEFAULT_AGENT, PROVIDERS
from .usage import shown

KIT_REPOSITORY = "phuongnse/nexkit"
# How the key of an `actions/cache` step that saves an entry by hand starts.
HAND_WRITTEN_KEY = "nexkit-${{ runner.os }}-"
WORKFLOW_PATH = ".github/workflows/nexkit.yml"
WORKFLOW_NAME = "nexkit.yml"
# A schedule counts as silent after this many of its own intervals without a run.
SILENT_RUNS = 3


# What the template holds in place of the `workflow_run` trigger, and what replaces it when
# `nexkit init` knows the names of the workflows that sweeps watch (merge.after_workflows,
# autopilot.watch_workflows).
WORKFLOW_RUN_COMMENT = (
    "  # workflow_run:\n"
    "  #   workflows: [CI]\n"
    "  #   types: [completed]\n"
    "  #   branches: [__DEFAULT_BRANCH__]\n"
)
WORKFLOW_RUN = (
    "  workflow_run:\n"
    "    workflows: [{names}]\n"
    "    types: [completed]\n"
    "    branches: [__DEFAULT_BRANCH__]\n"
)


# The `item` job's step: NexKit's item action, which names the work item.
ITEM_STEP = "      - id: item\n        uses: __KIT_REPO__/item@__KIT_REF__\n"


def workflow_text(kit_repo, kit_ref, default_branch="main", after_names=()):
    """The caller workflow at `kit_ref`."""
    template = resources.files("nexkit").joinpath("templates/workflow.yml").read_text()
    if after_names:
        names = ", ".join(json.dumps(name) for name in after_names)
        template = template.replace(WORKFLOW_RUN_COMMENT, WORKFLOW_RUN.format(names=names))
    for name, value in (
        ("__KIT_REPO__", kit_repo),
        ("__KIT_REF__", kit_ref),
        ("__DEFAULT_BRANCH__", default_branch),
    ):
        template = template.replace(name, value)
    return template


def default_branch_of(root):
    """The default branch on GitHub, else of `origin` in the clone, else the current
    branch, else `main`."""
    repo = repository_of(root)
    name = (_gh("api", f"repos/{repo}", "-q", ".default_branch") or "").strip() if repo else ""
    if re.fullmatch(r"[\w./-]+", name):
        return name
    for args in (
        ["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"],
        ["symbolic-ref", "--quiet", "--short", "HEAD"],
    ):
        proc = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
        name = proc.stdout.strip().removeprefix("origin/")
        if proc.returncode == 0 and re.fullmatch(r"[\w./-]+", name):
            return name
    return "main"


def parse_check(value):
    name, sep, command = value.partition("=")
    if not sep or not name.strip() or not command.strip():
        raise configuration.ConfigError(f"--check must look like NAME=COMMAND, got '{value}'")
    return {"name": name.strip(), "run": command.strip()}


def _check_named(checks, flag, name):
    for check in checks:
        if check["name"] == name.strip():
            return check
    raise configuration.ConfigError(f"{flag} names '{name.strip()}', which no --check defines")


def _pair(flag, shape, value):
    name, sep, rest = value.partition("=")
    if not sep or not name.strip() or not rest.strip():
        raise configuration.ConfigError(f"{flag} must look like {shape}, got '{value}'")
    return name, rest.strip()


def build_checks(checks, *, timeouts=(), slow=(), results=(), groups=(), unaffected=()):
    """`checks` from the `--check` values, with the per-check flags applied: `timeouts`
    (NAME=MINUTES), `slow` (NAME), `results` (NAME=PATH, one path each), `groups`
    (NAME=GROUP) and `unaffected` (NAME=GLOB, one pattern each, in order). The
    configuration's own validation checks the values."""
    built = [parse_check(c) for c in checks]
    for value in timeouts:
        name, minutes = _pair("--check-timeout", "NAME=MINUTES", value)
        if not minutes.isdigit():
            raise configuration.ConfigError(f"--check-timeout must give whole minutes: '{value}'")
        _check_named(built, "--check-timeout", name)["timeout_minutes"] = int(minutes)
    for name in slow:
        _check_named(built, "--check-slow", name)["slow"] = True
    for value in results:
        name, path = _pair("--check-results", "NAME=PATH", value)
        _check_named(built, "--check-results", name).setdefault("results", []).append(path)
    for value in groups:
        name, group = _pair("--check-group", "NAME=GROUP", value)
        _check_named(built, "--check-group", name)["group"] = group
    for value in unaffected:
        name, pattern = _pair("--check-unaffected", "NAME=GLOB", value)
        check = _check_named(built, "--check-unaffected", name)
        check.setdefault("unaffected_by", []).append(pattern)
    return built


def refuse_existing(root):
    """Refuse to overwrite NexKit's files; `nexkit init` asks before it creates an App."""
    root = Path(root)
    paths = (root / configuration.CONFIG_PATH, root / WORKFLOW_PATH)
    existing = [str(p.relative_to(root)) for p in paths if p.exists()]
    if existing:
        raise FileExistsError(f"Already exists: {', '.join(existing)} (use --force)")


def configured_app(root):
    """The `github_app` of the configuration in `root`, or None."""
    try:
        raw = json.loads((Path(root) / configuration.CONFIG_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    found = raw.get("github_app") if isinstance(raw, dict) else None
    return found if isinstance(found, dict) and found.get("slug") else None


def github_app(root, *, slug=None, app_id=None, key_file=None, name=None):
    """(the configuration's `github_app`, lines for the person). `slug` names an App whose
    secrets are set already, as an organization's can be; `app_id` and `key_file` an App
    that exists, which must be installed here, and set its secrets; otherwise a repository
    with an App keeps it, and any other creates one with the manifest flow."""
    if bool(app_id) != bool(key_file):
        raise app.AppError("--app-id and --app-private-key go together")
    if slug and not app_id:
        _refuse_without_secrets(root, slug)
        return app.settings(slug), []
    known = configured_app(root)
    if known and not app_id:
        return known, []
    repo = repository_of(root)
    if not repo:
        raise app.AppError(
            "Cannot tell the GitHub repository from the 'origin' remote, which the App needs; "
            "add it, or pass --app-slug SLUG for an App that exists"
        )
    if app_id:
        slug, lacking = app.use_existing(repo, app_id, key_file)
        lines = [f"Set the secrets of the App {slug}, which is installed on {repo}."]
        if lacking:
            lines.append(f"It lacks {', '.join(lacking)}; 'nexkit doctor' says how to grant it.")
        return app.settings(slug), lines
    kind = (_gh("api", f"repos/{repo}", "-q", ".owner.type") or "").strip()
    slug = app.create(repo, kind == "Organization", gh_token(), name=name)
    return app.settings(slug), [
        f"Created the App {slug} and set its secrets. Install it on {repo}, and on every other "
        f"repository of this owner that uses NexKit: {app.install_url(slug)}"
    ]


def _refuse_without_secrets(root, slug):
    """Stop `nexkit init --app-slug` when the App's secrets are missing, before it writes
    anything, with where they come from. A repository that GitHub cannot be asked about
    goes on: `nexkit doctor` checks the secrets later."""
    repo = repository_of(root)
    if not repo:
        return
    kind = (_gh("api", f"repos/{repo}", "-q", ".owner.type") or "").strip()
    names = secret_names(repo, kind == "Organization")
    lacking = [name for name in configuration.APP_SECRETS.values() if name not in (names or ())]
    if names is None or not lacking:
        return
    owner, organization = _app_owner(slug, repo)
    held = (
        "; or set them once as organization secrets"
        if kind == "Organization"
        else ". A personal account holds no shared secrets, and no one can read a secret back, "
        "so each of its repositories needs a new key"
    )
    steps = app.key_steps(slug, owner, organization)
    raise app.AppError(
        f"{repo} has no secret {' or '.join(lacking)} for the App {slug}. {steps}{held} "
        f"(see {configuration.APP_DOCS})"
    )


def init(
    root,
    *,
    checks,
    setup,
    model,
    kit_repo,
    kit_ref,
    force,
    check_timeouts=(),
    check_slow=(),
    check_results=(),
    check_groups=(),
    check_unaffected=(),
    parallel_checks=False,
    notify=(),
    evidence=(),
    after_workflows=(),
    watch_workflows=(),
    last_label=None,
    github_app=None,
):
    root = Path(root)
    config_path = root / configuration.CONFIG_PATH
    workflow_path = root / WORKFLOW_PATH
    if not force:
        refuse_existing(root)
    raw = {
        "version": 1,
        "agents": {"claude": dict(DEFAULT_AGENT)},
        "agent": "claude",
        "model": model,
        "setup": setup,
        "checks": build_checks(
            checks,
            timeouts=check_timeouts,
            slow=check_slow,
            results=check_results,
            groups=check_groups,
            unaffected=check_unaffected,
        ),
        "fix": dict(configuration.DEFAULTS["fix"]),
        "merge": {"auto": False},
    }
    if github_app:
        raw["github_app"] = github_app
    if parallel_checks:
        raw["parallel_checks"] = True
    if notify:
        raw["notify"] = list(dict.fromkeys(login.lstrip("@") for login in notify))
    if evidence:
        raw["evidence"] = {"artifacts": list(dict.fromkeys(evidence))}
    after_workflows = list(dict.fromkeys(after_workflows))
    if after_workflows:
        raw["merge"]["after_workflows"] = after_workflows
    watch_workflows = list(dict.fromkeys(watch_workflows))
    if watch_workflows:
        raw["autopilot"] = {"watch_workflows": watch_workflows}
    if last_label:
        raw.setdefault("autopilot", {})["labels"] = {last_label: {"wave": 1}}
    configuration.validate(raw)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(raw, indent=2) + "\n")
    workflow_path.parent.mkdir(parents=True, exist_ok=True)
    names = [
        workflow_name(root, name) or f".github/workflows/{name}"
        for name in [*after_workflows, *watch_workflows]
    ]
    workflow_path.write_text(
        workflow_text(kit_repo, kit_ref or f"v{__version__}", default_branch_of(root), names)
    )
    return [configuration.CONFIG_PATH, WORKFLOW_PATH]


def _gh(*args):
    if not shutil.which("gh"):
        return None
    proc = subprocess.run(["gh", *args], capture_output=True, text=True)
    return proc.stdout if proc.returncode == 0 else None


def _gh_answer(*args):
    """(whether `gh` succeeded, what it said), for a failure whose words matter."""
    if not shutil.which("gh"):
        return False, ""
    proc = subprocess.run(["gh", *args], capture_output=True, text=True)
    return proc.returncode == 0, f"{proc.stdout}{proc.stderr}"


def gh_token():
    """The GitHub CLI's token, or None."""
    return (_gh("auth", "token") or "").strip() or None


def secret_names(repo, organization=False):
    """The names of the secrets that `repo` can read: its own and, since an organization
    can hold secrets once for all its repositories, its owner's. None when GitHub cannot
    be asked: with `organization`, also about those. GitHub answers 422 for a personal
    account's repository, which has none."""
    own = _gh("secret", "list", "--repo", repo, "--json", "name", "-q", ".[].name")
    if own is None:
        return None
    shared = _gh("api", f"repos/{repo}/actions/organization-secrets", "-q", ".secrets[].name")
    if shared is None and organization:
        return None
    return {*own.split(), *(shared or "").split()}


def _app_owner(slug, repo):
    """(login, whether it is an organization) of who owns the App. GitHub shows a public App
    to anyone; a private one is installed only by its owner, so it is the repository's."""
    found = (_gh("api", f"apps/{slug}", "-q", '.owner.login + " " + .owner.type') or "").split()
    if len(found) == 2 and found[1] in ("User", "Organization"):
        return found[0], found[1] == "Organization"
    kind = (_gh("api", f"repos/{repo}", "-q", ".owner.type") or "").strip()
    return repo.split("/")[0], kind == "Organization"


def repository_of(root):
    """`owner/name` of the `origin` remote in `root`, or None, also for a folder that
    `nexkit init` has yet to create."""
    if not Path(root).is_dir():
        return None
    proc = subprocess.run(
        ["git", "remote", "get-url", "origin"], cwd=root, capture_output=True, text=True
    )
    match = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$", proc.stdout.strip())
    return match.group(1) if match else None


def repository_label(repo, label):
    """The name of the label `label` of `repo`, as GitHub, which ignores case, finds it, or
    None."""
    found = _gh("api", f"repos/{repo}/labels/{quote(label, safe='')}", "-q", ".name")
    return found.strip() if found else None


def _label_command(label, repo=None):
    return f"gh label create {shlex.quote(label)}" + (f" --repo {repo}" if repo else "")


def ensure_label(root, label):
    """Create `label`, which `nexkit init` named in `autopilot.labels`, when the repository
    lacks it. Returns a line for the person, or "" with nothing to say."""
    repo = repository_of(root)
    if not repo:
        return f"Create the label in the repository: '{_label_command(label)}'"
    found = repository_label(repo, label)
    if found == label:
        return ""
    if found:
        return f"{repo} spells the label `{found}`; NexKit compares `{label}` exactly."
    if _gh("label", "create", label, "--repo", repo) is None:
        return f"Could not create the label `{label}`: run '{_label_command(label, repo)}'"
    return f"Created the label `{label}` on {repo}."


DEFAULT_PRIORITY = configuration.DEFAULTS["autopilot"]["priority"]
# The labels of the issues NexKit opens, which `autopilot.priority` puts first by default:
# (name, description, colour).
OWN_LABELS = (
    (autopilot.CI_LABEL, "NexKit: a CI failure on the default branch", "d73a4a"),
    (autopilot.DEPENDABOT_LABEL, "NexKit: a Dependabot advisory", "0e8a16"),
    (autopilot.FLAKY_LABEL, "NexKit: a failure of flaky runs on the default branch", "fbca04"),
)


def ensure_own_labels(root):
    """Create the labels of the issues NexKit opens, with their descriptions, when the
    repository lacks them. Without them, GitHub creates each one plain when NexKit first
    uses it. Returns lines for the person."""
    repo = repository_of(root)
    if not repo:
        return []
    created, failed = [], []
    for name, description, colour in OWN_LABELS:
        if repository_label(repo, name):
            continue
        args = ("label", "create", name, "--description", description, "--color", colour)
        if _gh(*args, "--repo", repo) is None:
            failed.append(name)
        else:
            created.append(name)
    lines = []
    if created:
        lines.append(f"Created the labels {', '.join(f'`{n}`' for n in created)} on {repo}.")
    if failed:
        names = ", ".join(f"`{n}`" for n in failed)
        lines.append(f"Could not create {names}; GitHub creates each when NexKit first uses it.")
    return lines


def _uncommented(text):
    return re.sub(r"(^|\s)#.*", "", text)


def _after_merge_workflow(root, name):
    """Whether NexKit can start a workflow of merge.after_workflows with a dispatch."""
    path = root / ".github/workflows" / name
    if not path.is_file():
        return (False, f"merge.after_workflows: {path.relative_to(root)} does not exist")
    text = _uncommented(path.read_text(errors="replace"))
    if not re.search(r"\bworkflow_dispatch\b", text):
        return (
            False,
            f"merge.after_workflows: {name} has no workflow_dispatch trigger, "
            "so NexKit cannot start it after a merge",
        )
    required = required_dispatch_inputs(text)
    if required:
        names = ", ".join(f"`{n}`" for n in required)
        return (
            False,
            f"merge.after_workflows: {name} requires the input {names} without a default, "
            "but NexKit starts it with no inputs; give each a default or make it optional",
        )
    return (True, f"merge.after_workflows: {name} can be started after a merge")


def _items(text):
    """The items of a YAML value on one line: a word, or a `[list]` of them."""
    return [item.strip(" \t'\"") for item in text.strip(" \t[]").split(",") if item.strip(" \t")]


def _indent(line):
    return len(line) - len(line.lstrip())


def required_dispatch_inputs(workflow):
    """The names of the inputs of a workflow's `workflow_dispatch` trigger that it requires
    without a default, which a dispatch with no inputs cannot start. Reads the block form;
    what only a YAML parser reads, such as `workflow_dispatch: {inputs: ...}` on one line,
    counts as no inputs. The inputs of other triggers, such as `workflow_call`, do not count."""
    lines = _uncommented(workflow).splitlines()
    start = next(
        (
            at
            for at, line in enumerate(lines)
            if re.fullmatch(r"""\s*['"]?workflow_dispatch['"]?:\s*""", line)
        ),
        None,
    )
    if start is None:
        return []
    block = []
    for line in lines[start + 1 :]:
        if line.strip():
            if _indent(line) <= _indent(lines[start]):
                break
            block.append(line)
    key = next(
        (at for at, line in enumerate(block) if re.fullmatch(r"""\s*['"]?inputs['"]?:\s*""", line)),
        None,
    )
    if key is None:
        return []
    inputs = []
    for line in block[key + 1 :]:
        if _indent(line) <= _indent(block[key]):
            break
        inputs.append(line)
    names = _indent(inputs[0]) if inputs else 0
    found = []
    for at, line in enumerate(inputs):
        match = re.fullmatch(r"""['"]?([^'":\s]+)['"]?:(.*)""", line.strip())
        if _indent(line) != names or not match:
            continue
        name, text = match.groups()
        settings = []
        for rest in inputs[at + 1 :]:
            if _indent(rest) <= names:
                break
            settings.append(rest)
        if settings:
            direct = _indent(settings[0])
            text += "\n" + "\n".join(s.strip() for s in settings if _indent(s) == direct)
        required = re.search(r"""(^|[{,\s])['"]?required['"]?\s*:\s*['"]?true\b""", text, re.I)
        default = re.search(r"""(^|[{,\s])['"]?default['"]?\s*:""", text)
        if required and not default:
            found.append(name)
    return found


def push_filters(workflow):
    """The filters of a workflow's `push` trigger (see `trigger_filters`)."""
    return trigger_filters(workflow, "push")


def trigger_filters(workflow, event="push"):
    """The filters of a workflow's trigger `event`, such as {"branches": ["main"]}, or None
    without that trigger. Reads `on: push`, a list of events, a `{mapping}` on one line and
    the block form. What only a YAML parser reads, such as a list over several lines inside
    brackets or a `push: *alias`, counts as no filter, or as no trigger."""
    lines = _uncommented(workflow).splitlines()
    found = next(
        (
            (at, match.group(1).strip())
            for at, line in enumerate(lines)
            if (match := re.fullmatch(r"""['"]?on['"]?:(.*)""", line))
        ),
        None,
    )
    if found is None:
        return None
    start, inline = found
    if inline.startswith("{"):
        return _flow_push(inline, event)
    if inline:
        return {} if event in _items(inline) else None
    block = []
    for line in lines[start + 1 :]:
        if line.strip() and not line[0].isspace() and not line.startswith("-"):
            break
        if line.strip():
            block.append(line)
    events = _indent(block[0]) if block else 0
    for at, line in enumerate(block):
        text = line.strip()
        if _indent(line) != events:
            continue
        if text.startswith("-") and _items(text[1:]) == [event]:
            return {}
        match = re.fullmatch(rf"""['"]?{event}['"]?:(.*)""", text)
        if match:
            inline = match.group(1).strip()
            if inline.startswith(("*", "&")):
                return None
            if inline:
                return _flow_push(f"{event}: {inline}", event)
            return _filters(block[at + 1 :], events)
    return None


def _flow_push(text, event="push"):
    """The filters of `event` in a `{mapping}` on one line, or None without it."""
    match = re.search(rf"\b{event}\b['\"]?\s*:\s*(\{{.*?\}})?", text)
    if not match:
        return None
    found = re.findall(r"([a-z-]+)\s*:\s*(\[[^\]]*\]|[^,{}\s]+)", match.group(1) or "")
    return {key: _items(value) for key, value in found}


def _filters(lines, events):
    """The filters in `lines`, which follow the `push:` of an event at the indent `events`."""
    filters, key = {}, None
    for line in lines:
        if _indent(line) <= events:
            break
        text = line.strip()
        match = re.fullmatch(r"""['"]?([a-z-]+)['"]?:(.*)""", text)
        if match:
            key = match.group(1)
            filters[key] = _items(match.group(2))
        elif key and text.startswith("-"):
            filters[key] += _items(text[1:])
    return filters


def _pushes_to(filters, branch):
    """How the filters of a `push` trigger let a push to `branch` through, or None, as
    GitHub reads them: `branches` with its `!` patterns, the last match deciding, or
    `branches-ignore`. With neither, `tags` means that only tags start the workflow."""
    if "branches" in filters:
        listed = False
        for pattern in filters["branches"]:
            negated = pattern.startswith("!")
            if branch_matches(pattern.removeprefix("!"), branch):
                listed = not negated
        return f"its 'branches' include {branch}" if listed else None
    if "branches-ignore" in filters:
        if any(branch_matches(pattern, branch) for pattern in filters["branches-ignore"]):
            return None
        return f"its 'branches-ignore' leaves {branch} out"
    if "tags" in filters or "tags-ignore" in filters:
        return None
    return "it has no branch filter"


def _after_merge_push(root, name, branch):
    """Findings: a workflow of merge.after_workflows that a push to the default branch also
    starts. NexKit's merge is such a push, so it runs after every merge and again at its
    count."""
    path = root / ".github/workflows" / name
    filters = push_filters(path.read_text(errors="replace")) if path.is_file() else None
    how = None if filters is None else _pushes_to(filters, branch)
    if not how:
        return []
    return [
        (
            False,
            f"merge.after_workflows: a merge also starts {name} through its 'push' trigger: "
            f"{how}. It runs after every merge and again when NexKit starts it; change that "
            f"trigger so that it leaves {branch} out, or take {name} out of "
            "merge.after_workflows",
        )
    ]


# Branches a person may push to, which a workflow's `push` filters are tried on, besides the
# branches those filters name.
PERSON_BRANCHES = ("feature/x", "fix-1", "dev", "release/1")
# Events whose runs test a pull request, which a person's pull request into the default
# branch starts whatever its own branch is.
PULL_EVENTS = ("pull_request", "pull_request_target")
BLOCK_SCALAR = re.compile(r"[|>][+-]?\d*")
CODE_SCAN = re.compile(r"^\s*(-\s*)?uses:\s*['\"]?github/codeql-action/", re.M)


def run_lines(workflow):
    """The lines of every `run` step of a workflow, each on one line: a `run: cmd`, and each
    line of a `run: |` block."""
    lines, found = _uncommented(workflow).splitlines(), []
    for at, line in enumerate(lines):
        match = re.match(r"^(\s*)(?:-\s+)?(run:)\s*(.*)$", line)
        if not match:
            continue
        value = match.group(3).strip()
        if value and not BLOCK_SCALAR.fullmatch(value):
            found.append(value.strip("'\""))
            continue
        key = line.index("run:")
        for text in lines[at + 1 :]:
            if text.strip() and _indent(text) <= key:
                break
            if text.strip():
                found.append(text.strip())
    return [" ".join(line.split()) for line in found]


def _repeats(check, lines):
    """Whether one of a workflow's `run` lines calls the command of `check`, as a whole."""
    from .autopilot import command_line

    command = command_line(check["run"])
    pattern = re.compile(rf"(?<!\S){re.escape(command)}(?!\S)")
    return bool(command) and any(pattern.search(line) for line in lines)


def _own_paths(filters, path):
    """Whether a trigger's `paths` filter names only the workflow's own file."""
    paths = filters.get("paths")
    return bool(paths) and all(item.strip("'\"") == path for item in paths)


def _person_trigger(workflow, path, branch):
    """(trigger, how) of the first trigger of a workflow that runs it for a person's
    branch: a push to a branch other than `branch` and NexKit's, or a pull request into
    `branch`. None when every trigger stays on `branch`, or runs only for a change of the
    workflow's own file."""
    filters = trigger_filters(workflow, "push")
    if filters is not None and not _own_paths(filters, path):
        named = [
            re.sub(r"[*?]+", "x", p) for p in filters.get("branches", []) if not p.startswith("!")
        ]
        for name in [*PERSON_BRANCHES, *named]:
            # NexKit's own branches, `nexkit/issue-<n>`, which `verify` checks.
            if name == branch or name.startswith(BRANCH_PREFIX.split("/")[0] + "/"):
                continue
            how = _pushes_to(filters, name)
            if how and "branches-ignore" in how:
                return "push", f"its 'branches-ignore' does not cover `{name}`"
            if how:
                return "push", how.replace(f" {name}", f" `{name}`")
    for event in PULL_EVENTS:
        filters = trigger_filters(workflow, event)
        if filters is None or _own_paths(filters, path):
            continue
        how = _pushes_to(filters, branch)
        if how:
            return event, f"a pull request into `{branch}` starts it ({how})"
    return None


def _repeated_checks(root, cfg):
    """Findings: a workflow of the repository that runs a command of `checks` on a person's
    branch, which `/nexkit review` checks too, so each push there runs it twice."""
    folder = root / ".github/workflows"
    if not cfg["checks"] or not folder.is_dir():
        return []
    findings, branch = [], None
    for file in sorted(folder.glob("*.y*ml")):
        path = f".github/workflows/{file.name}"
        if path == WORKFLOW_PATH:
            continue
        text = file.read_text(errors="replace")
        if CODE_SCAN.search(_uncommented(text)):
            # A code scan builds the code for its analysis, which checks do not replace.
            continue
        repeated = [check for check in cfg["checks"] if _repeats(check, run_lines(text))]
        if not repeated:
            continue
        branch = branch or default_branch_of(root)
        found = _person_trigger(text, path, branch)
        if not found:
            continue
        event, how = found
        names = ", ".join(
            f"`{check['name']}` (`{check['run'].splitlines()[0]}`)" for check in repeated
        )
        findings.append(
            (
                False,
                f"{file.name} runs the commands of checks {names} on a person's branch, "
                f"through its '{event}' trigger: {how}. `/nexkit review` runs them there too, "
                f"so they run twice. Let {file.name} run on pushes to `{branch}` only, and "
                f"on pull requests with a 'paths' filter of {path}; if `{branch}`'s rules "
                "require its jobs, require `nexkit/checks` instead",
            )
        )
    return findings


def _watched_workflow(root, name):
    """Whether something runs a workflow of autopilot.watch_workflows on the default
    branch: a schedule, a push, or a person's dispatch."""
    path = root / ".github/workflows" / name
    if not path.is_file():
        return (False, f"autopilot.watch_workflows: {path.relative_to(root)} does not exist")
    text = _uncommented(path.read_text(errors="replace"))
    if not re.search(r"\b(?:schedule|push|workflow_dispatch)\b", text):
        return (
            False,
            f"autopilot.watch_workflows: {name} has no schedule, push or workflow_dispatch "
            "trigger, so nothing runs it on the default branch for autopilot to watch",
        )
    return (True, f"autopilot.watch_workflows: autopilot watches the runs of {name}")


def _trusted_workflow(root, name):
    """Whether a workflow of autopilot.trusted_workflows exists."""
    path = root / ".github/workflows" / name
    if not path.is_file():
        return (False, f"autopilot.trusted_workflows: {path.relative_to(root)} does not exist")
    return (True, f"autopilot.trusted_workflows: autopilot takes the issues {name} opens")


def workflow_name(root, name):
    """The name GitHub gives the workflow file `name`: its `name:`, else its path. None
    when the file does not exist."""
    path = root / ".github/workflows" / name
    if not path.is_file():
        return None
    text = _uncommented(path.read_text(errors="replace"))
    match = re.search(r"^name:[ \t]*(\S.*?)[ \t]*$", text, re.M)
    if not match:
        return f".github/workflows/{name}"
    return match.group(1).strip("'\"")


def _cache_action(root, cfg, kit_repo):
    """Findings: with `cache` set, a workflow of the default branch saves the caches, since
    NexKit only restores them. Hand-written steps that hold NexKit's key can work, so they
    are information; with neither, every run starts cold."""
    if not cfg["cache"]:
        return []
    folder = root / ".github/workflows"
    paths = sorted(folder.glob("*.y*ml")) if folder.is_dir() else []
    texts = [_uncommented(path.read_text(errors="replace")) for path in paths]
    action = f"{kit_repo}/cache@"
    if any(re.search(rf"^\s*(-\s*)?uses:\s*{re.escape(action)}", t, re.M) for t in texts):
        return [(True, "A workflow saves the caches with NexKit's cache action")]
    use = f"use '{action}<ref>' in a workflow of the default branch (docs/configuration.md#caches)"
    if any(HAND_WRITTEN_KEY in text for text in texts):
        return [
            (
                True,
                "A workflow saves the caches with steps of its own, which must stay in step "
                f"with `cache` by hand; to state them once, {use}",
            )
        ]
    return [(False, f"cache is set, but no workflow saves the caches, so runs start cold: {use}")]


def _ci_trigger(root, cfg, workflow):
    """A finding: with autopilot, a finished run of each workflow that sweeps watch
    (merge.after_workflows, autopilot.watch_workflows) starts a sweep at once, through a
    `workflow_run` trigger that names it, which the 'nexkit' job lets through."""
    watched = configuration.watched_workflows(cfg)
    names = [n for n in (workflow_name(root, f) for f in watched) if n]
    if not names:
        return []
    found = trigger(workflow, "workflow_run")
    missing = [
        name
        for name in names
        if found is None or not re.search(rf"[\[\s,'\"]{re.escape(name)}[\]\s,'\"]", found)
    ]
    later = (
        "so their failures on the default branch wait for the end of the next NexKit run or "
        "the hourly schedule"
    )
    if missing:
        listed = ", ".join(f"'{name}'" for name in missing)
        return [
            (
                False,
                f"autopilot is on, but the 'workflow_run' trigger in {WORKFLOW_PATH} does not "
                f"name {listed} of {_watched_settings(cfg)}, {later}; add it as "
                "docs/autopilot.md#when-a-finished-run-is-noticed shows",
            )
        ]
    if "types" in found and not re.search(r"\bcompleted\b", found):
        return [
            (
                False,
                f"The 'workflow_run' trigger in {WORKFLOW_PATH} does not listen to "
                f"'completed', {later}",
            )
        ]
    text = _uncommented(workflow)
    jobs = text.split("\njobs:", 1)[1] if "\njobs:" in text else ""
    if '"workflow_run"' not in jobs:
        return [
            (
                False,
                f"The 'nexkit' job in {WORKFLOW_PATH} does not let 'workflow_run' events "
                f"through its 'if', {later}; add \"workflow_run\" as 'nexkit init' writes it",
            )
        ]
    return [
        (
            True,
            f"Finished runs of {_watched_settings(cfg)} on the default branch start sweeps",
        )
    ]


def _watched_settings(cfg):
    """The settings that list the workflows that sweeps watch, as findings name them."""
    return " and ".join(
        key
        for key, value in (
            ("merge.after_workflows", cfg["merge"]["after_workflows"]),
            ("autopilot.watch_workflows", cfg["autopilot"]["watch_workflows"]),
        )
        if value
    )


def pipeline_ref(workflow):
    """(NexKit repository, ref) of the pipeline the workflow calls, or None."""
    match = re.search(
        r"uses:\s*(\S+)/\.github/workflows/pipeline\.yml@(\S+)", _uncommented(workflow)
    )
    return (match.group(1), match.group(2)) if match else None


def _input(workflow, name):
    match = re.search(rf"^\s*{name}:\s*['\"]?([^'\"\s]+)", _uncommented(workflow), re.M)
    return match.group(1) if match else None


def kit_pin(workflow):
    """(NexKit repository, ref) whose code the workflow's jobs check out, from its
    `nexkit_repository` and `nexkit_ref` inputs, or None when it does not call the pipeline
    or sets no `nexkit_ref`."""
    if not pipeline_ref(workflow):
        return None
    ref = _input(workflow, "nexkit_ref")
    return (_input(workflow, "nexkit_repository") or KIT_REPOSITORY, ref) if ref else None


def _item_job(workflow):
    """The text of the workflow's `item` job, which names the work item for the concurrency
    group, or None without one."""
    found = re.search(
        r"^  item:[ \t]*\n((?:    .*\n|[ \t]*\n)*)", _uncommented(workflow) + "\n", re.M
    )
    return found.group(1) if found else None


def _same_ref(workflow, ref):
    """Findings: `nexkit_ref` and the `item` job's item action name the ref the pipeline is
    called at. The jobs run NexKit's code at those refs, so with another ref they run another
    release's code."""
    findings = []
    pinned = _input(workflow, "nexkit_ref")
    if pinned != ref:
        found = f"is {pinned}" if pinned else "is not set"
        findings.append(
            (
                False,
                f"{WORKFLOW_PATH} calls the pipeline at {ref}, but nexkit_ref {found}; set "
                "them to the same tag",
            )
        )
    item = _item_job(workflow)
    if item is None:
        return findings
    action = re.search(r"^\s+(?:- )?uses:\s*['\"]?[^'\"\s@]+/item@([^'\"\s]+)", item, re.M)
    if not action:
        findings.append(
            (
                False,
                f"{WORKFLOW_PATH} calls the pipeline at {ref}, but its 'item' job does not use "
                f"NexKit's item action; make 'uses: {pipeline_ref(workflow)[0]}/item@{ref}' its "
                "only step, as 'nexkit init' writes it",
            )
        )
    elif action.group(1) != ref:
        findings.append(
            (
                False,
                f"{WORKFLOW_PATH} calls the pipeline at {ref}, but its 'item' job uses the "
                f"item action at {action.group(1)}, so it runs another release's code; use "
                "the same tag",
            )
        )
    return findings


def _version(ref):
    match = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", ref or "")
    return tuple(int(part) for part in match.groups()) if match else None


def _newer_release(kit_repo, ref):
    """Findings: a NexKit release newer than the pinned tag. Staying on a release is a
    choice, so this is information, never a problem. A branch or commit says nothing."""
    pinned = _version(ref)
    latest = (_gh("api", f"repos/{kit_repo}/releases/latest", "-q", ".tag_name") or "").strip()
    if not pinned or not _version(latest) or _version(latest) <= pinned:
        return []
    return [
        (
            True,
            f"NexKit {latest} is available; this repository uses {ref}. To upgrade, see "
            f"https://github.com/{kit_repo}/releases/tag/{latest}",
        )
    ]


def _concurrency(workflow):
    """A finding: the concurrency group must be on the job, so plain comments never join it,
    and keyed by the work item that the `item` job names, so the commands on an issue and
    the rounds on its pull request wait in one queue."""
    if not (
        re.search(r"^    concurrency:", workflow, re.M)
        and not re.search(r"^concurrency:", workflow, re.M)
    ):
        return (
            False,
            f"Set 'concurrency' on the 'nexkit' job in {WORKFLOW_PATH}, as 'nexkit init' "
            "writes it (see docs/troubleshooting.md)",
        )
    if _item_job(workflow) is None or "needs.item.outputs.item" not in _uncommented(workflow):
        return (
            False,
            "Commands on an issue and rounds on its pull request may run at once: "
            f"{WORKFLOW_PATH} has no 'item' job for the concurrency group; add it as "
            "'nexkit init' writes it (see docs/troubleshooting.md)",
        )
    return (True, "Commands on an issue and rounds on its pull request run one at a time")


LEVELS = {"none": 0, "read": 1, "write": 2}


def granted(workflow):
    """The token permissions the workflow gives its job that calls the pipeline: the job's
    own block, else the workflow's. `read-all` and `write-all` give every permission, under
    the name `*`."""
    text = _uncommented(workflow)
    job = text.split("\njobs:", 1)[1] if "\njobs:" in text else ""
    # Not the permissions of another job, such as `item`, which asks for less.
    for found in re.finditer(r"^  \w+:[ \t]*\n(?:    .*\n|[ \t]*\n)*", job + "\n", re.M):
        if ".github/workflows/pipeline.yml@" in found.group(0):
            job = found.group(0)
            break
    for found in (
        re.search(r"^    permissions:[ \t]*(\S*)[ \t]*\n((?:      .*\n|[ \t]*\n)*)", job, re.M),
        re.search(r"^permissions:[ \t]*(\S*)[ \t]*\n((?:  .*\n|[ \t]*\n)*)", text, re.M),
    ):
        if not found:
            continue
        if found.group(1) in ("read-all", "write-all"):
            return {"*": found.group(1).removesuffix("-all")}
        return dict(re.findall(r"^\s+([a-z-]+):\s*(read|write|none)\b", found.group(2), re.M))
    return {}


def _permissions(workflow):
    """A finding: the workflow gives the pipeline every permission that 'nexkit init'
    writes. GitHub does not start a workflow whose called jobs ask for more than it gives."""
    have = granted(workflow)
    needed = granted(workflow_text(KIT_REPOSITORY, "main"))
    missing = [
        f"{name}: {level}"
        for name, level in needed.items()
        if LEVELS[have.get(name, have.get("*", "none"))] < LEVELS[level]
    ]
    if missing:
        return (
            False,
            f"{WORKFLOW_PATH} does not give the pipeline {', '.join(missing)}, so GitHub "
            "starts none of its runs; add it under 'permissions:' as 'nexkit init' writes it",
        )
    return (True, "The workflow gives the pipeline the permissions its jobs need")


def trigger(workflow, event):
    """The text under `event:` in the workflow's `on:` block, or None without that trigger."""
    block = re.search(r"^on:[ \t]*\n((?:[ \t]+.*\n|[ \t]*\n)*)", _uncommented(workflow), re.M)
    if not block:
        return None
    found = re.search(rf"^  {event}:(.*\n(?:    .*\n|[ \t]*\n)*)", block.group(1), re.M)
    return found.group(1) if found else None


def schedule_every(text):
    """The hours between the runs of the workflow's schedule, or None without a schedule. It
    takes the smallest step of the cron lines' hour field: `*` is 1, `*/N` is N, else 24."""
    block = trigger(text, "schedule")
    if block is None:
        return None
    steps = []
    for cron in re.findall(r"cron:\s*[\"']?([^\"'\n]+)", block):
        fields = cron.split()
        hour = fields[1] if len(fields) > 1 else ""
        found = re.fullmatch(r"\*/(\d+)", hour)
        steps.append(1 if hour == "*" else int(found.group(1)) if found else 24)
    return min(steps) if steps else None


def schedule_finding(repo, state, last_run_at, created_at, every, now):
    """(ok, message) on the workflow's state and its newest scheduled run. `state` is
    GitHub's; `last_run_at` and `created_at` are datetimes or None; `every` is the hours
    between scheduled runs, or None for a workflow without a schedule."""
    enable = (
        f"enable it with 'gh workflow enable {WORKFLOW_NAME} --repo {repo}' "
        f"or at https://github.com/{repo}/actions/workflows/{WORKFLOW_NAME}"
    )
    stops = "so no command, round, sweep or scheduled run starts"
    if state == "disabled_inactivity":
        return (
            False,
            f"GitHub disabled {WORKFLOW_NAME} in {repo} after 60 days without activity, "
            f"{stops}: {enable}",
        )
    if state == "disabled_manually":
        return (False, f"Someone disabled {WORKFLOW_NAME} in {repo}, {stops}: {enable}")
    last = last_run_at or created_at
    if every and last and now - last > timedelta(hours=SILENT_RUNS * every):
        since = shown(last.strftime("%Y-%m-%dT%H:%M:%SZ"))
        return (
            False,
            f"No scheduled run of {WORKFLOW_NAME} since {since}: GitHub drops scheduled runs "
            "under load, so waits that end on the schedule wait longer. Sweeps still start at "
            "the end of every NexKit run and on issue events; to start one now, run "
            f"'gh workflow run {WORKFLOW_NAME} --repo {repo} -f command=autopilot "
            "-f number=autopilot'",
        )
    if last_run_at:
        stamp = shown(last_run_at.strftime("%Y-%m-%dT%H:%M:%SZ"))
        return (True, f"{WORKFLOW_NAME} is active, and its last scheduled run started at {stamp}")
    return (True, f"{WORKFLOW_NAME} is active, and no scheduled run has come yet")


def github_time(text):
    """A time as GitHub's REST API writes it, with or without milliseconds and with `Z` or
    an offset such as `2020-01-08T23:48:37.000-08:00`, in UTC, or None when it is no time."""
    try:
        when = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return when.astimezone(UTC) if when.tzinfo else when.replace(tzinfo=UTC)


def _schedule(repo, branch, text):
    """The finding on the workflow's state and its newest scheduled run, from GitHub."""
    path = f"repos/{repo}/actions/workflows/{WORKFLOW_NAME}"
    try:
        found = json.loads(_gh("api", path) or "")
    except ValueError:
        found = None
    if not isinstance(found, dict):
        return [(True, f"Could not read the state of {WORKFLOW_NAME}")]
    newest = _gh(
        "api",
        f"{path}/runs?branch={branch}&event=schedule&per_page=1",
        "-q",
        ".workflow_runs[0].created_at // empty",
    )
    return [
        schedule_finding(
            repo,
            found.get("state"),
            github_time((newest or "").strip()),
            github_time(found.get("created_at")),
            schedule_every(text),
            datetime.now(UTC),
        )
    ]


def _triggers(root, cfg, workflow):
    """Findings for the triggers that configuration keys need."""
    findings = []
    if cfg["close_parent_issues"]:
        issues = trigger(workflow, "issues")
        if issues is None or ("types" in issues and "closed" not in issues):
            findings.append(
                (
                    False,
                    f"close_parent_issues is on, but {WORKFLOW_PATH} does not listen to "
                    "'issues: closed'; add it as 'nexkit init' writes it",
                )
            )
        else:
            findings.append((True, "Closed issues start NexKit, for close_parent_issues"))
    if cfg["conflicts"]["auto_resolve"]:
        if trigger(workflow, "push") is None:
            findings.append(
                (
                    False,
                    f"conflicts.auto_resolve is on, but {WORKFLOW_PATH} has no 'push' trigger "
                    "for the default branch, so merges by people are noticed only by the "
                    "hourly schedule; add it as 'nexkit init' writes it",
                )
            )
        else:
            findings.append((True, "Pushes to the default branch start the conflict check"))
    if cfg["merge"]["auto"]:
        findings.append(_approval_trigger(workflow))
        findings.append(_criteria_trigger(workflow))
    if cfg["autopilot"]["enabled"]:
        findings.append(_autopilot_triggers(cfg, workflow))
        findings += _ci_trigger(root, cfg, workflow)
    findings.append(_pushed_trigger(workflow))
    findings += _paused_schedule(cfg, workflow)
    return findings


def _paused_schedule(cfg, workflow):
    """The schedule that starts paused commands when they come due: after a usage limit, and
    after the waits of `retry.wait_minutes` when the run that waits for them did not start."""
    kinds = [
        (what, off)
        for what, off, on in (
            (
                "runs paused at the agent's usage limit",
                "usage_limit.resume to false",
                cfg["usage_limit"]["resume"],
            ),
            (
                "runs again after a transient error",
                "retry.wait_minutes to [0]",
                any(cfg["retry"]["wait_minutes"]),
            ),
        )
        if on
    ]
    if not kinds:
        return []
    what = " and ".join(what for what, _ in kinds)
    if trigger(workflow, "schedule") is None:
        offs = " and ".join(off for _, off in kinds)
        return [
            (
                False,
                f"{WORKFLOW_PATH} has no 'schedule' trigger, so {what} may never start; add it "
                f"as 'nexkit init' writes it, or set {offs}",
            )
        ]
    return [(True, f"A schedule starts {what}")]


def _approval_trigger(workflow):
    """A finding: with `merge.auto`, an approval of a refused pull request merges it, which
    needs the `pull_request_review` trigger and the job's condition to let it through."""
    review = trigger(workflow, "pull_request_review")
    # The job's condition, up to the next key of the job.
    condition = re.search(r"(?ms)^    if:(.*?)(?=^    [a-z-]+:)", _uncommented(workflow))
    approved = condition and re.search(r"['\"]approved['\"]", condition.group(1))
    if review is None or ("types" in review and "submitted" not in review) or not approved:
        return (
            False,
            f"merge.auto is on, but {WORKFLOW_PATH} does not let an approval through, so "
            "a pull request whose merge GitHub refused is merged only by hand; use the "
            "'pull_request_review' trigger and the job's 'if' as 'nexkit init' writes them",
        )
    if "approved-" not in _uncommented(workflow):
        return (
            False,
            f"merge.auto is on, but the concurrency group in {WORKFLOW_PATH} does not give "
            "an approval a group of its own, so it can replace a command that waits on the "
            "pull request; use the group 'nexkit init' writes",
        )
    return (True, "An approval merges a pull request whose merge GitHub refused")


def _criteria_trigger(workflow):
    """A finding: with `merge.auto`, a writer's tick of the plan's criteria can merge a pull
    request whose review could not verify them, which needs the `issue_comment` trigger to
    pass an edit of a comment and a concurrency group of its own for that edit, so it never
    replaces a command that waits."""
    comment = trigger(workflow, "issue_comment")
    if comment is None or ("types" in comment and "edited" not in comment):
        return (
            False,
            f"merge.auto is on, but {WORKFLOW_PATH} does not pass an edit of a comment, so a "
            "writer's tick of the criteria that the review could not verify merges nothing; "
            "use the 'issue_comment' trigger, the job's 'if' and the group as 'nexkit init' "
            "writes them",
        )
    if "criteria-" not in _uncommented(workflow):
        return (
            False,
            f"merge.auto is on, but the concurrency group in {WORKFLOW_PATH} does not give "
            "an edit of a plan comment a group of its own, so it can replace a command that "
            "waits on the issue; use the group 'nexkit init' writes",
        )
    return (True, "A writer's tick of the criteria the review could not verify can merge")


def _pushed_trigger(workflow):
    """A finding: a push to a pull request's branch stops the round that checks or reviews the
    old head only when the workflow passes the `pull_request_target` event and gives it a
    concurrency group of its own, so it never replaces a command that waits."""
    pushed = trigger(workflow, "pull_request_target")
    if pushed is None or ("types" in pushed and "synchronize" not in pushed):
        return (
            False,
            f"{WORKFLOW_PATH} has no 'pull_request_target' trigger for 'synchronize', so a "
            "push during a round's checks or review leaves the old round running; use the "
            "trigger, the job's 'if' and the group as 'nexkit init' writes them",
        )
    if "pushed-" not in _uncommented(workflow):
        return (
            False,
            f"the concurrency group in {WORKFLOW_PATH} does not give a push to a pull "
            "request's branch a group of its own, so it can replace a command that waits and a "
            "push during a round's checks or review leaves the old round running; use the "
            "group 'nexkit init' writes",
        )
    return (True, "Pushes to pull request branches stop the round of the old head")


def _autopilot_triggers(cfg, workflow):
    """A finding: autopilot needs the events that bring issues into scope, and its own
    concurrency group so those events never replace a command that waits."""
    # With `null` every open issue is in scope, so milestone events are not needed. Those
    # that `nexkit init` writes still start a sweep, as every event in the group does.
    by_milestone = cfg["autopilot"]["scope"] == "milestone"
    needed = ["opened", "reopened", "closed", *(["milestoned"] if by_milestone else [])]
    if cfg["autopilot"]["labels"] or cfg["autopilot"]["priority"] != DEFAULT_PRIORITY:
        # A label that a person adds or removes, such as a hold, takes effect at once.
        needed += ["labeled", "unlabeled"]
    issues = trigger(workflow, "issues")
    # Whole words: `reopened` holds `opened`.
    missing = [
        t
        for t in needed
        if issues is None or ("types" in issues and not re.search(rf"\b{t}\b", issues))
    ]
    if by_milestone and trigger(workflow, "milestone") is None:
        missing.append("milestone: closed")
    if trigger(workflow, "schedule") is None:
        missing.append("schedule")
    if missing:
        return (
            False,
            f"autopilot is on, but {WORKFLOW_PATH} does not listen to "
            f"{', '.join(f'{name!r}' for name in missing)}; add the triggers as 'nexkit init' "
            "writes them",
        )
    if "'autopilot'" not in _uncommented(workflow):
        return (
            False,
            f"autopilot is on, but the concurrency group in {WORKFLOW_PATH} does not give "
            "issue and milestone events the group 'autopilot', so they can replace a command "
            "that waits; use the group 'nexkit init' writes",
        )
    return (True, "Issue and milestone events start autopilot sweeps")


def _passed_secrets(cfg, workflow):
    """Findings: the workflow passes the pipeline a secret of each agent that a stage uses.
    With `secrets: inherit` it passes them all; one by one, only the declared ones."""
    findings = []
    text = _uncommented(workflow)
    if re.search(r"^\s+secrets:\s*inherit\s*$", text, re.M):
        return findings
    needed = list(configuration.credentials(cfg))
    for key in configuration.APP_SECRETS:
        if cfg["github_app"][key]:
            needed.append((f"github_app.{key}", (cfg["github_app"][key],)))
    declared = {*DECLARED_SECRETS, *configuration.APP_SECRETS.values()}
    for name, secrets in needed:
        if any(re.search(rf"\bsecrets\.{secret}\b", text) for secret in secrets):
            continue
        how = "add it under 'secrets:'" if set(secrets) <= declared else "write 'secrets: inherit'"
        who = name if name.startswith("github_app.") else f"The `{name}` agent"
        findings.append(
            (
                False,
                f"{who} needs {' or '.join(secrets)}, but {WORKFLOW_PATH} does not "
                f"pass it to the pipeline; {how} as 'nexkit init' writes it",
            )
        )
    return findings


def _unheard(cfg):
    """Findings: whether anyone hears when autopilot stops for a person. Autopilot runs
    unattended, so a stop that mentions nobody looks like a stall."""
    if not cfg["autopilot"]["enabled"] or cfg["notify"]:
        return []
    return [
        (
            True,
            "autopilot.enabled is on, but notify is empty: nobody is mentioned when autopilot "
            'stops for a person. Name the logins to mention, such as "notify": ["owner"], or '
            "run 'nexkit init --notify LOGIN'",
        )
    ]


def _labels(cfg, repo):
    """Findings: the repository has each label that autopilot's settings name. NexKit
    compares labels exactly, so another spelling carries nothing either. NexKit's own
    labels need no check: GitHub creates each when NexKit first uses it."""
    own = {name for name, _, _ in OWN_LABELS}
    named = {}
    for label in cfg["autopilot"]["priority"]:
        named.setdefault(label, "autopilot.priority")
    for label in cfg["autopilot"]["labels"]:
        named.setdefault(label, "autopilot.labels")
    findings = []
    for label, setting in named.items():
        if label in own:
            continue
        found = repository_label(repo, label)
        if found == label:
            findings.append((True, f"{setting}: {repo} has the label `{label}`"))
        elif found:
            findings.append(
                (
                    False,
                    f"{setting} names `{label}`, but {repo} spells the label `{found}`, and "
                    "NexKit compares it exactly; change one of them",
                )
            )
        else:
            findings.append(
                (
                    False,
                    f"{setting} names `{label}`, which {repo} does not have, so no issue can "
                    f"carry it: run '{_label_command(label, repo)}'",
                )
            )
    return findings


def _dependabot(cfg, repo, branch):
    """Findings: autopilot.dependabot can read alerts. Only the App can tell about its own
    permission, so this says what the last sweep left on the default branch's tip; `nexkit
    doctor --app-id ID --app-private-key FILE` checks the permission too."""
    if not cfg["autopilot"]["dependabot"]:
        return []
    setting = "autopilot.dependabot"
    findings = []
    ok, said = _gh_answer("api", f"repos/{repo}/dependabot/alerts?per_page=1")
    if ok:
        findings.append((True, f"{setting}: Dependabot alerts are on"))
    elif alerts_off(said):
        where = f"https://github.com/{repo}/settings/security_analysis"
        findings.append(
            (False, f"{setting} is on, but alerts are off for {repo}: turn them on at {where}")
        )
    else:
        findings.append((True, f"{setting}: could not tell whether alerts are on"))
    query = '.statuses[] | select(.context == "nexkit/dependabot" and .state == "error")'
    found = _gh("api", f"repos/{repo}/commits/{branch}/status", "-q", f"{query} | .description")
    if found and found.strip():
        findings.append((False, f"{setting}: the last sweep says: {found.strip()}"))
    return findings


def _secrets_set(cfg, names, repo):
    """Findings: a secret of each agent that a stage uses is set in the repository."""
    findings = []
    for name, secrets in configuration.credentials(cfg):
        found = sorted(names & set(secrets))
        if found:
            findings.append((True, f"Secret for the `{name}` agent is set: {', '.join(found)}"))
            continue
        agent = configuration.agent(cfg, name)
        hint = PROVIDERS[agent["provider"]].secret_hint(secrets, repo)
        findings.append((False, f"Set a secret for the `{name}` agent: {hint}"))
    return findings


def _app_secrets(cfg, names, repo):
    """Findings: the secrets of `github_app` are set, for the repository or its owner."""
    findings = []
    where = None
    for key in configuration.APP_SECRETS:
        name = cfg["github_app"][key]
        if name in names:
            findings.append((True, f"github_app.{key}: {name} is set"))
            continue
        slug = cfg["github_app"]["slug"]
        where = where or app.app_url(slug, *_app_owner(slug, repo))
        findings.append(
            (
                False,
                f"github_app.{key} names {name}, which is not set: run 'gh secret set "
                f"{name} --repo {repo}', or 'nexkit init --force --app-id ID "
                f"--app-private-key FILE', which sets both. The App's id and a new key are "
                f"at {where}",
            )
        )
    return findings


def _app_on_github(cfg, repo, key_file=None, app_id=None):
    """Findings: the App has NexKit's permissions and is installed on `repo`. GitHub shows a
    private App, which `nexkit init` creates, only to the App itself, and only the App may
    ask where it is installed, so both take its id and private key. What doctor cannot tell
    is no failure."""
    slug = cfg["github_app"]["slug"]
    owner = repo.split("/")[0]
    kind = (_gh("api", f"repos/{repo}", "-q", ".owner.type") or "").strip()
    where = app.settings_url(slug, owner, kind == "Organization")
    if not (key_file and app_id):
        found = _gh("api", f"apps/{slug}")
        hint = "pass --app-id ID --app-private-key FILE to check"
        if found is None:
            return [
                (
                    True,
                    f"Could not read the App {slug}: GitHub shows a private App to no person's "
                    f"token; {hint} it and its installation on {repo}",
                )
            ]
        findings = [_granted(slug, json.loads(found).get("permissions"), where, cfg)]
        findings.append((True, f"Could not tell whether {slug} is installed on {repo}; {hint}"))
        return findings
    try:
        state = app.inspect(repo, app_id, key_file)
    except app.AppError as exc:
        return [(False, str(exc))]
    if state["slug"] != slug:
        return [
            (
                False,
                f"The key and id belong to the App {state['slug']}, but github_app.slug is "
                f"{slug}; correct one of them",
            )
        ]
    findings = [_granted(slug, state["granted"], where, cfg)]
    if not state["installed"]:
        how = f"install it at {app.install_url(slug)}"
        return [*findings, (False, f"The App {slug} is not installed on {repo}: {how}")]
    findings.append((True, f"The App {slug} is installed on {repo}"))
    lacking = app.missing(state["permissions"], cfg)
    if lacking:
        accept = f"https://github.com/{owner}/{repo.split('/')[1]}/settings/installations"
        findings.append(
            (
                False,
                f"The App's installation on {repo} lacks {', '.join(lacking)}: accept the "
                f"App's new permissions at {accept}",
            )
        )
    return findings


def _granted(slug, granted, where, cfg=None):
    lacking = app.missing(granted, cfg)
    if lacking:
        return (
            False,
            f"The App {slug} lacks {', '.join(lacking)}: grant it at {where}, then accept "
            "the change on the installation",
        )
    return (True, f"The App {slug} has the permissions NexKit needs")


def doctor(root, key_file=None, app_id=None):
    """Return a list of (ok, message) findings. With `key_file` and `app_id`, the App's
    private key and id, it also asks GitHub as the App about it and its installation."""
    root = Path(root)
    findings = []
    cfg = None
    try:
        cfg = configuration.load(root)
        findings.append((True, f"{configuration.CONFIG_PATH} is valid"))
        if not cfg["checks"]:
            findings.append((False, "No checks configured; NexKit cannot verify changes"))
        after = configuration.after_workflow_names(cfg)
        findings += [_after_merge_workflow(root, name) for name in after]
        branch = default_branch_of(root) if after else None
        for name in after:
            findings += _after_merge_push(root, name, branch)
        findings += [_watched_workflow(root, n) for n in cfg["autopilot"]["watch_workflows"]]
        findings += [_trusted_workflow(root, n) for n in cfg["autopilot"]["trusted_workflows"]]
        findings += _repeated_checks(root, cfg)
        problem = configuration.app_problem(cfg)
        if problem:
            findings.append((False, problem))
        findings += _unheard(cfg)
    except configuration.ConfigError as exc:
        findings.append((False, str(exc)))

    workflow = root / WORKFLOW_PATH
    pinned = None
    if not workflow.is_file():
        findings.append((False, f"Missing {WORKFLOW_PATH}; run 'nexkit init'"))
    else:
        text = workflow.read_text()
        pinned = pipeline_ref(text)
        if pinned:
            findings.append((True, f"Workflow uses {pinned[0]} pipeline at {pinned[1]}"))
            findings += _same_ref(text, pinned[1])
        else:
            findings.append((False, f"{WORKFLOW_PATH} does not call the NexKit pipeline"))
        findings.append(_concurrency(text))
        findings.append(_permissions(text))
        if cfg:
            findings += _triggers(root, cfg, text)
            findings += _passed_secrets(cfg, text)
            findings += _cache_action(root, cfg, pinned[0] if pinned else KIT_REPOSITORY)

    repo = repository_of(root)
    if not repo:
        findings.append((False, "The 'origin' remote is not a GitHub repository"))
        return findings
    if _gh("auth", "status") is None:
        findings.append((False, "GitHub CLI is missing or not signed in; skipped GitHub checks"))
        return findings

    if pinned:
        findings += _newer_release(*pinned)
    names = secret_names(repo) or set()
    if cfg:
        findings += _secrets_set(cfg, names, repo)
        findings += _labels(cfg, repo)
    if cfg and not configuration.app_problem(cfg):
        findings += _app_secrets(cfg, names, repo)
        findings += _app_on_github(cfg, repo, key_file, app_id)
    for login in (cfg or {}).get("notify", []):
        role = (
            _gh("api", f"repos/{repo}/collaborators/{login}/permission", "-q", ".permission") or ""
        ).strip()
        if role in ("admin", "maintain", "write"):
            findings.append((True, f"notify: @{login} has write access"))
        else:
            findings.append(
                (
                    False,
                    f"notify: @{login} has no write access to {repo}; NexKit still mentions "
                    "them, but they cannot run commands",
                )
            )
    branch = (_gh("api", f"repos/{repo}", "-q", ".default_branch") or "").strip()
    if cfg and branch:
        findings += _dependabot(cfg, repo, branch)
    if branch and workflow.is_file():
        push = trigger(workflow.read_text(), "push")
        if push is not None and not re.search(rf"[\[\s,'\"]{re.escape(branch)}[\]\s,'\"]", push):
            findings.append(
                (
                    False,
                    f"The 'push' trigger in {WORKFLOW_PATH} does not list the default branch "
                    f"{branch}, so merges into it do not start the conflict check",
                )
            )
    if branch:
        on_default = _gh("api", f"repos/{repo}/contents/{WORKFLOW_PATH}?ref={branch}", "-q", ".sha")
        findings.append(
            (
                bool(on_default),
                f"{WORKFLOW_PATH} is on {branch}"
                if on_default
                else f"Commit {WORKFLOW_PATH} and the config to {branch}; comment events only "
                "run workflows from the default branch",
            )
        )
        if on_default and workflow.is_file():
            findings += _schedule(repo, branch, workflow.read_text())
    return findings
