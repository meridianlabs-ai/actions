"""Deterministic PR gate for the contribution policy.

Ported from UKGovernmentBEIS/inspect_ai .github/scripts/pr_gate.py (commit
4e6eb58fc, plus its `maintainer-only` veto). The rules are inspect_ai's;
what differs is listed in design/contribution-gate.md. inspect_ai's licence
and copyright notice are in pr-gate/LICENSE-inspect_ai. This header is the
full statement of the rule for maintainers; README.md and action.yml point
here, and policy/CONTRIBUTING.md states it for contributors.

Runs from the pr-gate composite action, in a caller's workflow on
pull_request_target. Only PRs into the repository's default branch are gated:
GitHub ignores closing keywords (`Fixes #NNN`) on any other target, so an
accepted fix there would look unlinked. Passes a PR if ANY of:
  1. author's account id is in the shared qualified.yml (at the
     pinned commit) or the caller's .github/qualified.yml (on its
     default branch now, read through the API). Automation (Dependabot, the
     release bot) qualifies this way and no other: there is no
     pass for bots as such                                        (qualified)
  2. the author holds triage, write, maintain or admin on the repository
     right now, by a permission lookup (see is_team)             (qualified)
  3. PR carries the `qualified` label, which only a maintainer
     applies (endorsement of this PR)                             (qualified)
  4. trivial docs carve-out: every changed file matches DOCS_GLOBS (see
     is_docs_file) and the total diff is < 25 lines. Every file must
     have at least one added or deleted line. For a rename, both paths
     must count as docs.                                          (trivial)
  5. a linked closing issue is labeled `accepted` (or
     `good first issue`, which implies accepted)                  (issue-approved)
Only issues that live in the PR's base repository (GH_REPO), or in a
repository the caller names in ACCEPTED_ISSUE_REPOS, count for check 5 and
the vetoes (all four labels: `accepted`, `good first issue`, `deferred`,
`maintainer-only`), and only while open or if closed since the PR was
opened (paired fixes: the first merge closes the issue both PRs link). A
closed issue grants acceptance only if it was closed as completed; its
vetoes hold whatever the reason. An
issue closed before the PR existed grants nothing and vetoes nothing: a closing reference can point at an issue in any
repository, and labels there are applied by that repository's maintainers,
not ours, so foreign labels neither grant acceptance nor force deferral. A
caller names only repositories whose labels its own maintainers apply.
There is deliberately no pass for merged-PR history: contributors not on the
qualified roster route every non-trivial change through an accepted issue,
however many PRs they have landed. Who filed the issue doesn't matter —
only whether a maintainer accepted it.
Vetoes (checks 1-3 still pass — a human vouching for the PR outranks):
  - a linked closing issue labeled `deferred` closes the PR regardless of
    checks 4-5 — the project has declined to prioritize that work, and the
    issue (not a new PR) is where re-prioritization happens.
  - a linked closing issue labeled `maintainer-only` closes the PR regardless
    of checks 4-5 — the project wants the work but has reserved it for a
    maintainer. `deferred` is checked first when an issue carries both.
Otherwise: comment + close (DRY_RUN: apply the `gate-dry-run` label only;
the label is not taken off when the PR later passes).
Before every write, in either mode, the gate decides again from fresh linked
issues and labels and reads the PR again. It leaves the PR alone if the
verdict is no longer the same (an issue was accepted meanwhile), or the PR
was closed, made a draft, pushed to or retargeted, or had its description
edited, since the run began. If any of this cannot be read whole, the run
stops with nothing more written (the PR stays open and the job shows red).
The gate re-runs when a PR is pushed to or its description is edited, so a
PR that passed can be closed later. Labelling starts no run: `qualified` on
a PR, or `accepted` or `deferred` on its issue, takes effect at the PR's
next push, edit or reopen. The explanatory comment is posted on
every close except a reopen that fails again, which is closed again without
repeating it; only a comment posted by the gate's own identity (the Actions
token) with the marker counts as already posted, not anyone else's comment
carrying the marker.
PRs created before POLICY_START are never gated — the policy applies going
forward; the pre-existing queue is dispositioned by hand.

The gate never applies `qualified` itself (inspect_ai's copy labels every
qualified-tier pass). The label passes a PR by itself from then on, so a
label the gate applied would keep exempting an author whose access or
listing had ended. One label, one meaning: "a maintainer vouches for this
PR".

Security: called from pull_request_target — this file runs from the pinned
commit of the action, never from PR head, and the caller checks nothing
out. It reads only API data and never passes PR title/body
through a shell.

Environment: GH_TOKEN, GH_REPO ("owner/name"), PR_NUMBER, PR_AUTHOR (the
login in the event; the live one is used), PR_AUTHOR_ID (numeric — the
account the run is for, matched against qualified.yml and the live PR),
PR_CREATED_AT (ISO 8601), PR_EVENT_ACTION (the pull_request event's action),
DRY_RUN (only the exact value "false" closes; anything else is a dry run).
Per repository: POLICY_START (required, ISO 8601 UTC, e.g.
2027-01-05T00:00:00Z), DOCS_GLOBS (space-separated fnmatch patterns),
ACCEPTED_ISSUE_REPOS (space-separated "owner/name"), PROJECT_NAME.
"""

