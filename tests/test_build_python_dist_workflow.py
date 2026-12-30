"""Tests for build-python-dist.yml.

The build runs the calling repo's build backend, so it holds only the read-only
job token, has no environment, no secret and no `id-token: write`, persists no
checkout credential and uses no Actions cache. It installs the build tools from
the caller's hashed requirements file and builds with them alone. The caller
publishes from its own job, which downloads this run's artifact by its ID.

With `tag`, it builds the commit the release recorded, with no tag but the
release's, and fails unless the wheel and sdist carry the tag's version. The
release check is the one publish-docs.yml runs (release_commit in
.github/scripts/release-pr-provenance.sh), which test_publish_docs_workflow.py
covers case by case; here it runs through that file's gh stand-in.

Run with `python3 -m pytest` from the repo root (needs pytest, PyYAML and jq).
"""

from __future__ import annotations

import io
import os
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest
import yaml
from test_publish_docs_workflow import HEAD_SHA, RUN_SHA, TAG_SHA, run_check_ref
from test_publish_docs_workflow import restore_tag as docs_restore_tag

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "build-python-dist.yml"
TESTS_WORKFLOW = ROOT / ".github" / "workflows" / "tests.yml"


def workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def build() -> dict:
    return workflow()["jobs"]["build"]


def steps_using(action: str) -> list[dict]:
    return [s for s in build()["steps"] if str(s.get("uses", "")).startswith(f"{action}@")]


def step(name: str) -> dict:
    return next(s for s in build()["steps"] if s.get("name") == name)


def repo_checkout() -> dict:
    [checkout] = [s for s in steps_using("actions/checkout") if "repository" not in s["with"]]
    return checkout


# --- The build holds no publishing credential ---------------------------------------


def test_the_build_is_the_only_job():
    assert list(workflow()["jobs"]) == ["build"]


def test_the_workflow_token_is_read_only_and_no_job_widens_it():
    assert workflow()["permissions"] == {"contents": "read"}
    assert all("permissions" not in j for j in workflow()["jobs"].values())


def test_no_job_has_an_environment():
    assert all("environment" not in j for j in workflow()["jobs"].values())


def test_no_job_references_a_secret():
    assert "secrets." not in WORKFLOW.read_text()


def test_the_build_persists_no_credential_and_uses_no_actions_cache():
    assert build()["cache-mode"] == "none"
    checkouts = steps_using("actions/checkout")
    assert checkouts
    assert all(s["with"].get("persist-credentials") is False for s in checkouts)
    installs = [s for s in build()["steps"] if "install-python-dependencies@" in str(s.get("uses", ""))]
    assert [s["with"]["actions-cache"] for s in installs] == ["none"]


# --- The build -----------------------------------------------------------------------


def test_the_checkout_takes_the_release_commit_alone_with_a_tag_and_every_tag_without():
    checkout = repo_checkout()["with"]
    assert checkout["ref"] == "${{ steps.release.outputs.sha }}"
    # `false || 0` is 0; `cond && 0 || 1` would always be 1.
    assert checkout["fetch-depth"] == "${{ inputs.tag != '' && 1 || 0 }}"
    # Fetching tags at depth 1 would bring back every tag on the release commit.
    assert "fetch-tags" not in checkout
    assert checkout["lfs"] == "${{ inputs.lfs }}"


def test_the_build_tools_install_from_the_hashed_requirements_file():
    [install] = [s for s in build()["steps"] if "install-python-dependencies@" in str(s.get("uses", ""))]
    assert install["uses"].startswith("meridianlabs-ai/actions/install-python-dependencies@")
    assert install["with"]["versions"] == "hashed-requirements"
    assert install["with"]["requirements-file"] == "scripts/build-dist/requirements.txt"
    assert install["with"]["package-format"] == "wheels-only"
    # A [tool.uv] setting of the caller's (an unpinned constraint-dependencies
    # entry, say) must not reach the --require-hashes install.
    assert install["with"]["project-uv-settings"] == "ignore"
    assert install["with"]["python-version"] == "${{ inputs.python-version }}"
    assert install["with"]["environment-dir"] == "${{ runner.temp }}/build-venv"


def test_the_build_uses_only_the_installed_build_tools():
    [step] = [s for s in build()["steps"] if s.get("name") == "Build"]
    assert '"$RUNNER_TEMP/build-venv/bin/python" -m build --no-isolation' in step["run"]


def test_no_expression_reaches_a_run_script():
    for s in build()["steps"]:
        assert "${{" not in (s.get("run") or ""), s.get("name")


