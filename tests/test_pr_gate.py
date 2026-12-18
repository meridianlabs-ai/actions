"""Tests for the PR gate (pr-gate/pr_gate.py and pr-gate/action.yml).

Ported from UKGovernmentBEIS/inspect_ai tests/test_pr_gate.py with the
script; its licence and copyright notice are in pr-gate/LICENSE-inspect_ai. No network: decision-core tests are pure logic, and the fetch and
enforcement layers run against a fake `gh` that records the calls.
"""

import importlib.util
import json
import pathlib
import re
import subprocess
import sys
from typing import Any

import pytest
import yaml

REPO = pathlib.Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location(
    "pr_gate", REPO / "pr-gate" / "pr_gate.py"
)
assert spec is not None and spec.loader is not None
pr_gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pr_gate)


LOCAL_REPO = "meridianlabs-ai/some_repo"
FOREIGN_REPO = "someone-else/their-fork"
POLICY = REPO / "policy"
ACTION = yaml.safe_load((REPO / "pr-gate" / "action.yml").read_text())


@pytest.fixture(autouse=True)
def settings(monkeypatch, tmp_path):
    """One repository's settings; a test changes what it is about."""
    shared = tmp_path / "shared-qualified.yml"
    shared.write_text("users:\n")
    monkeypatch.setattr(pr_gate, "POLICY_START", "2026-09-01T00:00:00Z")
    monkeypatch.setattr(pr_gate, "DOCS_GLOBS", pr_gate.DEFAULT_DOCS_GLOBS.split())
    monkeypatch.setattr(pr_gate, "ACCEPTED_ISSUE_REPOS", set())
    monkeypatch.setattr(pr_gate, "SHARED_QUALIFIED_FILE", shared)
    # The repository has no list of its own unless a test gives it one.
    monkeypatch.setattr(pr_gate, "local_qualified", lambda repo: None)
    return shared


def issue(labels=None, repo=LOCAL_REPO):
    """An open linked closing issue as fetch_ctx shapes it."""
    return {"repo": repo, "labels": labels or []}


def make_ctx(**overrides):
    ctx = {
        "repo": LOCAL_REPO,  # GH_REPO: the PR's base repository
        "author": "somebody",
        "author_id": 999999,
        "author_is_team": False,  # the permission lookup's answer
        "pr_labels": [],
        "files": [{"filename": "src/pkg/x.py", "additions": 40, "deletions": 3}],
        # open closing issues: [{"repo": nameWithOwner, "labels": [...]}]
        "linked_issues": [],
        "qualified_users": {111222},  # account ids from .github/qualified.yml
    }
    ctx.update(overrides)
    return ctx


# --- qualified.yml parsing (strict line format, numeric account ids) ---


def test_parse_qualified():
    text = "# comment\n\nusers:\n  - 111222\n  - 333444\n"
    users = pr_gate.parse_qualified(text)
    assert users == {111222, 333444}


def test_parse_qualified_non_numeric_entry_raises():
    with pytest.raises(ValueError, match="numeric"):
        pr_gate.parse_qualified("users:\n  - somelogin\n")


@pytest.mark.parametrize(
    "text",
    [
        "users:\n  -123\n",  # no space: YAML reads a negative number
        "users:\n  -\n",
        "users: [1, 2]\n",
        "Users:\n  - 1\n",
        "user:\n  - 1\n",
        "  - 1\nusers:\n",  # an entry above the key
        "users:\n  - 1\nother:\n  - 2\n",
        "users:\n  - 1 # who\n",
        "",
        "# only a comment\n",
    ],
)
def test_a_list_the_gate_cannot_read_whole_is_refused(text):
    # A line silently skipped is a person silently closed.
    with pytest.raises(ValueError, match="qualified.yml"):
        pr_gate.parse_qualified(text)


# What a YAML library reads differently from a loose line parser: each of
# these would hand the gate an id that the file, read as YAML, does not list.
LOOSER_THAN_YAML = [
    "users:\n  - 123\n    - 456\n",  # YAML: the one string "123 - 456"
    "users:\n    - 123\n  - 456\n",  # YAML: not a document at all
    "users:\n    - 123\n",  # four spaces where the header says two
    "users:\n - 123\n",
    "users:\n- 123\n",
    "users:\n\t- 123\n",
    "users:\n  \t- 123\n",
    "users:\n \t - 123\n",
    "users:\n  -\t123\n",
    "users:\n  -  123\n",
    "users:\n  - 0123\n",  # YAML: octal, the account 83
    "users:\n  - 0\n",
    "users:\n  - \u0661\u0662\u0663\n",  # digits to Python, a string to YAML
    "users:\n  - 123\u00a0\n",
    "users:\n  - 123\x0c  - 456\n",  # a form feed is not a line break
    "users:\n  - 123\u2028  - 456\n",
    "users:\n  - 123\x1c  - 456\n",
    "users:\n  - 123\t\n",  # YAML refuses a tab here; the header forbids one
    "users:\n  - 123 \t \n",
    "users:\t\n  - 123\n",
    "users:\n  - 123\n\t\n",
    "users:\n  - 123\n\t# note\n",
    # to YAML these separators end the comment, and 456 is listed
    "users:\n  - 123\n  # note\u2028  - 456\n",
    "users:\n  - 123\n  # note\u2029  - 456\n",
    "users:\n  - 123\n  # note\x85  - 456\n",
    "users:\n  - 123\n  # note\r  - 456\n",  # a bare carriage return
    "# top\u2028users:\n  - 123\n",
    "users:\n  - 123\n  # note\x00\n",
]


@pytest.mark.parametrize("text", LOOSER_THAN_YAML)
def test_an_entry_not_written_exactly_as_the_header_says_is_refused(text):
    with pytest.raises(ValueError, match="qualified.yml"):
        pr_gate.parse_qualified(text)


@pytest.mark.parametrize(
    "text",
    [
        "users:\n  - 1\n  - 22\n",
        "users:\r\n  - 1\r\n  - 22\r\n",
        "users:   \n  - 1  \n\n  # a note\n  - 22\n",
        "# top\nusers:\n# flush comment\n  - 1\n",
    ],
)
def test_what_the_gate_accepts_a_yaml_library_reads_the_same(text):
    assert pr_gate.parse_qualified(text) == set(yaml.safe_load(text)["users"])


def test_an_empty_list_is_the_key_alone():
    assert pr_gate.parse_qualified("# nobody yet\nusers:\n") == set()


# --- trivial carve-out ---


def test_file_matching_a_callers_docs_glob_is_trivial(monkeypatch):
    files = [
        {"filename": "docs/guide/_tools-basics.md", "additions": 1, "deletions": 1}
    ]
    assert not pr_gate.is_trivial(files)
    monkeypatch.setattr(pr_gate, "DOCS_GLOBS", ["README.md", "docs/*.md"])
    assert pr_gate.is_trivial(files)


def test_docs_globs_are_case_sensitive_and_match_the_whole_path():
    for filename in ["docs/x.QMD", "old/docs/x.qmd", "docs/x.qmd.py"]:
        assert not pr_gate.is_trivial(
            [{"filename": filename, "additions": 1, "deletions": 1}]
        )


def test_readme_typo_fix_is_trivial():
    assert pr_gate.is_trivial(
        [{"filename": "README.md", "additions": 1, "deletions": 1}]
    )


def test_trivial_docs_only_small_diff():
    files = [
        {"filename": "README.md", "additions": 2, "deletions": 1},
        {"filename": "docs/eval.qmd", "additions": 5, "deletions": 0},
    ]
    assert pr_gate.is_trivial(files)


def test_not_trivial_when_code_touched():
    files = [{"filename": "src/pkg/x.py", "additions": 1, "deletions": 0}]
    assert not pr_gate.is_trivial(files)


def test_not_trivial_when_diff_large():
    files = [{"filename": "README.md", "additions": 30, "deletions": 0}]
    assert not pr_gate.is_trivial(files)


def test_trivial_empty_file_list_is_not_trivial():
    assert not pr_gate.is_trivial([])


@pytest.mark.parametrize(
    "filename",
    [
        "docs/_quarto.yml",
        "docs/filters/callout.lua",
        "docs/scripts/build.py",
        "docs/js/site.js",
        "AGENTS.md",
        "CLAUDE.md",
        "src/other_pkg/AGENTS.md",
        "AGENTS.override.md",
        "GEMINI.md",
        "examples/skills/skills/disk-usage/SKILL.md",
        "CONTRIBUTING.md",
        "design/sandbox-trust-model.md",
        "src/pkg/README.md",
        "docs/AGENTS.md",
        "docs/guides/AGENTS.override.md",
        "docs/CHANGELOG.md",
        ".agents/skills/slow-tests/SKILL.md",
        ".github/pull_request_template.md",
    ],
)
def test_small_edit_outside_docs_prose_is_not_trivial(filename):
    files = [{"filename": filename, "additions": 1, "deletions": 1}]
    assert not pr_gate.is_trivial(files)
    v = pr_gate.decide(make_ctx(files=files))
    assert v.verdict == "close" and v.tier == "needs-issue"


def test_a_pure_rename_beside_a_small_docs_fix_is_not_trivial():
    # docs/guied.qmd -> docs/guide.qmd with nothing else in it, plus a
    # two-line README fix: the rename has no lines to measure.
    files = [
        {
            "filename": "docs/guide.qmd",
            "previous_filename": "docs/guied.qmd",
            "status": "renamed",
            "additions": 0,
            "deletions": 0,
        },
        {"filename": "README.md", "additions": 1, "deletions": 1},
    ]
    assert not pr_gate.is_trivial(files)
    assert pr_gate.decide(make_ctx(files=files)).tier == "needs-issue"


TRIVIAL_FINE_PRINT = (
    "Every file must have at least one added or deleted line. For a rename, "
    "both paths must count as docs."
)


def test_every_statement_of_the_docs_exception_carries_its_fine_print():
    texts = {
        "CONTRIBUTING.md": (POLICY / "CONTRIBUTING.md").read_text(),
        "AGENTS.md": (POLICY / "AGENTS.md").read_text(),
        "gate header": pr_gate.__doc__,
        "close comment": pr_gate.close_comment().partition("```agent-instructions")[0],
    }
    for where, text in texts.items():
        assert TRIVIAL_FINE_PRINT in " ".join(text.split()), where


def test_rename_from_code_into_docs_is_not_trivial():
    files = [
        {
            "filename": "docs/notes.qmd",
            "previous_filename": "src/pkg/x.py",
            "status": "renamed",
            "additions": 1,
            "deletions": 0,
        }
    ]
    assert not pr_gate.is_trivial(files)


def test_rename_within_docs_with_a_small_edit_is_trivial():
    files = [
        {
            "filename": "docs/new-name.qmd",
            "previous_filename": "docs/old-name.qmd",
            "status": "renamed",
            "additions": 1,
            "deletions": 1,
        }
    ]
    assert pr_gate.is_trivial(files)


@pytest.mark.parametrize(
    "change",
    [
        # mode change: GitHub reports no changed lines, as for a binary file
        {"filename": "docs/eval.qmd", "status": "changed"},
        # pure rename
        {
            "filename": "docs/b.qmd",
            "previous_filename": "docs/a.qmd",
            "status": "renamed",
        },
    ],
)
def test_change_without_changed_lines_is_not_trivial(change):
    files = [{"additions": 0, "deletions": 0, **change}]
    assert not pr_gate.is_trivial(files)


def usage_workflow(action=REPO / "pr-gate" / "action.yml"):
    """The caller workflow in an action.yml's header comment, parsed as YAML."""
    lines = action.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("#   on:"))
    body = []
    for line in lines[start:]:
        if not line.startswith("#   "):
            break
        body.append(line[4:])
    return yaml.safe_load("\n".join(body))


def test_gate_rechecks_when_files_or_body_change():
    # PyYAML reads the bare `on` key as True.
    types = usage_workflow()[True]["pull_request_target"]["types"]
    assert {"synchronize", "edited"} <= set(types)
    (step,) = ACTION["runs"]["steps"]
    # The gate reads the PR as it is now; of the event it takes the number.
    from_event = {k for k, v in step["env"].items() if "github.event." in v}
    assert from_event == {"PR_NUMBER"}
    assert step["env"]["PR_NUMBER"] == "${{ github.event.pull_request.number }}"
    assert step["env"]["EVENT_NAME"] == "${{ github.event_name }}"
    assert step["env"]["RUN_REF"] == "${{ github.ref }}"


def test_action_passes_everything_through_env_and_runs_its_own_script():
    (step,) = ACTION["runs"]["steps"]
    assert step["run"] == 'python3 "$GITHUB_ACTION_PATH/pr_gate.py"'
    assert step["env"]["POLICY_START"] == "${{ inputs.policy-start }}"
    assert step["env"]["DRY_RUN"] == "${{ inputs.dry-run }}"
    assert step["env"]["DOCS_GLOBS"] == "${{ inputs.docs-globs }}"
    assert step["env"]["ACCEPTED_ISSUE_REPOS"] == "${{ inputs.accepted-issue-repos }}"
    assert ACTION["inputs"]["policy-start"]["required"] is True
    # A caller that forgets the input must not close anything.
    assert ACTION["inputs"]["dry-run"]["default"] == "true"


def test_usage_checks_nothing_out():
    # The repository's own list is read through the API, from the default
    # branch as it is now, so the job has no working copy at all.
    job = usage_workflow()["jobs"]["gate"]
    (gate,) = job["steps"]
    assert gate["uses"].startswith("meridianlabs-ai/actions/pr-gate@")
    assert "checkout" not in (REPO / "pr-gate" / "action.yml").read_text()
    assert job["permissions"] == {
        "contents": "read",
        "pull-requests": "write",
        # read: the gate reads linked issues' labels and never writes to an
        # issue; labelling, commenting on and closing a PR need only
        # pull-requests: write
        "issues": "read",
    }
    assert usage_workflow()["permissions"] == {}


# --- decision core: pass if ANY check holds ---


def test_team_passes_as_qualified():
    v = pr_gate.decide(make_ctx(author_is_team=True))
    assert v.verdict == "pass" and v.tier == "qualified"


def test_collaborator_passes_as_qualified():
    v = pr_gate.decide(make_ctx(author_is_team=True))
    assert v.verdict == "pass" and v.tier == "qualified"


def test_listed_account_id_passes():
    v = pr_gate.decide(make_ctx(author_id=111222))
    assert v.verdict == "pass" and v.tier == "qualified"


def test_unlisted_account_id_fails():
    v = pr_gate.decide(make_ctx(author_id=31337))
    assert v.verdict == "close"


def test_qualified_label_passes():
    v = pr_gate.decide(make_ctx(pr_labels=["qualified"]))
    assert v.verdict == "pass" and v.tier == "qualified"


def test_prior_merge_history_grants_nothing():
    # There is deliberately no "established" tier: merged-PR history does not
    # exempt anyone from the accepted-issue requirement. (An obsolete ctx key
    # is ignored rather than honored.)
    v = pr_gate.decide(make_ctx(has_prior_nontrivial_merge=True))
    assert v.verdict == "close" and v.tier == "needs-issue"


def test_trivial_docs_pr_passes():
    v = pr_gate.decide(
        make_ctx(files=[{"filename": "README.md", "additions": 2, "deletions": 0}])
    )
    assert v.verdict == "pass" and v.tier == "trivial"


def test_accepted_linked_issue_passes():
    v = pr_gate.decide(make_ctx(linked_issues=[issue(["accepted"])]))
    assert v.verdict == "pass" and v.tier == "issue-approved"


def test_good_first_issue_implies_accepted():
    v = pr_gate.decide(make_ctx(linked_issues=[issue(["good first issue"])]))
    assert v.verdict == "pass" and v.tier == "issue-approved"


