"""Tests for the "Rename the breaking changes heading" step of the reusable release workflows.

Release Please's changelog template hard-codes "### \u26a0 BREAKING CHANGES" and
rewrites the release PR on every update, so release-please-python.yml and
release-please-vscode.yml run the same step after it: rename the heading in
the open release PR's body (the GitHub Release notes are taken from it when
the PR is merged) and in the newest section of CHANGELOG.md on the release
branch, leaving everything else byte-identical and changing nothing when the
heading is absent or already renamed. It writes only to a release PR the
Release Please App opened, and only when the branch head and every commit the
PR adds over the target came from the App's own pushes, by the branch's
activity record. The step is lifted from the YAML and run under bash with a
stand-in for gh on PATH that keeps the PR, the branches, their commits and
activity, and CHANGELOG.md in a state file and records every call.

Run with `python3 -m pytest` from the repo root (needs pytest, PyYAML and jq;
`.github/workflows/tests.yml` does the same in CI).
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = [ROOT / ".github" / "workflows" / f"release-please-{kind}.yml" for kind in ("python", "vscode")]
NAME = "Rename the breaking changes heading"
REPO = "meridianlabs-ai/inspect_scout"
BRANCH = "release-please--branches--main"
GENERATED = "### \u26a0 BREAKING CHANGES"
RENAMED = "### Breaking Changes"
HEAD = "c" * 40
# The target branch's head, the parent of Release Please's commit.
BASE = "b" * 40
APP = "meridian-release-bot"
APP_BOT = f"{APP}[bot]"
PERSON = "octocat"


def steps(workflow: Path) -> list[dict]:
    return yaml.safe_load(workflow.read_text())["jobs"]["release-please"]["steps"]


def step(workflow: Path = WORKFLOWS[0]) -> dict:
    return next(s for s in steps(workflow) if s.get("name") == NAME)


# --- Wiring -----------------------------------------------------------------------


def without_target(s: dict) -> dict:
    return {**s, "env": {k: v for k, v in s["env"].items() if k != "TARGET_BRANCH"}}


def test_both_workflows_run_the_same_step_right_after_release_please():
    # Only the target branch differs: the VS Code workflow releases from the default branch its Release branch step checked.
    for workflow in WORKFLOWS:
        names = [s.get("id") or s.get("name") for s in steps(workflow)]
        assert names.index(NAME) == names.index("release") + 1, workflow
        assert without_target(step(workflow)) == without_target(step()), workflow


def test_step_uses_the_app_token_and_release_pleases_target_branch():
    for workflow in WORKFLOWS:
        release = next(s for s in steps(workflow) if s.get("id") == "release")
        env = step(workflow)["env"]
        assert env["GH_TOKEN"] == "${{ steps.app-token.outputs.token }}" == release["with"]["token"]
        assert env["TARGET_BRANCH"] == release["with"]["target-branch"]
        assert env["REPO"] == "${{ github.repository }}"
        # The App's bot account, as the VS Code workflow's Existing release tag step names it.
        assert env["RELEASE_AUTHOR"] == "${{ steps.app-token.outputs.app-slug }}[bot]"


def test_step_runs_every_time_and_never_fails_the_job():
    # Unconditional: the release PR is looked up rather than taken from the
    # release step's outputs, which are empty when Release Please leaves the PR
    # as it was. A failure must not skip a release's publish.
    s = step()
    assert "if" not in s
    assert s["continue-on-error"] is True
    assert "${{" not in s["run"]


# --- Behavior -----------------------------------------------------------------------

FAKE_GH = r'''#!/usr/bin/env python3
"""Stand-in for gh: the release PR and branch live in $FAKE_GH_DIR/state.json."""
import base64, hashlib, json, os, pathlib, subprocess, sys, urllib.parse

args = sys.argv[1:]
store = pathlib.Path(os.environ["FAKE_GH_DIR"])
state = json.loads((store / "state.json").read_text())
with (store / "calls.log").open("a") as log:
    log.write(json.dumps(args) + "\n")
repo = os.environ["REPO"]


def value(flag):
    return args[args.index(flag) + 1] if flag in args else None


def fail(message):
    sys.stderr.write(message + "\n")
    sys.exit(1)


def blob(changelog):
    data = changelog.encode("utf-8")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def ancestors(sha):
    seen, todo = set(), [sha]
    while todo:
        if (s := todo.pop()) not in seen:
            seen.add(s)
            todo += state["parents"].get(s, [])
    return seen


jq = value("--jq")
if args[:2] == ["pr", "list"]:
    assert value("--repo") == repo and value("--state") == "open", args
    assert value("--label") == "autorelease: pending", args
    out = [pr for pr in state["prs"] if pr["baseRefName"] == value("--base")]
    data = json.dumps([{k: pr[k] for k in value("--json").split(",")} for pr in out])
elif args[:1] == ["api"] and value("--input"):
    if state.get("fail_writes"):
        fail("gh: Expected branch to point to x (HTTP 422)")
    payload = json.loads(pathlib.Path(value("--input")).read_text())
    if args[1] == "graphql":
        commit = payload["variables"]["input"]
        branch = commit["branch"]["branchName"]
        assert commit["branch"]["repositoryNameWithOwner"] == repo
        if commit["expectedHeadOid"] != state["branches"][branch]["head"]:
            fail("gh: Expected branch to point to a different commit")
        (change,) = commit["fileChanges"]["additions"]
        assert change["path"] == "CHANGELOG.md"
        state["branches"][branch]["changelog"] = base64.b64decode(change["contents"]).decode("utf-8")
        new = "%040x" % (len(state["commits"]) + 1)
        state["parents"][new] = [commit["expectedHeadOid"]]
        # GitHub records the commit as a push by the token's account, the App.
        state["branches"][branch]["activity"].insert(0, {"activity_type": "push", "actor": {"login": os.environ["RELEASE_AUTHOR"]}, "before": commit["expectedHeadOid"], "after": new})
        state["branches"][branch]["head"] = new
        state["commits"].append(commit)
        data = json.dumps({"data": {"createCommitOnBranch": {"commit": {"oid": new}}}})
    else:
        assert args[1:4] == ["-X", "PATCH", args[3]] and args[3].startswith(f"repos/{repo}/pulls/"), args
        if state.pop("fail_patch", False):
            (store / "state.json").write_text(json.dumps(state))
            fail("gh: Server Error (HTTP 502)")
        number = int(args[3].rsplit("/", 1)[1])
        next(pr for pr in state["prs"] if pr["number"] == number)["body"] = payload["body"]
        state["patches"].append(number)
        data = "{}"
elif args[:1] == ["api"]:
    url = urllib.parse.urlsplit(args[1])
    prefix = f"repos/{repo}/"
    assert url.path.startswith(prefix), args
    raw, query = url.path[len(prefix):], url.query
    path = urllib.parse.unquote(raw)
    if path == "activity" and state.get("fail_activity"):
        # GitHub's message can echo the request, ref included.
        fail(f"gh: Service Unavailable (HTTP 503) for {args[1]}")
    if path == "activity":
        params = urllib.parse.parse_qs(query)
        assert params["per_page"] == ["100"], args
        ref = params["ref"][0]
        assert ref.startswith("refs/heads/"), args
        branch = state["branches"][ref[len("refs/heads/"):]]
        # GitHub had not yet recorded the newest push at the first read, when the test says so.
        data = json.dumps(branch.pop("stale_activity") if "stale_activity" in branch else branch["activity"])
    elif raw.startswith("branches/"):
        name = raw[len("branches/"):]
        if "/" in name:
            # GitHub reads a raw slash as another path segment (branches/x/protection is another route).
            fail("gh: Not Found (HTTP 404)")
        name = urllib.parse.unquote(name)
        if name in state["branches"]:
            data = json.dumps({"commit": {"sha": state["branches"][name]["head"]}})
        elif name in state["targets"]:
            data = json.dumps({"commit": {"sha": state["targets"][name]}})
        else:
            fail("gh: Branch not found (HTTP 404)")
    elif path.startswith("compare/"):
        base, head = path[len("compare/"):].split("...")
        added = sorted(ancestors(head) - ancestors(base))
        data = json.dumps({"ahead_by": len(added) + state["unlisted"], "commits": [{"sha": s} for s in added]})
    elif path == "contents/CHANGELOG.md":
        assert value("-H") == "Accept: application/vnd.github.object", args
        sha = query.removeprefix("ref=")
        match = [b for b in state["branches"].values() if b["head"] == sha]
        if not match or match[0]["changelog"] is None:
            fail("gh: Not Found (HTTP 404)")
        data = json.dumps({"sha": blob(match[0]["changelog"]), "content": "", "encoding": "none"})
    elif path.startswith("git/blobs/"):
        found = [b["changelog"] for b in state["branches"].values() if b["changelog"] is not None and blob(b["changelog"]) == path[len("git/blobs/"):]]
        found or fail("gh: Not Found (HTTP 404)")
        encoded = base64.b64encode(found[0].encode("utf-8")).decode("ascii")
        # GitHub wraps a blob's base64 content at 60 characters.
        data = json.dumps({"content": "\n".join(encoded[i:i + 60] for i in range(0, len(encoded), 60)), "encoding": "base64"})
    else:
        fail(f"fake gh: unexpected call {args}")
else:
    fail(f"fake gh: unexpected call {args}")
(store / "state.json").write_text(json.dumps(state))
if jq is not None:
    data = subprocess.run(["jq", "-r", jq], input=data, text=True, capture_output=True, check=True).stdout
sys.stdout.write(data)
'''


def section(version: str, heading: str, previous: str) -> str:
    return (
        f"## [{version}](https://github.com/{REPO}/compare/{previous}...{version}) (2026-10-15)\n\n\n"
        f"{heading}\n\n"
        "* require Python 3.11 \u2014 see the \u26a0 note ([#62](x))\n\n"
        "### Features\n\n"
        "* add a scanner ([#60](x)) ([a11afc9](y))\n"
    )


def changelog(new: str, old: str = GENERATED) -> str:
    return "# Changelog\n\n" + section("0.4.50", new, "0.4.49") + "\n" + section("0.4.49", old, "0.4.48") + "\n## 0.4.1 (2025-11-02)\n\n- Older notes.\n"


def body(heading: str, version: str = "0.4.50") -> str:
    return (
        ":robot: I have created a release *beep* *boop*\n---\n\n\n"
        + section(version, heading, "0.4.49")
        + "\n---\nThis PR was generated with [Release Please](https://github.com/googleapis/release-please)."
    )


APP_AUTHOR = {"id": "BOT_1", "is_bot": True, "login": f"app/{APP}", "name": ""}


def pr(number: int = 7, heading: str = GENERATED, *, branch: str = BRANCH, base: str = "main", fork: bool = False, author: dict = APP_AUTHOR) -> dict:
    return {"number": number, "body": body(heading), "headRefName": branch, "baseRefName": base, "isCrossRepository": fork, "author": author}


def push(after: str, actor: str | None = APP_BOT, kind: str = "push", before: str = "a" * 40) -> dict:
    """An entry of a branch's activity record, as GET /repos/{repo}/activity returns it."""
    return {"activity_type": kind, "actor": {"login": actor, "type": "Bot" if actor.endswith("[bot]") else "User"} if actor else None, "before": before, "after": after}


