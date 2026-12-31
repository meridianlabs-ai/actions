"""Tests for .github/scripts/dependabot_merge.py and its workflow,
.github/workflows/dependabot-merge.yml.

The rules before the policy, the policy itself, the required-check reading,
and the writes: none in a dry run, and in a live run an approval followed by
a merge, each pinned to the head commit the job checked.
Every `gh` call goes through the module's `gh()`, so the tests stand in a fake
for it. Run with `python3 -m pytest` from the repo root.
"""

import ast
import importlib.util
import json
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "dependabot_merge.py"
WORKFLOW = ROOT / ".github" / "workflows" / "dependabot-merge.yml"

spec = importlib.util.spec_from_file_location("dependabot_merge", SCRIPT)
dm = importlib.util.module_from_spec(spec)
sys.modules["dependabot_merge"] = dm
spec.loader.exec_module(dm)

REPO = "meridianlabs-ai/inspect_scout"
SHA = "d21865bd30511382189b1431621db17f7e2bc0f2"
OLD_SHA = "0" * 40

# The head commit message of inspect_scout pr 822 (2026-11-12), trimmed.
GROUPED_MESSAGE = """build: bump the python-packages group with 3 updates

Bumps the python-packages group with 3 updates: pandas, pydantic and arize-phoenix-client.

---
updated-dependencies:
- dependency-name: pandas
  dependency-version: 3.1.1
  dependency-type: direct:production
  update-type: version-update:semver-patch
  dependency-group: python-packages
- dependency-name: pydantic
  dependency-version: 2.14.3
  dependency-type: direct:production
  update-type: version-update:semver-patch
  dependency-group: python-packages
- dependency-name: arize-phoenix-client
  dependency-version: 3.7.0
  dependency-type: direct:production
  update-type: version-update:semver-minor
  dependency-group: python-packages
...

Signed-off-by: dependabot[bot] <support@github.com>
"""


def message(*deps: tuple[str, str | None]) -> str:
    entries = "".join(
        f"- dependency-name: {name}\n  dependency-type: direct:production\n"
        + (f"  update-type: version-update:semver-{bump}\n" if bump else "")
        for name, bump in deps
    )
    return f"build: bump\n\n---\nupdated-dependencies:\n{entries}...\n\nSigned-off-by: dependabot[bot]\n"


def commit(sha=SHA, msg=GROUPED_MESSAGE, parents=(OLD_SHA,)):
    return {"sha": sha, "commit": {"message": msg}, "parents": [{"sha": p} for p in parents]}


# When Dependabot's push produced the head, by the activity record, and the
# time the job runs unless a test says otherwise.
PUSHED = datetime(2026, 12, 21, 18, 6, 13, tzinfo=UTC)
NOW = PUSHED + timedelta(hours=1)


def push(after=SHA, actor=dm.DEPENDABOT, kind="push", before=OLD_SHA, at=PUSHED):
    return {
        "activity_type": kind,
        "actor": {"login": actor} if actor else None,
        "before": before,
        "after": after,
        "timestamp": at.isoformat().replace("+00:00", "Z"),
    }


def compare(*commits, behind_by=0):
    """GitHub's comparison of the default branch with a head: `commits` are
    the commits the head has that the branch lacks."""
    return {"ahead_by": len(commits), "behind_by": behind_by, "commits": list(commits)}


def skip(p, commits, policy, activity=None, behind_by=0, now=NOW):
    """skip_reason, for a head `commits` ahead of the default branch, with the
    branch created by Dependabot at the PR's head unless `activity` says
    otherwise."""
    if activity is None:
        activity = [push(p["head"]["sha"], kind="branch_creation", before="0" * 40)]
    return dm.skip_reason(p, compare(*commits, behind_by=behind_by), activity, policy, now)


def pr(number=822, ref="dependabot/uv/python-packages-0a0afc6848", sha=SHA, labels=()):
    return {
        "number": number,
        "node_id": f"PR_node_{number}",
        "user": {"login": dm.DEPENDABOT},
        "head": {"sha": sha, "ref": ref},
        "labels": [{"name": n} for n in labels],
        "base": {"ref": "main"},
        "state": "open",
    }


def review(user=dm.APP_BOT, state="APPROVED", commit_id=SHA):
    return {"user": {"login": user}, "state": state, "commit_id": commit_id}


POLICY = dm.load_policy((ROOT / ".github" / "dependabot-merge-policy.json").read_text())


# --- the policy file -------------------------------------------------------


def test_policy_file_shape():
    assert POLICY.allow == {
        t: frozenset({"patch", "minor", "major"}) for t in ("uv", "pip", "npm_and_yarn")
    }
    assert POLICY.always_ask == frozenset()


def policy_text(allow, always_ask=()):
    return json.dumps({"allow": allow, "always_ask": list(always_ask)})


@pytest.mark.parametrize(
    "text",
    [
        '{"allow": {"uv": ["patch"]}, "always_ask": [], "extra": 1}',
        '{"allow": {"uv": ["patch"]}}',
        '{"allow": {"uv": ["semver-patch"]}, "always_ask": []}',
        # A string would otherwise become a set of its letters.
        '{"allow": {"uv": ["patch"]}, "always_ask": "requests"}',
        '{"allow": {"uv": ["patch"]}, "always_ask": {"requests": 1}}',
        '{"allow": {"uv": "patch"}, "always_ask": []}',
        '{"allow": ["uv"], "always_ask": []}',
        '["allow"]',
        "allow: {uv: [patch]}\nalways_ask: []\n",
    ],
)
def test_policy_rejects_bad_shape(text):
    with pytest.raises(ValueError):
        dm.load_policy(text)