def test_unknown_author_no_issue_fails():
    v = pr_gate.decide(make_ctx())
    assert v.verdict == "close"
    assert v.tier == "needs-issue"


def test_linked_issue_without_accepted_fails():
    v = pr_gate.decide(make_ctx(linked_issues=[issue(["enhancement"])]))
    assert v.verdict == "close" and v.tier == "needs-issue"


# --- deferred veto: a deferred linked issue closes the PR for every
# automatic pass; only the human-vouched qualified tier goes through ---


def test_deferred_linked_issue_closes():
    v = pr_gate.decide(make_ctx(linked_issues=[issue(["deferred"])]))
    assert v.verdict == "close" and v.tier == "deferred"


def test_deferred_overrides_accepted_on_same_issue():
    v = pr_gate.decide(make_ctx(linked_issues=[issue(["accepted", "deferred"])]))
    assert v.verdict == "close" and v.tier == "deferred"


def test_deferred_overrides_trivial_carveout():
    v = pr_gate.decide(
        make_ctx(
            files=[{"filename": "README.md", "additions": 2, "deletions": 0}],
            linked_issues=[issue(["deferred"])],
        )
    )
    assert v.verdict == "close" and v.tier == "deferred"


def test_deferred_label_is_case_insensitive():
    v = pr_gate.decide(make_ctx(linked_issues=[issue(["Deferred"])]))
    assert v.verdict == "close" and v.tier == "deferred"


def test_team_passes_despite_deferred():
    v = pr_gate.decide(
        make_ctx(author_is_team=True, linked_issues=[issue(["deferred"])])
    )
    assert v.verdict == "pass" and v.tier == "qualified"


def test_listed_account_passes_despite_deferred():
    v = pr_gate.decide(make_ctx(author_id=111222, linked_issues=[issue(["deferred"])]))
    assert v.verdict == "pass" and v.tier == "qualified"


def test_qualified_label_passes_despite_deferred():
    v = pr_gate.decide(
        make_ctx(pr_labels=["qualified"], linked_issues=[issue(["deferred"])])
    )
    assert v.verdict == "pass" and v.tier == "qualified"


# --- mixed linked issues: any accepted issue passes, whoever filed what ---


def test_unaccepted_plus_other_accepted_issue_passes():
    v = pr_gate.decide(
        make_ctx(
            linked_issues=[
                issue(),
                issue(["accepted"]),
            ]
        )
    )
    assert v.verdict == "pass" and v.tier == "issue-approved"


def test_trivial_passes_despite_unaccepted_issue():
    v = pr_gate.decide(
        make_ctx(
            files=[{"filename": "README.md", "additions": 2, "deletions": 0}],
            linked_issues=[issue()],
        )
    )
    assert v.verdict == "pass" and v.tier == "trivial"


# --- repository provenance: only labels on issues in the PR's base repo
# grant acceptance or force deferral; a closing reference can point anywhere ---


def test_local_accepted_issue_passes():
    v = pr_gate.decide(make_ctx(linked_issues=[issue(["accepted"], repo=LOCAL_REPO)]))
    assert v.verdict == "pass" and v.tier == "issue-approved"


def test_local_deferred_issue_closes():
    v = pr_gate.decide(make_ctx(linked_issues=[issue(["deferred"], repo=LOCAL_REPO)]))
    assert v.verdict == "close" and v.tier == "deferred"


def test_foreign_accepted_issue_grants_nothing():
    v = pr_gate.decide(make_ctx(linked_issues=[issue(["accepted"], repo=FOREIGN_REPO)]))
    assert v.verdict == "close" and v.tier == "needs-issue"


def test_foreign_good_first_issue_grants_nothing():
    v = pr_gate.decide(
        make_ctx(linked_issues=[issue(["good first issue"], repo=FOREIGN_REPO)])
    )
    assert v.verdict == "close" and v.tier == "needs-issue"


def test_foreign_deferred_issue_does_not_veto():
    # A foreign `deferred` neither vetoes nor grants: the PR is judged as if
    # the issue were not linked (here: trivial carve-out still passes).
    v = pr_gate.decide(
        make_ctx(
            files=[{"filename": "README.md", "additions": 2, "deletions": 0}],
            linked_issues=[issue(["deferred"], repo=FOREIGN_REPO)],
        )
    )
    assert v.verdict == "pass" and v.tier == "trivial"


def test_foreign_deferred_alone_is_needs_issue_not_deferred():
    v = pr_gate.decide(make_ctx(linked_issues=[issue(["deferred"], repo=FOREIGN_REPO)]))
    assert v.verdict == "close" and v.tier == "needs-issue"


def test_local_accepted_with_foreign_deferred_passes():
    v = pr_gate.decide(
        make_ctx(
            linked_issues=[
                issue(["deferred"], repo=FOREIGN_REPO),
                issue(["accepted"], repo=LOCAL_REPO),
            ]
        )
    )
    assert v.verdict == "pass" and v.tier == "issue-approved"


def test_local_deferred_with_foreign_accepted_closes_as_deferred():
    v = pr_gate.decide(
        make_ctx(
            linked_issues=[
                issue(["accepted"], repo=FOREIGN_REPO),
                issue(["deferred"], repo=LOCAL_REPO),
            ]
        )
    )
    assert v.verdict == "close" and v.tier == "deferred"


def test_local_unaccepted_with_foreign_accepted_needs_issue():
    v = pr_gate.decide(
        make_ctx(
            linked_issues=[
                issue(["enhancement"], repo=LOCAL_REPO),
                issue(["accepted"], repo=FOREIGN_REPO),
            ]
        )
    )
    assert v.verdict == "close" and v.tier == "needs-issue"


def test_repo_comparison_is_case_insensitive():
    v = pr_gate.decide(
        make_ctx(
            repo="ukgovernmentbeis/inspect_ai",
            linked_issues=[issue(["accepted"], repo="UKGovernmentBEIS/Inspect_AI")],
        )
    )
    assert v.verdict == "pass" and v.tier == "issue-approved"


def test_issue_without_repo_provenance_grants_nothing():
    accepted = {"author": "issue-author", "labels": ["accepted"]}
    v = pr_gate.decide(make_ctx(linked_issues=[accepted]))
    assert v.verdict == "close" and v.tier == "needs-issue"


def test_issue_without_repo_provenance_does_not_veto():
    deferred = {"author": "issue-author", "repo": None, "labels": ["deferred"]}
    v = pr_gate.decide(make_ctx(linked_issues=[deferred]))
    assert v.verdict == "close" and v.tier == "needs-issue"


def test_team_passes_despite_foreign_issues():
    v = pr_gate.decide(
        make_ctx(
            author_is_team=True,
            linked_issues=[issue(["deferred"], repo=FOREIGN_REPO)],
        )
    )
    assert v.verdict == "pass" and v.tier == "qualified"


# --- close comment ---


def test_close_comment_has_marker_and_the_issue_door(monkeypatch):
    monkeypatch.setattr(pr_gate, "PROJECT_NAME", "Some Project")
    body = pr_gate.close_comment()
    assert pr_gate.COMMENT_MARKER in body
    assert "interest in Some Project" in body
    assert "../issues/new" in body and "`accepted`" in body
    assert "extension" not in body


def test_close_comment_sends_readers_to_the_checks_before_filing(monkeypatch):
    body = pr_gate.close_comment()
    human, _, agent = body.partition("```agent-instructions")
    assert human.index("What we accept") < human.index("../issues/new")
    assert "#what-we-accept" in human
    assert "Filing issues" in agent and "AGENTS.md" in agent
    assert "existing issue" in agent
    assert "only if" in agent


# Every place that tells someone to open a public issue also tells them a
# suspected vulnerability does not go there.
PRIVATE_ROUTE = "SECURITY.md"


@pytest.mark.parametrize("name", ["ISSUE_TEMPLATE.md", "CONTRIBUTING.md", "AGENTS.md"])
def test_policy_sends_a_suspected_vulnerability_to_private_reporting(name):
    text = " ".join((REPO / "policy" / name).read_text().split())
    assert "vulnerability" in text and PRIVATE_ROUTE in text
    assert "public issue" in text


def test_issue_template_says_so_before_it_asks_for_a_reproduction():
    text = (REPO / "policy" / "ISSUE_TEMPLATE.md").read_text()
    assert text.index(PRIVATE_ROUTE) < text.index("## Steps to reproduce")


def test_agent_policy_puts_the_private_route_ahead_of_the_filing_checks():
    text = (REPO / "policy" / "AGENTS.md").read_text()
    filing = text.index("## Filing issues")
    assert filing < text.index(PRIVATE_ROUTE, filing) < text.index("**No audits.**")


@pytest.mark.parametrize(
    "comment",
    [
        pr_gate.close_comment,
        pr_gate.deferred_close_comment,
        pr_gate.maintainer_only_close_comment,
    ],
)
def test_no_close_comment_sends_a_vulnerability_to_a_public_place(comment):
    # The deferred and maintainer-only messages ask for evidence as a comment
    # on the issue, which no issue template stands in front of.
    body = " ".join(comment().split())
    human, _, agent = body.partition("```agent-instructions")
    for part in (human, agent):
        assert "security vulnerability" in part and PRIVATE_ROUTE in part
        # ... and says so before it asks for anything in public: a reader
        # who stops at "comment on the linked issue and stop" has stopped
        asks = r"evidence|issues/new|open an issue|comment"
        before, _, after = part.partition("If you suspect a security vulnerability")
        assert "privately" in after and re.search(asks, after)
        assert not re.search(asks, before)


def test_shared_texts_name_the_private_route_before_the_issue_path():
    contributing = (REPO / "policy" / "CONTRIBUTING.md").read_text()
    assert contributing.index(PRIVATE_ROUTE) < contributing.index("Everyone else")
    agents = (REPO / "policy" / "AGENTS.md").read_text()
    assert agents.index(PRIVATE_ROUTE) < agents.index("**Accepted-issue check.**")


def test_close_comment_and_policy_agree_on_what_reopening_needs():
    body = " ".join(pr_gate.close_comment().split())
    human, _, agent = body.partition("```agent-instructions")
    # An outside author often cannot reopen a PR someone else closed, and
    # accepting the issue starts no run: a maintainer reopens it.
    reopen = (
        "Once a linked issue is accepted and none is deferred or "
        "maintainer-only, comment on the PR asking a maintainer to reopen it. "
        "The gate will check it again."
    )
    alias = "`good first issue` counts as `accepted`"
    assert reopen in human and alias in human
    assert "ask a maintainer to reopen" in agent and alias in agent
    assert "none is deferred or maintainer-only" in agent
    contributing = " ".join((POLICY / "CONTRIBUTING.md").read_text().split())
    assert reopen in contributing
    for text in (human, agent, contributing):
        assert "it will pass" not in text
        assert "Reopen once" not in text and "Reopen this PR" not in text


def test_close_comment_says_which_files_are_docs_and_where_issues_count(monkeypatch):
    monkeypatch.setattr(pr_gate, "DOCS_GLOBS", ["README.md", "guide/*.md"])
    human = " ".join(pr_gate.close_comment().split())
    assert "`README.md`, `guide/*.md`" in human
    assert "always welcome" not in human
    # local only: no other repository is named, and the short form is shown
    assert "an open issue in this repository that" in human
    assert "(`Fixes #NNN`)" in human and "owner/repo" not in human


def test_close_comment_names_the_other_repositories_whose_issues_count(monkeypatch):
    # Or someone with an accepted issue upstream files a duplicate here.
    repos = {"ukgovernmentbeis/inspect_ai", "meridianlabs-ai/inspect_scout"}
    monkeypatch.setattr(pr_gate, "ACCEPTED_ISSUE_REPOS", repos)
    human = " ".join(pr_gate.close_comment().split())
    assert (
        "in this repository, or in `meridianlabs-ai/inspect_scout` or `ukgovernmentbeis/inspect_ai`,"
        in human
    )
    assert "`Fixes owner/repo#NNN`" in human


def test_policy_says_which_closed_issues_still_count():
    text = " ".join((POLICY / "CONTRIBUTING.md").read_text().split())
    assert (
        "The gate counts open issues and issues closed as completed since the "
        "PR opened. A `deferred` or `maintainer-only` label on an issue closed "
        "since then still counts, whatever the reason it was closed. It "
        "ignores issues closed before the PR opened, including their `deferred` "
        "and `maintainer-only` labels."
    ) in text
    assert "Start from an open issue" in text


def test_policy_says_an_issue_elsewhere_can_count():
    sentence = (
        "Link an open, accepted issue in this repository or in another "
        "repository the project explicitly allows."
    )
    for name in ("CONTRIBUTING.md", "AGENTS.md"):
        assert sentence in " ".join((POLICY / name).read_text().split()), name


def test_label_descriptions_say_what_the_gate_does_with_them():
    labels = {
        l["name"]: l["description"]
        for l in json.loads((REPO / "labels.json").read_text())
    }
    assert "closed" in labels["deferred"] and labels["deferred"].startswith("Issues:")
    # not every outside PR: a listed author's, or one a maintainer labelled
    # `qualified`, passes a deferred or maintainer-only issue
    for name in ("deferred", "maintainer-only"):
        # The labels are synced before a repository enforces the rule.
        assert labels[name].endswith(
            "linked unqualified PRs are closed in enforcement mode"
        ), name
        assert len(labels[name]) <= 100, name  # GitHub's limit
        assert "outside" not in labels[name], name
    for who in ({"author_id": 111222}, {"pr_labels": ["qualified"]}):
        v = pr_gate.decide(make_ctx(linked_issues=[issue(["deferred"])], **who))
        assert v.verdict == "pass"
    assert pr_gate.decide(make_ctx(linked_issues=[issue(["deferred"])])).verdict == (
        "close"
    )
    assert "last" in labels["gate-dry-run"]  # the label is not taken off again


def test_agent_policy_says_good_first_issue_counts():
    alias = "`good first issue` counts as `accepted`"
    agents = " ".join((POLICY / "AGENTS.md").read_text().split())
    check = agents[
        agents.index("**Accepted-issue check.**") : agents.index("**Deferred check.**")
    ]
    assert alias in check
    drafts = agents[
        agents.index("draft or otherwise") - 400 : agents.index("draft or otherwise")
        + 200
    ]
    assert "`accepted` or `good first issue`" in drafts


def test_deferred_close_comment_is_distinct_and_marked():
    body = pr_gate.deferred_close_comment()
    assert pr_gate.COMMENT_MARKER in body
    assert "deferred" in body
    assert body != pr_gate.close_comment()


# --- grandfathering ---


def test_pr_created_before_policy_is_grandfathered():
    # POLICY_START is the day the repository adopted the rule; everything
    # open before it stays ungated even across stale-close/reopen cycles.
    assert pr_gate.is_grandfathered("2026-08-31T06:43:25Z")


def test_pr_created_after_policy_is_not_grandfathered():
    assert not pr_gate.is_grandfathered("2026-09-01T00:00:01Z")


def test_pr_created_at_policy_start_is_not_grandfathered():
    assert not pr_gate.is_grandfathered(pr_gate.POLICY_START)


# --- fetch layer: linked issues carry their repository ---


BOTH_MODES = pytest.mark.parametrize("dry_run", ["true", "false"])
LEGACY = {"none": "none", "read": "read", "triage": "read", "write": "write"}
LEGACY |= {"maintain": "write", "admin": "admin"}


def permission(level, user_id=999999):
    """GET /collaborators/{user}/permission, cut down to what the gate reads.

    `permission` is GitHub's base level, which reports triage as read and
    maintain as write; `role_name` is the role itself.
    """
    rank = ["pull", "triage", "push", "maintain", "admin"]
    held = {"none": -1, "read": 0, "triage": 1, "write": 2, "maintain": 3, "admin": 4}
    return {
        "permission": LEGACY[level],
        "role_name": level,
        "user": {
            "id": user_id,
            "permissions": {k: i <= held[level] for i, k in enumerate(rank)},
        },
    }