# Release Please's own update of its branch: a force push of a fresh commit.
RELEASE_PLEASE = [push(HEAD, kind="force_push")]


SLEEP_STUB = """import os, time


def sleep(seconds):
    with open(os.environ["FAKE_SLEEP_LOG"], "a") as log:
        log.write(f"{seconds}\\n")


time.sleep = sleep
"""


class Run:
    def __init__(
        self,
        tmp_path: Path,
        prs: list[dict],
        branches: dict[str, str | None],
        *,
        target: str = "main",
        fail_writes: bool = False,
        fail_activity: bool = False,
        activity: list[dict] = RELEASE_PLEASE,
        app_bot: str = APP_BOT,
        parents: dict[str, list[str]] | None = None,
        target_head: str = BASE,
        stale_activity: list[dict] | None = None,
        unlisted: int = 0,
        fail_patch: bool = False,
    ):
        self.store = tmp_path / "gh"
        self.store.mkdir()
        bindir = tmp_path / "bin"
        bindir.mkdir()
        (bindir / "gh").write_text(FAKE_GH)
        (bindir / "gh").chmod(0o755)
        state = {
            "prs": prs,
            "branches": {name: {"head": HEAD, "changelog": text, "activity": activity} for name, text in branches.items()},
            "targets": {target: target_head},
            # Release Please's commit sits on the target branch's head.
            "parents": {HEAD: [BASE]} if parents is None else parents,
            # Commits GitHub's comparison counts but does not list.
            "unlisted": unlisted,
            "commits": [],
            "patches": [],
            "fail_writes": fail_writes,
            "fail_activity": fail_activity,
            # The PR body edit fails once, after the commit has been made.
            "fail_patch": fail_patch,
        }
        if stale_activity is not None:
            for b in state["branches"].values():
                b["stale_activity"] = stale_activity
        (self.store / "state.json").write_text(json.dumps(state))
        # time.sleep only records its argument, so the step's wait for GitHub's activity record costs no time.
        site = tmp_path / "site"
        site.mkdir()
        (site / "sitecustomize.py").write_text(SLEEP_STUB)
        self.sleep_log = tmp_path / "sleeps.log"
        pythonpath = os.pathsep.join(filter(None, [str(site), os.environ.get("PYTHONPATH")]))
        self.env = {"PATH": f"{bindir}:{os.environ['PATH']}", "PYTHONPATH": pythonpath, "FAKE_SLEEP_LOG": str(self.sleep_log), "FAKE_GH_DIR": str(self.store), "GH_TOKEN": "token", "REPO": REPO, "TARGET_BRANCH": target, "RELEASE_AUTHOR": app_bot}
        self.tmp_path = tmp_path

    def __call__(self) -> subprocess.CompletedProcess:
        # GitHub runs `run:` scripts with `bash --noprofile --norc -eo pipefail`.
        return subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step()["run"]], cwd=self.tmp_path, env={**os.environ, **self.env}, text=True, capture_output=True, check=False)

    @property
    def state(self) -> dict:
        return json.loads((self.store / "state.json").read_text())

    def calls(self) -> list[list[str]]:
        log = self.store / "calls.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def sleeps(self) -> list[float]:
        return [float(s) for s in self.sleep_log.read_text().split()] if self.sleep_log.exists() else []

    def writes(self) -> int:
        return len(self.state["commits"]) + len(self.state["patches"])

    def write_calls(self) -> list[list[str]]:
        return [c for c in self.calls() if "--input" in c]