# --- the commit metadata ---------------------------------------------------


def test_updated_dependencies_of_a_grouped_commit():
    deps = dm.updated_dependencies(GROUPED_MESSAGE)
    assert [(d["dependency-name"], d["update-type"]) for d in deps] == [
        ("pandas", "version-update:semver-patch"),
        ("pydantic", "version-update:semver-patch"),
        ("arize-phoenix-client", "version-update:semver-minor"),
    ]


def test_updated_dependencies_needs_exactly_one_block():
    assert dm.updated_dependencies(GROUPED_MESSAGE + GROUPED_MESSAGE) is None


def test_updated_dependencies_absent():
    assert dm.updated_dependencies("Merge branch 'main' into dependabot/uv/x") is None


def test_updated_dependencies_quoted_values():
    # ts-mono and inspect_swarm commits: a scoped npm name, a quoted version.
    msg = (
        "build: bump\n\n---\nupdated-dependencies:\n"
        '- dependency-name: "@codemirror/view"\n'
        "  dependency-version: '3.21'\n"
        "  update-type: version-update:semver-patch\n"
        "- dependency-name: setuptools-scm[toml]\n"
        "  dependency-type: direct:production\n"
        "- dependency-name: psycopg[binary,pool]\n"
        "  update-type: version-update:semver-patch\n"
        "...\n"
    )
    assert dm.updated_dependencies(msg) == [
        {"dependency-name": "@codemirror/view", "dependency-version": "3.21", "update-type": "version-update:semver-patch"},
        {"dependency-name": "setuptools-scm[toml]", "dependency-type": "direct:production"},
        {"dependency-name": "psycopg[binary,pool]", "update-type": "version-update:semver-patch"},
    ]


@pytest.mark.parametrize(
    "lines",
    [
        # YAML that PyYAML would read, in a shape Dependabot does not write.
        ["- {dependency-name: pandas, update-type: version-update:semver-major}"],
        ['- dependency-name: "pan\\x64as"', "  update-type: version-update:semver-patch"],
        ["- dependency-name: pandas # comment", "  update-type: version-update:semver-patch"],
        ["- dependency-name: pandas,numpy", "  update-type: version-update:semver-patch"],
        ["- dependency-name: pandas", "  update-type: version-update:semver-patch", "  update-type: version-update:semver-major"],
        ["  dependency-name: pandas"],
        ["- update-type: version-update:semver-patch"],
        ["- dependency-name: pandas", "", "  update-type: version-update:semver-patch"],
        [],
    ],
)
def test_updated_dependencies_off_shape_is_not_read(lines):
    msg = "build: bump\n\n---\nupdated-dependencies:\n" + "".join(f"{line}\n" for line in lines) + "...\n"
    assert dm.updated_dependencies(msg) is None


# --- the rules and the policy, per PR --------------------------------------


def test_allowed_grouped_pr_is_acted_on():
    assert skip(pr(), [commit()], POLICY) is None


def test_opt_out_label():
    reason = skip(pr(labels=["dependencies", "no-auto-merge"]), [commit()], POLICY)
    assert reason == "labeled no-auto-merge"


def test_dependabot_rebase_is_still_dependabot():
    activity = [push(SHA, kind="force_push"), push(OLD_SHA, kind="branch_creation", before="0" * 40)]
    assert skip(pr(), [commit()], POLICY, activity) is None


@pytest.mark.parametrize(
    "activity, pushers",
    [
        # inspect_scout pr 816 (2026-11-11): a person merged main into the branch.
        ([push(SHA, actor="epatey"), push(OLD_SHA, kind="branch_creation")], "dependabot[bot], epatey"),
        # A person's push earlier in the branch's life, later rebased away by Dependabot.
        ([push(SHA, kind="force_push"), push(OLD_SHA, actor="epatey")], "dependabot[bot], epatey"),
        ([push(SHA, actor=None)], "unknown"),
        # No record of the push that made the head: unknown pusher.
        ([push(OLD_SHA, kind="branch_creation")], "dependabot[bot]"),
        ([], "nobody"),
    ],
)
def test_branch_pushed_by_someone_else(activity, pushers):
    # The commits themselves look like Dependabot's; only the pushes tell.
    reason = skip(pr(), [commit()], POLICY, activity)
    assert reason == f"branch not pushed only by Dependabot (pushed by: {pushers})"


def test_default_branch_moved_on_still_qualifies():
    # The ordinary case: other PRs merged since Dependabot built this one.
    assert skip(pr(), [commit()], POLICY, behind_by=3) is None


def test_head_already_on_the_default_branch():
    assert skip(pr(), [], POLICY) == "the merge would bring in 0 commits, not only Dependabot's head commit"


@pytest.mark.parametrize(
    "other",
    [
        review(commit_id=OLD_SHA),  # approved an earlier head: Dependabot rebased since
        review(state="DISMISSED"),
        review(user="epatey"),  # a person's approval is not the job's
    ],
)
def test_other_reviews_do_not_count_as_approved(other):
    assert dm.approved_at([review()], SHA)
    assert not dm.approved_at([other], SHA)


def test_authorless_review_before_app_approval():
    # GitHub's reviews API allows user: null (for example, a deleted account).
    authorless = review() | {"user": None}
    assert dm.approved_at([authorless, review()], SHA)
    assert not dm.approved_at([authorless], SHA)