def test_the_upload_fails_on_no_files_and_a_rerun_replaces_it():
    [upload] = steps_using("actions/upload-artifact")
    assert upload["with"] == {
        "name": "dist",
        "path": "dist/",
        "if-no-files-found": "error",
        "overwrite": True,
    }


def test_the_artifact_id_output_comes_from_the_upload_step():
    [upload] = steps_using("actions/upload-artifact")
    assert build()["outputs"] == {"artifact-id": f"${{{{ steps.{upload['id']}.outputs.artifact-id }}}}"}
    outputs = workflow()["on"]["workflow_call"]["outputs"]
    assert list(outputs) == ["artifact-id"]
    assert outputs["artifact-id"]["value"] == "${{ jobs.build.outputs.artifact-id }}"


def test_the_inputs_are_python_version_lfs_and_tag():
    inputs = workflow()["on"]["workflow_call"]["inputs"]
    assert list(inputs) == ["python-version", "lfs", "tag"]
    assert inputs["python-version"]["required"] is True
    assert (inputs["lfs"]["type"], inputs["lfs"]["default"]) == ("boolean", False)
    assert (inputs["tag"]["type"], inputs["tag"]["default"]) == ("string", "")


# --- With `tag`, the build is of the release ------------------------------------------

TAG_STEPS = ["Fetch release checks", "Release commit", "Restore the release tag", "Check the built versions"]


def test_the_release_steps_run_only_with_a_tag_and_in_order():
    for name in TAG_STEPS:
        assert step(name)["if"] == "${{ inputs.tag != '' }}", name
    order = [s.get("name") or s["uses"].split("@")[0] for s in build()["steps"]]
    assert order == [
        "Fetch release checks",
        "Release commit",
        "actions/checkout",
        "Restore the release tag",
        "meridianlabs-ai/actions/install-python-dependencies",
        "Build",
        "Check the built versions",
        "actions/upload-artifact",
    ]


def test_the_checks_come_from_this_workflows_own_commit():
    fetch = step("Fetch release checks")
    assert fetch["uses"].startswith("actions/checkout@")
    assert fetch["with"] == {
        "repository": "${{ job.workflow_repository }}",
        "ref": "${{ job.workflow_sha }}",
        "persist-credentials": False,
        "sparse-checkout": ".github/scripts/release-pr-provenance.sh",
        "sparse-checkout-cone-mode": False,
        "path": "_meridian_release_checks",
    }


def test_the_release_check_is_publish_docs_check():
    release = step("Release commit")
    docs = yaml.safe_load((ROOT / ".github" / "workflows" / "publish-docs.yml").read_text())["jobs"]["build"]["steps"]
    [docs_check] = [s for s in docs if s.get("id") == "ref"]
    assert release["id"] == "release"
    assert release["shell"] == "bash"
    assert release["env"] == {**docs_check["env"], "LC_ALL": "C"}
    assert 'if ! release_commit "$TAG"; then' in release["run"]
    assert 'if ! release_commit "$TAG"; then' in docs_check["run"]
    assert step("Restore the release tag")["run"] == docs_restore_tag()["run"]
    assert step("Restore the release tag")["env"] == {"TAG": "${{ inputs.tag }}", "SHA": "${{ steps.release.outputs.sha }}"}
    assert step("Check the built versions")["env"] == {"VERSION": "${{ steps.release.outputs.version }}"}


def test_checks_from_another_commit_are_not_run(tmp_path):
    result = run_release(tmp_path, "0.2.72", checks_sha="d" * 40)
    assert result.returncode == 1
    assert "not the workflow commit 'dddd" in result.stdout
    assert result.output == ""


def run_release(tmp_path: Path, tag: str, **kwargs):
    return run_check_ref(tmp_path, "refs/heads/main", {tag.replace("/", "%2F"): {"tag_name": tag, "draft": False}}, tag=tag, script=step("Release commit")["run"], **kwargs)


@pytest.mark.parametrize(("tag", "version"), [("0.2.72", "0.2.72"), ("v1.2.3", "1.2.3"), ("inspect-flow-v0.17.0", "0.17.0")])
def test_a_release_tag_gives_its_commit_and_version(tmp_path, tag, version):
    result = run_release(tmp_path, tag)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.output == f"sha<<EOF\n{TAG_SHA}\nEOF\nversion<<EOF\n{version}\nEOF\n"


def test_a_release_newer_than_the_run_on_its_branch_is_built(tmp_path):
    result = run_release(tmp_path, "0.2.72", compare="behind", branches={"main": HEAD_SHA}, head_compare="ahead")
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.output.startswith(f"sha<<EOF\n{TAG_SHA}\nEOF\n")


