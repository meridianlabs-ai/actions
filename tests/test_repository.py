"""Repository-wide checks.

An App installation token gets every permission the App holds unless the
step that mints it names fewer, so every mint step names its permissions.
The release steps ask for the Meridian Release Bot's two write permissions.

`tests.yml` runs on every pull request, with no paths filter, so its `pytest`
check can be a required check: GitHub leaves a required check pending on a PR
that a paths filter skips.

The provider API keys and the Slack bot token are secrets of environments
that only `main` may use, so a run on another branch cannot read them. Every
job that reads one declares the environment that holds it, and the table
below pins each such job and each job that names one of those environments.
Reads are found in expressions, by property or literal index and in any
case; a read the test cannot name is refused.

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

import pytest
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


EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.S)
# In an expression: a string literal (skipped), or a use of the `secrets`
# context, by property (`secrets.NAME`) or by literal index (`secrets['NAME']`).
# Context and secret names are case-insensitive.
SECRETS_USE = re.compile(
    r"'(?:[^']|'')*'"
    r"|(?<![\w.-])secrets\b(?:\s*\.\s*([A-Za-z_][A-Za-z0-9_-]*)|\s*\[\s*'((?:[^']|'')*)'\s*\])?",
    re.I,
)


def expressions(value, key=None):
    """Every expression in a workflow fragment: `${{ }}` in strings, and `if` values."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from expressions(v, k)
    elif isinstance(value, list):
        for v in value:
            yield from expressions(v)
    elif isinstance(value, str):
        found = EXPRESSION.findall(value)
        yield from found
        if key == "if" and not found:
            yield value


def secret_names(value):
    """The secret names a workflow fragment reads, upper-cased.

    Raises ValueError for a read whose name the test cannot see
    (`secrets[expr]`, `toJSON(secrets)`), so it cannot slip past the check.
    """
    names = set()
    for expr in expressions(value):
        for m in SECRETS_USE.finditer(expr):
            if m.group(0).startswith("'"):
                continue
            name = m.group(1) or m.group(2)
            if not name:
                raise ValueError(f"secrets read without a literal name: {expr.strip()!r}")
            names.add(name.replace("''", "'").upper())
    return names


def main_only_envs(names):
    """The main-only environments whose secrets are among `names`."""
    return {env for env, pattern in MAIN_ONLY_SECRETS.items() if any(pattern.fullmatch(n) for n in names)}


def environment_name(job):
    env = job.get("environment")
    return str(env.get("name") if isinstance(env, dict) else env or "").lower() or None


def check_main_only_secrets(workflows):
    """(readers, gated, problems) for the workflows in a directory.

    readers: (file, job) -> declared environment, for each job that reads a
    main-only secret. gated: the same for each job that names a main-only
    environment. problems: what breaks the rule, one line each.
    """
    readers, gated, problems = {}, {}, []
    for path in sorted([*workflows.glob("*.yml"), *workflows.glob("*.yaml")]):
        doc = yaml.safe_load(path.read_text())
        # Outside a job (workflow-level `env`, for one) no environment applies.
        outside = {str(key): value for key, value in doc.items() if key != "jobs"}
        try:
            if main_only_envs(secret_names(outside)):
                problems.append(f"{path.name}: a main-only secret outside a job")
        except ValueError as e:
            problems.append(f"{path.name}: {e}")
        for name, job in (doc.get("jobs") or {}).items():
            where = f"{path.name} {name}"
            if job.get("secrets") == "inherit":
                problems.append(f"{where}: `secrets: inherit` hands over every secret; name them")
            declared = job.get("environment")
            if environment_name(job) in MAIN_ONLY_SECRETS:
                gated[(path.name, name)] = declared
            try:
                envs = main_only_envs(secret_names(job))
            except ValueError as e:
                problems.append(f"{where}: {e}")
                continue
            if not envs:
                continue
            readers[(path.name, name)] = declared
            # A job has one environment, so it reads the secrets of one,
            # named as a plain string.
            if len(envs) > 1 or declared not in envs:
                problems.append(f"{where}: reads secrets of {sorted(envs)}, declares environment {declared!r}")
    return readers, gated, problems


