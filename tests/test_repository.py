"""Repository-wide checks.

An App installation token gets every permission the App holds unless the
step that mints it names fewer, so every mint step names its permissions.
The release steps ask for the Meridian Release Bot's two write permissions.

`tests.yml` runs on every pull request, with no paths filter, so its `pytest`
check can be a required check: GitHub leaves a required check pending on a PR
that a paths filter skips.

The provider API keys and the Slack bot token are secrets of environments
that only `main` may use, so a run on another branch cannot read them. Every
job whose text names one is taken as a reader, without parsing expressions:
the match over-matches on purpose, so the check fails closed. Each reader
declares the environment that holds the secret, and the table below pins
every reader and every job that names one of those environments. A read the
text match cannot see (`toJSON(secrets)`, a computed `secrets[...]` index,
`secrets: inherit`) is refused.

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

# The secrets only `main` may read, by the environment that holds them, as
# text to find in a job (any case). `slack_channel_id` puts the jobs that post
# with the token's channels in the same environment. The environments'
# deployment branch policies (only `main`) are repository settings.
MAIN_ONLY_TEXT = {
    "provider-api-keys": re.compile(r"_api_key", re.I),
    "slack-bot": re.compile(r"slack_bot_token|slack_channel_id", re.I),
}
# Reads of the secrets context that a text match cannot see: the whole
# context serialized (spaces and grouping allowed), an index that is not one
# complete quoted name, the object filter, and `secrets: inherit`.
REFUSED_TEXT = re.compile(
    r"tojson[\s(]*secrets\s*\)"
    r"|secrets\s*\[(?!\s*'[^']*'\s*\])"
    r"|secrets\s*\.\s*\*"
    r"|secrets\W+inherit",
    re.I,
)
# Every job that reads one of them, and the environment it declares.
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


def as_text(value):
    """A workflow fragment's keys and values as text, line breaks and tabs kept."""
    if isinstance(value, dict):
        return "\n".join(f"{key}\n{as_text(item)}" for key, item in value.items())
    if isinstance(value, list):
        return "\n".join(as_text(item) for item in value)
    return str(value)


def check_main_only_secrets(workflows, table):
    """What breaks the main-only rule in the workflows of a directory, one line each.

    `table` maps (file, job) to the environment that job must declare.
    """
    problems, readers = [], set()
    for path in sorted([*workflows.glob("*.yml"), *workflows.glob("*.yaml")]):
        # BaseLoader keeps every key a string, so job ids such as `on` and
        # `yes` stay distinct jobs rather than one boolean key.
        doc = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
        # Outside the jobs (workflow-level `env`, for one) no environment
        # applies, and the jobs inherit those values.
        outside = as_text({key: value for key, value in doc.items() if key != "jobs"})
        if any(pattern.search(outside) for pattern in MAIN_ONLY_TEXT.values()):
            problems.append(f"{path.name}: a main-only secret outside a job")
        if REFUSED_TEXT.search(outside):
            problems.append(f"{path.name}: reads secrets outside a job in a way the check cannot see")
        for name, job in (doc.get("jobs") or {}).items():
            key, where, text = (path.name, name), f"{path.name} {name}", as_text(job)
            if REFUSED_TEXT.search(text):
                problems.append(f"{where}: reads secrets in a way the check cannot see; name each one")
            declared = job.get("environment")
            named = declared.get("name") if isinstance(declared, dict) else declared
            envs = sorted(env for env, pattern in MAIN_ONLY_TEXT.items() if pattern.search(text))
            if envs:
                readers.add(key)
                # A job has one environment, so it reads the secrets of one.
                if envs != [table.get(key)] or declared != table.get(key):
                    problems.append(
                        f"{where}: reads {envs}, table says {table.get(key)!r}, declares {declared!r}"
                    )
            elif str(named).lower() in MAIN_ONLY_TEXT and key not in table:
                problems.append(f"{where}: names environment {named!r} but is not in the table")
    for key in sorted(set(table) - readers):
        problems.append(f"{' '.join(key)}: in the table but reads no main-only secret")
    return problems