TEAM_OR_NOT = pytest.mark.parametrize(
    ("level", "team"),
    [
        ("admin", True),
        ("maintain", True),
        ("write", True),
        ("triage", True),
        # what everyone has on a public repository
        ("read", False),
        ("none", False),
    ],
)


@TEAM_OR_NOT
def test_team_is_whoever_holds_triage_or_more_right_now(level, team):
    assert pr_gate.is_team(permission(level)) is team


@TEAM_OR_NOT
def test_team_is_read_without_the_per_permission_flags(level, team):
    # GitHub's documented example answer has no `user.permissions`.
    answer = permission(level)
    del answer["user"]["permissions"]
    assert pr_gate.is_team(answer) is team


def test_githubs_documented_example_answer_is_team():
    example = {"permission": "admin", "role_name": "admin", "user": {"id": 1}}
    assert pr_gate.is_team(example) is True


def test_a_custom_role_counts_by_what_it_grants():
    answer = permission("triage")
    answer["role_name"] = "release-helper"
    assert pr_gate.is_team(answer) is True
    answer = permission("read")
    answer["role_name"] = "docs-reader"
    assert pr_gate.is_team(answer) is False


def custom_role_without(what):
    """A custom role that may inherit triage: GitHub reports its base as read."""
    answer = permission("triage")
    answer["role_name"] = "release-helper"
    if what == "flags":
        del answer["user"]["permissions"]
    else:
        del answer["user"]["permissions"]["triage"]
    return answer


@pytest.mark.parametrize(
    "answer",
    [
        {},
        {"user": None},
        {"permission": None, "user": {"permissions": None}},
        {"permission": "something-new", "role_name": "something-new"},
        custom_role_without("flags"),
        custom_role_without("triage flag"),
        {"permission": "read"},  # neither a role nor the flags
    ],
    ids=[
        "empty",
        "no-user",
        "nulls",
        "unknown",
        "custom-no-flags",
        "custom-no-triage",
        "bare-read",
    ],
)
def test_an_answer_that_settles_nothing_stops_the_run(answer):
    # Neither a qualifying role nor a plain read/none: not a reason to close.
    with pytest.raises(SystemExit, match="permission"):
        pr_gate.is_team(answer)


def test_fetch_ctx_asks_for_the_authors_current_permission(monkeypatch, tmp_path):
    asked = []

    def fake_gh_json(*args):
        asked.append(args[0])
        if args[0].endswith("/permission"):
            return permission("write")
        return no_issues(*args)

    monkeypatch.setattr(pr_gate, "gh_json", fake_gh_json)
    ctx = pr_gate.fetch_ctx(LOCAL_REPO, 42, "somebody", 999999)
    assert f"repos/{LOCAL_REPO}/collaborators/somebody/permission" in asked
    assert ctx["author_is_team"] is True


def test_permission_answer_for_another_account_stops_the_run(monkeypatch, tmp_path):
    # An old login can be taken by someone else after a rename.

    def fake_gh_json(*args):
        if args[0].endswith("/permission"):
            return permission("write", user_id=31337)
        return no_issues(*args)

    monkeypatch.setattr(pr_gate, "gh_json", fake_gh_json)
    with pytest.raises(SystemExit, match="account"):
        pr_gate.fetch_ctx(LOCAL_REPO, 42, "somebody", 999999)


def test_gate_looks_up_the_authors_login_as_it_is_now(monkeypatch):
    # The event still carries the login from before a rename.
    fake = FakeGitHub(make_ctx(), [], (live(HEAD_SHA, login="new-name"),))
    seen = []

    def fetch_ctx(repo, pr_number, author, author_id):
        seen.append(author)
        return fake.ctx

    monkeypatch.setattr(pr_gate, "fetch_ctx", fetch_ctx)
    monkeypatch.setattr(pr_gate, "gh_json", fake.gh_json)
    monkeypatch.setattr(pr_gate, "gh", fake.gh)
    gate_env(monkeypatch, make_ctx(author="old-name"), "opened", "true")
    assert pr_gate.main() == 0
    assert set(seen) == {"new-name"}  # the first decision and the recheck


def test_the_author_judged_is_the_one_the_pr_has_now(monkeypatch):
    # Nothing about the author comes from the event: a login renamed since
    # the event was made, or an event that is not about a PR at all, cannot
    # put another account in front of the list or the permission lookup.
    fake = FakeGitHub(make_ctx(), [], (live(HEAD_SHA, login="renamed", user_id=31337),))
    asked = []

    def fetch_ctx(repo, pr_number, author, author_id):
        asked.append((author, author_id))
        return make_ctx()

    monkeypatch.setattr(pr_gate, "fetch_ctx", fetch_ctx)
    monkeypatch.setattr(pr_gate, "gh_json", fake.gh_json)
    monkeypatch.setattr(pr_gate, "gh", fake.gh)
    gate_env(monkeypatch, make_ctx(), "opened", "true")
    assert pr_gate.main() == 0
    assert set(asked) == {("renamed", 31337)}


@BOTH_MODES
@pytest.mark.parametrize("what", ["flags", "triage flag"])
def test_a_custom_role_that_may_hold_triage_stops_the_run_without_a_write(
    monkeypatch, dry_run, what
):
    fake = FakeGitHub(make_ctx(), [])

    def gh_json(*args):
        if args[0].endswith("/permission"):
            return custom_role_without(what)
        return (
            fake.gh_json(*args) if args[0].endswith("/pulls/42") else no_issues(*args)
        )

    monkeypatch.setattr(pr_gate, "gh_json", gh_json)
    monkeypatch.setattr(pr_gate, "gh", fake.gh)
    gate_env(monkeypatch, make_ctx(), "opened", dry_run)
    with pytest.raises(SystemExit, match="permission"):
        pr_gate.main()
    assert fake.calls == []


def test_a_failed_permission_lookup_stops_the_run_without_a_write(monkeypatch):
    # No exemption and no close on a lookup that did not answer.
    fake = FakeGitHub(make_ctx(), [])

    def failing(*args):
        if args[0].endswith("/permission"):
            raise subprocess.CalledProcessError(1, "gh")
        return (
            fake.gh_json(*args) if args[0].endswith("/pulls/42") else no_issues(*args)
        )

    monkeypatch.setattr(pr_gate, "gh_json", failing)
    monkeypatch.setattr(pr_gate, "gh", fake.gh)
    gate_env(monkeypatch, make_ctx(), "opened", "false")
    with pytest.raises(subprocess.CalledProcessError):
        pr_gate.main()
    assert fake.calls == []


def test_the_event_s_author_association_is_not_read():
    (step,) = ACTION["runs"]["steps"]
    assert "PR_AUTHOR_ASSOC" not in step["env"]
    assert "author_association" not in (REPO / "pr-gate" / "action.yml").read_text()


PR_OPENED = "2026-09-15T12:00:00Z"


def graphql_response(nodes, more_issues=False, more_labels=False):
    for node in nodes:
        node["labels"].setdefault("pageInfo", {"hasNextPage": more_labels})
    refs = {"nodes": nodes, "pageInfo": {"hasNextPage": more_issues}}
    pr = {"createdAt": PR_OPENED, "closingIssuesReferences": refs}
    return {"data": {"repository": {"pullRequest": pr}}}


@pytest.mark.parametrize(
    "more", [{"more_issues": True}, {"more_labels": True}], ids=["issues", "labels"]
)
def test_linked_issues_or_labels_beyond_one_page_stop_the_run(
    monkeypatch, tmp_path, more
):
    # An `accepted` or a `deferred` the gate did not read could change the
    # verdict either way, so it decides nothing.
    one = node(["bug"])

    def fake_gh_json(*args):
        if args[0] == "graphql":
            return graphql_response([one], **more)
        return no_issues(*args)

    monkeypatch.setattr(pr_gate, "gh_json", fake_gh_json)
    with pytest.raises(SystemExit, match="more"):
        pr_gate.fetch_ctx(LOCAL_REPO, 42, "somebody", 999999)


def node(labels, state="OPEN", repo=LOCAL_REPO, closed_at=None, reason=None):
    if state == "CLOSED" and reason is None:
        reason = "COMPLETED"
    return {
        "state": state,
        "stateReason": reason,
        "closedAt": closed_at,
        "repository": {"nameWithOwner": repo},
        "labels": {"nodes": [{"name": name} for name in labels]},
    }


def linked(monkeypatch, tmp_path, nodes):

    def fake_gh_json(*args):
        if args[0] == "graphql":
            return graphql_response(nodes)
        return no_issues(*args)

    monkeypatch.setattr(pr_gate, "gh_json", fake_gh_json)
    return pr_gate.fetch_ctx(LOCAL_REPO, 42, "somebody", 999999)


def test_an_issue_closed_before_the_pr_was_opened_grants_nothing(monkeypatch, tmp_path):
    # Otherwise any old accepted issue is a pass for whoever links it.
    old = node(["accepted"], state="CLOSED", closed_at="2026-09-15T11:59:59Z")
    ctx = linked(monkeypatch, tmp_path, [old])
    assert ctx["linked_issues"] == []
    assert pr_gate.decide(ctx).tier == "needs-issue"


def test_an_issue_closed_while_the_pr_was_open_still_counts(monkeypatch, tmp_path):
    # Paired fixes: the ts-mono PR merges first and closes the issue both
    # link; the scout PR's next push must not find itself unlinked.
    closed = node(["accepted"], state="CLOSED", closed_at="2026-09-20T08:00:00Z")
    ctx = linked(monkeypatch, tmp_path, [closed])
    assert pr_gate.decide(ctx).tier == "issue-approved"


@pytest.mark.parametrize("reason", ["NOT_PLANNED", "DUPLICATE", None])
@pytest.mark.parametrize("label", ["accepted", "good first issue"])
def test_an_issue_closed_as_anything_but_completed_grants_nothing(
    monkeypatch, tmp_path, reason, label
):
    # A maintainer who closes an issue as not planned has withdrawn it,
    # whether or not the label was taken off.
    closed = node([label], state="CLOSED", closed_at="2026-09-20T08:00:00Z")
    closed["stateReason"] = reason
    ctx = linked(monkeypatch, tmp_path, [closed])
    assert pr_gate.decide(ctx).tier == "needs-issue"


@pytest.mark.parametrize("veto", ["deferred", "maintainer-only"])
@pytest.mark.parametrize("reason", ["NOT_PLANNED", "COMPLETED"])
def test_a_veto_on_an_issue_closed_during_the_pr_holds_whatever_the_reason(
    monkeypatch, tmp_path, veto, reason
):
    closed = node(
        [veto], state="CLOSED", closed_at="2026-09-20T08:00:00Z", reason=reason
    )
    ctx = linked(monkeypatch, tmp_path, [closed, node(["accepted"])])
    assert pr_gate.decide(ctx).tier == veto


def test_an_issue_that_only_vetoes_does_not_hide_another_s_acceptance(
    monkeypatch, tmp_path
):
    withdrawn = node(
        ["accepted"],
        state="CLOSED",
        closed_at="2026-09-20T08:00:00Z",
        reason="NOT_PLANNED",
    )
    ctx = linked(monkeypatch, tmp_path, [withdrawn, node(["accepted"])])
    assert pr_gate.decide(ctx).tier == "issue-approved"


def test_a_closed_issue_without_a_closing_time_grants_nothing(monkeypatch, tmp_path):
    ctx = linked(monkeypatch, tmp_path, [node(["accepted"], state="CLOSED")])
    assert ctx["linked_issues"] == []


def test_a_deferred_issue_closed_before_the_pr_does_not_veto(monkeypatch, tmp_path):
    old = node(["deferred"], state="CLOSED", closed_at="2026-01-01T00:00:00Z")
    nodes = [old, node(["accepted"])]
    ctx = linked(monkeypatch, tmp_path, nodes)
    assert pr_gate.decide(ctx).tier == "issue-approved"


def test_graphql_variables_are_sent_as_text(monkeypatch, tmp_path):
    # -F would turn a repository named `123` or `true` into a non-string.
    sent = []

    def fake_gh_json(*args):
        if args[0] == "graphql":
            sent.append(args)
        return no_issues(*args)

    monkeypatch.setattr(pr_gate, "gh_json", fake_gh_json)
    pr_gate.fetch_ctx("owner/123", 42, "somebody", 999999)
    (args,) = sent
    assert args[args.index("owner=owner") - 1] == "-f"
    assert args[args.index("name=123") - 1] == "-f"
    assert args[args.index("number=42") - 1] == "-F"


def test_pr_labels_are_read_a_full_page(monkeypatch, tmp_path):
    asked = []

    def fake_gh_json(*args):
        asked.append(args[0])
        return no_issues(*args)

    monkeypatch.setattr(pr_gate, "gh_json", fake_gh_json)
    pr_gate.fetch_ctx(LOCAL_REPO, 42, "somebody", 999999)
    assert f"repos/{LOCAL_REPO}/issues/42/labels?per_page=100" in asked


def test_the_action_always_uses_the_job_token():
    # The gate knows its own comment by `github-actions[bot]`.
    assert "github-token" not in ACTION["inputs"]
    (step,) = ACTION["runs"]["steps"]
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"


def test_linked_issue_labels_are_read_a_full_page_at_a_time(monkeypatch, tmp_path):
    queries = []

    def fake_gh_json(*args):
        if args[0] == "graphql":
            queries.append(args[2])
        return no_issues(*args)

    monkeypatch.setattr(pr_gate, "gh_json", fake_gh_json)
    pr_gate.fetch_ctx(LOCAL_REPO, 42, "somebody", 999999)
    (query,) = queries
    assert (
        "labels(first: 100)" in query and "closingIssuesReferences(first: 100)" in query
    )
    assert query.count("hasNextPage") == 2


def test_fetch_ctx_records_linked_issue_repository(monkeypatch, tmp_path):
    monkeypatch.setattr(pr_gate, "local_qualified", lambda repo: "users:\n  - 111222\n")

    def fake_gh_json(*args):
        if "/files" in args[0]:
            return [{"filename": "src/pkg/x.py", "additions": 1, "deletions": 0}]
        if "/labels" in args[0]:
            return [{"name": "Bug"}]
        if args[0].endswith("/permission"):
            return permission("read")
        assert args[0] == "graphql"
        return graphql_response(
            [
                {
                    "state": "OPEN",
                    "stateReason": None,
                    "closedAt": None,
                    "repository": {"nameWithOwner": LOCAL_REPO},
                    "labels": {"nodes": [{"name": "accepted"}]},
                },
                {
                    "state": "OPEN",
                    "stateReason": None,
                    "closedAt": None,
                    "repository": {"nameWithOwner": FOREIGN_REPO},
                    "labels": {"nodes": [{"name": "deferred"}]},
                },
            ]
        )

    monkeypatch.setattr(pr_gate, "gh_json", fake_gh_json)
    ctx = pr_gate.fetch_ctx(LOCAL_REPO, 42, "somebody", 999999)

    assert ctx["repo"] == LOCAL_REPO
    assert ctx["pr_labels"] == ["bug"]
    assert ctx["qualified_users"] == {111222}
    assert ctx["linked_issues"] == [
        {"repo": LOCAL_REPO, "labels": ["accepted"], "accepts": True},
        {"repo": FOREIGN_REPO, "labels": ["deferred"], "accepts": True},
    ]
    assert pr_gate.decide(ctx).tier == "issue-approved"