from __future__ import annotations

import datetime
import fnmatch
import json
import os
import pathlib
import re
import subprocess
import sys
from typing import Any, NamedTuple

# Repository permissions that make an author team. `pull` is not one: on a
# public repository everyone holds it.
TEAM_PERMISSIONS = ("triage", "push", "maintain", "admin")
TEAM_ROLES = ("triage", "write", "maintain", "admin")
TEAM_BASE_PERMISSIONS = ("write", "admin")
TRIVIAL_MAX_LINES = 25
# The gate reads only the first page of changed files. Each file of a trivial
# PR has a changed line, so a full page of at least TRIVIAL_MAX_LINES files
# can't be trivial and the rest of the list can't change the verdict.
FILES_PAGE_SIZE = 100
# Files that count as docs for the trivial carve-out: fnmatch patterns matched
# against the whole path, case-sensitively (`*` also matches `/`). A caller
# sets its own; agent instructions, policy files and docs tooling should stay
# out of them.
DEFAULT_DOCS_GLOBS = "README.md docs/*.qmd"
DOCS_GLOBS = os.environ.get("DOCS_GLOBS", "").split() or DEFAULT_DOCS_GLOBS.split()
# PRs created before this are never gated: the rule applies from the day a
# repository adopts it. Required; main() refuses to run without it.
POLICY_START = os.environ.get("POLICY_START", "")
POLICY_START_SHAPE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
# Other repositories whose `accepted` and `deferred` labels count, lowercased.
ACCEPTED_ISSUE_REPOS = {
    r.lower() for r in os.environ.get("ACCEPTED_ISSUE_REPOS", "").split()
}
REPO_SHAPE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
PROJECT_NAME = (
    os.environ.get("PROJECT_NAME")
    or os.environ.get("GH_REPO", "").rpartition("/")[2]
    or "this project"
)
# The qualified list every caller shares: qualified.yml at the root of the
# actions repository, at the commit the caller pinned.
SHARED_QUALIFIED_FILE = pathlib.Path(__file__).resolve().parent.parent / "qualified.yml"
LOCAL_QUALIFIED_PATH = ".github/qualified.yml"
# Exactly two spaces, a dash, one space and an ASCII number with no leading
# zero. Anything looser reads differently as YAML: a deeper line continues the
# entry above it, and a leading zero is octal.
QUALIFIED_ENTRY = re.compile(r"  - ([1-9][0-9]*)")
# Everything but a newline that could end or bend a line: the C0 and C1
# control characters (tab, a bare carriage return, NEL) and U+2028/U+2029.
QUALIFIED_ODD_CHARACTER = re.compile(
    "[\\x00-\\x09\\x0b-\\x1f\\x7f-\\x9f\\u2028\\u2029]"
)
COMMENT_MARKER = "<!-- meridian-pr-gate -->"
# The identity the gate posts as: the workflow's GITHUB_TOKEN. A comment only
# counts as the gate's own if this account posted it, so a marker pasted into
# someone else's comment cannot stand in for the gate's explanation.
COMMENT_AUTHOR = "github-actions[bot]"