def test_every_job_that_reads_a_main_only_secret_declares_its_environment():
    assert check_main_only_secrets(GITHUB / "workflows", MAIN_ONLY_JOBS) == []


def write_workflow(tmp_path, filename, jobs, top=""):
    directory = tmp_path / "workflows"
    directory.mkdir(exist_ok=True)
    (directory / filename).write_text("name: w\non: workflow_dispatch\n" + top + "jobs:\n" + jobs)
    return directory


@pytest.mark.parametrize("filename", ["w.yml", "w.yaml"])
def test_a_reader_without_its_environment_is_caught(tmp_path, filename):
    # `on` and `yes` are distinct jobs; a boolean-keyed load would keep one.
    jobs = (
        "  on:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo \"$K\"\n        env:\n          K: ${{ secrets.Openai_Api_Key }}\n"
        "  yes:\n    runs-on: ubuntu-latest\n    environment: provider-api-keys\n    steps:\n      - run: echo \"$K\"\n        env:\n          K: ${{ secrets.OPENAI_API_KEY }}\n"
    )
    table = {(filename, "on"): "provider-api-keys", (filename, "yes"): "provider-api-keys"}
    assert check_main_only_secrets(write_workflow(tmp_path, filename, jobs), table) == [
        f"{filename} on: reads ['provider-api-keys'], table says 'provider-api-keys', declares None"
    ]


def test_a_reader_in_the_wrong_environment_is_caught(tmp_path):
    jobs = "  j:\n    runs-on: ubuntu-latest\n    environment: provider-api-keys\n    steps:\n      - uses: x/y@v1\n        with:\n          token: ${{ secrets.SLACK_BOT_TOKEN }}\n"
    problems = check_main_only_secrets(write_workflow(tmp_path, "w.yml", jobs), {("w.yml", "j"): "slack-bot"})
    assert problems == ["w.yml j: reads ['slack-bot'], table says 'slack-bot', declares 'provider-api-keys'"]


# Each form as a block-scalar value: the whole context serialized with
# spaces, grouping and line breaks; an index whose quoted first operand is not
# the whole index; the object filter.
REFUSED_VALUES = [
    "toJSON (\n  ( secrets )\n)",
    "secrets['A' || inputs.name]",
    "secrets.*",
]


@pytest.mark.parametrize("value", REFUSED_VALUES)
@pytest.mark.parametrize("scope", ["job", "workflow"])
def test_a_read_the_text_match_cannot_see_is_refused(tmp_path, value, scope):
    block = "|\n" + "".join(f"{{indent}}{line}\n" for line in f"${{{{ {value} }}}}".splitlines())
    if scope == "job":
        jobs = "  j:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo \"$V\"\n        env:\n          V: " + block.format(indent="            ")
        expected = "w.yml j: reads secrets in a way the check cannot see; name each one"
        directory = write_workflow(tmp_path, "w.yml", jobs)
    else:
        top = "env:\n  V: " + block.format(indent="    ")
        expected = "w.yml: reads secrets outside a job in a way the check cannot see"
        directory = write_workflow(tmp_path, "w.yml", "  j:\n    runs-on: ubuntu-latest\n    steps:\n      - run: 'true'\n", top)
    assert check_main_only_secrets(directory, {}) == [expected]


def test_secrets_inherit_is_refused(tmp_path):
    jobs = "  j:\n    uses: ./.github/workflows/other.yml\n    secrets: inherit\n"
    assert check_main_only_secrets(write_workflow(tmp_path, "w.yml", jobs), {}) == [
        "w.yml j: reads secrets in a way the check cannot see; name each one"
    ]


def test_a_job_naming_a_main_only_environment_outside_the_table_is_caught(tmp_path):
    jobs = "  j:\n    runs-on: ubuntu-latest\n    environment:\n      name: Slack-Bot\n    steps:\n      - run: 'true'\n"
    assert check_main_only_secrets(write_workflow(tmp_path, "w.yml", jobs), {}) == [
        "w.yml j: names environment 'Slack-Bot' but is not in the table"
    ]