def test_fetch_ctx_lists_one_page_of_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(pr_gate, "local_qualified", lambda repo: "users:\n  - 111222\n")
    calls: list[tuple[str, ...]] = []

    def fake_gh_json(*args: str) -> Any:
        calls.append(args)
        if "/files" in args[0]:
            return [{"filename": "docs/index.qmd", "additions": 1, "deletions": 0}]
        if "/labels" in args[0]:
            return []
        return no_issues(*args)

    monkeypatch.setattr(pr_gate, "gh_json", fake_gh_json)
    pr_gate.fetch_ctx(LOCAL_REPO, 42, "somebody", 999999)

    assert [c for c in calls if "/files" in c[0]] == [
        (f"repos/{LOCAL_REPO}/pulls/42/files?per_page={pr_gate.FILES_PAGE_SIZE}",)
    ]
    assert pr_gate.FILES_PAGE_SIZE >= pr_gate.TRIVIAL_MAX_LINES


# --- enforcement: a close verdict closes the PR unless it changed during the
# run; the explanatory comment is skipped only when a reopened PR already has
# one, and only the gate's own comment counts as posted ---


def gate_comment(body=None):
    return {
        "user": {"login": pr_gate.COMMENT_AUTHOR, "type": "Bot"},
        "body": body if body is not None else pr_gate.close_comment(),
    }


def user_comment(login, body):
    return {"user": {"login": login, "type": "User"}, "body": body}


def test_is_gate_comment_requires_gate_author_and_marker():
    assert pr_gate.is_gate_comment(gate_comment())
    assert not pr_gate.is_gate_comment(gate_comment(body="unrelated bot output"))
    assert not pr_gate.is_gate_comment(
        user_comment("somebody", pr_gate.close_comment())
    )
    assert not pr_gate.is_gate_comment(
        user_comment("somebody", f"{pr_gate.COMMENT_MARKER} pasted marker")
    )
    assert not pr_gate.is_gate_comment({"body": pr_gate.close_comment()})
    assert not pr_gate.is_gate_comment({"user": None, "body": None})


HEAD_SHA = "a" * 40
FLAG = "gate-dry-run"


def live(
    sha,
    state="open",
    draft=False,
    body="Fixes #1",
    base="main",
    fork_pushed_at="2026-11-23T10:00:00Z",
    labels=(),
    login=None,
    user_id=None,
    default_branch="main",
    user_type="User",
    base_sha="c" * 40,
    created_at="2026-09-15T12:00:00Z",
    number=42,
):
    """The PR as GET /pulls/N returns it, with some of the fork metadata."""
    return {
        "number": number,
        "created_at": created_at,
        "head": {"sha": sha, "repo": {"pushed_at": fork_pushed_at}},
        "base": {
            "ref": base,
            "sha": base_sha,
            "repo": {"default_branch": default_branch},
        },
        "state": state,
        "draft": draft,
        "body": body,
        "labels": [{"name": name} for name in labels],
        # None: FakeGitHub fills in the author the run was started for
        "user": {"login": login, "id": user_id, "type": user_type},
    }


class FakeGitHub:
    """Stands in for the gate's `gh`/`gh_json` calls and records what it is told."""

    def __init__(self, ctx, comments, prs=(None,), later_ctxs=()):
        self.ctx = ctx
        # what the linked issues and labels look like on later reads; the
        # last one repeats, and an exception is raised instead of returned
        self.later_ctxs = list(later_ctxs)
        self.ctx_reads = 0
        self.comments = comments
        # successive answers for the live PR; the last one repeats
        self.prs = [pr or live(HEAD_SHA) for pr in prs]
        for pr in self.prs:
            user = pr["user"] = dict(pr["user"])
            user["login"] = user["login"] or ctx["author"]
            user["id"] = user["id"] or ctx["author_id"]
        self.calls: list[tuple[str, ...]] = []
        self.live_reads = 0

    def fetch_ctx(self, repo, pr_number, author, author_id):
        assert repo == self.ctx["repo"]
        self.ctx_reads += 1
        if self.ctx_reads == 1 or not self.later_ctxs:
            return self.ctx
        answer = self.later_ctxs[min(self.ctx_reads - 2, len(self.later_ctxs) - 1)]
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def gh_json(self, *args):
        if args[0].endswith("/pulls/42"):
            self.live_reads += 1
            return self.prs.pop(0) if len(self.prs) > 1 else self.prs[0]
        assert args[0].endswith("/comments"), args
        # the latest gate comment decides, so every page is read
        assert "--paginate" in args, args
        return self.comments

    def gh(self, *args):
        self.calls.append(args)

    @property
    def posted_comments(self):
        return [c for c in self.calls if c[1].endswith("/comments")]

    @property
    def closed(self):
        return any("state=closed" in c for c in self.calls)

    @property
    def labels_added(self):
        return [c[-1] for c in self.calls if c[1].endswith("/labels")]

    @property
    def labels_removed(self):
        return [c for c in self.calls if "DELETE" in c]


def run_gate(
    monkeypatch,
    ctx,
    comments=(),
    dry_run="false",
    prs=(None,),
    action="opened",
    later_ctxs=(),
):
    fake = FakeGitHub(ctx, list(comments), prs, later_ctxs)
    monkeypatch.setattr(pr_gate, "fetch_ctx", fake.fetch_ctx)
    monkeypatch.setattr(pr_gate, "gh_json", fake.gh_json)
    monkeypatch.setattr(pr_gate, "gh", fake.gh)
    gate_env(monkeypatch, ctx, action, dry_run)
    assert pr_gate.main() == 0
    return fake


def gate_env(monkeypatch, ctx, action, dry_run):
    monkeypatch.setenv("GH_REPO", ctx["repo"])
    monkeypatch.setenv("PR_NUMBER", "42")
    # `action` is no longer passed on: the gate takes only the PR's number
    # from the event.
    monkeypatch.setenv("EVENT_NAME", "pull_request_target")
    monkeypatch.setenv("DRY_RUN", dry_run)


def test_dry_run_logs_the_label_only_after_it_was_applied(monkeypatch, capsys):
    # The rollout reads this line as proof that this run wrote the label.
    run_gate(monkeypatch, make_ctx(), dry_run="true")
    assert "applied `gate-dry-run` to #42" in capsys.readouterr().out


def test_a_dry_run_that_leaves_the_pr_alone_logs_no_label(monkeypatch, capsys):
    run_gate(
        monkeypatch,
        make_ctx(),
        dry_run="true",
        prs=(live(HEAD_SHA), live(HEAD_SHA, base_sha="d" * 40)),
    )
    assert "applied" not in capsys.readouterr().out


def test_a_label_request_that_fails_logs_no_label(monkeypatch, capsys):
    fake = FakeGitHub(make_ctx(), [])
    monkeypatch.setattr(pr_gate, "fetch_ctx", fake.fetch_ctx)
    monkeypatch.setattr(pr_gate, "gh_json", fake.gh_json)

    def refuse(*args):
        raise subprocess.CalledProcessError(1, ["gh", *args])

    monkeypatch.setattr(pr_gate, "gh", refuse)
    gate_env(monkeypatch, make_ctx(), action="opened", dry_run="true")
    with pytest.raises(subprocess.CalledProcessError):
        pr_gate.main()
    assert "applied" not in capsys.readouterr().out


def test_enforcing_logs_the_comment_and_the_close_after_each(monkeypatch, capsys):
    run_gate(monkeypatch, make_ctx())
    out = capsys.readouterr().out
    assert out.index("commented on #42") < out.index("closed #42")


def test_close_verdict_comments_and_closes(monkeypatch):
    fake = run_gate(monkeypatch, make_ctx())
    assert len(fake.posted_comments) == 1
    assert pr_gate.COMMENT_MARKER in fake.posted_comments[0][-1]
    assert fake.closed


def test_deferred_close_uses_deferred_comment(monkeypatch):
    fake = run_gate(monkeypatch, make_ctx(linked_issues=[issue(["deferred"])]))
    assert len(fake.posted_comments) == 1
    assert fake.posted_comments[0][-1] == f"body={pr_gate.deferred_close_comment()}"
    assert fake.closed


def test_reopened_pr_with_gate_comment_is_closed_without_new_comment(monkeypatch):
    # The PR was closed by the gate once and reopened unchanged: close it
    # again, but do not repeat the explanation.
    fake = run_gate(
        monkeypatch, make_ctx(), comments=[gate_comment()], action="reopened"
    )
    assert fake.posted_comments == []
    assert fake.closed


@pytest.mark.parametrize("action", ["synchronize", "edited"])
def test_recheck_close_explains_itself_despite_an_earlier_gate_comment(
    monkeypatch, action
):
    # The PR was closed once, reopened with an accepted issue and passed; a
    # later push or edit made it fail again.
    fake = run_gate(
        monkeypatch,
        make_ctx(linked_issues=[issue(["deferred"])]),
        comments=[gate_comment()],
        action=action,
    )
    assert fake.posted_comments[0][-1] == f"body={pr_gate.deferred_close_comment()}"
    assert fake.closed


def test_failing_pr_is_left_for_the_newer_run_when_its_body_changed(monkeypatch):
    # An edit during the run may have linked an accepted issue.
    fake = run_gate(
        monkeypatch,
        make_ctx(),
        prs=(live(HEAD_SHA), live(HEAD_SHA, body="Fixes #2")),
    )
    assert not fake.closed
    assert fake.posted_comments == []


def test_failing_pr_is_left_for_the_newer_run_when_retargeted(monkeypatch):
    fake = run_gate(
        monkeypatch,
        make_ctx(),
        prs=(live(HEAD_SHA), live(HEAD_SHA, base="release/1.0")),
    )
    assert not fake.closed
    assert fake.posted_comments == []


def test_push_to_another_branch_of_the_fork_does_not_skip_the_close(monkeypatch):
    fake = run_gate(
        monkeypatch,
        make_ctx(),
        prs=(live(HEAD_SHA), live(HEAD_SHA, fork_pushed_at="2026-11-23T10:05:00Z")),
    )
    assert fake.closed
    assert len(fake.posted_comments) == 1


def test_failing_pr_endorsed_during_the_run_is_not_closed(monkeypatch):
    fake = run_gate(
        monkeypatch,
        make_ctx(),
        prs=(live(HEAD_SHA), live(HEAD_SHA, labels=["Qualified"])),
    )
    assert not fake.closed
    assert fake.posted_comments == []


def test_reopened_pr_without_gate_comment_explains_itself(monkeypatch):
    fake = run_gate(monkeypatch, make_ctx(), action="reopened")
    assert len(fake.posted_comments) == 1
    assert fake.closed


def test_unrelated_marker_comment_does_not_count_as_gate_comment(monkeypatch):
    # Someone else's comment carrying the marker is not the gate's output: the
    # gate still explains itself, and still closes.
    fake = run_gate(
        monkeypatch,
        make_ctx(),
        comments=[user_comment("somebody", pr_gate.close_comment())],
        action="reopened",
    )
    assert len(fake.posted_comments) == 1
    assert fake.closed


def test_gate_author_comment_without_marker_does_not_count(monkeypatch):
    fake = run_gate(
        monkeypatch,
        make_ctx(),
        comments=[gate_comment(body="some other bot output")],
        action="reopened",
    )
    assert len(fake.posted_comments) == 1
    assert fake.closed


def test_foreign_accepted_issue_is_enforced(monkeypatch):
    fake = run_gate(
        monkeypatch,
        make_ctx(linked_issues=[issue(["accepted"], repo=FOREIGN_REPO)]),
    )
    assert len(fake.posted_comments) == 1
    assert fake.posted_comments[0][-1] == f"body={pr_gate.close_comment()}"
    assert fake.closed


def test_pass_verdict_does_not_close(monkeypatch):
    fake = run_gate(monkeypatch, make_ctx(linked_issues=[issue(["accepted"])]))
    assert fake.posted_comments == []
    assert not fake.closed
    assert fake.labels_added == []


@BOTH_MODES
@pytest.mark.parametrize(
    "now",
    [
        live(HEAD_SHA, state="closed"),
        live(HEAD_SHA, draft=True),
        live("b" * 40),
        live(HEAD_SHA, body="Fixes #2"),
        live(HEAD_SHA, base="release"),
        live(HEAD_SHA, labels=("Qualified",)),
        live(HEAD_SHA, default_branch="next"),
        # the target branch moved: the file list read earlier may be a
        # different diff from the one the PR has now
        live(HEAD_SHA, base_sha="d" * 40),
    ],
    ids=[
        "closed",
        "draft",
        "head",
        "body",
        "base",
        "endorsed",
        "default-branch",
        "base-sha",
    ],
)
def test_a_pr_that_changed_during_the_run_gets_no_write(monkeypatch, dry_run, now):
    fake = run_gate(monkeypatch, make_ctx(), dry_run=dry_run, prs=(live(HEAD_SHA), now))
    assert fake.calls == []


@BOTH_MODES
@pytest.mark.parametrize(
    "who", [{"author_is_team": True}, {"author_id": 111222}], ids=["team", "listed"]
)
def test_a_qualified_pass_writes_nothing(monkeypatch, dry_run, who):
    # `qualified` passes a PR by itself from then on, so the gate never
    # applies it: someone whose access or listing ends is checked again on
    # their next push. Only a maintainer applies the label.
    fake = run_gate(monkeypatch, make_ctx(**who), dry_run=dry_run)
    assert fake.calls == []


# --- maintainer-only veto: a linked issue reserved for maintainers closes
# the PR for everyone below the qualified tier ---


def test_maintainer_only_linked_issue_closes():
    v = pr_gate.decide(make_ctx(linked_issues=[issue(["maintainer-only"])]))
    assert v.verdict == "close" and v.tier == "maintainer-only"


@pytest.mark.parametrize("other", ["accepted", "good first issue"])
def test_maintainer_only_overrides_acceptance_on_the_same_issue(other):
    v = pr_gate.decide(make_ctx(linked_issues=[issue([other, "maintainer-only"])]))
    assert v.verdict == "close" and v.tier == "maintainer-only"


def test_maintainer_only_overrides_a_second_accepted_issue():
    linked = [issue(["maintainer-only"]), issue(["accepted"])]
    v = pr_gate.decide(make_ctx(linked_issues=linked))
    assert v.verdict == "close" and v.tier == "maintainer-only"


def test_maintainer_only_overrides_trivial_carveout():
    v = pr_gate.decide(
        make_ctx(
            files=[{"filename": "README.md", "additions": 2, "deletions": 0}],
            linked_issues=[issue(["maintainer-only"])],
        )
    )
    assert v.verdict == "close" and v.tier == "maintainer-only"


def test_maintainer_only_label_is_case_insensitive():
    v = pr_gate.decide(make_ctx(linked_issues=[issue(["Maintainer-Only"])]))
    assert v.verdict == "close" and v.tier == "maintainer-only"


def test_deferred_is_reported_ahead_of_maintainer_only():
    v = pr_gate.decide(make_ctx(linked_issues=[issue(["maintainer-only", "deferred"])]))
    assert v.verdict == "close" and v.tier == "deferred"


@pytest.mark.parametrize(
    "who",
    [{"author_is_team": True}, {"author_id": 111222}, {"pr_labels": ["qualified"]}],
    ids=["team", "listed", "endorsed"],
)
def test_qualified_pr_passes_despite_maintainer_only(who):
    v = pr_gate.decide(make_ctx(linked_issues=[issue(["maintainer-only"])], **who))
    assert v.verdict == "pass" and v.tier == "qualified"


def test_foreign_maintainer_only_issue_does_not_veto():
    v = pr_gate.decide(
        make_ctx(linked_issues=[issue(["maintainer-only"], repo=FOREIGN_REPO)])
    )
    assert v.verdict == "close" and v.tier == "needs-issue"


