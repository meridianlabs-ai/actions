"""Tests for what the reusable release workflows release on a normal run.

Release Please releases every merged pull request into its target branch
that carries the `autorelease: pending` label, whoever opened it and from
wherever. release-please-python.yml and release-please-vscode.yml therefore
run two checks from .github/scripts/release-pr-provenance.sh, which they
fetch from their own commit:

- Pending release PRs, before Release Please: every such pull request must
  be one the Release Please App opened into the target branch from this
  repository's release-please--branches--<branch> branch, or the job fails
  and nothing is released. The cases mirror the publish-tag path's
  (test_vscode_release_workflow.py), which uses the same is_release_pr.
- Created release, after it: the release's tag must be a plain release tag
  (nothing Slack mrkdwn reads) and its commit the merge commit of a pull
  request the first check passed. The job's release_created and tag_name
  outputs, and the Python workflow's approval ping, come only from this step.

The steps are lifted from the YAML and run under bash with stand-ins for gh
and curl on PATH. Run with `python3 -m pytest` from the repo root (needs
pytest, PyYAML and jq; `.github/workflows/tests.yml` does the same in CI).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = {kind: ROOT / ".github" / "workflows" / f"release-please-{kind}.yml" for kind in ("python", "vscode")}
CHECKS = ROOT / ".github" / "scripts" / "release-pr-provenance.sh"
CHECKS_DIR = "_meridian_release_checks"
SOURCE = f". {CHECKS_DIR}/.github/scripts/release-pr-provenance.sh"

FETCH = "Fetch release PR checks"
PENDING = "Pending release PRs"
CREATED = "Created release"
RENAME = "Rename the breaking changes heading"
NOTIFY = "Notify Slack — release awaiting publish approval"

APP = "meridian-release-bot[bot]"
REPO = "meridianlabs-ai/inspect_scout"
BRANCH = "main"
MERGE_SHA = "a" * 40
OTHER_SHA = "b" * 40
LABEL = "autorelease: pending"
PULLS = f"pulls?state=closed&base={BRANCH}&sort=updated&direction=desc&per_page=100"

FAKE_GH = f'''#!{sys.executable}
"""Stand-in for `gh api --paginate PATH --jq FILTER`. $FAKE_API maps a path under repos/$GH_REPO/ to a list
of pages; FILTER is applied to each page with jq, as gh does. A path it doesn't hold fails like gh."""
import json, os, subprocess, sys

args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
repo = "repos/" + os.environ["GH_REPO"] + "/"
if args[:2] != ["api", "--paginate"] or not args[2].startswith(repo) or args[3:4] != ["--jq"] or len(args) != 5:
    sys.exit("unexpected gh call: " + " ".join(args))
pages = json.loads(os.environ["FAKE_API"]).get(args[2][len(repo):])
if pages is None:
    print(json.dumps({{"message": "Not Found", "status": "404"}}))
    sys.exit("gh: Not Found (HTTP 404)")
for page in pages:
    r = subprocess.run(["jq", "-r", args[4]], input=json.dumps(page), text=True)
    if r.returncode:
        sys.exit(r.returncode)
'''

FAKE_CURL = f'''#!{sys.executable}
"""Stand-in for curl: records the --data payload in $FAKE_CURL_LOG."""
import os, sys

args = sys.argv[1:]
with open(os.environ["FAKE_CURL_LOG"], "w") as log:
    log.write(args[args.index("--data") + 1])
