"""Repository-wide checks.

An App installation token gets every permission the App holds unless the
step that mints it names fewer, so every mint step names its permissions.
The release steps ask for the Meridian Release Bot's two write permissions,
and only the job that names the caller's `release-please` environment reads
its key: the environment's branch policy is what keeps the key on the release
branch.

`tests.yml` runs on every pull request, with no paths filter, so its `pytest`
check can be a required check: GitHub leaves a required check pending on a PR
that a paths filter skips.

Dependabot leaves the self-pins alone (they are re-pinned by hand) and puts
every other action update, `astral-sh/setup-uv` included, in the weekly group
PR.

Run with `python3 -m pytest` from the repo root (needs pytest and PyYAML;
`.github/workflows/tests.yml` does the same in CI).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

GITHUB = Path(__file__).resolve().parents[1] / ".github"
APP_TOKEN = "actions/create-github-app-token@"
RELEASE_WORKFLOWS = (
    ".github/workflows/release-please-python.yml",
    ".github/workflows/release-please-vscode.yml",
)


def app_token_steps():
    """(file, step) for every create-github-app-token step in a workflow or action."""
    found = []
    for path in sorted([*GITHUB.glob("workflows/*.yml"), *GITHUB.parent.glob("*/action.yml")]):
        doc = yaml.safe_load(path.read_text())
        jobs = doc.get("jobs", {}).values() if "jobs" in doc else [doc.get("runs", {})]
        for job in jobs:
            for step in job.get("steps") or []:
                if step.get("uses", "").startswith(APP_TOKEN):
                    found.append((str(path.relative_to(GITHUB.parent)), step))
    return found


def test_every_app_token_names_its_permissions():
    steps = app_token_steps()
    assert {name for name, _ in steps} >= set(RELEASE_WORKFLOWS)  # the walk found them
    for name, step in steps:
        permissions = [key for key in step["with"] if key.startswith("permission-")]
        assert permissions, f"{name}: name the permissions the token needs"


def test_release_tokens_ask_for_the_release_apps_permissions():
    for name, step in app_token_steps():
        if name in RELEASE_WORKFLOWS:
            scoped = {k: v for k, v in step["with"].items() if k.startswith("permission-")}
            assert scoped == {"permission-contents": "write", "permission-pull-requests": "write"}, name


@pytest.mark.parametrize("name", RELEASE_WORKFLOWS)
def test_release_key_is_read_only_in_the_release_please_environment(name):
    text = (GITHUB.parent / name).read_text()
    doc = yaml.safe_load(text)
    assert doc["jobs"]["release-please"]["environment"] == "release-please"
    for job_name, job in doc["jobs"].items():
        if job_name != "release-please":
            assert "environment" not in job and "secrets." not in yaml.safe_dump(job), job_name
    secrets = doc.get("on", doc.get(True))["workflow_call"]["secrets"]
    assert set(secrets) == {"RELEASE_PLEASE_APP_ID", "RELEASE_PLEASE_APP_PRIVATE_KEY", "SLACK_APPROVALS_WEBHOOK_URL"}
    # The header's caller example passes each declared secret by name and nothing else.
    header = text.split("\non:\n", 1)[0]
    passed = re.findall(r"^#\s+(\w+): \$\{\{ secrets\.(\w+) \}\}$", header, re.M)
    assert all(arg == source for arg, source in passed), passed
    assert sorted(arg for arg, _ in passed) == sorted(secrets)


def test_the_tests_workflow_runs_on_every_pull_request():
    on = yaml.safe_load((GITHUB / "workflows" / "tests.yml").read_text())["on"]
    assert "pull_request" in on
    filters = set(on["pull_request"] or {}) & {"paths", "paths-ignore"}
    assert filters == set(), f"tests.yml pull_request has a {sorted(filters)} filter"


def test_dependabot_updates_the_vscode_publish_lock_file_after_the_cooldown():
    config = yaml.safe_load((GITHUB / "dependabot.yml").read_text())
    [npm] = [u for u in config["updates"] if u["package-ecosystem"] == "npm"]
    assert npm["directory"] == "/vscode-publish"
    assert npm["cooldown"] == {"default-days": 7}
    assert npm["commit-message"]["prefix"] == "ci"


def test_dependabot_skips_self_pins_and_groups_every_other_action():
    config = yaml.safe_load((GITHUB / "dependabot.yml").read_text())
    (actions,) = [u for u in config["updates"] if u["package-ecosystem"] == "github-actions"]
    assert {"dependency-name": "meridianlabs-ai/actions/*"} in actions["ignore"]
    assert actions["groups"]["github-actions"] == {"patterns": ["*"]}