def test_authorless_pr_in_list_is_ignored(fake):
    f = fake(prs=[pr(number=1) | {"user": None}, pr()])
    assert dm.handle_repo(REPO, POLICY, live=False)
    assert f"{REPO}: 1 open Dependabot PRs, 1 required checks" in dm.log_lines
    assert dm.log_lines[-1] == f"  would squash-merge {REPO}#822 at {SHA[:10]}"


def test_github_actions_waits_for_a_person():
    reason = skip(
        pr(ref="dependabot/github_actions/github-actions-7477375a64"),
        [commit(msg=message(("pnpm/action-setup", "patch")))],
        POLICY,
    )
    assert reason == "pnpm/action-setup: patch bump not allowed for github_actions"


def test_major_allowed_for_npm():
    p = pr(ref="dependabot/npm_and_yarn/react-19.0.0")
    assert skip(p, [commit(msg=message(("react", "major")))], POLICY) is None


def test_bump_type_limited_by_policy():
    policy = dm.load_policy(policy_text({"uv": ["patch", "minor"]}))
    reason = skip(pr(), [commit(msg=message(("pandas", "major")))], policy)
    assert reason == "pandas: major bump not allowed for uv"


def test_grouped_pr_needs_every_package_allowed():
    policy = dm.load_policy(policy_text({"uv": ["patch", "minor", "major"]}, ["pydantic"]))
    assert skip(pr(), [commit()], policy) == "pydantic is in always_ask"


def test_always_ask_names_compare_as_pip_does():
    policy = dm.load_policy(policy_text({"uv": ["patch", "minor", "major"]}, ["Arize_Phoenix.Client"]))
    assert skip(pr(), [commit()], policy) == "arize-phoenix-client is in always_ask"


def test_unknown_dependency_type_segment():
    # A multi-ecosystem group puts its own name where the dependency type goes.
    p = pr(ref="dependabot/python-deps/python-deps-0a0afc6848")
    assert skip(p, [commit()], POLICY) == (
        "pandas: patch bump not allowed for python-deps; pydantic: patch bump not allowed for "
        "python-deps; arize-phoenix-client: minor bump not allowed for python-deps"
    )


# The head commit message of inspect_scout pr 1027 (2026-12-22), trimmed: a
# security update, whose entries have no update-type.
SECURITY_MESSAGE = """build: bump parse5 and jsdom in /docs/_extensions/meridianlabs-ai/inspect-docs/resources/excalidraw

---
updated-dependencies:
- dependency-name: parse5
  dependency-version: 8.1.1
  dependency-type: indirect
- dependency-name: jsdom
  dependency-version: 31.3.0
  dependency-type: direct:production
...

Signed-off-by: dependabot[bot] <support@github.com>
"""


SECURITY_PR = pr(ref="dependabot/npm_and_yarn/docs/x/multi-24f4a1c6d5")
COOLDOWN_REASON = "missing update-type: 7-day cooldown until 2026-12-28 18:06 UTC"


@pytest.mark.parametrize(
    "now, reason",
    [
        (PUSHED + timedelta(days=7) - timedelta(seconds=1), COOLDOWN_REASON),
        (PUSHED + timedelta(days=7), None),
    ],
)
def test_security_update_waits_7_days_from_the_push(now, reason):
    assert skip(SECURITY_PR, [commit(msg=SECURITY_MESSAGE)], POLICY, now=now) == reason


def test_a_later_push_of_the_head_restarts_the_cooldown():
    # A rebase force-pushes a new head; the wait counts from that push.
    activity = [
        push(SHA, kind="force_push", at=PUSHED + timedelta(days=6)),
        push(OLD_SHA, kind="branch_creation", before="0" * 40, at=PUSHED),
    ]
    now = PUSHED + timedelta(days=8)
    assert skip(SECURITY_PR, [commit(msg=SECURITY_MESSAGE)], POLICY, activity, now=now) == (
        "missing update-type: 7-day cooldown until 2027-01-03 18:06 UTC"
    )


def test_security_update_whose_head_push_is_not_recorded_waits():
    activity = [push(OLD_SHA, kind="branch_creation", before="0" * 40)]
    now = PUSHED + timedelta(days=30)
    assert skip(SECURITY_PR, [commit(msg=SECURITY_MESSAGE)], POLICY, activity, now=now) == (
        "branch not pushed only by Dependabot (pushed by: dependabot[bot])"
    )


def test_version_update_has_no_cooldown_wait():
    assert skip(pr(), [commit()], POLICY, now=PUSHED) is None


def test_pre_release_without_update_type_waits():
    # From inspect_scout pr 1030: Dependabot writes no update-type for a
    # pre-release in an ordinary version-update group.
    msg = message(("pandas", "patch")).replace(
        "...\n",
        "- dependency-name: opentelemetry-instrumentation\n"
        "  dependency-version: 0.66b3\n"
        "  dependency-type: indirect\n"
        "  dependency-group: python-packages\n...\n",
    )
    assert skip(pr(), [commit(msg=msg)], POLICY, now=PUSHED + timedelta(days=30)) == (
        "opentelemetry-instrumentation: unknown bump not allowed for uv"
    )


def test_missing_update_type_is_not_allowed():
    # Dependabot omits update-type for a bump between commit SHAs, and writes
    # the SHA as the version.
    msg = message(("pandas", "patch"), ("some-git-dep", None)).replace(
        "- dependency-name: some-git-dep\n",
        "- dependency-name: some-git-dep\n  dependency-version: 3600437e862510966101566e3d02213d6f7e7fc7\n",
    )
    assert skip(pr(), [commit(msg=msg)], POLICY) == (
        "some-git-dep: unknown bump not allowed for uv"
    )