def test_maintainer_only_in_a_named_repository_vetoes(monkeypatch):
    monkeypatch.setattr(pr_gate, "ACCEPTED_ISSUE_REPOS", {"otherorg/core"})
    linked = [issue(["maintainer-only"], repo="otherorg/core"), issue(["accepted"])]
    v = pr_gate.decide(make_ctx(linked_issues=linked))
    assert v.verdict == "close" and v.tier == "maintainer-only"


def test_maintainer_only_close_comment_is_distinct_and_marked():
    body = pr_gate.maintainer_only_close_comment()
    assert pr_gate.COMMENT_MARKER in body
    assert "maintainer-only" in body
    assert body != pr_gate.close_comment()
    assert body != pr_gate.deferred_close_comment()


def test_maintainer_only_close_uses_maintainer_only_comment(monkeypatch):
    fake = run_gate(monkeypatch, make_ctx(linked_issues=[issue(["maintainer-only"])]))
    assert len(fake.posted_comments) == 1
    assert (
        fake.posted_comments[0][-1] == f"body={pr_gate.maintainer_only_close_comment()}"
    )
    assert fake.closed


def test_maintainer_only_is_in_the_shared_text_and_the_labels():
    for name in ("CONTRIBUTING.md", "AGENTS.md"):
        assert "`maintainer-only`" in (POLICY / name).read_text(), name
    labels = json.loads((REPO / "labels.json").read_text())
    assert "maintainer-only" in {label["name"] for label in labels}


CHANGES = {
    "closed": live(HEAD_SHA, state="closed"),
    "draft": live(HEAD_SHA, draft=True),
    "head": live("b" * 40),
    "body": live(HEAD_SHA, body="Fixes #2"),
    "base": live(HEAD_SHA, base="release"),
    "endorsed": live(HEAD_SHA, labels=("qualified",)),
    "default-branch": live(HEAD_SHA, default_branch="next"),
    "base-sha": live(HEAD_SHA, base_sha="d" * 40),
}


@pytest.mark.parametrize("now", CHANGES.values(), ids=CHANGES.keys())
def test_a_change_while_the_comment_was_posted_prevents_the_close(monkeypatch, now):
    # The PR is read a third time, after the comment and just before closing.
    fake = run_gate(monkeypatch, make_ctx(), prs=(live(HEAD_SHA), live(HEAD_SHA), now))
    assert len(fake.posted_comments) == 1
    assert not fake.closed


@BOTH_MODES
def test_issue_accepted_before_the_first_write_prevents_it(monkeypatch, dry_run):
    accepted = make_ctx(linked_issues=[issue(["accepted"])])
    fake = run_gate(monkeypatch, make_ctx(), dry_run=dry_run, later_ctxs=[accepted])
    assert fake.calls == []


def test_issue_accepted_while_the_comment_was_posted_prevents_the_close(monkeypatch):
    # e.g. an inspect_ai issue a ts-mono PR links, labelled in those seconds
    monkeypatch.setattr(pr_gate, "ACCEPTED_ISSUE_REPOS", {"otherorg/core"})
    accepted = make_ctx(linked_issues=[issue(["accepted"], repo="otherorg/core")])
    fake = run_gate(monkeypatch, make_ctx(), later_ctxs=[make_ctx(), accepted])
    assert len(fake.posted_comments) == 1
    assert not fake.closed


def test_a_different_reason_to_close_prevents_the_write(monkeypatch):
    # The comment this run would post explains the wrong thing.
    deferred = make_ctx(linked_issues=[issue(["deferred"])])
    fake = run_gate(monkeypatch, make_ctx(), later_ctxs=[deferred])
    assert fake.calls == []


def test_an_incomplete_recheck_stops_before_the_close(monkeypatch):
    fake = FakeGitHub(make_ctx(), [], later_ctxs=[make_ctx(), SystemExit("more")])
    monkeypatch.setattr(pr_gate, "fetch_ctx", fake.fetch_ctx)
    monkeypatch.setattr(pr_gate, "gh_json", fake.gh_json)
    monkeypatch.setattr(pr_gate, "gh", fake.gh)
    gate_env(monkeypatch, make_ctx(), "opened", "false")
    with pytest.raises(SystemExit):
        pr_gate.main()
    # the comment went out before the lookup failed, and it stays
    assert len(fake.posted_comments) == 1
    assert not fake.closed
    assert not [c for c in fake.calls if "PATCH" in c]


def test_a_failed_lookup_is_not_said_to_leave_nothing_written():
    # A lookup can fail after the comment is posted: the promise is no
    # further writes, and the comment stays on the open PR.
    texts = {
        name: " ".join((REPO / name).read_text().split())
        for name in (
            "THREAT_MODEL.md",
            "pr-gate/pr_gate.py",
            "design/contribution-gate.md",
        )
    }
    threat = texts["THREAT_MODEL.md"]
    guarantee = (
        "A failed permission lookup stops further writes to that PR. Any "
        "comment already posted remains. A PR event job stops immediately. A "
        "daily or manual run continues with the other PRs and finishes with "
        "an error."
    )
    assert guarantee in threat
    assert guarantee in texts["design/contribution-gate.md"]
    assert "the job stops without further writes" not in threat
    assert "a lookup that fails ends the job with nothing written" not in threat
    script = texts["pr-gate/pr_gate.py"]
    assert "nothing written" not in script
    assert script.count("without further writes") >= 2
    assert "the run ends without further writes" not in script
    design = texts["design/contribution-gate.md"]
    assert "and nothing is written" not in design
    assert "the run stops with nothing written" not in design
    assert 'Every "stop with nothing written"' not in design
    assert "It writes nothing more if the verdict is no longer the same" in design


def test_an_unchanged_pr_is_read_again_just_before_it_is_closed(monkeypatch):
    fake = run_gate(monkeypatch, make_ctx())
    assert fake.closed
    assert fake.live_reads == 3 and fake.ctx_reads == 3


# --- only pull requests into the default branch ---


@BOTH_MODES
def test_pr_into_another_branch_is_left_alone(monkeypatch, dry_run):
    # GitHub ignores `Fixes #N` there, so an accepted fix would look unlinked.
    fake = run_gate(
        monkeypatch, make_ctx(), dry_run=dry_run, prs=(live(HEAD_SHA, base="release"),)
    )
    assert fake.calls == []


def test_pr_retargeted_to_the_default_branch_is_gated(monkeypatch):
    # Retargeting fires `edited`, which the caller listens for.
    assert "edited" in usage_workflow()[True]["pull_request_target"]["types"]
    fake = run_gate(monkeypatch, make_ctx(), action="edited")
    assert fake.closed


@pytest.mark.parametrize("value", ["False", "FALSE", " false", "no", "0", ""])
def test_only_the_literal_false_closes(monkeypatch, value):
    fake = run_gate(monkeypatch, make_ctx(), dry_run=value)
    assert fake.labels_added == ["labels[]=gate-dry-run"]
    assert fake.posted_comments == [] and not fake.closed


def test_an_unlisted_github_app_is_gated_like_anyone(monkeypatch):
    # No blanket pass for bots: automation qualifies by account id.
    bot = live(HEAD_SHA, login="some-app[bot]", user_type="Bot")
    fake = run_gate(monkeypatch, make_ctx(), prs=(bot,))
    assert fake.closed


def test_a_listed_account_passes_without_a_permission_lookup(
    monkeypatch, tmp_path, settings
):
    settings.write_text("users:\n  - 49699333\n")
    asked = []

    def fake_gh_json(*args):
        asked.append(args[0])
        return no_issues(*args)

    monkeypatch.setattr(pr_gate, "gh_json", fake_gh_json)
    ctx = pr_gate.fetch_ctx(LOCAL_REPO, 42, "dependabot[bot]", 49699333)
    assert pr_gate.decide(ctx).tier == "qualified"
    assert not any(url.endswith("/permission") for url in asked)


def test_the_shared_list_holds_the_automation_that_opens_prs():
    ids = pr_gate.parse_qualified((REPO / "qualified.yml").read_text())
    # dependabot[bot] and meridian-release-bot[bot]
    assert {49699333, 301467749} <= ids


def test_dry_run_labels_instead_of_closing(monkeypatch):
    fake = run_gate(monkeypatch, make_ctx(), dry_run="true")
    assert fake.labels_added == ["labels[]=gate-dry-run"]
    assert fake.posted_comments == []
    assert not fake.closed


def test_failing_pr_is_left_for_the_newer_run_when_its_head_moved(monkeypatch):
    fake = run_gate(monkeypatch, make_ctx(), prs=(live(HEAD_SHA), live("b" * 40)))
    assert not fake.closed
    assert fake.posted_comments == []


def test_gate_runs_only_on_open_ready_prs():
    condition = usage_workflow()["jobs"]["gate"]["if"]
    assert "github.event.pull_request.draft == false" in condition
    assert "github.event.pull_request.state == 'open'" in condition
    # the daily and manual runs are about no one PR, so they always run
    assert condition == (
        "github.event_name != 'pull_request_target' || "
        "(github.event.pull_request.draft == false && "
        "github.event.pull_request.state == 'open')"
    )


@pytest.mark.parametrize(
    "now",
    [live(HEAD_SHA, state="closed"), live(HEAD_SHA, draft=True)],
    ids=["closed", "draft"],
)
def test_queued_run_leaves_a_pr_that_is_no_longer_open_and_ready(monkeypatch, now):
    # The run was queued while the PR was open and ready; an earlier run
    # closed it, a maintainer closed it, or the author made it a draft.
    fake = run_gate(monkeypatch, make_ctx(), prs=(now,), action="edited")
    assert not fake.closed
    assert fake.posted_comments == []


# --- settings a repository passes in ---


def answers(user_id=999999):
    def gh_json(*args):
        if args[0].endswith("/permission"):
            return permission("read", user_id)
        return graphql_response([]) if args[0] == "graphql" else []

    return gh_json


no_issues = answers()


def test_issue_in_a_named_repository_counts_as_local(monkeypatch):
    monkeypatch.setattr(pr_gate, "ACCEPTED_ISSUE_REPOS", {"otherorg/core"})
    accepted = issue(["accepted"], repo="OtherOrg/Core")
    assert pr_gate.decide(make_ctx(linked_issues=[accepted])).tier == "issue-approved"
    deferred = issue(["deferred"], repo="otherorg/core")
    v = pr_gate.decide(make_ctx(linked_issues=[accepted, deferred]))
    assert v.verdict == "close" and v.tier == "deferred"
    # a repository nobody named still grants nothing
    foreign = issue(["accepted"], repo=FOREIGN_REPO)
    assert pr_gate.decide(make_ctx(linked_issues=[foreign])).tier == "needs-issue"


def test_shared_and_local_qualified_lists_are_merged(monkeypatch, tmp_path, settings):
    settings.write_text("users:\n  - 555\n")
    monkeypatch.setattr(pr_gate, "local_qualified", lambda repo: "users:\n  - 111222\n")
    monkeypatch.setattr(pr_gate, "gh_json", answers(555))
    ctx = pr_gate.fetch_ctx(LOCAL_REPO, 42, "somebody", 555)
    assert ctx["qualified_users"] == {555, 111222}
    assert pr_gate.decide(ctx).tier == "qualified"