def ok(r: subprocess.CompletedProcess) -> subprocess.CompletedProcess:
    assert r.returncode == 0, r.stdout + r.stderr
    return r


def test_heading_is_renamed_in_the_body_and_the_newest_changelog_section(tmp_path):
    run = Run(tmp_path, [pr()], {BRANCH: changelog(GENERATED)})
    ok(run())
    state = run.state
    # Everything else is byte-identical, including an older section's heading.
    assert state["branches"][BRANCH]["changelog"] == changelog(RENAMED)
    assert state["prs"][0]["body"] == body(RENAMED)
    (commit,) = state["commits"]
    assert commit["expectedHeadOid"] == HEAD
    assert commit["message"]["headline"].startswith("chore: ")
    assert state["patches"] == [7]
    # The activity record already showed the head: one read, no wait.
    assert activity_reads(run) == 1 and run.sleeps() == []


def test_running_again_changes_nothing(tmp_path):
    run = Run(tmp_path, [pr()], {BRANCH: changelog(GENERATED)})
    ok(run())
    ok(run())
    assert run.writes() == 2


def test_changelog_only_rename_commits_without_a_body_edit(tmp_path):
    run = Run(tmp_path, [pr(heading=RENAMED)], {BRANCH: changelog(GENERATED)})
    ok(run())
    (commit,) = run.state["commits"]
    assert commit["expectedHeadOid"] == HEAD
    assert run.state["branches"][BRANCH]["changelog"] == changelog(RENAMED)
    assert run.state["patches"] == []


