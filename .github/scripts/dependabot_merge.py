#!/usr/bin/env python3
"""Hourly Dependabot merge job (workflow: .github/workflows/dependabot-merge.yml).

For each repository the `meridian-dependabot-merger` GitHub App is installed
on (or each `--repo`), the job reads the default branch's rules and the
repository's settings. It skips the repository when the rules require no
status checks or no approval, when an approval rule neither dismisses stale
approvals nor requires approval of the last push, when branches must be up to
date before merging, when it has a merge queue, or when squash merging is
off. Otherwise it makes sure the `no-auto-merge` label exists, and looks at
every open PR that `dependabot[bot]` opened against the default branch. A PR
is left alone when:

  - it closed while the job worked through earlier PRs;
  - it carries the `no-auto-merge` label;
  - anyone but Dependabot pushed to its branch, by the branch's activity
    record, or its head moved while the job read it;
  - its base branch was changed after Dependabot opened it, by a person or
    by GitHub retargeting it, including just before a write: the job reads
    the base and its events again before each approval or merge;
  - the merge would bring in any commit but its head, or the head is not a
    single commit sitting directly on the base branch: the head is the one
    commit the activity record shows a Dependabot push produced;
  - its required checks have not all passed yet: a later run looks again;
  - the policy file (.github/dependabot-merge-policy.json) does not allow
    every package it updates: the dependency type comes from the branch name
    (dependabot/<type>/...), the bump type from the `updated-dependencies`
    block of the head commit's message, and a package in `always_ask` never
    merges. A block not in the shape Dependabot writes is not read.

Any other PR is approved at its head commit, unless the App already approved
that commit, and merged (squash, pinned to that commit). So an eligible PR
merges on the first run after its checks pass. The job never turns on
auto-merge, never updates a branch and does nothing about a failed check.

Without `--live` (the default) the job writes nothing: it logs every
decision and every write it would make. Every write goes through `write()`.

The job runs this script with the runner's own Python while it holds the
App's token, so it uses the standard library only.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

DEPENDABOT = "dependabot[bot]"
APP_BOT = "meridian-dependabot-merger[bot]"
OPT_OUT_LABEL = "no-auto-merge"
POLICY_PATH = Path(__file__).resolve().parents[1] / "dependabot-merge-policy.json"
BUMPS = {
    "version-update:semver-patch": "patch",
    "version-update:semver-minor": "minor",
    "version-update:semver-major": "major",
}
# Check-run conclusions GitHub counts as passing for a required check.
PASSING = frozenset({"success", "neutral", "skipped"})
BRANCH_RE = re.compile(r"dependabot/([^/]+)/")
METADATA_RE = re.compile(r"^---\n(updated-dependencies:\n.*?)^\.\.\.$", re.M | re.S)
# One line of that block as Dependabot writes it: `- key: value` starts an
# entry, `  key: value` continues it, and the value is plain or quoted without
# escapes. Any other line (YAML flow syntax, escapes, comments) is not read.
METADATA_LINE_RE = re.compile(
    r"(- |  )([a-z][a-z-]*): "
    r"(?:([A-Za-z0-9][A-Za-z0-9_.:/@+~-]*(?:\[[A-Za-z0-9_.,-]+\])?)|\"([^\"\\]*)\"|'([^']*)')"
)
# The issue events GitHub records when a PR's base branch changes: by a person,
# or by GitHub when it retargets a PR whose base branch was merged and deleted.
BASE_CHANGES = frozenset({"base_ref_changed", "automatic_base_change_succeeded"})
BASE_CHANGED = "base branch changed after Dependabot opened the PR"

log_lines: list[str] = []


def log(line: str) -> None:
    print(line, flush=True)
    log_lines.append(line)


def gh(*args: str) -> str:
    res = subprocess.run(["gh", *args], capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:4])}: {res.stderr.strip()[:400]}")
    return res.stdout


def gh_json(*args: str):
    return json.loads(gh(*args))


def gh_pages(path: str) -> list:
    """Every page of a REST list endpoint, as one list of pages."""
    return gh_json("api", "--paginate", "--slurp", path)


def write(live: bool, description: str, *args: str) -> None:
    """The one place the job writes to GitHub. Dry run: log it, write nothing."""
    if live:
        gh(*args)
    log(f"  {description}" if live else f"  would {description}")


@dataclass(frozen=True)
class Policy:
    allow: dict[str, frozenset[str]]
    always_ask: frozenset[str]


def is_str_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) and v for v in value)


def normalized(name: str) -> str:
    """A package name compared case-, `-`, `_` and `.`-insensitively, as pip
    and uv compare them."""
    return re.sub(r"[-_.]+", "-", name).lower()


def load_policy(text: str) -> Policy:
    data = json.loads(text)
    if not isinstance(data, dict) or set(data) != {"allow", "always_ask"}:
        raise ValueError("policy: the keys must be allow and always_ask")
    allow, always_ask = data["allow"] or {}, data["always_ask"] or []
    if not isinstance(allow, dict) or not all(map(is_str_list, allow.values())):
        raise ValueError("policy: allow must map each dependency type to a list of bump types")
    if not is_str_list(always_ask):
        raise ValueError("policy: always_ask must be a list of package names")
    unknown = {b for bumps in allow.values() for b in bumps} - set(BUMPS.values())
    if unknown:
        raise ValueError(f"policy: unknown bump types {sorted(unknown)}")
    return Policy(
        allow={k: frozenset(v) for k, v in allow.items()},
        always_ask=frozenset(map(normalized, always_ask)),
    )


def updated_dependencies(message: str) -> list[dict[str, str]] | None:
    """The `updated-dependencies` entries of a Dependabot commit message, or
    None unless the message has exactly one such block, every line of it in
    the shape Dependabot writes, and every entry names its dependency."""
    blocks = METADATA_RE.findall(message)
    if len(blocks) != 1:
        return None
    entries: list[dict[str, str]] = []
    for line in blocks[0].splitlines()[1:]:
        m = METADATA_LINE_RE.fullmatch(line)
        if not m or (m[1] == "  " and not entries):
            return None
        if m[1] == "- ":
            entries.append({})
        key, value = m[2], next(v for v in m.groups()[2:] if v is not None)
        if key in entries[-1]:
            return None
        entries[-1][key] = value
    return entries if entries and all("dependency-name" in e for e in entries) else None


def pushed_only_by_dependabot(activity: list[dict], sha: str) -> bool:
    """True when every push, force push or creation of the branch was made by
    Dependabot and one of them produced `sha`. Commit authorship cannot show
    this: a person can push a GitHub-signed commit credited to Dependabot."""
    return any(a["after"] == sha for a in activity) and all(
        (a.get("actor") or {}).get("login") == DEPENDABOT for a in activity
    )


def dependency_reason(dep: dict, dep_type: str, policy: Policy) -> str | None:
    name = dep["dependency-name"]
    bump = BUMPS.get(dep.get("update-type", ""))
    if normalized(name) in policy.always_ask:
        return f"{name} is in always_ask"
    if bump not in policy.allow.get(dep_type, frozenset()):
        return f"{name}: {bump or 'unknown'} bump not allowed for {dep_type}"
    return None


def approved_at(reviews: list[dict], sha: str) -> bool:
    return any(
        (r.get("user") or {}).get("login") == APP_BOT and r["state"] == "APPROVED" and r["commit_id"] == sha
        for r in reviews
    )


def skip_reason(
    pr: dict,
    commits: list[dict],
    activity: list[dict],
    events: list[dict],
    policy: Policy,
) -> str | None:
    """Why the job leaves this PR alone, or None when it acts on it."""
    sha = pr["head"]["sha"]
    if OPT_OUT_LABEL in (label["name"] for label in pr["labels"]):
        return f"labeled {OPT_OUT_LABEL}"
    if not pushed_only_by_dependabot(activity, sha):
        pushers = sorted({(a.get("actor") or {}).get("login") or "unknown" for a in activity})
        return f"branch not pushed only by Dependabot (pushed by: {', '.join(pushers) or 'nobody'})"
    if any(e["event"] in BASE_CHANGES for e in events):
        return BASE_CHANGED
    if not commits or commits[-1]["sha"] != sha:
        return "head moved while the job read it"
    # The merge brings in every commit between the base and the head. Only the
    # head is shown to be Dependabot's, by the push that produced it: an
    # earlier commit has only its message, which any committer can write.
    # With the head the only commit and one parent, it sits directly on the
    # base branch, as Dependabot builds it.
    if len(commits) != 1:
        return f"the PR has {len(commits)} commits, not only Dependabot's head commit"
    if len(commits[0]["parents"]) != 1:
        return "the head commit is a merge commit"
    branch = BRANCH_RE.match(pr["head"]["ref"])
    if not branch:
        return f"no dependency type in branch {pr['head']['ref']}"
    deps = updated_dependencies(commits[0]["commit"]["message"])
    if deps is None:
        return "the head commit has no readable updated-dependencies block"
    reasons = [reason for dep in deps if (reason := dependency_reason(dep, branch.group(1), policy))]
    return "; ".join(reasons) or None


def required_checks(rules: list[dict]) -> list[tuple[str, int | None]]:
    """(context, integration_id) of every required status check in a
    branch's rules, from every ruleset that applies."""
    return [
        (check["context"], check.get("integration_id"))
        for rule in rules
        if rule["type"] == "required_status_checks"
        for check in rule["parameters"]["required_status_checks"]
    ]


