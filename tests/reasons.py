"""Finds the reasons for which NexKit refuses a command or waits for a person, from the code, and
follows the step that a reply names, on the fake GitHub.

`found` parses `nexkit/` for each `person(` call, each `*_DO` step and each construction of
`host.Refused` or one of its subclasses (the causes that `host.STEPS` gives a step). `follow`
plays what a reply tells a person to do: each `/nexkit` command that it names as a writer's
comment, and the deletion of the comments of the App that someone else changed, then autopilot's
step for the item. A case passes its own `act` for a step that is no command, its own `now`, and
the `where` of autopilot's scope. `tests/test_reasons_refused.py` uses them for the engine's
refusals, `tests/test_reasons_autopilot.py` for autopilot's waits, and later parts of the same
work use them for a run's mentions.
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
    """What the first argument of a `person(` call is: the text of a name or an attribute, or
    `<expr>`."""
    if not call.args:
        return "<expr>"
    argument = call.args[0]
    if isinstance(argument, (ast.Name, ast.Attribute)):
        return ast.unparse(argument)
    return "<expr>"


def found(sources=None):
    """Each reason in `sources` (module name to text, default the modules of `nexkit/`) as
    (module, qualname, kind, key, lineno):

    - "person": a call of `autopilot.person`, with the first argument's text as its key.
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
        calls(module, "<module>", answers._own(tree), None)
        for stmt in tree.body:
            if not isinstance(stmt, ast.Assign):
                continue
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id.endswith("_DO"):
                    reasons.append((module, "<module>", "do", target.id, stmt.lineno))
    return sorted(reasons)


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


def steps(reply):
    """What `reply` tells a person to do, in its order: each `/nexkit` command it names, and
    "delete" when it names deleting a comment."""
    # The quoted refusal is shown as written, whole, so it may hold a command in backticks: it is
    # not a step.
    reply = reply.split(REFUSAL_WHY, 1)[0]
    named = re.findall(r"`/nexkit (\w+)", reply)
    return [*dict.fromkeys(named), *(["delete"] if re.search(r"\bdelete\b", reply) else [])]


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


def follow(
    gh, cfg, number, reply, pull=None, login="olivia", only=None, now=None, act=None, where=None
):
    """Follow `reply` on the fake GitHub as `steps` reads it, or only the step `only`. Each
    command of it is played through `route` as a writer's comment (`play`), and a deletion
    removes the changed comments of the App and runs autopilot's step for the item at `now`,
    in the scope `where`. A step that is no command, such as adding a milestone, is `act`: it is
    called with the fake GitHub, then autopilot's step for the item runs. It returns [(step,
    result)]: the route decision of a command, and autopilot's step for a deletion or for `act`
    (as "act")."""
    open_pulls = {number: pull} if pull else {}

    def assessed():
        return autopilot._assess(gh, cfg, gh.issue(number), open_pulls, now=now, where=where)

    results = []
    for step in steps(reply):
        if only is not None and step != only:
            continue
        if step == "delete":
            delete_changed(gh, number, pull)
            results.append((step, assessed()))
        else:
            results.append((step, play(gh, cfg, number, step, pull, login)))
    if act is not None:
        act(gh)
        results.append(("act", assessed()))
    return results
