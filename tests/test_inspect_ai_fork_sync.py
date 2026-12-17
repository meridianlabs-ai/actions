"""Tests for .github/workflows/inspect-ai-fork-sync.yml.

The workflow pushes the inspect_ai fork's protected `main` as a GitHub App,
so these tests pin the shape that keeps that credential contained (read-only
job token, a main-only environment, first-party code only in the job that
holds the key, a step-scoped credential helper keyed to the server URL) and
run the sync step's script against local bare repositories to check that it
only ever fast-forwards `main`. Ported from the fork's own test of its
`sync-upstream.yml`, without the parts about the `meridian` branch.

Run with `python3 -m pytest` from the repo root.
"""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "inspect-ai-fork-sync.yml"
WORKFLOW_TEXT = WORKFLOW.read_text()
SYNC_STEP_NAME = "Fast-forward the fork's main"
UPSTREAM_URL = "https://github.com/UKGovernmentBEIS/inspect_ai.git"
FORK_URL = "https://github.com/meridianlabs-ai/inspect_ai.git"
SERVER_URL = "https://github.com"
DUMMY_TOKEN = "ghs_dummy_installation_token_for_tests"

# The step-scoped credential helper: one variable name, and a helper keyed to
# the server URL rather than the generic `credential.helper` (reset to nothing).
HELPER_ENV = {
    "GIT_CONFIG_COUNT": "2",
    "GIT_CONFIG_KEY_0": "credential.helper",
    "GIT_CONFIG_VALUE_0": "",
    "GIT_CONFIG_KEY_1": "credential.${{ github.server_url }}.helper",
    "GIT_CONFIG_VALUE_1": '!f() { echo username=x-access-token; echo "password=$GIT_TOKEN"; }; f',
}

EXPRESSIONS = {
    "${{ github.server_url }}": SERVER_URL,
    "${{ steps.mint.outputs.token }}": DUMMY_TOKEN,
}


def workflow():
    return yaml.safe_load(WORKFLOW_TEXT)


def sync_job():
    return workflow()["jobs"]["sync"]


def sync_step():
    matching = [s for s in sync_job()["steps"] if s.get("name") == SYNC_STEP_NAME]
    assert len(matching) == 1
    return matching[0]


def render(value):
    """Substitute the expressions the runner would, and refuse any other."""
    for expression, replacement in EXPRESSIONS.items():
        value = value.replace(expression, replacement)
    assert "${{" not in value, f"unexpected expression in {value!r}"
    return value


# --- workflow shape --------------------------------------------------------


def test_triggers_are_hourly_schedule_and_manual_dispatch():
    on = workflow()[True]  # PyYAML reads the bare `on` key as True.
    assert set(on) == {"schedule", "workflow_dispatch"}
    assert on["schedule"] == [{"cron": "17 * * * *"}]


def test_job_token_is_read_only():
    assert workflow()["permissions"] == {"contents": "read"}
    assert all("permissions" not in job for job in workflow()["jobs"].values())


def test_sync_job_is_bound_to_the_environment_and_this_repos_main():
    job = sync_job()
    assert job["environment"] == "inspect-ai-fork-sync"
    assert job["if"] == (
        "github.repository == 'meridianlabs-ai/actions' && github.ref == 'refs/heads/main'"
    )
    # The concurrency group is on the guarded job only, so a refused run
    # never displaces a pending sync on main.
    assert "concurrency" not in workflow()
    assert job["concurrency"] == {"group": "inspect-ai-fork-sync", "cancel-in-progress": False}


def test_actions_are_pinned_to_commit_shas():
    # The job holds the App key, so a tag moved upstream must not change the
    # code it runs.
    uses = [s["uses"] for job in workflow()["jobs"].values() for s in job["steps"] if "uses" in s]
    assert len(uses) == 2
    for u in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u), u


