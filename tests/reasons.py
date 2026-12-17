"""Finds the reasons for which NexKit refuses a command or waits for a person, from the code, and
follows the step that a reply names, on the fake GitHub.

`found` parses `nexkit/` for each `person(` call, each `*_DO` step and each construction of
`host.Refused` or one of its subclasses (the causes that `host.STEPS` gives a step). `follow`
plays what a reply tells a person to do: each `/nexkit` command that it names as a writer's
comment, and the deletion of the comments of the App that someone else changed, then autopilot's
step for the item. A case passes its own `act` for a step that is no command, its own `now`, and
the `where` of autopilot's scope. tests/host_walk.py also follows the steps of the waits and the
replies that it meets. The reason tests use them: tests/test_reasons_refused.py for the
engine's refusals, test_reasons_autopilot.py for autopilot's waits, test_reasons_outcomes.py for
a run's mentions, test_reasons_merge_rules.py, test_reasons_engine_merge.py and
test_reasons_merge_waits.py for the waits of a merge, and test_reasons_command.py for the reply to
a command that starts nothing. Each of them defines `covers(site)`, and test_reasons_scope.py
fails for a reason in `nexkit/` that none of them covers.
"""

import ast
import re

from nexkit import autopilot, route
from nexkit.state import by_bot, changed_by
from tests import answers

PERSON = "autopilot.person"
HOST = "host"
BASE = "Refused"
# Where a reply to a refused command starts the reason that it quotes.
REFUSAL_WHY = "NexKit's engine refused to decide its next step:"


def refused_classes(sources):
    """The names of `Refused` and of each class of `nexkit/host.py` that is one, from its
    `class X(Refused)` lines, with those of their subclasses."""
    names = {BASE}
    classes = [n for n in ast.walk(ast.parse(sources[HOST])) if isinstance(n, ast.ClassDef)]
    grown = True
    while grown:
        grown = False
        for node in classes:
            bases = {base.id for base in node.bases if isinstance(base, ast.Name)}
            if node.name not in names and bases & names:
                names.add(node.name)
                grown = True
    return names


def _name(func):
    """`f` for `f(...)` and the last name of `a.f` for `a.f(...)` when `a` is a bare name, or
    None."""
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return func.attr
    return None


def _first(call):
    """What the first argument of a `person(` call is: the text of a name, an attribute or a
    starred name (`*NEED`), or `<expr>`."""
    if not call.args:
        return "<expr>"
    argument = call.args[0]
    if isinstance(argument, (ast.Name, ast.Attribute, ast.Starred)):
        return ast.unparse(argument)
    return "<expr>"


def found(sources=None):
    """Each reason in `sources` (module name to text, default the modules of `nexkit/`) as
    (module, qualname, kind, key, lineno):

    - "person": a call of `autopilot.person`, with the first argument's text as its key. A call
      in the value of a module-level assignment to one name has that name as its qualname.
    - "do": a module-level assignment to a name ending in `_DO`, with that name as its key.
    - "refused": a call that constructs `Refused` or one of its subclasses, with the class as
      its key. The sources of `nexkit/` hold no call that builds a plain `Refused`.
    """
    sources = sources or answers.real_sources()
    index = answers.Index(sources)
    classes = refused_classes(sources)
    reasons = []

    def calls(module, qualname, nodes, function):
        for node in nodes:
            if not isinstance(node, ast.Call):
                continue
            name = _name(node.func)
            if function is not None:
                target = index.target(function, node.func)
            else:
                dotted = f"{module}.{name}" if isinstance(node.func, ast.Name) else None
                if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                    dotted = f"{node.func.value.id}.{node.func.attr}"
                target = dotted
            if target == PERSON:
                reasons.append((module, qualname, "person", _first(node), node.lineno))
            elif name in classes and (
                isinstance(node.func, ast.Name)
                or (isinstance(node.func, ast.Attribute) and node.func.value.id == HOST)
            ):
                reasons.append((module, qualname, "refused", name, node.lineno))

    for function in index.functions.values():
        calls(function.module, function.qualname, [n for n in function.nodes], function)
    for module, tree in index.trees.items():
        for stmt in tree.body:
            # A constant that holds a reason is keyed by its name: `READY = person(...)`.
            named = (
                isinstance(stmt, ast.Assign)
                and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)
            )
            qualname = stmt.targets[0].id if named else "<module>"
            calls(module, qualname, answers._own(ast.Module([stmt], [])), None)
        for stmt in tree.body:
            if not isinstance(stmt, ast.Assign):
                continue
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id.endswith("_DO"):
                    reasons.append((module, "<module>", "do", target.id, stmt.lineno))
    return sorted(reasons)