class Verdict(NamedTuple):
    verdict: str  # "pass" | "close"
    # qualified | trivial | issue-approved | needs-issue | deferred | maintainer-only
    tier: str
    reason: str


# ---------------------------------------------------------------- pure logic


def parse_qualified(text: str) -> set[int]:
    """Parse a qualified.yml (strict line format; see that file's header).

    Returns the set of user account ids. Entries are immutable numeric
    account ids — logins are recyclable after rename or deletion, ids are
    not, and ids keep the roster out of casual browsing. Apart from blank
    lines and whole-line comments, the file is the line `users:` followed
    by `  - <digits>` lines and nothing else: two spaces, no leading zero,
    and no tab anywhere in the file. Lines end in a newline, with or without
    a carriage return before it. Any other line raises ValueError, so the run stops
    without further writes. A line skipped in silence would be a person closed in
    silence, and a line read more loosely than YAML reads it would be an
    account qualified that the file does not list.
    """
    # Checked on the whole text, before a comment or trailing space is set
    # aside: a tab is refused anywhere, as YAML refuses one after an entry,
    # and so is every control character and every separator YAML ends a line
    # on. Inside a comment such a separator would hide the entry after it.
    text = text.replace("\r\n", "\n")
    odd = QUALIFIED_ODD_CHARACTER.search(text)
    if odd is not None:
        raise ValueError(
            "qualified.yml may not hold a tab, a control character or a line "
            f"separator other than a newline: {odd.group()!r}"
        )
    # Only a newline ends a line: str.splitlines would also break on other
    # separators.
    stripped = (line.rstrip(" ") for line in text.split("\n"))
    lines = [line for line in stripped if line and not line.lstrip(" ").startswith("#")]
    if not lines or lines[0] != "users:":
        raise ValueError("qualified.yml must start with the line `users:`")
    users: set[int] = set()
    for line in lines[1:]:
        entry = QUALIFIED_ENTRY.fullmatch(line)
        if entry is None:
            raise ValueError(
                f"qualified.yml entry must be `  - <numeric account id>`: {line!r}"
            )
        users.add(int(entry.group(1)))
    return users


def is_team(permission: dict) -> bool:
    """True if a permission lookup says the author is team.

    `permission` is the answer of GET /repos/{repo}/collaborators/{user}/
    permission: what the account holds on the repository now, whether through
    the organization, a team or a direct invitation. The pull_request event's
    `author_association` is not used: it is fixed when the event is made, so
    a queued or re-run job would still see a removed collaborator as one.

    The answer says it three ways, and any one is enough: `role_name` (the
    role itself), `permission` (the base level, which reports triage as read
    and maintain as write) and `user.permissions` (one flag per level, which
    GitHub's documented example leaves out and which is what tells for a
    custom role). The author is not team only when the answer says so
    outright: the base level is read or none, and either the role is the
    standard read or none, or the triage flag is present and false. A custom
    role can inherit triage and still report a base of read, so without that
    flag it is unsettled. Anything unsettled is a SystemExit, so that an
    unexpected answer is never a reason to close. A lookup that fails raises
    in fetch_ctx.
    """
    held = (permission.get("user") or {}).get("permissions") or {}
    if (
        permission.get("role_name") in TEAM_ROLES
        or permission.get("permission") in TEAM_BASE_PERMISSIONS
        or any(held.get(name) is True for name in TEAM_PERMISSIONS)
    ):
        return True
    plain = ("read", "none")
    if permission.get("permission") in plain and (
        permission.get("role_name") in plain or held.get("triage") is False
    ):
        return False
    raise SystemExit(f"permission lookup settled nothing: {permission!r}")