def test_release_without_breaking_changes_is_left_alone(tmp_path):
    run = Run(tmp_path, [pr(heading="### Bug Fixes")], {BRANCH: changelog("### Bug Fixes", "### Bug Fixes")})
    ok(run())
    assert run.writes() == 0
    assert run.state["branches"][BRANCH]["changelog"] == changelog("### Bug Fixes", "### Bug Fixes")
    # With nothing to rename, the provenance check makes no request and does not wait.
    assert not [c for c in run.calls() if c[0] == "api" and (c[1].startswith(f"repos/{REPO}/activity") or c[1].startswith(f"repos/{REPO}/compare/") or c[1] == f"repos/{REPO}/branches/main")]
    assert run.sleeps() == []


@pytest.mark.parametrize("line", [f"{GENERATED} (extra)", f"#{GENERATED}", f" {GENERATED}", "### \u26a0\ufe0f BREAKING CHANGES", "### BREAKING CHANGES", f"* mentions {GENERATED} inline"])
def test_only_the_exact_heading_line_is_renamed(line, tmp_path):
    run = Run(tmp_path, [pr(heading=line)], {BRANCH: changelog(line)})
    ok(run())
    assert run.writes() == 0


def test_crlf_body_keeps_its_line_endings(tmp_path):
    crlf = pr()
    crlf["body"] = body(GENERATED).replace("\n", "\r\n")
    run = Run(tmp_path, [crlf], {BRANCH: changelog(RENAMED)})
    ok(run())
    assert run.state["prs"][0]["body"] == body(RENAMED).replace("\n", "\r\n")
    assert run.state["commits"] == []


