"""Tests for what the reusable release workflows release on a normal run.

Release Please considers up to 200 merged pull requests into the target
branch, most recently updated first. It selects pending ones it can parse
without checking the author or head repository. release-please-python.yml and release-please-vscode.yml therefore
run two checks from .github/scripts/release-pr-provenance.sh, which they
fetch from their own commit:

- Pending release PRs, before Release Please: the release config must hold
  one root package and the default label, and the merged pull requests into
  the target branch with that label, read from every pull request in the
  repository oldest first and counted once each, must be at most one, opened by the Release Please App from this repository's
  release-please--branches--<branch> branch, or the job fails before Release
  Please runs. The cases mirror the publish-tag path's
  (test_vscode_release_workflow.py), which uses the same is_release_pr.
- Created release, after it: Release Please must have created one release,
  of the root package, and the check reads it from the API by its id. The
  release must be published, immutable and the App's, its tag a plain
  release tag (nothing Slack mrkdwn reads) that points at the release's
  commit, and that commit the merge commit of the release PR Release Please
  names, which must be the App's release PR. The
  job's release_created and tag_name outputs, and the Python workflow's
  approval ping, come only from this step.

The steps are lifted from the YAML and run under bash with stand-ins for gh
and curl on PATH. Run with `python3 -m pytest` from the repo root (needs
pytest, PyYAML and jq; `.github/workflows/tests.yml` does the same in CI).
"""

from __future__ import annotations

import base64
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
CONFIG_FILE = ".release-please-config.json"
RELEASE_ID = "4242"
RELEASE_PR = 250
HOTFIX = "hotfix/1.4.x"


# Every pull request, oldest first: one created, closed, reopened or retargeted during the read moves no other one to
# another page. The branch is filtered in the check.
PULLS_QUERY = "pulls?state=all&sort=created&direction=asc&per_page=100"


FAKE_GH = f'''#!{sys.executable}
"""Stand-in for `gh api [--paginate] PATH --jq FILTER`. $FAKE_API maps a path under repos/$GH_REPO/ to its JSON
body, or with --paginate to a list of pages; FILTER is applied with jq, to each page in turn. A page "FAIL" fails
the call after the pages before it were printed; a body {{"FAIL_AFTER": body}} prints body and then fails; a body
{{"FAIL_TIMES": n, "BODY": body}} fails the first n identical calls and then answers with body. A path it doesn't
hold fails like gh: the error JSON on stdout, and on stderr an error that names the path, as gh's does for a missing
ref. Each call is logged to $FAKE_GH_LOG."""
import json, os, subprocess, sys

args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"]) as log:
    earlier = sum(1 for line in log if json.loads(line) == args)
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
paginate = args[1:2] == ["--paginate"]
if paginate:
    del args[1]
repo = "repos/" + os.environ["GH_REPO"] + "/"
if args[:1] != ["api"] or not args[1].startswith(repo) or args[2:3] != ["--jq"] or len(args) != 4:
    sys.exit("unexpected gh call: " + " ".join(sys.argv[1:]))
body = json.loads(os.environ["FAKE_API"]).get(args[1][len(repo):])
if body is None:
    print(json.dumps({{"message": "Not Found", "status": "404"}}))
    sys.exit("gh: No commit found for " + args[1] + " (HTTP 404)")
if isinstance(body, dict) and "FAIL_TIMES" in body:
    if earlier < body["FAIL_TIMES"]:
        sys.exit("gh: Bad Gateway (HTTP 502)")
    body = body["BODY"]
fail_after = isinstance(body, dict) and "FAIL_AFTER" in body
if fail_after:
    body = body["FAIL_AFTER"]
for page in body if paginate else [body]:
    if page == "FAIL":
        sys.exit("gh: Bad Gateway (HTTP 502)")
    r = subprocess.run(["jq", "-r", args[3]], input=json.dumps(page), text=True)
    if r.returncode:
        sys.exit(r.returncode)
if fail_after:
    sys.exit("gh: Bad Gateway (HTTP 502)")
'''

FAKE_SLEEP = f'''#!{sys.executable}
"""Stand-in for sleep: records each delay in $FAKE_SLEEP_LOG and returns at once."""
import os, sys

with open(os.environ["FAKE_SLEEP_LOG"], "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
'''

FAKE_CURL = f'''#!{sys.executable}
"""Stand-in for curl: records the --data payload in $FAKE_CURL_LOG, and fails on a second post."""
import os, sys

args = sys.argv[1:]
with open(os.environ["FAKE_CURL_LOG"], "x") as log:
    log.write(args[args.index("--data") + 1])
'''


def steps(kind: str) -> list[dict]:
    return yaml.safe_load(WORKFLOWS[kind].read_text())["jobs"]["release-please"]["steps"]


def step(kind: str, name: str) -> dict:
    return next(s for s in steps(kind) if s.get("name") == name)


def names(kind: str) -> list[str]:
    return [s.get("id") or s.get("name") for s in steps(kind)]


def run_bash(script: str, *, cwd: Path, env: dict) -> subprocess.CompletedProcess:
    # A step that names no shell, as these don't, runs under `bash -e`: without pipefail.
    return subprocess.run(["bash", "-e", "-c", script], cwd=cwd, env={**os.environ, **env}, text=True, capture_output=True, check=False)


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
    ping: subprocess.CompletedProcess | None = None
    sleeps: list[str] | None = None

    @property
    def log(self) -> str:
        """Everything the steps printed, on either stream."""
        return "".join(r.stdout + r.stderr for r in (self.result, self.ping) if r is not None)