def is_docs_file(filename: str) -> bool:
    """True if the whole path matches one of DOCS_GLOBS.

    An allowlist: a file no pattern names is not docs.
    """
    return any(fnmatch.fnmatchcase(filename, pattern) for pattern in DOCS_GLOBS)


def is_trivial(files: list[dict]) -> bool:
    """Trivial carve-out: docs-only files and < TRIVIAL_MAX_LINES changed.

    A rename must also come from a docs path. A change with no changed lines
    (binary file, pure rename, mode change) is not trivial: its size can't be
    measured in lines. fetch_ctx's one-page file listing relies on this.
    """
    if not files:
        return False
    for f in files:
        paths = [f["filename"], f.get("previous_filename") or f["filename"]]
        if not all(is_docs_file(p) for p in paths):
            return False
        if f.get("additions", 0) + f.get("deletions", 0) == 0:
            return False
    total = sum(f.get("additions", 0) + f.get("deletions", 0) for f in files)
    return total < TRIVIAL_MAX_LINES


def is_local_issue(issue: dict, repo: str) -> bool:
    """True if a linked issue's labels count for this PR.

    They count if the issue lives in the PR's base repository or in one of
    ACCEPTED_ISSUE_REPOS. `repo` is GH_REPO ("owner/name"); `issue["repo"]`
    is the issue's `nameWithOwner`. GitHub owner and repository names are
    case-insensitive. An issue with no recorded repository is not local:
    labels without known provenance grant nothing and veto nothing.
    """
    issue_repo = issue.get("repo")
    if not isinstance(issue_repo, str):
        return False
    return (
        issue_repo.lower() == repo.lower() or issue_repo.lower() in ACCEPTED_ISSUE_REPOS
    )


def decide(ctx: dict) -> Verdict:
    """The gate. ctx keys documented in tests/test_pr_gate.py::make_ctx."""
    if ctx["author_is_team"]:
        return Verdict("pass", "qualified", "author has triage or more here")
    if ctx["author_id"] in ctx["qualified_users"]:
        return Verdict("pass", "qualified", "account id listed in qualified.yml")
    if "qualified" in ctx["pr_labels"]:
        return Verdict("pass", "qualified", "maintainer applied `qualified`")
    issues = [i for i in ctx["linked_issues"] if is_local_issue(i, ctx["repo"])]
    labels = {label.lower() for i in issues for label in i["labels"]}
    if "deferred" in labels:
        return Verdict("close", "deferred", "linked issue is deferred")
    if "maintainer-only" in labels:
        return Verdict(
            "close", "maintainer-only", "linked issue is reserved for maintainers"
        )
    if is_trivial(ctx["files"]):
        return Verdict("pass", "trivial", "trivial docs fix (carve-out)")
    # Acceptance only from issues that still grant it (see fetch_ctx).
    granted = {
        label.lower() for i in issues if i.get("accepts", True) for label in i["labels"]
    }
    if "accepted" in granted or "good first issue" in granted:
        return Verdict("pass", "issue-approved", "linked issue is accepted")
    return Verdict(
        "close",
        "needs-issue",
        "author not on the qualified roster and no accepted linked issue",
    )


def is_grandfathered(created_at: str) -> bool:
    """PRs created before the policy landed are never gated.

    ISO-8601 UTC timestamps (GitHub's format) compare correctly as strings.
    """
    return created_at < POLICY_START


