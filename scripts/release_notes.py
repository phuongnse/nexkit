#!/usr/bin/env python3
"""Print the GitHub release notes of a NexKit version.

    release_notes.py [VERSION] [--at COMMIT]            default: the version in nexkit/__init__.py
    release_notes.py X.Y.Z-rc.N --at COMMIT             a prerelease's notes: the entry of X.Y.Z
    release_notes.py --missing [VERSION] [--at COMMIT]  the commits the entry leaves out

The notes are the version's CHANGELOG.md entry, with links made absolute at the tag, then
`## Upgrade` and `## Install`. HTML comments of the entry are left out of them.

With `--at`, the script fetches from `origin`, then reads CHANGELOG.md and the version of
nexkit/__init__.py at COMMIT through git, so the notes do not depend on the checkout. Without
`--at` it uses the commit of the existing tag `vVERSION`, and asks for `--at` when there is none.
It refuses when the version at the commit is not X.Y.Z, and while `--missing` at the commit lists
any commit. Upgrade always changes the three refs of the caller workflow and
ends with `nexkit doctor`; the steps in between come from the entry's `### Upgrade`
subsection, a list. An entry without one changes neither the configuration nor the
caller's permissions.

`--missing` prints `<short sha> <subject>` for each commit on `origin/main` (or at COMMIT), oldest
first, since the highest release tag below VERSION, when the entry cites none of the `#N` numbers in
the commit's subject or body. A squash merge often names its issue only in its body. A commit that
the entry's comment `<!-- Left out: #1685, cc1093e -->` names by number or by short sha is not
listed, and neither is a commit that changes CHANGELOG.md, which only a release pull request does.
A commit with no number in either, and not named by its sha, is always listed. Without `--at` it
reads the entry from the working tree and fetches nothing.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nexkit import __version__  # noqa: E402
from nexkit.scaffold import KIT_REPOSITORY, WORKFLOW_PATH  # noqa: E402

CHANGELOG = ROOT / "CHANGELOG.md"
INSTALL = """## Install

```text
/plugin marketplace add phuongnse/nexkit
/plugin install nexkit@nexkit
```

