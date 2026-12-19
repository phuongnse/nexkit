"""Minimal GitHub REST client for the calls NexKit makes."""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import threading
import time
from collections import Counter, deque
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from . import state

WRITE_ROLES = {"admin", "maintain", "write"}
TRUSTED_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}


# The most a download from GitHub reads, such as a job's log or an artifact's zip, unless
# the caller gives its own limit.
DOWNLOAD_LIMIT = 64_000_000
# The version of the file `GitHub.save_reads` writes
READS_VERSION = 1
DISPATCH = re.compile(r"/actions/workflows/[^/]+/dispatches$")
PROTECTION = re.compile(r"/branches/[^/]+/protection")
# Path segments of reads that are never saved: they hold what people with read access may not see
LEFT_OUT = {"collaborators", "dependabot", "rules", "installation"}
# What starts a job's log that NexKit cut, as one longer than a download reads: only its
# end is kept, so what failed last is never what is cut.
LOG_CUT = b"[NexKit: the start of this log is cut; what follows is its end.]\n"
# How many open Dependabot alerts a sweep reads, the oldest first: one page.
DEPENDABOT_ALERTS = 100
# The farthest rate-limit reset, in seconds, that a call waits for. A call whose limit
# resets later fails at once, since short tries cannot pass before it.
NEAR = 120


def _now():
    return datetime.now(UTC)


def _reset(headers, now):
    """When the rate limit that GitHub's answer reports resets, as an aware UTC time, or
    None: `retry-after` (seconds from `now`), else `x-ratelimit-reset` (Unix seconds) when
    `x-ratelimit-remaining` is 0. A header that is not a whole number gives None."""
    headers = headers or {}
    try:
        after = str(headers.get("retry-after") or "").strip()
        if after.isascii() and after.isdigit():
            return now + timedelta(seconds=int(after))
        at = str(headers.get("x-ratelimit-reset") or "").strip()
        left = str(headers.get("x-ratelimit-remaining") or "").strip()
        if left == "0" and at.isascii() and at.isdigit():
            return datetime.fromtimestamp(int(at), UTC)
    except (OverflowError, OSError, ValueError, AttributeError):
        pass
    return None


def log_end(data, limit=DOWNLOAD_LIMIT):
    """A job's log as NexKit keeps it: whole, or when longer than `limit` bytes, `LOG_CUT`
    and then its last `limit` bytes from the first line that starts among them."""
    if len(data) <= limit:
        return data
    end = data[-limit:]
    return LOG_CUT + end[end.find(b"\n") + 1 :]


def _read(resp, limit, end):
    """At most `limit + 1` bytes of a response: its first, or with `end` its last, read
    in parts so a long one never stays whole in memory."""
    if not end:
        return resp.read(limit + 1)
    parts, size = deque(), 0
    while part := resp.read(1 << 20):
        parts.append(part)
        size += len(part)
        while size - len(parts[0]) > limit:
            size -= len(parts.popleft())
    return b"".join(parts)[-(limit + 1) :]


class _NoRedirect(HTTPRedirectHandler):
    """Leave redirects to the caller, so the token never goes to another host."""

    def redirect_request(self, *args, **kwargs):
        return None


