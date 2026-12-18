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

from pathlib import Path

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


RELEASE_SECRETS = {"RELEASE_PLEASE_APP_ID": True, "RELEASE_PLEASE_APP_PRIVATE_KEY": True, "SLACK_APPROVALS_WEBHOOK_URL": False}


def header_example_secrets(text):
    """The `secrets:` mapping of the caller example in a workflow's header comment."""
    lines = text.split("\non:\n", 1)[0].splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "#       secrets:")
    block = [lines[start]]
    for line in lines[start + 1:]:
        if not line.startswith("#         "):
            break
        block.append(line)
    return yaml.safe_load("\n".join(line[1:] for line in block))["secrets"]


def context_names(text):
    """The names in the `${{ }}` expressions of `text` that are not properties or inside string literals, lowercased."""
    names, i = [], 0
    while (start := text.find("${{", i)) != -1:
        i, word, before = start + 3, "", ""
        while i < len(text) and not text.startswith("}}", i):
            c = text[i]
            if c.isalnum() or c in "_-":
                word += c
                i += 1
                continue
            if word:
                if before != ".":
                    names.append(word.lower())
                before, word = word[-1], ""
            if c == "'":  # a string literal, in which '' is a quote
                i += 1
                while i < len(text) and (text[i] != "'" or text.startswith("''", i)):
                    i += 2 if text.startswith("''", i) else 1
                before = "'"
            elif not c.isspace():
                before = c
            i += 1
        if word and before != ".":
            names.append(word.lower())
        i += 2
    return names


def reads_secrets(node):
    """Whether an expression anywhere in `node` names the secrets context, in any case."""
    if isinstance(node, dict):
        return any(reads_secrets(k) or reads_secrets(v) for k, v in node.items())
    if isinstance(node, list):
        return any(reads_secrets(v) for v in node)
    return isinstance(node, str) and "secrets" in context_names(node)


def test_reads_secrets_matches_any_spelling_but_not_plain_text():
    for expr in (
        "${{ secrets.KEY }}",
        "${{ Secrets.KEY }}",
        "${{ SECRETS['KEY'] }}",
        "${{ toJSON(secrets) }}",
        "${{ secrets ['KEY'] }}",
        "${{ format('{{0}} it''s }}', secrets.KEY) }}",
    ):
        assert reads_secrets({"steps": [{"env": {"X": expr}}]}), expr
    for text in (
        "echo secrets ${{ github.sha }}",
        "${{ 'secrets' }}",
        "${{ vars.RELEASE_SECRETS_CONFIG }}",
        "${{ github.secrets }}",
    ):
        assert not reads_secrets({"steps": [{"name": "Read no secrets", "run": text}]}), text


def test_release_key_is_read_only_in_the_release_please_environment():
    for name in RELEASE_WORKFLOWS:
        text = (GITHUB.parent / name).read_text()
        doc = yaml.safe_load(text)
        job = doc["jobs"]["release-please"]
        assert job["environment"] == "release-please", name
        mint = next(s for s in job["steps"] if s.get("uses", "").startswith(APP_TOKEN))
        assert job["steps"][0] is mint, name
        assert mint["with"]["app-id"] == "${{ secrets.RELEASE_PLEASE_APP_ID }}", name
        assert mint["with"]["private-key"] == "${{ secrets.RELEASE_PLEASE_APP_PRIVATE_KEY }}", name
        assert reads_secrets(job), name
        # The workflow-level env, which every job inherits, reads no secret.
        assert not reads_secrets(doc.get("env", {})), name
        # No other job names an environment, reads the secrets context or forwards secrets.
        for job_name, other in doc["jobs"].items():
            if job_name != "release-please":
                assert "environment" not in other and "secrets" not in other, (name, job_name)
                assert not reads_secrets(other), (name, job_name)
        call = doc.get("on", doc.get(True))["workflow_call"]
        assert {k: v["required"] for k, v in call["secrets"].items()} == RELEASE_SECRETS, name
        # The header's caller example passes each declared secret by name and nothing else.
        assert header_example_secrets(text) == {k: f"${{{{ secrets.{k} }}}}" for k in RELEASE_SECRETS}, name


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