@pytest.mark.parametrize("version_line", ["", "  dependency-version: 2026\n", "  dependency-version: 3600437\n"])
def test_missing_update_type_without_a_release_number_waits(version_line):
    msg = SECURITY_MESSAGE.replace("  dependency-version: 8.1.1\n", version_line)
    p = pr(ref="dependabot/npm_and_yarn/docs/x/multi-24f4a1c6d5")
    assert skip(p, [commit(msg=msg)], POLICY) == "parse5: unknown bump not allowed for npm_and_yarn"


def test_missing_update_type_waits_when_a_bump_is_not_allowed():
    policy = dm.load_policy(policy_text({"npm_and_yarn": ["patch", "minor"]}))
    p = pr(ref="dependabot/npm_and_yarn/docs/x/multi-24f4a1c6d5")
    assert skip(p, [commit(msg=SECURITY_MESSAGE)], policy) == (
        "parse5: unknown bump not allowed for npm_and_yarn; jsdom: unknown bump not allowed for npm_and_yarn"
    )


def test_missing_update_type_waits_for_always_ask():
    policy = dm.load_policy(policy_text({"npm_and_yarn": ["patch", "minor", "major"]}, ["jsdom"]))
    p = pr(ref="dependabot/npm_and_yarn/docs/x/multi-24f4a1c6d5")
    assert skip(p, [commit(msg=SECURITY_MESSAGE)], policy) == "jsdom is in always_ask"


def test_missing_update_type_waits_for_github_actions():
    p = pr(ref="dependabot/github_actions/github-actions-7477375a64")
    msg = message(("pnpm/action-setup", None))
    assert skip(p, [commit(msg=msg)], POLICY) == "pnpm/action-setup: unknown bump not allowed for github_actions"


# The head commit message of UKGovernmentBEIS/inspect_ai commit e446103e
# (pr 6121), trimmed: an ordinary group whose entry with Python extras has no
# update-type.
EXTRAS_MESSAGE = """chore(deps): bump the build-toolchain group

---
updated-dependencies:
- dependency-name: setuptools
  dependency-version: 84.2.0
  dependency-type: direct:production
  update-type: version-update:semver-minor
  dependency-group: build-toolchain
- dependency-name: setuptools-scm[toml]
  dependency-version: 10.3.4
  dependency-type: direct:production
  dependency-group: build-toolchain
...

Signed-off-by: dependabot[bot] <support@github.com>
"""


@pytest.mark.parametrize("dep_type", ["uv", "pip"])
@pytest.mark.parametrize("listed", ["setuptools-scm", "setuptools_scm", "setuptools-scm[toml]"])
def test_always_ask_holds_a_name_with_extras(dep_type, listed):
    policy = dm.load_policy(policy_text({dep_type: ["patch", "minor", "major"]}, [listed]))
    p = pr(ref=f"dependabot/{dep_type}/scripts/build-dist/build-toolchain-2518744e3d")
    assert skip(p, [commit(msg=EXTRAS_MESSAGE)], policy, now=PUSHED + timedelta(days=7)) == (
        "setuptools-scm[toml] is in always_ask"
    )


# The pyjwt entry of UKGovernmentBEIS/inspect_ai commit abecfe14 (pr 7142),
# whose lockfile requests pyjwt[crypto]: Dependabot names the bare
# distribution and writes no update-type.
def pyjwt_message(name="pyjwt"):
    return (
        "chore(deps): bump pyjwt\n\n---\nupdated-dependencies:\n"
        f"- dependency-name: {name}\n  dependency-version: 2.15.0\n"
        "  dependency-type: indirect\n...\n\nSigned-off-by: dependabot[bot] <support@github.com>\n"
    )


@pytest.mark.parametrize("dep_type", ["uv", "pip"])
@pytest.mark.parametrize(
    ("listed", "name"),
    [
        ("pyjwt[crypto]", "pyjwt"),
        ("pyjwt [crypto]", "pyjwt"),
        ("PyJWT[crypto,dev]", "pyjwt[dev,crypto]"),
        ("pyjwt[crypto]", "pyjwt[cli]"),
    ],
)
def test_always_ask_entry_with_extras_holds_the_distribution(dep_type, listed, name):
    policy = dm.load_policy(policy_text({dep_type: ["patch", "minor", "major"]}, [listed]))
    p = pr(ref=f"dependabot/{dep_type}/pyjwt-2.15.0")
    assert skip(p, [commit(msg=pyjwt_message(name))], policy, now=PUSHED + timedelta(days=7)) == (
        f"{name} is in always_ask"
    )


def test_scoped_npm_name_in_always_ask():
    policy = dm.load_policy(policy_text({"npm_and_yarn": ["patch", "minor", "major"]}, ["@types/node"]))
    p = pr(ref="dependabot/npm_and_yarn/types/node-22.0.0")
    msg = message(('"@types/node"', "patch"))
    assert skip(p, [commit(msg=msg)], policy) == "@types/node is in always_ask"


def test_unrecognized_update_type_waits():
    msg = message(("pandas", None)).replace(
        "  dependency-type: direct:production\n",
        "  dependency-type: direct:production\n  update-type: version-update:semver-other\n",
    )
    assert skip(pr(), [commit(msg=msg)], POLICY) == "pandas: unknown bump not allowed for uv"