class FakeProcess:
    def __init__(self, returncode, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def local_list(monkeypatch, process):
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        return process

    monkeypatch.undo()  # the real local_qualified, not the fixture's
    monkeypatch.setattr(pr_gate.subprocess, "run", run)
    return calls


def test_local_list_is_read_from_the_default_branch_as_it_is_now(monkeypatch):
    # Not from a checkout at the event's commit: a maintainer may have added
    # the author while the run was queued.
    calls = local_list(monkeypatch, FakeProcess(0, "users:\n  - 7\n"))
    assert pr_gate.local_qualified(LOCAL_REPO) == "users:\n  - 7\n"
    (cmd,) = calls
    assert cmd[:2] == ["gh", "api"]
    assert f"repos/{LOCAL_REPO}/contents/.github/qualified.yml" in cmd
    assert "Accept: application/vnd.github.raw" in cmd
    assert not any("ref=" in part for part in cmd)


def test_repository_without_a_local_list_has_none(monkeypatch):
    local_list(monkeypatch, FakeProcess(1, stderr="gh: Not Found (HTTP 404)"))
    assert pr_gate.local_qualified(LOCAL_REPO) is None


def test_a_local_list_that_cannot_be_read_stops_the_run(monkeypatch):
    local_list(monkeypatch, FakeProcess(1, stderr="gh: Server Error (HTTP 502)"))
    with pytest.raises(SystemExit, match="qualified.yml"):
        pr_gate.local_qualified(LOCAL_REPO)


def test_the_local_list_is_read_again_on_every_decision(monkeypatch, tmp_path):
    reads = []
    monkeypatch.setattr(
        pr_gate,
        "local_qualified",
        lambda repo: reads.append(repo) or "users:\n  - 999999\n",
    )
    monkeypatch.setattr(pr_gate, "gh_json", no_issues)
    for _ in range(2):
        assert pr_gate.fetch_ctx(LOCAL_REPO, 42, "somebody", 999999)[
            "qualified_users"
        ] == {999999}
    assert reads == [LOCAL_REPO, LOCAL_REPO]


def test_repository_without_its_own_list_uses_the_shared_one(
    monkeypatch, tmp_path, settings
):
    settings.write_text("users:\n  - 555\n")
    monkeypatch.setattr(pr_gate, "gh_json", answers(1))
    ctx = pr_gate.fetch_ctx(LOCAL_REPO, 42, "somebody", 1)
    assert ctx["qualified_users"] == {555}


@pytest.mark.parametrize(
    "roster",
    ["users:\n  - 456\t\n", "users:\n  - 123\n  # note\u2028  - 456\n"],
    ids=["tab", "separator-in-comment"],
)
def test_a_malformed_local_list_stops_the_run_while_it_is_still_reading(
    monkeypatch, settings, roster
):
    # Reading comes before the verdict, so nothing has been written.
    settings.write_text("users:\n  - 555\n")
    monkeypatch.setattr(pr_gate, "local_qualified", lambda repo: roster)
    monkeypatch.setattr(pr_gate, "gh_json", answers(1))
    with pytest.raises(ValueError, match="qualified.yml"):
        pr_gate.fetch_ctx(LOCAL_REPO, 42, "somebody", 456)


def test_a_misindented_local_list_stops_the_run_while_it_is_still_reading(
    monkeypatch, settings
):
    # 456 is the PR's author: read loosely, the second line would qualify
    # them. fetch_ctx runs before the verdict, so nothing has been written.
    settings.write_text("users:\n  - 555\n")
    monkeypatch.setattr(
        pr_gate, "local_qualified", lambda repo: "users:\n  - 123\n    - 456\n"
    )
    monkeypatch.setattr(pr_gate, "gh_json", answers(1))
    with pytest.raises(ValueError, match="qualified.yml"):
        pr_gate.fetch_ctx(LOCAL_REPO, 42, "somebody", 456)


def test_shipped_qualified_list_parses_and_sits_where_the_script_looks():
    shipped = REPO / "qualified.yml"
    ids = pr_gate.parse_qualified(shipped.read_text())
    # the file is YAML as well as the gate's line format, and both agree
    assert ids and ids == set(yaml.safe_load(shipped.read_text())["users"])
    script = (REPO / "pr-gate" / "pr_gate.py").resolve()
    assert script.parent.parent / "qualified.yml" == shipped.resolve()


@pytest.mark.parametrize(
    "start",
    [
        "",
        "2027-01-05",
        "2027-01-05T00:00:00+00:00",
        "soon",
        "2027-01-32T00:00:00Z",
        "2027-02-30T00:00:00Z",
        "2027-01-05T24:00:00Z",
    ],
)
def test_gate_refuses_to_run_without_a_well_formed_policy_start(monkeypatch, start):
    monkeypatch.setattr(pr_gate, "POLICY_START", start)
    fake = FakeGitHub(make_ctx(), [])
    monkeypatch.setattr(pr_gate, "gh_json", fake.gh_json)
    monkeypatch.setattr(pr_gate, "fetch_ctx", pytest.fail)
    with pytest.raises(SystemExit, match="POLICY_START"):
        pr_gate.main()


def test_gate_refuses_a_malformed_accepted_issue_repo(monkeypatch):
    monkeypatch.setattr(pr_gate, "ACCEPTED_ISSUE_REPOS", {"not-a-repo"})
    with pytest.raises(SystemExit, match="ACCEPTED_ISSUE_REPOS"):
        run_gate(monkeypatch, make_ctx())


def test_pr_opened_before_the_repositorys_start_is_left_alone(monkeypatch):
    monkeypatch.setattr(pr_gate, "POLICY_START", "2027-01-05T00:00:00Z")
    fake = run_gate(monkeypatch, make_ctx())  # created 2026-09-15
    assert fake.calls == []


# --- the stale closer ---


STALE = REPO / "stale-prs"


def test_stale_action_closes_prs_only_from_the_callers_start_date():
    action = yaml.safe_load((STALE / "action.yml").read_text())
    check, step = action["runs"]["steps"]
    # The date is checked first: a failed step stops a composite action.
    assert check["run"] == 'python3 "$GITHUB_ACTION_PATH/check_start_date.py"'
    assert check["env"] == {"START_DATE": "${{ inputs.start-date }}"}
    assert re.fullmatch(r"actions/stale@[0-9a-f]{40}", step["uses"])
    settings = step["with"]
    assert settings["days-before-issue-stale"] == -1
    assert settings["days-before-issue-close"] == -1
    # or a comment on an issue someone labelled `stale` would take the label off
    assert settings["remove-issue-stale-when-updated"] is False
    assert "remove-pr-stale-when-updated" not in settings
    assert "remove-stale-when-updated" not in settings
    assert (settings["days-before-pr-stale"], settings["days-before-pr-close"]) == (
        60,
        7,
    )
    assert settings["exempt-draft-pr"] is True
    assert settings["start-date"] == "${{ inputs.start-date }}"
    assert action["inputs"]["start-date"]["required"] is True
    # One input: the pinned action already defaults to the job token.
    assert list(action["inputs"]) == ["start-date"]
    assert "repo-token" not in settings


def check_start_date(env):
    return subprocess.run(
        [sys.executable, str(STALE / "check_start_date.py")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_stale_close_message_points_at_reopening_not_a_new_pr():
    # A new PR that only references the old one links no accepted issue, and
    # is opened after a paired fix may have closed the issue: the gate would
    # close it. Reopening keeps the PR's original date.
    (step,) = [
        s
        for s in yaml.safe_load((STALE / "action.yml").read_text())["runs"]["steps"]
        if "uses" in s
    ]
    message = " ".join(step["with"]["close-pr-message"].split())
    assert message == (
        "Closing this PR for inactivity. If you pick this up again, comment "
        "here and ask a maintainer to reopen this PR."
    )


def test_ported_files_carry_the_upstream_licence():
    notice = (REPO / "pr-gate" / "LICENSE-inspect_ai").read_text()
    assert "Copyright (c) 2024 UK AI Security Institute" in notice
    assert "Permission is hereby granted, free of charge" in notice
    assert "THE SOFTWARE IS PROVIDED" in notice
    for covered in ("pr-gate/pr_gate.py", "tests/test_pr_gate.py"):
        assert covered in notice
        assert "pr-gate/LICENSE-inspect_ai" in (REPO / covered).read_text()


def test_stale_usage_asks_for_no_more_than_it_uses():
    workflow = usage_workflow(STALE / "action.yml")
    assert workflow["permissions"] == {}
    job = workflow["jobs"]["stale"]
    (step,) = job["steps"]
    assert step["uses"].startswith("meridianlabs-ai/actions/stale-prs@")
    assert job["permissions"] == {
        # warning, labelling and closing a PR
        "pull-requests": "write",
        # read: actions/stale lists through the issues API, and every issue
        # setting is off, so it never writes to one
        "issues": "read",
    }


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"START_DATE": ""},
        {"START_DATE": "  "},
        {"START_DATE": "2027-01-05"},
        {"START_DATE": "2027-01-05T00:00:00+00:00"},
        {"START_DATE": "2027-01-32T00:00:00Z"},
        {"START_DATE": "soon"},
    ],
    ids=["missing", "blank", "spaces", "date-only", "offset", "impossible", "word"],
)
def test_stale_action_stops_without_a_real_utc_start_date(env):
    # actions/stale reads an empty start-date as "no cutoff": every old PR.
    result = check_start_date(env)
    assert result.returncode != 0
    assert "start-date" in result.stderr


def test_stale_action_goes_ahead_on_a_real_utc_start_date():
    assert check_start_date({"START_DATE": "2027-01-05T00:00:00Z"}).returncode == 0


# --- the policy text matches what the gate and the stale closer do ---


def test_policy_names_the_shared_roster_not_only_a_local_file():
    for name in ("CONTRIBUTING.md", "AGENTS.md"):
        text = " ".join((POLICY / name).read_text().split())
        assert "meridianlabs-ai/actions/blob/main/qualified.yml" in text, name
        # that link is the newest list; the gate reads the one at its pin,
        # so someone just added may not qualify here yet
        assert "[latest roster](" in text, name
        assert (
            "To check whether you qualify here, find the SHA after `pr-gate@` "
            "in this repository's gate workflow. Open `qualified.yml` in "
            "`meridianlabs-ai/actions` at that SHA."
        ) in text, name
        # the local file is optional, so the text does not link to it
        assert "](.github/qualified.yml)" not in text, name


def test_readme_tells_a_repository_to_copy_the_licence_with_the_text():
    readme = " ".join((REPO / "README.md").read_text().split())
    assert (
        "When copying the shared policy or issue template, also copy "
        "`pr-gate/LICENSE-inspect_ai` from the same commit to "
        "`LICENSE-inspect_ai` in your repository's root."
    ) in readme


def test_policy_states_the_stale_timing_the_action_uses():
    text = " ".join((POLICY / "CONTRIBUTING.md").read_text().split())
    assert "After 60 days of inactivity, a non-draft PR gets a warning" in text
    assert "no further activity for 7 days" in text


def test_policy_states_the_order_the_gate_decides_in():
    order = (
        "The gate passes PRs from qualified contributors and PRs a maintainer "
        "labels `qualified`. For other PRs, a linked `deferred` or "
        "`maintainer-only` issue overrides acceptance and the trivial docs "
        "exception."
    )
    for path in (POLICY / "CONTRIBUTING.md", POLICY / "AGENTS.md"):
        assert order in " ".join(path.read_text().split()), path.name
    # The README and the action point at the one full statement of the rule
    # for maintainers instead of repeating it.
    readme = " ".join((REPO / "README.md").read_text().split())
    assert "The rules are in the header of `pr-gate/pr_gate.py`" in readme
    assert "pr_gate.py's header" in ACTION["description"]
    # A maintainer's own PR against such an issue is not closed.
    assert "it will be closed" not in (POLICY / "AGENTS.md").read_text()


def test_readme_states_the_stale_cutoff_as_the_pinned_action_applies_it():
    # actions/stale skips a PR created exactly at start-date (strict compare).
    readme = " ".join((REPO / "README.md").read_text().split())
    assert "requests opened after `start-date`" in readme
    assert "on or after" not in readme


def test_policy_says_which_prs_the_rule_reaches_at_both_boundaries():
    # The gate takes a PR opened exactly at the cutoff; the pinned
    # actions/stale skips one (strict compare). The text says each as it is.
    text = " ".join((POLICY / "CONTRIBUTING.md").read_text().split())
    assert (
        "The gate checks PRs opened at or after this repository's policy start "
        "time. Stale warnings and closure for inactivity apply only to PRs "
        "opened after that time. Maintainers handle older PRs by hand."
    ) in text
    assert not pr_gate.is_grandfathered(pr_gate.POLICY_START)
    assert pr_gate.is_grandfathered("2000-01-01T00:00:00Z")
    agents = " ".join((POLICY / "AGENTS.md").read_text().split())
    assert "opened at or after this repository's policy start time" in agents


def test_ci_runs_on_main_for_every_file_these_tests_read():
    workflow = yaml.safe_load(
        (REPO / ".github" / "workflows" / "tests.yml").read_text()
    )
    paths = set(workflow["on"]["push"]["paths"])
    assert {
        "README.md",
        "THREAT_MODEL.md",
        "design/contribution-gate.md",
        "pr-gate/**",
        "stale-prs/**",
        "policy/**",
        "qualified.yml",
        "labels.json",
        "tests/**",
        ".github/workflows/tests.yml",
    } <= paths
    assert workflow["on"]["pull_request"] is None  # every PR, no filter


def test_policy_says_what_else_counts_as_accepted_and_where_the_gate_applies():
    text = " ".join((POLICY / "CONTRIBUTING.md").read_text().split())
    assert "`good first issue` counts as `accepted`" in text
    assert "default branch" in text
    assert "It checks PRs into the default branch only" in text
    # The text is published while the gate is still on trial, when a PR it
    # would close stays open with a label and no comment.
    assert (
        "In enforcement mode, PRs that aren't linked to one are closed "
        "automatically, with a comment explaining the way forward."
    ) in text
    assert (
        "In enforcement mode, such a PR is closed automatically, even when it "
        "also links an accepted issue."
    ) in text
    assert text.count("closed automatically") == 2
    assert (
        "During a dry run, the gate only adds the `gate-dry-run` label to PRs "
        "it would close, and takes it off a PR that passes again."
    ) in text
    assert "a maintainer handles the rest by hand" in text
    # The agent text makes the same promise no wider: the gate leaves other
    # targets, drafts and older PRs alone, and closes only when enforcing.
    agents = " ".join((POLICY / "AGENTS.md").read_text().split())
    assert (
        "The gate checks only non-draft PRs opened at or after this "
        "repository's policy start time that target the default branch. In "
        "enforcement mode it closes those PRs without an accepted issue unless "
        "an exception applies. Maintainers handle other targets by hand."
    ) in agents
    assert "PR will be closed automatically" not in agents
    assert "open the PR only after a maintainer accepts the issue" in agents


# --- the gate reads the PR itself: nothing but its number comes from the event ---


def test_pr_created_before_the_start_is_left_alone_by_its_live_date(monkeypatch):
    old = live(HEAD_SHA, created_at="2026-08-31T23:59:59Z")
    fake = run_gate(monkeypatch, make_ctx(), prs=(old,))
    assert fake.calls == [] and fake.ctx_reads == 0


def test_pr_closed_before_the_run_started_is_not_judged(monkeypatch):
    fake = run_gate(monkeypatch, make_ctx(), prs=(live(HEAD_SHA, state="closed"),))
    assert fake.calls == [] and fake.ctx_reads == 0


def test_an_event_the_gate_does_not_know_stops_the_run(monkeypatch):
    fake = FakeGitHub(make_ctx(), [])
    monkeypatch.setattr(pr_gate, "fetch_ctx", fake.fetch_ctx)
    monkeypatch.setattr(pr_gate, "gh_json", fake.gh_json)
    monkeypatch.setattr(pr_gate, "gh", fake.gh)
    gate_env(monkeypatch, make_ctx(), "opened", "false")
    monkeypatch.setenv("EVENT_NAME", "pull_request")
    with pytest.raises(SystemExit, match="pull_request_target, schedule"):
        pr_gate.main()
    assert fake.calls == [] and fake.live_reads == 0


# --- the dry-run label follows the verdict ---


@BOTH_MODES
def test_label_is_taken_off_a_pr_that_now_passes(monkeypatch, dry_run, capsys):
    passing = make_ctx(linked_issues=[issue(["accepted"])], pr_labels=[FLAG])
    labelled = live(HEAD_SHA, labels=["gate-dry-run"])
    fake = run_gate(monkeypatch, passing, dry_run=dry_run, prs=(labelled,))
    assert fake.calls == [
        (
            "api",
            "-X",
            "DELETE",
            f"repos/{passing['repo']}/issues/42/labels/gate-dry-run",
        )
    ]
    assert "removed `gate-dry-run` from #42" in capsys.readouterr().out


def test_label_stays_when_the_pr_changed_while_it_was_judged(monkeypatch):
    passing = make_ctx(linked_issues=[issue(["accepted"])], pr_labels=[FLAG])
    labelled = live(HEAD_SHA, labels=["gate-dry-run"])
    pushed = live("b" * 40, labels=["gate-dry-run"])
    fake = run_gate(monkeypatch, passing, prs=(labelled, pushed))
    assert fake.calls == []


def test_label_stays_when_the_pr_no_longer_passes_on_the_second_look(monkeypatch):
    passing = make_ctx(linked_issues=[issue(["accepted"])], pr_labels=[FLAG])
    labelled = live(HEAD_SHA, labels=["gate-dry-run"])
    fake = run_gate(
        monkeypatch,
        passing,
        dry_run="true",
        prs=(labelled,),
        later_ctxs=[make_ctx(pr_labels=[FLAG])],
    )
    assert fake.calls == []


def test_a_pr_passed_by_the_qualified_label_loses_the_dry_run_label(monkeypatch):
    endorsed = make_ctx(pr_labels=["qualified", FLAG])
    labelled = live(HEAD_SHA, labels=["gate-dry-run", "qualified"])
    fake = run_gate(monkeypatch, endorsed, prs=(labelled,))
    assert len(fake.labels_removed) == 1


def test_a_passing_pr_without_the_label_gets_no_write(monkeypatch):
    fake = run_gate(monkeypatch, make_ctx(linked_issues=[issue(["accepted"])]))
    assert fake.calls == [] and fake.ctx_reads == 1


def test_dry_run_does_not_label_a_pr_twice(monkeypatch, capsys):
    labelled = live(HEAD_SHA, labels=["Gate-Dry-Run"])
    fake = run_gate(
        monkeypatch, make_ctx(pr_labels=[FLAG]), dry_run="true", prs=(labelled,)
    )
    assert fake.calls == []
    assert "applied" not in capsys.readouterr().out


# --- the comment is keyed on the reason for the close, not on the event ---


def test_each_close_comment_names_its_reason():
    for tier, body in (
        ("needs-issue", pr_gate.close_comment()),
        ("deferred", pr_gate.deferred_close_comment()),
        ("maintainer-only", pr_gate.maintainer_only_close_comment()),
    ):
        assert pr_gate.comment_reason(gate_comment(body)) == tier
        assert body.startswith(pr_gate.COMMENT_MARKER + "\n")
    for tier in ("needs-issue", "deferred", "maintainer-only"):
        assert pr_gate.comment_for(tier).count("meridian-pr-gate-reason") == 1
    assert pr_gate.comment_reason(gate_comment(pr_gate.COMMENT_MARKER)) is None


@pytest.mark.parametrize("action", ["opened", "synchronize", "edited", "reopened"])
def test_a_close_for_the_reason_already_explained_is_not_explained_again(
    monkeypatch, action
):
    # e.g. the comment went out and the run stopped before the close
    fake = run_gate(monkeypatch, make_ctx(), comments=[gate_comment()], action=action)
    assert fake.posted_comments == []
    assert fake.closed


def test_the_latest_gate_comment_is_the_one_that_counts(monkeypatch):
    deferred = gate_comment(pr_gate.deferred_close_comment())
    fake = run_gate(monkeypatch, make_ctx(), comments=[gate_comment(), deferred])
    assert len(fake.posted_comments) == 1
    fake = run_gate(monkeypatch, make_ctx(), comments=[deferred, gate_comment()])
    assert fake.posted_comments == []


