"""Tests for the run: scripts of inspect-ai-scheduled-tests.yml and inspect-swe-nightly-tests.yml.

Both workflows take free-form workflow_dispatch inputs (a ref and extra
pytest arguments) in steps whose env: holds provider API keys, and the
scheduled workflow trusts a `last-inspect-ai-sha` artifact from an earlier
run. None of that text may be parsed as syntax: inputs reach bash through
env: and are validated or split into an array, the ref resolves to a commit
of the upstream repository itself (never a pull request's head or a fork's
commit) in a job that runs no upstream code, the artifact is accepted only
from a scheduled run on the default branch and only when it is a 40-hex SHA,
and step outputs travel to later steps through env:, never through `${{ }}`
inside a script. The jobs that run the day's dependency closure and the test
suites hold nothing that reaches beyond the job: a token declared read-only,
no persisted checkout credential, no Actions cache and a token that cannot
save one (`cache-mode: read`); and the report job, the
only producer of the two artifacts later runs trust, refuses a name another
job took and records the identity of the triage-context it uploaded for the
triage consumer. The scripts are lifted from the YAML and executed under bash
with stand-ins for gh and pytest on PATH.

Run with `python3 -m pytest` from the repo root (needs pytest, PyYAML and jq;
`.github/workflows/tests.yml` does the same in CI).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCHEDULED = ROOT / ".github" / "workflows" / "inspect-ai-scheduled-tests.yml"
NIGHTLY = ROOT / ".github" / "workflows" / "inspect-swe-nightly-tests.yml"
SHA = "0123456789abcdef0123456789abcdef01234567"
REPO = "meridianlabs-ai/actions"


def steps(workflow: Path, job: str) -> list[dict]:
    return yaml.safe_load(workflow.read_text())["jobs"][job]["steps"]


def step(workflow: Path, job: str, name: str) -> dict:
    """The step whose id is `name` or whose name starts with it."""
    for s in steps(workflow, job):
        if s.get("id") == name or str(s.get("name", "")).startswith(name):
            return s
    raise KeyError(name)


def render(script: str, **contexts: dict) -> str:
    """Substitute the `${{ matrix.* }}` / `${{ github.* }}` literals the workflow file itself supplies."""
    out = re.sub(r"\$\{\{\s*(matrix|github)\.(\w+)\s*\}\}", lambda m: str(contexts[m.group(1)][m.group(2)]), script)
    assert "${{" not in out, out
    return out


def run_bash(script: str, *, cwd: Path, env: dict) -> subprocess.CompletedProcess:
    # GitHub runs `run:` scripts with `bash --noprofile --norc -eo pipefail`.
    return subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script], cwd=cwd, env={**os.environ, **env}, text=True, capture_output=True, check=False)


def parse_outputs(text: str) -> dict:
    """Parse $GITHUB_OUTPUT written as `key=value` lines; any other shape is a forged output."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        m = re.fullmatch(r"([a-z_]+)=(.*)", line)
        assert m, f"unexpected output line {line!r}"
        assert m.group(1) not in out, f"output {m.group(1)} written twice"
        out[m.group(1)] = m.group(2)
    return out


def bin_dir(tmp_path: Path, **scripts: str) -> Path:
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    for name, body in scripts.items():
        (d / name).write_text(body)
        (d / name).chmod(0o755)
    return d


# --- No expression reaches a shell ------------------------------------------------


@pytest.mark.parametrize("workflow", [SCHEDULED, NIGHTLY], ids=["scheduled", "nightly"])
def test_no_input_output_or_event_expression_inside_a_run_script(workflow):
    for job_name, job in yaml.safe_load(workflow.read_text())["jobs"].items():
        for s in job["steps"]:
            hit = re.search(r"\$\{\{\s*(inputs|steps|needs|secrets|github\.event)\b", s.get("run") or "")
            assert hit is None, f"{workflow.name} {job_name} / {s.get('name')}: {hit.group(0)} inside run:"


@pytest.mark.parametrize(
    "workflow, job, validate",
    [(SCHEDULED, "check-commit", "Validate inspect_ai_ref input"), (NIGHTLY, "resolve", "Validate inspect_swe_ref input")],
    ids=["scheduled", "nightly"],
)
def test_the_ref_is_validated_before_it_is_resolved(workflow, job, validate):
    names = [s.get("name") for s in steps(workflow, job)]
    assert names.index(validate) < names.index(RESOLVE)


# --- Ref inputs --------------------------------------------------------------------

REF_STEPS = [(SCHEDULED, "check-commit", "Validate inspect_ai_ref input", "INSPECT_AI_REF"), (NIGHTLY, "resolve", "Validate inspect_swe_ref input", "INSPECT_SWE_REF")]
REF_IDS = ["scheduled", "nightly"]


@pytest.mark.parametrize("workflow, job, name, var", REF_STEPS, ids=REF_IDS)
@pytest.mark.parametrize("ref", ["", "main", "v0.3.100", "feature/some-thing", "0123abcd", "release-1.0_rc2"])
def test_ref_validation_accepts_refs(workflow, job, name, var, ref, tmp_path):
    s = step(workflow, job, name)
    assert s["env"] == {var: f"${{{{ inputs.{var.lower()} }}}}"}
    r = run_bash(s["run"], cwd=tmp_path, env={var: ref})
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("workflow, job, name, var", REF_STEPS, ids=REF_IDS)
@pytest.mark.parametrize("ref", ["-x", "--upload-pack=touch /tmp/x", "a..b", "main x", "main;id", "main\nsha=forged", "$(id)", "`id`", "main|x", "tag~1", "über"])
def test_ref_validation_rejects_anything_but_ref_characters(workflow, job, name, var, ref, tmp_path):
    r = run_bash(step(workflow, job, name)["run"], cwd=tmp_path, env={var: ref})
    assert r.returncode == 1
    assert f"::error::{var.lower()} must be a branch, tag or commit" in r.stdout
    assert ref not in r.stdout


# --- Only a commit of the upstream repository is tested ----------------------------
#
# The test jobs hand the provider keys to the commit they test. GitHub serves a
# fork's commits, and every pull request's head (refs/pull/*), from the
# upstream repository's own URL, so a ref that merely resolves there may be an
# outsider's code. The commit is resolved in a job that runs no upstream code:
# the head of main, a branch or tag of the upstream repository itself (its
# writers push those; decision: Matt, 2026-11-30, so maintainers can test a
# branch before it merges), or a commit SHA that is on main.

RESOLVE = "Resolve the commit to test"
RESOLVERS = [(SCHEDULED, "check-commit", "inspect_commit", "UKGovernmentBEIS/inspect_ai", "inspect_ai_ref"), (NIGHTLY, "resolve", "swe_commit", "meridianlabs-ai/inspect_swe", "inspect_swe_ref")]
MAIN = "a" * 40
BRANCH = "b" * 40
TAG = "c" * 40
TAG_OBJECT = "d" * 40
FORK = "e" * 40

FAKE_GIT = r'''#!/usr/bin/env python3
"""Stand-in for `git ls-remote <url> <pattern>...`: prints the refs of $FAKE_REFS that a pattern
matches the way git does (the ref is the pattern or ends in "/<pattern>"). Logs each call."""
import json, os, sys

args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(["git", *args]) + "\n")
if args[:1] != ["ls-remote"] or len(args) < 3:
    sys.exit("unexpected git call: " + " ".join(args))
if os.environ.get("FAKE_GIT_FAIL"):
    sys.exit("fatal: unable to access the repository")
for ref, sha in json.loads(os.environ["FAKE_REFS"]).items():
    if any(ref == p or ref.endswith("/" + p) for p in args[2:]):
        print(f"{sha}\t{ref}")
'''

FAKE_GH_API = r'''#!/usr/bin/env python3
"""Stand-in for `gh api repos/<upstream>/<path> --jq <filter>`: serves $FAKE_API (keyed by <path>)
through jq, and fails like gh, printing the error body, for a path it doesn't hold. Logs each call."""
import json, os, subprocess, sys

args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(["gh", *args]) + "\n")
prefix = "repos/" + os.environ["UPSTREAM"] + "/"
if args[:1] != ["api"] or len(args) != 4 or not args[1].startswith(prefix) or args[2] != "--jq":
    sys.exit("unexpected gh call: " + " ".join(args))
body = json.loads(os.environ["FAKE_API"]).get(args[1][len(prefix):])
if body is None:
    print(json.dumps({"message": "Not Found", "status": "404"}))
    sys.exit("gh: Not Found (HTTP 404)")
sys.exit(subprocess.run(["jq", "-r", args[3]], input=json.dumps(body), text=True).returncode)
'''


def resolve(tmp_path: Path, workflow: Path, job: str, step_id: str, upstream: str, ref: str, *, refs: dict | None = None, api: dict | None = None, git_fails: bool = False) -> tuple[subprocess.CompletedProcess, dict, list[list[str]]]:
    path = bin_dir(tmp_path, git=FAKE_GIT, gh=FAKE_GH_API)
    out, log = tmp_path / "output.txt", tmp_path / "calls.log"
    out.touch()
    log.touch()
    refs = {"refs/heads/main": MAIN, "refs/pull/7/head": FORK} if refs is None else refs
    env = {
        "PATH": f"{path}:{os.environ['PATH']}",
        "REF": ref,
        "UPSTREAM": upstream,
        "GITHUB_OUTPUT": str(out),
        "FAKE_LOG": str(log),
        "FAKE_REFS": json.dumps(refs),
        "FAKE_API": json.dumps(api or {}),
        **({"FAKE_GIT_FAIL": "1"} if git_fails else {}),
    }
    r = run_bash(step(workflow, job, step_id)["run"], cwd=tmp_path, env=env)
    return r, parse_outputs(out.read_text()), [json.loads(line) for line in log.read_text().splitlines()]


def refused(r: subprocess.CompletedProcess, outputs: dict, error: str) -> None:
    assert r.returncode == 1, r.stdout + r.stderr
    assert f"::error::{error}" in r.stdout, r.stdout
    assert outputs == {}


@pytest.mark.parametrize("workflow, job, step_id, upstream, input_name", RESOLVERS, ids=REF_IDS)
def test_the_commit_is_resolved_from_the_upstream_repository_in_a_job_without_keys(workflow, job, step_id, upstream, input_name):
    s = step(workflow, job, step_id)
    assert s["name"] == RESOLVE
    assert s["env"] == {"REF": f"${{{{ inputs.{input_name} }}}}", "UPSTREAM": upstream, "GH_TOKEN": "${{ github.token }}"}
    jobs = workflow_jobs(workflow)
    assert not runs_third_party_code(jobs[job])
    # No secret but the job token (check-commit's artifact download reads it as secrets.GITHUB_TOKEN).
    assert set(re.findall(r"secrets\.(\w+)", yaml.safe_dump(jobs[job]))) <= {"GITHUB_TOKEN"}
    # Nothing in the resolving job checks out upstream code.
    assert not [x for x in jobs[job]["steps"] if str(x.get("uses", "")).startswith("actions/checkout@")]


def test_both_suites_resolve_with_the_same_script():
    (a, *_), (b, *_) = [(step(w, j, i)["run"],) for w, j, i, _, _ in RESOLVERS]
    assert a == b


@pytest.mark.parametrize("workflow, job, step_id, upstream, input_name", RESOLVERS, ids=REF_IDS)
def test_no_input_tests_the_head_of_main(workflow, job, step_id, upstream, input_name, tmp_path):
    r, outputs, calls = resolve(tmp_path, workflow, job, step_id, upstream, "")
    assert r.returncode == 0, r.stdout + r.stderr
    assert outputs == {"sha": MAIN, "short_sha": MAIN[:7], "ref": "main"}
    assert calls == [["git", "ls-remote", f"https://github.com/{upstream}", "refs/heads/main"]]


@pytest.mark.parametrize("workflow, job, step_id, upstream, input_name", RESOLVERS, ids=REF_IDS)
def test_no_input_ignores_a_tag_named_main(workflow, job, step_id, upstream, input_name, tmp_path):
    r, outputs, _ = resolve(tmp_path, workflow, job, step_id, upstream, "", refs={"refs/heads/main": MAIN, "refs/tags/main": TAG})
    assert r.returncode == 0, r.stdout + r.stderr
    assert outputs["sha"] == MAIN


@pytest.mark.parametrize("workflow, job, step_id, upstream, input_name", RESOLVERS, ids=REF_IDS)
@pytest.mark.parametrize(
    "ref, expected, patterns",
    [
        ("refs/heads/v1", BRANCH, ["refs/heads/v1"]),
        ("refs/tags/v1", TAG, ["refs/tags/v1", "refs/tags/v1^{}"]),
    ],
    ids=["branch", "tag"],
)
def test_a_qualified_name_picks_the_branch_or_the_tag(workflow, job, step_id, upstream, input_name, ref, expected, patterns, tmp_path):
    r, outputs, calls = resolve(tmp_path, workflow, job, step_id, upstream, ref, refs={"refs/heads/main": MAIN, "refs/heads/v1": BRANCH, "refs/tags/v1": TAG_OBJECT, "refs/tags/v1^{}": TAG})
    assert r.returncode == 0, r.stdout + r.stderr
    assert outputs == {"sha": expected, "short_sha": expected[:7], "ref": ref}
    assert calls == [["git", "ls-remote", f"https://github.com/{upstream}", *patterns]]


@pytest.mark.parametrize("workflow, job, step_id, upstream, input_name", RESOLVERS, ids=REF_IDS)
@pytest.mark.parametrize(
    "refs, expected",
    [
        ({"refs/heads/brandly/x": BRANCH}, BRANCH),
        ({"refs/tags/brandly/x": TAG}, TAG),
        ({"refs/tags/brandly/x": TAG_OBJECT, "refs/tags/brandly/x^{}": TAG}, TAG),
    ],
    ids=["branch", "lightweight-tag", "annotated-tag"],
)
def test_a_branch_or_tag_of_the_upstream_repository_is_tested_at_its_commit(workflow, job, step_id, upstream, input_name, refs, expected, tmp_path):
    r, outputs, calls = resolve(tmp_path, workflow, job, step_id, upstream, "brandly/x", refs={"refs/heads/main": MAIN, **refs})
    assert r.returncode == 0, r.stdout + r.stderr
    assert outputs == {"sha": expected, "short_sha": expected[:7], "ref": "brandly/x"}
    assert [c[0] for c in calls] == ["git"]


@pytest.mark.parametrize("workflow, job, step_id, upstream, input_name", RESOLVERS, ids=REF_IDS)
@pytest.mark.parametrize("ref", ["pull/7/head", "refs/pull/7/head", "7/head", "nope", "refs/heads/pull/7/head", "refs/tags/nope", "refs/remotes/origin/main"])
def test_a_pull_request_ref_or_unknown_name_is_refused(workflow, job, step_id, upstream, input_name, ref, tmp_path):
    r, outputs, _ = resolve(tmp_path, workflow, job, step_id, upstream, ref)
    refused(r, outputs, f"{ref} is not a branch, tag or main commit of {upstream}")


@pytest.mark.parametrize("workflow, job, step_id, upstream, input_name", RESOLVERS, ids=REF_IDS)
def test_a_name_that_is_both_a_branch_and_a_tag_is_refused(workflow, job, step_id, upstream, input_name, tmp_path):
    r, outputs, _ = resolve(tmp_path, workflow, job, step_id, upstream, "v1", refs={"refs/heads/v1": BRANCH, "refs/tags/v1": TAG})
    refused(r, outputs, f"v1 names both a branch and a tag of {upstream}; give refs/heads/v1 or refs/tags/v1")


@pytest.mark.parametrize("workflow, job, step_id, upstream, input_name", RESOLVERS, ids=REF_IDS)
@pytest.mark.parametrize("ref", [BRANCH, BRANCH[:12], BRANCH[:7], "B" * 40], ids=["full", "short", "shortest", "uppercase"])
@pytest.mark.parametrize("status", ["identical", "ahead"])
def test_a_commit_on_main_is_tested(workflow, job, step_id, upstream, input_name, ref, status, tmp_path):
    api = {f"commits/{ref}": {"sha": BRANCH}, f"compare/{BRANCH}...main": {"status": status}}
    r, outputs, calls = resolve(tmp_path, workflow, job, step_id, upstream, ref, api=api)
    assert r.returncode == 0, r.stdout + r.stderr
    assert outputs == {"sha": BRANCH, "short_sha": BRANCH[:7], "ref": ref}
    assert [c[:2] for c in calls if c[0] == "gh"] == [["gh", "api"], ["gh", "api"]]


@pytest.mark.parametrize("workflow, job, step_id, upstream, input_name", RESOLVERS, ids=REF_IDS)
@pytest.mark.parametrize("status", ["behind", "diverged"])
def test_a_commit_off_main_is_refused(workflow, job, step_id, upstream, input_name, status, tmp_path):
    # A fork's commit resolves through the upstream URL (the commits API finds
    # it) but is not on main. For a PR head built on main, compare reports
    # main as "behind" it.
    api: dict = {f"commits/{FORK}": {"sha": FORK}}
    if status is not None:
        api[f"compare/{FORK}...main"] = {"status": status}
    r, outputs, _ = resolve(tmp_path, workflow, job, step_id, upstream, FORK, api=api)
    refused(r, outputs, f"commit {FORK} is not on {upstream} main")


@pytest.mark.parametrize("workflow, job, step_id, upstream, input_name", RESOLVERS, ids=REF_IDS)
@pytest.mark.parametrize("sha", [None, "main", "E" * 40, "e" * 39])
def test_a_commit_the_api_does_not_resolve_to_a_full_sha_is_refused(workflow, job, step_id, upstream, input_name, sha, tmp_path):
    api = {} if sha is None else {f"commits/{FORK[:12]}": {"sha": sha}}
    r, outputs, calls = resolve(tmp_path, workflow, job, step_id, upstream, FORK[:12], api=api)
    refused(r, outputs, f"could not look up commit {FORK[:12]} in {upstream}")
    assert not any("compare/" in " ".join(c) for c in calls)


@pytest.mark.parametrize("workflow, job, step_id, upstream, input_name", RESOLVERS, ids=REF_IDS)
def test_a_failed_comparison_says_so(workflow, job, step_id, upstream, input_name, tmp_path):
    r, outputs, _ = resolve(tmp_path, workflow, job, step_id, upstream, FORK, api={f"commits/{FORK}": {"sha": FORK}})
    refused(r, outputs, f"could not compare commit {FORK} with {upstream} main")


@pytest.mark.parametrize("workflow, job, step_id, upstream, input_name", RESOLVERS, ids=REF_IDS)
def test_a_failed_ref_listing_is_refused(workflow, job, step_id, upstream, input_name, tmp_path):
    r, outputs, _ = resolve(tmp_path, workflow, job, step_id, upstream, "", git_fails=True)
    refused(r, outputs, f"could not list the refs of {upstream}")


def test_the_test_jobs_check_out_the_resolved_commit():
    for job in ("slow-tests", "static-analysis"):
        [checkout] = [s for s in steps(SCHEDULED, job) if str(s.get("uses", "")).startswith("actions/checkout@")]
        assert checkout["with"]["ref"] == "${{ needs.check-commit.outputs.sha }}", job
    nightly = workflow_jobs(NIGHTLY)
    assert nightly["nightly-tests"]["needs"] == "resolve"
    [checkout] = [s for s in nightly["nightly-tests"]["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")]
    assert checkout["with"]["ref"] == "${{ needs.resolve.outputs.sha }}"
    assert nightly["resolve"]["outputs"] == {k: f"${{{{ steps.swe_commit.outputs.{k} }}}}" for k in ("sha", "short_sha", "ref")}
    assert nightly["resolve"]["timeout-minutes"] == 5
    # The checkout is pinned to the SHA, which fetches no tag, and inspect_swe
    # takes its version from git tags (hatch-vcs): without them a release tag's
    # commit installs as a 0.1.dev version.
    assert checkout["with"]["fetch-tags"] is True


