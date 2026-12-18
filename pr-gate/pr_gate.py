"""Deterministic PR gate for the contribution policy.

Ported from UKGovernmentBEIS/inspect_ai .github/scripts/pr_gate.py (commit
4e6eb58fc, plus its `maintainer-only` veto). The rules are inspect_ai's;
what differs is listed in design/contribution-gate.md. inspect_ai's licence
and copyright notice are in pr-gate/LICENSE-inspect_ai. This header is the
full statement of the rule for maintainers; README.md and action.yml point
here, and policy/CONTRIBUTING.md states it for contributors.

Runs from the pr-gate composite action, in a caller's workflow: on
pull_request_target for the PR the event is about, and once a day (and by
hand) for every open PR (the daily check, below). Only PRs into the
repository's default branch are gated:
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
Otherwise: comment + close (DRY_RUN: apply the `gate-dry-run` label only).
A PR that carries `gate-dry-run` and now passes has the label taken off, in
either mode.
Before every write, in either mode, the gate decides again from fresh linked
issues and labels and reads the PR again. It leaves the PR alone if the
verdict is no longer the same (an issue was accepted meanwhile), or the PR
was closed, made a draft, pushed to or retargeted, or had its description
edited, since the run began. If any of this cannot be read whole, nothing
more is written to that PR (it stays open and the job shows red): a PR's own
run stops there, and the daily check goes on to the next PR.
The gate re-runs when a PR is pushed to or its description is edited, so a
PR that passed can be closed later. Labelling starts no run: `qualified` on
a PR, or `accepted` or `deferred` on its issue, takes effect at the PR's
next push, edit or reopen, or at the next daily check, whichever comes
first. The explanatory comment is keyed on the reason for the close, not on
what started the run: it is posted unless the gate's latest comment on the
PR already gives the same reason (each comment names its reason next to the
marker). So a PR that was commented on and not closed, or reopened and
failing the same way, is closed without the same text twice, and a close for
a different reason is explained. Only a comment posted by the gate's own
identity (the Actions token) with the marker counts, not anyone else's
comment carrying the marker.
PRs created before POLICY_START are never gated — the policy applies going
forward; the pre-existing queue is dispositioned by hand.

The daily check (a `schedule` or `workflow_dispatch` run) judges every open,
non-draft PR into the default branch created at or after POLICY_START, each
from what the API says about it at that moment, through the same steps as a
PR's own run. Two rules are its own. A PR that cannot be judged (a lookup
that errors, an issue list that cannot be read whole, a refused write) gets
no further write; its number and the reason are printed, the run goes on to
the next PR, and it ends red. And it acts only from the repository's default
branch: on any other ref it stops before it reads a PR or writes anything,
because a manual run uses the workflow file of the branch it was started
from. It holds to that branch: if the list or any read of a PR later
reports another default branch (a rename moves open PRs with it), the whole
run stops there in error, with no further write and no other PR read. The
list of open PRs is read by cursor in order of creation. A reading counts
only if it names exactly as many PRs as GitHub says are open, and a list of
more than one page only when two such readings in a row name the same PRs;
the list is read again otherwise, up to four times, and the run stops before
judging any PR if that never happens. A row of the list sets a
PR aside (draft, older, another branch) only on what the row says; a row
missing a field is read as a PR of its own. A PR's own run and the daily check can judge the same PR at the same
time; each decides again before every write. Both may then post the same
comment, and when both take the label off, the second finds it gone and
goes on. The PRs are judged oldest first: each costs several API requests,
and if the token's hourly budget runs out the ones left unjudged (reported,
run red) are the newest, which their own events judge.

The gate never applies `qualified` itself (inspect_ai's copy labels every
qualified-tier pass). The label passes a PR by itself from then on, so a
label the gate applied would keep exempting an author whose access or
listing had ended. One label, one meaning: "a maintainer vouches for this
PR".

Security: called from pull_request_target — this file runs from the pinned
commit of the action, never from PR head, and the caller checks nothing
out. It reads only API data and never passes PR title/body
through a shell.

Environment: GH_TOKEN, GH_REPO ("owner/name"), EVENT_NAME (what started
the run: pull_request_target, schedule or workflow_dispatch; anything else
stops it), PR_NUMBER (pull_request_target only; the one value taken from the
event: the author, dates, labels and state are read from the API), RUN_REF
(the run's ref, for the daily check's default-branch rule),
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
# Follows the marker in every comment and names the reason for the close (the
# verdict's tier), so a later run can tell which explanation the PR last got.
COMMENT_REASON = re.compile(r"<!-- meridian-pr-gate-reason: ([a-z-]+) -->")
DRY_RUN_LABEL = "gate-dry-run"
# What starts a run. The first is about one PR; the other two judge every open
# PR and are allowed only from the default branch (see sweep).
PR_EVENT = "pull_request_target"
# The open PRs are listed a page at a time, and the list can change between
# two pages. A reading is valid only if it names exactly as many PRs as
# GitHub says are open, on its first page and its last, and a list of more
# than one page is used only when two valid readings in a row name the same
# PRs. The list is read at most this many times.
LIST_PAGE_SIZE = 100
LIST_READINGS = 4
SWEEP_EVENTS = ("schedule", "workflow_dispatch")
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
<!-- meridian-pr-gate-reason: needs-issue -->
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
<!-- meridian-pr-gate-reason: deferred -->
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
<!-- meridian-pr-gate-reason: maintainer-only -->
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


def comment_for(tier: str) -> str:
    """The explanation for a close verdict's tier."""
    if tier == "deferred":
        return deferred_close_comment()
    if tier == "maintainer-only":
        return maintainer_only_close_comment()
    return close_comment()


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
        # Fails closed: an error here raises, and there is no further write
        # to this PR. A PR's own run ends there; the daily check goes on to
        # the next PR and ends in error.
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


