"""Repository-wide checks.

An App installation token gets every permission the App holds unless the
step that mints it names fewer, so every mint step names its permissions.
The release steps ask for the Meridian Release Bot's two write permissions.

`tests.yml` runs on every pull request, with no paths filter, so its `pytest`
check can be a required check: GitHub leaves a required check pending on a PR
that a paths filter skips.

The provider API keys and the Slack bot token are secrets of environments
that only `main` may use, so a run on another branch cannot read them. Every
job that references one declares the environment that holds it, and the
table below pins each such job.

Dependabot leaves the self-pins alone (they are re-pinned by hand) and puts
every other action update, `astral-sh/setup-uv` included, in the weekly group
PR.

Run with `python3 -m pytest` from the repo root (needs pytest and PyYAML;
`.github/workflows/tests.yml` does the same in CI).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

GITHUB = Path(__file__).resolve().parents[1] / ".github"
APP_TOKEN = "actions/create-github-app-token@"
RELEASE_WORKFLOWS = (
    ".github/workflows/release-please-python.yml",
    ".github/workflows/release-please-vscode.yml",
)

# The secrets only `main` may read, by the environment that holds them. The
# environments' deployment branch policies (only `main`) are repository
# settings.
MAIN_ONLY_SECRETS = {
    "provider-api-keys": re.compile(r"[A-Z0-9_]+_API_KEY"),
    "slack-bot": re.compile(r"SLACK_BOT_TOKEN|SLACK_CHANNEL_ID[A-Z0-9_]*"),
}
# Every job that references one of them, and the environment it declares.
MAIN_ONLY_JOBS = {
    ("docs-link-check.yml", "report"): "slack-bot",
    ("inspect-ai-fork-sync.yml", "notify"): "slack-bot",
    ("inspect-ai-scheduled-tests.yml", "slow-tests"): "provider-api-keys",
    ("inspect-ai-scheduled-tests.yml", "report"): "slack-bot",
    ("inspect-ai-scheduled-tests.yml", "test-slack-access"): "slack-bot",
    ("inspect-swe-nightly-tests.yml", "nightly-tests"): "provider-api-keys",
    ("inspect-swe-nightly-tests.yml", "report"): "slack-bot",
}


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


def main_only_secrets(value):
    """The main-only secret names that a workflow fragment references, by environment."""
    names = set(re.findall(r"secrets\.([A-Za-z0-9_]+)", json.dumps(value)))
    found = {env: {n for n in names if pattern.fullmatch(n)} for env, pattern in MAIN_ONLY_SECRETS.items()}
    return {env: found_names for env, found_names in found.items() if found_names}


def test_every_job_that_reads_a_main_only_secret_declares_its_environment():
    seen = {}
    for path in sorted((GITHUB / "workflows").glob("*.yml")):
        doc = yaml.safe_load(path.read_text())
        # Outside a job (workflow-level `env`, for one) no environment applies.
        outside = {key: value for key, value in doc.items() if key != "jobs"}
        assert not main_only_secrets(outside), f"{path.name}: a main-only secret outside a job"
        for name, job in doc.get("jobs", {}).items():
            envs = main_only_secrets(job)
            if not envs:
                continue
            # A job has one environment, so it reads the secrets of one.
            assert list(envs) == [job.get("environment")], (
                f"{path.name} {name}: reads {envs}, declares environment {job.get('environment')!r}"
            )
            seen[(path.name, name)] = job["environment"]
    assert seen == MAIN_ONLY_JOBS