def test_key_job_runs_only_first_party_code():
    # Only the token action and plain shell: no checkout, setup action,
    # package install, cache, container or job env in the job with the key.
    jobs = workflow()["jobs"]
    credentialed = [name for name, job in jobs.items() if "SYNC_APP" in json.dumps(job)]
    assert credentialed == ["sync"]
    # Only sync (the key's environment) and notify (the Slack token's) name
    # an environment, in any form.
    assert [name for name, job in jobs.items() if "environment" in job] == ["sync", "notify"]
    job = jobs["sync"]
    assert set(job) == {"if", "concurrency", "runs-on", "timeout-minutes", "environment", "cache-mode", "steps"}
    assert job["cache-mode"] == "none"
    mint, sync = job["steps"]
    assert mint["uses"].startswith("actions/create-github-app-token@")
    assert sync["name"] == SYNC_STEP_NAME and "uses" not in sync
    for line in sync["run"].strip().splitlines():
        assert re.match(r'(git |fetched="\$\(git |echo ")', line), line


def test_mint_step_scopes_the_app_token_to_the_fork():
    mint = sync_job()["steps"][0]
    assert mint["id"] == "mint"
    assert mint["with"] == {
        "app-id": "${{ vars.SYNC_APP_ID }}",
        "private-key": "${{ secrets.SYNC_APP_PRIVATE_KEY }}",
        "owner": "meridianlabs-ai",
        "repositories": "inspect_ai",
        "permission-contents": "write",
        "permission-workflows": "write",
    }
    # A failed mint fails the run: no `continue-on-error`, no `if`, and the
    # action attempts to revoke the token in its post-job cleanup
    # (`skip-token-revoke` unset).
    assert set(mint) == {"name", "id", "uses", "with"}


def test_no_other_privileged_identity():
    jobs = workflow()["jobs"]
    assert set(re.findall(r"secrets\.([A-Za-z0-9_]+)", json.dumps(jobs["sync"]))) == {
        "SYNC_APP_PRIVATE_KEY"
    }
    assert set(re.findall(r"secrets\.([A-Za-z0-9_]+)", json.dumps(jobs["notify"]))) == {
        "SLACK_BOT_TOKEN",
        "SLACK_CHANNEL_ID",
    }
    assert "GH_TOKEN" not in WORKFLOW_TEXT and "github.token" not in WORKFLOW_TEXT


def test_sync_step_authenticates_through_step_scoped_helper():
    step = sync_step()
    assert step["env"] == {"GIT_TOKEN": "${{ steps.mint.outputs.token }}", **HELPER_ENV}
    script = step["run"]
    assert "${{" not in script, "the script must not interpolate expressions"
    assert "x-access-token" not in script and "extraheader" not in script
    fetches = re.findall(r"^\s*git fetch.*$", script, flags=re.MULTILINE)
    assert fetches == [
        f"git fetch --no-tags {UPSTREAM_URL} +refs/heads/main:refs/remotes/upstream/main"
    ]
    pushes = re.findall(r"^\s*git push.*$", script, flags=re.MULTILINE)
    assert pushes == [f'git push {FORK_URL} "${{fetched}}^{{commit}}:refs/heads/main"'], (
        "one plain, non-force update of the fully named ref"
    )
    assert len(re.findall(r"\bgit (fetch|push)\b", script)) == 2