def workspace(tmp_path: Path, api: dict) -> dict:
    """The job's workspace: the checks where the fetch step checks them out, stand-ins on PATH."""
    dest = tmp_path / CHECKS_DIR / CHECKS.relative_to(ROOT)
    dest.parent.mkdir(parents=True)
    shutil.copy(CHECKS, dest)
    git = ["git", "-C", str(tmp_path / CHECKS_DIR), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "checks"]):
        subprocess.run(git + args, check=True)
    checks_sha = subprocess.run(git + ["rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("gh", FAKE_GH), ("curl", FAKE_CURL), ("sleep", FAKE_SLEEP)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    for name in ("output", "gh.log", "sleep.log"):
        (tmp_path / name).touch()
    return {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        # A runner locale in which bash's [A-Za-z] ranges also match non-ASCII letters; the steps' LC_ALL wins.
        "LANG": "en_US.UTF-8",
        "LC_ALL": "C",
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "FAKE_GH_LOG": str(tmp_path / "gh.log"),
        "FAKE_CURL_LOG": str(tmp_path / "curl.log"),
        "FAKE_SLEEP_LOG": str(tmp_path / "sleep.log"),
        "GITHUB_SERVER_URL": "https://github.com",
        "FAKE_API": json.dumps(api),
        "RELEASE_AUTHOR": APP,
        "GH_REPO": REPO,
        # job.workflow_sha: the commit the fetch step checked out.
        "CHECKS_SHA": checks_sha,
    }


def collect(tmp_path: Path, result: subprocess.CompletedProcess, ping: subprocess.CompletedProcess | None = None) -> Run:
    log = tmp_path / "curl.log"
    gh_calls = [json.loads(line) for line in (tmp_path / "gh.log").read_text().splitlines()]
    return Run(result, read_outputs(tmp_path / "output"), gh_calls, log.read_text() if log.exists() else None, ping, (tmp_path / "sleep.log").read_text().split())


def refused(run: Run, error: str) -> None:
    assert run.result.returncode == 1, run.log
    assert f"::error::{error}" in run.result.stdout
    assert run.outputs == {}
    assert run.ping is None and run.posted is None


def release_pr(number: int = RELEASE_PR, *, branch: str = BRANCH, merged: bool = True, labels: tuple[str, ...] = (LABEL,), **fields) -> dict:
    """A pull request as the REST pulls lists return it; by default the App's merged release PR."""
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


def config(**fields) -> dict:
    """The release config file as the contents API returns it: base64 with line breaks, as GitHub sends it."""
    text = json.dumps({"release-type": "python", "packages": {".": {"include-component-in-tag": False}}, **fields})
    encoded = base64.b64encode(text.encode()).decode()
    return {"content": "\n".join(encoded[i : i + 60] for i in range(0, len(encoded), 60)) + "\n", "encoding": "base64"}


# --- Pending release PRs: before Release Please ---------------------------------------------------


def run_pending(tmp_path: Path, pages: list | None, *, kind: str = "python", branch: str = BRANCH, config_file: str = CONFIG_FILE, cfg: dict | None = None, **env_overrides: str) -> Run:
    """Run the Pending release PRs step; `pages` are the pages of the repository's pull requests (None: the lookup fails)."""
    api: dict = {f"contents/{config_file}?ref={branch}": config() if cfg is None else cfg}
    if pages is not None:
        api[PULLS_QUERY] = pages
    env = {**workspace(tmp_path, api), "LC_ALL": step(kind, PENDING)["env"]["LC_ALL"], "RELEASE_BRANCH": branch, "CONFIG_FILE": config_file, **env_overrides}
    return collect(tmp_path, run_bash(step(kind, PENDING)["run"], cwd=tmp_path, env=env))


@pytest.mark.parametrize("kind", ["python", "vscode"])
def test_no_pending_pull_request_passes(tmp_path, kind):
    # The usual run: a push to main while the release PR is still open. Pull requests that are not merged, or that
    # carry only a case variant of the label (Release Please matches labels by exact name), are not released, so
    # they pass whoever opened them.
    someone = {"user": {"login": "someone"}}
    pages = [[release_pr(12, labels=()), release_pr(13, merged=False, **someone)], [release_pr(14, labels=("Autorelease: Pending",), **someone)], []]
    run = run_pending(tmp_path, pages, kind=kind)
    assert run.result.returncode == 0, run.log
    assert run.outputs == {}
    assert [call[:3] for call in run.gh_calls] == [
        ["api", f"repos/{REPO}/contents/{CONFIG_FILE}?ref={BRANCH}", "--jq"],
        ["api", "--paginate", f"repos/{REPO}/{PULLS_QUERY}"],
    ]


@pytest.mark.parametrize("hotfix", [False, True], ids=["main", "hotfix"])
@pytest.mark.parametrize("suffix", ["", "--components--inspect-scout", "--groups--python"], ids=["plain", "component", "group"])
def test_the_apps_release_pr_passes(tmp_path, hotfix, suffix):
    branch = HOTFIX if hotfix else BRANCH
    pr = release_pr(branch=branch, head={"ref": f"release-please--branches--{branch}{suffix}", "repo": {"full_name": REPO}})
    run = run_pending(tmp_path, [[release_pr(12, labels=(), branch=branch)], [pr]], branch=branch)
    assert run.result.returncode == 0, run.log


def test_the_label_is_matched_by_exact_name_among_others(tmp_path):
    # Release Please needs all its labels on the pull request, by exact name.
    run = run_pending(tmp_path, [[release_pr(77, labels=("autorelease: pending2",), user={"login": "someone"}), release_pr(78, labels=("autorelease:pending",), user={"login": "someone"})]])
    assert run.result.returncode == 0, run.log
    run = run_pending(tmp_path / "second", [[release_pr(77, labels=("documentation", LABEL), user={"login": "someone"})]])
    refused(run, f"merged pull request #77 into {BRANCH} is labelled '{LABEL}'")


NOT_RELEASE_PRS = {
    "fork": {"head": {"ref": f"release-please--branches--{BRANCH}", "repo": {"full_name": "someone/fork"}}},
    "deleted-fork": {"head": {"ref": f"release-please--branches--{BRANCH}", "repo": None}},
    "opened-by-a-person": {"user": {"login": "someone"}},
    "opened-by-another-app": {"user": {"login": "other-app[bot]"}},
    "no-user": {"user": None},
    "other-branch": {"head": {"ref": "release-please--branches--other", "repo": {"full_name": REPO}}},
    "prefix-only": {"head": {"ref": f"release-please--branches--{BRANCH}x", "repo": {"full_name": REPO}}},
    "other-suffix": {"head": {"ref": f"release-please--branches--{BRANCH}--other--x", "repo": {"full_name": REPO}}},
    "empty-component": {"head": {"ref": f"release-please--branches--{BRANCH}--components--", "repo": {"full_name": REPO}}},
    "empty-group": {"head": {"ref": f"release-please--branches--{BRANCH}--groups--", "repo": {"full_name": REPO}}},
    "feature-branch": {"head": {"ref": "feature/x", "repo": {"full_name": REPO}}},
    "other-base": {"base": {"ref": "other"}},
    "no-merge-commit": {"merge_commit_sha": None},
    "malformed-merge-commit": {"merge_commit_sha": "A" * 40},
}


# The scan reads pull requests into every branch and keeps those into the target branch, so one into another branch is
# not a release PR into this one that it refuses: it is passed over.
NOT_RELEASE_PRS_INTO_BRANCH = {k: v for k, v in NOT_RELEASE_PRS.items() if k != "other-base"}


@pytest.mark.parametrize("kind", ["python", "vscode"])
@pytest.mark.parametrize("fields", NOT_RELEASE_PRS_INTO_BRANCH.values(), ids=NOT_RELEASE_PRS_INTO_BRANCH.keys())
def test_a_pending_pull_request_that_is_not_the_apps_release_pr_fails_the_job(tmp_path, kind, fields):
    run = run_pending(tmp_path, [[release_pr(77, **fields)]], kind=kind)
    refused(run, f"merged pull request #77 into {BRANCH} is labelled '{LABEL}' but is not a release PR the Release Please App opened")


def test_pending_pull_requests_into_other_branches_are_passed_over(tmp_path):
    # Release Please releases only pull requests merged into the target branch.
    pages = [[release_pr(77, branch="other", user={"login": "someone"}), release_pr(78, branch=HOTFIX)], [release_pr(250)]]
    run = run_pending(tmp_path, pages)
    assert run.result.returncode == 0, run.log


@pytest.mark.parametrize("position", ["oldest", "newest"])
def test_a_pending_pull_request_is_refused_on_any_page(tmp_path, position):
    # Release Please considers the 200 most recently updated merges; the scan reads them all, so an older one is
    # refused too.
    ordinary = [release_pr(n, labels=()) for n in range(1, 251)]
    bad = release_pr(999, user={"login": "someone"})
    rows = [bad, *ordinary] if position == "oldest" else [*ordinary, bad]
    run = run_pending(tmp_path, [rows[i : i + 100] for i in range(0, len(rows), 100)])
    refused(run, f"merged pull request #999 into {BRANCH}")


def test_a_pull_request_read_twice_counts_once(tmp_path):
    # A page boundary can move during the read, so the same pull request can come back on the next page.
    run = run_pending(tmp_path, [[release_pr(12, labels=()), release_pr(250)], [release_pr(250), release_pr(13, labels=())]])
    assert run.result.returncode == 0, run.log
    assert "more than one" not in run.log


def test_a_pull_request_that_changes_while_it_is_read_is_refused(tmp_path):
    run = run_pending(tmp_path, [[release_pr(250)], [release_pr(250, merge_commit_sha=OTHER_SHA)]])
    refused(run, f"merged pull request #250 into {BRANCH} changed while the pull requests were read; run the workflow again")


@pytest.mark.parametrize("order", ["bad-first", "bad-last"])
def test_one_bad_pull_request_fails_the_job_beside_the_release_pr(tmp_path, order):
    bad = release_pr(77, user={"login": "someone"})
    pages = [[bad], [release_pr(250)]] if order == "bad-first" else [[release_pr(250)], [bad]]
    run = run_pending(tmp_path, pages)
    refused(run, f"merged pull request #77 into {BRANCH}")
    assert "#250" not in run.log


def test_two_pending_release_prs_fail_the_job(tmp_path):
    # One root package gets one release a run, but Release Please would release each.
    run = run_pending(tmp_path, [[release_pr(251)], [release_pr(250)]])
    refused(run, f"more than one merged release PR into {BRANCH} is labelled '{LABEL}' (#251 #250); nothing is released until the label is removed from all but one")


def test_every_bad_pull_request_is_named_with_what_to_do(tmp_path):
    run = run_pending(tmp_path, [[release_pr(77, user={"login": "someone"}), release_pr(250), release_pr(78, head={"ref": "feature/x", "repo": {"full_name": REPO}})]])
    refused(run, f"merged pull request #77 into {BRANCH}")
    assert f"::error::merged pull request #78 into {BRANCH}" in run.result.stdout
    assert run.result.stdout.count("nothing is released until the label is removed from it") == 2


@pytest.mark.parametrize("pages", [None, [[release_pr()], "FAIL"], [[release_pr(77, user={"login": "someone"})], "FAIL"]], ids=["no-page", "after-a-good-page", "after-a-bad-page"])
def test_a_failed_lookup_fails_the_job(tmp_path, pages):
    run = run_pending(tmp_path, pages)
    refused(run, f"could not list the merged pull requests into {BRANCH}")
    assert "#77" not in run.log


def test_a_malformed_pull_request_number_is_refused_unprinted(tmp_path):
    run = run_pending(tmp_path, [[release_pr("12x::notice::injected")]])
    refused(run, f"could not read the merged pull requests into {BRANCH}")
    assert "injected" not in run.log


@pytest.mark.parametrize("branch", ["main#x", "main?x", "main&base=x", "-x", "../main", "a..b", "a b", "", "maín", "main\n::notice::injected", "main--components--x", "main--groups--x"])
def test_a_release_branch_that_is_not_a_plain_name_is_refused_unprinted(tmp_path, branch):
    run = run_pending(tmp_path, [[release_pr()]], branch=branch)
    refused(run, "the release branch must be a plain branch name")
    assert run.gh_calls == []
    assert run.log.strip() == "::error::the release branch must be a plain branch name"


@pytest.mark.parametrize("config_file", ["../x.json", "/etc/x.json", "a?ref=x", "a#x", "-x", "", "x\n::notice::injected"])
def test_a_config_file_that_is_not_a_plain_path_is_refused_unprinted(tmp_path, config_file):
    run = run_pending(tmp_path, [[release_pr()]], config_file=config_file)
    refused(run, "the release config file must be a plain path in the repository")
    assert run.gh_calls == []
    assert "injected" not in run.log


@pytest.mark.parametrize(
    "cfg",
    [
        config(label="release: ready"),
        config(label=f"{LABEL},another"),
        config(packages={".": {}, "packages/other": {}}),
        config(packages={"packages/one": {}}),
        config(packages={}),
    ],
    ids=["other-label", "extra-label", "two-packages", "one-package-not-at-root", "no-package"],
)
def test_a_release_config_these_checks_do_not_cover_is_refused(tmp_path, cfg):
    # The label check assumes Release Please's default label, and its outputs describe one root release.
    run = run_pending(tmp_path, [[release_pr()]], cfg=cfg)
    refused(run, "the release config must hold one package, at the root")
    assert "could not read or parse" not in run.log
    assert len(run.gh_calls) == 1


@pytest.mark.parametrize(
    "cfg",
    [
        {"content": base64.b64encode(b"not json").decode()},
        {"message": "Not Found"},
        {"FAIL_AFTER": config()},
    ],
    ids=["not-json", "missing", "fails-after-printing"],
)
def test_a_release_config_that_cannot_be_read_says_so(tmp_path, cfg):
    run = run_pending(tmp_path, [[release_pr()]], cfg=cfg)
    refused(run, f"could not read or parse the release config for {BRANCH}")
    assert "must hold one package" not in run.log
    assert len(run.gh_calls) == 1


@pytest.mark.parametrize("checks_sha", ["", "c" * 40], ids=["empty", "other-commit"])
def test_checks_from_another_commit_are_not_run(tmp_path, checks_sha):
    # An empty job.workflow_sha makes actions/checkout fetch the default branch.
    run = run_pending(tmp_path, [[release_pr(77, user={"login": "someone"})]], CHECKS_SHA=checks_sha)
    refused(run, "checked out ")
    assert f"not the workflow commit '{checks_sha}'" in run.result.stdout
    assert run.gh_calls == []


def test_a_release_config_that_names_the_default_label_passes(tmp_path):
    run = run_pending(tmp_path, [[release_pr()]], cfg=config(label=LABEL))
    assert run.result.returncode == 0, run.log


# --- Created release: after Release Please --------------------------------------------------------


# Release notes as Release Please writes them, with a line that would end a fixed heredoc delimiter.
NOTES = "## [0.7.2](https://github.com/meridianlabs-ai/inspect_scout/compare/v0.7.1...v0.7.2) (2026-12-17)\n\nEOF\n\n### Bug Fixes\n\n* a fix (#249)"


def created_api(tag: str = "v0.7.2", *, author: str = APP, target: str = MERGE_SHA, tagged: str | None = MERGE_SHA, pr: dict | None = None, branch: str = BRANCH, **release) -> dict:
    """The API answers for the Created release step; pass None, or another value, to break one."""
    api: dict = {
        f"releases/{RELEASE_ID}": {
            "id": int(RELEASE_ID),
            "author": {"login": author},
            "target_commitish": target,
            "tag_name": tag,
            "html_url": f"https://github.com/{REPO}/releases/tag/{tag}",
            "body": NOTES,
            "draft": False,
            "immutable": True,
            **release,
        },
        f"pulls/{RELEASE_PR}": release_pr(labels=("autorelease: tagged",), branch=branch) if pr is None else pr,
    }
    if tagged is not None:
        api[f"commits/refs/tags/{tag}"] = {"sha": tagged}
    return api


def run_created(tmp_path: Path, api: dict, *, kind: str = "python", release_id: str = RELEASE_ID, release_pr_number: str = str(RELEASE_PR), paths_released: str = '["."]', branch: str = BRANCH, od: str | None = None) -> Run:
    """Run Created release and then, as the job would only if it passed, the Python approval ping with its tag output.

    `od`, if given, is the body of a stand-in for od on PATH.
    """
    env = {
        **workspace(tmp_path, api),
        "LC_ALL": step(kind, CREATED)["env"]["LC_ALL"],
        "PATHS_RELEASED": paths_released,
        "RELEASE_ID": release_id,
        "RELEASE_PR": release_pr_number,
        "RELEASE_BRANCH": branch,
    }
    if od is not None:
        (tmp_path / "bin" / "od").write_text(od)
        (tmp_path / "bin" / "od").chmod(0o755)
    result = run_bash(step(kind, CREATED)["run"], cwd=tmp_path, env=env)
    ping = None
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
        ping = run_bash(step("python", NOTIFY)["run"], cwd=tmp_path, env=notify)
        assert ping.returncode == 0, ping.stdout + ping.stderr
    return collect(tmp_path, result, ping)


VSCODE_OUTPUTS = {"release_created": "true", "tag_name": "v0.7.2", "sha": MERGE_SHA, "html_url": f"https://github.com/{REPO}/releases/tag/v0.7.2"}


@pytest.mark.parametrize("kind", ["python", "vscode"])
def test_notes_holding_a_nul_are_refused_where_they_are_exported(tmp_path, kind):
    run = run_created(tmp_path, created_api(body="before\u0000after"), kind=kind)
    if kind == "python":
        refused(run, f"the notes of release {RELEASE_ID} hold a NUL character, which a step output cannot carry")
    else:
        # The VS Code workflow exports no notes, so they don't hold up its release.
        assert run.result.returncode == 0, run.log
        assert run.outputs == VSCODE_OUTPUTS


@pytest.mark.parametrize("kind", ["python", "vscode"])
@pytest.mark.parametrize("od", ["#!/bin/sh\nexit 1\n", "#!/bin/sh\necho ' 0a 1b'\n", "#!/bin/sh\necho ' 0a 1b'\nexit 1\n"], ids=["fails", "short", "short-then-fails"])
def test_a_failed_delimiter_read_writes_no_outputs(tmp_path, kind, od):
    # Without pipefail, a pipeline's last command decides its status; the delimiter must still be whole.
    run = run_created(tmp_path, created_api(), kind=kind, od=od)
    if kind == "python":
        refused(run, f"could not make a delimiter for the notes of release {RELEASE_ID}")
    else:
        assert run.result.returncode == 0, run.log
        assert run.outputs == VSCODE_OUTPUTS


@pytest.mark.parametrize("notes", ["notes\n\n", "-n", "-e", "", "\n"], ids=["trailing-blank-lines", "dash-n", "dash-e", "empty", "one-line-break"])
def test_release_notes_are_output_exactly(tmp_path, notes):
    run = run_created(tmp_path, created_api(body=notes))
    assert run.result.returncode == 0, run.log
    assert run.outputs["body"] == notes


@pytest.mark.parametrize("kind", ["python", "vscode"])
@pytest.mark.parametrize("tag", ["v0.7.2", "0.7.2", "inspect-scout-v0.7.2", "inspect-scout-0.7.2"])
def test_a_plain_tag_of_a_release_pr_merge_commit_is_output(tmp_path, kind, tag):
    run = run_created(tmp_path, created_api(tag), kind=kind)
    assert run.result.returncode == 0, run.log
    expected = {"release_created": "true", "tag_name": tag, "sha": MERGE_SHA, "html_url": f"https://github.com/{REPO}/releases/tag/{tag}"}
    assert run.outputs == ({**expected, "body": NOTES} if kind == "python" else expected)
    # The runner reads the outputs of a failed step too, so a write cut short must not end with the flag set.
    assert list(run.outputs) == (["body"] if kind == "python" else []) + ["sha", "html_url", "tag_name", "release_created"]
    assert run.result.stdout == f"Release {tag} at {MERGE_SHA}, merged in #{RELEASE_PR}\n"
    assert [call[1] for call in run.gh_calls] == [f"repos/{REPO}/releases/{RELEASE_ID}", f"repos/{REPO}/commits/refs/tags/{tag}", f"repos/{REPO}/pulls/{RELEASE_PR}"]
    if kind == "python":
        assert f"*{REPO}* {tag} release created" in json.loads(run.posted)["text"]


def test_qualifying_release_is_checked_and_announced_once(tmp_path):
    # The release check verifies the specific PR Release Please reports.
    assert run_pending(tmp_path / "before", [[]]).result.returncode == 0
    run = run_created(tmp_path / "after", created_api())
    assert run.result.returncode == 0, run.log
    assert run.outputs["release_created"] == "true"
    assert json.loads(run.posted)["text"].count("v0.7.2") == 1


# Tags that carry Slack mrkdwn (mentions, links, bold, italics, strike, code),
# a second line, a prerelease (also one whose version could pass for a
# component), or nothing. Each holds MARK, which must appear nowhere.
MARK = "INJECTED"
NOT_PLAIN_TAGS = [
    f"v1.2.3 <!channel>{MARK}",
    f"<!here>{MARK}-v1.2.3",
    f"<https://example.com|{MARK}>-v1.2.3",
    f"v1.2.3|{MARK}",
    f"*{MARK}*-v1.2.3",
    f"a_{MARK}_-v1.2.3",
    f"~{MARK}~-v1.2.3",
    f"`{MARK}`-v1.2.3",
    f"&lt;{MARK}-v1.2.3",
    f"@{MARK}-v1.2.3",
    f"v1.2.3\n::notice::{MARK}",
    f"v1.2.3-rc.1{MARK}",
    f"{MARK}.x-v1.2.3",
    f"1{MARK}-v1.2.3",
    f"{MARK}é-v1.2.3",
    f"v1.2.3\n{MARK}\n",
    "v1.2.3-rc.1",
    "v1.2.3-2026.12.17",
    "1.2.3-2026.12.17",
    "",
]


@pytest.mark.parametrize("kind", ["python", "vscode"])
@pytest.mark.parametrize("tag", NOT_PLAIN_TAGS)
def test_a_tag_that_is_not_plain_is_neither_output_posted_nor_printed(tmp_path, kind, tag):
    run = run_created(tmp_path, created_api(tag), kind=kind)
    refused(run, "Release Please created a release whose tag is not a plain release tag such as v1.2.3")
    assert run.log.strip() == "::error::Release Please created a release whose tag is not a plain release tag such as v1.2.3"
    assert MARK not in run.log
    # Nothing is looked up by the tag.
    assert [call[1] for call in run.gh_calls] == [f"repos/{REPO}/releases/{RELEASE_ID}"]
    # The tag was read from the API, never from the step's environment.
    assert all(MARK not in v for v in step(kind, CREATED)["env"].values())


@pytest.mark.parametrize("kind", ["python", "vscode"])
def test_a_tag_that_ends_in_a_line_break_is_not_shortened_into_a_plain_one(tmp_path, kind):
    # Its clean spelling resolves to the release's commit; the check must not get that far.
    api = created_api("v1.2.3\n")
    api["commits/refs/tags/v1.2.3"] = {"sha": MERGE_SHA}
    run = run_created(tmp_path, api, kind=kind)
    refused(run, "Release Please created a release whose tag is not a plain release tag such as v1.2.3")
    assert [call[1] for call in run.gh_calls] == [f"repos/{REPO}/releases/{RELEASE_ID}"]


@pytest.mark.parametrize(
    "api, error",
    [
        (created_api(tagged=OTHER_SHA), f"the tag of release {RELEASE_ID} does not point at {MERGE_SHA}"),
        (created_api(tagged=None), f"could not read the commit of the tag of release {RELEASE_ID} after three attempts"),
        ({**created_api(), "commits/refs/tags/v0.7.2": {"FAIL_AFTER": {"sha": MERGE_SHA}}}, f"could not read the commit of the tag of release {RELEASE_ID} after three attempts"),
        ({k: v for k, v in created_api().items() if not k.startswith("pulls/")}, f"could not read release PR #{RELEASE_PR} after three attempts"),
        (created_api(pr={"FAIL_AFTER": release_pr()}), f"could not read release PR #{RELEASE_PR} after three attempts"),
        (created_api(pr=release_pr(merged=False)), f"release {RELEASE_ID} is of {MERGE_SHA}, which is not the merge commit of release PR #{RELEASE_PR}"),
        (created_api(pr=release_pr(user={"login": "someone"})), f"release {RELEASE_ID} is of {MERGE_SHA}, which is not the merge commit of release PR"),
        (created_api(pr=release_pr(head={"ref": f"release-please--branches--{BRANCH}", "repo": {"full_name": "someone/fork"}})), f"release {RELEASE_ID} is of {MERGE_SHA}, which is not the merge commit"),
        (created_api(pr=release_pr(merge_commit_sha=OTHER_SHA)), f"release {RELEASE_ID} is of {MERGE_SHA}, which is not the merge commit"),
        (created_api(pr=release_pr(number=251)), f"release {RELEASE_ID} is of {MERGE_SHA}, which is not the merge commit"),
        (created_api(author="someone"), f"release {RELEASE_ID} was not created by {APP} at a commit"),
        (created_api(target="main"), f"release {RELEASE_ID} was not created by {APP} at a commit"),
        (created_api(draft=True), f"could not confirm that release {RELEASE_ID} is published and immutable"),
        (created_api(immutable=False), f"could not confirm that release {RELEASE_ID} is published and immutable"),
        (created_api(immutable=None), f"could not confirm that release {RELEASE_ID} is published and immutable"),
        ({**created_api(), f"releases/{RELEASE_ID}": {k: v for k, v in created_api()[f"releases/{RELEASE_ID}"].items() if k not in ("draft", "immutable")}}, f"could not confirm that release {RELEASE_ID} is published and immutable"),
        (created_api(html_url=f"https://github.com/{REPO}/releases/tag/untagged-0123"), f"the URL of release {RELEASE_ID} is not that of its tag"),
        (created_api(html_url=f"https://github.com/{REPO}/releases/tag/V0.7.2"), f"the URL of release {RELEASE_ID} is not that of its tag"),
        ({}, f"could not read release {RELEASE_ID}"),
        ({**created_api(), f"releases/{RELEASE_ID}": {"FAIL_AFTER": created_api()[f"releases/{RELEASE_ID}"]}}, f"could not read release {RELEASE_ID}"),
    ],
    ids=[
        "tag-moved", "tag-missing", "tag-lookup-fails-after-printing", "pr-missing", "pr-lookup-fails-after-printing",
        "pr-not-merged", "pr-by-a-person", "pr-from-a-fork", "other-merge-commit", "other-number",
        "release-by-hand", "branch-target", "draft", "mutable", "immutable-null", "flags-missing", "other-url", "url-other-case",
        "no-release", "release-lookup-fails-after-printing",
    ],
)
def test_a_release_that_is_not_bound_to_a_release_pr_is_not_handed_on(tmp_path, api, error):
    # GitHub keeps a tag that already exists when a release names it, so the tag is resolved, not trusted.
    run = run_created(tmp_path, api)
    refused(run, error)


@pytest.mark.parametrize("field", ["release_id", "release_pr_number"])
@pytest.mark.parametrize("value", ["", "abc", "1 2", "1\n::notice::INJECTED"])
def test_a_release_id_or_pr_number_that_is_not_a_number_is_refused_unprinted(tmp_path, field, value):
    run = run_created(tmp_path, created_api(), **{field: value})
    refused(run, "could not determine the release Release Please created")
    assert run.gh_calls == []
    assert "INJECTED" not in run.log


def test_only_the_release_pr_release_please_released_counts(tmp_path):
    # Another release PR can share the commit (an indirect merge); the release is bound to the one Release Please
    # names, which here was not opened by the App.
    api = created_api(pr=release_pr(user={"login": "someone"}))
    api[f"commits/{MERGE_SHA}/pulls?per_page=100"] = [release_pr(251)]
    run = run_created(tmp_path, api)
    refused(run, f"release {RELEASE_ID} is of {MERGE_SHA}, which is not the merge commit of release PR #{RELEASE_PR}")


@pytest.mark.parametrize("kind", ["python", "vscode"])
@pytest.mark.parametrize("paths", ['[".","."]', '["packages/other"]', '[".","packages/other"]', "[]", ""], ids=["two-root", "other-path", "root-and-other", "none", "missing"])
def test_anything_but_one_root_release_is_refused(tmp_path, kind, paths):
    # Release Please's root outputs describe the last root release only; the last one here is valid.
    run = run_created(tmp_path, created_api(), kind=kind, paths_released=paths)
    refused(run, "Release Please created more than one release, or a release of a package other than the root")
    assert run.gh_calls == []


@pytest.mark.parametrize("kind", ["python", "vscode"])
@pytest.mark.parametrize("read", ["release", "tag", "pr"])
@pytest.mark.parametrize("failures", [1, 2])
def test_a_read_that_fails_and_then_answers_hands_the_release_on_once(tmp_path, kind, read, failures):
    # Release Please has taken the pending label off by now, so a rerun would create no release.
    api = created_api()
    key = {"release": f"releases/{RELEASE_ID}", "tag": "commits/refs/tags/v0.7.2", "pr": f"pulls/{RELEASE_PR}"}[read]
    api[key] = {"FAIL_TIMES": failures, "BODY": api[key]}
    run = run_created(tmp_path, api, kind=kind)
    assert run.result.returncode == 0, run.log
    assert run.outputs["release_created"] == "true"
    assert run.result.stdout.count("Release v0.7.2 at") == 1
    assert run.sleeps == ["2", "5"][:failures]
    assert [call[1] for call in run.gh_calls].count(f"repos/{REPO}/{key}") == failures + 1
    if kind == "python":
        assert json.loads(run.posted)["text"].count("v0.7.2") == 1


@pytest.mark.parametrize(
    "read, error",
    [
        ("release", f"could not read release {RELEASE_ID}"),
        ("tag", f"could not read the commit of the tag of release {RELEASE_ID} after three attempts"),
        ("pr", f"could not read release PR #{RELEASE_PR} after three attempts"),
    ],
)
def test_a_read_that_keeps_failing_hands_nothing_on(tmp_path, read, error):
    api = created_api()
    key = {"release": f"releases/{RELEASE_ID}", "tag": "commits/refs/tags/v0.7.2", "pr": f"pulls/{RELEASE_PR}"}[read]
    api[key] = {"FAIL_TIMES": 3, "BODY": api[key]}
    run = run_created(tmp_path, api)
    refused(run, error)
    assert "v0.7.2" not in run.log
    assert run.sleeps == ["2", "5"]
    assert [call[1] for call in run.gh_calls].count(f"repos/{REPO}/{key}") == 3


@pytest.mark.parametrize("kind", ["python", "vscode"])
def test_a_missing_tag_ref_is_not_named_by_gh_or_the_check(tmp_path, kind):
    # gh names the ref it could not find on stderr.
    run = run_created(tmp_path, created_api("v9.8.7", tagged=None), kind=kind)
    refused(run, f"could not read the commit of the tag of release {RELEASE_ID} after three attempts")
    assert "9.8.7" not in run.log


@pytest.mark.parametrize("fields", NOT_RELEASE_PRS.values(), ids=NOT_RELEASE_PRS.keys())
def test_the_named_release_pr_must_be_the_apps(tmp_path, fields):
    run = run_created(tmp_path, created_api(pr=release_pr(**fields)))
    refused(run, f"release {RELEASE_ID} is of {MERGE_SHA}, which is not the merge commit of release PR #{RELEASE_PR} into {BRANCH}")


def test_the_named_release_pr_may_have_a_component_head(tmp_path):
    pr = release_pr(head={"ref": f"release-please--branches--{BRANCH}--components--inspect-scout", "repo": {"full_name": REPO}})
    run = run_created(tmp_path, created_api(pr=pr))
    assert run.result.returncode == 0, run.log


def test_a_hotfix_release_is_checked_against_its_own_branch(tmp_path):
    # The documented Python hotfix: target-branch hotfix/1.4.x, with its own config file.
    config_file = "release/hotfix-config.json"
    hotfix_pr = release_pr(branch=HOTFIX)
    run = run_pending(tmp_path / "before", [[hotfix_pr]], branch=HOTFIX, config_file=config_file)
    assert run.result.returncode == 0, run.log
    assert run.gh_calls[0][1] == f"repos/{REPO}/contents/{config_file}?ref={HOTFIX}"
    assert run.gh_calls[1][2] == f"repos/{REPO}/{PULLS_QUERY}"
    run = run_created(tmp_path / "after", created_api(pr=hotfix_pr), branch=HOTFIX)
    assert run.result.returncode == 0, run.log
    assert run.outputs["tag_name"] == "v0.7.2"
    # A release PR into main is not one into the hotfix branch.
    run = run_created(tmp_path / "main-pr", created_api(pr=release_pr()), branch=HOTFIX)
    refused(run, f"release {RELEASE_ID} is of {MERGE_SHA}, which is not the merge commit of release PR #{RELEASE_PR} into {HOTFIX}")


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
def test_pending_release_prs_are_checked_before_release_please_with_its_inputs(kind):
    s = step(kind, PENDING)
    release = next(st for st in steps(kind) if st.get("id") == "release")
    assert s["id"] == "release-prs"
    assert "if" not in s and "continue-on-error" not in s
    assert s["env"] == {
        "CHECKS_SHA": "${{ job.workflow_sha }}",
        "CONFIG_FILE": release["with"]["config-file"],
        "RELEASE_BRANCH": release["with"]["target-branch"],
        "RELEASE_AUTHOR": "${{ steps.app-token.outputs.app-slug }}[bot]",
        "GH_TOKEN": "${{ github.token }}",
        "GH_REPO": "${{ github.repository }}",
        "LC_ALL": "C",
    }
    assert s["run"].endswith(f"{SOURCE}\ncheck_pending_release_prs\n")
    assert s["run"].index("rev-parse HEAD") < s["run"].index(SOURCE)
    order = names(kind)
    assert order.index("app-token") < order.index(FETCH) < order.index("release-prs") == order.index("release") - 1
    if kind == "vscode":
        assert order.index("branch") < order.index(FETCH)


def test_both_workflows_run_the_same_created_release_step_after_the_rename():
    # Only the Python workflow exports the notes, so only it asks for them.
    def without_branch_or_run(s: dict) -> dict:
        return {**s, "env": {k: v for k, v in s["env"].items() if k != "RELEASE_BRANCH"}, "run": None}

    assert without_branch_or_run(step("python", CREATED)) == without_branch_or_run(step("vscode", CREATED))
    for kind in WORKFLOWS:
        s = step(kind, CREATED)
        release = next(st for st in steps(kind) if st.get("id") == "release")
        assert s["id"] == "created"
        assert s["if"] == "${{ steps.release.outputs.releases_created == 'true' }}"
        assert "continue-on-error" not in s
        assert s["env"] == {
            "PATHS_RELEASED": "${{ steps.release.outputs.paths_released }}",
            "RELEASE_ID": "${{ steps.release.outputs.id }}",
            "RELEASE_PR": "${{ steps.release.outputs.prNumber }}",
            "RELEASE_BRANCH": release["with"]["target-branch"],
            "RELEASE_AUTHOR": "${{ steps.app-token.outputs.app-slug }}[bot]",
            "GH_TOKEN": "${{ github.token }}",
            "GH_REPO": "${{ github.repository }}",
            "LC_ALL": "C",
        }
        assert s["run"] == f"{SOURCE}\ncheck_created_release{' notes' if kind == 'python' else ''}\n"
        order = names(kind)
        assert order.index(RENAME) + 1 == order.index("created"), kind


@pytest.mark.parametrize("kind", ["python", "vscode"])
def test_no_step_reads_release_pleases_tag_or_commit(kind):
    # The runner prints a step's env before the step runs, so Release Please's own tag never enters one.
    text = WORKFLOWS[kind].read_text()
    assert "steps.release.outputs.tag_name" not in text
    assert "steps.release.outputs.sha" not in text
    assert "steps.release.outputs.html_url" not in text


def test_python_outputs_and_ping_take_the_tag_from_the_checked_step():
    outputs = yaml.safe_load(WORKFLOWS["python"].read_text())["jobs"]["release-please"]["outputs"]
    # The runner keeps a failed step's outputs, so each one also needs the step to have succeeded.
    assert outputs["release_created"] == "${{ steps.created.outcome == 'success' && steps.created.outputs.release_created || '' }}"
    assert outputs["tag_name"] == "${{ steps.created.outcome == 'success' && steps.created.outputs.tag_name || '' }}"
    # Release Please's URL holds the tag, so the URL and the notes come from the checked release's own read.
    assert outputs["html_url"] == "${{ steps.created.outcome == 'success' && steps.created.outputs.html_url || '' }}"
    assert outputs["body"] == "${{ steps.created.outcome == 'success' && steps.created.outputs.body || '' }}"
    assert step("python", NOTIFY)["env"]["TAG"] == "${{ steps.created.outputs.tag_name }}"
    order = names("python")
    assert order.index("created") < order.index(NOTIFY)


def test_vscode_normal_run_outputs_come_from_the_checked_step():
    outputs = yaml.safe_load(WORKFLOWS["vscode"].read_text())["jobs"]["release-please"]["outputs"]
    assert outputs["release_created"] == "${{ steps.existing.outputs.release_created || (steps.created.outcome == 'success' && steps.created.outputs.release_created || '') }}"
    assert outputs["tag_name"] == "${{ steps.existing.outputs.tag_name || (steps.created.outcome == 'success' && steps.created.outputs.tag_name || '') }}"
    commit = step("vscode", "Release commit")["env"]
    assert commit["SHA"] == "${{ steps.existing.outputs.sha || steps.created.outputs.sha }}"
    assert commit["TAG"] == step("vscode", NOTIFY)["env"]["TAG"] == "${{ steps.existing.outputs.tag_name || steps.created.outputs.tag_name }}"


def test_publish_tag_uses_the_same_release_pr_check():
    run = step("vscode", "Existing release tag")["run"]
    assert SOURCE in run
    assert 'pr="$(release_pr_of_commit "$sha")" || true' in run
    assert 'prefix="release-please--branches--' not in run