def test_no_open_release_pr_changes_nothing(tmp_path):
    run = Run(tmp_path, [], {BRANCH: changelog(GENERATED)})
    assert "No open release PR on main" in ok(run()).stdout
    assert [c[:2] for c in run.calls()] == [["pr", "list"]]


@pytest.mark.parametrize(
    "other",
    [
        pr(8, fork=True),
        pr(8, branch="feature/release-notes"),
        pr(8, branch="release-please--branches--mainline"),
        pr(8, branch="release-please--branches--hotfix/1.4.x", base="main"),
    ],
    ids=["fork", "other-branch", "prefix-only", "other-target"],
)
def test_prs_other_than_this_targets_release_pr_are_ignored(other, tmp_path):
    run = Run(tmp_path, [other], {other["headRefName"]: changelog(GENERATED)})
    ok(run())
    assert run.writes() == 0


def test_component_release_branch_and_hotfix_target_are_handled(tmp_path):
    # inspect_vscode and inspect-skills name a component in the branch; a
    # hotfix run targets its maintenance branch.
    # "#", "%" and "+" are valid in a branch name: every REST lookup of the
    # target and the release branch must encode them.
    target = "hotfix/1.4.x#rc%25"
    component = f"release-please--branches--{target}--components--inspect+ai"
    run = Run(tmp_path, [pr(9, branch=component, base=target)], {component: changelog(GENERATED)}, target=target)
    ok(run())
    # Each name is one path segment, its slash sent as %2F.
    lookups = [c[1] for c in run.calls() if c[0] == "api" and c[1].startswith(f"repos/{REPO}/branches/")]
    assert len(lookups) == 2 and all("%2F" in c and "/" not in c[len(f"repos/{REPO}/branches/"):] for c in lookups)
    assert run.state["branches"][component]["changelog"] == changelog(RENAMED)
    assert run.state["patches"] == [9]