@pytest.mark.parametrize(
    "kwargs",
    [{"commits": {"0.2.72": "d" * 40}}, {"compare": "diverged", "branches": {"main": HEAD_SHA}, "head_compare": "diverged"}],
    ids=["moved tag", "off the branch"],
)
def test_a_release_the_check_refuses_is_not_built(tmp_path, kwargs):
    result = run_release(tmp_path, "0.2.72", **kwargs)
    assert result.returncode == 1
    assert "Refusing to build the tag input." in result.stdout
    assert result.output == ""


@pytest.mark.parametrize("tag", ["0.2.8rc1", "0.2.8.dev1", "v1.2", "main", "1.2.3/x", "1.2.3\n"])
def test_a_tag_that_is_not_a_plain_release_tag_is_refused_unprinted(tmp_path, tag):
    result = run_release(tmp_path, tag)
    assert result.returncode == 1
    assert result.stdout == "::error::the tag input must be a plain release tag such as v1.2.3\n"
    assert result.output == ""


def dist_files(
    tmp_path: Path,
    wheel: str = "pkg-1.2.3",
    sdist: str = "pkg-1.2.3",
    wheel_meta: str = "1.2.3",
    sdist_meta: str = "1.2.3",
    wheel_metadata: tuple[str, ...] = ("pkg-x.dist-info/METADATA",),
    sdist_metadata: tuple[str, ...] = ("PKG-INFO",),
) -> Path:
    """A dist/ with a wheel `<wheel>-py3-none-any.whl` and an sdist `<sdist>.tar.gz`.

    The wheel holds a metadata file at each of `wheel_metadata`, and the sdist one at `<sdist>/<path>` for each of
    `sdist_metadata`. Each has Version `wheel_meta` or `sdist_meta`; a value with a line break gives several headers.
    """
    dist = tmp_path / "dist"
    dist.mkdir()
    if wheel:
        with zipfile.ZipFile(dist / f"{wheel}-py3-none-any.whl", "w") as z:
            z.writestr("pkg/__init__.py", "")
            for member in wheel_metadata:
                z.writestr(member, f"Metadata-Version: 2.4\nName: pkg\nVersion: {wheel_meta}\n\nlong description\nVersion: 9.9.9\n")
    if sdist:
        with tarfile.open(dist / f"{sdist}.tar.gz", "w:gz") as t:
            members = [(f"{sdist}/{path}", f"Metadata-Version: 2.4\nName: pkg\nVersion: {sdist_meta}\n") for path in sdist_metadata]
            for name, text in (*members, (f"{sdist}/src/pkg.egg-info/PKG-INFO", "Version: 9.9.9\n")):
                data = text.encode()
                info = tarfile.TarInfo(name)
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
    return dist


def check_versions(tmp_path: Path, version: str = "1.2.3") -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-e", "-c", step("Check the built versions")["run"]], cwd=tmp_path, env={"PATH": os.environ["PATH"], "VERSION": version}, text=True, capture_output=True, check=False)


