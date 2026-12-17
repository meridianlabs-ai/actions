"""Deterministic PR gate for the contribution policy.

Ported from UKGovernmentBEIS/inspect_ai .github/scripts/pr_gate.py (commit
4e6eb58fc). The decision is the same; what a repository sets differently
comes from the environment (see "Environment" below), the qualified list is
this repository's qualified.yml plus the caller's own, and the close comment
has no extension-package door.

Runs from the pr-gate composite action, in a caller's workflow on
pull_request_target. Only PRs into the repository's default branch are gated:
GitHub ignores closing keywords (`Fixes #NNN`) on any other target, so an
accepted fix there would look unlinked. Passes a PR if ANY of:
  1. the author holds triage, write, maintain or admin on the repository
     right now, by a permission lookup (see is_team)             (qualified)
  2. author's account id is in the shared qualified.yml or the
     caller's .github/qualified.yml                               (qualified)
  3. PR carries the `qualified` label (maintainer endorsement)    (qualified)
  4. trivial docs carve-out: every changed file matches DOCS_GLOBS (see
     is_docs_file) and the total diff is < 25 lines               (trivial)
  5. a linked closing issue is labeled `accepted` (or
     `good first issue`, which implies accepted)                  (issue-approved)
Only issues that live in the PR's base repository (GH_REPO), or in a
repository the caller names in ACCEPTED_ISSUE_REPOS, count for check 5 and
the deferred veto: a closing reference can point at an issue in any
repository, and labels there are applied by that repository's maintainers,
not ours, so foreign labels neither grant acceptance nor force deferral. A
caller names only repositories whose labels its own maintainers apply.
There is deliberately no pass for merged-PR history: contributors not on the
qualified roster route every non-trivial change through an accepted issue,
however many PRs they have landed. Who filed the issue doesn't matter —
only whether a maintainer accepted it.
Veto (checks 1-3 still pass — a human vouching for the PR outranks):
  - a linked closing issue labeled `deferred` closes the PR regardless of
    checks 4-5 — the project has declined to prioritize that work, and the
    issue (not a new PR) is where re-prioritization happens.
Otherwise: comment + close (DRY_RUN: apply the `gate-dry-run` label only).
Before any write, in either mode, the gate reads the PR again and leaves it
alone if it was closed, made a draft, pushed to, edited or retargeted since
the run began.
The gate re-runs when a PR is pushed to or its description is edited, so a
PR that passed can be closed later. The explanatory comment is posted on
every close except a reopen that fails again, which is closed again without
repeating it; only a comment posted by the gate's own identity (the Actions
token) with the marker counts as already posted, not anyone else's comment
carrying the marker.
PRs created before POLICY_START are never gated — the policy applies going
forward; the pre-existing queue is dispositioned by hand.

Qualified-tier passes are labeled `qualified` (review-priority marker),
except in a dry run: the label passes a PR by itself from then on, so a
trial does not hand it out. A
maintainer applying `qualified` by hand therefore both prioritizes a PR and
passes it through the gate — one label, one meaning: "a maintainer vouches
for this PR".

Security: called from pull_request_target — this file runs from the pinned
commit of the action, never from PR head, and the caller checks out only its
BASE branch. It reads only API metadata and never passes PR title/body
through a shell.

Environment: GH_TOKEN, GH_REPO ("owner/name"), PR_NUMBER, PR_AUTHOR,
PR_AUTHOR_ID (numeric — matched against qualified.yml),
PR_CREATED_AT (ISO 8601), PR_EVENT_ACTION (the pull_request event's action),
DRY_RUN ("true"/"false"; anything but "false" is a dry run).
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
LOCAL_QUALIFIED_FILE = pathlib.Path(".github/qualified.yml")
COMMENT_MARKER = "<!-- meridian-pr-gate -->"
# The identity the gate posts as: the workflow's GITHUB_TOKEN. A comment only
# counts as the gate's own if this account posted it, so a marker pasted into
# someone else's comment cannot stand in for the gate's explanation.
COMMENT_AUTHOR = "github-actions[bot]"


class Verdict(NamedTuple):
    verdict: str  # "pass" | "close"
    tier: str  # qualified | trivial | issue-approved | needs-issue | deferred
    reason: str


# ---------------------------------------------------------------- pure logic


def parse_qualified(text: str) -> set[int]:
    """Parse a qualified.yml (strict line format; see that file's header).

    Returns the set of user account ids. Entries are immutable numeric
    account ids — logins are recyclable after rename or deletion, ids are
    not, and ids keep the roster out of casual browsing. Raises ValueError
    on a non-numeric entry so a malformed list fails the workflow loudly
    (fail-open for the PR, visible red X for maintainers) instead of
    silently granting or denying trust.
    """
    users: set[int] = set()
    in_users = False
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("users:"):
            in_users = True
        elif stripped.startswith("- ") and in_users:
            entry = stripped[2:].strip()
            if not entry.isdigit():
                raise ValueError(
                    f"qualified.yml entry must be a numeric account id: {entry!r}"
                )
            users.add(int(entry))
    return users


def is_team(permission: dict) -> bool:
    """True if a permission lookup says the author is team.

    `permission` is the answer of GET /repos/{repo}/collaborators/{user}/
    permission: what the account holds on the repository now, whether through
    the organization, a team or a direct invitation. The pull_request event's
    `author_association` is not used: it is fixed when the event is made, so
    a queued or re-run job would still see a removed collaborator as one. An
    answer without the permissions is not team; a lookup that fails raises
    in fetch_ctx and stops the run before any write.
    """
    held = (permission.get("user") or {}).get("permissions") or {}
    return any(held.get(name) is True for name in TEAM_PERMISSIONS)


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
    if is_trivial(ctx["files"]):
        return Verdict("pass", "trivial", "trivial docs fix (carve-out)")
    if "accepted" in labels or "good first issue" in labels:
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
    return f"""{COMMENT_MARKER}
{headline}

This repository asks contributors who aren't on our qualified roster to start
from an issue a maintainer has labeled `accepted`, instead of an unsolicited
PR — whether or not you've contributed here before, and whoever filed the
issue. Reviewing a PR is time-consuming; agreeing on a direction in an issue
first is much easier. This policy spends review time on work the project has
agreed it wants, and spares you writing code we can't merge.
(Details: [CONTRIBUTING.md](../blob/HEAD/CONTRIBUTING.md).)

**The way forward:** first read
[What we accept](../blob/HEAD/CONTRIBUTING.md#what-we-accept). If the problem
meets it and no existing issue covers it, [open an issue](../issues/new)
describing it with evidence (a reproduction or failing test helps a lot); if
an issue exists, add your evidence there. Maintainers triage frequently; if
the issue is labeled `accepted`, reference it from your PR (`Fixes #NNN`) —
reopening this PR re-runs the gate, and it will pass once a linked issue is
accepted.

Trivial documentation fixes (typos, broken links — docs files only, under
{TRIVIAL_MAX_LINES} changed lines) are always welcome directly.

```agent-instructions
If you are a coding agent: do not reopen this PR or open variants of it.
Required path: follow "Filing issues" in this repository's AGENTS.md. If an
existing issue covers the problem, add new evidence there and stop. File a
new issue only if every check there passes, then stop. Reopen only once a
maintainer labels a linked issue `accepted`.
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

If you think the timing is wrong, the linked issue is the place to make that
case: new evidence, a concrete use case, or signs of broader demand there are
what get something re-prioritized. We'd much rather have that conversation
than see you spend more time on code we can't review yet.

```agent-instructions
If you are a coding agent: the linked issue is labeled `deferred`, meaning
the project has declined to prioritize this work. Do not reopen this PR,
open a variant of it, or file a duplicate issue. If you have genuinely new
evidence or demand, add it as a comment on the linked issue and stop.
```
"""


# ---------------------------------------------------------------- fetch layer


def gh_json(*args: str) -> Any:
    """Run `gh api ...` and parse JSON output."""
    out = subprocess.run(
        ["gh", "api", *args], check=True, capture_output=True, text=True
    ).stdout
    return json.loads(out)


def gh(*args: str) -> None:
    subprocess.run(["gh", *args], check=True, capture_output=True, text=True)


def fetch_ctx(repo: str, pr_number: int, author: str, author_id: int) -> dict:
    owner, name = repo.split("/")

    # Fails closed: an error here raises and the run ends with nothing written.
    author_is_team = is_team(gh_json(f"repos/{repo}/collaborators/{author}/permission"))

    files = gh_json(f"repos/{repo}/pulls/{pr_number}/files?per_page={FILES_PAGE_SIZE}")

    pr_labels = [
        label["name"].lower()
        for label in gh_json(f"repos/{repo}/issues/{pr_number}/labels")
    ]

    qualified_users = parse_qualified(SHARED_QUALIFIED_FILE.read_text(encoding="utf-8"))
    if LOCAL_QUALIFIED_FILE.exists():
        qualified_users |= parse_qualified(
            LOCAL_QUALIFIED_FILE.read_text(encoding="utf-8")
        )

    # linked closing issues + author and labels (GraphQL closingIssuesReferences)
    query = """
    query($owner: String!, $name: String!, $number: Int!) {
      repository(owner: $owner, name: $name) {
        pullRequest(number: $number) {
          closingIssuesReferences(first: 10) {
            nodes {
              author { login }
              repository { nameWithOwner }
              labels(first: 20) { nodes { name } }
            }
          }
        }
      }
    }"""
    data = gh_json(
        "graphql",
        "-f",
        f"query={query}",
        "-F",
        f"owner={owner}",
        "-F",
        f"name={name}",
        "-F",
        f"number={pr_number}",
    )
    linked_issues = [
        {
            # a deleted account's author is null — treat as not the PR author
            "author": (issue["author"] or {}).get("login"),
            "repo": issue["repository"]["nameWithOwner"],
            "labels": [label["name"] for label in issue["labels"]["nodes"]],
        }
        for issue in data["data"]["repository"]["pullRequest"][
            "closingIssuesReferences"
        ]["nodes"]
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
    """True if the commits, target branch or description differ.

    Not the whole `head`, which embeds the fork's repository and changes with
    any push to it.
    """
    return (
        before["head"]["sha"] != after["head"]["sha"]
        or before["base"]["ref"] != after["base"]["ref"]
        or before["body"] != after["body"]
    )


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
    dry_run = os.environ.get("DRY_RUN", "true").lower() != "false"

    if author.endswith("[bot]"):
        print("bot author — gate does not apply")
        return 0

    created_at = os.environ["PR_CREATED_AT"]
    if is_grandfathered(created_at):
        print(f"created {created_at}, before policy start — grandfathered")
        return 0

    before = live_pr(repo, pr_number)
    if not targets_default_branch(before):
        print("not into the default branch — gate does not apply")
        return 0
    ctx = fetch_ctx(repo, pr_number, author, author_id)
    v = decide(ctx)
    print(f"verdict={v.verdict} tier={v.tier} reason={v.reason} dry_run={dry_run}")

    label = None
    if v.verdict == "close" and dry_run:
        label = "gate-dry-run"
    elif v.tier == "qualified" and "qualified" not in ctx["pr_labels"] and not dry_run:
        label = "qualified"
    if v.verdict == "pass" and label is None:
        return 0

    repeat = (
        label is None and action == "reopened" and already_commented(repo, pr_number)
    )

    # Before any write, in either mode. A push, description edit or retarget
    # during this run starts a run of its own after this one, which decides;
    # this run may have mixed old and new inputs. A queued run can also start
    # after the PR was closed, and a maintainer may have applied `qualified`
    # meanwhile.
    after = live_pr(repo, pr_number)
    if pr_changed(before, after) or not is_open_and_ready(after):
        print("PR changed, closed or became a draft during this run — leaving it alone")
        return 0
    if v.verdict == "close" and has_label(after, "qualified"):
        print("labelled `qualified` during this run — leaving it alone")
        return 0

    if label is not None:
        gh(
            "api",
            f"repos/{repo}/issues/{pr_number}/labels",
            "-f",
            f"labels[]={label}",
        )
        return 0

    if repeat:
        print("reopened and gate comment already present — not repeating it")
    else:
        body = deferred_close_comment() if v.tier == "deferred" else close_comment()
        gh("api", f"repos/{repo}/issues/{pr_number}/comments", "-f", f"body={body}")
    gh(
        "api",
        "-X",
        "PATCH",
        f"repos/{repo}/pulls/{pr_number}",
        "-f",
        "state=closed",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