def comment_reason(comment: dict) -> str | None:
    """The reason one of the gate's own comments gives, if it names one."""
    if not is_gate_comment(comment):
        return None
    found = COMMENT_REASON.search(comment.get("body") or "")
    return found.group(1) if found else None


class DefaultBranchMoved(SystemExit):
    """The repository's default branch is no longer the one the run is on."""


def hold_to_default_branch(pr: dict, default_branch: str | None) -> None:
    """Stop a daily run whose branch is no longer the default one.

    The run was allowed because it is on the default branch, with that
    branch's workflow file and settings. GitHub moves open PRs to a renamed
    default branch, so without this a run on the old branch would go on
    judging PRs into the new one. Raised for the whole run, not for one PR.
    """
    reported = ((pr.get("base") or {}).get("repo") or {}).get("default_branch")
    if default_branch is not None and reported not in (None, default_branch):
        raise DefaultBranchMoved(
            f"the default branch is now {reported!r}, not {default_branch!r}, "
            "which this run was started on — stopping before any further write"
        )


def live_pr(repo: str, pr_number: int, default_branch: str | None = None) -> dict:
    """The PR as it is now. Everything the gate knows about a PR is read here.

    In a daily run every read of a PR also checks that the default branch is
    still the one the run verified (see hold_to_default_branch).
    """
    pr: dict = gh_json(f"repos/{repo}/pulls/{pr_number}")
    hold_to_default_branch(pr, default_branch)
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
    judged on its next event or by the next daily check.
    """
    return (
        before["head"]["sha"] != after["head"]["sha"]
        or before["base"]["ref"] != after["base"]["ref"]
        or before["base"]["sha"] != after["base"]["sha"]
        or before["body"] != after["body"]
    )


def recheck(
    before: dict,
    verdict: Verdict,
    repo: str,
    pr_number: int,
    author_id: int,
    default_branch: str | None = None,
) -> dict | None:
    """Decide again; the PR as last read, or None if the verdict no longer applies.

    Called before every write. A maintainer may have accepted the linked
    issue, in this repository or a named one, or applied `qualified`, since
    the run decided; then the reason to close no longer holds. A push,
    description edit or retarget during this run starts a run of its own
    after this one, which decides; this run may have mixed old and new
    inputs. The PR may also have been closed or made a draft. A recheck that
    cannot be completed raises, and nothing more is written.

    The PR's labels are judged as the last read of the PR shows them, in
    both directions: `qualified` applied since the labels were fetched stops
    a close, and `qualified` taken off stops the removal of the dry-run
    label from a PR that passed only by it. Taking a label off starts no
    run, so nothing else would put the flag back before the next daily check.
    The caller reads the dry-run label from the PR this returns, for the
    same reason.
    """
    ctx = fetch_ctx(repo, pr_number, before["user"]["login"], author_id)
    now = decide(ctx)
    if now != verdict:
        print(
            f"now {now.verdict} ({now.tier}), not what this run decided — leaving it alone"
        )
        return None
    after = live_pr(repo, pr_number, default_branch)
    if (
        pr_changed(before, after)
        or not is_open_and_ready(after)
        or not targets_default_branch(after)
    ):
        print("PR changed, closed or became a draft during this run — leaving it alone")
        return None
    last_labels = [label["name"].lower() for label in after["labels"]]
    final = decide({**ctx, "pr_labels": last_labels})
    if final != verdict:
        print(
            f"with the PR's labels as last read, {final.verdict} ({final.tier}) — "
            "leaving it alone"
        )
        return None
    return after


def still_as_decided(
    before: dict,
    verdict: Verdict,
    repo: str,
    pr_number: int,
    author_id: int,
    default_branch: str | None = None,
) -> bool:
    """True if the run's verdict still applies to the PR (see recheck)."""
    checked = recheck(before, verdict, repo, pr_number, author_id, default_branch)
    return checked is not None