def check_passed(context: str, app_id: int | None, runs: list[dict], statuses: list[dict]) -> bool:
    """GitHub's rule: every check run and, for a check not bound to an app,
    every commit status of that name must pass, and there must be one."""
    matching_runs = [
        r for r in runs if r["name"] == context and (app_id is None or (r.get("app") or {}).get("id") == app_id)
    ]
    matching_statuses = [s for s in statuses if s["context"] == context] if app_id is None else []
    return bool(matching_runs or matching_statuses) and (
        all(r["status"] == "completed" and r["conclusion"] in PASSING for r in matching_runs)
        and all(s["state"] == "success" for s in matching_statuses)
    )


def checks_passed(required, runs: list[dict], statuses: list[dict]) -> bool:
    return all(check_passed(context, app_id, runs, statuses) for context, app_id in required)


def ensure_label(repo: str, live: bool) -> None:
    names = {label["name"] for page in gh_pages(f"repos/{repo}/labels?per_page=100") for label in page}
    if OPT_OUT_LABEL not in names:
        write(
            live,
            f"create label {OPT_OUT_LABEL} in {repo}",
            "api", "-X", "POST", f"repos/{repo}/labels",
            "-f", f"name={OPT_OUT_LABEL}",
            "-f", "color=d93f0b",
            "-f", "description=The Dependabot merge job leaves this PR for a person",
        )