def test_slack_report_runs_on_a_failed_or_cancelled_sync_without_the_key():
    notify = workflow()["jobs"]["notify"]
    assert notify["needs"] == "sync"
    # A sync that hits its job timeout can end as cancelled, which
    # `failure()` misses; a skipped sync (a refused ref) posts nothing.
    assert notify["if"] == (
        "always() && contains(fromJSON('[\"failure\",\"cancelled\"]'), needs.sync.result)"
    )
    # The Slack token's environment, which only `main` may use; not the key's.
    assert notify["environment"] == "slack-bot"
    assert notify["cache-mode"] == "none"
    [step] = notify["steps"]
    assert step["uses"].startswith("slackapi/slack-github-action@")
    # A message Slack refuses fails the job, so a lost alert shows.
    assert step["with"]["errors"] is True
    payload = json.loads(step["with"]["payload"].replace("\n", " "))
    # The headline names the result, so a cancellation is not called a failure.
    assert payload["text"] == "🚨 Inspect AI Fork Sync: ${{ needs.sync.result }}"
    assert payload["blocks"][0]["text"]["text"] == payload["text"]
    # The link opens the attempt that alerted, not a later rerun.
    assert (
        "/actions/runs/${{ github.run_id }}/attempts/${{ github.run_attempt }}|View Run>"
        in json.dumps(payload, ensure_ascii=False)
    )
    # A push cut off mid-way can still have moved the fork, so the alert
    # reports the run, not the fork's state.
    assert "not fast-forwarded" not in json.dumps(payload)


# --- credential helper -----------------------------------------------------


def helper_env(tmp_path):
    """The sync step's environment as the runner sets it, with an isolated
    HOME and a global config whose own helper must be ignored."""
    global_config = tmp_path / "gitconfig"
    # Quoted: an unquoted `;` starts a git config comment, which would drop
    # the password and let the helper lose without the reset.
    global_config.write_text('[credential]\n\thelper = "!echo username=wrong; echo password=wrong"\n')
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "GIT_CONFIG_GLOBAL": str(global_config),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "",
    }
    for key, value in sync_step()["env"].items():
        env[key] = render(value)
    return env