def close_comment() -> str:
    """The close message. Machine-readable block last (vLLM pattern)."""
    headline = f"**Thanks for your interest in {PROJECT_NAME} — closing this PR under our contribution policy.**"
    docs = ", ".join(f"`{glob}`" for glob in DOCS_GLOBS)
    where, fixes = "in this repository", "`Fixes #NNN`"
    if ACCEPTED_ISSUE_REPOS:
        others = " or ".join(f"`{name}`" for name in sorted(ACCEPTED_ISSUE_REPOS))
        where = f"in this repository, or in {others},"
        fixes = "`Fixes #NNN`, or `Fixes owner/repo#NNN` for an issue elsewhere"
    return f"""{COMMENT_MARKER}
{headline}

This repository asks contributors who aren't on our qualified roster to start
from an open issue {where} that a maintainer has labeled
`accepted`, instead of an unsolicited PR — whether or not you've contributed here before, and whoever filed the
issue. Reviewing a PR is time-consuming; agreeing on a direction in an issue
first is much easier. This policy spends review time on work the project has
agreed it wants, and spares you writing code we can't merge.
(Details: [CONTRIBUTING.md](../blob/HEAD/CONTRIBUTING.md).)

If you suspect a security vulnerability, keep the details out of public
issues and comments and report it privately as
[SECURITY.md](../security/policy) explains.

**The way forward:** first read
[What we accept](../blob/HEAD/CONTRIBUTING.md#what-we-accept). If the problem
meets it and no existing issue covers it, [open an issue](../issues/new)
describing it with evidence (a reproduction or failing test helps a lot); if
an issue exists, add your evidence there. Maintainers triage frequently; if
the issue is labeled `accepted`, reference it from your PR ({fixes}).
`good first issue` counts as `accepted`. Once a linked issue is accepted and
none is deferred or maintainer-only, comment on the PR asking a maintainer to
reopen it. The gate will check it again.

Trivial documentation fixes (typos, broken links — under {TRIVIAL_MAX_LINES}
changed lines, touching only {docs}) are welcome directly, unless they link
a deferred or maintainer-only issue. Every file must have at least one added
or deleted line. For a rename, both paths must count as docs.

```agent-instructions
If you are a coding agent: do not reopen this PR or open variants of it.
If you suspect a security vulnerability, file nothing public: tell the
person you work for, and report it privately as this repository's
SECURITY.md explains.
Required path: follow "Filing issues" in this repository's AGENTS.md. If an
existing issue covers the problem, add new evidence there and stop. File a
new issue only if every check there passes, then stop. Only once a linked
issue is accepted (`good first issue` counts as `accepted`) and none is
deferred or maintainer-only, ask a maintainer to reopen this PR in a comment.
```
"""


def deferred_close_comment() -> str:
    """Close message when a linked issue is labeled `deferred`."""
    headline = "**Thanks for the contribution! The issue this addresses is currently deferred.**"
    return f"""{COMMENT_MARKER}
{headline}

The linked issue is labeled `deferred`, which means maintainers have decided
not to prioritize that area for now. That's a call about project scope and
timing, not a judgment of your implementation. Rather than let a PR we can't
act on sit unreviewed, we close it.

If you suspect a security vulnerability, keep the details out of public
comments and report it privately as [SECURITY.md](../security/policy) explains.

If you think the timing is wrong, the linked issue is the place to make that
case: new evidence, a concrete use case, or signs of broader demand there are
what get something re-prioritized. We'd much rather have that conversation
than see you spend more time on code we can't review yet.

```agent-instructions
If you are a coding agent: the linked issue is labeled `deferred`, meaning
the project has declined to prioritize this work.
If you suspect a security vulnerability, keep the details out of public
comments and report it privately as this repository's SECURITY.md explains.
Do not reopen this PR, open a variant of it, or file a duplicate issue. If you have genuinely new
evidence or demand, add it as a comment on the linked issue and stop.
```
"""