def test_someone_elses_later_comment_does_not_hide_the_gates_own(monkeypatch):
    fake = run_gate(
        monkeypatch,
        make_ctx(),
        comments=[gate_comment(), user_comment("somebody", "please reopen")],
    )
    assert fake.posted_comments == []


def test_a_gate_comment_from_before_reasons_were_recorded_is_repeated(monkeypatch):
    old = gate_comment(f"{pr_gate.COMMENT_MARKER}\n**Thanks** closing this PR")
    fake = run_gate(monkeypatch, make_ctx(), comments=[old])
    assert len(fake.posted_comments) == 1 and fake.closed


def test_a_reason_pasted_into_the_pr_by_someone_else_does_not_count(monkeypatch):
    fake = run_gate(
        monkeypatch,
        make_ctx(),
        comments=[user_comment("somebody", pr_gate.close_comment())],
    )
    assert len(fake.posted_comments) == 1


# --- the daily check: every open PR, from its live state ---


class Repo:
    """A repository of several open PRs, for the scheduled and manual runs."""

    def __init__(self, prs, default_branch="main"):
        # number -> (the PR as the API returns it, its ctx or an exception)
        self.prs = {pr["number"]: (pr, ctx) for pr, ctx in prs}
        self.default_branch = default_branch
        self.calls: list[tuple[str, ...]] = []
        self.judged: list[int] = []
        self.fail_writes_for: set[int] = set()
        self.listed = 0
        # successive readings of the open-PR list (see `reading`); the last
        # repeats, and none means every PR, whole
        self.listings: list[dict] = []
        self.detail_reads: list[int] = []
        # called with the PR's number before each read of one PR
        self.before_detail = lambda number: None

    def install(
        self, monkeypatch, event="schedule", ref="refs/heads/main", dry_run="true"
    ):
        monkeypatch.setattr(pr_gate, "fetch_ctx", self.fetch_ctx)
        monkeypatch.setattr(pr_gate, "gh_json", self.gh_json)
        monkeypatch.setattr(pr_gate, "gh", self.gh)
        monkeypatch.setenv("GH_REPO", "acme/widget")
        monkeypatch.setenv("EVENT_NAME", event)
        monkeypatch.setenv("RUN_REF", ref)
        monkeypatch.setenv("DRY_RUN", dry_run)
        monkeypatch.delenv("PR_NUMBER", raising=False)
        return self

    def fetch_ctx(self, repo, pr_number, author, author_id):
        self.judged.append(pr_number)
        ctx = self.prs[pr_number][1]
        if isinstance(ctx, BaseException):
            raise ctx
        assert (author, author_id) == (ctx["author"], ctx["author_id"])
        return ctx

    def gh_json(self, *args):
        path = args[0]
        if path == "repos/acme/widget":
            return {"default_branch": self.default_branch}
        if path == "graphql":
            return self.list_page(args)
        number = int(path.split("/")[4])
        if path.endswith("/comments"):
            return []
        assert path == f"repos/acme/widget/pulls/{number}", args
        self.detail_reads.append(number)
        self.before_detail(number)
        pr = self.prs[number][0]
        if isinstance(pr, BaseException):
            raise pr
        return pr

    def list_page(self, args):
        """One page of the open PRs, oldest first, by cursor."""
        query = next(a for a in args if a.startswith("query="))
        assert "pullRequests(" in query and "states: OPEN" in query, query
        assert "field: CREATED_AT, direction: ASC" in query, query
        assert "owner=acme" in args and "name=widget" in args, args
        assert "first=100" in args and "first: $first" in query, args
        after = next((a[6:] for a in args if a.startswith("after=")), None)
        if after is None:
            # a new reading starts
            self.listed += 1
            if not self.listings:
                self.current = reading([pr for pr, _ in self.prs.values()])
            elif len(self.listings) > 1:
                self.current = self.listings.pop(0)
            else:
                self.current = self.listings[0]
        rows = self.current["rows"]
        start = int(after or 0)
        page = rows[start : start + 100]
        total = self.current["total"]
        if isinstance(total, list):  # a count per page
            total = total[min(start // 100, len(total) - 1)]
        return {
            "data": {
                "repository": {
                    "defaultBranchRef": {
                        "name": self.current["default"] or self.default_branch
                    },
                    "pullRequests": {
                        "totalCount": len(rows) if total is None else total,
                        "pageInfo": {
                            "hasNextPage": start + 100 < len(rows),
                            "endCursor": str(start + 100),
                        },
                        "nodes": [
                            row
                            if row is None
                            else {
                                "number": row["number"],
                                **{
                                    theirs: row[ours]
                                    for ours, theirs in (
                                        ("draft", "isDraft"),
                                        ("created_at", "createdAt"),
                                    )
                                    if ours in row
                                },
                                **(
                                    {"baseRefName": row["base"]["ref"]}
                                    if row.get("base")
                                    else {}
                                ),
                            }
                            for row in page
                        ],
                    },
                }
            }
        }

    def gh(self, *args):
        number = int(next(a for a in args if a.startswith("repos/")).split("/")[4])
        if number in self.fail_writes_for:
            raise subprocess.CalledProcessError(1, ["gh", *args])
        self.calls.append(args)

    def labelled(self):
        return sorted(
            int(c[1].split("/")[4]) for c in self.calls if c[1].endswith("/labels")
        )

    def closed(self):
        return sorted(int(c[3].split("/")[4]) for c in self.calls if "PATCH" in c)


def reading(rows, total=None, default=None):
    """One reading of the open-PR list: its rows and the count it reports."""
    return {"rows": list(rows), "total": total, "default": default}


def open_pr(number, ctx=None, **fields):
    ctx = ctx if ctx is not None else make_ctx()
    if not isinstance(ctx, BaseException) and fields.get("labels"):
        # the labels lookup and the PR agree unless a test says otherwise
        ctx = {**ctx, "pr_labels": [name.lower() for name in fields["labels"]]}
    if isinstance(ctx, BaseException):
        return live(HEAD_SHA, number=number, login="someone", user_id=7, **fields), ctx
    pr = live(
        HEAD_SHA, number=number, login=ctx["author"], user_id=ctx["author_id"], **fields
    )
    return pr, ctx


ACCEPTED = {"linked_issues": [issue(["accepted"])]}


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
def test_daily_run_judges_every_open_pr_from_its_live_state(monkeypatch, event, capsys):
    repo = Repo(
        [
            open_pr(3),
            open_pr(5, make_ctx(**ACCEPTED)),
            open_pr(8, make_ctx(linked_issues=[issue(["deferred"])])),
        ]
    ).install(monkeypatch, event=event)
    assert pr_gate.main() == 0
    assert repo.judged[:1] == [3] and set(repo.judged) == {3, 5, 8}
    assert repo.labelled() == [3, 8]
    assert repo.closed() == []
    out = capsys.readouterr().out
    assert "applied `gate-dry-run` to #3" in out
    assert "daily check: judged 3 of 3 pull requests" in out


def test_daily_run_closes_when_enforcing(monkeypatch):
    repo = Repo([open_pr(3), open_pr(5, make_ctx(**ACCEPTED))]).install(
        monkeypatch, dry_run="false"
    )
    assert pr_gate.main() == 0
    assert repo.closed() == [3]
    assert repo.labelled() == []


def test_daily_run_leaves_drafts_older_prs_and_other_branches_alone(
    monkeypatch, capsys
):
    repo = Repo(
        [
            open_pr(1, created_at="2026-08-01T00:00:00Z"),
            open_pr(2, draft=True),
            open_pr(4, base="release"),
            open_pr(6),
        ]
    ).install(monkeypatch)
    assert pr_gate.main() == 0
    assert repo.judged.count(6) >= 1 and set(repo.judged) == {6}
    assert repo.labelled() == [6]
    assert "daily check: judged 1 of 1 pull requests" in capsys.readouterr().out


def test_daily_run_puts_back_a_label_a_maintainer_took_off(monkeypatch, capsys):
    # The rollout's proof that the daily run can write: the fork PR's label
    # is removed by hand and the next daily run must apply it again.
    repo = Repo([open_pr(9)]).install(monkeypatch)
    assert pr_gate.main() == 0
    assert repo.calls == [
        ("api", "repos/acme/widget/issues/9/labels", "-f", "labels[]=gate-dry-run")
    ]
    assert "applied `gate-dry-run` to #9" in capsys.readouterr().out


def test_daily_run_takes_the_label_off_a_pr_that_now_passes(monkeypatch):
    repo = Repo([open_pr(5, make_ctx(**ACCEPTED), labels=["gate-dry-run"])])
    repo.install(monkeypatch)
    assert pr_gate.main() == 0
    assert repo.calls == [
        ("api", "-X", "DELETE", "repos/acme/widget/issues/5/labels/gate-dry-run")
    ]


@pytest.mark.parametrize(
    "failure",
    [
        SystemExit("permission lookup settled nothing: {}"),
        subprocess.CalledProcessError(1, ["gh", "api"]),
        ValueError("qualified.yml line 3"),
        KeyError("closingIssuesReferences"),
    ],
)
def test_one_pr_that_cannot_be_judged_does_not_hide_the_others(
    monkeypatch, failure, capsys
):
    repo = Repo([open_pr(3, failure), open_pr(5), open_pr(7, failure)])
    repo.install(monkeypatch)
    assert pr_gate.main() == 1
    # nothing written for the PRs that failed; the quiet one is still reached
    assert repo.labelled() == [5]
    out = capsys.readouterr().out
    assert "could not judge #3" in out and "could not judge #7" in out
    assert "daily check: judged 1 of 3 pull requests; could not judge #3, #7" in out


def test_a_write_that_fails_for_one_pr_does_not_stop_the_next(monkeypatch, capsys):
    repo = Repo([open_pr(3), open_pr(5)]).install(monkeypatch)
    repo.fail_writes_for = {3}
    assert pr_gate.main() == 1
    assert repo.labelled() == [5]
    out = capsys.readouterr().out
    assert "applied `gate-dry-run` to #3" not in out
    assert "could not judge #3" in out


def test_a_failure_is_reported_on_one_line(monkeypatch, capsys):
    # Text from an API answer must not start a line of the job's log.
    Repo([open_pr(3, SystemExit("bad\n::error::forged"))]).install(monkeypatch)
    assert pr_gate.main() == 1
    lines = capsys.readouterr().out.splitlines()
    assert not [line for line in lines if line.startswith("::")]


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
@pytest.mark.parametrize(
    "ref", ["refs/heads/enable-gate", "refs/tags/main", "refs/pull/7/merge", "main", ""]
)
def test_a_run_no_pr_started_writes_only_from_the_default_branch(
    monkeypatch, event, ref
):
    repo = Repo([open_pr(3)]).install(
        monkeypatch, event=event, ref=ref, dry_run="false"
    )
    with pytest.raises(SystemExit, match="default branch"):
        pr_gate.main()
    assert repo.calls == [] and repo.judged == [] and repo.listed == 0
    assert repo.detail_reads == []


def test_the_default_branch_is_the_repositorys_own_now(monkeypatch):
    repo = Repo([open_pr(3)], default_branch="trunk")
    repo.prs[3][0]["base"] = {
        "ref": "trunk",
        "sha": "c" * 40,
        "repo": {"default_branch": "trunk"},
    }
    repo.install(monkeypatch, ref="refs/heads/trunk")
    assert pr_gate.main() == 0
    assert repo.labelled() == [3]
    repo.install(monkeypatch, ref="refs/heads/main")
    with pytest.raises(SystemExit, match="default branch"):
        pr_gate.main()


def test_daily_run_checks_its_settings_first(monkeypatch):
    repo = Repo([open_pr(3)]).install(monkeypatch)
    monkeypatch.setattr(pr_gate, "POLICY_START", "")
    with pytest.raises(SystemExit, match="POLICY_START"):
        pr_gate.main()
    assert repo.listed == 0


def test_a_pr_run_needs_no_branch_check(monkeypatch):
    # pull_request_target always uses the base branch's workflow file.
    monkeypatch.setenv("RUN_REF", "refs/heads/whatever")
    fake = run_gate(monkeypatch, make_ctx(), dry_run="true")
    assert fake.labels_added == ["labels[]=gate-dry-run"]


def test_usage_runs_daily_and_by_hand_as_well_as_on_prs():
    workflow = usage_workflow()
    on = workflow[True]
    assert set(on) == {"pull_request_target", "schedule", "workflow_dispatch"}
    (schedule,) = on["schedule"]
    minute, hour, *rest = schedule["cron"].split()
    assert rest == ["*", "*", "*"] and minute.isdigit() and hour.isdigit()
    assert minute != "0"  # the top of the hour is when schedules are delayed
    condition = workflow["jobs"]["gate"]["if"]
    assert condition.startswith("github.event_name != 'pull_request_target' || (")
    # one PR's runs queue behind each other; the daily run has its own queue
    assert workflow["concurrency"] == {
        "group": "pr-gate-${{ github.event.pull_request.number || 'daily' }}",
        "cancel-in-progress": False,
    }


def test_the_documents_describe_the_daily_check_as_it_is():
    def flat(name):
        return " ".join((REPO / name).read_text().split())

    design = flat("design/contribution-gate.md")
    assert "## The daily check" in design and "Planned next" not in design
    assert "is not taken off when" not in design
    # the design's sample caller is the one the action documents
    sample = yaml.safe_load(
        (REPO / "design" / "contribution-gate.md")
        .read_text()
        .split("```yaml\n")[1]
        .split("```")[0]
    )
    usage = usage_workflow()
    assert sample[True] == usage[True]
    assert sample["concurrency"] == usage["concurrency"]
    assert sample["jobs"]["gate"]["if"] == usage["jobs"]["gate"]["if"]
    assert sample["jobs"]["gate"]["permissions"] == usage["jobs"]["gate"]["permissions"]
    script = flat("pr-gate/pr_gate.py")
    assert "the label is not taken off" not in script
    assert "PR_AUTHOR" not in script and "PR_EVENT_ACTION" not in script
    assert "and once a day" in flat("policy/CONTRIBUTING.md")
    assert "the daily check" in flat("README.md")
    threat = flat("THREAT_MODEL.md")
    assert "Its number is the one value taken from the event" in threat
    assert "acts only when it is on the default branch" in threat


def test_daily_run_takes_the_oldest_pr_first(monkeypatch):
    # If the hour's API budget runs out, the PRs left are the newest, whose
    # own events judge them anyway.
    repo = Repo([open_pr(9), open_pr(3), open_pr(5)]).install(monkeypatch)
    assert pr_gate.main() == 0
    first_seen = list(dict.fromkeys(repo.judged))
    assert first_seen == [3, 5, 9]


def label_already_gone(monkeypatch, fake, gone=True):
    """Make the DELETE fail; the PR read after it has the label or not."""

    def gh(*args):
        if "DELETE" in args:
            fake.prs[:] = [live(HEAD_SHA, labels=[] if gone else ["gate-dry-run"])]
            for pr in fake.prs:
                pr["user"].update(login=fake.ctx["author"], id=fake.ctx["author_id"])
            raise subprocess.CalledProcessError(1, ["gh", *args])
        fake.calls.append(args)

    monkeypatch.setattr(pr_gate, "gh", gh)


def test_a_label_another_run_already_took_off_is_not_a_failure(monkeypatch, capsys):
    # The PR's own run and the daily check both see a labelled PR that now
    # passes; the second DELETE finds no label.
    passing = make_ctx(linked_issues=[issue(["accepted"])], pr_labels=[FLAG])
    fake = FakeGitHub(passing, [], (live(HEAD_SHA, labels=["gate-dry-run"]),))
    monkeypatch.setattr(pr_gate, "fetch_ctx", fake.fetch_ctx)
    monkeypatch.setattr(pr_gate, "gh_json", fake.gh_json)
    label_already_gone(monkeypatch, fake)
    gate_env(monkeypatch, passing, "opened", "true")
    assert pr_gate.main() == 0
    out = capsys.readouterr().out
    assert "removed" not in out and "already off #42" in out


def test_a_label_removal_that_fails_with_the_label_still_on_stops_the_run(
    monkeypatch, capsys
):
    passing = make_ctx(linked_issues=[issue(["accepted"])], pr_labels=[FLAG])
    fake = FakeGitHub(passing, [], (live(HEAD_SHA, labels=["gate-dry-run"]),))
    monkeypatch.setattr(pr_gate, "fetch_ctx", fake.fetch_ctx)
    monkeypatch.setattr(pr_gate, "gh_json", fake.gh_json)
    label_already_gone(monkeypatch, fake, gone=False)
    gate_env(monkeypatch, passing, "opened", "true")
    with pytest.raises(subprocess.CalledProcessError):
        pr_gate.main()
    assert "removed" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "forged", ["::error::x", "a ##[error]x", "##[group]x", "a\r::warning::x"]
)
def test_a_failure_report_cannot_carry_a_workflow_command(monkeypatch, capsys, forged):
    Repo([open_pr(3, SystemExit(forged))]).install(monkeypatch)
    assert pr_gate.main() == 1
    out = capsys.readouterr().out
    assert "::" not in out.replace("daily check: ", "") and "##[" not in out
    assert "\r" not in out


def test_the_documents_state_the_daily_checks_limits():
    design = " ".join((REPO / "design" / "contribution-gate.md").read_text().split())
    assert "stops the stale closer and the daily check" in design
    assert "without writing for an author who qualifies" not in design
    assert "**A PR that can never be judged.**" in design
    assert "**The daily check's API budget.**" in design
    assert "the worst case is the same comment posted twice" not in design
    script = " ".join((REPO / "pr-gate" / "pr_gate.py").read_text().split())
    assert "the worst case is the same comment posted twice" not in script


@BOTH_MODES
def test_endorsement_withdrawn_at_the_last_read_keeps_the_dry_run_label(
    monkeypatch, dry_run
):
    # `qualified` is the only reason the PR passes. Both reads of the labels
    # saw it; the PR as last read no longer carries it. Taking a label off
    # starts no run, so the flag must stay for the PR that now fails.
    endorsed = make_ctx(pr_labels=["qualified", FLAG])
    first = live(HEAD_SHA, labels=["gate-dry-run", "qualified"])
    last = live(HEAD_SHA, labels=["gate-dry-run"])
    fake = run_gate(monkeypatch, endorsed, dry_run=dry_run, prs=(first, last))
    assert fake.ctx_reads == 2
    assert fake.calls == []


def test_the_last_read_of_the_labels_is_the_one_judged(monkeypatch):
    # the same rule the other way: a label only the last read shows
    fake = run_gate(
        monkeypatch,
        make_ctx(),
        prs=(live(HEAD_SHA), live(HEAD_SHA, labels=["Qualified"])),
    )
    assert fake.calls == []
    # and a label that changes nothing about the verdict is no reason to stop
    fake = run_gate(
        monkeypatch,
        make_ctx(),
        prs=(live(HEAD_SHA), live(HEAD_SHA, labels=["bug"])),
    )
    assert fake.closed


# --- the dry-run label is judged on the newest reading of it ---


def test_flag_removed_after_the_first_read_is_put_back(monkeypatch, capsys):
    # A maintainer took `gate-dry-run` off between the first read of the PR
    # and the labels lookup. The PR still fails, so the flag goes back on.
    first = live(HEAD_SHA, labels=[FLAG])
    fake = run_gate(
        monkeypatch, make_ctx(), dry_run="true", prs=(first, live(HEAD_SHA))
    )
    assert fake.labels_added == ["labels[]=gate-dry-run"]
    assert "already labelled" not in capsys.readouterr().out


@BOTH_MODES
def test_flag_added_after_the_first_read_comes_off_a_passing_pr(monkeypatch, dry_run):
    passing = make_ctx(linked_issues=[issue(["accepted"])], pr_labels=[FLAG])
    prs = (live(HEAD_SHA), live(HEAD_SHA, labels=[FLAG]))
    fake = run_gate(monkeypatch, passing, dry_run=dry_run, prs=prs)
    assert len(fake.labels_removed) == 1


def test_a_flag_another_run_just_added_is_not_posted_again(monkeypatch, capsys):
    # The labels lookup saw no flag; the last read of the PR shows one.
    prs = (live(HEAD_SHA), live(HEAD_SHA, labels=[FLAG]))
    fake = run_gate(monkeypatch, make_ctx(), dry_run="true", prs=prs)
    assert fake.calls == []
    assert "applied" not in capsys.readouterr().out


@BOTH_MODES
def test_a_flag_gone_by_the_last_read_needs_no_removal(monkeypatch, dry_run, capsys):
    passing = make_ctx(linked_issues=[issue(["accepted"])], pr_labels=[FLAG])
    prs = (live(HEAD_SHA, labels=[FLAG]), live(HEAD_SHA))
    fake = run_gate(monkeypatch, passing, dry_run=dry_run, prs=prs)
    assert fake.calls == []
    assert "removed" not in capsys.readouterr().out


# --- the daily check holds to the branch it verified, and to a whole list ---


def rename_default_branch(repo, name):
    for pr, _ in repo.prs.values():
        pr["base"] = {"ref": name, "sha": "c" * 40, "repo": {"default_branch": name}}


def snapshot(repo):
    return reading([dict(pr) for pr, _ in repo.prs.values()])


@BOTH_MODES
def test_default_branch_renamed_after_the_list_stops_every_write(monkeypatch, dry_run):
    # GitHub moves open PRs to the renamed branch. The run is still on the
    # old one, with the old workflow file's settings.
    repo = Repo([open_pr(3), open_pr(5)]).install(monkeypatch, dry_run=dry_run)
    repo.listings = [snapshot(repo)]
    repo.before_detail = lambda number: rename_default_branch(repo, "trunk")
    with pytest.raises(SystemExit, match="default branch"):
        pr_gate.main()
    assert repo.calls == [] and repo.judged == []
    assert repo.detail_reads == [3]


def test_a_list_that_reports_another_default_branch_stops_the_run(monkeypatch):
    repo = Repo([open_pr(3)]).install(monkeypatch)
    repo.listings = [reading([pr for pr, _ in repo.prs.values()], default="trunk")]
    with pytest.raises(SystemExit, match="default branch"):
        pr_gate.main()
    assert repo.calls == [] and repo.judged == [] and repo.detail_reads == []


def test_default_branch_changed_midway_stops_the_prs_still_to_come(monkeypatch):
    repo = Repo([open_pr(3), open_pr(5)]).install(monkeypatch, dry_run="false")
    repo.listings = [snapshot(repo)]
    repo.before_detail = lambda number: (
        rename_default_branch(repo, "trunk") if number == 5 else None
    )
    with pytest.raises(SystemExit, match="default branch"):
        pr_gate.main()
    assert repo.closed() == [3]


@BOTH_MODES
def test_a_rename_seen_on_the_last_recheck_stops_the_run_at_once(monkeypatch, dry_run):
    # Not an ordinary "the PR changed" skip: the run ends in error there,
    # and the next PR is never read.
    repo = Repo([open_pr(3), open_pr(5)]).install(monkeypatch, dry_run=dry_run)
    repo.listings = [snapshot(repo)]
    repo.before_detail = lambda number: (
        rename_default_branch(repo, "trunk")
        if repo.detail_reads.count(3) == 2
        else None
    )
    with pytest.raises(SystemExit, match="default branch"):
        pr_gate.main()
    assert repo.calls == []
    assert 5 not in repo.detail_reads and 5 not in repo.judged


def test_a_rename_seen_after_a_failed_label_removal_stops_the_run(monkeypatch):
    labelled = open_pr(3, make_ctx(**ACCEPTED), labels=[FLAG])
    repo = Repo([labelled, open_pr(5)]).install(monkeypatch)
    repo.listings = [snapshot(repo)]
    repo.fail_writes_for = {3}
    repo.before_detail = lambda number: (
        rename_default_branch(repo, "trunk")
        if repo.detail_reads.count(3) == 3
        else None
    )
    with pytest.raises(SystemExit, match="default branch"):
        pr_gate.main()
    assert repo.calls == [] and 5 not in repo.detail_reads


def test_a_pr_event_run_does_not_hold_a_branch(monkeypatch):
    # It was not allowed in by its branch: pull_request_target always uses
    # the base branch's workflow file.
    fake = run_gate(
        monkeypatch,
        make_ctx(),
        prs=(live(HEAD_SHA, base="trunk", default_branch="trunk"),),
    )
    assert fake.closed


def test_a_list_row_without_its_details_is_judged_from_the_pr_itself(
    monkeypatch, capsys
):
    repo = Repo(
        [
            open_pr(3),
            open_pr(5, draft=True),
            open_pr(7, created_at="2026-08-01T00:00:00Z"),
        ]
    ).install(monkeypatch)
    repo.listings = [reading([{"number": n} for n in (3, 5, 7, 9)])]
    repo.prs[9] = (subprocess.CalledProcessError(1, ["gh", "api"]), make_ctx())
    assert pr_gate.main() == 1
    assert repo.labelled() == [3]
    out = capsys.readouterr().out
    assert "#5: closed or a draft" in out and "#7: created" in out
    assert "could not judge #9" in out
    assert "daily check: judged 3 of 4 pull requests; could not judge #9" in out


def test_a_row_is_set_aside_only_on_what_it_says(monkeypatch):
    repo = Repo([open_pr(3), open_pr(5)]).install(monkeypatch)
    repo.listings = [
        reading(
            [
                {"number": 3, "draft": None, "created_at": None, "base": None},
                {"number": 5, "draft": True},
            ]
        )
    ]
    assert pr_gate.main() == 0
    assert repo.labelled() == [3]


def test_a_row_that_names_no_pr_stops_the_run_before_any_write(monkeypatch):
    repo = Repo([open_pr(3)]).install(monkeypatch)
    repo.listings = [reading([repo.prs[3][0], None])]
    with pytest.raises(SystemExit, match="kept changing"):
        pr_gate.main()
    assert repo.calls == [] and repo.judged == []


def rows(numbers):
    return [open_pr(n)[0] for n in numbers]


def listed(monkeypatch, *readings):
    numbers = sorted({row["number"] for r in readings for row in r["rows"]})
    repo = Repo([open_pr(n) for n in numbers]).install(monkeypatch)
    repo.listings = list(readings)
    return repo


FULL = list(range(1, 103))
WITHOUT_2 = [n for n in FULL if n != 2]


def test_the_list_is_read_by_cursor_oldest_first(monkeypatch):
    repo = listed(monkeypatch, reading(rows(FULL)))
    assert pr_gate.main() == 0
    # more than one page: two readings in a row must name the same PRs
    assert repo.listed == 2 and repo.labelled() == FULL


def test_a_reading_that_misses_a_pr_the_count_includes_is_read_again(monkeypatch):
    # 102 open PRs; the reading returns 101 of them and says there are 102.
    repo = listed(monkeypatch, reading(rows(WITHOUT_2), total=102), reading(rows(FULL)))
    assert pr_gate.main() == 0
    assert repo.listed == 3
    assert repo.labelled() == FULL  # #2 is reached, once


def test_readings_that_agree_with_each_other_and_not_with_the_count_fail(monkeypatch):
    # The same PR left out of every reading: two readings that match are
    # not evidence that the list is whole.
    repo = listed(monkeypatch, reading(rows(WITHOUT_2), total=102))
    repo.prs[2] = open_pr(2)
    with pytest.raises(SystemExit, match="kept changing"):
        pr_gate.main()
    assert repo.listed == pr_gate.LIST_READINGS
    assert repo.calls == [] and repo.judged == [] and repo.detail_reads == []


def test_a_count_that_moved_while_the_pages_were_read_is_read_again(monkeypatch):
    # a PR closed or opened between two pages
    repo = listed(
        monkeypatch, reading(rows(FULL), total=[103, 102]), reading(rows(FULL))
    )
    assert pr_gate.main() == 0
    assert repo.listed == 3


def test_a_pr_listed_twice_is_not_judged_twice(monkeypatch):
    repo = listed(monkeypatch, reading(rows([*FULL, 100])), reading(rows(FULL)))
    assert pr_gate.main() == 0
    assert repo.listed == 3 and repo.labelled() == FULL


def test_a_short_list_is_checked_against_its_count_too(monkeypatch):
    repo = listed(monkeypatch, reading(rows([3]), total=2), reading(rows([3, 4])))
    assert pr_gate.main() == 0
    assert repo.listed == 2 and repo.labelled() == [3, 4]


def test_a_swap_that_keeps_the_count_is_caught_by_the_second_reading(monkeypatch):
    # Page one returned #2..#101. Before page two, #2 closed and #1 reopened
    # behind the cursor: both pages report 101 open PRs and #1 is not named.
    swapped = reading(rows([n for n in FULL if n != 1]))
    settled = reading(rows(WITHOUT_2))
    repo = listed(monkeypatch, swapped, settled)
    assert pr_gate.main() == 0
    assert repo.listed == 3
    labelled = repo.labelled()
    assert 1 in labelled and 2 not in labelled and len(labelled) == 101


def test_readings_that_match_the_count_and_not_each_other_fail(monkeypatch):
    one = reading(rows([n for n in FULL if n != 1]))
    other = reading(rows(WITHOUT_2))
    repo = listed(monkeypatch, one, other, one, other)
    with pytest.raises(SystemExit, match="kept changing"):
        pr_gate.main()
    assert repo.listed == pr_gate.LIST_READINGS
    assert repo.calls == [] and repo.judged == [] and repo.detail_reads == []


def test_a_bad_reading_between_two_that_agree_does_not_count(monkeypatch):
    # consecutive means consecutive: the pair must be next to each other
    good = reading(rows(FULL))
    bad = reading(rows(FULL), total=[102, 101])
    repo = listed(monkeypatch, good, bad, good, bad)
    with pytest.raises(SystemExit, match="kept changing"):
        pr_gate.main()
    assert repo.calls == []


def test_a_one_page_list_needs_one_whole_reading(monkeypatch):
    repo = Repo([open_pr(3)]).install(monkeypatch)
    assert pr_gate.main() == 0
    assert repo.listed == 1


def test_a_list_that_never_settles_stops_the_run_before_any_write(monkeypatch):
    repo = listed(monkeypatch, reading(rows(FULL), total=[102, 101]))
    with pytest.raises(SystemExit, match="kept changing"):
        pr_gate.main()
    assert repo.listed == pr_gate.LIST_READINGS
    assert repo.calls == [] and repo.judged == []


def test_the_documents_say_how_the_daily_check_reads_its_list():
    design = " ".join((REPO / "design" / "contribution-gate.md").read_text().split())
    assert "Two rules for that run:" not in design
    assert "**A list that is whole, or a red run.**" in design
    assert pr_gate.LIST_READINGS == 4
    assert "The list is read up to four times" in design
    assert "two readings in a row name the same" not in design
    assert "equals the count of open PRs GitHub reports" in design
    assert "A matching count does not prove the list complete" in design
    assert "has missed none" not in design
    assert "stops there with an error and no further write" in design
    script = " ".join((REPO / "pr-gate" / "pr_gate.py").read_text().split())
    assert "until two readings name the same PRs" not in script