def test_commit_without_metadata():
    reason = skip(pr(), [commit(msg="fix lockfile")], POLICY)
    assert reason == "the head commit has no readable updated-dependencies block"


def test_earlier_commit_with_metadata_is_not_dependabot_s():
    # The branch was created by Dependabot's push, but the head sits on a
    # commit that is not on the base branch. Its message carries a valid
    # block, which any committer can write.
    commits = [commit(sha=OLD_SHA, parents=("2" * 40,)), commit()]
    assert skip(pr(), commits, POLICY) == "the merge would bring in 2 commits, not only Dependabot's head commit"


def test_head_merge_commit_is_not_dependabot_s():
    reason = skip(pr(), [commit(parents=(OLD_SHA, "2" * 40))], POLICY)
    assert reason == "the head commit is a merge commit"


@pytest.mark.parametrize(
    "commits, reason",
    [
        # A person retargeted it onto the default branch from a branch with a
        # commit the default branch lacks.
        ([commit(sha=OLD_SHA, parents=("2" * 40,)), commit()], "the merge would bring in 2 commits, not only Dependabot's head commit"),
        # GitHub retargeted it to the default branch after its first base
        # merged there: only Dependabot's commit comes in.
        ([commit()], None),
    ],
)
def test_retargeted_pr_is_judged_by_what_the_merge_brings_in(commits, reason):
    assert skip(pr(), commits, POLICY) == reason


def test_branch_without_dependency_type():
    assert skip(pr(ref="dependabot-uv-pandas"), [commit()], POLICY) == (
        "no dependency type in branch dependabot-uv-pandas"
    )


# --- required checks -------------------------------------------------------


def checks_rule(*checks):
    return {
        "type": "required_status_checks",
        "parameters": {"required_status_checks": [dict(c) for c in checks]},
    }


def test_required_checks_from_every_ruleset():
    rules = [
        {"type": "deletion"},
        checks_rule({"context": "lint", "integration_id": 15368}),
        checks_rule({"context": "external-ci"}),
    ]
    assert dm.required_checks(rules) == [("lint", 15368), ("external-ci", None)]


def test_no_required_checks():
    assert dm.required_checks([{"type": "deletion"}, {"type": "pull_request", "parameters": {}}]) == []


def run(name, conclusion="success", status="completed", app_id=15368):
    return {"name": name, "status": status, "conclusion": conclusion, "app": {"id": app_id}}


@pytest.mark.parametrize("conclusion", ["success", "neutral", "skipped"])
def test_check_passed(conclusion):
    assert dm.check_passed("lint", 15368, [run("lint", conclusion)], [])


@pytest.mark.parametrize(
    "runs",
    [
        [],
        [run("lint", None, status="in_progress")],
        [run("lint", "failure")],
        [run("lint"), run("lint", "failure")],
        [run("lint", app_id=99)],  # same name from another app
    ],
)
def test_check_not_passed(runs):
    assert not dm.check_passed("lint", 15368, runs, [])


@pytest.mark.parametrize("state", ["pending", "failure"])
def test_check_run_and_status_of_one_name_must_both_pass(state):
    statuses = [{"context": "external-ci", "state": state}]
    assert not dm.check_passed("external-ci", None, [run("external-ci", app_id=1)], statuses)
    # Bound to an app, the status is not GitHub's to count.
    assert dm.check_passed("external-ci", 1, [run("external-ci", app_id=1)], statuses)


def test_status_context_counts_only_without_integration():
    statuses = [{"context": "external-ci", "state": "success"}]
    assert dm.check_passed("external-ci", None, [], statuses)
    assert not dm.check_passed("external-ci", 15368, [], statuses)
    assert not dm.check_passed("external-ci", None, [], [{"context": "external-ci", "state": "pending"}])


def test_check_run_without_app_is_not_the_required_app():
    # GitHub's check-run schema allows app: null.
    no_app = run("lint") | {"app": None}
    assert not dm.check_passed("lint", 15368, [no_app], [])
    assert dm.check_passed("lint", 15368, [no_app, run("lint")], [])


def test_checks_passed_needs_all():
    required = [("lint", 15368), ("test", 15368)]
    assert dm.checks_passed(required, [run("lint"), run("test")], [])
    assert not dm.checks_passed(required, [run("lint")], [])


# --- one repository, end to end against a fake gh -------------------------


class FakeGH:
    """Stand-in for dm.gh: answers reads by path, records every call."""

    def __init__(self, reads):
        self.reads = reads
        self.calls = []
        # (args, stderr): GitHub refuses the call holding those args, and gh prints stderr.
        self.refusal = None

    def __call__(self, *args):
        self.calls.append(args)
        if self.refusal and set(self.refusal[0]) <= set(args):
            raise dm.GhError(args, self.refusal[1])
        if "-X" in args or args[:2] == ("api", "graphql"):
            return "{}"
        path = args[-1]
        for pattern, value in self.reads.items():
            if re.fullmatch(pattern, path):
                return json.dumps(value)
        raise AssertionError(f"unrouted gh call: {args}")

    @property
    def writes(self):
        return [c for c in self.calls if "-X" in c or c[:2] == ("api", "graphql")]