def approve(repo: str, n: int, sha: str, live: bool) -> None:
    write(
        live,
        f"approve {repo}#{n} at {sha[:10]}",
        "api", "-X", "POST", f"repos/{repo}/pulls/{n}/reviews",
        "-f", f"commit_id={sha}", "-f", "event=APPROVE",
    )


def pr_events(repo: str, n: int) -> list[dict]:
    return [e for page in gh_pages(f"repos/{repo}/issues/{n}/events?per_page=100") for e in page]


def base_unchanged(repo: str, n: int, branch: str) -> bool:
    """Read the PR's base and its events again, just before a write, and log
    the skip when the base changed since the job checked it. GitHub's approve
    and merge calls pin the head commit but not the base, so a change between
    this read and the write is not caught."""
    base = gh_json("api", f"repos/{repo}/pulls/{n}")["base"]["ref"]
    reason = (
        f"base changed to {base}"
        if base != branch
        else BASE_CHANGED
        if any(e["event"] in BASE_CHANGES for e in pr_events(repo, n))
        else None
    )
    if reason:
        log(f"{repo}#{n} skip: {reason}")
    return reason is None


def commit_checks(repo: str, sha: str) -> tuple[list[dict], list[dict]]:
    """The check runs and commit statuses reported on one commit."""
    runs = [
        r
        for page in gh_pages(f"repos/{repo}/commits/{sha}/check-runs?per_page=100")
        for r in page["check_runs"]
    ]
    statuses = [
        s for page in gh_pages(f"repos/{repo}/commits/{sha}/status?per_page=100") for s in page["statuses"]
    ]
    return runs, statuses


def handle_pr(repo: str, n: int, branch: str, required, policy: Policy, live: bool) -> None:
    # Read now, not from the repository's PR list: a PR closed, a label added,
    # or a base changed while the job worked through earlier PRs counts.
    pr = gh_json("api", f"repos/{repo}/pulls/{n}")
    if pr["state"] != "open":
        log(f"{repo}#{n} skip: {pr['state']} since the PR list was read")
        return
    if pr["base"]["ref"] != branch:
        log(f"{repo}#{n} skip: base changed to {pr['base']['ref']}")
        return
    sha = pr["head"]["sha"]
    commits = [c for page in gh_pages(f"repos/{repo}/pulls/{n}/commits?per_page=100") for c in page]
    reviews = [r for page in gh_pages(f"repos/{repo}/pulls/{n}/reviews?per_page=100") for r in page]
    ref = urllib.parse.quote(f"refs/heads/{pr['head']['ref']}", safe="/")
    activity = [
        a
        for page in gh_pages(f"repos/{repo}/activity?ref={ref}&per_page=100")
        for a in page
    ]
    reason = skip_reason(pr, commits, activity, pr_events(repo, n), policy)
    if reason:
        log(f"{repo}#{n} skip: {reason}")
        return
    # GitHub may count a required check reported on the PR's test merge commit
    # rather than on its head. The job reads the head's checks only, so it
    # leaves such a PR for a person.
    merge_sha = pr.get("merge_commit_sha")
    if merge_sha and merge_sha != sha:
        merge_runs, merge_statuses = commit_checks(repo, merge_sha)
        reported = {r["name"] for r in merge_runs} | {s["context"] for s in merge_statuses}
        if reported & {context for context, _ in required}:
            log(f"{repo}#{n} skip: a required check reports on the test merge commit")
            return
    runs, statuses = commit_checks(repo, sha)
    # Approve and merge only once the checks pass, with the base read again
    # just before each write; a later hourly run looks at a PR still waiting.
    if not checks_passed(required, runs, statuses):
        log(f"{repo}#{n} skip: required checks not all passed yet")
        return
    # An approved PR gets the merge again: it may have failed on the run that
    # approved it.
    approved = approved_at(reviews, sha)
    log(f"{repo}#{n} act: required checks passed" + (", already approved" if approved else ""))
    if not approved:
        if not base_unchanged(repo, n, branch):
            return
        approve(repo, n, sha, live)
    if not base_unchanged(repo, n, branch):
        # The approval call pins the head, not the base, so a base change
        # just after the last read leaves the App's approval in place.
        if not approved and live:
            log(f"  the App's approval at {sha[:10]} stays on the PR")
        return
    write(
        live,
        f"squash-merge {repo}#{n} at {sha[:10]}",
        "api", "-X", "PUT", f"repos/{repo}/pulls/{n}/merge",
        "-f", f"sha={sha}", "-f", "merge_method=squash",
    )