def test_branch_without_a_changelog_still_gets_its_body_renamed(tmp_path):
    run = Run(tmp_path, [pr()], {BRANCH: None})
    ok(run())
    assert run.state["commits"] == []
    assert run.state["prs"][0]["body"] == body(RENAMED)


def test_failed_write_fails_the_step_with_an_error_annotation(tmp_path):
    # e.g. Release Please pushed again after the branch head was read.
    run = Run(tmp_path, [pr()], {BRANCH: changelog(GENERATED)}, fail_writes=True)
    r = run()
    assert r.returncode == 1
    assert "::error::gh api graphql" in r.stdout
    assert run.state["prs"][0]["body"] == body(GENERATED)


def test_failed_lookup_names_the_pr_by_number_only(tmp_path):
    run = Run(tmp_path, [pr()], {BRANCH: changelog(GENERATED)}, fail_activity=True)
    r = run()
    assert r.returncode == 1
    assert "::error::#7: a GitHub activity lookup failed" in r.stdout
    # Neither the raw nor the encoded ref, nor GitHub's message.
    assert "release-please" not in r.stdout + r.stderr and "HTTP 503" not in r.stdout + r.stderr
    assert run.write_calls() == []


def test_large_changelog_round_trips(tmp_path):
    # Over 1 MB the contents API returns no content, so the step reads the blob.
    big = changelog(GENERATED) + "".join(f"## 0.0.{i} (2020-01-01)\n\n- note \u00e9 {i}\n\n" for i in range(40000))
    assert len(big.encode("utf-8")) > 1_000_000
    run = Run(tmp_path, [pr()], {BRANCH: big})
    ok(run())
    assert run.state["branches"][BRANCH]["changelog"] == big.replace(GENERATED, RENAMED, 1)



# --- Provenance ---------------------------------------------------------------------


E, D, F = "e" * 40, "d" * 40, "f" * 40


def renamed_both(run: Run) -> bool:
    return run.state["branches"][BRANCH]["changelog"] == changelog(RENAMED) and run.state["prs"][0]["body"] == body(RENAMED)


def test_branch_the_app_created_and_pushed_to_is_fixed(tmp_path):
    # The record GitHub keeps for a new release branch: the App creates it at
    # the target's head, pushes Release Please's commit, and an earlier run of
    # this step pushed its own commit on top.
    activity = [push(HEAD, before=E), push(E, before=D), push(D, kind="branch_creation", before="0" * 40)]
    run = Run(tmp_path, [pr()], {BRANCH: changelog(GENERATED)}, activity=activity, parents={HEAD: [E], E: [D]}, target_head=D)
    ok(run())
    assert renamed_both(run)
    assert run.state["patches"] == [7]


def test_another_accounts_push_replaced_by_the_apps_force_push_is_fixed(tmp_path):
    # As on inspect_vscode on 2026-12-08: a person pushed, and Release Please's next force push replaced it.
    activity = [push(HEAD, kind="force_push", before=E), push(E, PERSON, before=D), push(D, kind="branch_creation", before="0" * 40)]
    run = Run(tmp_path, [pr()], {BRANCH: changelog(GENERATED)}, activity=activity)
    ok(run())
    assert renamed_both(run)


def test_target_that_moved_on_still_gets_the_fix(tmp_path):
    run = Run(tmp_path, [pr()], {BRANCH: changelog(GENERATED)}, parents={HEAD: [BASE], F: [BASE]}, target_head=F)
    ok(run())
    assert renamed_both(run)


def test_identity_comes_from_the_token_step(tmp_path):
    # Another App's token: its own PRs and pushes qualify, the default App's would not.
    author = {"id": "BOT_2", "is_bot": True, "login": "app/other-bot", "name": ""}
    run = Run(tmp_path, [pr(author=author)], {BRANCH: changelog(GENERATED)}, activity=[push(HEAD, "other-bot[bot]", kind="force_push")], app_bot="other-bot[bot]")
    ok(run())
    assert renamed_both(run)