def reads(prs, checks=(run("lint"),), labels=("no-auto-merge",), rules=None):
    return {
        f"repos/{REPO}": {"default_branch": "main", "allow_squash_merge": True},
        rf"repos/{REPO}/rules/branches/main\?.*": [
            rules
            if rules is not None
            else [approval_rule(), checks_rule({"context": "lint", "integration_id": 15368}), NFF]
        ],
        rf"repos/{REPO}/labels\?.*": [[{"name": n} for n in labels]],
        rf"repos/{REPO}/pulls\?state=open&base=main.*": [prs],
        **{f"repos/{REPO}/pulls/{p['number']}": p for p in prs},
        rf"repos/{REPO}/compare/main\.\.\.{SHA}\?per_page=2": compare(commit()),
        rf"repos/{REPO}/pulls/\d+/reviews\?.*": [[]],
        rf"repos/{REPO}/activity\?ref=refs/heads/dependabot/uv/.*": [[push(SHA)]],
        rf"repos/{REPO}/commits/{SHA}/check-runs\?.*": [{"check_runs": list(checks)}],
        rf"repos/{REPO}/commits/{SHA}/status\?per_page=100": [{"statuses": []}],
    }


@pytest.fixture
def fake(monkeypatch):
    def install(**kw):
        f = FakeGH(reads(**kw))
        monkeypatch.setattr(dm, "gh", f)
        monkeypatch.setattr(dm, "log_lines", [])
        return f

    return install


def test_dry_run_writes_nothing(fake):
    f = fake(prs=[pr()], labels=())
    assert dm.handle_repo(REPO, POLICY, live=False)
    assert f.writes == []
    assert dm.log_lines[-3:] == [
        f"{REPO}#822 act: required checks passed",
        f"  would approve {REPO}#822 at {SHA[:10]}",
        f"  would squash-merge {REPO}#822 at {SHA[:10]}",
    ]
    assert f"  would create label no-auto-merge in {REPO}" in dm.log_lines


def test_dry_run_is_the_default(fake, monkeypatch):
    f = fake(prs=[pr()], labels=())
    monkeypatch.setattr(dm, "installation_repos", lambda: [REPO])
    assert dm.main([]) == 0
    assert f.writes == []
    assert dm.log_lines[0] == "mode: dry run (no writes)"


def test_live_approves_then_merges_at_head(fake):
    f = fake(prs=[pr()])
    assert dm.handle_repo(REPO, POLICY, live=True)
    approve, merge = f.writes
    assert approve[:4] == ("api", "-X", "POST", f"repos/{REPO}/pulls/822/reviews")
    assert {"commit_id=" + SHA, "event=APPROVE"} <= set(approve)
    assert merge[:4] == ("api", "-X", "PUT", f"repos/{REPO}/pulls/822/merge")
    assert {"sha=" + SHA, "merge_method=squash"} <= set(merge)


@pytest.mark.parametrize(
    "checks, reviews",
    [
        ([run("lint", None, status="queued")], []),
        # CI failure: the job does nothing special; the PR waits for a person.
        ([run("lint", "failure")], []),
        ([run("lint", None, status="queued")], [review()]),
    ],
)
def test_checks_not_passed_get_no_write(fake, checks, reviews):
    # No approval and no auto-merge: a later hourly run looks at the PR again.
    f = fake(prs=[pr()], checks=checks)
    f.reads[rf"repos/{REPO}/pulls/\d+/reviews\?.*"] = [reviews]
    assert dm.handle_repo(REPO, POLICY, live=True)
    assert f.writes == []
    assert dm.log_lines[-1] == f"{REPO}#822 skip: required checks not all passed yet"


def test_approved_at_head_gets_merge_again_without_approval(fake):
    # The merge after the approval may have failed on an earlier run.
    f = fake(prs=[pr()])
    f.reads[rf"repos/{REPO}/pulls/\d+/reviews\?.*"] = [[review()]]
    assert dm.handle_repo(REPO, POLICY, live=True)
    (merge,) = f.writes
    assert merge[:4] == ("api", "-X", "PUT", f"repos/{REPO}/pulls/822/merge")
    assert dm.log_lines[-2].endswith(", already approved")


def test_base_changed_after_listing(fake):
    f = fake(prs=[pr()])
    f.reads[f"repos/{REPO}/pulls/822"] = pr() | {"base": {"ref": "release"}}
    assert dm.handle_repo(REPO, POLICY, live=True)
    assert f.writes == []
    assert dm.log_lines[-1] == f"{REPO}#822 skip: base changed to release"


def test_compare_with_the_default_branch_is_read(fake):
    # Retargeted onto the default branch from a branch with an extra commit.
    f = fake(prs=[pr()])
    f.reads[rf"repos/{REPO}/compare/main\.\.\.{SHA}\?per_page=2"] = compare(commit(sha=OLD_SHA), commit())
    assert dm.handle_repo(REPO, POLICY, live=True)
    assert f.writes == []
    assert dm.log_lines[-1] == f"{REPO}#822 skip: the merge would bring in 2 commits, not only Dependabot's head commit"


def test_closed_after_listing(fake):
    # Dependabot closes a superseded PR, or a person merges it, during the run.
    f = fake(prs=[pr()])
    f.reads[f"repos/{REPO}/pulls/822"] = pr() | {"state": "closed"}
    assert dm.handle_repo(REPO, POLICY, live=True)
    assert f.writes == []
    assert dm.log_lines[-1] == f"{REPO}#822 skip: closed since the PR list was read"


def test_label_added_after_listing_counts(fake):
    f = fake(prs=[pr()])
    f.reads[f"repos/{REPO}/pulls/822"] = pr(labels=["no-auto-merge"])
    assert dm.handle_repo(REPO, POLICY, live=True)
    assert f.writes == []
    assert dm.log_lines[-1] == f"{REPO}#822 skip: labeled no-auto-merge"