def has_label(pr: dict, name: str) -> bool:
    return any(label["name"].lower() == name for label in pr["labels"])


def already_explained(repo: str, pr_number: int, tier: str) -> bool:
    """True if the gate's latest comment on the PR gives this reason.

    Keyed on the reason, not on what started the run: a PR that got the
    comment and was not closed (the recheck stopped the run), or was reopened
    and fails the same way, is closed without the same text twice. A close
    for a different reason is explained. A comment from before reasons were
    recorded names none, so the explanation is posted once more.
    """
    comments = gh_json(f"repos/{repo}/issues/{pr_number}/comments", "--paginate")
    ours = [c for c in comments if is_gate_comment(c)]
    return bool(ours) and comment_reason(ours[-1]) == tier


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


def gate_one(
    repo: str, pr_number: int, dry_run: bool, default_branch: str | None = None
) -> None:
    """Judge one PR from what the API says about it now, and act on it.

    Nothing here comes from an event: the daily run and a PR's own run go
    through the same steps. Raises if anything cannot be read whole or a
    write is refused, with no further write for this PR. `default_branch` is
    the branch a daily run verified it is on (see hold_to_default_branch).
    """
    before = live_pr(repo, pr_number, default_branch)
    created_at = before["created_at"]
    if is_grandfathered(created_at):
        print(
            f"#{pr_number}: created {created_at}, before policy start — grandfathered"
        )
        return
    if not is_open_and_ready(before):
        print(f"#{pr_number}: closed or a draft — gate does not apply")
        return
    if not targets_default_branch(before):
        print(f"#{pr_number}: not into the default branch — gate does not apply")
        return
    author = before["user"]["login"]
    author_id = before["user"]["id"]
    ctx = fetch_ctx(repo, pr_number, author, author_id)
    v = decide(ctx)
    print(
        f"#{pr_number}: verdict={v.verdict} tier={v.tier} reason={v.reason} "
        f"dry_run={dry_run}"
    )
    # Whether the PR carries the dry-run label is taken from the labels just
    # fetched, not from the first read of the PR, and looked at once more on
    # the PR as the recheck last read it: a maintainer or another run may
    # have put the label on or taken it off at any point in between.
    flagged = DRY_RUN_LABEL in ctx["pr_labels"]
    args = (before, v, repo, pr_number, author_id, default_branch)

    if v.verdict == "pass":
        # The label says "the gate would close this". Once that is no longer
        # so, it comes off, in either mode.
        if not flagged:
            return
        after = recheck(*args)
        if after is None:
            return
        if not has_label(after, DRY_RUN_LABEL):
            print(f"`{DRY_RUN_LABEL}` was already off #{pr_number}")
            return
        try:
            gh(
                "api",
                "-X",
                "DELETE",
                f"repos/{repo}/issues/{pr_number}/labels/{DRY_RUN_LABEL}",
            )
        except subprocess.CalledProcessError:
            # Another run, or a maintainer, may have taken it off since the
            # recheck read the PR: then there is nothing left to do.
            if has_label(live_pr(repo, pr_number, default_branch), DRY_RUN_LABEL):
                raise
            print(f"`{DRY_RUN_LABEL}` was already off #{pr_number}")
            return
        print(f"removed `{DRY_RUN_LABEL}` from #{pr_number}")
        return

    if dry_run:
        if flagged:
            print(f"#{pr_number}: already labelled `{DRY_RUN_LABEL}`")
            return
        after = recheck(*args)
        if after is None:
            return
        if has_label(after, DRY_RUN_LABEL):
            print(f"#{pr_number}: labelled `{DRY_RUN_LABEL}` meanwhile")
            return
        gh(
            "api",
            f"repos/{repo}/issues/{pr_number}/labels",
            "-f",
            f"labels[]={DRY_RUN_LABEL}",
        )
        # after the request succeeded: `gh` raises if it did not
        print(f"applied `{DRY_RUN_LABEL}` to #{pr_number}")
        return

    repeat = already_explained(repo, pr_number, v.tier)

    # A queued run can start after the PR was closed; `already_explained`
    # above took time too.
    if not still_as_decided(*args):
        return

    if repeat:
        print(f"#{pr_number}: the gate's latest comment already gives this reason")
    else:
        body = comment_for(v.tier)
        gh("api", f"repos/{repo}/issues/{pr_number}/comments", "-f", f"body={body}")
        print(f"commented on #{pr_number} ({v.tier})")
    # Posting the comment took time: a maintainer may have endorsed the PR, or
    # its author changed it, meanwhile.
    if not still_as_decided(*args):
        return
    gh(
        "api",
        "-X",
        "PATCH",
        f"repos/{repo}/pulls/{pr_number}",
        "-f",
        "state=closed",
    )
    print(f"closed #{pr_number}")