Then run `/nexkit:setup` in your repository. See [Set up by hand](docs/setup.md#set-up-by-hand)
to set up without the plugin."""
# A link to a file of the repository, such as `](docs/configuration.md#agents)`.
RELATIVE_LINK = re.compile(r"\]\((?!https?://|#|mailto:)([^)\s]+)\)")
ITEM = re.compile(r"^(?:[-*]|\d+\.) ")
TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
# A prerelease of a version, whose notes are that version's entry at the prerelease's tag.
PRERELEASE = re.compile(r"(\d+\.\d+\.\d+)-rc\.[1-9]\d*")
# An HTML comment of an entry, with the blank space around it on its line, which the notes omit.
COMMENT = re.compile(r"[ \t]*<!--.*?-->[ \t]*\n?", re.S)
# The comment that lists the commits an entry leaves out.
LEFT_OUT = re.compile(r"<!--\s*Left out:(.*?)-->", re.S)
SHA = re.compile(r"\b[0-9a-f]{7,40}\b")
VERSION_LINE = re.compile(r'^__version__ = "([^"]+)"', re.M)
NUMBER = re.compile(r"#(\d+)")
RANGE = re.compile(r"#(\d+) to #(\d+)")


class NotesError(ValueError):
    pass


def entry(text, version):
    """The text under `## VERSION` in the changelog."""
    match = re.search(rf"^## {re.escape(version)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not match:
        raise NotesError(f"CHANGELOG.md has no entry for {version}.")
    return match.group(1).strip()


def upgrade_steps(section):
    """(the changes, each item of the `### Upgrade` subsection as a list of lines). An item's
    later lines keep their indentation under its first line, so it can hold a code block."""
    changes, *rest = re.split(r"^### Upgrade[ \t]*\n", section, maxsplit=1, flags=re.M)
    steps, indent = [], 0
    for line in (rest[0] if rest else "").splitlines():
        marker = ITEM.match(line)
        if marker:
            indent = marker.end()
            steps.append([line[indent:]])
        elif not line.strip():
            if steps:
                steps[-1].append("")
        elif steps and line.startswith(" " * indent):
            steps[-1].append(line[indent:])
        else:
            raise NotesError("### Upgrade must be a list, each item continued under its text.")
    for step in steps:
        while step[-1] == "":
            step.pop()
    return changes.strip(), steps


def absolute(text, tag, repo=KIT_REPOSITORY):
    return RELATIVE_LINK.sub(
        lambda m: f"](https://github.com/{repo}/blob/{tag}/{m.group(1)})", text
    )


def base_version(version):
    """X.Y.Z of VERSION, which may be a prerelease `X.Y.Z-rc.N`."""
    prerelease = PRERELEASE.fullmatch(version)
    return prerelease.group(1) if prerelease else version


def notes(version, text):
    """The notes of VERSION, or of the prerelease VERSION `X.Y.Z-rc.N`: the entry of X.Y.Z, with
    its links and refs at the prerelease's own tag, which exists while `vX.Y.Z` does not yet."""
    tag = f"v{version}"
    section = re.sub(r"\n{3,}", "\n\n", COMMENT.sub("", entry(text, base_version(version))))
    changes, steps = upgrade_steps(section)
    refs = (
        f"In `{WORKFLOW_PATH}`, change each ref of NexKit to `{tag}`: the `uses:` refs of the "
        f"`nexkit` and `item` jobs, and `nexkit_ref`. "
        f"Or run `nexkit init --force --kit-ref {tag}` and restore your config."
    )
    items = [[refs], *steps, ["Run `nexkit doctor`."]]
    lines = ["## Upgrade", ""]
    for number, item in enumerate(items, 1):
        marker = f"{number}. "
        lines.append(marker + item[0])
        lines += [" " * len(marker) + line if line else "" for line in item[1:]]
    if not steps:
        lines += ["", "The configuration and the caller's permissions do not change."]
    body = "\n\n".join([changes, "\n".join(lines), INSTALL])
    return absolute(body, tag) + "\n"


def cited(section):
    """The numbers an entry cites: each `#N`, and every number of a range `#A to #B`."""
    numbers = {int(n) for n in NUMBER.findall(section)}
    for low, high in RANGE.findall(section):
        numbers.update(range(int(low), int(high) + 1))
    return numbers


def git(cwd, *args):
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if done.returncode:
        raise NotesError(f"git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout


def previous_tag(version, cwd=ROOT):
    """The highest `vA.B.C` tag strictly below VERSION."""
    current = TAG.fullmatch(f"v{version}")
    if not current:
        raise NotesError(f"{version} is not a version X.Y.Z.")
    below = []
    for name in git(cwd, "tag", "--list", "v*").split():
        found = TAG.fullmatch(name)
        if found and tuple(map(int, found.groups())) < tuple(map(int, current.groups())):
            below.append((tuple(map(int, found.groups())), name))
    if not below:
        raise NotesError(f"No release tag vA.B.C below v{version}.")
    return max(below)[1]


def left_out_shas(section):
    """The commit hashes that the entry's `<!-- Left out: ... -->` comments name."""
    return {sha for comment in LEFT_OUT.findall(section) for sha in SHA.findall(comment)}


def missing(version, text, cwd=ROOT, ref="origin/main"):
    """`<short sha> <subject>` of each commit since the previous release that the entry of
    VERSION does not cite, oldest first. A commit counts as cited when the entry cites any `#N`
    number in its subject or its body, or when its `Left out` comment names its sha. A commit that
    changes CHANGELOG.md is never listed. A commit with no number in either is always listed."""
    version = base_version(version)
    section = entry(text, version)
    numbers = cited(section)
    prefixes = left_out_shas(section)
    tag = previous_tag(version, cwd)
    span = f"{tag}..{ref}"
    changelog = set(git(cwd, "log", "--format=%H", span, "--", "CHANGELOG.md").split())
    out = git(cwd, "log", "-z", "--reverse", "--format=%H%x1f%h%x1f%s%x1f%b", span)
    left = []
    for record in filter(None, out.split("\0")):
        full, sha, subject, body = record.lstrip("\n").split("\x1f", 3)
        if full in changelog or any(full.startswith(prefix) for prefix in prefixes):
            continue
        found = {int(n) for n in NUMBER.findall(subject + "\n" + body)}
        if not found & numbers:
            left.append(f"{sha} {subject}")
    return left


def fetch(cwd=ROOT):
    git(cwd, "fetch", "--quiet", "--tags", "origin")


def show(cwd, commit, path):
    return git(cwd, "show", f"{commit}:{path}")


def resolve(version, at, cwd=ROOT):
    """The full sha of AT, or of the tag of VERSION, after a fetch from `origin`."""
    fetch(cwd)
    name = at or f"refs/tags/v{version}"
    try:
        return git(cwd, "rev-parse", "--verify", f"{name}^{{commit}}").strip()
    except NotesError:
        if at:
            raise
        raise NotesError(f"No tag v{version}; pass --at <commit>.") from None


def notes_at(version, at=None, cwd=ROOT):
    """The notes of VERSION, from the entry and the version at the commit AT or the tag of
    VERSION. They are refused while a commit since the last release is missing from the entry."""
    sha = resolve(version, at, cwd)
    text = show(cwd, sha, "CHANGELOG.md")
    found = VERSION_LINE.search(show(cwd, sha, "nexkit/__init__.py"))
    wanted = base_version(version)
    if not found or found.group(1) != wanted:
        raise NotesError(
            f"nexkit/__init__.py at {sha[:7]} has version {found and found.group(1)}, not {wanted}."
        )
    left = missing(version, text, cwd, ref=sha)
    if left:
        lines = "".join(f"\n{line}" for line in left)
        raise NotesError(
            f"At {sha[:7]}, the entry of {wanted} leaves out {len(left)} commit(s):{lines}\n"
            "Add each to the entry, or to its `<!-- Left out: ... -->` comment."
        )
    return notes(version, text)


def main(argv):
    parser = argparse.ArgumentParser(description="Print the release notes of a NexKit version.")
    parser.add_argument("version", nargs="?", default=__version__)
    parser.add_argument("--missing", action="store_true", help="list commits the entry leaves out")
    parser.add_argument("--at", metavar="COMMIT", help="read the entry and the version at COMMIT")
    args = parser.parse_args(argv)
    try:
        if args.missing:
            if args.at:
                sha = resolve(args.version, args.at, ROOT)
                lines = missing(args.version, show(ROOT, sha, "CHANGELOG.md"), ROOT, ref=sha)
            else:
                lines = missing(args.version, (ROOT / "CHANGELOG.md").read_text())
            sys.stdout.write("".join(f"{line}\n" for line in lines))
            return 0
        sys.stdout.write(notes_at(args.version, args.at, ROOT))
    except NotesError as exc:
        raise SystemExit(str(exc)) from None
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
