"""The engine's protocol: the JSON Schemas of its events, actions and their results, each
stage's result and the state document, as docs/engine.md describes them.

The schemas are the contract every host and runner reads, so they live as JSON files in
`v1/`, and NexKit reads its stages' result schemas from them too. Each file names its dialect
(`$schema`) and its URI (`$id`, under `BASE`), so that a standard validator in any language
resolves their relative `$ref`s; `$comment` keys explain a schema to people, and `x-since` names
the minor version that added a field; a new value is a new major (docs/engine.md#versions).
`load` leaves these out, so an agent gets only the keywords that check its result.
"""

from __future__ import annotations

import functools
import json
from pathlib import Path, PurePosixPath

from ..schema import problems

# The protocol's version. The state document has a schema version of its own
# (`state.schema.json`), so that a state can move on without a new protocol.
VERSION = 1
# The most problems `check` tells. A request that breaks the protocol in many places, such as
# a large array of wrong items, is refused as fast and as briefly as one that breaks it once.
LIMIT = 20
# The protocol's minor version: the one place it lives. Each field added after 1.0
# carries `"x-since": "1.<minor>"`, and `describe` reports it.
MINOR = 10
ROOT = Path(__file__).parent / f"v{VERSION}"
# The JSON Schema dialect of every file, and the URI each file's `$id` starts with.
DIALECT = "https://json-schema.org/draft/2020-12/schema"
BASE = f"https://github.com/phuongnse/nexkit/protocol/v{VERSION}/"
# The schemas of the state document's earlier versions, by version: what a stored document of
# that version is checked against before `current_state` moves it on (docs/engine.md#versions).
# They are outside `*.schema.json`, so that the frozen copy and `names` leave them be.
STEPS = {
    1: "state.1.json",
    2: "state.2.json",
    3: "state.3.json",
    4: "state.4.json",
    5: "state.5.json",
    6: "state.6.json",
    7: "state.7.json",
    8: "state.8.json",
}
# The state document's current schema version (`state.schema.json`).
STATE_VERSION = 9
# The keys that describe a file rather than a value, which `load` leaves out.
ANNOTATIONS = ("$comment", "$schema", "$id", "x-since")


def plain(value):
    """A copy of `value` without the keys in `ANNOTATIONS`, at every depth."""
    if isinstance(value, dict):
        return {key: plain(sub) for key, sub in value.items() if key not in ANNOTATIONS}
    if isinstance(value, list):
        return [plain(item) for item in value]
    return value


@functools.cache
def _read(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def load(name):
    """The schema in `v1/<name>`, such as "results/plan.schema.json", without the keys that
    describe the file (`ANNOTATIONS`)."""
    return plain(_read(name))


def _refs(ref, base):
    path, _, pointer = ref.partition("#")
    name = str(PurePosixPath(base).parent / path) if path else base
    name = "/".join(_normal(PurePosixPath(name).parts, ref))
    return _at(_read(name), pointer), name


def _at(schema, pointer):
    for part in filter(None, pointer.split("/")):
        schema = schema[part]
    return schema


def _normal(parts, ref):
    out = []
    for part in parts:
        if part == ".." and not out:
            raise ValueError(f"{ref} leaves v{VERSION}/")
        if part == "..":
            out.pop()
        elif part != ".":
            out.append(part)
    return out


def finding_location(file, line):
    """A review finding's `location` from the `file` and `line` that a host of files keeps:
    `file:line`, `file` alone when the line is 0, and an empty string when there is no file."""
    if not file:
        return ""
    return f"{file}:{line}" if line else str(file)


def check(value, name, where="value"):
    """The ways `value` breaks the schema in `v1/<name>`, as short sentences: at most `LIMIT`,
    then "and more". `name` may point into the file, such as
    "results/checklist.schema.json#/$defs/review"."""
    name, _, pointer = name.partition("#")
    found = problems(value, _at(_read(name), pointer), where, _refs, name, LIMIT)
    return found if len(found) <= LIMIT else [*found[:LIMIT], "and more"]


def names(folder):
    """The names in a folder of `v1/`, such as the event kinds in "events"."""
    return sorted(
        path.name.removesuffix(".schema.json")
        for path in (ROOT / folder).glob("*.schema.json")
        if not path.name.endswith(".result.schema.json")
    )


def current_state(state, where="state"):
    """(state stepped to the current schema version, problems). A stored document of an earlier
    version is checked against its own schema (`STEPS`) and, when it fits, goes up one version
    and is checked against that version's schema in turn, until it is current: versions 2, 3, 4
    and 5 each add only an optional field, version 6 a value of `waits[].for`, version 7 the
    optional `rounds.toCount` and `rounds.conflictRound` and version 8 the value `closeRefused` of
    `attention.cause`, so the rest of an earlier document is already a later one. Version 9 adds
    the optional `partsStated`, and the step from 8 sets it on a document that waits in `split`
    on parts with none being filed: an older document cannot say who made its split, and a split
    taken as stated is never planned again, so no agent time goes to a split that a person made.
    A document in any other state, or one whose parts are being filed (a pending `createParts`),
    gets no flag. A broken one is returned as it was, with its problems. A document of
    any other version, including a `schemaVersion` that is no integer (`True` is not a 1), passes
    through unchanged, for the current schema to check."""
    version = state.get("schemaVersion") if isinstance(state, dict) else None
    stepped = state
    while type(version) is int and version in STEPS:
        found = check(stepped, STEPS[version], where)
        if found:
            return state, found
        version += 1
        stepped = {**stepped, "schemaVersion": version}
        if version == 9 and _split_waits_on_parts(stepped):
            stepped["partsStated"] = True
    return stepped, []


def _split_waits_on_parts(state):
    """Whether the version 8 `state` is in `split`, lists parts and has no `createParts` that
    is pending: the split whose maker an older document cannot tell (`current_state`)."""
    return (
        state["state"] == "split"
        and bool(state["parts"])
        and not any(action["kind"] == "createParts" for action in state["pending"])
    )