OPEN_PRS_QUERY = """
    query($owner: String!, $name: String!, $first: Int!, $after: String) {
      repository(owner: $owner, name: $name) {
        defaultBranchRef { name }
        pullRequests(
          states: OPEN, first: $first, after: $after,
          orderBy: {field: CREATED_AT, direction: ASC}
        ) {
          totalCount
          pageInfo { hasNextPage endCursor }
          nodes { number isDraft createdAt baseRefName }
        }
      }
    }"""


def read_open_prs(repo: str, default_branch: str) -> tuple[dict[int, dict], int] | None:
    """One reading of the open PRs, by number, and its page count; None if not valid.

    Read by cursor in order of creation, so a PR that closes while the list
    is read does not move the others across a page boundary. Valid means:
    every row names a PR, no PR is named twice, and the number of PRs named
    equals the count of open PRs GitHub reports with the first page and with
    the last. That catches a PR gained or lost between pages. It does not
    catch a swap: one PR closing while another reopens behind the cursor
    keeps the count (see open_pr_rows).
    """
    owner, name = repo.split("/")
    rows: dict[int, dict] = {}
    counts = []
    whole = True
    cursor = None
    while True:
        args = ["-f", f"query={OPEN_PRS_QUERY}", "-f", f"owner={owner}"]
        args += ["-f", f"name={name}", "-F", f"first={LIST_PAGE_SIZE}"]
        if cursor is not None:
            args += ["-f", f"after={cursor}"]
        repository = gh_json("graphql", *args)["data"]["repository"]
        reported = (repository.get("defaultBranchRef") or {}).get("name")
        if reported != default_branch:
            raise DefaultBranchMoved(
                f"the default branch is now {reported!r}, not {default_branch!r}, "
                "which this run was started on — stopping before any write"
            )
        page = repository["pullRequests"]
        counts.append(page["totalCount"])
        for node in page["nodes"]:
            number = (node or {}).get("number")
            if not isinstance(number, int) or number in rows:
                whole = False
                continue
            rows[number] = node
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]
    if not whole or {counts[0], counts[-1]} != {len(rows)}:
        return None
    return rows, len(counts)