'''


def steps(kind: str) -> list[dict]:
    return yaml.safe_load(WORKFLOWS[kind].read_text())["jobs"]["release-please"]["steps"]


def step(kind: str, name: str) -> dict:
    return next(s for s in steps(kind) if s.get("name") == name)


def names(kind: str) -> list[str]:
    return [s.get("id") or s.get("name") for s in steps(kind)]


def run_bash(script: str, *, cwd: Path, env: dict) -> subprocess.CompletedProcess:
    # GitHub runs `run:` scripts with `bash --noprofile --norc -eo pipefail`.
    return subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script], cwd=cwd, env={**os.environ, **env}, text=True, capture_output=True, check=False)


def read_outputs(path: Path) -> dict[str, str]:
    """Parse a GITHUB_OUTPUT file written with heredoc delimiters."""
    outputs: dict[str, str] = {}
    lines = path.read_text().splitlines()
    i = 0
    while i < len(lines):
        m = re.fullmatch(r"([\w-]+)<<(\S+)", lines[i])
        assert m, f"output not written with a heredoc delimiter: {lines[i]!r}"
        end = lines.index(m.group(2), i + 1)
        outputs[m.group(1)] = "\n".join(lines[i + 1 : end])
        i = end + 1
    return outputs


@dataclass
class Run:
    result: subprocess.CompletedProcess
    outputs: dict[str, str]
    gh_calls: list[list[str]]
    posted: str | None = None


def workspace(tmp_path: Path) -> dict:
    """The job's workspace: the checks where the fetch step checks them out, stand-ins on PATH."""
    dest = tmp_path / CHECKS_DIR / CHECKS.relative_to(ROOT)
    dest.parent.mkdir(parents=True)
    shutil.copy(CHECKS, dest)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("gh", FAKE_GH), ("curl", FAKE_CURL)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    for name in ("output", "gh.log"):
        (tmp_path / name).touch()
    return {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "FAKE_GH_LOG": str(tmp_path / "gh.log"),
        "FAKE_CURL_LOG": str(tmp_path / "curl.log"),
    }


def collect(tmp_path: Path, result: subprocess.CompletedProcess) -> Run:
    log = tmp_path / "curl.log"
    return Run(result, read_outputs(tmp_path / "output"), [json.loads(line) for line in (tmp_path / "gh.log").read_text().splitlines()], log.read_text() if log.exists() else None)


# --- Pending release PRs: before Release Please ---------------------------------------------------


def pull(number: int = 250, *, branch: str = BRANCH, merged: bool = True, labels: tuple[str, ...] = (LABEL,), **fields) -> dict:
    """A closed pull request as the REST pulls list returns it; by default the App's merged release PR."""
    return {
        "number": number,
        "user": {"login": APP},
        "merged_at": "2026-12-01T20:00:00Z" if merged else None,
        "merge_commit_sha": MERGE_SHA,
        "labels": [{"name": name} for name in labels],
        "base": {"ref": branch},
        "head": {"ref": f"release-please--branches--{branch}", "repo": {"full_name": REPO}},
        **fields,
    }


def run_pending(tmp_path: Path, pages: list | None, *, kind: str = "python", branch: str = BRANCH) -> Run:
    """Run the Pending release PRs step; `pages` are the pages of the closed pull requests into `branch` (None: the lookup fails)."""
    path = f"pulls?state=closed&base={branch}&sort=updated&direction=desc&per_page=100"
    env = {
        **workspace(tmp_path),
        "LANG": "en_US.UTF-8",
        "LC_ALL": step(kind, PENDING)["env"]["LC_ALL"],
        "RELEASE_BRANCH": branch,
        "RELEASE_AUTHOR": APP,
        "GH_REPO": REPO,
        "FAKE_API": json.dumps({} if pages is None else {path: pages}),
    }
    return collect(tmp_path, run_bash(step(kind, PENDING)["run"], cwd=tmp_path, env=env))


def refused(run: Run, error: str) -> None:
    assert run.result.returncode == 1, run.result.stdout + run.result.stderr
    assert f"::error::{error}" in run.result.stdout
    assert run.outputs == {}


@pytest.mark.parametrize("kind", ["python", "vscode"])
def test_no_pending_pull_request_passes_with_no_merge_commits(tmp_path, kind):
    # The usual run: a push to main while the release PR is still open.
    run = run_pending(tmp_path, [[pull(12, labels=()), pull(13, merged=False)], []], kind=kind)
    assert run.result.returncode == 0, run.result.stdout + run.result.stderr
    assert run.outputs == {"merge_commits": ""}
    assert run.gh_calls == [["api", "--paginate", f"repos/{REPO}/{PULLS}", "--jq", run.gh_calls[0][4]]]


@pytest.mark.parametrize("hotfix", [False, True], ids=["main", "hotfix"])
@pytest.mark.parametrize("suffix", ["", "--components--inspect-scout", "--groups--python"], ids=["plain", "component", "group"])
def test_the_apps_release_pr_passes_and_its_merge_commit_is_output(tmp_path, hotfix, suffix):
    branch = "hotfix/1.4.x" if hotfix else BRANCH
    pr = pull(branch=branch, head={"ref": f"release-please--branches--{branch}{suffix}", "repo": {"full_name": REPO}})
    run = run_pending(tmp_path, [[pull(12, labels=(), branch=branch)], [pr]], branch=branch)
    assert run.result.returncode == 0, run.result.stdout + run.result.stderr
    assert run.outputs == {"merge_commits": MERGE_SHA}


def test_every_release_pr_found_is_output(tmp_path):
    run = run_pending(tmp_path, [[pull(250), pull(251, merge_commit_sha=OTHER_SHA)]])
    assert run.result.returncode == 0, run.result.stdout + run.result.stderr
    assert run.outputs == {"merge_commits": f"{MERGE_SHA} {OTHER_SHA}"}


NOT_RELEASE_PRS = {
    "fork": {"head": {"ref": f"release-please--branches--{BRANCH}", "repo": {"full_name": "someone/fork"}}},
    "deleted-fork": {"head": {"ref": f"release-please--branches--{BRANCH}", "repo": None}},
    "opened-by-a-person": {"user": {"login": "someone"}},
    "opened-by-another-app": {"user": {"login": "other-app[bot]"}},
    "no-user": {"user": None},
    "other-branch": {"head": {"ref": "release-please--branches--other", "repo": {"full_name": REPO}}},
    "prefix-only": {"head": {"ref": f"release-please--branches--{BRANCH}x", "repo": {"full_name": REPO}}},
    "other-suffix": {"head": {"ref": f"release-please--branches--{BRANCH}--other--x", "repo": {"full_name": REPO}}},
    "feature-branch": {"head": {"ref": "feature/x", "repo": {"full_name": REPO}}},
    "other-base": {"base": {"ref": "other"}},
    "no-merge-commit": {"merge_commit_sha": None},
}


@pytest.mark.parametrize("kind", ["python", "vscode"])
@pytest.mark.parametrize("fields", NOT_RELEASE_PRS.values(), ids=NOT_RELEASE_PRS.keys())
def test_a_pending_pull_request_that_is_not_the_apps_release_pr_fails_the_job(tmp_path, kind, fields):
    run = run_pending(tmp_path, [[pull(77, **fields)]], kind=kind)
    refused(run, f"merged pull request #77 into {BRANCH} is labelled 'autorelease: pending' but is not a release PR the Release Please App opened")


def test_one_bad_pull_request_fails_the_job_even_beside_the_release_pr(tmp_path):
    run = run_pending(tmp_path, [[pull(250)], [pull(77, user={"login": "someone"})]])
    refused(run, f"merged pull request #77 into {BRANCH}")
    assert "#250" not in run.result.stdout


def test_a_failed_lookup_fails_the_job(tmp_path):
    refused(run_pending(tmp_path, None), f"could not list the merged pull requests into {BRANCH}")


@pytest.mark.parametrize("branch", ["main#x", "main?x", "main&base=x", "-x", "../main", "a..b", "a b", "", "maín", "main\n::notice::injected"])
def test_a_release_branch_that_is_not_a_plain_name_is_refused_unprinted(tmp_path, branch):
    run = run_pending(tmp_path, [[pull()]], branch=branch)
    refused(run, "the release branch must be a plain branch name")
    assert run.gh_calls == []
    assert run.result.stdout.strip() == "::error::the release branch must be a plain branch name"


# --- Created release: after Release Please --------------------------------------------------------


def run_created(tmp_path: Path, tag: str, *, sha: str = MERGE_SHA, merge_commits: str = MERGE_SHA, kind: str = "python") -> Run:
    """Run Created release and then, as the job would only if it passed, the Python approval ping with its tag output."""
    env = {**workspace(tmp_path), "LANG": "en_US.UTF-8", "LC_ALL": step(kind, CREATED)["env"]["LC_ALL"], "TAG": tag, "SHA": sha, "MERGE_COMMITS": merge_commits}
    result = run_bash(step(kind, CREATED)["run"], cwd=tmp_path, env=env)
    if result.returncode == 0 and kind == "python":
        notify = {
            **env,
            "SLACK_APPROVALS_WEBHOOK_URL": "https://hooks.slack.invalid/x",
            "APPROVERS": "",
            "MAP_SHA": "",
            "REPO": REPO,
            "TAG": read_outputs(tmp_path / "output")["tag_name"],
            "RUN_URL": f"https://github.com/{REPO}/actions/runs/1",
        }
        result = run_bash(step("python", NOTIFY)["run"], cwd=tmp_path, env=notify)
    return collect(tmp_path, result)


@pytest.mark.parametrize("kind", ["python", "vscode"])
@pytest.mark.parametrize("tag", ["v0.7.2", "0.7.2", "inspect-scout-v0.7.2", "inspect.scout-0.7.2"])
def test_a_plain_tag_on_a_checked_merge_commit_is_output(tmp_path, kind, tag):
    run = run_created(tmp_path, tag, merge_commits=f"{OTHER_SHA} {MERGE_SHA}", kind=kind)
    assert run.result.returncode == 0, run.result.stdout + run.result.stderr
    assert run.outputs == {"release_created": "true", "tag_name": tag}
    if kind == "python":
        assert f"*{REPO}* {tag} release created" in json.loads(run.posted)["text"]


# Tags that carry Slack mrkdwn (mentions, links, bold, italics, strike, code),
# a workflow command on a second line, or a prerelease form no caller uses.
NOT_PLAIN_TAGS = [
    "v1.2.3 <!channel>",
    "<!here>-v1.2.3",
    "<https://example.com|x>-v1.2.3",
    "v1.2.3|x",
    "*bold*-v1.2.3",
    "a_b_-v1.2.3",
    "~x~-v1.2.3",
    "`x`-v1.2.3",
    "&lt;-v1.2.3",
    "@x-v1.2.3",
    "v1.2.3\n::notice::injected",
    "v1.2.3\n",
    "v1.2.3-rc.1",
    "",
]


@pytest.mark.parametrize("kind", ["python", "vscode"])
@pytest.mark.parametrize("tag", NOT_PLAIN_TAGS)
def test_a_tag_that_is_not_plain_is_neither_output_posted_nor_printed(tmp_path, kind, tag):
    run = run_created(tmp_path, tag, kind=kind)
    refused(run, "Release Please created a release whose tag is not a plain release tag such as v1.2.3")
    assert run.posted is None
    assert run.result.stdout.strip() == "::error::Release Please created a release whose tag is not a plain release tag such as v1.2.3"


@pytest.mark.parametrize("sha, merge_commits", [(OTHER_SHA, MERGE_SHA), (MERGE_SHA, ""), ("", ""), ("", MERGE_SHA), (MERGE_SHA[:39], MERGE_SHA), (MERGE_SHA[:20], MERGE_SHA)], ids=["unchecked", "none-checked", "no-sha", "no-sha-some-checked", "short", "prefix"])
def test_a_release_of_a_commit_the_check_did_not_pass_is_not_output(tmp_path, sha, merge_commits):
    # A pull request labelled between the check and Release Please's own lookup is released, but not handed on.
    run = run_created(tmp_path, "v0.7.2", sha=sha, merge_commits=merge_commits)
    refused(run, "Release Please released a commit that is not the merge commit of a release PR checked before it ran")
    assert run.posted is None


# --- Wiring ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["python", "vscode"])
def test_checks_come_from_this_workflows_own_commit(kind):
    s = step(kind, FETCH)
    assert s["uses"].startswith("actions/checkout@")
    assert s["with"] == {
        "repository": "${{ job.workflow_repository }}",
        "ref": "${{ job.workflow_sha }}",
        "persist-credentials": False,
        "sparse-checkout": ".github/scripts/release-pr-provenance.sh",
        "sparse-checkout-cone-mode": False,
        "path": CHECKS_DIR,
    }
    assert "if" not in s and "continue-on-error" not in s


@pytest.mark.parametrize("kind", ["python", "vscode"])
def test_pending_release_prs_are_checked_before_release_please_on_its_target_branch(kind):
    s = step(kind, PENDING)
    release = next(st for st in steps(kind) if st.get("id") == "release")
    assert s["id"] == "release-prs"
    assert "if" not in s and "continue-on-error" not in s
    assert s["env"] == {
        "RELEASE_BRANCH": release["with"]["target-branch"],
        "RELEASE_AUTHOR": "${{ steps.app-token.outputs.app-slug }}[bot]",
        "GH_TOKEN": "${{ github.token }}",
        "GH_REPO": "${{ github.repository }}",
        "LC_ALL": "C",
    }
    assert s["run"] == f"{SOURCE}\ncheck_pending_release_prs\n"
    order = names(kind)
    assert order.index("app-token") < order.index(FETCH) < order.index("release-prs") == order.index("release") - 1
    if kind == "vscode":
        assert order.index("branch") < order.index(FETCH)


def test_both_workflows_run_the_same_created_release_step_after_the_rename():
    assert step("python", CREATED) == step("vscode", CREATED)
    s = step("python", CREATED)
    assert s["id"] == "created"
    assert s["if"] == "${{ steps.release.outputs.release_created == 'true' }}"
    assert "continue-on-error" not in s
    assert s["env"] == {
        "TAG": "${{ steps.release.outputs.tag_name }}",
        "SHA": "${{ steps.release.outputs.sha }}",
        "MERGE_COMMITS": "${{ steps.release-prs.outputs.merge_commits }}",
        "LC_ALL": "C",
    }
    assert s["run"] == f"{SOURCE}\ncheck_created_release\n"
    for kind in WORKFLOWS:
        order = names(kind)
        assert order.index(RENAME) + 1 == order.index("created"), kind


def test_python_outputs_and_ping_take_the_tag_from_the_checked_step():
    outputs = yaml.safe_load(WORKFLOWS["python"].read_text())["jobs"]["release-please"]["outputs"]
    assert outputs["release_created"] == "${{ steps.created.outputs.release_created }}"
    assert outputs["tag_name"] == "${{ steps.created.outputs.tag_name }}"
    assert step("python", NOTIFY)["env"]["TAG"] == "${{ steps.created.outputs.tag_name }}"
    order = names("python")
    assert order.index("created") < order.index(NOTIFY)


def test_vscode_normal_run_outputs_come_from_the_checked_step():
    outputs = yaml.safe_load(WORKFLOWS["vscode"].read_text())["jobs"]["release-please"]["outputs"]
    assert outputs["release_created"] == "${{ steps.existing.outputs.release_created || steps.created.outputs.release_created }}"
    assert outputs["tag_name"] == "${{ steps.existing.outputs.tag_name || steps.created.outputs.tag_name }}"


def test_publish_tag_uses_the_same_release_pr_check():
    run = step("vscode", "Existing release tag")["run"]
    assert SOURCE in run
    assert "is_release_pr " in run and "$RELEASE_PR_FIELDS" in run
    assert 'prefix="release-please--branches--' not in run