def credential_fill(host, tmp_path):
    return subprocess.run(
        ["git", "credential", "fill"],
        input=f"protocol=https\nhost={host}\n\n",
        env=helper_env(tmp_path),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_helper_answers_the_server_url_with_the_app_token(tmp_path):
    result = credential_fill("github.com", tmp_path)
    assert result.returncode == 0, result.stderr
    assert "username=x-access-token\n" in result.stdout
    assert f"password={DUMMY_TOKEN}\n" in result.stdout
    assert "wrong" not in result.stdout, "the global helper must be reset"


def test_helper_answers_no_other_host(tmp_path):
    result = credential_fill("example.com", tmp_path)
    assert result.returncode != 0
    assert DUMMY_TOKEN not in result.stdout + result.stderr
    assert "wrong" not in result.stdout


# --- the sync script against local repositories ----------------------------


def git(*args, cwd, env):
    result = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def commit(repo, env, filename, content, message):
    (repo / filename).write_text(content)
    git("add", filename, cwd=repo, env=env)
    git("commit", "-q", "-m", message, cwd=repo, env=env)
    return git("rev-parse", "HEAD", cwd=repo, env=env)


class Fixture:
    """Bare `fork` and `upstream` repositories whose `main` is the same
    commit, and the empty directory the step runs in."""

    def __init__(self, tmp_path):
        self.tmp = tmp_path
        (tmp_path / "gitconfig").write_text("")
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        self.fork = tmp_path / "fork.git"
        self.upstream = tmp_path / "upstream.git"
        self.work = tmp_path / "work"
        self.work.mkdir()
        for remote in (self.fork, self.upstream):
            git("init", "-q", "--bare", "-b", "main", str(remote), cwd=tmp_path, env=self.env)
        self.seed = tmp_path / "seed"
        git("init", "-q", "-b", "main", str(self.seed), cwd=tmp_path, env=self.env)
        self.base = commit(self.seed, self.env, "shared.txt", "v1\n", "upstream base")
        for remote in (self.fork, self.upstream):
            git("push", "-q", str(remote), "main:refs/heads/main", cwd=self.seed, env=self.env)

    def advance(self, remote, filename):
        """Add a commit on `remote`'s main and return its SHA."""
        scratch = self.tmp / f"{remote.stem}-{filename}"
        git("clone", "-q", "-b", "main", str(remote), str(scratch), cwd=self.tmp, env=self.env)
        sha = commit(scratch, self.env, filename, f"{filename}\n", f"{remote.stem} {filename}")
        git("push", "-q", str(remote), "main:refs/heads/main", cwd=scratch, env=self.env)
        return sha

    def main(self, remote):
        return git("rev-parse", "refs/heads/main", cwd=remote, env=self.env)

    def run_sync_step(self):
        """Run the sync step's script as the runner does (`bash -e`), with
        its env rendered and the hard-coded URLs redirected to the local
        bare repositories."""
        script = self.tmp / "step.sh"
        script.write_text(sync_step()["run"])
        env = dict(self.env)
        for key, value in sync_step()["env"].items():
            env[key] = render(value)
        count = int(env["GIT_CONFIG_COUNT"])
        for offset, (local, url) in enumerate(((self.upstream, UPSTREAM_URL), (self.fork, FORK_URL))):
            env[f"GIT_CONFIG_KEY_{count + offset}"] = f"url.{local}.insteadOf"
            env[f"GIT_CONFIG_VALUE_{count + offset}"] = url
        env["GIT_CONFIG_COUNT"] = str(count + 2)
        return subprocess.run(
            ["bash", "--noprofile", "--norc", "-e", str(script)],
            env=env,
            cwd=self.work,
            capture_output=True,
            text=True,
            timeout=120,
        )


@pytest.fixture
def fixture(tmp_path):
    return Fixture(tmp_path)


def test_sync_fast_forwards_main(fixture):
    upstream_tip = fixture.advance(fixture.upstream, "upstream.txt")

    result = fixture.run_sync_step()

    assert result.returncode == 0, result.stderr
    assert fixture.main(fixture.fork) == upstream_tip
    assert git("for-each-ref", "--format=%(refname)", cwd=fixture.fork, env=fixture.env) == "refs/heads/main"
    assert fixture.main(fixture.upstream) == upstream_tip, "upstream is never pushed"
    # The token is used only through the helper: nothing on disk or in the
    # output carries it.
    assert DUMMY_TOKEN not in (fixture.work / ".git" / "config").read_text()
    assert DUMMY_TOKEN not in result.stdout + result.stderr


def test_sync_with_nothing_new_upstream_changes_nothing(fixture):
    result = fixture.run_sync_step()

    assert result.returncode == 0, result.stderr
    assert fixture.main(fixture.fork) == fixture.base


def test_sync_refuses_a_diverged_fork_main(fixture):
    stray = fixture.advance(fixture.fork, "stray.txt")
    fixture.advance(fixture.upstream, "upstream.txt")

    result = fixture.run_sync_step()

    assert result.returncode != 0
    assert "rejected" in result.stderr
    assert fixture.main(fixture.fork) == stray, "main is never forced or merged"


def test_sync_refuses_to_rewind_a_fork_main_ahead_of_upstream(fixture):
    stray = fixture.advance(fixture.fork, "stray.txt")

    result = fixture.run_sync_step()

    assert result.returncode != 0
    assert "rejected" in result.stderr
    assert fixture.main(fixture.fork) == stray


def test_sync_ignores_tags(fixture):
    upstream_tip = fixture.advance(fixture.upstream, "upstream.txt")
    git("tag", "upstream-only", upstream_tip, cwd=fixture.upstream, env=fixture.env)
    # A tag that spells the ref the step reads, on a commit that is not
    # upstream's main: the full ref name must win.
    decoy = commit(fixture.seed, fixture.env, "decoy.txt", "decoy\n", "decoy")
    git("push", "-q", str(fixture.upstream), f"{decoy}:refs/tags/upstream/main", cwd=fixture.seed, env=fixture.env)

    result = fixture.run_sync_step()

    assert result.returncode == 0, result.stderr
    assert fixture.main(fixture.fork) == upstream_tip
    assert git("tag", "--list", cwd=fixture.fork, env=fixture.env) == ""
    assert git("tag", "--list", cwd=fixture.work, env=fixture.env) == "", "upstream tags are not fetched"