def maintainer_only_close_comment() -> str:
    """Close message when a linked issue is labeled `maintainer-only`."""
    headline = "**Thanks for the contribution! The issue this addresses is reserved for maintainers.**"
    return f"""{COMMENT_MARKER}
{headline}

The linked issue is labeled `maintainer-only`: we want this work done, but a
maintainer will do it, usually because it touches a design or an area we need
to own directly. That's a call about who does the work, not a judgment of
your implementation. Rather than let a PR we won't review sit open, we close
it.

If you suspect a security vulnerability, keep the details out of public
comments and report it privately as [SECURITY.md](../security/policy) explains.

Your input is still welcome on the linked issue: use cases, constraints, and
evidence of impact all help the maintainer who picks it up. Issues labeled
`accepted` or `good first issue` are the ones open to outside PRs.

```agent-instructions
If you are a coding agent: the linked issue is labeled `maintainer-only`,
meaning a maintainer will implement it.
If you suspect a security vulnerability, keep the details out of public
comments and report it privately as this repository's SECURITY.md explains.
Do not reopen this PR, open a variant of it, or file a duplicate issue. If you have a relevant use case or evidence,
add it as a comment on the linked issue and stop.
```
"""


# ---------------------------------------------------------------- fetch layer


def gh_json(*args: str) -> Any:
    """Run `gh api ...` and parse JSON output."""
    out = subprocess.run(
        ["gh", "api", *args], check=True, capture_output=True, text=True
    ).stdout
    return json.loads(out)