def test_live_skipped_pr_gets_no_write(fake):
    f = fake(prs=[pr(labels=["no-auto-merge"])])
    assert dm.handle_repo(REPO, POLICY, live=True)
    assert f.writes == []


def test_live_creates_missing_label(fake):
    f = fake(prs=[], labels=("dependencies",))
    assert dm.handle_repo(REPO, POLICY, live=True)
    (create,) = f.writes
    assert create[:4] == ("api", "-X", "POST", f"repos/{REPO}/labels")
    assert "name=no-auto-merge" in create


def test_repo_without_required_checks_is_skipped(fake):
    f = fake(prs=[pr()], rules=[{"type": "deletion"}])
    assert dm.handle_repo(REPO, POLICY, live=True)
    assert f.writes == []
    assert not any("pulls" in c[-1] or "labels" in c[-1] for c in f.calls)
    assert dm.log_lines == [f"{REPO} skip: no required status checks on main"]


def test_prs_from_others_are_ignored(fake):
    person = pr(number=900) | {"user": {"login": "epatey"}}
    f = fake(prs=[person])
    assert dm.handle_repo(REPO, POLICY, live=True)
    assert f.writes == []
    assert not any("/pulls/900/" in c[-1] for c in f.calls)


def test_one_failed_pr_does_not_stop_the_others(fake):
    f = fake(prs=[pr(number=1), pr(number=2)])
    original = f.__call__

    def failing(*args):
        if args[:4] == ("api", "-X", "POST", f"repos/{REPO}/pulls/1/reviews"):
            raise RuntimeError("422")
        return original(*args)

    dm.gh = failing
    assert not dm.handle_repo(REPO, POLICY, live=True)
    assert any(c[-1] == f"repos/{REPO}/pulls/2/reviews?per_page=100" for c in f.calls)
    assert f"::error::{REPO}#1: 422" in dm.log_lines


MERGE = ("api", "-X", "PUT", f"repos/{REPO}/pulls/822/merge")
# gh's whole error output, as the live run logged it after "gh <args>: "
# (run 48528133704, inspect_swe#320).
CONFLICT = "gh: Pull Request has merge conflicts (HTTP 405)"
CODE_OWNERS = "gh: Waiting on code owner review. (HTTP 405)"
# Another refusal whose text holds the whole conflict one.
COMPOUND = CODE_OWNERS + "\n" + CONFLICT


@pytest.mark.parametrize(
    "stderr, skip",
    [
        (CONFLICT, "merge conflicts with the base; waits for Dependabot to rebase"),
        # Every other refusal still fails the run.
        (CODE_OWNERS, None),
        (COMPOUND, None),
    ],
)
def test_merge_refusals(fake, monkeypatch, stderr, skip):
    f = fake(prs=[pr(), pr(number=823)])
    f.refusal = (MERGE, stderr)
    monkeypatch.setattr(dm, "installation_repos", lambda: [REPO])
    assert dm.main(["--live"]) == (0 if skip else 1)
    errors = [line for line in dm.log_lines if line.startswith("::error::")]
    assert len(errors) == (0 if skip else 1)
    assert all(e.startswith(f"::error::{REPO}#822: gh api ") and e.endswith(f": {stderr}") for e in errors)
    assert (f"{REPO}#822 skip: {skip}" in dm.log_lines) == bool(skip)
    # PR 822 was approved first; PR 823 still gets the merge.
    assert any(c[3] == f"repos/{REPO}/pulls/822/reviews" for c in f.writes)
    assert any(c[3] == f"repos/{REPO}/pulls/823/merge" for c in f.writes)


def test_gh_error_keeps_whole_stderr(monkeypatch):
    failed = subprocess.CompletedProcess([], 1, stdout="", stderr=CONFLICT + "\n")
    monkeypatch.setattr(dm.subprocess, "run", lambda *a, **kw: failed)
    with pytest.raises(dm.GhError) as e:
        dm.gh("api", "-X", "PUT", f"repos/{REPO}/pulls/822/merge", "-f", "merge_method=squash")
    assert e.value.stderr == CONFLICT
    assert str(e.value) == f"gh api -X PUT repos/{REPO}/pulls/822/merge: {CONFLICT}"


# --- the workflow ----------------------------------------------------------

WORKFLOW_TEXT = WORKFLOW.read_text()


def test_workflow_runs_live():
    assert re.search(r"^\s+run: python3 -I -S \.github/scripts/dependabot_merge\.py --live$", WORKFLOW_TEXT, re.M)


# The only actions a job that holds the App key may use: GitHub's own.
FIRST_PARTY_ACTIONS = {"actions/checkout", "actions/create-github-app-token"}
# -I -S: no site packages or .pth startup hooks, no PYTHON* variables.
MERGE_COMMAND = "python3 -I -S .github/scripts/dependabot_merge.py --live"


def test_credentialed_job_runs_only_first_party_code():
    # No setup action, package install or cache in a job that can read the
    # key: the script runs on the runner's own Python, standard library only.
    jobs = yaml.safe_load(WORKFLOW_TEXT)["jobs"]
    credentialed = {name: job for name, job in jobs.items() if "secrets." in json.dumps(job) or "environment" in job}
    assert list(credentialed) == ["merge"]
    for job in credentialed.values():
        # No container, services or job env: each could run third-party code or change the job's environment.
        assert set(job) <= {"runs-on", "timeout-minutes", "environment", "cache-mode", "steps"}
        steps = job["steps"]
        assert {s["uses"].split("@")[0] for s in steps if "uses" in s} <= FIRST_PARTY_ACTIONS
        assert [s["run"] for s in steps if "run" in s] == [MERGE_COMMAND]
        assert job["cache-mode"] == "none"
        # The token is minted last, just before the one step that uses it.
        mint, merge = steps[-2:]
        assert mint["uses"].startswith("actions/create-github-app-token@")
        assert merge["run"] == MERGE_COMMAND and "steps.mint.outputs.token" in merge["env"]["GH_TOKEN"]