def test_the_nightly_report_skips_a_dispatch_the_resolver_refused():
    # A refused dispatch fails in the dispatcher's own view; paging the channel
    # with "tests failed" for it would be a false alarm. A scheduled run that
    # cannot resolve main still reports.
    report = workflow_jobs(NIGHTLY)["report"]
    assert report["needs"] == ["resolve", "nightly-tests"]
    assert report["if"] == "always() && needs.nightly-tests.result != 'cancelled' && (needs.resolve.result == 'success' || github.event_name == 'schedule')"


@pytest.mark.parametrize("workflow", [SCHEDULED, NIGHTLY], ids=REF_IDS)
def test_no_job_reads_an_output_of_a_job_that_runs_third_party_code(workflow):
    # Those jobs run upstream's dependency closure on a runner it can take
    # over, so the values they report are its to choose. The Slack payloads
    # take the commit and ref from the resolving job instead.
    jobs = workflow_jobs(workflow)
    third_party = [name for name, job in jobs.items() if runs_third_party_code(job)]
    text = workflow.read_text()
    for name in third_party:
        assert f"needs.{name}.outputs" not in text, name
        assert "outputs" not in jobs[name], name


# --- pytest_args --------------------------------------------------------------------

FAKE_PYTEST = """#!/usr/bin/env bash
# Record the argument vector pytest would have received, one per line.
printf '%s\\n' "$@" > "$FAKE_PYTEST_ARGV"
"""

FAKE_UV = """#!/usr/bin/env bash
# Run the tool of `uv run --no-sync <tool> ...`; any other call fails.
[ "$1 $2" = "run --no-sync" ] || { echo "unexpected uv call: $*" >&2; exit 2; }
shift 2
exec "$@"
"""

FAKE_PYTHON = """#!/usr/bin/env bash
# Answer the slow-tests step's check for the reportlog plugin from $FAKE_REPORTLOG.
[ "$*" = "-c import pytest_reportlog" ] || { echo "unexpected python call: $*" >&2; exit 2; }
[ "$FAKE_REPORTLOG" = installed ]
"""

PYTEST_STEPS = [(SCHEDULED, "slow-tests", "Run slow tests", "--timeout-method=thread"), (NIGHTLY, "nightly-tests", "Run tests (fast + slow)", "log_level=warning")]
MATRIX = {"mode": "asyncio", "pytest_flags": "", "test_timeout": 900}


def run_pytest_step(tmp_path: Path, workflow: Path, job: str, name: str, pytest_args: str, *, reportlog: bool = True) -> tuple[subprocess.CompletedProcess, list[str] | None]:
    s = step(workflow, job, name)
    assert s["env"]["PYTEST_ARGS"] == "${{ inputs.pytest_args }}"
    argv = tmp_path / "argv"
    path = bin_dir(tmp_path, pytest=FAKE_PYTEST, uv=FAKE_UV, python=FAKE_PYTHON)
    env = {"PATH": f"{path}:{os.environ['PATH']}", "FAKE_PYTEST_ARGV": str(argv), "PYTEST_ARGS": pytest_args, "FAKE_REPORTLOG": "installed" if reportlog else "missing"}
    r = run_bash(render(s["run"], matrix=MATRIX), cwd=tmp_path, env=env)
    return r, argv.read_text().splitlines() if argv.exists() else None


@pytest.mark.parametrize("workflow, job, name, last_fixed", PYTEST_STEPS, ids=REF_IDS)
def test_pytest_args_are_split_on_spaces_and_appended(workflow, job, name, last_fixed, tmp_path):
    r, argv = run_pytest_step(tmp_path, workflow, job, name, "")
    assert r.returncode == 0, r.stdout + r.stderr
    assert argv is not None and argv[-1] == last_fixed

    r, argv = run_pytest_step(tmp_path, workflow, job, name, "  -k not_slow   --maxfail=1 tests/test_x.py::test_y ")
    assert r.returncode == 0, r.stdout + r.stderr
    assert argv is not None and argv[-5:] == [last_fixed, "-k", "not_slow", "--maxfail=1", "tests/test_x.py::test_y"]


@pytest.mark.parametrize("workflow, job, name, last_fixed", PYTEST_STEPS, ids=REF_IDS)
@pytest.mark.parametrize("pytest_args", ["; echo INJECTED", "$(echo INJECTED)", "`echo INJECTED`", "-k 'not slow'", '-k "not slow"', "--maxfail=1\necho INJECTED", "a && echo INJECTED", "-k not_slow > /dev/null", "*"])
def test_pytest_args_outside_the_allowlist_fail_before_pytest_runs(workflow, job, name, last_fixed, pytest_args, tmp_path):
    r, argv = run_pytest_step(tmp_path, workflow, job, name, pytest_args)
    assert r.returncode == 1
    assert "::error::pytest_args may only contain" in r.stdout
    assert "INJECTED" not in r.stdout + r.stderr
    assert argv is None


# --- Per-test durations of the slow tests ------------------------------------------
#
# inspect_ai wraps each async test in a 300 s timeout per attempt and retries
# live-provider tests up to 3 times, so a test can outlast the job's
# --timeout. The slow-tests legs list their slowest phases in the log and
# upload every phase's timing, but nothing else from the report log.

DURATION_FLAGS = ["--durations=50", "--durations-min=1"]
REPORT_LOG_FLAGS = ["--report-log=test-report-log.jsonl", "--report-log-exclude-logs-on-passed-tests"]


def test_slow_tests_report_durations_and_write_a_report_log(tmp_path):
    r, argv = run_pytest_step(tmp_path, SCHEDULED, "slow-tests", "Run slow tests", "")
    assert r.returncode == 0, r.stdout + r.stderr
    assert argv is not None
    i = argv.index(DURATION_FLAGS[0])
    assert argv[i : i + 4] == DURATION_FLAGS + REPORT_LOG_FLAGS
    assert "::notice::" not in r.stdout