# The required checks and statuses of a pull request's head (see `required_contexts`).
REQUIRED_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      commits(last: 1) {
        nodes {
          commit {
            oid
            statusCheckRollup {
              contexts(first: 100) {
                nodes {
                  __typename
                  ... on CheckRun {
                    name
                    conclusion
                    isRequired(pullRequestNumber: $number)
                  }
                  ... on StatusContext {
                    context
                    state
                    isRequired(pullRequestNumber: $number)
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}
"""


# Who edited an issue's text, and when: GitHub keeps each edit, and the first entry is its
# author.
EDITORS_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    issue(number: $number) {
      userContentEdits(first: 100) {
        pageInfo { hasNextPage }
        nodes { editedAt editor { __typename login } }
      }
    }
  }
}
"""


# What closed an issue, last: a commit, or a pull request, whose merge commit is the one.
CLOSER_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    issue(number: $number) {
      timelineItems(itemTypes: [CLOSED_EVENT], last: 1) {
        nodes {
          ... on ClosedEvent {
            closer {
              __typename
              ... on Commit { oid }
              ... on PullRequest { mergeCommit { oid } }
            }
          }
        }
      }
    }
  }
}
"""


# Who edited each of some comments: `nodes` answers in the order of `ids`, null for an id that
# is no comment. Beyond a first page, a query for one comment follows with `after`.
COMMENT_EDITS_QUERY = """
query($ids: [ID!]!, $after: String) {
  nodes(ids: $ids) {
    ... on IssueComment {
      userContentEdits(first: 100, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes { editor { __typename login } }
      }
    }
  }
}
"""

# The revisions of one comment with their texts, for a comment that someone other than the App
# edited (see `GitHub._revision_editors`). A smaller page keeps answers with long texts small.
COMMENT_REVISIONS_QUERY = """
query($ids: [ID!]!, $after: String) {
  nodes(ids: $ids) {
    ... on IssueComment {
      userContentEdits(first: 25, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes { editedAt diff editor { __typename login } }
      }
    }
  }
}
"""

# The revisions of an issue's text with their texts, as `COMMENT_REVISIONS_QUERY` reads a
# comment's (see `GitHub.issue_revisions`).
ISSUE_REVISIONS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    issue(number: $number) {
      userContentEdits(first: 25, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes { editedAt diff editor { __typename login } }
      }
    }
  }
}
"""

COMMENT_BATCH = 100


# What GitHub says about the reviews of a pull request: whether it is a draft, whether its
# reviews let it merge, and its review conversations (see `review_state`).
REVIEW_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      isDraft
      reviewDecision
      reviewThreads(first: 100) { nodes { isResolved } }
    }
  }
}
"""


def _required_state(item):
    """(name, "failed" | "pending" | "passed") of a check run or a commit status that
    GraphQL lists for a commit. A check run has a conclusion once it completed."""
    if item.get("__typename") == "CheckRun":
        conclusion = item.get("conclusion")
        if not conclusion:
            return item.get("name"), "pending"
        return item.get("name"), "failed" if conclusion in ("FAILURE", "TIMED_OUT") else "passed"
    state = item.get("state")
    if state in ("FAILURE", "ERROR"):
        return item.get("context"), "failed"
    return item.get("context"), "pending" if state in ("PENDING", "EXPECTED") else "passed"


class GitHubError(RuntimeError):
    def __init__(self, status, message, reset=None):
        super().__init__(f"GitHub API {status}: {message}")
        self.status = status
        # When a rate limit resets, if GitHub's answer says so (see `_reset`).
        self.reset = reset
        # GitHub's primary or secondary rate limit refused the call, as a 429 or a 403 that
        # names it; any other 403 is a refusal.
        self.rate_limited = status == 429 or (
            status == 403 and "rate limit" in str(message).lower()
        )
        # A server error, a rate limit, or a connection that failed (status 0): another try
        # a little later may pass. A refusal, such as a missing permission, is not.
        self.transient = status == 0 or status >= 500 or self.rate_limited


def alerts_off(text):
    """Whether GitHub's answer `text` says that a repository has Dependabot alerts turned
    off, not that the caller may not read them. Both are a 403; only the words differ."""
    return "alerts are disabled" in str(text).lower()


_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_OPERATION = re.compile(r"\s*(?:query|mutation)\s+([A-Za-z_]\w*)")


def request_kind(method, url, query=None):
    """The kind of a request, to count what a command spent by kind: the method and the path
    without the repository, with each part that names one item (a number, a sha, a branch or
    ref, the workflow file, a file path, a user) replaced by a placeholder such as `{n}`. A
    GraphQL `query` is `POST graphql` and its operation name, when it has one."""
    if query is not None:
        found = _OPERATION.match(query) if isinstance(query, str) else None
        return f"{method} graphql" + (f" {found.group(1)}" if found else "")
    path = urlsplit(url).path
    path = path.removeprefix("/api/v3")
    path = re.sub(r"^/repos/[^/]+/[^/]+", "", path).strip("/")
    if not path:
        return f"{method} repository"
    parts = path.split("/")
    out = []
    i = 0
    while i < len(parts):
        part = parts[i]
        before = parts[i - 1] if i else ""
        if part.isascii() and part.isdigit():
            out.append("{n}")
        elif _SHA.fullmatch(part):
            out.append("{sha}")
        elif before in ("heads", "tags") or parts[max(i - 2, 0) : i] == ["rules", "branches"]:
            out.append("{ref}")
            break
        elif before == "branches" and i == 1:
            end = parts.index("protection") if "protection" in parts else len(parts)
            out.append("{ref}")
            i = end
            continue
        elif before == "compare":
            out.append("{ref}...{ref}")
            break
        elif before == "workflows" and i >= 2 and parts[i - 2] == "actions":
            out.append("{workflow}")
        elif before == "contents":
            out.append("{path}")
            break
        elif before in ("collaborators", "users"):
            out.append("{user}")
        else:
            out.append(part)
        i += 1
    return f"{method} {'/'.join(out)}"


class Usage:
    """What a command spent of GitHub's rate limits: the requests it sent to the API, those
    answered `304 Not Modified` at no cost, and what each limit had left by the last answer."""

    def __init__(self):
        self.calls = 0
        self.free = 0
        # {kind of request: calls GitHub charged}
        self.kinds = Counter()
        # {resource: (calls left, reset as epoch seconds)}
        self.limits = {}
        self._lock = threading.Lock()

    def record(self, headers, free=False, kind=None):
        """Count one request, with the rate-limit headers of its answer. Only digits count.
        A request that was charged is also counted under its `kind`."""
        get = getattr(headers, "get", None)
        found = None
        if get is not None:
            resource = get("x-ratelimit-resource")
            left, reset = get("x-ratelimit-remaining"), get("x-ratelimit-reset")
            if (
                isinstance(left, str)
                and isinstance(reset, str)
                and left.isascii()
                and reset.isascii()
                and left.isdigit()
                and reset.isdigit()
            ):
                name = resource if isinstance(resource, str) and resource.isalnum() else "core"
                found = (name, (int(left), int(reset)))
        with self._lock:
            self.calls += 1
            self.free += bool(free)
            if kind and not free:
                self.kinds[kind] += 1
            if found:
                self.limits[found[0]] = found[1]

    def line(self):
        """One line for the log: the calls spent, those that cost nothing, what is left."""
        spent = self.calls - self.free
        text = f"GitHub API: {spent} {'call' if spent == 1 else 'calls'} spent"
        if self.free:
            text += f", {self.free} more answered 304 at no cost"
        left = []
        for name, (remaining, reset) in sorted(self.limits.items()):
            try:
                at = datetime.fromtimestamp(reset, UTC).strftime("%H:%M")
            except (OverflowError, OSError, ValueError):
                at = "?"
            left.append(f"{name}: {remaining} left, resets {at} UTC")
        return text + ("; " + "; ".join(left) if left else "") + "."

    def kinds_line(self):
        """One line for the log: the charged calls by kind of request, the most first. None
        when no call was charged."""
        if not self.kinds:
            return None
        ordered = sorted(self.kinds.items(), key=lambda item: (-item[1], item[0]))
        return "GitHub API calls by kind: " + ", ".join(f"{n} {kind}" for kind, n in ordered) + "."


_counting = []


@contextmanager
def counting():
    """Clients made inside share one `Usage`, which this yields."""
    usage = Usage()
    _counting.append(usage)
    try:
        yield usage
    finally:
        _counting.remove(usage)


def _valid_comment_memo(key, entry):
    """A comment's memo entry [updated_at, editors, revisions or None] as the client keeps it, or
    None for a bad shape."""
    if not isinstance(key, str) or not isinstance(entry, list) or len(entry) != 3:
        return None
    stamp, editors, revisions = entry
    if not isinstance(stamp, str) or not isinstance(editors, list):
        return None
    if not all(isinstance(login, str) for login in editors):
        return None
    if revisions is not None:
        if not isinstance(revisions, list):
            return None
        for item in revisions:
            if not (
                isinstance(item, list)
                and len(item) == 3
                and all(part is None or isinstance(part, str) for part in item)
            ):
                return None
        revisions = [tuple(item) for item in revisions]
    return (stamp, list(editors), revisions)


def _valid_issue_memo(key, entry):
    """An issue's memo entry [updated_at, [[login, time], ...]] as the client keeps it, or None."""
    if not isinstance(key, str) or not isinstance(entry, list) or len(entry) != 2:
        return None
    stamp, changes = entry
    if not isinstance(stamp, str) or not isinstance(changes, list):
        return None
    for item in changes:
        if not (
            isinstance(item, list)
            and len(item) == 2
            and isinstance(item[0], str)
            and (item[1] is None or isinstance(item[1], str))
        ):
            return None
    return (stamp, [tuple(item) for item in changes])


class GitHub:
    # How long `request` waits before each further try after a transient error, in seconds.
    # The `publish` job waits longer (see `publish.WAITS`): its writes carry a whole round.
    waits = (2, 4)

    def __init__(self, repository=None, token=None, api_url=None):
        self.repository = repository or os.environ["GITHUB_REPOSITORY"]
        self.token = token or os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        self.api_url = api_url or os.environ.get("GITHUB_API_URL") or "https://api.github.com"
        self.api_url = self.api_url.rstrip("/")
        self._roles = {}
        self.usage = _counting[-1] if _counting else Usage()
        # url -> (ETag, the body as GitHub sent it) of each read, for conditional reads
        self._etags = {}
        # the urls this command read: a 200 with an ETag, or a 304 served from `_etags`
        self._read = set()
        # GraphQL answers about editors, by the REST `updated_at` that stamps them, for
        # comments by node id and for issues by number; `_memo_used` holds what this command used
        self._memo = {"comments": {}, "issues": {}}
        self._memo_used = {"comments": set(), "issues": set()}
        self._lock = threading.Lock()

    # -- transport -----------------------------------------------------------------

    def request(self, method, path, body=None, params=None, waits=None):
        """`waits`: the seconds to wait before each further try after a transient error,
        `self.waits` unless given; `()` tries once. An error that gives a rate limit's reset
        waits once, in place of `waits`, for a reset at most `NEAR` seconds away and tries
        once more, whose error is raised whatever it is; a farther reset raises at once."""
        url = path if path.startswith("http") else f"{self.api_url}{path}"
        if params:
            url += "?" + urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        graphql = url == self._graphql_url() and isinstance(body, dict)
        kind = request_kind(method, url, body.get("query") if graphql else None)
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "nexkit",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if data is not None:
            headers["Content-Type"] = "application/json"
        # A write may change any resource GitHub links to what it wrote, so nothing read
        # before it is asked about again. A GraphQL query is a read sent as a POST. A workflow
        # dispatch changes only workflow runs, so it makes the client forget only what it read
        # under `actions/`. The GraphQL memo is stamped by `updated_at` and needs no clearing.
        with self._lock:
            if method != "GET" and url != self._graphql_url():
                if method == "POST" and DISPATCH.search(urlsplit(url).path):
                    for key in [k for k in self._etags if "/actions/" in urlsplit(k).path]:
                        del self._etags[key]
                        self._read.discard(key)
                else:
                    self._etags.clear()
                    self._read.clear()
        short = iter((*(self.waits if waits is None else waits), None))
        waited = False
        while True:
            with self._lock:
                known = self._etags.get(url) if method == "GET" else None
            sent = dict(headers)
            if known:
                sent["If-None-Match"] = known[0]
            try:
                with urlopen(Request(url, data, sent, method=method), timeout=60) as resp:
                    raw = resp.read()
                    self.usage.record(resp.headers, kind=kind)
                    etag = resp.headers.get("ETag") if method == "GET" else None
                    stored = isinstance(etag, str) and etag and getattr(resp, "status", 200) == 200
                    if raw and stored:
                        with self._lock:
                            self._etags[url] = (etag, raw)
                            self._read.add(url)
                    return json.loads(raw) if raw else None
            except HTTPError as exc:
                self.usage.record(exc.headers, free=exc.code == 304 and bool(known), kind=kind)
                if exc.code == 304 and known:
                    with self._lock:
                        self._read.add(url)
                    return json.loads(known[1])
                error = GitHubError(
                    exc.code,
                    exc.read().decode(errors="replace")[:500],
                    reset=_reset(exc.headers, _now()),
                )
            except (URLError, TimeoutError, ConnectionError) as exc:
                # A read that timed out or a connection that dropped, like a network error.
                error = GitHubError(0, str(getattr(exc, "reason", exc)))
            if not error.transient:
                raise error
            if error.reset is not None:
                delay = (error.reset - _now()).total_seconds()
                if waited or delay > NEAR:
                    raise error
                waited = True
                # GitHub gives the reset in whole seconds and clocks differ a little.
                time.sleep(max(0.0, delay) + 1)
                continue
            if waited:
                raise error
            wait = next(short)
            if wait is None:
                raise error
            time.sleep(wait)

    # -- reads kept from one command to the next ------------------------------------

    def _kept(self, url):
        """Whether the read of `url` may be saved and loaded: a read of this repository on this
        API host, other than the roles of collaborators, branch protection, rulesets, Dependabot
        alerts and the installation, which people with read access may not see. Only the path
        counts, never the query."""
        base, found = urlsplit(self.api_url), urlsplit(url)
        if (found.scheme, found.netloc) != (base.scheme, base.netloc):
            return False
        prefix = f"{base.path.rstrip('/')}/repos/{self.repository}"
        if found.path != prefix and not found.path.startswith(prefix + "/"):
            return False
        rest = found.path[len(prefix) :]
        return not (LEFT_OUT & set(rest.split("/")) or PROTECTION.search(rest))

    def save_reads(self, path):
        """Write what this command read of this repository, with each answer's ETag, and the
        editors answers it used, to the file `path`, for `load_reads` in a later command. It
        keeps no read that `_kept` leaves out, and none the command did not make, so that
        closed or vanished items drop out. Nothing is written, and False returned, when the
        file would be longer than `DOWNLOAD_LIMIT`. An `OSError` of the write is raised."""
        with self._lock:
            reads = {}
            for url in sorted(self._read):
                if url in self._etags and self._kept(url):
                    try:
                        reads[url] = [self._etags[url][0], self._etags[url][1].decode()]
                    except UnicodeDecodeError:
                        continue
            comments = {
                key: [stamp, list(editors), revisions]
                for key, (stamp, editors, revisions) in self._memo["comments"].items()
                if key in self._memo_used["comments"]
            }
            issues = {
                key: [stamp, [list(change) for change in changes]]
                for key, (stamp, changes) in self._memo["issues"].items()
                if key in self._memo_used["issues"]
            }
        text = json.dumps(
            {
                "version": READS_VERSION,
                "repository": self.repository,
                "reads": reads,
                "memo": {"comments": comments, "issues": issues},
            },
            sort_keys=True,
        )
        if len(text) > DOWNLOAD_LIMIT:
            return False
        Path(path).write_text(text)
        return True

    def load_reads(self, path):
        """Load a file `save_reads` wrote, so that a read of an unchanged resource comes back
        as a free 304. Whether it is True: nothing of a file that is missing, broken, of
        another version, repository or API host loads, and no error is raised. An entry that
        `_kept` leaves out or that has a bad shape is skipped. A read this client made itself
        is not replaced. This trusts the file: the caller checks where it came from."""
        try:
            found = json.loads(Path(path).read_text())
        except (OSError, ValueError):
            return False
        if not isinstance(found, dict) or found.get("version") != READS_VERSION:
            return False
        if found.get("repository") != self.repository:
            return False
        reads, memo = found.get("reads"), found.get("memo")
        if not isinstance(reads, dict) or not isinstance(memo, dict):
            return False
        comments, issues = memo.get("comments") or {}, memo.get("issues") or {}
        if not isinstance(comments, dict) or not isinstance(issues, dict):
            return False
        try:
            kept_reads = [(u, self._valid_read(u, e)) for u, e in reads.items()]
        except UnicodeEncodeError:
            return False
        kept_comments = [(k, _valid_comment_memo(k, e)) for k, e in comments.items()]
        kept_issues = [(k, _valid_issue_memo(k, e)) for k, e in issues.items()]
        with self._lock:
            for url, kept in kept_reads:
                if kept:
                    self._etags.setdefault(url, kept)
            for key, kept in kept_comments:
                if kept:
                    self._memo["comments"].setdefault(key, kept)
            for key, kept in kept_issues:
                if kept:
                    self._memo["issues"].setdefault(key, kept)
        return True

    def _valid_read(self, url, entry):
        if not isinstance(url, str) or not self._kept(url):
            return None
        if not isinstance(entry, list) or len(entry) != 2:
            return None
        etag, body = entry
        if not (isinstance(etag, str) and etag and isinstance(body, str) and body):
            return None
        try:
            json.loads(body)
        except ValueError:
            return None
        return (etag, body.encode())

    def download(self, path, limit=DOWNLOAD_LIMIT, end=False):
        """The bytes behind an API path that redirects to storage, such as a job's log or an
        artifact's zip, at most `limit + 1` of them: the first, or with `end` the last. GitHub
        gets the token; the storage it redirects to never does."""
        headers = {"User-Agent": "nexkit", "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        kind = request_kind("GET", f"{self.api_url}{path}")
        try:
            with build_opener(_NoRedirect).open(
                Request(f"{self.api_url}{path}", headers=headers), timeout=120
            ) as resp:
                self.usage.record(resp.headers, kind=kind)
                return _read(resp, limit, end)
        except HTTPError as exc:
            self.usage.record(exc.headers, kind=kind)
            if exc.code not in (301, 302, 303, 307, 308) or not exc.headers.get("Location"):
                raise GitHubError(
                    exc.code,
                    exc.read().decode(errors="replace")[:500],
                    reset=_reset(exc.headers, _now()),
                ) from None
            location = exc.headers["Location"]
        except URLError as exc:
            raise GitHubError(0, str(exc.reason)) from None
        try:
            with urlopen(Request(location, headers={"User-Agent": "nexkit"}), timeout=120) as resp:
                return _read(resp, limit, end)
        except HTTPError as exc:
            raise GitHubError(exc.code, "the download failed") from None
        except URLError as exc:
            raise GitHubError(0, str(exc.reason)) from None

    def job_log(self, job_id, limit=DOWNLOAD_LIMIT):
        """A job's log, only its end when it is longer than `limit` (see `log_end`)."""
        path = f"{self._repo}/actions/jobs/{job_id}/logs"
        return log_end(self.download(path, limit, end=True), limit)

    def artifact_zip(self, artifact_id, limit=DOWNLOAD_LIMIT):
        return self.download(f"{self._repo}/actions/artifacts/{artifact_id}/zip", limit)

    def run_artifacts(self, run_id, limit=1000):
        path = f"{self._repo}/actions/runs/{run_id}/artifacts"
        items, page = [], 1
        while len(items) < limit:
            batch = self.request("GET", path, params={"per_page": 100, "page": page})
            batch = batch.get("artifacts") or []
            items.extend(batch)
            if len(batch) < 100:
                break
            page += 1
        return items[:limit]

    def artifacts(self, name, limit=10):
        """The repository's artifacts called `name`, newest first: one page, at most 100."""
        params = {"name": name, "per_page": min(limit, 100)}
        found = self.request("GET", f"{self._repo}/actions/artifacts", params=params)
        return (found or {}).get("artifacts") or []

    def paginate(self, path, params=None, limit=1000):
        items, page = [], 1
        while len(items) < limit:
            batch = self.request(
                "GET", path, params={**(params or {}), "per_page": 100, "page": page}
            )
            items.extend(batch)
            if len(batch) < 100:
                break
            page += 1
        return items[:limit]

    @property
    def _repo(self):
        return f"/repos/{self.repository}"

    # -- repository and people -----------------------------------------------------

    def default_branch(self):
        return self.request("GET", self._repo)["default_branch"]

    def settings(self):
        """The repository, as REST gives it: its default branch and merge settings."""
        return self.request("GET", self._repo) or {}

    def file_text(self, path, ref):
        """The text of a file at `ref`, or None when there is no such file. GitHub gives a
        file's content only up to 1 MB: a larger one counts as none."""
        try:
            found = self.request("GET", f"{self._repo}/contents/{quote(path)}", params={"ref": ref})
        except GitHubError as exc:
            if exc.status != 404:
                raise
            return None
        if not isinstance(found, dict) or found.get("encoding") != "base64":
            return None
        return base64.b64decode(found.get("content") or "").decode("utf-8", errors="replace")

    def deletes_merged_branches(self):
        """Whether the repository deletes a pull request's head branch once it merges."""
        return bool(self.request("GET", self._repo).get("delete_branch_on_merge"))

    def role(self, user):
        """Repository role of a user: admin, maintain, write, triage, read or none."""
        if user not in self._roles:
            try:
                data = self.request("GET", f"{self._repo}/collaborators/{quote(user)}/permission")
                self._roles[user] = data.get("role_name") or data.get("permission") or "none"
            except GitHubError as exc:
                if exc.status != 404:
                    raise
                self._roles[user] = "none"
        return self._roles[user]

    def user(self, login):
        return self.request("GET", f"/users/{quote(login)}")

    def can_write(self, user):
        return self.role(user) in WRITE_ROLES

    def rate_limit(self):
        """(calls left, reset as an aware UTC time) of the `core` rate limit of this token,
        read with `GET /rate_limit`, which costs no call; None when the answer holds no whole
        numbers for them. A `GitHubError` is raised as it is."""
        data = self.request("GET", "/rate_limit", waits=())
        if not isinstance(data, dict):
            return None
        resources = data.get("resources")
        core = resources.get("core") if isinstance(resources, dict) else None
        core = core if isinstance(core, dict) else data.get("rate")
        if not isinstance(core, dict):
            return None
        left, reset = core.get("remaining"), core.get("reset")
        for number in (left, reset):
            if isinstance(number, bool) or not isinstance(number, int) or number < 0:
                return None
        try:
            return left, datetime.fromtimestamp(reset, UTC)
        except (OverflowError, OSError, ValueError):
            return None

    # -- issues and comments -------------------------------------------------------

    def issue(self, number):
        return self.request("GET", f"{self._repo}/issues/{number}")

    def comments(self, number):
        return self.comment_editors(self.paginate(f"{self._repo}/issues/{number}/comments"))

    def issue_comment(self, comment_id):
        """One comment on an issue or pull request of this repository, by its id."""
        found = self.request("GET", f"{self._repo}/issues/comments/{comment_id}")
        return self.comment_editors([found])[0]

    def comment_editors(self, comments):
        """`comments`, with `editors` added to each that a bot wrote and that was edited
        since: the logins of everyone whose revision changed more than the state of its
        checkboxes and its line endings, as `state.record_editors` decides, as REST writes
        them, and "" for someone GitHub cannot name. Other comments get none, since only a
        comment of NexKit's App can pass for its record (see `state.changed_by`). The
        texts of the revisions are read only for a comment that someone other than the App
        edited."""
        edited = [
            c
            for c in comments
            if (c.get("user") or {}).get("type") == "Bot"
            and c.get("node_id")
            and c.get("updated_at") != c.get("created_at")
        ]
        missed = []
        for comment in edited:
            stamp, key = comment.get("updated_at"), comment["node_id"]
            with self._lock:
                known = self._memo["comments"].get(key)
                if isinstance(stamp, str) and known and known[0] == stamp:
                    self._memo_used["comments"].add(key)
                else:
                    known = None
            if known is None:
                missed.append(comment)
                continue
            comment["editors"] = list(known[1])
            if known[2] is not None:
                comment["revisions"] = list(known[2])
        for at in range(0, len(missed), COMMENT_BATCH):
            part = missed[at : at + COMMENT_BATCH]
            found = self.graphql(COMMENT_EDITS_QUERY, {"ids": [c["node_id"] for c in part]})
            nodes = found.get("nodes") or []
            for place, comment in enumerate(part):
                node = nodes[place] if place < len(nodes) else None
                comment["editors"] = self._edit_logins(comment, node)
                if state.changed_by(comment):
                    revised = self._revision_editors(comment)
                    if revised is not None:
                        comment["editors"] = revised
                stamp = comment.get("updated_at")
                if isinstance(stamp, str):
                    revisions = comment.get("revisions")
                    with self._lock:
                        self._memo["comments"][comment["node_id"]] = (
                            stamp,
                            list(comment["editors"]),
                            None if revisions is None else list(revisions),
                        )
                        self._memo_used["comments"].add(comment["node_id"])
        return comments

    def _revision_editors(self, comment):
        """`state.record_editors` of `comment`'s whole edit history with its texts, or None
        when GitHub's answer is incomplete, so that everyone who edited it counts. The history
        stays on the comment as `revisions`, which `comment_revisions` gives back without another
        call."""
        revisions = self.comment_revisions(comment)
        if revisions is None:
            return None
        comment["revisions"] = revisions
        return state.record_editors([(login, text) for login, text, _ in revisions])

    def comment_revisions(self, comment):
        """`comment`'s whole edit history as a list of (login, text, edited_at), oldest first,
        or None when GitHub's answer is incomplete. A bot's login has the `[bot]` suffix that
        REST gives it. `text` is None when GitHub gives none. A comment that was never edited
        has one revision, its own text, and costs no call, as does a comment whose history
        `comment_editors` read already."""
        if comment.get("revisions"):
            return list(comment["revisions"])
        if comment.get("updated_at") == comment.get("created_at") or not comment.get("node_id"):
            login = (comment.get("user") or {}).get("login") or ""
            return [(login, comment.get("body") or "", comment.get("created_at"))]
        gathered = []
        after = None
        while True:
            found = self.graphql(
                COMMENT_REVISIONS_QUERY, {"ids": [comment["node_id"]], "after": after}
            )
            edits = ((found.get("nodes") or [None])[0] or {}).get("userContentEdits") or {}
            nodes = edits.get("nodes") or []
            if not nodes or any(not node for node in nodes):
                return None
            gathered.extend(nodes)
            info = edits.get("pageInfo") or {}
            if not info.get("hasNextPage"):
                break
            after = info.get("endCursor")
            if not after:
                return None
        # GitHub lists the newest first; a stable sort keeps that order for equal times.
        gathered.reverse()
        gathered.sort(key=lambda node: node.get("editedAt") or "")
        revisions = []
        for node in gathered:
            editor = node.get("editor") or {}
            login = editor.get("login") or ""
            if editor.get("__typename") == "Bot" and login:
                login = f"{login}[bot]"
            revisions.append((login, node.get("diff"), node.get("editedAt")))
        return revisions

    def _edit_logins(self, comment, node):
        # A comment GitHub gives no edits for is one it cannot vouch for.
        if not (node or {}).get("userContentEdits"):
            return [""]
        logins = set()
        while True:
            edits = (node or {}).get("userContentEdits") or {}
            for edit in edits.get("nodes") or []:
                editor = (edit or {}).get("editor") or {}
                login = editor.get("login") or ""
                # GraphQL names a bot without the suffix that REST gives it.
                logins.add(f"{login}[bot]" if editor.get("__typename") == "Bot" else login)
            info = edits.get("pageInfo") or {}
            if not info.get("hasNextPage"):
                return sorted(logins)
            if not info.get("endCursor"):
                return sorted(logins | {""})
            found = self.graphql(
                COMMENT_EDITS_QUERY, {"ids": [comment["node_id"]], "after": info["endCursor"]}
            )
            node = (found.get("nodes") or [None])[0]
            if not (node or {}).get("userContentEdits"):
                return sorted(logins | {""})

    def parent_issue(self, number):
        """The parent of a sub-issue, or None for an issue without a parent."""
        try:
            return self.request("GET", f"{self._repo}/issues/{number}/parent")
        except GitHubError as exc:
            if exc.status != 404:
                raise
            return None

    def sub_issues(self, number):
        return self.paginate(f"{self._repo}/issues/{number}/sub_issues")

    def issue_events(self, number):
        """The events of an issue or pull request (labels, renames, closes), oldest first."""
        return self.paginate(f"{self._repo}/issues/{number}/events")

    def issue_edits(self, number, stamp=None):
        """(login, time) of each change to an issue's text or title, its author's too, as
        REST writes logins. "" stands for someone GitHub cannot name: a deleted account, or,
        with the time None, edits beyond the most it lists. `stamp` is the issue's `updated_at`
        from a REST answer: while it is unchanged, the GraphQL answer is reused. The renames
        are read each time, which costs no call while nothing changed."""
        key = str(number)
        changes = None
        if isinstance(stamp, str):
            with self._lock:
                known = self._memo["issues"].get(key)
                if known and known[0] == stamp:
                    self._memo_used["issues"].add(key)
                    changes = list(known[1])
        if changes is None:
            owner, name = self.repository.split("/")
            found = self.graphql(EDITORS_QUERY, {"owner": owner, "name": name, "number": number})
            edits = ((found.get("repository") or {}).get("issue") or {}).get("userContentEdits")
            edits = edits or {}
            changes = []
            for node in edits.get("nodes") or []:
                editor = (node or {}).get("editor") or {}
                login = editor.get("login") or ""
                # GraphQL names a bot without the suffix that REST gives it.
                login = f"{login}[bot]" if editor.get("__typename") == "Bot" else login
                changes.append((login, (node or {}).get("editedAt")))
            if (edits.get("pageInfo") or {}).get("hasNextPage"):
                changes.append(("", None))
            if isinstance(stamp, str):
                with self._lock:
                    self._memo["issues"][key] = (stamp, list(changes))
                    self._memo_used["issues"].add(key)
        for event in self.issue_events(number):
            if event.get("event") == "renamed":
                login = (event.get("actor") or {}).get("login") or ""
                changes.append((login, event.get("created_at")))
        return changes

    def issue_closer(self, number):
        """The sha of the commit that last closed an issue: the commit itself, or the merge
        commit of the pull request that closed it. None when something else closed it, such
        as a person, or when GitHub names no commit."""
        owner, name = self.repository.split("/")
        found = self.graphql(CLOSER_QUERY, {"owner": owner, "name": name, "number": number})
        issue = (found.get("repository") or {}).get("issue") or {}
        for node in (issue.get("timelineItems") or {}).get("nodes") or []:
            closer = (node or {}).get("closer") or {}
            if closer.get("__typename") == "Commit":
                return closer.get("oid") or None
            if closer.get("__typename") == "PullRequest":
                return (closer.get("mergeCommit") or {}).get("oid") or None
        return None

    def issue_editors(self, number, stamp=None):
        """The logins of everyone who changed an issue's text or title (see `issue_edits`)."""
        return sorted({login for login, _ in self.issue_edits(number, stamp)})

    def issue_revisions(self, number):
        """The edit history of an issue's text as a list of (login, text, edited_at), oldest
        first, as `comment_revisions` gives a comment's: a bot's login has the `[bot]` suffix,
        and `text` is None when GitHub gives none. An issue that was never edited has none, and
        a page that GitHub does not give ends the list with ("", None, None)."""
        owner, name = self.repository.split("/")
        gathered, after, missing = [], None, False
        while True:
            found = self.graphql(
                ISSUE_REVISIONS_QUERY,
                {"owner": owner, "name": name, "number": number, "after": after},
            )
            issue = (found.get("repository") or {}).get("issue") or {}
            edits = issue.get("userContentEdits") or {}
            nodes = edits.get("nodes") or []
            if any(not node for node in nodes):
                missing = True
            gathered.extend(node for node in nodes if node)
            info = edits.get("pageInfo") or {}
            if not info.get("hasNextPage"):
                break
            after = info.get("endCursor")
            if not after:
                missing = True
                break
        # GitHub lists the newest first; a stable sort keeps that order for equal times.
        gathered.reverse()
        gathered.sort(key=lambda node: node.get("editedAt") or "")
        revisions = []
        for node in gathered:
            editor = node.get("editor") or {}
            login = editor.get("login") or ""
            if editor.get("__typename") == "Bot" and login:
                login = f"{login}[bot]"
            revisions.append((login, node.get("diff"), node.get("editedAt")))
        if missing:
            revisions.append(("", None, None))
        return revisions

    def blocked_by(self, number):
        """The issues that block this one (GitHub issue dependencies), or [] where the API
        does not exist, such as on older GitHub Enterprise Server versions."""
        try:
            return self.paginate(f"{self._repo}/issues/{number}/dependencies/blocked_by")
        except GitHubError as exc:
            if exc.status != 404:
                raise
            return []

    def blocking(self, number):
        """The issues that this one blocks, or [] where the API does not exist."""
        try:
            return self.paginate(f"{self._repo}/issues/{number}/dependencies/blocking")
        except GitHubError as exc:
            if exc.status != 404:
                raise
            return []

    def add_blocked_by(self, number, blocker_id):
        """Record that issue `number` is blocked by the issue with database id `blocker_id`."""
        path = f"{self._repo}/issues/{number}/dependencies/blocked_by"
        return self.request("POST", path, {"issue_id": blocker_id})

    def dependabot_alerts(self, severities):
        """The open Dependabot alerts of these severities, oldest first: at most
        `DEPENDABOT_ALERTS`. The token needs the *Dependabot alerts* permission."""
        params = {
            "state": "open",
            "severity": ",".join(severities),
            "sort": "created",
            "direction": "asc",
            "per_page": DEPENDABOT_ALERTS,
        }
        return self.request("GET", f"{self._repo}/dependabot/alerts", params=params) or []

    def milestones(self):
        """Open milestones."""
        return self.paginate(f"{self._repo}/milestones", {"state": "open"})

    def scoped_issues(self, milestone=None):
        """Open issues and pull requests, oldest first: those in a milestone (its number), or
        all of them."""
        params = {"state": "open", "sort": "created", "direction": "asc"}
        if milestone is not None:
            params["milestone"] = str(milestone)
        return self.paginate(f"{self._repo}/issues", params)

    def labeled_issues(self, label):
        """Open issues with the label `label`, oldest first, without pull requests."""
        params = {"state": "open", "labels": label, "sort": "created", "direction": "asc"}
        found = self.paginate(f"{self._repo}/issues", params)
        return [item for item in found if "pull_request" not in item]

    def add_labels(self, number, labels):
        """Add labels to an issue, keeping those it has. GitHub creates a missing one."""
        path = f"{self._repo}/issues/{number}/labels"
        return self.request("POST", path, {"labels": list(labels)})

    def labeled_without_milestone(self, label):
        """Open issues with the label `label` and no milestone, without pull requests."""
        params = {"state": "open", "labels": label, "milestone": "none"}
        found = self.paginate(f"{self._repo}/issues", params)
        return [item for item in found if "pull_request" not in item]

    def latest_closed_issue(self, milestone):
        """The issue in a milestone (its number) that closed last, or None. Issues sort by
        their last update, which closing is, so the one that closed last is on the first
        page unless more than a page of closed issues changed since."""
        params = {
            "state": "closed",
            "milestone": str(milestone),
            "sort": "updated",
            "direction": "desc",
            "per_page": "50",
        }
        found = self.request("GET", f"{self._repo}/issues", params=params) or []
        issues = [i for i in found if "pull_request" not in i and i.get("closed_at")]
        return max(issues, key=lambda i: (i["closed_at"], i["number"]), default=None)

    def create_issue(self, title, body, milestone=None, labels=()):
        data = {"title": title, "body": body}
        if milestone is not None:
            data["milestone"] = milestone
        if labels:
            data["labels"] = list(labels)
        return self.request("POST", f"{self._repo}/issues", data)

    def update_issue(self, number, milestone=None, labels=()):
        """Set the milestone and replace the labels of an issue or pull request."""
        data = {}
        if milestone is not None:
            data["milestone"] = milestone
        if labels:
            data["labels"] = list(labels)
        return self.request("PATCH", f"{self._repo}/issues/{number}", data)

    def rewrite_issue(self, number, title, body):
        """Set the title and the text of an issue."""
        return self.request(
            "PATCH", f"{self._repo}/issues/{number}", {"title": title, "body": body}
        )

    def add_sub_issue(self, number, child_id):
        """Add an issue, by its database id (not its number), as the last sub-issue."""
        return self.request(
            "POST", f"{self._repo}/issues/{number}/sub_issues", {"sub_issue_id": child_id}
        )

    def close_issue(self, number, reason="completed"):
        return self.request(
            "PATCH", f"{self._repo}/issues/{number}", {"state": "closed", "state_reason": reason}
        )

    def recent_comments(self, since, limit=2000):
        """Comments on any issue or pull request, edited or posted since `since` (ISO 8601),
        newest first."""
        params = {"since": since, "sort": "updated", "direction": "desc"}
        return self.comment_editors(self.paginate(f"{self._repo}/issues/comments", params, limit))

    def comment(self, number, body):
        """Post a comment. GitHub may post it and still answer with a server error or a
        dropped connection, so before each further try the comments since the first are read,
        and one with the same text is the one."""
        path = f"{self._repo}/issues/{number}/comments"
        since = (datetime.now(UTC) - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for wait in (*self.waits, None):
            try:
                return self.request("POST", path, {"body": body}, waits=())
            except GitHubError as exc:
                # A reset that `request` waited for or found too far is not waited for again.
                # A rate-limited POST was not carried out, so no comment is posted twice.
                if not exc.transient or exc.reset is not None or wait is None:
                    raise
            time.sleep(wait)
            try:
                found = self.request("GET", path, params={"since": since, "per_page": 100})
            except GitHubError:
                found = []
            posted = [c for c in found or [] if c.get("body") == body]
            if posted:
                return posted[-1]
        raise AssertionError("unreachable")

    def update_comment(self, comment_id, body):
        return self.request("PATCH", f"{self._repo}/issues/comments/{comment_id}", {"body": body})

    def react(self, comment_id, content="eyes"):
        try:
            self.request(
                "POST", f"{self._repo}/issues/comments/{comment_id}/reactions", {"content": content}
            )
        except GitHubError as exc:
            # A missing reaction is cosmetic, but say why so permission problems show up.
            print(f"warning: could not add the {content} reaction: {exc}", file=sys.stderr)

    # -- pull requests -------------------------------------------------------------

    def pull(self, number):
        return self.request("GET", f"{self._repo}/pulls/{number}")

    def open_pulls(self, branch):
        owner = self.repository.split("/")[0]
        return self.request(
            "GET", f"{self._repo}/pulls", params={"state": "open", "head": f"{owner}:{branch}"}
        )

    def open_issues(self):
        """Open issues and pull requests; pull requests have a `pull_request` key."""
        return self.paginate(f"{self._repo}/issues", {"state": "open"})

    def list_pulls(self, state="open", limit=1000):
        params = {"state": state, "sort": "updated", "direction": "desc"}
        return self.paginate(f"{self._repo}/pulls", params, limit)

    def workflow_run(self, run_id):
        return self.request("GET", f"{self._repo}/actions/runs/{run_id}")

    def workflow_runs(self, workflow, branch, limit=5, event=None):
        """The latest runs of a workflow on a branch, newest first: one page, at most 100.
        With `event`, only the runs that event started."""
        params = {"branch": branch, "per_page": min(limit, 100)}
        if event:
            params["event"] = event
        path = f"{self._repo}/actions/workflows/{quote(workflow)}/runs"
        return self.request("GET", path, params=params).get("workflow_runs") or []

    def workflow(self, workflow):
        """A workflow as GitHub gives it: its `state` and `created_at`."""
        return self.request("GET", f"{self._repo}/actions/workflows/{quote(workflow)}")

    def run_attempt(self, run_id, attempt):
        """One attempt of a run, with that attempt's status and conclusion."""
        return self.request("GET", f"{self._repo}/actions/runs/{run_id}/attempts/{attempt}")

    def attempt_jobs(self, run_id, attempt):
        """The jobs of one attempt of a run: the first 100."""
        path = f"{self._repo}/actions/runs/{run_id}/attempts/{attempt}/jobs"
        return self.request("GET", path, params={"per_page": 100}).get("jobs") or []

    def every_attempt_job(self, run_id, attempt, limit=1000):
        """The jobs of one attempt of a run, page after page, up to `limit`."""
        path = f"{self._repo}/actions/runs/{run_id}/attempts/{attempt}/jobs"
        items, page = [], 1
        while len(items) < limit:
            found = self.request("GET", path, params={"per_page": 100, "page": page})
            batch = (found or {}).get("jobs") or []
            items.extend(batch)
            if len(batch) < 100:
                break
            page += 1
        return items[:limit]

    def check_runs(self, sha):
        """The latest check run of each name on a commit, such as the jobs of the workflow
        runs that tested it: the first 100."""
        path = f"{self._repo}/commits/{sha}/check-runs"
        params = {"filter": "latest", "per_page": 100}
        return self.request("GET", path, params=params).get("check_runs") or []

    def commit_statuses(self, sha):
        """The latest commit status of each context on a commit: the first 100."""
        path = f"{self._repo}/commits/{sha}/status"
        return self.request("GET", path, params={"per_page": 100}).get("statuses") or []

    def check_run_annotations(self, check_run_id):
        """The annotations of a check run, such as a job of a workflow run: the first 100."""
        return self.paginate(f"{self._repo}/check-runs/{check_run_id}/annotations", limit=100)

    def cancel_run(self, run_id):
        """Stop a workflow run at once, with the jobs that would run after a cancellation,
        such as those with `always()`."""
        return self.request("POST", f"{self._repo}/actions/runs/{run_id}/force-cancel")

    def rerun_failed_jobs(self, run_id):
        return self.request("POST", f"{self._repo}/actions/runs/{run_id}/rerun-failed-jobs")

    def issues_by(self, creator, limit=100, state="all", since=None):
        """Issues that `creator` opened, newest first, without pull requests: in `state`,
        and with `since`, an ISO 8601 time, only those updated since then. GitHub lists
        pull requests among issues, so `limit` counts them too."""
        params = {"creator": creator, "state": state, "sort": "created", "direction": "desc"}
        if since:
            params["since"] = since
        found = self.paginate(f"{self._repo}/issues", params, limit)
        return [item for item in found if "pull_request" not in item]

    def closed_issues(self, since, limit=100):
        """Closed issues updated since `since`, an ISO 8601 time, the most recently updated
        first, without pull requests. GitHub lists pull requests among issues, so `limit`
        counts them too."""
        params = {"state": "closed", "since": since, "sort": "updated", "direction": "desc"}
        found = self.paginate(f"{self._repo}/issues", params, limit)
        return [item for item in found if "pull_request" not in item]

    def pulls_into(self, base):
        """Open pull requests whose base branch is `base`."""
        return self.paginate(f"{self._repo}/pulls", {"state": "open", "base": base})

    def branch_sha(self, branch):
        return self.request("GET", f"{self._repo}/git/ref/heads/{quote(branch)}")["object"]["sha"]

    def branch_rules(self, branch):
        """The rules of the rulesets that apply to `branch`, each {type, parameters}."""
        return self.paginate(f"{self._repo}/rules/branches/{quote(branch)}")

    def wants_up_to_date(self, branch):
        """Whether pull requests into `branch` must contain its tip before they merge: a
        ruleset's required status checks with `strict_required_status_checks_policy`, or
        classic branch protection's `required_status_checks.strict`. Classic protection
        that the token may not read counts as not wanting it."""
        for rule in self.branch_rules(branch):
            parameters = rule.get("parameters") or {}
            if rule.get("type") == "required_status_checks" and parameters.get(
                "strict_required_status_checks_policy"
            ):
                return True
        path = f"{self._repo}/branches/{quote(branch)}/protection/required_status_checks"
        try:
            found = self.request("GET", path)
        except GitHubError as exc:
            if exc.status in (403, 404):
                return False
            raise
        return bool((found or {}).get("strict"))

    def required_checks(self, branch):
        """(names, complete): the names of the checks that pull requests into `branch` must
        pass, from its rulesets' required status checks and classic branch protection, and
        whether those are all of them. NexKit's token may not read classic protection
        (403), which takes the Administration permission: then only the rulesets' names are
        known."""
        names = set()
        for rule in self.branch_rules(branch):
            if rule.get("type") == "required_status_checks":
                found = (rule.get("parameters") or {}).get("required_status_checks") or []
                names |= {item.get("context") for item in found if isinstance(item, dict)}
        path = f"{self._repo}/branches/{quote(branch)}/protection/required_status_checks"
        complete = True
        try:
            found = self.request("GET", path) or {}
        except GitHubError as exc:
            if exc.status not in (403, 404):
                raise
            found, complete = {}, exc.status == 404
        names |= set(found.get("contexts") or [])
        names |= {
            item.get("context") for item in found.get("checks") or [] if isinstance(item, dict)
        }
        return {name for name in names if isinstance(name, str) and name}, complete

    def _graphql_url(self):
        base = self.api_url
        return base[: -len("/v3")] + "/graphql" if base.endswith("/api/v3") else base + "/graphql"

    def graphql(self, query, variables):
        """The `data` of a GraphQL query. GitHub Enterprise Server serves GraphQL beside its
        REST API, at `/api/graphql` rather than `/api/v3`."""
        body = {"query": query, "variables": variables}
        found = self.request("POST", self._graphql_url(), body) or {}
        if found.get("errors"):
            message = "; ".join(
                str(e.get("message")) for e in found["errors"] if isinstance(e, dict)
            )
            raise GitHubError(200, message or "the GraphQL query failed")
        return found.get("data") or {}

    def required_contexts(self, number):
        """The checks and commit statuses of a pull request's head that GitHub requires for
        its merge, as {name, sha, state}, with `state` "failed", "pending" or "passed". Only
        those that reported on the head: GitHub lists a required check only once it has."""
        owner, name = self.repository.split("/", 1)
        data = self.graphql(REQUIRED_QUERY, {"owner": owner, "name": name, "number": number})
        pull = ((data.get("repository") or {}).get("pullRequest")) or {}
        found = []
        for node in ((pull.get("commits") or {}).get("nodes")) or []:
            commit = (node or {}).get("commit") or {}
            contexts = ((commit.get("statusCheckRollup") or {}).get("contexts") or {}).get("nodes")
            for item in contexts or []:
                if isinstance(item, dict) and item.get("isRequired"):
                    label, state = _required_state(item)
                    if isinstance(label, str) and label:
                        found.append(
                            {"name": label, "sha": commit.get("oid") or "", "state": state}
                        )
        return found

    def review_state(self, number):
        """{draft, decision, unresolved} of a pull request: whether it is a draft, GitHub's
        review decision ("APPROVED", "CHANGES_REQUESTED", "REVIEW_REQUIRED", or None when
        no review is required), and how many of its review conversations are unresolved."""
        owner, name = self.repository.split("/", 1)
        data = self.graphql(REVIEW_QUERY, {"owner": owner, "name": name, "number": number})
        pull = (data.get("repository") or {}).get("pullRequest") or {}
        threads = (pull.get("reviewThreads") or {}).get("nodes") or []
        return {
            "draft": bool(pull.get("isDraft")),
            "decision": pull.get("reviewDecision"),
            "unresolved": sum(
                1 for t in threads if isinstance(t, dict) and not t.get("isResolved")
            ),
        }

    def delete_branch(self, branch):
        """Delete a branch. One that is gone already, which GitHub may have deleted by
        itself after a merge, is no failure: GitHub answers 422 for it, and also, with other
        words, for one that a rule keeps."""
        try:
            return self.request("DELETE", f"{self._repo}/git/refs/heads/{quote(branch)}")
        except GitHubError as exc:
            if exc.status != 404 and not (exc.status == 422 and "does not exist" in str(exc)):
                raise

    def branches_like(self, prefix):
        """(name, head) of each branch whose name starts with `prefix`."""
        found = self.paginate(f"{self._repo}/git/matching-refs/heads/{quote(prefix)}")
        return [(ref["ref"].removeprefix("refs/heads/"), ref["object"]["sha"]) for ref in found]

    def head_pulls(self, branch):
        """The pull requests from `branch` of this repository's owner, in any state."""
        owner = self.repository.split("/")[0]
        return self.paginate(f"{self._repo}/pulls", {"state": "all", "head": f"{owner}:{branch}"})

    def close_pull(self, number):
        return self.request("PATCH", f"{self._repo}/pulls/{number}", {"state": "closed"})

    def compare(self, base, head):
        """GitHub's comparison of `head` with `base` from their merge base, as a pull
        request's *Files changed* shows it: its `files`, `commits` (the first 250) and
        `merge_base_commit`."""
        return self.request("GET", f"{self._repo}/compare/{quote(base)}...{quote(head)}")

    def pull_files(self, number):
        """The files a pull request changes, each with its `additions` and `deletions`: the
        first 300."""
        return self.paginate(f"{self._repo}/pulls/{number}/files", limit=300)

    def pull_commits(self, number):
        """The commits of a pull request, oldest first: the first 250."""
        return self.paginate(f"{self._repo}/pulls/{number}/commits", limit=250)

    def commit(self, sha):
        """A commit with the files it changed: the first 300."""
        return self.request("GET", f"{self._repo}/commits/{sha}")

    def path_commits(self, sha, path):
        """The latest 100 commits reachable from `sha` that changed `path`, newest first."""
        params = {"sha": sha, "path": path, "per_page": 100}
        return self.request("GET", f"{self._repo}/commits", params=params)

    def create_pull(self, title, head, base, body):
        return self.request(
            "POST",
            f"{self._repo}/pulls",
            {"title": title, "head": head, "base": base, "body": body},
        )

    def reviews(self, number):
        return self.paginate(f"{self._repo}/pulls/{number}/reviews")

    def review_comments(self, number):
        return self.paginate(f"{self._repo}/pulls/{number}/comments")

    def create_review(self, number, commit_id, body):
        return self.request(
            "POST",
            f"{self._repo}/pulls/{number}/reviews",
            {"commit_id": commit_id, "body": body, "event": "COMMENT"},
        )

    def update_branch(self, number, sha):
        """Merge the base branch into a pull request's branch on GitHub, when its head is
        still `sha`."""
        return self.request(
            "PUT", f"{self._repo}/pulls/{number}/update-branch", {"expected_head_sha": sha}
        )

    def merge(self, number, sha, method="squash"):
        return self.request(
            "PUT", f"{self._repo}/pulls/{number}/merge", {"sha": sha, "merge_method": method}
        )

    # -- checks and workflows ------------------------------------------------------

    def set_status(self, sha, context, state, description, target_url=None):
        # Callers fit a description with `report.status_text`, which says it was cut; this
        # cut, at GitHub's limit, is only a last resort.
        body = {"state": state, "context": context, "description": description[:140]}
        if target_url:
            body["target_url"] = target_url
        return self.request("POST", f"{self._repo}/statuses/{sha}", body)

    def dispatch(self, workflow, ref, inputs, run_details=False):
        """Start a workflow. With run_details, returns the run's `html_url` among others."""
        body = {"ref": ref, "inputs": inputs}
        if run_details:
            body["return_run_details"] = True
        return self.request(
            "POST", f"{self._repo}/actions/workflows/{quote(workflow)}/dispatches", body
        )


def _actions_url():
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    return f"{server}/{os.environ.get('GITHUB_REPOSITORY', '')}/actions"


def run_url():
    run_id = os.environ.get("GITHUB_RUN_ID")
    return f"{_actions_url()}/runs/{run_id}" if run_id else None


def dispatched_runs_url(workflow, branch):
    """The page listing a workflow's runs that were dispatched on a branch, for a dispatch
    that returned no run (GitHub Enterprise Server versions without run details)."""
    query = urlencode({"query": f"branch:{branch} event:workflow_dispatch"})
    return f"{_actions_url()}/workflows/{quote(workflow)}?{query}"