def keyed(sites):
    """Each site of `found` as (module, qualname, kind, key, n), where n counts the sites before
    it, in line order, that share its first four fields, from 0."""
    counts, keyed_sites = {}, []
    for module, qualname, kind, key, _ in sorted(sites, key=lambda site: site[4]):
        place = (module, qualname, kind, key)
        keyed_sites.append((*place, counts.get(place, 0)))
        counts[place] = counts.get(place, 0) + 1
    return sorted(keyed_sites)


def stored_refusals(sources=None, modules=("report",)):
    """Each dict in the functions of `modules` (in `sources`, default the modules of `nexkit/`)
    that has the key "refused", as (module, qualname, "stored", "refused", n), where n counts the
    dicts of one function in line order, from 0. A merge refusal's step is stored so, as the value
    of that key, and becomes the `merge_refused` mention."""
    sources = sources or answers.real_sources()
    index = answers.Index(sources)
    sites = []
    for function in index.functions.values():
        if function.module not in modules:
            continue
        for node in function.nodes:
            if isinstance(node, ast.Dict) and any(
                isinstance(key, ast.Constant) and key.value == "refused" for key in node.keys
            ):
                sites.append((function.module, function.qualname, "stored", "refused", node.lineno))
    return keyed(sites)


def calls_of(name, modules=("report",), sources=None):
    """Each call of the function `name` (a bare name or the attribute of a bare name, as `f(...)`
    or `host.f(...)`) in the functions of `modules` in `sources` (default the modules of
    `nexkit/`), as (module, qualname, "call", name, n), where n counts the calls before it in
    the same function, in line order, from 0."""
    sources = sources or answers.real_sources()
    index = answers.Index(sources)
    sites = []
    for function in index.functions.values():
        if function.module not in modules:
            continue
        for node in function.nodes:
            if isinstance(node, ast.Call) and _name(node.func) == name:
                sites.append((function.module, function.qualname, "call", name, node.lineno))
    return keyed(sites)


def _texts(node):
    """The constant parts of a string expression: `value` for a text, each part of an f-string, or
    None for any other expression."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        return [p.value for p in node.values if isinstance(p, ast.Constant)]
    return None


def _step_pattern(node, constants):
    """A regular expression for the text of the first item of a returned pair, when that item is
    a step, or None. A step is a text with a space in it, an f-string with a space in a constant
    part (each value in it matches anything), or a name ending in `_DO`, which stands for the
    text of that module-level constant."""
    if isinstance(node, ast.Name) and node.id.endswith("_DO"):
        value = constants.get(node.id)
        assert value is not None, f"{node.id} is no module-level text"
        return re.compile(re.escape(value), re.DOTALL)
    parts = _texts(node)
    if parts is None or not any(" " in part for part in parts):
        return None
    if isinstance(node, ast.Constant):
        return re.compile(re.escape(node.value), re.DOTALL)
    found = ""
    for part in node.values:
        found += re.escape(part.value) if isinstance(part, ast.Constant) else ".*?"
    return re.compile(found, re.DOTALL)


def pairs(sources=None, modules=("refusal",)):
    """Each (do, why) pair that a function of `modules` returns, from `sources` (the modules of
    `nexkit/` by default), as {(module, qualname, "pair", n): pattern}: a `return` of two items
    whose first is a step (`_step_pattern`). `n` counts the pairs of one function in line order,
    from 0, and the pattern matches what the step's text starts with."""
    sources = sources or answers.real_sources()
    index = answers.Index(sources)
    found = {}
    for module in modules:
        constants = {}
        for stmt in index.trees[module].body:
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                target, texts = stmt.targets[0], _texts(stmt.value)
                if isinstance(target, ast.Name) and texts and isinstance(stmt.value, ast.Constant):
                    constants[target.id] = stmt.value.value
        for function in index.functions.values():
            if function.module != module:
                continue
            returns = sorted(
                (n for n in function.nodes if isinstance(n, ast.Return)),
                key=lambda n: (n.lineno, n.col_offset),
            )
            number = 0
            for node in returns:
                if not isinstance(node.value, ast.Tuple) or len(node.value.elts) != 2:
                    continue
                pattern = _step_pattern(node.value.elts[0], constants)
                if pattern is not None:
                    found[(module, function.qualname, "pair", number)] = pattern
                    number += 1
    return found