def activity_reads(run: Run) -> int:
    return sum(c[1].startswith(f"repos/{REPO}/activity") for c in run.calls() if c[0] == "api")


@pytest.mark.parametrize("stale", [[], [push(E, kind="force_push")]], ids=["no-activity-yet", "older-push-only"])
def test_push_recorded_after_the_first_read_is_waited_for(stale, tmp_path):
    run = Run(tmp_path, [pr()], {BRANCH: changelog(GENERATED)}, stale_activity=stale)
    ok(run())
    assert renamed_both(run)
    assert activity_reads(run) == 2 and run.sleeps() == [5]


def test_push_never_recorded_is_skipped_after_the_second_read(tmp_path):
    run = Run(tmp_path, [pr()], {BRANCH: changelog(GENERATED)}, activity=[])
    assert "Skipped #7:" in ok(run()).stdout
    assert activity_reads(run) == 2 and run.sleeps() == [5]
    assert run.write_calls() == []


@pytest.mark.parametrize(
    "activity",
    [
        [push(HEAD, PERSON, before="e" * 40), push("e" * 40, kind="force_push")],
        [push(HEAD, before="e" * 40), push("e" * 40, PERSON, before="d" * 40), push("d" * 40, kind="force_push")],
        [push(HEAD, PERSON, kind="force_push")],
        [push(HEAD, PERSON, kind="force_push", before="e" * 40), push("e" * 40, PERSON, before=HEAD), push(HEAD, kind="force_push")],
        [push(HEAD, None, before="e" * 40), push("e" * 40, kind="force_push")],
        [push("e" * 40, kind="force_push")],
        # An older App force push would otherwise anchor the walk.
        [push(HEAD, kind="pr_merge", before=E), push(E, kind="force_push")],
        [push(HEAD, before="e" * 40), push("d" * 40, kind="force_push")],
        [push(HEAD, before="e" * 40), push("f" * 40, PERSON, kind="force_push", before="e" * 40), push("e" * 40, kind="force_push")],
        [push(HEAD, kind="branch_creation", before="0" * 40)],
        [push(HEAD, before=BASE), push(BASE, PERSON, kind="branch_creation", before="0" * 40)],
        # The App's pushes alone, with no force push or creation to anchor them.
        [push(HEAD, before=BASE)],
        [push(HEAD, "other-bot[bot]", kind="force_push")],
    ],
    ids=[
        "person-pushed-the-head",
        "person-pushed-under-the-app",
        "person-force-pushed",
        "person-reset-to-an-app-commit",
        "unknown-actor",
        "head-not-recorded",
        "other-activity",
        "gap-before-the-apps-push",
        "newer-update-between-the-apps",
        "branch-created-at-the-head",
        "person-created-the-branch",
        "app-pushes-without-an-anchor",
        "other-bot-force-pushed",
    ],
)
def test_branch_carrying_another_accounts_push_is_not_written(activity, tmp_path):
    # The CHANGELOG.md has the generated heading and the PR is the App's, but
    # the head is not on the branch by the App's pushes alone.
    run = Run(tmp_path, [pr()], {BRANCH: changelog(GENERATED)}, activity=activity)
    out = ok(run()).stdout
    assert "Skipped #7:" in out
    # The log names the PR by number only.
    assert BRANCH not in out and PERSON not in out
    assert run.write_calls() == []
    assert run.state["branches"][BRANCH]["changelog"] == changelog(GENERATED)
    assert run.state["prs"][0]["body"] == body(GENERATED)


@pytest.mark.parametrize(
    "activity, parents",
    [([push(HEAD, "other-bot[bot]", kind="force_push")], None), (RELEASE_PLEASE, {HEAD: [E], E: [BASE]})],
    ids=["other-bots-push", "added-commit-the-app-did-not-push"],
)
def test_body_only_rename_is_skipped_without_the_apps_pushes(activity, parents, tmp_path):
    # CHANGELOG.md is already renamed, so the body edit is the only write the check guards.
    run = Run(tmp_path, [pr()], {BRANCH: changelog(RENAMED)}, activity=activity, parents=parents)
    assert "Skipped #7:" in ok(run()).stdout
    assert run.write_calls() == []
    assert run.state["prs"][0]["body"] == body(GENERATED)