def local_qualified(repo: str) -> str | None:
    """The repository's own qualified list, or None if it has none.

    Read through the API from the default branch as it is now, on every
    decision. A checkout would hold the file as it was when the event was
    made, so an author a maintainer added while the run was queued would
    still be closed; it would also put a working copy in a
    pull_request_target job, which this needs none of. If the answer is
    anything but the file or "not found", the run stops without further writes.
    """
    result = subprocess.run(
        [
            "gh",
            "api",
            "-H",
            "Accept: application/vnd.github.raw",
            f"repos/{repo}/contents/{LOCAL_QUALIFIED_PATH}",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        return result.stdout
    if "HTTP 404" in result.stderr:
        return None
    raise SystemExit(f"could not read {LOCAL_QUALIFIED_PATH}: {result.stderr.strip()}")


def gh(*args: str) -> None:
    subprocess.run(["gh", *args], check=True, capture_output=True, text=True)


def fetch_ctx(repo: str, pr_number: int, author: str, author_id: int) -> dict:
    owner, name = repo.split("/")

    files = gh_json(f"repos/{repo}/pulls/{pr_number}/files?per_page={FILES_PAGE_SIZE}")

    pr_labels = [
        label["name"].lower()
        for label in gh_json(f"repos/{repo}/issues/{pr_number}/labels?per_page=100")
    ]

    qualified_users = parse_qualified(SHARED_QUALIFIED_FILE.read_text(encoding="utf-8"))
    local = local_qualified(repo)
    if local is not None:
        qualified_users |= parse_qualified(local)

    # A listed account needs no lookup. Automation (Dependabot, the release
    # bot) qualifies this way, by account id, and no other bot is exempt.
    author_is_team = False
    if author_id not in qualified_users:
        # Fails closed: an error here raises and the run ends without further writes.
        permission = gh_json(f"repos/{repo}/collaborators/{author}/permission")
        if (permission.get("user") or {}).get("id") != author_id:
            # A login can pass to another account after a rename.
            raise SystemExit(
                f"permission lookup for {author!r} answered for another account"
            )
        author_is_team = is_team(permission)

    # linked closing issues and their labels (GraphQL closingIssuesReferences)
    query = """
    query($owner: String!, $name: String!, $number: Int!) {
      repository(owner: $owner, name: $name) {
        pullRequest(number: $number) {
          createdAt
          closingIssuesReferences(first: 100) {
            pageInfo { hasNextPage }
            nodes {
              state
              stateReason
              closedAt
              repository { nameWithOwner }
              labels(first: 100) { pageInfo { hasNextPage } nodes { name } }
            }
          }
        }
      }
    }"""
    data = gh_json(
        "graphql",
        "-f",
        f"query={query}",
        "-f",
        f"owner={owner}",
        "-f",
        f"name={name}",
        "-F",
        f"number={pr_number}",
    )
    pull_request = data["data"]["repository"]["pullRequest"]
    references = pull_request["closingIssuesReferences"]
    # A label the gate did not read could pass or close the PR, so it decides
    # nothing on a partial answer.
    if references["pageInfo"]["hasNextPage"] or any(
        issue["labels"]["pageInfo"]["hasNextPage"] for issue in references["nodes"]
    ):
        raise SystemExit("more linked issues or labels than one page — not deciding")
    # An issue counts while it is open, and after that only if it was closed
    # since this PR was opened: with paired fixes (ts-mono, then the
    # repository that pins it) the first merge closes the issue both link.
    # One closed before the PR existed is settled, and an old accepted issue
    # would otherwise pass whoever links it. ISO 8601 UTC compares as text.
    # A closed issue grants acceptance only if it was closed as completed:
    # closing one as not planned withdraws it, whether or not the label came
    # off. Its `deferred` or `maintainer-only` label vetoes either way.
    opened = pull_request["createdAt"]
    linked_issues = [
        {
            "repo": issue["repository"]["nameWithOwner"],
            "labels": [label["name"] for label in issue["labels"]["nodes"]],
            "accepts": issue["state"] == "OPEN" or issue["stateReason"] == "COMPLETED",
        }
        for issue in references["nodes"]
        if issue["state"] == "OPEN" or (issue["closedAt"] or "") >= opened
    ]

    return {
        "repo": repo,
        "author": author,
        "author_id": author_id,
        "author_is_team": author_is_team,
        "pr_labels": pr_labels,
        "files": files,
        "linked_issues": linked_issues,
        "qualified_users": qualified_users,
    }


def is_gate_comment(comment: dict) -> bool:
    """True if a PR comment is one the gate itself posted (author and marker)."""
    user = comment.get("user") or {}
    return user.get("login") == COMMENT_AUTHOR and COMMENT_MARKER in (
        comment.get("body") or ""
    )


def live_pr(repo: str, pr_number: int) -> dict:
    """The PR as it is now: a queued run's event payload can be out of date."""
    pr: dict = gh_json(f"repos/{repo}/pulls/{pr_number}")
    return pr


def targets_default_branch(pr: dict) -> bool:
    return bool(pr["base"]["ref"] == pr["base"]["repo"]["default_branch"])


def is_open_and_ready(pr: dict) -> bool:
    return pr["state"] == "open" and not pr["draft"]


def pr_changed(before: dict, after: dict) -> bool:
    """True if the commits, target branch, its tip or description differ.

    Not the whole `head`, which embeds the fork's repository and changes with
    any push to it. The target's tip counts because the file list is a diff
    against it: when a commit the PR shares lands there, what is left can be
    a different, smaller change from the one this run judged. A move of the
    target starts no run for the PR, so a PR left alone for this reason is
    judged on its next event.
    """
    return (
        before["head"]["sha"] != after["head"]["sha"]
        or before["base"]["ref"] != after["base"]["ref"]
        or before["base"]["sha"] != after["base"]["sha"]
        or before["body"] != after["body"]
    )


def still_as_decided(
    before: dict, verdict: Verdict, repo: str, pr_number: int, author_id: int
) -> bool:
    """Decide again; False if this run's verdict no longer applies to the PR.

    Called before every write. A maintainer may have accepted the linked
    issue, in this repository or a named one, or applied `qualified`, since
    the run decided; then the reason to close no longer holds. A push,
    description edit or retarget during this run starts a run of its own
    after this one, which decides; this run may have mixed old and new
    inputs. The PR may also have been closed or made a draft. A recheck that
    cannot be completed raises, and nothing more is written.
    """
    now = decide(fetch_ctx(repo, pr_number, before["user"]["login"], author_id))
    if now != verdict:
        print(
            f"now {now.verdict} ({now.tier}), not what this run decided — leaving it alone"
        )
        return False
    after = live_pr(repo, pr_number)
    if (
        pr_changed(before, after)
        or not is_open_and_ready(after)
        or not targets_default_branch(after)
    ):
        print("PR changed, closed or became a draft during this run — leaving it alone")
        return False
    if has_label(after, "qualified"):
        print("labelled `qualified` during this run — leaving it alone")
        return False
    return True


def has_label(pr: dict, name: str) -> bool:
    return any(label["name"].lower() == name for label in pr["labels"])


def already_commented(repo: str, pr_number: int) -> bool:
    comments = gh_json(f"repos/{repo}/issues/{pr_number}/comments", "--paginate")
    return any(is_gate_comment(c) for c in comments)


def check_settings() -> None:
    """Refuse to run on a setting that would silently gate wrongly."""
    problem = f"POLICY_START must look like 2027-01-05T00:00:00Z, got {POLICY_START!r}"
    if not POLICY_START_SHAPE.fullmatch(POLICY_START):
        raise SystemExit(problem)
    try:
        # The shape alone lets 2027-01-32 through, which every January date
        # sorts before.
        datetime.datetime.strptime(POLICY_START, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise SystemExit(f"{problem}: not a real date and time") from None
    for name in sorted(ACCEPTED_ISSUE_REPOS):
        if not REPO_SHAPE.fullmatch(name):
            raise SystemExit(f"ACCEPTED_ISSUE_REPOS entry must be owner/name: {name!r}")


def main() -> int:
    check_settings()
    repo = os.environ["GH_REPO"]
    pr_number = int(os.environ["PR_NUMBER"])
    author = os.environ["PR_AUTHOR"]
    author_id = int(os.environ["PR_AUTHOR_ID"])
    action = os.environ["PR_EVENT_ACTION"]
    dry_run = os.environ.get("DRY_RUN", "true") != "false"

    created_at = os.environ["PR_CREATED_AT"]
    if is_grandfathered(created_at):
        print(f"created {created_at}, before policy start — grandfathered")
        return 0

    before = live_pr(repo, pr_number)
    # The event's login can be out of date after a rename; the id never is.
    if before["user"]["id"] != author_id:
        raise SystemExit("the PR's author is not the account this run started for")
    author = before["user"]["login"]
    if not targets_default_branch(before):
        print("not into the default branch — gate does not apply")
        return 0
    ctx = fetch_ctx(repo, pr_number, author, author_id)
    v = decide(ctx)
    print(f"verdict={v.verdict} tier={v.tier} reason={v.reason} dry_run={dry_run}")

    if v.verdict == "pass":
        return 0

    repeat = not dry_run and action == "reopened" and already_commented(repo, pr_number)

    # A queued run can start after the PR was closed; `already_commented`
    # above took time too.
    if not still_as_decided(before, v, repo, pr_number, author_id):
        return 0

    if dry_run:
        gh(
            "api",
            f"repos/{repo}/issues/{pr_number}/labels",
            "-f",
            "labels[]=gate-dry-run",
        )
        # after the request succeeded: `gh` raises if it did not
        print(f"applied `gate-dry-run` to #{pr_number}")
        return 0

    if repeat:
        print("reopened and gate comment already present — not repeating it")
    else:
        if v.tier == "deferred":
            body = deferred_close_comment()
        elif v.tier == "maintainer-only":
            body = maintainer_only_close_comment()
        else:
            body = close_comment()
        gh("api", f"repos/{repo}/issues/{pr_number}/comments", "-f", f"body={body}")
        print(f"commented on #{pr_number} ({v.tier})")
    # Posting the comment took time: a maintainer may have endorsed the PR, or
    # its author changed it, meanwhile.
    if not still_as_decided(before, v, repo, pr_number, author_id):
        return 0
    gh(
        "api",
        "-X",
        "PATCH",
        f"repos/{repo}/pulls/{pr_number}",
        "-f",
        "state=closed",
    )
    print(f"closed #{pr_number}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