def comment_event(number, body, login="olivia", on_pull=False, comment_id=7):
    """The `issue_comment` event of a comment `body` that `login` posts on `number`."""
    issue = {"number": number}
    if on_pull:
        issue["pull_request"] = {}
    user = {"login": login, "type": "User"}
    return {
        "action": "created",
        "issue": issue,
        "comment": {"id": comment_id, "body": body, "user": user},
    }


# The command that a person posts for the action that a decision of `route` starts, and the
# action that `route` decides for each command that a reply names.
COMMAND_OF = {"plan": "plan", "implement": "go", "fix": "fix", "review": "review"}
STARTS = {
    "plan": "plan",
    "go": "implement",
    "fix": "fix",
    "review": "review",
    "trust": "maintain",
    "split": "maintain",
}
# What a reply says to do on GitHub, besides a command: "post the command again" and "comment the
# command again" are the stopped run's own command, and each other step is one action on the fake
# GitHub.
AGAIN = re.compile(r"\b(?:post|comment) (?:the|its) command again\b")
ACTIONS = {
    "merge": re.compile(r"\bmerge (?:the pull request|it)\b"),
    "close-pull": re.compile(r"\bclose (?:the pull request|it)\b"),
    "close-issue": re.compile(r"\bclose the issue\b|\band its issue\b"),
    "approve": re.compile(r"\bapprove the pull request\b"),
    "delete-state": re.compile(r"\bdelete the `### NexKit state` comment\b"),
    "push": re.compile(
        r"\bpush a (?:new )?commit to (?:the pull request's|pull request #\d+'s) branch\b"
    ),
    "merge-base": re.compile(
        r"\bmerge (?:the base branch|`[^`]+`) into (?:it|the pull request's branch)\b"
    ),
}
# The actions that end the stored run that the item still holds. They come before the command that
# the person posts after them.
PREPARE = ("delete-state", "push", "merge-base")


def steps(reply, again=None, actions=False):
    """What `reply` tells a person to do, in its order: each `/nexkit` command it names, and
    "delete" when it names deleting a comment. With `again`, a reply that says to post the
    command again also gives `again`, the stopped run's own command. With `actions`, it also
    gives each action of `ACTIONS` that it names, in the order of their first words."""
    # The quoted refusal is shown as written, whole, so it may hold a command in backticks: it is
    # not a step.
    reply = reply.split(REFUSAL_WHY, 1)[0]
    named = re.findall(r"`/nexkit (\w+)", reply)
    # Deleting the item's state comment is an action of its own (`ACTIONS`), not a changed comment.
    deleted = re.search(r"\bdelete\b(?! the `### NexKit state` comment)", reply)
    found = [*dict.fromkeys(named), *(["delete"] if deleted else [])]
    if again is not None and AGAIN.search(reply) and again not in found:
        found.append(again)
    if actions:
        seen = [(m.start(), name) for name, rx in ACTIONS.items() if (m := rx.search(reply))]
        found += [name for _, name in sorted(seen)]
    return found


def play(gh, cfg, number, command, pull=None, login="olivia"):
    """The decision of `route` for a writer's `/nexkit {command}`, posted on pull request `pull`
    for `fix` and `review`, and on issue `number` for any other command."""
    on_pull = bool(pull) and command in route.PR_COMMANDS
    target = pull if on_pull else number
    text = f"/nexkit {command} as asked" if command == "fix" else f"/nexkit {command}"
    asked = gh.human_comment(target, text, login=login)
    event = comment_event(target, text, login=login, on_pull=on_pull, comment_id=asked["id"])
    return route.route(gh, "issue_comment", event, cfg=cfg)