def test_changelog_only_rename_is_skipped_when_the_retry_shows_another_accounts_push(tmp_path):
    # The second read shows the head, pushed by a person: the SHA alone is not enough.
    run = Run(tmp_path, [pr(heading=RENAMED)], {BRANCH: changelog(GENERATED)}, stale_activity=[], activity=[push(HEAD, PERSON, kind="force_push")])
    assert "Skipped #7:" in ok(run()).stdout
    assert activity_reads(run) == 2 and run.sleeps() == [5]
    assert run.write_calls() == []


def test_missing_changelog_with_a_body_edit_is_skipped_by_number_only(tmp_path):
    run = Run(tmp_path, [pr()], {BRANCH: None}, activity=[push(HEAD, PERSON, kind="force_push")])
    out = ok(run()).stdout
    assert "#7 has no CHANGELOG.md" in out and "Skipped #7:" in out
    assert BRANCH not in out and PERSON not in out
    assert run.write_calls() == []


@pytest.mark.parametrize(
    "author",
    [{"id": "U_1", "is_bot": False, "login": PERSON, "name": "Octo Cat"}, {"id": "BOT_2", "is_bot": True, "login": "app/other-bot", "name": ""}],
    ids=["person", "other-app"],
)
def test_release_branch_pr_opened_by_anyone_else_is_not_eligible(author, tmp_path):
    run = Run(tmp_path, [pr(author=author)], {BRANCH: changelog(GENERATED)})
    assert "No open release PR on main" in ok(run()).stdout
    assert [c[:2] for c in run.calls()] == [["pr", "list"]]


def test_missing_app_identity_fails_before_any_call(tmp_path):
    # The token step gave no app-slug, so the App's account is unknown.
    run = Run(tmp_path, [pr()], {BRANCH: changelog(GENERATED)}, app_bot="[bot]")
    r = run()
    assert r.returncode == 1
    assert "::error::the Release Please App's bot account is not known" in r.stdout
    assert run.calls() == []


@pytest.mark.parametrize(
    "activity, parents, unlisted, target_head",
    [
        # The target was rewound past the commit the App created the branch at.
        ([push(HEAD, before=E), push(E, kind="branch_creation", before="0" * 40)], {HEAD: [E], E: [D]}, 0, D),
        # The App's force push sits on a commit the target does not have.
        (RELEASE_PLEASE, {HEAD: [E], E: [BASE]}, 0, BASE),
        # GitHub's comparison lists only some of the added commits.
        (RELEASE_PLEASE, None, 1, BASE),
        # The target already holds the head, so the PR adds nothing.
        (RELEASE_PLEASE, None, 0, HEAD),
    ],
    ids=["creation-at-a-rewound-target", "force-push-off-the-target", "comparison-incomplete", "head-on-the-target"],
)
def test_added_commit_the_app_did_not_push_is_not_written(activity, parents, unlisted, target_head, tmp_path):
    run = Run(tmp_path, [pr()], {BRANCH: changelog(GENERATED)}, activity=activity, parents=parents, unlisted=unlisted, target_head=target_head)
    assert "Skipped #7:" in ok(run()).stdout
    assert run.write_calls() == []


def test_rerun_after_a_failed_body_edit_edits_only_the_body(tmp_path):
    # The step's own commit is the App's push, so the next run accepts the branch.
    run = Run(tmp_path, [pr()], {BRANCH: changelog(GENERATED)}, fail_patch=True)
    assert run().returncode == 1
    assert len(run.state["commits"]) == 1 and run.state["patches"] == []
    ok(run())
    assert len(run.state["commits"]) == 1
    assert run.state["patches"] == [7]
    assert renamed_both(run)