def test_script_imports_only_the_standard_library():
    tree = ast.parse(SCRIPT.read_text())
    imports = {
        name.split(".")[0]
        for node in ast.walk(tree)
        for name in (
            [a.name for a in node.names] if isinstance(node, ast.Import)
            else [node.module or "."] if isinstance(node, ast.ImportFrom) and node.level == 0
            else ["."] if isinstance(node, ast.ImportFrom)
            else []
        )
    }
    assert imports and imports <= sys.stdlib_module_names


def test_workflow_token_has_only_the_writes_it_needs():
    perms = dict(re.findall(r"^\s+permission-([a-z-]+): (\w+)$", WORKFLOW_TEXT, re.M))
    assert perms == {"metadata": "read", "pull-requests": "write", "contents": "write"}


def test_workflow_key_only_in_main_only_environment():
    assert re.search(r"^    environment: dependabot-merger$", WORKFLOW_TEXT, re.M)
    assert WORKFLOW_TEXT.count("secrets.") == 1
    assert "secrets.DEPENDABOT_MERGER_PRIVATE_KEY" in WORKFLOW_TEXT
    assert "vars.DEPENDABOT_MERGER_APP_ID" in WORKFLOW_TEXT


def test_workflow_hourly_and_pinned():
    assert re.search(r'cron: "\d+ \* \* \* \*"', WORKFLOW_TEXT)
    uses = re.findall(r"uses: (\S+)", WORKFLOW_TEXT)
    assert uses and all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u) for u in uses)
    assert "persist-credentials: false" in WORKFLOW_TEXT


# --- whole-repository skips ------------------------------------------------

CHECKS = checks_rule({"context": "lint", "integration_id": 15368})
NFF = {"type": "non_fast_forward"}
INFO = {"default_branch": "main", "allow_squash_merge": True}


def approval_rule(dismiss=True, last_push=False, count=1, methods=("squash",)):
    return {
        "type": "pull_request",
        "parameters": {
            "required_approving_review_count": count,
            "dismiss_stale_reviews_on_push": dismiss,
            "require_last_push_approval": last_push,
            "allowed_merge_methods": list(methods),
        },
    }


# inspect_scout's rules on 2026-11-12, trimmed: a 1-approval rule that
# dismisses stale approvals, and a code-owner rule that requires none.
SCOUT_RULES = [
    approval_rule(methods=("merge", "squash", "rebase")),
    approval_rule(dismiss=False, count=0),
    CHECKS,
    NFF,
]


def test_inspect_scout_rules_pass():
    assert dm.repo_skip_reason(INFO, SCOUT_RULES, dm.required_checks(SCOUT_RULES)) is None
    last_push = [approval_rule(dismiss=False, last_push=True), CHECKS, NFF]
    assert dm.repo_skip_reason(INFO, last_push, dm.required_checks(last_push)) is None


@pytest.mark.parametrize(
    "info, rules, reason",
    [
        (INFO, [approval_rule()], "no required status checks on main"),
        # The approval may live in classic branch protection, which the rules omit.
        (INFO, [CHECKS, NFF], "no ruleset requires an approval"),
        (INFO, [approval_rule(dismiss=False, count=0), CHECKS, NFF], "no ruleset requires an approval"),
        (
            INFO,
            [approval_rule(), approval_rule(dismiss=False), CHECKS, NFF],
            "an approval rule neither dismisses stale approvals nor requires approval of the last push",
        ),
        (
            INFO,
            [approval_rule(), CHECKS | {"parameters": CHECKS["parameters"] | {"strict_required_status_checks_policy": True}}],
            "branches must be up to date before merging",
        ),
        (INFO, [*SCOUT_RULES, {"type": "merge_queue", "parameters": {}}], "merge queue"),
        # The default branch could move back, off a Dependabot commit's parent.
        (INFO, [r for r in SCOUT_RULES if r is not NFF], "no rule blocks non-fast-forward updates to main"),
        (INFO | {"allow_squash_merge": False}, SCOUT_RULES, "squash merging is not allowed"),
        (INFO, [approval_rule(methods=("merge",)), CHECKS, NFF], "squash merging is not allowed"),
    ],
)
def test_repo_skipped(info, rules, reason):
    assert dm.repo_skip_reason(info, rules, dm.required_checks(rules)) == reason


def test_unreadable_settings_are_logged_not_skipped(fake):
    # A read-only token may not see the allow_* fields.
    f = fake(prs=[])
    f.reads[f"repos/{REPO}"] = {"default_branch": "main"}
    assert dm.handle_repo(REPO, POLICY, live=False)
    assert f"{REPO}: this token cannot read whether squash merging is allowed; not checked" in dm.log_lines


def test_skipped_repo_gets_no_write(fake):
    f = fake(prs=[pr()], rules=[approval_rule(dismiss=False), CHECKS], labels=())
    assert dm.handle_repo(REPO, POLICY, live=True)
    assert f.writes == []