def open_pr_rows(repo: str, default_branch: str) -> list[dict]:
    """Every open PR, one row each, oldest number first.

    A list of one page comes from one request and is taken from one valid
    reading. A longer one is taken only when two valid readings in a row
    name the same PRs, which catches a swap between pages that the count
    cannot; the later reading is used. That narrows the chance of a missed
    PR and does not rule it out: the same swap would have to happen the
    same way in both readings. If the readings run out, the run stops
    before any PR is judged: a PR left out would otherwise be missed with
    nothing in the log to show it.
    """
    previous: set[int] | None = None
    for _ in range(LIST_READINGS):
        reading = read_open_prs(repo, default_branch)
        if reading is None:
            previous = None
            continue
        rows, pages = reading
        if pages == 1 or previous == set(rows):
            return [rows[number] for number in sorted(rows)]
        previous = set(rows)
    raise SystemExit(
        "the open pull requests kept changing while they were listed "
        f"({LIST_READINGS} readings) — stopping before any is judged"
    )


def set_aside(row: dict, default_branch: str) -> bool:
    """True if a row of the list itself shows the gate does not apply.

    A draft, a PR from before the start, a PR into another branch. Only on
    what the row says: a row without one of these fields is not set aside
    but read as a PR of its own, where gate_one judges it from the full
    answer or reports that it could not.
    """
    if row.get("isDraft") is True:
        return True
    created_at = row.get("createdAt")
    if isinstance(created_at, str) and is_grandfathered(created_at):
        return True
    ref = row.get("baseRefName")
    return isinstance(ref, str) and ref != default_branch


def sweep(repo: str, dry_run: bool) -> int:
    """The daily check: judge every open PR. 1 if any could not be judged.

    A run no PR started uses the workflow file of whatever branch it was
    started from, and a maintainer can start a manual one from any branch.
    From an unmerged branch that sets `dry-run: "false"` it would close PRs
    before that change was reviewed. So this stops, before it reads a single
    PR, unless the run is on the repository's default branch as it is now.

    One PR's failure (a lookup that errors, an issue list that cannot be
    read whole, a refused write) ends the work on that PR only. Its number
    and the reason are printed, the run goes on, and it ends red: a red run
    did not judge every PR.
    """
    default_branch = gh_json(f"repos/{repo}")["default_branch"]
    ref = os.environ.get("RUN_REF", "")
    if ref != f"refs/heads/{default_branch}":
        raise SystemExit(
            f"a run no pull request started acts only from the default branch "
            f"(refs/heads/{default_branch}); this one is on {ref!r}"
        )
    eligible = [
        row["number"]
        for row in open_pr_rows(repo, default_branch)
        if not set_aside(row, default_branch)
    ]
    failed: list[int] = []
    for pr_number in eligible:
        try:
            gate_one(repo, pr_number, dry_run, default_branch)
        except DefaultBranchMoved:
            raise
        # Whatever went wrong with this PR, the next one is still judged.
        except (Exception, SystemExit) as error:  # noqa: BLE001
            # On one line, and with the two spellings of a workflow command
            # (`::name::` and `##[name]`) broken up: text from an API answer
            # is never read by the runner as a command.
            reason = " ".join(f"{type(error).__name__}: {error}".split())
            reason = reason.replace("::", ": :").replace("##[", "## [")
            print(f"could not judge #{pr_number}: {reason}")
            failed.append(pr_number)
    judged = len(eligible) - len(failed)
    summary = f"daily check: judged {judged} of {len(eligible)} pull requests"
    if failed:
        summary += "; could not judge " + ", ".join(f"#{n}" for n in failed)
    print(summary)
    return 1 if failed else 0


def main() -> int:
    check_settings()
    repo = os.environ["GH_REPO"]
    dry_run = os.environ.get("DRY_RUN", "true") != "false"
    event = os.environ.get("EVENT_NAME", "")
    if event == PR_EVENT:
        gate_one(repo, int(os.environ["PR_NUMBER"]), dry_run)
        return 0
    if event in SWEEP_EVENTS:
        return sweep(repo, dry_run)
    raise SystemExit(
        f"the gate runs on {PR_EVENT}, {' or '.join(SWEEP_EVENTS)}; got {event!r}"
    )


if __name__ == "__main__":
    sys.exit(main())