def test_a_build_of_the_tags_version_passes(tmp_path):
    dist_files(tmp_path)
    result = check_versions(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Built pkg-1.2.3-py3-none-any.whl and pkg-1.2.3.tar.gz, version 1.2.3" in result.stdout


@pytest.mark.parametrize(
    ("files", "version", "error"),
    [
        # hatch-vcs with no tag on the commit, or another tag on it.
        ({"wheel": "pkg-0.2.9.dev1+gabc", "sdist": "pkg-0.2.9.dev1+gabc", "wheel_meta": "0.2.9.dev1+gabc", "sdist_meta": "0.2.9.dev1+gabc"}, "0.2.8", "the wheel's metadata has '0.2.9.dev1+gabc'"),
        ({"wheel": "pkg-0.2.8rc1", "sdist": "pkg-0.2.8rc1", "wheel_meta": "0.2.8rc1", "sdist_meta": "0.2.8rc1"}, "0.2.8", "the sdist's file name has '0.2.8rc1'"),
        ({"wheel_meta": "1.2.4"}, "1.2.3", "the wheel's metadata has '1.2.4'"),
        ({"sdist_meta": "1.2.4"}, "1.2.3", "the sdist's metadata has '1.2.4'"),
        ({"wheel": "pkg-1.2.4"}, "1.2.3", "the wheel's file name has '1.2.4'"),
        ({"sdist": "pkg-1.2.4"}, "1.2.3", "the sdist's file name has '1.2.4'"),
        ({"sdist": ""}, "1.2.3", "dist/ must hold one wheel and one sdist, and holds 1 files: 1 wheels, 0 sdists"),
        ({"wheel": ""}, "1.2.3", "dist/ must hold one wheel and one sdist, and holds 1 files: 0 wheels, 1 sdists"),
    ],
    ids=["dev", "rc", "wheel metadata", "sdist metadata", "wheel name", "sdist name", "no sdist", "no wheel"],
)
def test_a_build_of_another_version_is_refused(tmp_path, files, version, error):
    dist_files(tmp_path, **files)
    result = check_versions(tmp_path, version)
    assert result.returncode == 1
    assert error in result.stdout
    assert "the build is not of version" in result.stdout or "dist/ must hold" in result.stdout


@pytest.mark.parametrize(
    ("extra", "error"),
    [
        ("pkg-1.2.3-py3-none-manylinux_2_17_x86_64.whl", "holds 3 files: 2 wheels, 1 sdists"),
        ("pkg-1.2.3.zip", "holds 3 files: 1 wheels, 1 sdists"),
    ],
)
def test_a_dist_with_another_file_is_refused(tmp_path, extra, error):
    (dist_files(tmp_path) / extra).write_bytes(b"")
    result = check_versions(tmp_path)
    assert result.returncode == 1
    assert f"dist/ must hold one wheel and one sdist, and {error}" in result.stdout


@pytest.mark.parametrize(
    ("files", "error"),
    [
        ({"wheel_metadata": ()}, "the wheel must hold one metadata file, and holds 0"),
        ({"wheel_metadata": ("pkg-x.dist-info/METADATA", "pkg-y.dist-info/METADATA")}, "the wheel must hold one metadata file, and holds 2"),
        ({"sdist_metadata": ()}, "the sdist must hold one metadata file, and holds 0"),
        ({"sdist_metadata": ("PKG-INFO", "PKG-INFO")}, "the sdist must hold one metadata file, and holds 2"),
        ({"wheel_meta": "1.2.3\nVersion: 1.2.4"}, "the wheel's metadata must have one Version header, and has 2"),
        ({"sdist_meta": "1.2.3\nVersion: 1.2.4"}, "the sdist's metadata must have one Version header, and has 2"),
    ],
    ids=["no wheel metadata", "two wheel metadata", "no sdist metadata", "two sdist metadata", "two wheel versions", "two sdist versions"],
)
def test_metadata_that_does_not_name_one_version_is_refused(tmp_path, files, error):
    # The first metadata file and the first Version header are the tag's, so
    # only the count refuses these.
    dist_files(tmp_path, **files)
    result = check_versions(tmp_path)
    assert result.returncode == 1
    assert error in result.stdout


def test_every_action_is_pinned_by_commit():
    for s in build()["steps"]:
        uses = s.get("uses")
        if uses:
            ref = uses.split("@", 1)[1]
            assert len(ref) == 40 and all(c in "0123456789abcdef" for c in ref), uses


# --- The caller template in the header ----------------------------------------------


def caller_template() -> dict:
    header = WORKFLOW.read_text().split("# Caller:\n", 1)[1].split("\n\n", 1)[0]
    body = "\n".join(line.removeprefix("#").removeprefix("  ") for line in header.splitlines())
    return yaml.safe_load(body)


def test_the_caller_template_publishes_only_the_artifact_this_run_built():
    jobs = caller_template()["jobs"]
    # The tag too: without it the build is of the run's commit, unchecked.
    created = "${{ needs.release-please.outputs.release_created && needs.release-please.outputs.tag_name != '' }}"
    assert jobs["build"]["permissions"] == {"contents": "read"}
    assert jobs["build"]["uses"].startswith("meridianlabs-ai/actions/.github/workflows/build-python-dist.yml@")
    assert (jobs["build"]["needs"], jobs["build"]["if"]) == ("release-please", created)
    assert jobs["build"]["with"]["tag"] == "${{ needs.release-please.outputs.tag_name }}"
    publish = jobs["publish"]
    assert (publish["needs"], publish["if"]) == (["release-please", "build"], created)
    assert publish["permissions"] == {"id-token": "write"}
    assert publish["environment"]["name"] == "pypi"
    assert [s["uses"].split("@")[0] for s in publish["steps"]] == ["actions/download-artifact", "pypa/gh-action-pypi-publish"]
    assert publish["steps"][0]["with"] == {"artifact-ids": "${{ needs.build.outputs.artifact-id }}", "path": "dist/"}
    assert all("run" not in s for s in publish["steps"])


def test_the_tests_workflow_runs_on_changes_to_this_workflow():
    # pull_request has no paths filter (test_repository.py), so only push lists it.
    on = yaml.safe_load(TESTS_WORKFLOW.read_text())["on"]
    assert ".github/workflows/build-python-dist.yml" in on["push"]["paths"]