def repo_skip_reason(info: dict, rules: list[dict], required) -> str | None:
    """Why the job leaves a whole repository alone, or None."""
    pr_rules = [r["parameters"] for r in rules if r["type"] == "pull_request"]
    if not required:
        return f"no required status checks on {info['default_branch']}"
    # The job never updates a branch, so a merge would fail after the approval.
    if any(
        r["parameters"].get("strict_required_status_checks_policy")
        for r in rules
        if r["type"] == "required_status_checks"
    ):
        return "branches must be up to date before merging"
    if any(r["type"] == "merge_queue" for r in rules):
        return "merge queue"
    # Otherwise the App's approval would still count after someone else pushed.
    # An approval required by classic branch protection is not in the rules,
    # so a repository needs its approval rule in a ruleset.
    approval_rules = [p for p in pr_rules if p["required_approving_review_count"] >= 1]
    if not approval_rules:
        return "no ruleset requires an approval"
    if not all(p["dismiss_stale_reviews_on_push"] or p["require_last_push_approval"] for p in approval_rules):
        return "an approval rule neither dismisses stale approvals nor requires approval of the last push"
    # Otherwise an approved PR could never merge.
    if info.get("allow_squash_merge") is False or any(
        "squash" not in p.get("allowed_merge_methods", ["squash"]) for p in pr_rules
    ):
        return "squash merging is not allowed"
    return None


def handle_repo(repo: str, policy: Policy, live: bool) -> bool:
    """Act on one repository's Dependabot PRs; False when any of them failed."""
    info = gh_json("api", f"repos/{repo}")
    branch = info["default_branch"]
    rules = [r for page in gh_pages(f"repos/{repo}/rules/branches/{branch}?per_page=100") for r in page]
    required = required_checks(rules)
    reason = repo_skip_reason(info, rules, required)
    if reason:
        log(f"{repo} skip: {reason}")
        return True
    if "allow_squash_merge" not in info:
        log(f"{repo}: this token cannot read whether squash merging is allowed; not checked")
    ensure_label(repo, live)
    prs = [
        pr
        for page in gh_pages(f"repos/{repo}/pulls?state=open&base={branch}&per_page=100")
        for pr in page
        if (pr.get("user") or {}).get("login") == DEPENDABOT
    ]
    log(f"{repo}: {len(prs)} open Dependabot PRs, {len(required)} required checks")
    ok = True
    for pr in prs:
        try:
            handle_pr(repo, pr["number"], branch, required, policy, live)
        except Exception as e:  # noqa: BLE001 — one PR's failure must not stop the others
            log(f"::error::{repo}#{pr['number']}: {e}")
            ok = False
    return ok


def installation_repos() -> list[str]:
    return [
        r["full_name"]
        for page in gh_pages("installation/repositories?per_page=100")
        for r in page["repositories"]
        if not r["archived"]
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", action="append", help="owner/name; default: the App's repositories")
    parser.add_argument("--policy", type=Path, default=POLICY_PATH)
    parser.add_argument("--live", action="store_true", help="write; without it, log only")
    args = parser.parse_args(argv)
    policy = load_policy(args.policy.read_text(encoding="utf-8"))
    log(f"mode: {'live' if args.live else 'dry run (no writes)'}")

    def guarded(repo: str) -> bool:
        try:
            return handle_repo(repo, policy, args.live)
        except Exception as e:  # noqa: BLE001 — one repo's failure must not stop the others
            log(f"::error::{repo}: {e}")
            return False

    results = [guarded(repo) for repo in args.repo or installation_repos()]
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("### Dependabot merge\n\n```\n" + "\n".join(log_lines) + "\n```\n")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