def delete_changed(gh, number, pull=None):
    """Delete each comment of the App on item `number` and its pull request `pull` that someone
    else changed, as a person who reads the reply does."""
    for where in (number, pull):
        if where is None:
            continue
        gh.issue_comments[where] = [
            c for c in gh.issue_comments[where] if not (by_bot(c) and changed_by(c))
        ]


def approve(gh, cfg, pull, login="olivia"):
    """A writer's approval of the head of pull request `pull`: the review on the fake GitHub, and
    the decision of `route` for its `pull_request_review` event."""
    head = gh.pulls[pull]["head"]["sha"]
    review = {"id": 90 + len(gh.pr_reviews[pull]), "state": "APPROVED", "commit_id": head}
    gh.pr_reviews[pull].append({**review, "user": {"login": login}})
    event = {
        "action": "submitted",
        "review": {**review, "state": "approved", "user": {"login": login, "type": "User"}},
        "pull_request": {"number": pull, "head": gh.pulls[pull]["head"]},
    }
    return route.route(gh, "pull_request_review", event, cfg=cfg)


def act_on_github(gh, cfg, number, step, pull, login, push=None):
    """Carry out the action `step` of `ACTIONS` on the fake GitHub, as a person does on its
    page: merging the pull request also closes its issue, as GitHub's closing keyword does. A
    push, or a merge of the base branch, makes the new head that `push(pull)` gives, when
    `push` is given, and "f" * 40 otherwise."""
    on_issue = step in ("close-issue", "delete-state")
    assert pull is not None or on_issue, f"`{step}` names a pull request, none is open"
    if step == "merge":
        gh.merge(pull, gh.pulls[pull]["head"]["sha"])
        gh.issues[number].update(state="closed", state_reason="completed")
    elif step == "close-pull":
        gh.close_pull(pull)
    elif step == "close-issue":
        gh.close_issue(number)
    elif step == "delete-state":
        gh.issue_comments[number] = [
            c for c in gh.issue_comments[number] if not c["body"].startswith("### NexKit state")
        ]
    elif step in ("push", "merge-base"):
        gh.pulls[pull]["head"]["sha"] = push(pull) if push else "f" * 40
    else:
        return approve(gh, cfg, pull, login)
    return None


def follow(
    gh,
    cfg,
    number,
    reply,
    pull=None,
    login="olivia",
    only=None,
    now=None,
    act=None,
    where=None,
    again=None,
    actions=False,
    push=None,
):
    """Follow `reply` on the fake GitHub as `steps` reads it, or only the step `only` (or the
    steps that it lists). Each
    command of it is played through `route` as a writer's comment (`play`), and a deletion
    removes the changed comments of the App and runs autopilot's step for the item at `now`,
    in the scope `where`. A step that is no command, such as adding a milestone, is `act`: it is
    called with the fake GitHub, then autopilot's step for the item runs. With `again`, "post the
    command again" plays that command. With `actions`, merging, closing and approving are done
    on the fake GitHub (`act_on_github`) and give None, or the decision of `route` for an
    approval; the caller reads `nexkit status` after them. A push takes the head that `push(pull)`
    gives, as `act_on_github` says. It returns [(step, result)]: the route
    decision of a command, and autopilot's step for a deletion or for `act` (as "act")."""
    open_pulls = {number: pull} if pull else {}

    def assessed():
        return autopilot._assess(gh, cfg, gh.issue(number), open_pulls, now=now, where=where)

    results = []
    wanted = (only,) if isinstance(only, str) else only
    named = sorted(steps(reply, again, actions), key=lambda step: step not in PREPARE)
    for step in named:
        if wanted is not None and step not in wanted:
            continue
        if step == "delete":
            delete_changed(gh, number, pull)
            results.append((step, assessed()))
        elif step in ACTIONS:
            results.append((step, act_on_github(gh, cfg, number, step, pull, login, push)))
        else:
            results.append((step, play(gh, cfg, number, step, pull, login)))
    if act is not None:
        act(gh)
        results.append(("act", assessed()))
    return results