def test_slow_tests_run_without_the_report_log_at_a_ref_that_lacks_the_plugin(tmp_path):
    # inspect_ai locks pytest-reportlog since 0.3.259; an older tag still runs.
    r, argv = run_pytest_step(tmp_path, SCHEDULED, "slow-tests", "Run slow tests", "", reportlog=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert argv is not None
    i = argv.index(DURATION_FLAGS[0])
    assert argv[i : i + 2] == DURATION_FLAGS
    assert not any(a.startswith("--report-log") for a in argv), argv
    assert "::notice::The reportlog plugin is not installed" in r.stdout


def report(nodeid: str, when: str, outcome: str, duration: float, start: float, worker: str | None, longrepr=None, sections=()) -> dict:
    return {"nodeid": nodeid, "when": when, "outcome": outcome, "duration": duration, "start": start, "stop": start + duration,
            "worker_id": worker, "longrepr": longrepr, "sections": list(sections), "user_properties": [], "$report_type": "TestReport"}


def utc(start: float) -> str:
    return datetime.fromtimestamp(int(start), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_only_timing_fields_of_the_report_log_reach_the_artifact(tmp_path):
    live = "tests/model/test_grok.py::test_grok_api[grok-4.5]"
    killed = "tests/test_slow.py::test_killed"
    passing = "tests/model/test_openai.py::test_openai_api"
    quick = "tests/model/test_mistral.py::test_mistral_api"
    skipped = "tests/model/test_meta.py::test_meta_api"
    start = 1796669345.56
    lines = [json.dumps(d) for d in [
        {"pytest_version": "8.4.2", "$report_type": "SessionStart"},
        report(live, "setup", "passed", 0.0123, start, "gw4"),
        report(live, "call", "failed", 612.34567, start + 1, "gw4", longrepr="TimeoutError SECRET-RESPONSE", sections=[["Captured stdout call", "SECRET-RESPONSE"]]),
        report(live, "teardown", "passed", 0.5, start + 614, "gw4"),
        # Passing calls, 10 s before 2 s: numeric order, not lexical.
        report(quick, "call", "passed", 2.0, start + 3, "gw2"),
        report(passing, "call", "passed", 10.25, start + 2, "gw1"),
        report(skipped, "setup", "skipped", 0.0009, start + 4, "gw3", longrepr=["tests/model/test_meta.py", 10, "Skipped: no META_API_KEY"]),
        # What xdist records for the test running when the timeout killed its worker.
        report(killed, "???", "failed", 0, 0, None, longrepr="worker 'gw1' crashed while running 'tests/test_slow.py::test_killed'"),
        {"message": "SECRET-RESPONSE", "$report_type": "WarningMessage"},
        {"exitstatus": 1, "$report_type": "SessionFinish"},
    ]]
    lines.append('{"nodeid": "tests/test_cut.py::test_cut", "when')  # cut short when the run was stopped
    (tmp_path / "test-report-log.jsonl").write_text("\n".join(lines))
    s = step(SCHEDULED, "slow-tests", "Extract per-test durations")
    r = run_bash(render(s["run"], matrix=MATRIX), cwd=tmp_path, env={})
    assert r.returncode == 0, r.stdout + r.stderr
    tsv = (tmp_path / "test-durations.tsv").read_text()
    assert "SECRET" not in tsv
    assert [row.split("\t") for row in tsv.splitlines()] == [
        ["duration_s", "phase", "outcome", "worker", "start_utc", "nodeid"],
        ["612.346", "call", "failed", "gw4", utc(start + 1), live],
        ["10.25", "call", "passed", "gw1", utc(start + 2), passing],
        ["2", "call", "passed", "gw2", utc(start + 3), quick],
        ["0.5", "teardown", "passed", "gw4", utc(start + 614), live],
        ["0.012", "setup", "passed", "gw4", utc(start), live],
        ["0.001", "setup", "skipped", "gw3", utc(start + 4), skipped],
        ["0", "???", "failed", "", "", killed],
    ]
    assert "Wrote 7 phase timings to the test-durations-asyncio artifact." in r.stdout


FAILING_JQ = """#!/usr/bin/env bash
# Write part of a table, then fail as jq does on an error.
printf '1.0\\tcall\\tpassed\\tgw0\\t\\ttests/test_x.py::test_partial\\n'
exit 5
"""


def test_a_failed_extraction_fails_the_step_and_leaves_no_table(tmp_path):
    s = step(SCHEDULED, "slow-tests", "Extract per-test durations")
    # GitHub runs `shell: bash` as `bash --noprofile --norc -eo pipefail`, as
    # run_bash does; the default shell (`bash -e`) would let sort hide jq's exit.
    assert s["shell"] == "bash"
    (tmp_path / "test-report-log.jsonl").write_text("{}\n")
    r = run_bash(render(s["run"], matrix=MATRIX), cwd=tmp_path, env={"PATH": f"{bin_dir(tmp_path, jq=FAILING_JQ)}:{os.environ['PATH']}"})
    assert r.returncode != 0
    assert not (tmp_path / "test-durations.tsv").exists()


def test_no_report_log_extracts_nothing(tmp_path):
    s = step(SCHEDULED, "slow-tests", "Extract per-test durations")
    r = run_bash(render(s["run"], matrix=MATRIX), cwd=tmp_path, env={})
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (tmp_path / "test-durations.tsv").exists()


def test_the_durations_artifact_is_uploaded_after_a_failed_run_too_and_cannot_fail_the_leg():
    names = [str(s.get("name", "")) for s in steps(SCHEDULED, "slow-tests")]
    order = [next(i for i, n in enumerate(names) if n.startswith(prefix)) for prefix in ("Run slow tests", "Extract per-test durations", "Upload per-test durations")]
    assert order == sorted(order), names
    extract = step(SCHEDULED, "slow-tests", "Extract per-test durations")
    upload = step(SCHEDULED, "slow-tests", "Upload per-test durations")
    assert extract["if"] == upload["if"] == "${{ !cancelled() }}"
    # A durations failure must not read as a test failure in the report job;
    # a pytest failure still fails the leg.
    assert extract["continue-on-error"] is True and upload["continue-on-error"] is True
    assert "continue-on-error" not in step(SCHEDULED, "slow-tests", "Run slow tests")
    assert upload["uses"].startswith("actions/upload-artifact@")
    assert upload["with"] == {"name": "test-durations-${{ matrix.mode }}", "path": "test-durations.tsv", "if-no-files-found": "ignore"}


def _py314() -> str:
    """A Python 3.14+ executable for creating real Zstandard .eval fixtures."""
    import shutil

    if found := shutil.which("python3.14"):
        return found
    if shutil.which("uv"):
        r = subprocess.run(["uv", "python", "find", "--no-python-downloads", "3.14"], text=True, capture_output=True, check=False)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    if os.environ.get("GITHUB_ACTIONS") == "true":
        pytest.fail("Python 3.14 is not installed; tests.yml installs it")
    pytest.skip("Python 3.14 is not installed (needed for stdlib Zstandard zipfile)")


def _write_eval_zip(path: Path, members: dict[str, bytes] | list[tuple[str, bytes]], *, comment: bytes = b"") -> None:
    import warnings
    import zipfile

    path.parent.mkdir(parents=True, exist_ok=True)
    entries = list(members.items()) if isinstance(members, dict) else members
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Duplicate name:", category=UserWarning)
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.comment = comment
            for name, data in entries:
                zf.writestr(name, data)


def _write_zstd_eval_fixtures(tmp_path: Path, secret: str) -> None:
    """Create Zstandard .eval fixtures using Python 3.14's stdlib zipfile:
    - clean_zstd.eval: valid Zstandard archive
    - superseded_zstd.eval: valid archive with a superseded Zstandard header holding `secret`
      left behind in dead bytes (matching inspect_ai's in-place header replacement)
    - corrupt_zstd.eval: Zstandard archive with corrupted compressed frame bytes (raises ZstdError)
    """
    script = r"""
import pathlib, sys, zipfile

logs = pathlib.Path(sys.argv[1])
secret = sys.argv[2]
logs.mkdir(parents=True, exist_ok=True)

with zipfile.ZipFile(logs / "clean_zstd.eval", "w", compression=zipfile.ZIP_ZSTANDARD) as zf:
    zf.writestr("header.json", b'{"status":"success"}')
    zf.writestr("samples/1_epoch_1.json", b'{"score":0}')

superseded = logs / "superseded_zstd.eval"
with zipfile.ZipFile(superseded, "w", compression=zipfile.ZIP_ZSTANDARD) as zf:
    zf.writestr("header.json", ('{"leaked":"' + secret + '"}').encode())
    zf.writestr("samples/1_epoch_1.json", b'{"score":1}')
with zipfile.ZipFile(superseded, "a", compression=zipfile.ZIP_ZSTANDARD) as zf:
    zf.filelist = [i for i in zf.filelist if i.filename != "header.json"]
    zf.NameToInfo.pop("header.json", None)
    zf.writestr("header.json", b'{"status":"replaced"}')

corrupt = logs / "corrupt_zstd.eval"
with zipfile.ZipFile(corrupt, "w", compression=zipfile.ZIP_ZSTANDARD) as zf:
    zf.writestr("samples/1_epoch_1.json", b'{"body":"' + b"abcdefgh" * 200 + b'"}')
with zipfile.ZipFile(corrupt, "r") as zf:
    info = zf.getinfo("samples/1_epoch_1.json")
    offset = info.header_offset + 30 + len(info.filename) + len(info.extra)
raw = bytearray(corrupt.read_bytes())
raw[offset] ^= 0xFF
raw[offset + 1] ^= 0xFF
corrupt.write_bytes(bytes(raw))
"""
    subprocess.run([_py314(), "-I", "-S", "-c", script, str(tmp_path / "logs"), secret], check=True)


def _run_stage_eval_logs(tmp_path: Path, *, env: dict[str, str] | None = None, stage_dir: Path | None = None) -> tuple[subprocess.CompletedProcess, Path]:
    staged = stage_dir if stage_dir is not None else tmp_path / "staged" / "eval-logs"
    # Stand-in values share no 8+ char substring so each per-credential test
    # can only pass when its own env var is scanned.
    base_env = {
        "ANTHROPIC_API_KEY": "synth-anth-k9m2p7q4x8v1w5z3b6c0d2f4g8h1",
        "GOOGLE_API_KEY": "synth-goog-n3r6t9y2u5i8o1p4a7s0d3f6g9j2",
        "OPENAI_API_KEY": "synth-open-e4w7q0r3t6y9u2i5o8p1a4s7d0f3 ",
        "GITHUB_TOKEN": "synth-ghtk-z8x5c2v9b6n3m0l7k4j1h8g5f2d9",
        "STAGE_DIR": str(staged),
    }
    if env is not None:
        base_env.update(env)
    s = step(NIGHTLY, "nightly-tests", "Stage eval logs")
    r = run_bash(s["run"], cwd=tmp_path, env=base_env)
    return r, staged


def test_the_nightly_stages_and_uploads_eval_logs_only_on_failure():
    job = workflow_jobs(NIGHTLY)["nightly-tests"]
    names = [str(s.get("name", "")) for s in job["steps"]]
    order = [next(i for i, n in enumerate(names) if n.startswith(prefix)) for prefix in ("Run tests (fast + slow)", "Stage eval logs", "Upload eval logs", "Cleanup Docker resources")]
    assert order == sorted(order), names
    run_step = step(NIGHTLY, "nightly-tests", "Run tests (fast + slow)")
    stage = step(NIGHTLY, "nightly-tests", "Stage eval logs")
    upload = step(NIGHTLY, "nightly-tests", "Upload eval logs")
    assert "continue-on-error" not in run_step
    assert stage["id"] == "stage_eval_logs"
    assert stage["if"] == "failure()"
    assert stage["continue-on-error"] is True
    assert stage["shell"] == "bash"
    assert '"$py" -I -S' in stage["run"]
    # Every secret or token given to the test step must also be scanned by staging
    # (both passed in env: and listed in the staging script's SECRET_ENV_VARS).
    secret_env = {k: v for k, v in run_step["env"].items() if "secrets." in str(v) or "github.token" in str(v)}
    assert secret_env
    assert stage["env"] == {**secret_env, "STAGE_DIR": "${{ runner.temp }}/eval-logs"}
    import ast

    m = re.search(r"<<'PY'\n(.*)\nPY\s*$", stage["run"], re.DOTALL)
    assert m is not None, "expected embedded Python script in Stage eval logs"
    tree = ast.parse(m.group(1))
    script_vars = None
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "SECRET_ENV_VARS":
                    script_vars = ast.literal_eval(node.value)
    assert isinstance(script_vars, tuple), f"expected SECRET_ENV_VARS tuple, got {script_vars!r}"
    assert len(script_vars) == len(set(script_vars))
    assert set(script_vars) == set(secret_env)
    assert upload["if"] == "failure() && steps.stage_eval_logs.outcome == 'success'"
    assert upload["continue-on-error"] is True
    assert re.fullmatch(r"actions/upload-artifact@[0-9a-f]{40}", upload["uses"]), upload["uses"]
    assert upload["with"] == {
        "name": "eval-logs",
        "path": "${{ runner.temp }}/eval-logs/**/*.eval",
        "retention-days": 14,
        "if-no-files-found": "ignore",
    }
    # Keep the run block free of GitHub Actions ${{ }} expressions (for
    # injection safety) and under GitHub's documented 21,000-character run limit.
    assert "${{" not in stage["run"]
    assert len(stage["run"]) <= 21_000, f"Stage eval logs run block is {len(stage['run'])} chars (> 21,000)"
    # tests.yml provisions Python 3.14 so the Zstandard staging test always runs in CI,
    # and Stage eval logs looks up the same Python minor version Set up uv installs
    # without falling back to the project's .venv.
    setup_uv = step(NIGHTLY, "nightly-tests", "Set up uv")
    py_ver = setup_uv["with"]["python-version"]
    assert f"python{py_ver}" in stage["run"]
    assert f"uv python find --no-python-downloads --no-project --system {py_ver}" in stage["run"]
    test_steps = yaml.safe_load((ROOT / ".github" / "workflows" / "tests.yml").read_text())["jobs"]["pytest"]["steps"]
    [install] = [s for s in test_steps if s.get("uses") == "./install-python-dependencies"]
    assert install["with"]["python-version"] == py_ver


def test_the_nightly_reserves_ten_minutes_for_recovery_even_with_slow_setup():
    job = workflow_jobs(NIGHTLY)["nightly-tests"]
    job_steps = job["steps"]
    names = [str(s.get("name", "")) for s in job_steps]
    run_idx = names.index("Run tests (fast + slow)")
    stage_idx = names.index("Stage eval logs")
    assert run_idx < stage_idx
    setup_steps = job_steps[:run_idx]
    assert setup_steps, "expected setup steps before Run tests"
    for s in setup_steps:
        timeout = s.get("timeout-minutes")
        assert isinstance(timeout, int) and timeout > 0, f"{s.get('name')!r} must cap timeout-minutes"
    run_timeout = job_steps[run_idx].get("timeout-minutes")
    assert isinstance(run_timeout, int) and run_timeout > 0
    # Even a slow setup consuming every setup step's full cap (at least 10m)
    # must leave at least 10 minutes after the test step times out before the
    # job timeout cancels the run.
    worst_case_setup = sum(s["timeout-minutes"] for s in setup_steps)
    assert worst_case_setup >= 10
    recovery_reserve = job["timeout-minutes"] - worst_case_setup - run_timeout
    assert recovery_reserve >= 10, (
        f"job={job['timeout-minutes']}m - setup={worst_case_setup}m - tests={run_timeout}m = {recovery_reserve}m < 10m"
    )
    stage_timeout = job_steps[stage_idx].get("timeout-minutes")
    upload_idx = names.index("Upload eval logs")
    upload_timeout = job_steps[upload_idx].get("timeout-minutes")
    assert isinstance(stage_timeout, int) and stage_timeout > 0
    assert isinstance(upload_timeout, int) and upload_timeout > 0
    assert stage_timeout + upload_timeout <= recovery_reserve


def test_stage_eval_logs_rejects_line_wrapped_plaintext_and_base64_in_json_and_stays_linear(tmp_path):
    import base64
    import hashlib
    import pprint
    import textwrap
    import time
    import traceback
    import urllib.parse
    import zipfile

    # Non-repeating 160-char synthetic credential (216 Base64 chars, 3+ lines).
    long_key = "synthetic-long-openai-" + "".join(
        hashlib.sha256(f"long-key-{i}".encode()).hexdigest() for i in range(2)
    ) + "-end019283"
    assert len(long_key) == 160
    # Short 36-char token (48 Base64 chars, min Base64 needle 40 chars):
    # wrapped mid-line at 76 cols gives 24 + 24 Base64 chars, so neither line
    # alone matches any needle without wrap normalization or tail overlap.
    mid_key = "synth-mid36-" + hashlib.sha256(b"mid-36-key").hexdigest()[:24]
    assert len(mid_key) == 36
    # Short 30-char plaintext token (p24 = 24, s16 = 16): wrapped 15 + 15 so
    # neither line alone matches without wrap normalization.
    short_plain_key = "synth-p30-" + hashlib.sha256(b"plain-30-key").hexdigest()[:20]
    assert len(short_plain_key) == 30
    # 19-char token ending in \u0 (no p24/s16) with an interior newline so only
    # the EOF escape-carry flush matches when placed at the exact end of a member.
    eof_carry_key = "synth-eof-k7m3p9\\u0"
    assert len(eof_carry_key) == 19

    def wrap_lines(b64_text: str, width: int, sep: str) -> str:
        return sep.join(b64_text[i : i + width] for i in range(0, len(b64_text), width))

    prefix_json = b'{"pad":"'

    # 0. Wrapped plaintext credentials:
    #    - 30-char key split 15 + 15 in JSON (neither p24 nor s16 fits on a line).
    _write_eval_zip(
        tmp_path / "logs" / "wrapped_short_plain_15_15.eval",
        {"samples/1_epoch_1.json": json.dumps({"err": short_plain_key[:15] + "\n" + short_plain_key[15:]}).encode()},
    )
    #    - textwrap.fill on an httpcore LocalProtocolError stored as JSON, plus
    #      a wrapped plaintext key straddling the 64 KiB read boundary.
    wrapped_plain = textwrap.fill(
        f"httpcore.LocalProtocolError: Illegal header value b'Bearer {long_key} '"
    )
    _write_eval_zip(
        tmp_path / "logs" / "wrapped_plaintext_json.eval",
        {"samples/1_epoch_1.json": json.dumps({"diagnostic": wrapped_plain}).encode()},
    )
    plain_json_chunk = json.dumps(wrapped_plain)[1:-1].encode()
    plain_slash = plain_json_chunk.index(b"\\n")
    plain_pad = 65535 - len(prefix_json) - plain_slash
    plain_boundary_payload = prefix_json + b"z" * plain_pad + plain_json_chunk + b'"}'
    assert plain_boundary_payload[65535:65537] == b"\\n"
    _write_eval_zip(
        tmp_path / "logs" / "wrapped_plaintext_boundary.eval",
        {"samples/1_epoch_1.json": plain_boundary_payload},
    )
    # 1. Mid-line 76-char MIME wrapped Base64 of 36-char token (52 prefix chars
    #    + 24 token chars on line 1, 24 token chars on line 2; no single line
    #    contains any 40-char Base64 needle).
    mid_b64_wrapped = base64.encodebytes(b"A" * 39 + mid_key.encode()).decode()
    mid_lines = mid_b64_wrapped.splitlines()
    assert len(mid_lines[0]) == 76 and len(mid_lines[1]) == 24
    _write_eval_zip(
        tmp_path / "logs" / "wrapped_midline_76.eval",
        {"samples/1_epoch_1.json": json.dumps({"diagnostic": mid_b64_wrapped}).encode()},
    )
    #    Same mid-line 76-char wrapped Base64 with JSON \n split across 65535/65536.
    mid_escaped = json.dumps(mid_b64_wrapped)[1:-1].encode()
    mid_slash = mid_escaped.index(b"\\n")
    mid_pad_n = 65535 - len(prefix_json) - mid_slash
    mid_boundary_n = prefix_json + b"p" * mid_pad_n + mid_escaped + b'"}'
    assert mid_boundary_n[65535:65537] == b"\\n"
    _write_eval_zip(
        tmp_path / "logs" / "wrapped_midline_boundary_n.eval",
        {"samples/1_epoch_1.json": mid_boundary_n},
    )
    #    Same mid-line 76-char wrapped Base64 with JSON \u000a split across 65532/65538.
    mid_b64_flat = base64.b64encode(b"A" * 39 + mid_key.encode()).decode()
    mid_u000a = wrap_lines(mid_b64_flat, 76, r"\u000a").encode()
    mid_u_idx = mid_u000a.index(b"\\u000a")
    mid_pad_u = 65532 - len(prefix_json) - mid_u_idx
    mid_boundary_u = prefix_json + b"q" * mid_pad_u + mid_u000a + b'"}'
    assert mid_boundary_u[65532:65538] == b"\\u000a"
    _write_eval_zip(
        tmp_path / "logs" / "wrapped_midline_boundary_u000a.eval",
        {"samples/1_epoch_1.json": mid_boundary_u},
    )
    #    Unwrapped Base64 of 36-char token split 24 / 24 across the 64 KiB boundary
    #    (neither chunk alone holds a 40-char needle; only normalized tail overlap catches it).
    mid_b64_exact = base64.b64encode(mid_key.encode())
    assert len(mid_b64_exact) == 48
    _write_eval_zip(
        tmp_path / "logs" / "unwrapped_b64_norm_overlap.eval",
        {"samples/1_epoch_1.json": b"x" * (65536 - 24) + mid_b64_exact + b"y" * 64},
    )
    # 2. 64-char CRLF wrapping, double-JSON escaping, and URL-safe Base64 of long key.
    wrapped_76 = base64.encodebytes(long_key.encode()).decode()
    b64_std = base64.b64encode(long_key.encode()).decode()
    _write_eval_zip(
        tmp_path / "logs" / "wrapped_json_64_crlf.eval",
        {"samples/1_epoch_1.json": json.dumps({"diagnostic": wrap_lines(b64_std, 64, "\r\n")}).encode()},
    )
    _write_eval_zip(
        tmp_path / "logs" / "wrapped_double_json.eval",
        {"samples/1_epoch_1.json": json.dumps({"nested": json.dumps({"b64": wrapped_76})}).encode()},
    )
    b64_urlsafe = base64.urlsafe_b64encode(long_key.encode()).decode()
    _write_eval_zip(
        tmp_path / "logs" / "wrapped_raw_urlsafe.eval",
        {"samples/1_epoch_1.json": wrap_lines(b64_urlsafe, 64, "\r\n").encode()},
    )
    # 3. pprint.pformat() of nested dicts splitting credentials across narrow
    #    adjacent Python bytes/str literals (neither p24 nor s16 fits on a line).
    pp_bytes = pprint.pformat({"outer": {"headers": {"Authorization": b"Bearer " + long_key.encode()}}}, width=50)
    assert long_key[:24] not in pp_bytes and long_key[-16:] not in pp_bytes
    _write_eval_zip(
        tmp_path / "logs" / "pprint_bytes_json.eval",
        {"samples/1_epoch_1.json": json.dumps({"traceback": pp_bytes}).encode()},
    )
    # Adjacent single-quoted Python str literal continuation (15-char pieces).
    pp_str = "'\n '".join(["Bearer " + long_key[:15], *(long_key[i : i + 15] for i in range(15, len(long_key), 15))])
    pp_str = f"'{pp_str}'"
    assert long_key[:24] not in pp_str and long_key[-16:] not in pp_str
    _write_eval_zip(
        tmp_path / "logs" / "pprint_str_json.eval",
        {"samples/1_epoch_1.json": json.dumps({"traceback": pp_str}).encode()},
    )
    pp_dquote = pprint.pformat({"outer": {"headers": {"Authorization": b"Bearer '" + long_key.encode() + b"'"}}}, width=50)
    assert long_key[:24] not in pp_dquote and long_key[-16:] not in pp_dquote
    _write_eval_zip(
        tmp_path / "logs" / "pprint_dquote_json.eval",
        {"samples/1_epoch_1.json": json.dumps({"traceback": pp_dquote}).encode()},
    )
    pp_escaped = json.dumps(pp_bytes)[1:-1].encode()
    pp_join = pp_escaped.index(b"'\\n") + 1  # place \ of \n at byte 65535
    pp_pad = 65535 - len(prefix_json) - pp_join
    pp_boundary = prefix_json + b"m" * pp_pad + pp_escaped + b'"}'
    assert pp_boundary[65535:65537] == b"\\n"
    _write_eval_zip(
        tmp_path / "logs" / "pprint_bytes_boundary.eval",
        {"samples/1_epoch_1.json": pp_boundary},
    )
    # 3b. ExceptionGroup tracebacks prefix wrapped lines with `|` (and nested
    #     groups with `| |`), splitting pprint bytes literals and textwrap output.
    exc_group = ExceptionGroup(
        "unhandled errors in a TaskGroup",
        [ExceptionGroup("inner", [ValueError(pp_bytes)])],
    )
    eg_trace = "".join(traceback.format_exception(type(exc_group), exc_group, None))
    assert "| " in eg_trace and long_key[:24] not in eg_trace and long_key[-16:] not in eg_trace
    _write_eval_zip(
        tmp_path / "logs" / "exception_group_pprint.eval",
        {"samples/1_epoch_1.json": json.dumps({"error": {"traceback": eg_trace}}).encode()},
    )
    eg_plain = ExceptionGroup(
        "outer",
        [ValueError(short_plain_key[:15] + "\n" + short_plain_key[15:])],
    )
    eg_plain_trace = "".join(traceback.format_exception(type(eg_plain), eg_plain, None))
    assert "| " in eg_plain_trace and short_plain_key[:24] not in eg_plain_trace and short_plain_key[-16:] not in eg_plain_trace
    _write_eval_zip(
        tmp_path / "logs" / "exception_group_plain.eval",
        {"samples/1_epoch_1.json": json.dumps({"error": {"traceback": eg_plain_trace}}).encode()},
    )
    # 3c. Rich-formatted ExceptionGroup tracebacks with Unicode box borders (│)
    #     and ANSI styling (both JSON \u2502/\u001b and raw UTF-8/ESC), plus
    #     splitlines() JSON arrays of pprint bytes and wrapped Base64.
    rich_plain = "\n".join(f"│ {line} │" for line in pp_bytes.splitlines())
    rich_ansi = "\n".join(
        f"\x1b[2m│\x1b[0m \x1b[38;2;120;200;80m{line}\x1b[0m \x1b[2m│\x1b[0m"
        for line in pp_bytes.splitlines()
    )
    _write_eval_zip(
        tmp_path / "logs" / "rich_box_plain.eval",
        {"samples/1_epoch_1.json": json.dumps({"stderr": rich_plain}).encode()},
    )
    _write_eval_zip(
        tmp_path / "logs" / "rich_box_ansi_ascii.eval",
        {"samples/1_epoch_1.json": json.dumps({"stderr": rich_ansi}, ensure_ascii=True).encode()},
    )
    _write_eval_zip(
        tmp_path / "logs" / "rich_box_ansi_utf8.eval",
        {"samples/1_epoch_1.json": json.dumps({"stderr": rich_ansi}, ensure_ascii=False).encode()},
    )
    #     Rich box borders serialized as Python bytes repr (`\xe2\x94\x82`), both
    #     single-read and split across the 64 KiB read boundary.
    rich_bytes_repr = repr(rich_plain.encode())
    _write_eval_zip(
        tmp_path / "logs" / "rich_box_bytes_repr.eval",
        {"samples/1_epoch_1.json": json.dumps({"stderr": rich_bytes_repr}).encode()},
    )
    rich_bytes_json = json.dumps(rich_bytes_repr)[1:-1].encode()
    rb_cut = rich_bytes_json.index(b"\\\\xe2\\\\x94\\\\x82") + 8  # split between \xe2\ and x94\x82
    rb_pad = 65536 - len(prefix_json) - rb_cut
    rb_boundary = prefix_json + b"r" * rb_pad + rich_bytes_json + b'"}'
    assert b"x94" in rb_boundary[65534:65544]
    _write_eval_zip(
        tmp_path / "logs" / "rich_box_bytes_repr_boundary.eval",
        {"samples/1_epoch_1.json": rb_boundary},
    )
    _write_eval_zip(
        tmp_path / "logs" / "pprint_splitlines_json.eval",
        {"samples/1_epoch_1.json": json.dumps({"lines": pp_bytes.splitlines()}).encode()},
    )
    _write_eval_zip(
        tmp_path / "logs" / "b64_splitlines_json.eval",
        {"samples/1_epoch_1.json": json.dumps({"lines": mid_lines}).encode()},
    )
    #     splitlines() JSON array of pprint bytes with the `", "` join straddling 65536.
    pp_lines_json = json.dumps(pp_bytes.splitlines()).encode()
    pp_comma = pp_lines_json.index(b'", "') + 1  # place `,` at byte 65535
    pp_lines_pad = 65535 - len(prefix_json) - pp_comma
    pp_lines_boundary = prefix_json + b"c" * pp_lines_pad + pp_lines_json + b'"}'
    assert pp_lines_boundary[65534:65538] == b'", "'
    _write_eval_zip(
        tmp_path / "logs" / "pprint_splitlines_boundary.eval",
        {"samples/1_epoch_1.json": pp_lines_boundary},
    )
    # 3d. Python list repr() of splitlines() (`['part1', 'part2']` and
    #     `[b'part1', b'part2']`) for wrapped Base64 and plaintext, including a
    #     chunk boundary right inside `', b'`, plus `+` literal concatenation.
    _write_eval_zip(
        tmp_path / "logs" / "pylist_b64_str.eval",
        {"samples/1_epoch_1.json": json.dumps({"err": f"ValueError: {mid_lines!r}"}).encode()},
    )
    mid_bytes_lines = [line.encode() for line in mid_lines]
    _write_eval_zip(
        tmp_path / "logs" / "pylist_b64_bytes.eval",
        {"samples/1_epoch_1.json": json.dumps({"err": f"ValueError: {mid_bytes_lines!r}"}).encode()},
    )
    pylist_bytes_json = json.dumps(f"ValueError: {mid_bytes_lines!r}")[1:-1].encode()
    pylist_sep = pylist_bytes_json.index(b"', b'") + 2  # split right after `',`
    pylist_pad = 65536 - len(prefix_json) - pylist_sep
    pylist_boundary = prefix_json + b"l" * pylist_pad + pylist_bytes_json + b'"}'
    assert pylist_boundary[65534:65539] == b"', b'"
    _write_eval_zip(
        tmp_path / "logs" / "pylist_b64_bytes_boundary.eval",
        {"samples/1_epoch_1.json": pylist_boundary},
    )
    _write_eval_zip(
        tmp_path / "logs" / "py_concat_bytes.eval",
        {"samples/1_epoch_1.json": json.dumps({"err": f"b'{short_plain_key[:15]}' + b'{short_plain_key[15:]}'"}).encode()},
    )
    # 3e. Nested Python bytes literal wrapping (repr(pp_bytes.encode().splitlines())
    #     and pprint.pformat(pp_bytes.encode())).
    _write_eval_zip(
        tmp_path / "logs" / "nested_bytes_list.eval",
        {"samples/1_epoch_1.json": json.dumps({"traceback": f"ValueError: {pp_bytes.encode().splitlines()!r}"}).encode()},
    )
    _write_eval_zip(
        tmp_path / "logs" / "nested_pprint_bytes.eval",
        {"samples/1_epoch_1.json": json.dumps({"traceback": pprint.pformat(pp_bytes.encode())}).encode()},
    )
    # 3f. B1: JSON line array with long blank-line separator (> 48 bytes) in both
    #     a single read and spanning the 64 KiB read boundary at an offset where
    #     a 48-byte lookback cuts a separator right after `,`.
    blank_lines_arr = [short_plain_key[:15]] + [""] * 60 + [short_plain_key[15:]]
    blank_lines_json = json.dumps({"lines": blank_lines_arr}).encode()
    _write_eval_zip(
        tmp_path / "logs" / "b1_blank_lines_single_read.eval",
        {"samples/1_epoch_1.json": blank_lines_json},
    )
    blank_arr_raw = json.dumps(blank_lines_arr).encode()
    # Place byte 65536 inside the 60-blank-line run where a 48-byte lookback
    # cuts a separator right after `,` (reproducing `win,ter`).
    mid_blank_idx = blank_arr_raw.index(b'""') + 66
    blank_pad = 65536 - len(prefix_json) - mid_blank_idx
    blank_boundary = prefix_json + b"w" * blank_pad + blank_arr_raw + b'"}'
    assert blank_boundary[65534:65540] == b'"", ""'
    _write_eval_zip(
        tmp_path / "logs" / "b1_blank_lines_chunk_boundary.eval",
        {"samples/1_epoch_1.json": blank_boundary},
    )
    # 3g. B2: Quoted 1-character middle fragments (`"r"`, `" r"`) must be
    #     preserved when joining JSON arrays and Python bytes lists.
    short_r_key = "synth-winte" + "r" + "time-k9m2p"
    assert len(short_r_key) == 22
    _write_eval_zip(
        tmp_path / "logs" / "b2_json_middle_r.eval",
        {"samples/1_epoch_1.json": json.dumps({"lines": ["synth-winte", "r", "time-k9m2p"]}).encode()},
    )
    _write_eval_zip(
        tmp_path / "logs" / "b2_json_middle_space_r.eval",
        {"samples/1_epoch_1.json": json.dumps({"lines": ["synth-winte", " r", "time-k9m2p"]}).encode()},
    )
    space_r_arr = json.dumps(["synth-winte", " r", "time-k9m2p"]).encode()
    space_r_cut = space_r_arr.index(b'" r"') + 2  # split right before `r`
    space_r_pad = 65536 - len(prefix_json) - space_r_cut
    space_r_boundary = prefix_json + b"s" * space_r_pad + space_r_arr + b'"}'
    assert space_r_boundary[65534:65538] == b'" r"'
    _write_eval_zip(
        tmp_path / "logs" / "b2_json_middle_space_r_boundary.eval",
        {"samples/1_epoch_1.json": space_r_boundary},
    )
    _write_eval_zip(
        tmp_path / "logs" / "b2_py_bytes_middle_r.eval",
        {"samples/1_epoch_1.json": json.dumps({"err": repr([b"synth-winte", b"r", b"time-k9m2p"])}).encode()},
    )
    _write_eval_zip(
        tmp_path / "logs" / "b2_py_bytes_indented_r.eval",
        {"samples/1_epoch_1.json": json.dumps({"msg": "it doesn't work", "err": repr([b"synth-winte", b" r", b"time-k9m2p"])}).encode()},
    )
    _write_eval_zip(
        tmp_path / "logs" / "b2_py_bytes_nested_indented_r.eval",
        {"samples/1_epoch_1.json": json.dumps({"err": repr([b"b'synth-winte'", b"b' r'", b"b'time-k9m2p'"])}).encode()},
    )
    # 3h. B3: Nested groups of lines (nested arrays/lists) and repeatedly
    #     serialized JSON (4x/5x json.dumps with 7–15 backslashes).
    def repeat_json(obj: object, depth: int) -> bytes:
        cur: object = obj
        for _ in range(depth):
            cur = json.dumps(cur)
        assert isinstance(cur, str)
        return cur.encode()

    _write_eval_zip(
        tmp_path / "logs" / "b3_nested_line_groups.eval",
        {"samples/1_epoch_1.json": json.dumps({"groups": [[short_plain_key[:15]], [short_plain_key[15:]]]}).encode()},
    )
    _write_eval_zip(
        tmp_path / "logs" / "b3_deep_nested_bytes_groups.eval",
        {"samples/1_epoch_1.json": json.dumps({"err": repr([[b"synth-winte"], [b"r"], [b"time-k9m2p"]])}).encode()},
    )
    _write_eval_zip(
        tmp_path / "logs" / "b3_repeat_json_4x_array.eval",
        {"samples/1_epoch_1.json": repeat_json([short_plain_key[:15], short_plain_key[15:]], 4)},
    )
    _write_eval_zip(
        tmp_path / "logs" / "b3_repeat_json_5x_nested.eval",
        {"samples/1_epoch_1.json": repeat_json([["synth-winte"], ["r"], ["time-k9m2p"]], 5)},
    )
    _write_eval_zip(
        tmp_path / "logs" / "b3_repeat_json_4x_pp_dquote.eval",
        {"samples/1_epoch_1.json": repeat_json(pp_dquote, 4)},
    )
    _write_eval_zip(
        tmp_path / "logs" / "b3_repeat_json_4x_b64.eval",
        {"samples/1_epoch_1.json": repeat_json(mid_b64_wrapped, 4)},
    )
    # 3i. Escapes split across pprint bytes literals, nested bytes literals with
    #     Basic auth headers, and pprint(json.dumps(pp_bytes.splitlines())).
    _write_eval_zip(
        tmp_path / "logs" / "pprint_rich_ansi_bytes.eval",
        {"samples/1_epoch_1.json": json.dumps({"tb": pprint.pformat(rich_ansi.encode())}).encode()},
    )
    b64_auth_header = b"Basic " + base64.b64encode(b"a:" + long_key.encode())
    _write_eval_zip(
        tmp_path / "logs" / "nested_b64_header_bytes.eval",
        {"samples/1_epoch_1.json": json.dumps({"tb": pprint.pformat({"stderr": b"Illegal header value " + repr(b64_auth_header).encode()})}).encode()},
    )
    _write_eval_zip(
        tmp_path / "logs" / "pprint_json_splitlines.eval",
        {"samples/1_epoch_1.json": json.dumps(pprint.pformat(json.dumps(pp_bytes.splitlines()), width=60)).encode()},
    )
    # 3j. Outer bytes literal wrapping escaped inner bytes literals (`b'...'`
    #     containing `b\'...\'`), plus boundary split across 65535/65536.
    pp_json_split_bytes = json.dumps(pprint.pformat(json.dumps(pp_bytes.splitlines()).encode(), width=60)).encode()
    _write_eval_zip(
        tmp_path / "logs" / "pprint_json_splitlines_bytes.eval",
        {"samples/1_epoch_1.json": pp_json_split_bytes},
    )
    esc_b_idx = pp_json_split_bytes.index(b"b\\\\'")
    pad_esc_b = 65535 - len(prefix_json) - (esc_b_idx + 2)
    pp_json_split_bytes_bnd = prefix_json + b"w" * pad_esc_b + pp_json_split_bytes + b'"}'
    assert pp_json_split_bytes_bnd[65533:65537] == b"b\\\\'"
    _write_eval_zip(
        tmp_path / "logs" / "pprint_json_splitlines_bytes_boundary.eval",
        {"samples/1_epoch_1.json": pp_json_split_bytes_bnd},
    )
    # 3k. Percent-encoded wrapped JSON (`%5Cn` decodes to `\n` only after percent
    #     decoding) and percent-encoded pprint bytes, in member data, across a
    #     64 KiB boundary, and in a ZIP comment.
    url_wrapped_json = urllib.parse.urlencode({"q": json.dumps(textwrap.fill(long_key, width=14))}).encode()
    assert b"%5Cn" in url_wrapped_json
    _write_eval_zip(
        tmp_path / "logs" / "url_encoded_wrapped_json.eval",
        {"samples/1_epoch_1.json": b"https://example.invalid/?" + url_wrapped_json},
    )
    u_pct_idx = url_wrapped_json.index(b"%5Cn")
    u_prefix = b"https://example.invalid/?"
    pad_u_pct = 65534 - len(u_prefix) - u_pct_idx  # %5 at 65534..65535, Cn at 65536..65537
    url_wrapped_bnd = u_prefix + b"k=" + b"a" * (pad_u_pct - 2) + url_wrapped_json
    assert url_wrapped_bnd[65534:65538] == b"%5Cn"
    _write_eval_zip(
        tmp_path / "logs" / "url_encoded_wrapped_json_boundary.eval",
        {"samples/1_epoch_1.json": url_wrapped_bnd},
    )
    _write_eval_zip(
        tmp_path / "logs" / "url_encoded_pprint_bytes.eval",
        {"samples/1_epoch_1.json": b"https://example.invalid/?" + urllib.parse.urlencode({"q": pp_bytes}).encode()},
    )
    _write_eval_zip(
        tmp_path / "logs" / "url_encoded_wrapped_comment.eval",
        {"header.json": b'{"status":"ok"}'},
        comment=url_wrapped_json,
    )
    # 3l. Nested pprint on bytes splitting an inner `b'` prefix across outer
    #     lines (width 60 and narrow width 24 where data `b` also lands right
    #     before an inner closing quote), plus a 64 KiB boundary split.
    inner_pp_28 = pprint.pformat({"Authorization": b"Bearer " + long_key.encode()}, width=28)
    outer_pp_60 = pprint.pformat(("error: " + inner_pp_28).encode(), width=60)
    assert 'b"\n b"\'' in outer_pp_60
    _write_eval_zip(
        tmp_path / "logs" / "pprint_nested_bytes_split_prefix.eval",
        {"samples/1_epoch_1.json": json.dumps({"error": {"traceback": outer_pp_60}}).encode()},
    )
    outer_pp_24 = pprint.pformat(("error: " + inner_pp_28).encode(), width=24)
    _write_eval_zip(
        tmp_path / "logs" / "pprint_nested_bytes_narrow_width24.eval",
        {"samples/1_epoch_1.json": json.dumps({"error": {"traceback": outer_pp_24}}).encode()},
    )
    outer_pp_60_json = json.dumps({"error": {"traceback": outer_pp_60}}).encode()
    split_mark = outer_pp_60_json.index(b'b\\"\\n b\\"')
    pad_split = 65535 - len(prefix_json) - (split_mark + 3)
    outer_pp_60_bnd = prefix_json + b"v" * pad_split + outer_pp_60_json + b'"}'
    _write_eval_zip(
        tmp_path / "logs" / "pprint_nested_bytes_split_boundary.eval",
        {"samples/1_epoch_1.json": outer_pp_60_bnd},
    )
    outer_pp_60_lines_json = json.dumps({"traceback": outer_pp_60.splitlines()}).encode()
    _write_eval_zip(
        tmp_path / "logs" / "pprint_nested_bytes_splitlines_json.eval",
        {"samples/1_epoch_1.json": outer_pp_60_lines_json},
    )
    outer_pp_60_stripped_json = json.dumps({"traceback": [s.strip() for s in outer_pp_60.splitlines()]}).encode()
    _write_eval_zip(
        tmp_path / "logs" / "pprint_nested_bytes_stripped_lines.eval",
        {"samples/1_epoch_1.json": outer_pp_60_stripped_json},
    )
    sep_idx = outer_pp_60_lines_json.index(b'", "')
    pad_sep = 65535 - len(prefix_json) - (sep_idx + 1)
    _write_eval_zip(
        tmp_path / "logs" / "pprint_nested_bytes_splitlines_boundary.eval",
        {"samples/1_epoch_1.json": prefix_json + b"u" * pad_sep + outer_pp_60_lines_json + b'"}'},
    )
    # 4. Clean sibling archive with benign wrapped Base64, benign pprint output,
    #    and long backslash/quote runs (would trigger quadratic regex backtracking).
    benign_b64 = base64.encodebytes(b"ordinary-benign-image-or-output-data-" * 8).decode()
    benign_pp = pprint.pformat({"headers": {"User-Agent": b"inspect-swe-nightly-" * 8}}, width=50)
    clean_body = json.dumps(
        {
            "status": "success",
            "attachment": benign_b64,
            "debug": benign_pp,
            "slashes": "\\" * 20000 + "X",
            "quotes": '\\"' * 5000,
        }
    ).encode()
    _write_eval_zip(
        tmp_path / "logs" / "clean_sibling.eval",
        {"header.json": b'{"status":"success"}', "samples/1_epoch_1.json": clean_body},
    )

    started = time.monotonic()
    r, staged = _run_stage_eval_logs(
        tmp_path,
        env={
            "OPENAI_API_KEY": long_key + " ",
            "GITHUB_TOKEN": mid_key,
            "GOOGLE_API_KEY": short_plain_key,
            "ANTHROPIC_API_KEY": short_r_key,
        },
    )
    elapsed = time.monotonic() - started
    assert r.returncode == 0, r.stdout + r.stderr
    assert elapsed < 10.0, f"staging took {elapsed:.2f}s (possible regex backtracking)"
    assert [p.relative_to(staged).as_posix() for p in staged.rglob("*.eval")] == ["clean_sibling.eval"]
    with zipfile.ZipFile(staged / "clean_sibling.eval", "r") as zf:
        assert zf.read("samples/1_epoch_1.json") == clean_body
    for rejected in (
        "wrapped_short_plain_15_15.eval",
        "wrapped_plaintext_json.eval",
        "wrapped_plaintext_boundary.eval",
        "wrapped_midline_76.eval",
        "wrapped_midline_boundary_n.eval",
        "wrapped_midline_boundary_u000a.eval",
        "unwrapped_b64_norm_overlap.eval",
        "wrapped_json_64_crlf.eval",
        "wrapped_double_json.eval",
        "wrapped_raw_urlsafe.eval",
        "pprint_bytes_json.eval",
        "pprint_str_json.eval",
        "pprint_dquote_json.eval",
        "pprint_bytes_boundary.eval",
        "exception_group_pprint.eval",
        "exception_group_plain.eval",
        "rich_box_plain.eval",
        "rich_box_ansi_ascii.eval",
        "rich_box_ansi_utf8.eval",
        "rich_box_bytes_repr.eval",
        "rich_box_bytes_repr_boundary.eval",
        "pprint_splitlines_json.eval",
        "b64_splitlines_json.eval",
        "pprint_splitlines_boundary.eval",
        "pylist_b64_str.eval",
        "pylist_b64_bytes.eval",
        "pylist_b64_bytes_boundary.eval",
        "py_concat_bytes.eval",
        "nested_bytes_list.eval",
        "nested_pprint_bytes.eval",
        "b1_blank_lines_single_read.eval",
        "b1_blank_lines_chunk_boundary.eval",
        "b2_json_middle_r.eval",
        "b2_json_middle_space_r.eval",
        "b2_json_middle_space_r_boundary.eval",
        "b2_py_bytes_middle_r.eval",
        "b2_py_bytes_indented_r.eval",
        "b2_py_bytes_nested_indented_r.eval",
        "b3_nested_line_groups.eval",
        "b3_deep_nested_bytes_groups.eval",
        "b3_repeat_json_4x_array.eval",
        "b3_repeat_json_5x_nested.eval",
        "b3_repeat_json_4x_pp_dquote.eval",
        "b3_repeat_json_4x_b64.eval",
        "pprint_rich_ansi_bytes.eval",
        "nested_b64_header_bytes.eval",
        "pprint_json_splitlines.eval",
        "pprint_json_splitlines_bytes.eval",
        "pprint_json_splitlines_bytes_boundary.eval",
        "url_encoded_wrapped_json.eval",
        "url_encoded_wrapped_json_boundary.eval",
        "url_encoded_pprint_bytes.eval",
        "url_encoded_wrapped_comment.eval",
        "pprint_nested_bytes_split_prefix.eval",
        "pprint_nested_bytes_narrow_width24.eval",
        "pprint_nested_bytes_split_boundary.eval",
        "pprint_nested_bytes_splitlines_json.eval",
        "pprint_nested_bytes_stripped_lines.eval",
        "pprint_nested_bytes_splitlines_boundary.eval",
    ):
        assert f"::warning::Skipped '{rejected}': matched a job credential" in r.stdout
    for secret_fragment in (long_key, mid_key, short_plain_key, short_r_key, b64_std[:40], b64_std[76:116]):
        assert secret_fragment not in r.stdout + r.stderr

    # EOF carry flush: key ending in \u0 with an internal wrap placed at exact
    # EOF so \u0 stays in the escape decoder carry until EOF (tested in its own single-key dir).
    eof_dir = tmp_path / "eof_carry"
    _write_eval_zip(
        eof_dir / "logs" / "eof_wrap_carry.eval",
        {"samples/1_epoch_1.json": b"prefix=" + eof_carry_key[:10].encode() + b"\n" + eof_carry_key[10:].encode()},
    )
    r_eof, staged_eof = _run_stage_eval_logs(
        eof_dir,
        env={"ANTHROPIC_API_KEY": eof_carry_key, "OPENAI_API_KEY": "", "GOOGLE_API_KEY": "", "GITHUB_TOKEN": ""},
    )
    assert r_eof.returncode == 0, r_eof.stdout + r_eof.stderr
    assert list(staged_eof.rglob("*.eval")) == []
    assert "::warning::Skipped 'eof_wrap_carry.eval': matched a job credential" in r_eof.stdout
    assert eof_carry_key not in r_eof.stdout + r_eof.stderr

    # Indented `b' b'` literal inside a bytes list and adjacent bytes literals
    # (tested with matching key so literal data `b` is never dropped).
    ind_b_dir = tmp_path / "ind_b"
    ind_b_key = "synth-wintebtime-k9m2p"
    _write_eval_zip(
        ind_b_dir / "logs" / "b2_py_bytes_indented_b.eval",
        {"samples/1_epoch_1.json": json.dumps({"err": repr([b"synth-winte", b" b", b"time-k9m2p"])}).encode()},
    )
    _write_eval_zip(
        ind_b_dir / "logs" / "b2_py_bytes_adjacent_b.eval",
        {"samples/1_epoch_1.json": b"b'synth-winte' b' b' b'time-k9m2p'"},
    )
    _write_eval_zip(
        ind_b_dir / "logs" / "b2_py_bytes_adjacent_b_boundary.eval",
        {"samples/1_epoch_1.json": b" " * 65513 + b"b'synth-winte' b' b' b'time-k9m2p'"},
    )
    r_ib, staged_ib = _run_stage_eval_logs(
        ind_b_dir,
        env={"ANTHROPIC_API_KEY": ind_b_key, "OPENAI_API_KEY": "", "GOOGLE_API_KEY": "", "GITHUB_TOKEN": ""},
    )
    assert r_ib.returncode == 0, r_ib.stdout + r_ib.stderr
    assert list(staged_ib.rglob("*.eval")) == []
    assert "::warning::Skipped 'b2_py_bytes_indented_b.eval': matched a job credential" in r_ib.stdout
    assert "::warning::Skipped 'b2_py_bytes_adjacent_b.eval': matched a job credential" in r_ib.stdout
    assert "::warning::Skipped 'b2_py_bytes_adjacent_b_boundary.eval': matched a job credential" in r_ib.stdout

    # Nested pprint switching between single and double quotes around a 21-char
    # credential (no p24/s16) must not leak a stray `b` into the normalized key;
    # also test true mid-key 64 KiB boundary splits for nested prefix and line-array
    # layouts (where neither 64 KiB half alone contains the 21-char key).
    dq_dir = tmp_path / "nested_dq"
    dq_key = "synth-dquote-k9m2p7q4"
    assert len(dq_key) == 21
    dq_inner = pprint.pformat({"Authorization": b'Bearer "' + dq_key.encode() + b'"'}, width=36)
    dq_outer = pprint.pformat(dq_inner.encode(), width=42)
    dq_json = json.dumps({"traceback": dq_outer}).encode()
    _write_eval_zip(dq_dir / "logs" / "pprint_nested_dquote_switch.eval", {"samples/1_epoch_1.json": dq_json})
    _write_eval_zip(
        dq_dir / "logs" / "pprint_nested_dquote_switch_boundary.eval",
        {"samples/1_epoch_1.json": b" " * (65536 - len(dq_json) // 2) + dq_json},
    )
    dq_pp28 = pprint.pformat({"Authorization": b"Bearer " + dq_key.encode()}, width=28)
    dq_pp60 = pprint.pformat(("error: " + dq_pp28).encode(), width=60)
    dq_pp60_json = json.dumps({"traceback": dq_pp60}).encode()
    dq_mid_sep = dq_pp60_json.index(b'b\\"\\n b\\"', dq_pp60_json.index(b"ynth"))
    _write_eval_zip(
        dq_dir / "logs" / "pprint_nested_midkey_split_boundary.eval",
        {"samples/1_epoch_1.json": b" " * (65536 - (dq_mid_sep + 3)) + dq_pp60_json},
    )
    dq_pp60_lines = json.dumps({"traceback": [s.strip() for s in dq_pp60.splitlines()]}).encode()
    dq_line_sep = dq_pp60_lines.index(b'", "', dq_pp60_lines.index(b"ynth"))
    _write_eval_zip(
        dq_dir / "logs" / "pprint_nested_midkey_lines_boundary.eval",
        {"samples/1_epoch_1.json": b" " * (65536 - (dq_line_sep + 2)) + dq_pp60_lines},
    )
    r_dq, staged_dq = _run_stage_eval_logs(
        dq_dir,
        env={"OPENAI_API_KEY": dq_key, "ANTHROPIC_API_KEY": "", "GOOGLE_API_KEY": "", "GITHUB_TOKEN": ""},
    )
    assert r_dq.returncode == 0, r_dq.stdout + r_dq.stderr
    assert list(staged_dq.rglob("*.eval")) == []
    for rejected in (
        "pprint_nested_dquote_switch.eval",
        "pprint_nested_dquote_switch_boundary.eval",
        "pprint_nested_midkey_split_boundary.eval",
        "pprint_nested_midkey_lines_boundary.eval",
    ):
        assert f"::warning::Skipped '{rejected}': matched a job credential" in r_dq.stdout

    # Short accepted secrets (12 and 14 chars) must get 3-alignment Base64 coverage.
    for short_b64_key in ("short-key-12", "short-key-here"):
        sb_dir = tmp_path / f"sb_{len(short_b64_key)}"
        for idx, prefix in enumerate((b":", b"a:", b"ab:")):
            b64_val = base64.b64encode(prefix + short_b64_key.encode()).decode()
            _write_eval_zip(
                sb_dir / "logs" / f"b64_short_{idx}.eval",
                {"samples/1.json": json.dumps({"error": f"Basic {b64_val}"}).encode()},
            )
        r_sb, staged_sb = _run_stage_eval_logs(
            sb_dir,
            env={"GOOGLE_API_KEY": short_b64_key, "ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": "", "GITHUB_TOKEN": ""},
        )
        assert r_sb.returncode == 0, r_sb.stdout + r_sb.stderr
        assert list(staged_sb.rglob("*.eval")) == []
        for idx in range(3):
            assert f"::warning::Skipped 'b64_short_{idx}.eval': matched a job credential" in r_sb.stdout


def test_stage_eval_logs_copies_clean_archives_and_clears_stale_stage_dir(tmp_path):
    import zipfile

    staged = tmp_path / "runner-temp" / "eval-logs"
    _write_eval_zip(staged / "planted.eval", {"header.json": b'{"status":"planted"}'})
    _write_eval_zip(tmp_path / "logs" / "flat.eval", {"header.json": b'{"status":"success"}', "samples/1.json": b'{"score":0}'})
    _write_eval_zip(tmp_path / "logs" / "nested" / "sub.eval", {"header.json": b'{"status":"success"}'})
    (tmp_path / "logs" / "notes.txt").write_text("not an eval")

    r, _ = _run_stage_eval_logs(tmp_path, stage_dir=staged)
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (staged / "planted.eval").exists()
    with zipfile.ZipFile(staged / "flat.eval", "r") as zf:
        assert sorted(zf.namelist()) == ["header.json", "samples/1.json"]
        assert zf.read("header.json") == b'{"status":"success"}'
        assert zf.read("samples/1.json") == b'{"score":0}'
    with zipfile.ZipFile(staged / "nested" / "sub.eval", "r") as zf:
        assert zf.read("header.json") == b'{"status":"success"}'
    assert not (staged / "notes.txt").exists()
    assert not list(staged.rglob("*.part"))
    assert "Staged 2 eval log(s) (0 skipped)." in r.stdout


def test_stage_eval_logs_clears_stale_files_when_no_logs_dir_exists(tmp_path):
    staged = tmp_path / "runner-temp" / "eval-logs"
    _write_eval_zip(staged / "planted.eval", {"header.json": b"{}"})

    r, _ = _run_stage_eval_logs(tmp_path, stage_dir=staged)
    assert r.returncode == 0, r.stdout + r.stderr
    assert not staged.exists()


@pytest.mark.parametrize("var", ["ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "GITHUB_TOKEN"])
def test_stage_eval_logs_refuses_each_job_credential_without_echoing_it(tmp_path, var):
    import hashlib

    # Unique per-var value sharing no 8+ char substring with any other stand-in key.
    secret = f"cred-{var[:4].lower()}-{hashlib.sha256(var.encode()).hexdigest()[:24]}"
    _write_eval_zip(tmp_path / "logs" / "clean.eval", {"header.json": b'{"status":"success"}'})
    _write_eval_zip(
        tmp_path / "logs" / "leaked.eval",
        {"header.json": b"{}", "samples/1_epoch_1.json": json.dumps({"env": {var: secret}}).encode()},
    )

    r, staged = _run_stage_eval_logs(tmp_path, env={var: secret})
    assert r.returncode == 0, r.stdout + r.stderr
    assert (staged / "clean.eval").exists()
    assert not (staged / "leaked.eval").exists()
    assert not list(staged.rglob("*.part"))
    assert "::warning::Skipped 'leaked.eval': matched a job credential" in r.stdout
    assert secret not in r.stdout + r.stderr


def test_stage_eval_logs_catches_traceback_encoded_truncated_path_and_duplicate_member_leaks(tmp_path):
    import base64
    import pprint
    import textwrap
    import urllib.parse

    key_with_space = "synthetic-openai-key-with-space-0123456789abcdef "
    stripped = key_with_space.strip()
    key_with_newline = "synthetic-anthropic-key-with-nl-012345\n6789abcdef"
    gh_token = "synthetic-github-token-0123456789abcdef01"
    google_key = "synthetic-google-key-0123456789abcdef0123"

    # Codex repro: httpcore2.LocalProtocolError with trailing space in traceback.
    _write_eval_zip(
        tmp_path / "logs" / "httpcore_space.eval",
        {"samples/1.json": json.dumps({"traceback": f"httpcore2.LocalProtocolError: Illegal header value b'Bearer {key_with_space}'"}).encode()},
    )
    # Embedded newline in Python bytes repr inside JSON.
    _write_eval_zip(
        tmp_path / "logs" / "repr_newline.eval",
        {"samples/1.json": json.dumps({"traceback": f"Illegal header value {repr(key_with_newline.encode())}"}).encode()},
    )
    # Truncated prefix and suffix leaks.
    _write_eval_zip(tmp_path / "logs" / "prefix.eval", {"samples/1.json": f"key={stripped[:24]}...".encode()})
    _write_eval_zip(tmp_path / "logs" / "suffix.eval", {"samples/1.json": f"key=...{stripped[-16:]}".encode()})
    # URL-encoded forms with reserved characters (/, +, =) and 22-char key
    # (no p24/s16): full quoting, default path quoting (preserves /), lowercase
    # hex, literal + in path, incomplete %/%2 across 64 KiB read boundaries,
    # wrapped JSON URL with escaped slashes, and a clean sibling with benign URLs.
    url_key = "synth-url/k9m2+p7q4=x8"
    assert len(url_key) == 22
    url_dir = tmp_path / "url"
    path_quoted = urllib.parse.quote(url_key)  # default safe="/" preserves /
    assert "/" in path_quoted and "%2B" in path_quoted and "%3D" in path_quoted
    path_lower = path_quoted.lower()
    assert "%2b" in path_lower and "%3d" in path_lower
    _write_eval_zip(
        url_dir / "logs" / "url_encoded.eval",
        {"samples/1.json": f"https://example.invalid/?key={urllib.parse.quote(url_key, safe='')}".encode()},
    )
    _write_eval_zip(
        url_dir / "logs" / "url_path_default.eval",
        {"samples/1.json": f"https://example.invalid/v1/{path_quoted}/run".encode()},
    )
    _write_eval_zip(
        url_dir / "logs" / "url_path_lowercase.eval",
        {"samples/1.json": f"https://example.invalid/v1/{path_lower}/run".encode()},
    )
    _write_eval_zip(
        url_dir / "logs" / "url_path_literal_plus.eval",
        {"samples/1.json": b"https://example.invalid/v1/synth-url/k9m2+p7q4%3dx8/run"},
    )
    # Incomplete % and %2 escapes split right across the 64 KiB read boundary.
    pct_idx = path_lower.index("%2b")
    url_prefix = b"https://example.invalid/v1/"
    pad_pct1 = 65535 - len(url_prefix) - pct_idx  # % at 65535, 2b at 65536
    payload_pct1 = url_prefix + b"a" * pad_pct1 + path_lower.encode() + b"/end"
    assert payload_pct1[65535:65538] == b"%2b"
    _write_eval_zip(url_dir / "logs" / "url_pct_boundary_1.eval", {"samples/1.json": payload_pct1})
    pad_pct2 = 65534 - len(url_prefix) - pct_idx  # %2 at 65534..65535, b at 65536
    payload_pct2 = url_prefix + b"b" * pad_pct2 + path_lower.encode() + b"/end"
    assert payload_pct2[65534:65537] == b"%2b"
    _write_eval_zip(url_dir / "logs" / "url_pct_boundary_2.eval", {"samples/1.json": payload_pct2})
    # JSON-escaped slashes + line wrap splitting %2b across lines.
    _write_eval_zip(
        url_dir / "logs" / "url_wrapped_json.eval",
        {"samples/1.json": rb'{"url":"https:\/\/example.invalid\/synth-url\/k9m2%2\nbp7q4%3dx8"}'},
    )
    # Parenthesized Python bytes concatenation (spaced and unspaced) preserving legitimate `+`.
    _write_eval_zip(
        url_dir / "logs" / "url_parenthesized_bytes_concat.eval",
        {"samples/1.json": b"b'synth-url/' + (b'k9m2+p7q4=x8')"},
    )
    _write_eval_zip(
        url_dir / "logs" / "url_parenthesized_bytes_concat_tight.eval",
        {"samples/1.json": b"b'synth-url/'+(b'k9m2+p7q4=x8')"},
    )
    # Combined nested pprint on bytes + default path quoting, lowercase hex,
    # literal `+` in path (pins stream 3 plus_space=False), textwrap.wrap array,
    # split %2B across 64 KiB (including offsets that hit stream 3's _PctDecoder
    # carry past _py_strip's 3-byte hold-back), lazy-fork state carries, ZIP
    # comment metadata, and percent-encoded wrapped JSON on stream 3.
    url_pp_inner = pprint.pformat({"Authorization": b"Bearer " + path_quoted.encode()}, width=28)
    url_pp_outer = pprint.pformat(("error: " + url_pp_inner).encode(), width=60)
    url_pp_json = json.dumps({"error": {"traceback": url_pp_outer}}).encode()
    _write_eval_zip(url_dir / "logs" / "url_nested_pprint_default.eval", {"samples/1.json": url_pp_json})
    _write_eval_zip(
        url_dir / "logs" / "url_nested_pprint_textwrap.eval",
        {"samples/1.json": json.dumps({"tb": textwrap.wrap(url_pp_outer, width=80)}).encode()},
    )
    url_pp_lower_inner = pprint.pformat({"Authorization": b"Bearer " + path_lower.encode()}, width=28)
    url_pp_lower_outer = pprint.pformat(("error: " + url_pp_lower_inner).encode(), width=60)
    _write_eval_zip(
        url_dir / "logs" / "url_nested_pprint_lower.eval",
        {"samples/1.json": json.dumps({"error": {"traceback": url_pp_lower_outer}}).encode()},
    )
    url_lit_inner = pprint.pformat({"Authorization": b"Bearer synth-url/k9m2+p7q4%3dx8"}, width=28)
    url_lit_outer = pprint.pformat(("error: " + url_lit_inner).encode(), width=60)
    url_lit_json = json.dumps({"error": {"traceback": url_lit_outer}}).encode()
    _write_eval_zip(url_dir / "logs" / "url_nested_pprint_literal_plus.eval", {"samples/1.json": url_lit_json})
    _write_eval_zip(
        url_dir / "logs" / "url_nested_pprint_literal_plus_comment.eval",
        {"header.json": b'{"status":"ok"}'},
        comment=url_lit_json,
    )
    url_pp_pct = url_pp_json.index(b"%2B")
    url_pp_b1 = b"a" * (65535 - url_pp_pct) + url_pp_json
    assert url_pp_b1[65535:65538] == b"%2B"
    _write_eval_zip(url_dir / "logs" / "url_nested_pprint_pct_boundary_1.eval", {"samples/1.json": url_pp_b1})
    url_pp_b2 = b"a" * (65534 - url_pp_pct) + url_pp_json
    assert url_pp_b2[65534:65537] == b"%2B"
    _write_eval_zip(url_dir / "logs" / "url_nested_pprint_pct_boundary_2.eval", {"samples/1.json": url_pp_b2})
    # Raw offsets 65532 and 65529 place `%` and `%2` directly into stream 3's
    # _PctDecoder carry after _py_strip's 3-byte hold-back on chunk 0.
    _write_eval_zip(
        url_dir / "logs" / "url_nested_pprint_pct_carry_1.eval",
        {"samples/1.json": b"a" * (65532 - url_pp_pct) + url_pp_json},
    )
    _write_eval_zip(
        url_dir / "logs" / "url_nested_pprint_pct_carry_2.eval",
        {"samples/1.json": b"a" * (65529 - url_pp_pct) + url_pp_json},
    )
    # Chunk 0 keeps s3 == s2 with pending decoder carry (`%2` + 3-byte hold-back)
    # and inner normalizer/scanner state (`%5C` + 3-byte hold-back) before chunk 1
    # diverges s3 from s2, pinning copy.deepcopy of every nested state field.
    _write_eval_zip(
        url_dir / "logs" / "url_nested_pprint_lazy_fork_carry.eval",
        {"samples/1.json": b"a" * (65536 - 19) + b"synth-url/k9m2%2" + b"   " + b'B" b"\'p7q4\' b" b"\'%3Dx8\'"'},
    )
    _write_eval_zip(
        url_dir / "logs" / "url_nested_pprint_lazy_fork_inner_norm.eval",
        {"samples/1.json": b"a" * (65536 - 23) + b"synth-url/k9m2%2B%5C" + b"   " + b'n" b"\'p7q4\' b" b"\'%3Dx8\'"'},
    )
    _write_eval_zip(
        url_dir / "logs" / "url_nested_pprint_comment.eval",
        {"header.json": b'{"status":"ok"}'},
        comment=url_pp_json,
    )
    url_wrap_q = urllib.parse.urlencode({"q": json.dumps(textwrap.fill(url_key, width=10))})
    assert "%5Cn" in url_wrap_q
    url_wrap_pp_inner = pprint.pformat({"Authorization": b"Bearer " + url_wrap_q.encode()}, width=28)
    url_wrap_pp_outer = pprint.pformat(("error: " + url_wrap_pp_inner).encode(), width=60)
    _write_eval_zip(
        url_dir / "logs" / "url_nested_pprint_wrapped_json.eval",
        {"samples/1.json": json.dumps({"error": {"traceback": url_wrap_pp_outer}}).encode()},
    )
    # Clean sibling containing benign percent-encoded paths and literal plus signs.
    _write_eval_zip(
        url_dir / "logs" / "url_clean_sibling.eval",
        {"samples/1.json": b'{"url":"https://example.invalid/items/foo%20bar+baz%2fqux%3d1"}'},
    )
    r_url, staged_url = _run_stage_eval_logs(
        url_dir,
        env={"OPENAI_API_KEY": url_key, "ANTHROPIC_API_KEY": "", "GOOGLE_API_KEY": "", "GITHUB_TOKEN": ""},
    )
    assert r_url.returncode == 0, r_url.stdout + r_url.stderr
    assert [p.relative_to(staged_url).as_posix() for p in staged_url.rglob("*.eval")] == ["url_clean_sibling.eval"]
    for rejected in (
        "url_encoded.eval",
        "url_path_default.eval",
        "url_path_lowercase.eval",
        "url_path_literal_plus.eval",
        "url_pct_boundary_1.eval",
        "url_pct_boundary_2.eval",
        "url_wrapped_json.eval",
        "url_parenthesized_bytes_concat.eval",
        "url_parenthesized_bytes_concat_tight.eval",
        "url_nested_pprint_default.eval",
        "url_nested_pprint_textwrap.eval",
        "url_nested_pprint_lower.eval",
        "url_nested_pprint_literal_plus.eval",
        "url_nested_pprint_literal_plus_comment.eval",
        "url_nested_pprint_pct_boundary_1.eval",
        "url_nested_pprint_pct_boundary_2.eval",
        "url_nested_pprint_pct_carry_1.eval",
        "url_nested_pprint_pct_carry_2.eval",
        "url_nested_pprint_lazy_fork_carry.eval",
        "url_nested_pprint_lazy_fork_inner_norm.eval",
        "url_nested_pprint_comment.eval",
        "url_nested_pprint_wrapped_json.eval",
    ):
        assert f"::warning::Skipped '{rejected}': matched a job credential" in r_url.stdout
    assert url_key not in r_url.stdout + r_url.stderr
    # Query quote_plus with space + literal + (and space followed by `b` -> `+b'`)
    # in lowercase hex, including inside nested pprint on bytes (stream and metadata).
    qp_key = "synth-a/b+c b=k9m2p7q4"
    assert len(qp_key) == 22
    qp_dir = tmp_path / "url_qp"
    qp_lower = urllib.parse.quote_plus(qp_key).lower()
    assert "+b%3d" in qp_lower
    _write_eval_zip(
        qp_dir / "logs" / "url_quote_plus_lower.eval",
        {"samples/1.json": f"https://example.invalid/?k={qp_lower}".encode()},
    )
    qp_pp_inner = pprint.pformat({"Authorization": b"Bearer " + qp_lower.encode()}, width=28)
    qp_pp_outer = pprint.pformat(("error: " + qp_pp_inner).encode(), width=60)
    qp_pp_json = json.dumps({"error": {"traceback": qp_pp_outer}}).encode()
    _write_eval_zip(qp_dir / "logs" / "url_qp_nested_pprint.eval", {"samples/1.json": qp_pp_json})
    _write_eval_zip(
        qp_dir / "logs" / "url_qp_nested_pprint_comment.eval",
        {"header.json": b'{"status":"ok"}'},
        comment=qp_pp_json,
    )
    _write_eval_zip(qp_dir / "logs" / "clean.eval", {"header.json": b'{"status":"success"}'})
    r_qp, staged_qp = _run_stage_eval_logs(
        qp_dir,
        env={"OPENAI_API_KEY": qp_key, "ANTHROPIC_API_KEY": "", "GOOGLE_API_KEY": "", "GITHUB_TOKEN": ""},
    )
    assert r_qp.returncode == 0, r_qp.stdout + r_qp.stderr
    assert [p.relative_to(staged_qp).as_posix() for p in staged_qp.rglob("*.eval")] == ["clean.eval"]
    for rejected in (
        "url_quote_plus_lower.eval",
        "url_qp_nested_pprint.eval",
        "url_qp_nested_pprint_comment.eval",
    ):
        assert f"::warning::Skipped '{rejected}': matched a job credential" in r_qp.stdout
    # Raw-only URL credential (18 chars raw, but stripping structural delimiters
    # leaves 11 chars < MIN_SECRET_LEN, so only raw percent-decoding can match):
    # pins raw percent-decoding, _PctDecoder carry across 65535/65536, the
    # _TailScanner mirror guard, stream 3 raw matching, and forked raw scanner tail.
    raw_only_url_key = "synth-u'\"[](),k9m2"
    assert len(raw_only_url_key) == 18
    raw_only_q = urllib.parse.quote(raw_only_url_key).lower().encode()
    raw_only_dir = tmp_path / "url_raw_only"
    _write_eval_zip(raw_only_dir / "logs" / "url_raw_only_lower.eval", {"samples/1.json": b"u=" + raw_only_q})
    ro_pct = raw_only_q.index(b"%27")
    ro_b1 = b"a" * (65535 - ro_pct) + raw_only_q + b"/end"
    assert ro_b1[65535:65538] == b"%27"
    _write_eval_zip(raw_only_dir / "logs" / "url_raw_only_pct_boundary_1.eval", {"samples/1.json": ro_b1})
    ro_b2 = b"a" * (65534 - ro_pct) + raw_only_q + b"/end"
    assert ro_b2[65534:65537] == b"%27"
    _write_eval_zip(raw_only_dir / "logs" / "url_raw_only_pct_boundary_2.eval", {"samples/1.json": ro_b2})
    ro_pre = urllib.parse.quote(raw_only_url_key[:10]).lower().encode()
    ro_suf = raw_only_url_key[10:].encode()
    assert b"%" not in ro_suf and b"+" not in ro_suf
    ro_mirror = b"a" * (65536 - len(ro_pre)) + ro_pre + ro_suf + b"z" * 16
    assert ro_mirror[65536 : 65536 + len(ro_suf)] == ro_suf
    _write_eval_zip(raw_only_dir / "logs" / "url_raw_only_mirror_guard.eval", {"samples/1.json": ro_mirror})
    # JSON-escaped newline inserted between `%` and `27` across byte 65535/65536
    # of a raw-only URL key (caught by scanning post-normalized percent-decoded
    # bytes against raw needles).
    ro_wrap_q = raw_only_q[: ro_pct + 1] + b"\\n" + raw_only_q[ro_pct + 1 :]
    ro_wrap = b"a" * (65535 - ro_pct) + ro_wrap_q + b"/end"
    assert ro_wrap[65535:65540] == b"%\\n27"
    _write_eval_zip(raw_only_dir / "logs" / "url_raw_only_wrapped_pct_boundary.eval", {"samples/1.json": ro_wrap})
    ro_pp_inner = pprint.pformat({"Authorization": b"Bearer " + raw_only_q}, width=28)
    ro_pp_outer = pprint.pformat(("error: " + ro_pp_inner).encode(), width=60)
    ro_pp_json = json.dumps({"error": {"traceback": ro_pp_outer}}).encode()
    _write_eval_zip(raw_only_dir / "logs" / "url_raw_only_nested_pprint.eval", {"samples/1.json": ro_pp_json})
    _write_eval_zip(
        raw_only_dir / "logs" / "url_raw_only_nested_pprint_comment.eval",
        {"header.json": b'{"status":"ok"}'},
        comment=ro_pp_json,
    )
    _write_eval_zip(
        raw_only_dir / "logs" / "url_raw_only_lazy_fork_raw_tail.eval",
        {"samples/1.json": b"a" * (65536 - 16) + raw_only_q[:20] + b'" b"\'' + raw_only_q[20:26] + b'\' b" b"\'' + raw_only_q[26:] + b'\'"'},
    )
    _write_eval_zip(raw_only_dir / "logs" / "clean.eval", {"header.json": b'{"status":"success"}'})
    r_ro, staged_ro = _run_stage_eval_logs(
        raw_only_dir,
        env={"OPENAI_API_KEY": raw_only_url_key, "ANTHROPIC_API_KEY": "", "GOOGLE_API_KEY": "", "GITHUB_TOKEN": ""},
    )
    assert r_ro.returncode == 0, r_ro.stdout + r_ro.stderr
    assert [p.relative_to(staged_ro).as_posix() for p in staged_ro.rglob("*.eval")] == ["clean.eval"]
    for rejected in (
        "url_raw_only_lower.eval",
        "url_raw_only_pct_boundary_1.eval",
        "url_raw_only_pct_boundary_2.eval",
        "url_raw_only_mirror_guard.eval",
        "url_raw_only_wrapped_pct_boundary.eval",
        "url_raw_only_nested_pprint.eval",
        "url_raw_only_nested_pprint_comment.eval",
        "url_raw_only_lazy_fork_raw_tail.eval",
    ):
        assert f"::warning::Skipped '{rejected}': matched a job credential" in r_ro.stdout
    # Base64 Basic auth at all three byte alignments (prefix lengths 1, 2, 3).
    for idx, prefix in enumerate((b":", b"a:", b"ab:")):
        b64 = base64.b64encode(prefix + gh_token.encode()).decode()
        _write_eval_zip(tmp_path / "logs" / f"b64_{idx}.eval", {"samples/1.json": f"Basic {b64}".encode()})
    # Zip comment leak and duplicate zip member name leak (second entry carries the secret).
    _write_eval_zip(tmp_path / "logs" / "comment.eval", {"header.json": b"{}"}, comment=google_key.encode())
    _write_eval_zip(
        tmp_path / "logs" / "duplicate.eval",
        [("samples/1.json", b'{"clean": true}'), ("samples/1.json", google_key.encode())],
    )
    # Credential inside a zip member's filename (clean body).
    _write_eval_zip(tmp_path / "logs" / "member_name.eval", {f"samples/{gh_token}.json": b'{"status":"success"}'})
    # Credential inside the filename or parent directory name of an otherwise clean archive.
    _write_eval_zip(tmp_path / "logs" / f"run-{google_key}.eval", {"header.json": b'{"status":"success"}'})
    _write_eval_zip(tmp_path / "logs" / f"dir-{gh_token}" / "clean_inside.eval", {"header.json": b'{"status":"success"}'})
    # Short 22-char credential containing `\x01` (< 24, so no p24/s16 needles)
    # bytes-repr-escaped (`\x01`) and split 11 / 11 across the 64 KiB read
    # boundary: normalized needles do not decode `\x01`, so only raw tail overlap catches it.
    short_boundary_key = "synth-bnd\x0122-q8w3e7r1t"
    assert len(short_boundary_key) == 22
    escaped_boundary = repr(short_boundary_key.encode())[2:-1].encode()
    assert b"\\x01" in escaped_boundary
    # Duplicate member where only the superseded first entry carried a secret:
    # inspect_ai deliberately writes duplicate member names on sample re-log
    # (readers take the last entry), so staging keeps the clean latest entry
    # and strips the superseded one.
    _write_eval_zip(
        tmp_path / "logs" / "duplicate_superseded.eval",
        [("samples/1.json", google_key.encode()), ("samples/1.json", b'{"clean": "latest"}')],
    )
    _write_eval_zip(tmp_path / "logs" / "clean.eval", {"header.json": b'{"status":"success"}'})

    r, staged = _run_stage_eval_logs(
        tmp_path,
        env={
            "OPENAI_API_KEY": key_with_space,
            "ANTHROPIC_API_KEY": key_with_newline,
            "GITHUB_TOKEN": gh_token,
            "GOOGLE_API_KEY": google_key,
        },
    )
    # Run the short 22-char boundary archive in its own env with only one short key
    # so raw tail overlap is driven strictly by that key (and no other needle matches).
    bnd_dir = tmp_path / "bnd"
    _write_eval_zip(
        bnd_dir / "logs" / "boundary.eval",
        {"samples/1.json": b"x" * (65536 - 11) + escaped_boundary + b"y" * 100},
    )
    r_bnd, staged_bnd = _run_stage_eval_logs(
        bnd_dir,
        env={
            "OPENAI_API_KEY": short_boundary_key,
            "ANTHROPIC_API_KEY": "",
            "GOOGLE_API_KEY": "",
            "GITHUB_TOKEN": "",
        },
    )
    assert r_bnd.returncode == 0, r_bnd.stdout + r_bnd.stderr
    assert list(staged_bnd.rglob("*.eval")) == []
    assert "::warning::Skipped 'boundary.eval': matched a job credential" in r_bnd.stdout
    assert r.returncode == 0, r.stdout + r.stderr
    assert sorted(p.relative_to(staged).as_posix() for p in staged.rglob("*.eval")) == ["clean.eval", "duplicate_superseded.eval"]
    assert "::warning::Skipped 'member_name.eval': matched a job credential" in r.stdout
    import zipfile

    rebuilt_dup = staged / "duplicate_superseded.eval"
    assert rebuilt_dup.read_bytes().count(b"PK\x03\x04") == 1
    assert google_key.encode() not in rebuilt_dup.read_bytes()
    with zipfile.ZipFile(rebuilt_dup, "r") as zf:
        assert zf.namelist() == ["samples/1.json"]
        assert zf.read("samples/1.json") == b'{"clean": "latest"}'
    for leaked in (stripped, stripped[:24], gh_token, google_key):
        assert leaked not in r.stdout + r.stderr


def test_stage_eval_logs_handles_zstd_strips_superseded_bytes_and_skips_corrupt_zstd(tmp_path):
    import zipfile

    secret = "synthetic-superseded-openai-key-0123456789abcdef"
    _write_zstd_eval_fixtures(tmp_path, secret)

    r, staged = _run_stage_eval_logs(tmp_path, env={"OPENAI_API_KEY": secret})
    assert r.returncode == 0, r.stdout + r.stderr
    staged_names = sorted(p.relative_to(staged).as_posix() for p in staged.rglob("*.eval"))
    assert staged_names == ["clean_zstd.eval", "superseded_zstd.eval"]
    assert "::warning::Skipped 'corrupt_zstd.eval': ZstdError" in r.stdout

    # The rebuilt archive keeps the live members and drops superseded dead bytes.
    assert (tmp_path / "logs" / "superseded_zstd.eval").read_bytes().count(b"PK\x03\x04") == 3
    rebuilt_raw = (staged / "superseded_zstd.eval").read_bytes()
    assert rebuilt_raw.count(b"PK\x03\x04") == 2
    assert secret.encode() not in rebuilt_raw
    with zipfile.ZipFile(staged / "superseded_zstd.eval", "r") as zf:
        assert zf.read("header.json") == b'{"status":"replaced"}'
        assert zf.read("samples/1_epoch_1.json") == b'{"score":1}'
        for info in zf.infolist():
            assert info.compress_type == zipfile.ZIP_DEFLATED
    with zipfile.ZipFile(staged / "clean_zstd.eval", "r") as zf:
        assert zf.read("header.json") == b'{"status":"success"}'
        assert zf.read("samples/1_epoch_1.json") == b'{"score":0}'


def test_stage_eval_logs_handles_multi_frame_zstd_members(tmp_path):
    import zipfile

    secret = "synth-zstd2-k9p4m7q2x5"
    assert len(secret) == 22
    # Build ZIP archives whose ZIP_ZSTANDARD (method 93) members contain
    # concatenated Zstandard frames (matching inspect_ai's multi-frame writer
    # when a member exceeds one frame).
    script = """
import compression.zstd as zstd
import pathlib, struct, sys, zlib

logs = pathlib.Path(sys.argv[1])
secret = sys.argv[2].encode()
logs.mkdir(parents=True, exist_ok=True)

def write_zstd_zip(path: pathlib.Path, members: list[tuple[str, bytes, bytes, int | None]]) -> None:
    # Each tuple: (filename, uncompressed_bytes, compressed_zstd_bytes, crc_override)
    local_parts = bytearray()
    central_parts = bytearray()
    for name, raw, comp, crc_override in members:
        name_b = name.encode("utf-8")
        crc = zlib.crc32(raw) & 0xFFFFFFFF if crc_override is None else crc_override
        offset = len(local_parts)
        local_parts.extend(struct.pack(
            "<4sHHHHHIIIHH",
            b"PK\\x03\\x04", 20, 0, 93, 0, 0, crc, len(comp), len(raw), len(name_b), 0,
        ))
        local_parts.extend(name_b)
        local_parts.extend(comp)
        central_parts.extend(struct.pack(
            "<4sHHHHHHIIIHHHHHII",
            b"PK\\x01\\x02", 20, 20, 0, 93, 0, 0, crc, len(comp), len(raw),
            len(name_b), 0, 0, 0, 0, 0, offset,
        ))
        central_parts.extend(name_b)
    eocd = struct.pack(
        "<4sHHHHIIH",
        b"PK\\x05\\x06", 0, 0, len(members), len(members), len(central_parts), len(local_parts), 0,
    )
    path.write_bytes(bytes(local_parts) + bytes(central_parts) + eocd)

p1 = b'{"part":1,"data":"' + b"a" * 4096 + b'",'
p2 = b'"part":2,"data":"' + b"b" * 4096 + b'"}'
skip_frame = b"\\x50\\x2a\\x4d\\x18\\x04\\x00\\x00\\x00skip"
write_zstd_zip(
    logs / "clean_multiframe.eval",
    [
        ("header.json", b'{"status":"success"}', zstd.compress(b'{"status":"success"}'), None),
        ("samples/1_epoch_1.json", p1 + p2, skip_frame + zstd.compress(p1) + zstd.compress(b"") + zstd.compress(p2), None),
    ],
)
write_zstd_zip(
    logs / "leak_frame2.eval",
    [
        ("samples/1_epoch_1.json", p1 + secret, zstd.compress(p1) + zstd.compress(secret), None),
    ],
)
write_zstd_zip(
    logs / "leak_across_frames.eval",
    [
        ("samples/1_epoch_1.json", p1 + secret + p2, zstd.compress(p1 + secret[:11]) + zstd.compress(secret[11:] + p2), None),
    ],
)
write_zstd_zip(
    logs / "corrupt_frame2.eval",
    [
        ("samples/1_epoch_1.json", p1 + p2, zstd.compress(p1) + zstd.compress(p2)[:6], None),
    ],
)
write_zstd_zip(
    logs / "badcrc_multiframe.eval",
    [
        ("samples/1_epoch_1.json", p1 + p2, zstd.compress(p1) + zstd.compress(p2), 0x12345678),
    ],
)
"""
    subprocess.run([_py314(), "-I", "-S", "-c", script, str(tmp_path / "logs"), secret], check=True)

    r, staged = _run_stage_eval_logs(tmp_path, env={"OPENAI_API_KEY": secret})
    assert r.returncode == 0, r.stdout + r.stderr
    assert [p.relative_to(staged).as_posix() for p in staged.rglob("*.eval")] == ["clean_multiframe.eval"]
    with zipfile.ZipFile(staged / "clean_multiframe.eval", "r") as zf:
        assert zf.read("header.json") == b'{"status":"success"}'
        expected = b'{"part":1,"data":"' + b"a" * 4096 + b'","part":2,"data":"' + b"b" * 4096 + b'"}'
        assert zf.read("samples/1_epoch_1.json") == expected
        for info in zf.infolist():
            assert info.compress_type == zipfile.ZIP_DEFLATED
    assert "::warning::Skipped 'leak_frame2.eval': matched a job credential" in r.stdout
    assert "::warning::Skipped 'leak_across_frames.eval': matched a job credential" in r.stdout
    assert "::warning::Skipped 'corrupt_frame2.eval':" in r.stdout
    assert "::warning::Skipped 'badcrc_multiframe.eval': BadZipFile" in r.stdout
    assert secret not in r.stdout + r.stderr


def test_stage_eval_logs_fails_closed_on_corrupt_fifo_symlink_and_oversized_archives(tmp_path):
    import struct
    import time
    import zlib

    logs = tmp_path / "logs"
    logs.mkdir()
    _write_eval_zip(logs / "clean.eval", {"header.json": b"{}"})
    # Truncated / non-zip file.
    (logs / "corrupt.eval").write_bytes(b"not a zip archive")
    # Valid zip with a corrupted CRC in its payload.
    import zipfile

    with zipfile.ZipFile(logs / "badcrc.eval", "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("samples/1.json", b"hello world" * 100)
    raw = bytearray((logs / "badcrc.eval").read_bytes())
    payload_pos = raw.index(b"hello world")
    raw[payload_pos] ^= 0xFF
    (logs / "badcrc.eval").write_bytes(bytes(raw))
    # FIFO ending in .eval must not block waiting for a writer.
    os.mkfifo(logs / "pipe.eval")
    # Symlink to a file outside logs/ and symlinked subdirectory.
    outside = tmp_path / "outside.eval"
    _write_eval_zip(outside, {"header.json": b"{}"})
    (logs / "link.eval").symlink_to(outside)
    outside_dir = tmp_path / "outside_dir"
    _write_eval_zip(outside_dir / "escape.eval", {"header.json": b"{}"})
    (logs / "sublink").symlink_to(outside_dir)
    # Artifact-incompatible filenames must be skipped so upload-artifact does
    # not reject the entire batch.
    _write_eval_zip(logs / "A|B.eval", {"header.json": b"{}"})
    _write_eval_zip(logs / "bad:name.eval", {"header.json": b"{}"})
    _write_eval_zip(logs / "bad?dir" / "inside.eval", {"header.json": b"{}"})
    # Zip bomb exceeding the 256 MiB decompressed cap (compresses to ~260 KiB).
    _write_eval_zip(logs / "bomb.eval", {"samples/huge.json": b"\x00" * (260 * 1024 * 1024)})
    # Oversized archive exceeding the 100 MiB compressed cap (sparse file).
    with open(logs / "oversized.eval", "wb") as f:
        f.truncate(100 * 1024 * 1024 + 1)
    # Archive exceeding MAX_MEMBERS (10,000).
    with zipfile.ZipFile(logs / "too_many_members.eval", "w", compression=zipfile.ZIP_STORED) as zf:
        for idx in range(10_001):
            zf.writestr(f"m/{idx}", b"")
    # Archives with unsafe member names (POSIX and Windows traversal/absolute/drive
    # paths, plus a legacy CP437 name whose UTF-8 encoding exceeds the 65,535-byte
    # ZIP header field limit).
    _write_eval_zip(logs / "traversal_member.eval", {"../escape.json": b"{}"})
    _write_eval_zip(logs / "abs_member.eval", {"/abs.json": b"{}"})
    _write_eval_zip(logs / "win_traversal_member.eval", {"..\\outside.json": b"{}"})
    _write_eval_zip(logs / "win_drive_abs_member.eval", {"C:/outside.json": b"{}"})
    _write_eval_zip(logs / "win_drive_rel_member.eval", {"C:outside.json": b"{}"})
    _write_eval_zip(logs / "win_root_member.eval", {"\\outside.json": b"{}"})
    long_cp437 = logs / "long_cp437_name.eval"
    _write_eval_zip(long_cp437, {"A" * 33_000: b"{}"})
    long_cp437.write_bytes(long_cp437.read_bytes().replace(b"A" * 33_000, b"\x82" * 33_000))
    # Archive with a NUL-containing member name (`header.json\x00x`) that Python's
    # zipfile truncates to `header.json`: must be rejected before deduplication.
    nul_zip = logs / "nul_shadow_member.eval"
    local_parts = bytearray()
    central_parts = bytearray()
    for raw_name, body in ((b"header.json", b'{"status":"real"}'), (b"header.json\x00x", b'{"status":"shadow"}')):
        crc = zlib.crc32(body) & 0xFFFFFFFF
        off = len(local_parts)
        local_parts.extend(struct.pack("<4sHHHHHIIIHH", b"PK\x03\x04", 20, 0, 0, 0, 0, crc, len(body), len(body), len(raw_name), 0))
        local_parts.extend(raw_name + body)
        central_parts.extend(
            struct.pack("<4sHHHHHHIIIHHHHHII", b"PK\x01\x02", 20, 20, 0, 0, 0, 0, crc, len(body), len(body), len(raw_name), 0, 0, 0, 0, 0, off)
        )
        central_parts.extend(raw_name)
    eocd = struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 2, 2, len(central_parts), len(local_parts), 0)
    nul_zip.write_bytes(bytes(local_parts) + bytes(central_parts) + eocd)

    started = time.monotonic()
    r, staged = _run_stage_eval_logs(tmp_path)
    elapsed = time.monotonic() - started
    assert r.returncode == 0, r.stdout + r.stderr
    # Preflight declared-size check must skip bomb.eval without decompressing 256 MiB.
    assert elapsed < 10.0, f"staging took {elapsed:.2f}s (expected declared-size preflight to skip bomb.eval quickly)"
    assert [p.relative_to(staged).as_posix() for p in staged.rglob("*.eval")] == ["clean.eval"]
    assert not list(staged.rglob("*.part"))
    assert "::warning::Skipped 'corrupt.eval':" in r.stdout
    assert "::warning::Skipped 'badcrc.eval':" in r.stdout
    assert "::warning::Skipped 'pipe.eval': not a regular file" in r.stdout
    assert "::warning::Skipped 'link.eval': symlink" in r.stdout
    assert "::warning::Skipped 'A|B.eval': artifact-incompatible path" in r.stdout
    assert "::warning::Skipped 'bad:name.eval': artifact-incompatible path" in r.stdout
    assert "::warning::Skipped 'bad?dir/inside.eval': artifact-incompatible path" in r.stdout
    assert "::warning::Skipped 'bomb.eval': size limit exceeded" in r.stdout
    assert "::warning::Skipped 'oversized.eval': archive exceeds size limit" in r.stdout
    assert "::warning::Skipped 'too_many_members.eval': too many archive members" in r.stdout
    assert "::warning::Skipped 'traversal_member.eval': unsafe archive member name" in r.stdout
    assert "::warning::Skipped 'abs_member.eval': unsafe archive member name" in r.stdout
    assert "::warning::Skipped 'win_traversal_member.eval': unsafe archive member name" in r.stdout
    assert "::warning::Skipped 'win_drive_abs_member.eval': unsafe archive member name" in r.stdout
    assert "::warning::Skipped 'win_drive_rel_member.eval': unsafe archive member name" in r.stdout
    assert "::warning::Skipped 'win_root_member.eval': unsafe archive member name" in r.stdout
    assert "::warning::Skipped 'long_cp437_name.eval': unsafe archive member name" in r.stdout
    assert "::warning::Skipped 'nul_shadow_member.eval': unsafe archive member name" in r.stdout

    # Top-level logs/ symlink must be rejected without walking outside the tree.
    symlink_root = tmp_path / "symlink_root"
    symlink_root.mkdir()
    real_logs = tmp_path / "real_outside_logs"
    _write_eval_zip(real_logs / "clean.eval", {"header.json": b"{}"})
    (symlink_root / "logs").symlink_to(real_logs)
    r_sym, staged_sym = _run_stage_eval_logs(symlink_root)
    assert r_sym.returncode == 0, r_sym.stdout + r_sym.stderr
    assert "::warning::Skipped logs: symlink is not allowed" in r_sym.stdout
    assert not staged_sym.exists()


def test_stage_eval_logs_fails_closed_when_no_credentials_are_in_env(tmp_path):
    _write_eval_zip(tmp_path / "logs" / "clean.eval", {"header.json": b"{}"})
    r, staged = _run_stage_eval_logs(
        tmp_path,
        env={"ANTHROPIC_API_KEY": "", "GOOGLE_API_KEY": "", "OPENAI_API_KEY": "", "GITHUB_TOKEN": ""},
    )
    assert r.returncode == 1
    assert not staged.exists()
    assert "::error::No job credentials found in environment" in r.stdout

    # A nonempty secret shorter than MIN_SECRET_LEN (even when other secrets are
    # valid) must also refuse staging rather than silently skip scanning it.
    for short_secret in ("XXXXXX1", "short-key11", "   "):
        _write_eval_zip(tmp_path / "logs" / "short_leak.eval", {"header.json": json.dumps({"err": short_secret}).encode()})
        r_short, staged_short = _run_stage_eval_logs(tmp_path, env={"OPENAI_API_KEY": short_secret})
        assert r_short.returncode == 1
        assert not staged_short.exists()
        assert "::error::Refusing to stage eval logs: OPENAI_API_KEY is too short to scan safely" in r_short.stdout
        if short_secret.strip():
            assert short_secret not in r_short.stdout + r_short.stderr

    # Soft staging deadline exits 0 so already-staged logs still upload instead
    # of letting timeout-minutes: 5 kill the step and skip Upload eval logs.
    # Test both the per-file check (0s) and the mid-stream per-chunk check
    # (stages the tiny newest log, then trips inside a large compressible log
    # without leaving .part files behind).
    dl_dir = tmp_path / "deadline"
    _write_eval_zip(dl_dir / "logs" / "a.eval", {"header.json": b"{}"})
    r_dl, _ = _run_stage_eval_logs(dl_dir, env={"STAGE_DEADLINE_SECONDS": "0"})
    assert r_dl.returncode == 0, r_dl.stdout + r_dl.stderr
    assert "::warning::Staging time budget reached" in r_dl.stdout

    # Candidate discovery caps walk time so a deep directory tree cannot starve
    # staging, and per-file deadline stops between archives deterministically.
    stage_src = re.search(r"<<'PY'\n(.*)\nPY\s*$", step(NIGHTLY, "nightly-tests", "Stage eval logs")["run"], re.DOTALL)
    assert stage_src is not None
    ns: dict = {}
    exec(stage_src.group(1).rsplit("raise SystemExit", 1)[0], ns)
    visited: list[int] = []

    def _fake_walk(*_args, **_kwargs):
        for idx in range(5):
            visited.append(idx)
            yield f"logs/dir_{idx}", [], ["a.eval"]

    walk_dir = tmp_path / "walk_deadline"
    _write_eval_zip(walk_dir / "logs" / "dir_0" / "a.eval", {"header.json": b"{}"})
    _write_eval_zip(walk_dir / "logs" / "dir_1" / "b.eval", {"header.json": b"{}"})
    orig_cwd = os.getcwd()
    orig_walk = ns["os"].walk
    orig_mono = ns["time"].monotonic
    orig_env = os.environ.copy()
    try:
        os.chdir(walk_dir)
        ns["os"].walk = _fake_walk
        os.environ.update(
            STAGE_DIR=str(walk_dir / "staged"),
            STAGE_DEADLINE_SECONDS="0",
            OPENAI_API_KEY="synthetic-deadline-walk-key-012345",
            ANTHROPIC_API_KEY="",
            GOOGLE_API_KEY="",
            GITHUB_TOKEN="",
        )
        assert ns["main"]() == 0
        assert visited == [0], f"expected 0s deadline to stop walk on first dir, visited {visited}"

        # Deterministic clock: discovery finishes dir_0, trips walk_deadline on
        # dir_1 (with overall deadline still ahead), stages dir_0/a.eval, then
        # trips the per-file deadline before dir_1/b.eval.
        visited.clear()
        ticks = iter([0.0, 0.0, 1.0, 6.0, 10.0, 10.0, 10.0, 10.0, 300.0])

        def _walk_two(*_args, **_kwargs):
            visited.append(0)
            yield "logs/dir_0", [], ["a.eval"]
            visited.append(1)
            yield "logs/dir_1", [], ["b.eval"]
            visited.append(2)
            yield "logs/dir_2", [], ["c.eval"]

        ns["os"].walk = _walk_two
        ns["time"].monotonic = lambda: next(ticks, 300.0)
        os.environ["STAGE_DEADLINE_SECONDS"] = "240"
        assert ns["main"]() == 0
        assert visited == [0, 1], f"expected walk_deadline to break before dir_2, visited {visited}"
        assert (walk_dir / "staged" / "dir_0" / "a.eval").exists()
        assert not (walk_dir / "staged" / "dir_1" / "b.eval").exists()
    finally:
        ns["os"].walk = orig_walk
        ns["time"].monotonic = orig_mono
        os.chdir(orig_cwd)
        os.environ.clear()
        os.environ.update(orig_env)

    mid_dl_dir = tmp_path / "mid_deadline"
    _write_eval_zip(mid_dl_dir / "logs" / "2026-12-29T02-00-00_first.eval", {"header.json": b'{"status":"ok"}'})
    heavy_unit = b'{"msg":"hello %20 world + \'quotes\' \\"esc\\" \\n line"}\n'
    _write_eval_zip(mid_dl_dir / "logs" / "2026-12-01T01-00-00_huge.eval", {"samples/1.json": heavy_unit * 1_200_000})
    r_mid, staged_mid = _run_stage_eval_logs(mid_dl_dir, env={"STAGE_DEADLINE_SECONDS": "0.5"})
    assert r_mid.returncode == 0, r_mid.stdout + r_mid.stderr
    assert [p.relative_to(staged_mid).as_posix() for p in staged_mid.rglob("*.eval")] == ["2026-12-29T02-00-00_first.eval"]
    assert not list(staged_mid.rglob("*.part"))
    assert "::warning::Staging time budget reached after 1 eval log(s) (0 skipped)" in r_mid.stdout

    # Logs are sorted newest-first across both siblings and subdirectories
    # (reverse filename order matches inspect_ai's ISO timestamp filenames), so
    # if the budget trips on a huge run, newer failing logs stage before older ones.
    order_dir = tmp_path / "order"
    (order_dir / "logs" / "sub").mkdir(parents=True)
    (order_dir / "logs" / "2026-12-01T01-00-00_older.eval").write_bytes(b"not a zip")
    (order_dir / "logs" / "2026-12-15T01-00-00_mid.eval").write_bytes(b"not a zip")
    (order_dir / "logs" / "sub" / "2026-12-29T01-00-00_newer.eval").write_bytes(b"not a zip")
    r_ord, _ = _run_stage_eval_logs(order_dir)
    assert r_ord.returncode == 0, r_ord.stdout + r_ord.stderr
    assert (
        r_ord.stdout.index("sub/2026-12-29T01-00-00_newer.eval")
        < r_ord.stdout.index("2026-12-15T01-00-00_mid.eval")
        < r_ord.stdout.index("2026-12-01T01-00-00_older.eval")
    )


def test_slow_tests_use_the_classic_compose_builder():
    # Compose 2.38's bake builder gives projects that build the same
    # Dockerfile one shared image ID, so one project's cleanup can delete the
    # image another is building (meridianlabs-ai/inspect_ai#591).
    assert step(SCHEDULED, "slow-tests", "Run slow tests")["env"]["COMPOSE_BAKE"] == "false"


FAKE_DOCKER = """#!/usr/bin/env bash
# Record the argument vector docker would have received, one per line.
printf '%s\\n' "$@" > "$FAKE_DOCKER_ARGV"
exit "${FAKE_DOCKER_EXIT:-0}"
"""
PROXY_COMPOSE = "tests/test_helpers/litellm_proxy/compose.yaml"


def run_pull_step(tmp_path: Path, *, compose_file: bool, docker_exit: int = 0) -> tuple[subprocess.CompletedProcess, list[str] | None]:
    if compose_file:
        (tmp_path / PROXY_COMPOSE).parent.mkdir(parents=True)
        (tmp_path / PROXY_COMPOSE).write_text("services: {}\n")
    argv = tmp_path / "docker-argv"
    path = bin_dir(tmp_path, docker=FAKE_DOCKER)
    s = step(SCHEDULED, "slow-tests", "Pull the litellm-proxy test images")
    env = {"PATH": f"{path}:{os.environ['PATH']}", "FAKE_DOCKER_ARGV": str(argv), "FAKE_DOCKER_EXIT": str(docker_exit)}
    r = run_bash(s["run"], cwd=tmp_path, env=env)
    return r, argv.read_text().splitlines() if argv.exists() else None


def test_slow_tests_pull_the_proxy_images_the_tested_commit_pins(tmp_path):
    r, argv = run_pull_step(tmp_path, compose_file=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert argv == ["compose", "-f", PROXY_COMPOSE, "pull"]


def test_a_failed_pull_of_the_proxy_images_fails_the_job(tmp_path):
    # inspect_ai's litellm-proxy tests skip when their images are absent, so a
    # pull that failed quietly would leave the run green with none of them run.
    r, _ = run_pull_step(tmp_path, compose_file=True, docker_exit=1)
    assert r.returncode != 0


def test_slow_tests_pull_nothing_at_a_ref_that_pins_no_proxy_images(tmp_path):
    r, argv = run_pull_step(tmp_path, compose_file=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert argv is None
    assert "::notice::This inspect_ai commit pins no litellm-proxy test images" in r.stdout


def test_the_proxy_images_are_pulled_before_the_tests():
    names = [str(s.get("name", "")) for s in steps(SCHEDULED, "slow-tests")]
    pull = next(i for i, n in enumerate(names) if n.startswith("Pull the litellm-proxy test images"))
    assert pull < next(i for i, n in enumerate(names) if n.startswith("Run slow tests"))


def test_static_analysis_runs_without_the_retired_tool_support_directory(tmp_path):
    checkout = tmp_path / "inspect_ai"
    checkout.mkdir()
    calls = tmp_path / "lint-calls.txt"
    lint = """#!/usr/bin/env bash
printf '%s:%s %s\\n' "$PWD" "${0##*/}" "$*" >> "$LINT_CALLS"
"""
    env = {"PATH": f"{bin_dir(tmp_path, uv=lint)}:{os.environ['PATH']}", "LINT_CALLS": str(calls)}
    for s in steps(SCHEDULED, "static-analysis"):
        if s.get("name", "").startswith(("Run ruff", "Run mypy")):
            r = run_bash(s["run"], cwd=checkout / s.get("working-directory", "."), env=env)
            assert r.returncode == 0, r.stderr
    assert calls.read_text().splitlines() == [
        f"{checkout}:uv run --no-sync ruff check",
        f"{checkout}:uv run --no-sync ruff format --check",
        f"{checkout}:uv run --no-sync mypy --exclude tests/test_package src tests",
    ]


# --- Locked install -----------------------------------------------------------------
#
# Both jobs install inspect_ai's uv.lock at the tested commit through
# install-python-dependencies and run every tool with `uv run --no-sync`, so no
# step resolves, upgrades, relocks or syncs again. The canaries run the unlocked versions.

INSTALL = "meridianlabs-ai/actions/install-python-dependencies@"
TOOLS = ("pytest", "ruff", "mypy")


@pytest.mark.parametrize("job, without_deps", [("slow-tests", "./tests/test_package"), ("static-analysis", None)])
def test_both_jobs_install_the_lock_file_without_an_actions_cache(job, without_deps):
    installs = [s for s in steps(SCHEDULED, job) if str(s.get("uses", "")).startswith(INSTALL)]
    assert len(installs) == 1, job
    assert re.fullmatch(r"[0-9a-f]{40}", installs[0]["uses"].removeprefix(INSTALL)), installs[0]["uses"]
    expected = {"versions": "locked", "python-version": "3.11", "actions-cache": "none"}
    if without_deps:
        expected["also-install-without-deps"] = without_deps
    assert installs[0]["with"] == expected
    assert not any(str(s.get("uses", "")).startswith("actions/setup-python@") for s in steps(SCHEDULED, job)), job


@pytest.mark.parametrize("job", ["slow-tests", "static-analysis"])
def test_no_run_step_resolves_upgrades_or_relocks(job):
    for s in steps(SCHEDULED, job):
        run = s.get("run") or ""
        for word in ("pip install", "uv pip", "uv lock", "--upgrade"):
            assert word not in run, (job, s.get("name"), word)


@pytest.mark.parametrize("job", ["slow-tests", "static-analysis"])
def test_every_tool_runs_through_uv_run_no_sync(job):
    tools = "|".join(TOOLS)
    calls = [line.strip() for s in steps(SCHEDULED, job) for line in (s.get("run") or "").splitlines()
             if re.search(rf"\b({tools})\b", line)]
    assert calls, job
    for call in calls:
        assert re.match(rf"uv run --no-sync ({tools})\b", call), (job, call)


def test_the_nightly_installs_what_inspect_swe_pr_ci_installs():
    # inspect_swe's PR CI: exactly uv.lock (`uv sync --locked`), inspect-ai
    # included; here with no Actions cache.
    ss = steps(NIGHTLY, "nightly-tests")
    setups = [s for s in ss if str(s.get("uses", "")).startswith("meridianlabs-ai/actions/setup-uv@")]
    installs = [s for s in ss if str(s.get("uses", "")).startswith(INSTALL)]
    assert len(setups) == 1 and len(installs) == 1
    sha = installs[0]["uses"].removeprefix(INSTALL)
    assert re.fullmatch(r"[0-9a-f]{40}", sha) and setups[0]["uses"].endswith("@" + sha)
    assert setups[0]["with"] == {"python-version": "3.14", "actions-cache": "none"}
    assert installs[0]["with"] == {"versions": "locked", "python-version": "3.14", "extras": "dev", "actions-cache": "none"}
    names = [s.get("name") for s in ss]
    assert names.index("Set up uv") + 1 == names.index("Install from uv.lock")
    assert not any(str(s.get("uses", "")).startswith("actions/setup-python@") for s in ss)


def test_no_nightly_step_resolves_upgrades_or_relocks():
    for s in steps(NIGHTLY, "nightly-tests"):
        run = s.get("run") or ""
        for word in ("pip install", "uv pip", "uv lock", "--upgrade"):
            assert word not in run, (s.get("name"), word)


def test_the_nightly_runs_pytest_through_uv_run_no_sync():
    calls = [line.strip() for s in steps(NIGHTLY, "nightly-tests") for line in (s.get("run") or "").splitlines()
             if re.search(r"\bpytest\b", line) and not line.strip().startswith("#")]
    assert calls
    for call in calls:
        assert call.startswith("uv run --no-sync pytest "), call


# --- The last-inspect-ai-sha artifact ---------------------------------------------------

FAKE_GH = r'''#!/usr/bin/env python3
"""Stand-in for gh api: canned run and artifact listings from $FAKE_GH_DIR and artifact zips by id."""
import json, os, pathlib, re, subprocess, sys

args = sys.argv[1:]
store = pathlib.Path(os.environ["FAKE_GH_DIR"])
with (store / "calls.log").open("a") as log:
    log.write(" ".join(args) + "\n")
if args[:1] != ["api"]:
    sys.exit(f"fake gh: unexpected call {args}")
jq = args[args.index("--jq") + 1] if "--jq" in args else None
path = [a for a in args[1:] if not a.startswith("-") and a != jq][0].split("?")[0]
if "/actions/workflows/inspect-ai-scheduled-tests.yml/runs" in path:
    data = (store / "runs.json").read_text()
elif m := re.fullmatch(r"repos/[^/]+/[^/]+/actions/runs/(\d+)/artifacts", path):
    data = json.dumps({"artifacts": json.loads((store / "artifacts.json").read_text()).get(m.group(1), [])})
elif m := re.fullmatch(r"repos/[^/]+/[^/]+/actions/artifacts/(\d+)/zip", path):
    zip_file = store / "zips" / f"{m.group(1)}.zip"
    zip_file.exists() or sys.exit(f"fake gh: HTTP 404 for {path}")
    sys.stdout.buffer.write(zip_file.read_bytes())
    sys.exit(0)
else:
    sys.exit(f"fake gh: unexpected call {args}")
if jq is not None:
    data = subprocess.run(["jq", "-r", jq], input=data, text=True, capture_output=True, check=True).stdout
sys.stdout.write(data)
'''

ARTIFACT = "last-inspect-ai-sha"
# Newest first, as the API lists them: a push run of a modified workflow on a
# branch, a manual run on main, then the genuine scheduled run on main.
RUNS = [(300, "push", "evil"), (200, "workflow_dispatch", "main"), (100, "schedule", "main")]


def sha_zip(content: bytes) -> bytes:
    """A last-inspect-ai-sha artifact as upload-artifact stores it: a zip holding last_sha.txt."""
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("last_sha.txt", content)
    return buf.getvalue()


def download(tmp_path: Path, *, runs=RUNS, artifacts: dict, content: bytes) -> tuple[dict, subprocess.CompletedProcess, list[str]]:
    """Run the download step. `artifacts` maps a run id to its artifacts: a name (the
    zip holds `content`, id = run id * 10 + position) or a dict with name, id, expired
    and content."""
    store = tmp_path / "gh"
    (store / "zips").mkdir(parents=True)
    (store / "runs.json").write_text(json.dumps({"workflow_runs": [{"id": i, "conclusion": "success", "event": e, "head_branch": b} for i, e, b in runs]}))
    listing: dict[str, list] = {}
    for run_id, entries in artifacts.items():
        for pos, entry in enumerate(entries):
            a = {"name": entry, "id": run_id * 10 + pos, "expired": False, "content": content} if isinstance(entry, str) else {"expired": False, "content": content, **entry}
            (store / "zips" / f"{a['id']}.zip").write_bytes(sha_zip(a.pop("content")))
            listing.setdefault(str(run_id), []).append(a)
    (store / "artifacts.json").write_text(json.dumps(listing))
    gh_out = tmp_path / "output.txt"
    gh_out.touch()
    s = step(SCHEDULED, "check-commit", "download_artifact")
    assert s["env"]["DEFAULT_BRANCH"] == "${{ github.event.repository.default_branch || 'main' }}"
    env = {"PATH": f"{bin_dir(tmp_path, gh=FAKE_GH)}:{os.environ['PATH']}", "FAKE_GH_DIR": str(store), "GITHUB_OUTPUT": str(gh_out), "DEFAULT_BRANCH": "main"}
    r = run_bash(render(s["run"], github={"repository": REPO}), cwd=tmp_path, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    calls = (store / "calls.log").read_text().splitlines()
    return parse_outputs(gh_out.read_text()), r, calls


def zip_downloads(calls: list[str]) -> list[str]:
    return [re.search(r"/actions/artifacts/(\d+)/zip", c).group(1) for c in calls if "/zip" in c]


def test_only_a_scheduled_run_on_the_default_branch_is_a_producer(tmp_path):
    outputs, r, calls = download(tmp_path, artifacts={300: [ARTIFACT], 200: [ARTIFACT], 100: [ARTIFACT]}, content=f"{SHA}\n".encode())
    assert outputs == {"last_sha": SHA}
    assert "Found run with artifact: 100 (artifact 1000)" in r.stdout
    assert zip_downloads(calls) == ["1000"]
    assert not any("/runs/300/" in c or "/runs/200/" in c for c in calls)


def test_a_push_run_artifact_alone_is_never_selected(tmp_path):
    outputs, r, calls = download(tmp_path, artifacts={300: [ARTIFACT]}, content=SHA.encode())
    assert outputs == {"last_sha": ""}
    assert "No previous successful scheduled runs with artifacts found" in r.stdout
    assert zip_downloads(calls) == []


def test_the_newest_artifact_of_the_name_is_taken_when_a_run_holds_several(tmp_path):
    # A successful re-run: attempt 1 failed after a test job squatted the
    # name (the report job refused it, so the attempt failed); attempt 2
    # passed and its report job uploaded the genuine one, necessarily later.
    # The run's artifact list holds both; the newest (highest id) is taken,
    # and an expired artifact is not a candidate however new.
    squat = {"name": ARTIFACT, "id": 5001, "content": b"f" * 40}
    genuine = {"name": ARTIFACT, "id": 5002, "content": f"{SHA}\n".encode()}
    expired = {"name": ARTIFACT, "id": 5003, "expired": True, "content": b"e" * 40}
    outputs, r, calls = download(tmp_path, artifacts={100: [squat, genuine, expired]}, content=b"unused")
    assert outputs == {"last_sha": SHA}
    assert "Found run with artifact: 100 (artifact 5002)" in r.stdout
    assert zip_downloads(calls) == ["5002"]
    assert "f" * 40 not in r.stdout


@pytest.mark.parametrize(
    "content",
    [b'x"; echo INJECTED #', f"{SHA}\nforged=INJECTED\n".encode(), SHA.upper().encode(), SHA[:-1].encode(), b"", b"$(echo INJECTED)"],
    ids=["quote-break", "extra-output-line", "uppercase", "short", "empty", "subshell"],
)
def test_artifact_content_that_is_not_a_sha_is_dropped_unechoed(tmp_path, content):
    outputs, r, _ = download(tmp_path, artifacts={100: [ARTIFACT]}, content=content)
    assert outputs == {"last_sha": ""}
    assert "Ignoring artifact from run 100" in r.stdout
    assert "INJECTED" not in r.stdout + r.stderr
    if content.strip():
        assert content.decode().strip() not in r.stdout


# --- Consumers of the outputs ---------------------------------------------------------


@pytest.mark.parametrize("last, skip", [(SHA, "true"), ("", "false"), ("f" * 40, "false")])
def test_skip_decision_reads_both_shas_from_env(tmp_path, last, skip):
    s = step(SCHEDULED, "check-commit", "check_commit_artifact")
    assert s["env"] == {"CURRENT_SHA": "${{ steps.inspect_commit.outputs.sha }}", "LAST_SHA": "${{ steps.download_artifact.outputs.last_sha }}"}
    gh_out = tmp_path / "output.txt"
    gh_out.touch()
    r = run_bash(s["run"], cwd=tmp_path, env={"CURRENT_SHA": SHA, "LAST_SHA": last, "GITHUB_OUTPUT": str(gh_out)})
    assert r.returncode == 0, r.stderr
    assert parse_outputs(gh_out.read_text()) == {"skip_tests": skip}


def test_triage_context_is_built_by_jq_from_env(tmp_path):
    s = step(SCHEDULED, "report", "Upload Slack thread info for triage")
    assert set(s["env"]) == {"CHANNEL", "THREAD_TS", "SHA", "REF"}
    values = {"CHANNEL": 'C01"}\n{"x":"y', "THREAD_TS": "1726000000.123456", "SHA": SHA, "REF": "feature/x"}
    r = run_bash(s["run"], cwd=tmp_path, env=values)
    assert r.returncode == 0, r.stderr
    assert json.loads((tmp_path / ".triage" / "slack_thread.json").read_text()) == {
        "channel": values["CHANNEL"],
        "thread_ts": values["THREAD_TS"],
        "inspect_ai_sha": SHA,
        "inspect_ai_ref": "feature/x",
    }


# --- The token, checkout and cache contract of the jobs that run third-party code ---
#
# slow-tests, static-analysis and nightly-tests install the day's dependency
# closure and run pytest or mypy over it, so whatever they hold reaches code
# this repo does not control. The contract: a job token declared read-only in
# the file (not left to the repository's default setting), no token persisted
# into a checkout, and no Actions cache restored or saved by such a job (a
# cache saved after that code ran would be installed by every later run). The
# step checks below cover what the file asks for; `cache-mode: read` makes the
# token itself refuse a save, which is what stops the closure from saving one
# through the runtime token Runner.Worker holds.


def workflow_jobs(workflow: Path) -> dict:
    return yaml.safe_load(workflow.read_text())["jobs"]


def runs_third_party_code(job: dict) -> bool:
    return any("pip install" in (s.get("run") or "") or "/install-python-dependencies@" in str(s.get("uses", "")) for s in job["steps"])


@pytest.mark.parametrize("workflow", [SCHEDULED, NIGHTLY], ids=REF_IDS)
def test_the_job_token_is_declared_read_only_everywhere(workflow):
    wf = yaml.safe_load(workflow.read_text())
    assert wf["permissions"] == {"contents": "read"}
    for name, job in wf["jobs"].items():
        perms = job.get("permissions", {})
        assert set(perms) <= {"contents", "actions"}, (name, perms)
        assert set(perms.values()) <= {"read"}, (name, perms)


def test_only_the_jobs_that_read_this_repos_run_data_add_actions_read():
    jobs = workflow_jobs(SCHEDULED)
    # check-commit lists runs and downloads the skip-cache artifact; report
    # lists this run's artifacts before it uploads. The jobs that run
    # third-party code inherit the workflow-level contents: read and nothing else.
    assert jobs["check-commit"]["permissions"] == {"contents": "read", "actions": "read"}
    assert jobs["report"]["permissions"] == {"contents": "read", "actions": "read"}
    third_party = {name for name, job in jobs.items() if runs_third_party_code(job)}
    assert third_party == {"slow-tests", "static-analysis"}
    assert all("permissions" not in jobs[name] for name in third_party)
    nightly = workflow_jobs(NIGHTLY)
    assert {name for name, job in nightly.items() if runs_third_party_code(job)} == {"nightly-tests"}
    assert all("permissions" not in job for job in nightly.values())


@pytest.mark.parametrize("workflow", [SCHEDULED, NIGHTLY], ids=REF_IDS)
def test_no_checkout_persists_the_job_token(workflow):
    checkouts = [(name, s) for name, job in workflow_jobs(workflow).items() for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")]
    assert checkouts, "expected at least one checkout"
    for name, s in checkouts:
        assert s["with"].get("persist-credentials") is False, (name, s.get("name"))


@pytest.mark.parametrize("workflow", [SCHEDULED, NIGHTLY], ids=REF_IDS)
def test_no_job_restores_or_saves_an_actions_cache(workflow):
    for name, job in workflow_jobs(workflow).items():
        for s in job["steps"]:
            uses = str(s.get("uses", ""))
            assert "cache" not in uses.lower(), (name, uses)
            if uses.startswith("actions/setup-python@"):
                assert "cache" not in s.get("with", {}) and "cache-dependency-path" not in s.get("with", {}), (name, s["with"])
            if "/install-python-dependencies@" in uses or "/setup-uv@" in uses:
                assert s.get("with", {}).get("actions-cache") == "none", (name, s.get("with"))


@pytest.mark.parametrize("workflow", [SCHEDULED, NIGHTLY], ids=REF_IDS)
def test_every_job_token_can_restore_caches_but_not_save_them(workflow):
    # Claude Security findings 4773471 (scheduled) and 4773276 (nightly).
    # Workflow level covers every job; a job-level key would override it, so
    # the file carries exactly one, at column 0.
    assert yaml.safe_load(workflow.read_text())["cache-mode"] == "read"
    keys = [l for l in workflow.read_text().splitlines() if re.match(r"\s*cache-mode\s*:", l)]
    assert keys == ["cache-mode: read"], keys


# --- The report job's artifact names ------------------------------------------------
#
# The report job is the only intended producer of last-inspect-ai-sha and
# triage-context, but any job of the run can claim those names first, and the
# test jobs run third-party code before report starts. Names are unique per
# attempt, and a re-run may upload them again, so the step refuses a name
# taken since its attempt started (tampering) and notes, without refusing,
# one from a previous attempt.

FAKE_GH_RUN = r'''#!/usr/bin/env python3
"""Stand-in for gh api over one run: its artifact list and its run object from $FAKE_GH_DIR."""
import json, os, pathlib, re, subprocess, sys

args = sys.argv[1:]
store = pathlib.Path(os.environ["FAKE_GH_DIR"])
with (store / "calls.log").open("a") as log:
    log.write(" ".join(args) + "\n")
assert args[0] == "api", args
path = [a for a in args[1:] if not a.startswith("-") and a != (args[args.index("--jq") + 1] if "--jq" in args else None)][0].split("?")[0]
if (store / "fail").exists():
    sys.exit("fake gh: API failure")
if re.fullmatch(r"repos/[^/]+/[^/]+/actions/runs/\d+/artifacts", path):
    data = json.dumps({"artifacts": json.loads((store / "artifacts.json").read_text())})
elif re.fullmatch(r"repos/[^/]+/[^/]+/actions/runs/\d+", path):
    data = (store / "run.json").read_text()
else:
    sys.exit(f"fake gh: unexpected call {args}")
if "--jq" in args:
    data = subprocess.run(["jq", "-r", args[args.index("--jq") + 1]], input=data, text=True, capture_output=True, check=True).stdout
sys.stdout.write(data)
'''

STARTED = "2026-09-22T10:15:25Z"


def artifact(name: str, id: int, created: str, expired: bool = False) -> dict:
    return {"id": id, "name": name, "created_at": created, "expired": expired, "digest": "sha256:" + "0" * 64}


def check_names(tmp_path: Path, *, artifacts: list, tests_passed: bool, event: str = "schedule", fail_api: bool = False, no_started: bool = False) -> subprocess.CompletedProcess:
    store = Path(tempfile.mkdtemp(prefix="gh-", dir=tmp_path))  # one store per call; a test may call twice
    (store / "artifacts.json").write_text(json.dumps(artifacts))
    run = {"id": 35714973776, "run_attempt": 2, "run_started_at": STARTED}
    if no_started:
        del run["run_started_at"]
    (store / "run.json").write_text(json.dumps(run))
    if fail_api:
        (store / "fail").touch()
    s = step(SCHEDULED, "report", "names")
    assert s["name"] == "Refuse an artifact name another job of this attempt took"
    assert s["env"]["UPLOAD_TESTED_SHA"] == "${{ needs.slow-tests.result == 'success' && needs.static-analysis.result == 'success' && github.event_name == 'schedule' }}"
    assert s["env"]["UPLOAD_TRIAGE_CONTEXT"] == "${{ needs.slow-tests.result != 'success' || needs.static-analysis.result != 'success' }}"
    env = {
        "PATH": f"{bin_dir(tmp_path, gh=FAKE_GH_RUN)}:{os.environ['PATH']}",
        "FAKE_GH_DIR": str(store),
        "GH_TOKEN": "fake",
        "REPO": REPO,
        "RUN_ID": "35714973776",
        "RUN_ATTEMPT": "2",
        "UPLOAD_TESTED_SHA": str(tests_passed and event == "schedule").lower(),
        "UPLOAD_TRIAGE_CONTEXT": str(not tests_passed).lower(),
    }
    return run_bash(s["run"], cwd=tmp_path, env=env)


def test_report_uploads_when_no_job_took_its_artifact_name(tmp_path):
    r = check_names(tmp_path, artifacts=[artifact("something-else", 1, "2026-09-22T10:20:00Z")], tests_passed=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "No job of attempt 2 has taken the name(s) triage-context." in r.stdout


def test_report_refuses_a_name_a_job_of_this_attempt_took_and_calls_it_tampering(tmp_path):
    # A test job that ran third-party code created triage-context during this
    # attempt (after run_started_at) and before report ran.
    r = check_names(tmp_path, artifacts=[artifact("triage-context", 900, "2026-09-22T10:28:00Z")], tests_passed=False)
    assert r.returncode == 1
    assert "::error::An artifact named triage-context (id 900, created 2026-09-22T10:28:00Z) already exists in this run, created during attempt 2 (started 2026-09-22T10:15:25Z) before this job ran." in r.stdout
    assert "tampering" in r.stdout


@pytest.mark.parametrize("name, tests_passed", [("triage-context", False), ("last-inspect-ai-sha", True)], ids=["failing-rerun", "passing-rerun"])
def test_report_uploads_beside_a_previous_attempts_artifact_of_the_same_name(tmp_path, name, tests_passed):
    # Review round 1, B1: a re-run is a new attempt and may upload the name
    # again (names are unique per attempt, not per run). An artifact created
    # before this attempt started is noted, not refused: a second failing
    # attempt still publishes its own Slack-thread context, and re-running a
    # green scheduled run still records its tested SHA.
    r = check_names(tmp_path, artifacts=[artifact(name, 800, "2026-09-22T08:30:00Z")], tests_passed=tests_passed)
    assert r.returncode == 0, r.stdout
    assert f"An artifact named {name} (id 800, created 2026-09-22T08:30:00Z) exists from before attempt 2 started (2026-09-22T10:15:25Z): a previous attempt's." in r.stdout
    assert f"No job of attempt 2 has taken the name(s) {name}." in r.stdout
    assert "::error::" not in r.stdout and "tampering" not in r.stdout


def test_report_uploads_nothing_when_the_attempt_start_is_unknown(tmp_path):
    # Without the attempt's start a leftover cannot be told from a squat: fail closed.
    r = check_names(tmp_path, artifacts=[artifact("triage-context", 800, "2026-09-22T08:30:00Z")], tests_passed=False, no_started=True)
    assert r.returncode == 1
    assert "::error::Could not read when attempt 2 started" in r.stdout


def test_report_checks_only_the_name_it_is_about_to_upload(tmp_path):
    # A passing scheduled attempt uploads last-inspect-ai-sha; a triage-context
    # squatted in this very attempt is not its concern (that name is not uploaded).
    r = check_names(tmp_path, artifacts=[artifact("triage-context", 800, "2026-09-22T10:28:00Z")], tests_passed=True)
    assert r.returncode == 0, r.stdout
    assert "No job of attempt 2 has taken the name(s) last-inspect-ai-sha." in r.stdout
    # ... but a squatted last-inspect-ai-sha stops the upload the skip cache would trust.
    r = check_names(tmp_path, artifacts=[artifact("last-inspect-ai-sha", 901, "2026-09-22T10:28:00Z")], tests_passed=True)
    assert r.returncode == 1
    assert "An artifact named last-inspect-ai-sha (id 901" in r.stdout


def test_report_ignores_expired_artifacts_and_uploads_nothing_on_a_passing_push_run(tmp_path):
    r = check_names(tmp_path, artifacts=[artifact("triage-context", 700, "2026-09-22T10:28:00Z", expired=True)], tests_passed=False)
    assert r.returncode == 0, r.stdout
    r = check_names(tmp_path, artifacts=[], tests_passed=True, event="push")
    assert r.returncode == 0 and "This run uploads no artifact." in r.stdout


def test_report_uploads_nothing_when_the_artifact_list_cannot_be_read(tmp_path):
    r = check_names(tmp_path, artifacts=[], tests_passed=False, fail_api=True)
    assert r.returncode == 1
    assert "::error::Could not list this run's artifacts" in r.stdout


def test_the_uploads_wait_for_the_name_check_and_the_identity_is_recorded_from_the_upload_outputs():
    report = workflow_jobs(SCHEDULED)["report"]
    names = [s.get("name") for s in report["steps"]]
    assert names[0] == "Refuse an artifact name another job of this attempt took"
    for s in report["steps"]:
        if s.get("name") in ("Upload Slack thread info for triage", "Upload triage artifact"):
            assert "steps.names.outcome == 'success'" in s["if"], s["name"]
        if s.get("name") in ("Save tested inspect_ai SHA as artifact", "Upload tested SHA artifact"):
            # No always(): a failed name check skips them.
            assert "always()" not in s["if"], s["name"]
    upload = step(SCHEDULED, "report", "triage_context")
    assert upload["uses"].startswith("actions/upload-artifact@") and upload["with"]["name"] == "triage-context"
    assert "overwrite" not in upload["with"]
    record = step(SCHEDULED, "report", "Record the triage-context artifact identity")
    assert record["if"] == "always() && steps.triage_context.outcome == 'success'"
    assert record["env"] == {"ARTIFACT_ID": "${{ steps.triage_context.outputs.artifact-id }}", "ARTIFACT_DIGEST": "${{ steps.triage_context.outputs.artifact-digest }}"}


DIGEST = "63530825b48fcab4917b7b131b7922a24e326c849624ee64fb2ef9f2f9b30cd9"


def record_identity(tmp_path: Path, artifact_id: str, digest: str) -> subprocess.CompletedProcess:
    s = step(SCHEDULED, "report", "Record the triage-context artifact identity")
    return run_bash(s["run"], cwd=tmp_path, env={"ARTIFACT_ID": artifact_id, "ARTIFACT_DIGEST": digest})


def test_the_recorded_identity_is_one_fixed_shape_line(tmp_path):
    r = record_identity(tmp_path, "10689465503", DIGEST)
    assert r.returncode == 0, r.stderr
    assert r.stdout == f"triage-context-artifact id=10689465503 digest=sha256:{DIGEST}\n"


@pytest.mark.parametrize("artifact_id, digest", [("", DIGEST), ("10689465503", ""), ("123; echo x", DIGEST), ("123", DIGEST.upper()), ("123", DIGEST[:-1])])
def test_a_malformed_upload_output_records_nothing_and_fails(tmp_path, artifact_id, digest):
    r = record_identity(tmp_path, artifact_id, digest)
    assert r.returncode == 1
    assert "triage-context-artifact id=" not in r.stdout
    assert "::error::upload-artifact returned no artifact id and digest" in r.stdout