def test_every_job_that_reads_a_main_only_secret_declares_its_environment():
    readers, gated, problems = check_main_only_secrets(GITHUB / "workflows")
    assert problems == []
    assert readers == MAIN_ONLY_JOBS
    # No other job names these environments.
    assert gated == MAIN_ONLY_JOBS


def write_workflow(directory, filename, job, **top):
    directory.mkdir(exist_ok=True)
    doc = {"name": "w", "on": "workflow_dispatch", **top, "jobs": {"j": {"runs-on": "ubuntu-latest", **job}}}
    (directory / filename).write_text(yaml.safe_dump(doc))
    return directory


@pytest.mark.parametrize("filename", ["w.yml", "w.yaml"])
@pytest.mark.parametrize(
    "reference",
    [
        "${{ secrets.OPENAI_API_KEY }}",
        "${{ secrets['OPENAI_API_KEY'] }}",
        "${{ SECRETS.openai_api_key }}",
        "${{ secrets [ 'Openai_Api_Key' ] }}",
    ],
)
def test_a_job_that_reads_a_provider_key_without_its_environment_is_caught(tmp_path, filename, reference):
    job = {"steps": [{"run": "true", "env": {"KEY": reference}}]}
    directory = write_workflow(tmp_path / "workflows", filename, job)
    readers, _, problems = check_main_only_secrets(directory)
    assert readers == {(filename, "j"): None}
    assert problems == [f"{filename} j: reads secrets of ['provider-api-keys'], declares environment None"]
    # In its environment, the same job passes.
    write_workflow(directory, filename, {**job, "environment": "provider-api-keys"})
    assert check_main_only_secrets(directory)[2] == []


def test_a_job_that_reads_the_slack_token_in_the_provider_environment_is_caught(tmp_path):
    job = {"environment": "provider-api-keys", "steps": [{"uses": "x/y@v1", "with": {"token": "${{ secrets.SLACK_BOT_TOKEN }}"}}]}
    _, _, problems = check_main_only_secrets(write_workflow(tmp_path / "workflows", "w.yml", job))
    assert problems == ["w.yml j: reads secrets of ['slack-bot'], declares environment 'provider-api-keys'"]


def test_secret_names_in_plain_text_or_string_literals_are_not_reads(tmp_path):
    job = {"steps": [{"run": "echo secrets.OPENAI_API_KEY", "env": {"X": "${{ format('secrets.OPENAI_API_KEY') }}"}}]}
    readers, gated, problems = check_main_only_secrets(write_workflow(tmp_path / "workflows", "w.yml", job))
    assert (readers, gated, problems) == ({}, {}, [])


def test_a_main_only_secret_outside_a_job_is_caught(tmp_path):
    directory = write_workflow(tmp_path / "workflows", "w.yml", {"steps": [{"run": "true"}]}, env={"K": "${{ secrets.OPENAI_API_KEY }}"})
    assert check_main_only_secrets(directory)[2] == ["w.yml: a main-only secret outside a job"]


@pytest.mark.parametrize("expression", ["${{ toJSON(secrets) }}", "${{ secrets[format('{0}_API_KEY', 'OPENAI')] }}"])
def test_a_secrets_read_without_a_literal_name_is_refused(tmp_path, expression):
    job = {"steps": [{"run": "true", "env": {"ALL": expression}}]}
    [problem] = check_main_only_secrets(write_workflow(tmp_path / "workflows", "w.yml", job))[2]
    assert problem.startswith("w.yml j: secrets read without a literal name:")


def test_secrets_inherit_is_refused(tmp_path):
    job = {"uses": "./.github/workflows/other.yml", "secrets": "inherit"}
    directory = write_workflow(tmp_path / "workflows", "w.yml", job)
    assert check_main_only_secrets(directory)[2] == ["w.yml j: `secrets: inherit` hands over every secret; name them"]


@pytest.mark.parametrize("environment", ["slack-bot", "Slack-Bot", {"name": "slack-bot"}])
def test_a_job_that_names_a_main_only_environment_is_seen(tmp_path, environment):
    job = {"environment": environment, "steps": [{"run": "true"}]}
    _, gated, _ = check_main_only_secrets(write_workflow(tmp_path / "workflows", "w.yml", job))
    assert gated == {("w.yml", "j"): environment}
