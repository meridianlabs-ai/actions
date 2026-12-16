"""Tests for the setup-uv and install-python-dependencies composite actions.

The actions take their inputs through env:, never as ${{ }} inside run:, and
build uv commands as bash arrays with no eval. These tests run check_inputs.py
and install.sh off a runner: check_inputs.py under python3 with the inputs as
env vars, and install.sh under bash with a stand-in uv on PATH that records its
argument vector. They also check the static rules the workflows must keep: every
job with an unlocked step, or with a run: step that calls an installer such as
npm (unless an allowlist entry gives the reason), sets a safe cache-mode, and
setup-uv pins uv 0.13.5 or later. The self-test workflow (self-test-python-actions.yml) proves
the Actions cache and Action save behavior and the remote $/ call on a real
runner.

Run with `python3 -m pytest` from the repo root (needs pytest and PyYAML;
.github/workflows/tests.yml does the same in CI).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SETUP_UV = ROOT / "setup-uv"
INSTALL = ROOT / "install-python-dependencies"
FIXTURES = ROOT / "tests" / "fixtures" / "python-actions"
SELF_TEST = ROOT / ".github" / "workflows" / "self-test-python-actions.yml"
REPO = "meridianlabs-ai/actions"

# Defaults from install-python-dependencies/action.yml, keyed by the env var the
# Check inputs step sets. versions and python-version have no default (required).
# PROJECT_DIR is a project with a pyproject.toml (the action default is ".").
INSTALL_ENV_DEFAULTS = {
    "PROJECT_DIR": str(FIXTURES / "locked-project"),
    "ENVIRONMENT_DIR": "",
    "PROJECT_INSTALL": "editable",
    "EXTRAS": "",
    "DEFAULT_GROUPS": "include",
    "REQUIREMENTS_FILE": "",
    "SCRIPT": "",
    "UNLOCKED_EXTRA": "",
    "WITHOUT_DEPS": "",
    "PROJECT_UV_SETTINGS": "apply",
    "PACKAGE_FORMAT": "any",
    "ACTIONS_CACHE": "read-write",
    "RECORDED_SETUP": "",
}


def run_check(script: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["python3", str(script / "check_inputs.py")],
        env={**os.environ, **env},
        text=True,
        capture_output=True,
        check=False,
    )


def check_install(**inputs: str) -> subprocess.CompletedProcess:
    """Run install-python-dependencies/check_inputs.py with the given env vars
    over the action's defaults."""
    return run_check(INSTALL, {**INSTALL_ENV_DEFAULTS, **inputs})


def check_setup(**inputs: str) -> subprocess.CompletedProcess:
    base = {"PYTHON_VERSION": "", "ACTIONS_CACHE": "read-write", "RECORDED_SETUP": ""}
    return run_check(SETUP_UV, {**base, **inputs})


FAKE_UV = """#!/usr/bin/env bash
# Record the argument vector uv would have received, one call per line.
printf '%s\\n' "$*" >> "$FAKE_UV_CALLS"
# And the UV_PROJECT_ENVIRONMENT it would have seen, one call per line.
printf '%s\\n' "${UV_PROJECT_ENVIRONMENT:-}" >> "$FAKE_UV_CALLS.env"
# A test can make uv fail: print FAKE_UV_FAIL_OUTPUT and exit FAKE_UV_FAIL_STATUS.
if [ -n "${FAKE_UV_FAIL_STATUS:-}" ]; then
  printf '%s\\n' "$FAKE_UV_FAIL_OUTPUT" >&2
  exit "$FAKE_UV_FAIL_STATUS"
fi
"""


def run_install(tmp_path: Path, **inputs: str) -> list[str]:
    """Run install.sh with a stand-in uv on PATH; return the recorded uv calls."""
    r = run_install_process(tmp_path, **inputs)
    assert r.returncode == 0, r.stdout + r.stderr
    calls = tmp_path / "uv_calls"
    return calls.read_text().splitlines() if calls.exists() else []


def run_install_process(tmp_path: Path, **inputs: str) -> subprocess.CompletedProcess:
    """Run install.sh with a stand-in uv on PATH; return the finished process."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "uv").write_text(FAKE_UV)
    (bin_dir / "uv").chmod(0o755)
    calls = tmp_path / "uv_calls"
    base = {
        "VERSIONS": "",
        "ENVIRONMENT_DIR": "",
        "PROJECT_INSTALL": "editable",
        "EXTRAS": "",
        "DEFAULT_GROUPS": "include",
        "REQUIREMENTS_FILE": "",
        "SCRIPT": "",
        "UNLOCKED_EXTRA": "",
        "WITHOUT_DEPS": "",
        "PROJECT_UV_SETTINGS": "apply",
        "PACKAGE_FORMAT": "any",
    }
    env = {
        **os.environ,
        **base,
        **inputs,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_UV_CALLS": str(calls),
    }
    return subprocess.run(
        ["bash", str(INSTALL / "install.sh")],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


# --- setup-uv check_inputs ----------------------------------------------------


def test_setup_uv_accepts_each_cache_value():
    for cache in ("read-write", "restore-only", "none"):
        r = check_setup(PYTHON_VERSION="3.11", ACTIONS_CACHE=cache)
        assert r.returncode == 0, r.stdout


def test_setup_uv_rejects_an_unknown_cache_value():
    r = check_setup(PYTHON_VERSION="3.11", ACTIONS_CACHE="read")
    assert r.returncode == 1
    assert "::error::actions-cache: unknown value" in r.stdout


def test_setup_uv_rejects_a_newline_in_an_input():
    r = check_setup(PYTHON_VERSION="3.11\nx", ACTIONS_CACHE="none")
    assert r.returncode == 1
    assert "::error::python-version: must be one line." in r.stdout


@pytest.mark.parametrize(
    "name, env",
    [
        ("python-version", {"PYTHON_VERSION": "3.11\r::warning::forged"}),
        ("actions-cache", {"PYTHON_VERSION": "3.11", "ACTIONS_CACHE": "bogus\r::warning::forged"}),
    ],
)
def test_setup_uv_rejects_a_carriage_return_in_an_input(name, env):
    # The runner also starts a line at a carriage return.
    r = check_setup(**env)
    assert r.returncode == 1
    assert r.stdout.splitlines() == [f"::error::{name}: must be one line."]
    assert "\r" not in r.stdout


def test_setup_uv_rejects_a_second_call_in_a_job():
    r = check_setup(PYTHON_VERSION="3.11", ACTIONS_CACHE="none", RECORDED_SETUP="3.11/none")
    assert r.returncode == 1
    assert "::error::setup-uv: already ran" in r.stdout


# --- install check_inputs: required, unknown, newline, list items -------------


def test_install_accepts_a_minimal_locked_call():
    assert check_install(VERSIONS="locked", PYTHON_VERSION="3.11").returncode == 0


def test_install_requires_versions():
    r = check_install(VERSIONS="", PYTHON_VERSION="3.11")
    assert r.returncode == 1 and "::error::versions: is required." in r.stdout


def test_install_requires_python_version():
    r = check_install(VERSIONS="locked", PYTHON_VERSION="")
    assert r.returncode == 1 and "::error::python-version: is required." in r.stdout


def test_install_rejects_an_unknown_versions_value():
    r = check_install(VERSIONS="newest", PYTHON_VERSION="3.11")
    assert r.returncode == 1 and "::error::versions: unknown value" in r.stdout


@pytest.mark.parametrize(
    "name, env",
    [
        ("project-install", {"PROJECT_INSTALL": "non-editable"}),
        ("default-dependency-groups", {"DEFAULT_GROUPS": "all"}),
        ("project-uv-settings", {"PROJECT_UV_SETTINGS": "use"}),
        ("package-format", {"PACKAGE_FORMAT": "sdist"}),
        ("actions-cache", {"ACTIONS_CACHE": "read"}),
    ],
)
def test_install_rejects_an_unknown_enum_value(name, env):
    r = check_install(VERSIONS="locked", PYTHON_VERSION="3.11", **env)
    assert r.returncode == 1 and f"::error::{name}: unknown value" in r.stdout


def test_install_accepts_each_enum_value():
    assert check_install(VERSIONS="locked", PYTHON_VERSION="3.11", PROJECT_INSTALL="skip").returncode == 0
    assert check_install(VERSIONS="locked", PYTHON_VERSION="3.11", DEFAULT_GROUPS="exclude").returncode == 0
    assert check_install(VERSIONS="locked", PYTHON_VERSION="3.11", ACTIONS_CACHE="restore-only").returncode == 0


def test_a_newline_in_an_unknown_versions_value_adds_no_line():
    # GitHub reads each stdout line as a possible workflow command.
    r = check_install(VERSIONS="bogus\n::add-mask::x\n::warning::forged", PYTHON_VERSION="3.11")
    assert r.returncode == 1
    assert r.stdout.splitlines() == ["::error::versions: must be one line."]


def test_a_carriage_return_in_an_unknown_versions_value_adds_no_line():
    # The runner also starts a line at a carriage return.
    r = check_install(VERSIONS="bogus\r::warning::forged", PYTHON_VERSION="3.11")
    assert r.returncode == 1
    assert r.stdout.splitlines() == ["::error::versions: must be one line."]
    assert "\r" not in r.stdout


def test_a_carriage_return_in_a_list_item_adds_no_line():
    r = check_install(VERSIONS="locked", PYTHON_VERSION="3.11", EXTRAS="-x\r::warning::forged")
    assert r.returncode == 1
    assert r.stdout.splitlines() == ["::error::extras: must hold no carriage return."]
    assert "\r" not in r.stdout


def test_install_rejects_a_newline_in_a_one_line_input():
    r = check_install(VERSIONS="locked", PYTHON_VERSION="3.11\nsha=forged")
    assert r.returncode == 1 and "::error::python-version: must be one line." in r.stdout


@pytest.mark.parametrize(
    "env_var, value, error",
    [
        ("EXTRAS", "-x", "::error::extras:"),
        ("WITHOUT_DEPS", "--no-index", "::error::also-install-without-deps:"),
    ],
)
def test_install_rejects_a_list_item_that_starts_with_dash(env_var, value, error):
    # extras (locked) and also-install-without-deps (locked) both reject an option-like item.
    r = check_install(VERSIONS="locked", PYTHON_VERSION="3.11", **{env_var: value})
    assert r.returncode == 1
    assert error in r.stdout
    assert "starts with '-'" in r.stdout



@pytest.mark.parametrize(
    "env_var, name, extra",
    [
        ("UNLOCKED_EXTRA", "also-install-unlocked", {}),
        ("WITHOUT_DEPS", "also-install-without-deps", {}),
        ("WITHOUT_DEPS", "also-install-without-deps", {"VERSIONS": "locked", "PROJECT_UV_SETTINGS": "apply", "ACTIONS_CACHE": "read-write"}),
        ("EXTRAS", "extras", {}),
    ],
)
def test_install_rejects_a_list_item_that_holds_a_workflow_command(env_var, name, extra):
    # uv can show an item on its own indented line; the runner trims the spaces
    # and reads '::' as a workflow command. The error does not show the item.
    env = {"VERSIONS": "unlocked", "PROJECT_UV_SETTINGS": "ignore", "ACTIONS_CACHE": "none", **extra}
    r = check_install(PYTHON_VERSION="3.11", **env, **{env_var: "six\n::warning title=forged::pwned"})
    assert r.returncode == 1
    assert r.stdout.splitlines() == [f"::error::{name}: an item holds '::'. List items are packages or paths."]


@pytest.mark.parametrize(
    "env_var, name", [("UNLOCKED_EXTRA", "also-install-unlocked"), ("WITHOUT_DEPS", "also-install-without-deps")]
)
@pytest.mark.parametrize("code", ["%0A", "%0a", "%0D", "%0d"])
def test_install_rejects_a_list_item_that_holds_an_encoded_line_break(env_var, name, code):
    # uv decodes a URL item and can show '%0A::warning::' as a line that
    # starts with '::'. The error does not show the item.
    item = f"file:///tmp/x/{code}%3A%3Awarning%3A%3Aforged.whl"
    r = check_install(
        VERSIONS="unlocked", PYTHON_VERSION="3.11", PROJECT_UV_SETTINGS="ignore", ACTIONS_CACHE="none", **{env_var: item}
    )
    assert r.returncode == 1
    assert r.stdout.splitlines() == [f"::error::{name}: an item holds '%0a' or '%0d'. List items are packages or paths."]


def test_install_rejects_requirements_file_dash():
    r = check_install(VERSIONS="hashed-requirements", PYTHON_VERSION="3.11", REQUIREMENTS_FILE="-")
    assert r.returncode == 1 and "::error::requirements-file:" in r.stdout


def test_unlocked_skip_with_extras_is_rejected():
    r = check_install(
        VERSIONS="unlocked", PYTHON_VERSION="3.11", PROJECT_INSTALL="skip", UNLOCKED_EXTRA="six",
        EXTRAS="doc", ACTIONS_CACHE="none", PROJECT_UV_SETTINGS="ignore",
    )
    assert r.returncode == 1 and "::error::extras:" in r.stdout


UNLOCKED = {"VERSIONS": "unlocked", "PROJECT_UV_SETTINGS": "ignore", "ACTIONS_CACHE": "none"}


@pytest.mark.parametrize("env", [{"VERSIONS": "locked"}, {"VERSIONS": "locked", "PROJECT_INSTALL": "skip"}, UNLOCKED])
def test_a_project_call_needs_pyproject_toml_in_project_dir(tmp_path, env):
    r = check_install(PYTHON_VERSION="3.11", PROJECT_DIR=str(tmp_path), **env)
    assert r.returncode == 1 and "::error::project-dir:" in r.stdout and "pyproject.toml" in r.stdout
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    assert check_install(PYTHON_VERSION="3.11", PROJECT_DIR=str(tmp_path), **env).returncode == 0


@pytest.mark.parametrize(
    "env",
    [
        {"VERSIONS": "locked", "SCRIPT": "s.py"},
        {"VERSIONS": "hashed-requirements", "REQUIREMENTS_FILE": "r.txt"},
        {**UNLOCKED, "PROJECT_INSTALL": "skip", "UNLOCKED_EXTRA": "six"},
    ],
)
def test_a_call_without_the_project_needs_no_pyproject_toml(tmp_path, env):
    assert check_install(PYTHON_VERSION="3.11", PROJECT_DIR=str(tmp_path), **env).returncode == 0


# --- install check_inputs: inputs that apply to one versions value only --------


def test_requirements_file_is_required_with_hashed_requirements():
    r = check_install(VERSIONS="hashed-requirements", PYTHON_VERSION="3.11")
    assert r.returncode == 1 and "::error::requirements-file: is required" in r.stdout


def test_requirements_file_accepted_with_hashed_requirements():
    r = check_install(VERSIONS="hashed-requirements", PYTHON_VERSION="3.11", REQUIREMENTS_FILE="r.txt")
    assert r.returncode == 0, r.stdout


@pytest.mark.parametrize("versions", ["locked", "unlocked"])
def test_requirements_file_only_applies_to_hashed_requirements(versions):
    extra = {"PROJECT_UV_SETTINGS": "ignore", "ACTIONS_CACHE": "none"} if versions == "unlocked" else {}
    r = check_install(VERSIONS=versions, PYTHON_VERSION="3.11", REQUIREMENTS_FILE="r.txt", **extra)
    assert r.returncode == 1 and "::error::requirements-file: applies only to versions: hashed-requirements." in r.stdout


@pytest.mark.parametrize("versions", ["hashed-requirements", "unlocked"])
def test_script_only_applies_to_locked(versions):
    extra = {"REQUIREMENTS_FILE": "r.txt"} if versions == "hashed-requirements" else {"ACTIONS_CACHE": "none", "PROJECT_UV_SETTINGS": "ignore"}
    r = check_install(VERSIONS=versions, PYTHON_VERSION="3.11", SCRIPT="s.py", **extra)
    assert r.returncode == 1 and "::error::script: applies only to versions: locked." in r.stdout


def test_script_accepted_with_locked():
    assert check_install(VERSIONS="locked", PYTHON_VERSION="3.11", SCRIPT="s.py").returncode == 0


@pytest.mark.parametrize("versions", ["hashed-requirements", "unlocked"])
def test_default_dependency_groups_only_applies_to_locked(versions):
    extra = {"REQUIREMENTS_FILE": "r.txt"} if versions == "hashed-requirements" else {"ACTIONS_CACHE": "none", "PROJECT_UV_SETTINGS": "ignore"}
    r = check_install(VERSIONS=versions, PYTHON_VERSION="3.11", DEFAULT_GROUPS="exclude", **extra)
    assert r.returncode == 1 and "::error::default-dependency-groups: applies only to versions: locked." in r.stdout


@pytest.mark.parametrize("versions", ["locked", "hashed-requirements"])
def test_also_install_unlocked_only_applies_to_unlocked(versions):
    extra = {"REQUIREMENTS_FILE": "r.txt"} if versions == "hashed-requirements" else {}
    r = check_install(VERSIONS=versions, PYTHON_VERSION="3.11", UNLOCKED_EXTRA="pytest-timeout", **extra)
    assert r.returncode == 1 and "::error::also-install-unlocked: applies only to versions: unlocked." in r.stdout


def test_also_install_unlocked_accepted_with_unlocked():
    r = check_install(VERSIONS="unlocked", PYTHON_VERSION="3.11", UNLOCKED_EXTRA="pytest-timeout", PROJECT_UV_SETTINGS="ignore", ACTIONS_CACHE="none")
    assert r.returncode == 0, r.stdout


def test_extras_do_not_apply_to_hashed_requirements():
    r = check_install(VERSIONS="hashed-requirements", PYTHON_VERSION="3.11", REQUIREMENTS_FILE="r.txt", EXTRAS="doc")
    assert r.returncode == 1 and "::error::extras: does not apply to versions: hashed-requirements." in r.stdout


def test_project_install_does_not_apply_to_hashed_requirements():
    r = check_install(VERSIONS="hashed-requirements", PYTHON_VERSION="3.11", REQUIREMENTS_FILE="r.txt", PROJECT_INSTALL="skip")
    assert r.returncode == 1 and "::error::project-install: does not apply to versions: hashed-requirements." in r.stdout


# --- install check_inputs: also-install-without-deps, wheels-only, unlocked ----


def test_also_install_without_deps_not_with_hashed_requirements():
    r = check_install(VERSIONS="hashed-requirements", PYTHON_VERSION="3.11", REQUIREMENTS_FILE="r.txt", WITHOUT_DEPS="./pkg")
    assert r.returncode == 1 and "::error::also-install-without-deps: does not apply to versions: hashed-requirements." in r.stdout


def test_locked_also_install_without_deps_must_be_a_local_path():
    r = check_install(VERSIONS="locked", PYTHON_VERSION="3.11", WITHOUT_DEPS="pytest-timeout")
    assert r.returncode == 1 and "must be a local path with versions: locked." in r.stdout


def test_locked_also_install_without_deps_accepts_a_local_path():
    assert check_install(VERSIONS="locked", PYTHON_VERSION="3.11", WITHOUT_DEPS="./tests/test_package").returncode == 0


def test_unlocked_also_install_without_deps_accepts_a_requirement():
    r = check_install(VERSIONS="unlocked", PYTHON_VERSION="3.11", WITHOUT_DEPS="some-wheel", PROJECT_UV_SETTINGS="ignore", ACTIONS_CACHE="none")
    assert r.returncode == 0, r.stdout


def test_wheels_only_does_not_apply_to_locked():
    r = check_install(VERSIONS="locked", PYTHON_VERSION="3.11", PACKAGE_FORMAT="wheels-only")
    assert r.returncode == 1 and "::error::package-format: wheels-only does not apply to versions: locked." in r.stdout


def test_wheels_only_accepted_with_hashed_requirements():
    r = check_install(VERSIONS="hashed-requirements", PYTHON_VERSION="3.11", REQUIREMENTS_FILE="r.txt", PACKAGE_FORMAT="wheels-only")
    assert r.returncode == 0, r.stdout


def test_unlocked_needs_actions_cache_none():
    r = check_install(VERSIONS="unlocked", PYTHON_VERSION="3.11", ACTIONS_CACHE="read-write", PROJECT_UV_SETTINGS="ignore")
    assert r.returncode == 1 and "::error::actions-cache: must be none with versions: unlocked." in r.stdout


def test_unlocked_needs_project_uv_settings_ignore():
    r = check_install(VERSIONS="unlocked", PYTHON_VERSION="3.11", ACTIONS_CACHE="none", PROJECT_UV_SETTINGS="apply")
    assert r.returncode == 1 and "::error::project-uv-settings: must be ignore with versions: unlocked." in r.stdout


def test_unlocked_minimal_call_is_accepted():
    r = check_install(VERSIONS="unlocked", PYTHON_VERSION="3.11", ACTIONS_CACHE="none", PROJECT_UV_SETTINGS="ignore")
    assert r.returncode == 0, r.stdout


LOCKED_OR_HASHED = [
    ("locked", {}),
    ("locked", {"SCRIPT": "s.py"}),
    ("hashed-requirements", {"REQUIREMENTS_FILE": "r.txt"}),
]


@pytest.mark.parametrize("versions, extra", LOCKED_OR_HASHED)
def test_project_uv_settings_ignore_is_refused_where_uv_may_build(versions, extra):
    # locked, and hashed-requirements without wheels-only, still resolve build
    # requirements at install time; the project uv settings (the cooldown) must
    # hold those back.
    r = check_install(VERSIONS=versions, PYTHON_VERSION="3.11", PROJECT_UV_SETTINGS="ignore", **extra)
    assert r.returncode == 1
    assert r.stdout.splitlines() == [
        "::error::project-uv-settings: ignore applies only to versions: unlocked, "
        "and to versions: hashed-requirements with package-format: wheels-only."
    ]


def check_hashed_wheels_ignore(project_dir: Path, requirements_file: str, **inputs: str) -> subprocess.CompletedProcess:
    # Clear the uv settings check_inputs refuses, so the runner's own env cannot set them.
    cleared = {name: "" for name in ("UV_CONFIG_FILE", "UV_CONSTRAINT", "UV_OVERRIDE", "UV_NO_BINARY", "UV_NO_BINARY_PACKAGE", "UV_WORKING_DIR")}
    return check_install(
        **{
            **cleared,
            "VERSIONS": "hashed-requirements",
            "PYTHON_VERSION": "3.11",
            "PROJECT_DIR": str(project_dir),
            "REQUIREMENTS_FILE": requirements_file,
            "PACKAGE_FORMAT": "wheels-only",
            "PROJECT_UV_SETTINGS": "ignore",
            **inputs,
        }
    )


def test_project_uv_settings_ignore_is_accepted_with_hashed_wheels_only():
    # --no-deps and --only-binary :all: resolve and build nothing, and the hashes
    # pin every file. inspect_ai's build.yml installs its build toolchain so.
    # The fixture is uv pip compile output, with '# via -r' comments; the path is
    # relative to project-dir.
    r = check_hashed_wheels_ignore(FIXTURES / "hashed", "requirements.txt")
    assert r.returncode == 0, r.stdout


PIN = "six==1.17.0 \\\n    --hash=sha256:" + "0" * 64 + "\n"


@pytest.mark.parametrize(
    "text, line",
    [
        # uv builds a package named in --no-binary, despite --only-binary :all:.
        (f"--no-binary six\n{PIN}", 1),
        # An include brings in lines this check does not read.
        (f"{PIN}-r other.txt\n", 3),
        # An option on a continuation line counts the same.
        ("six==1.17.0 \\\n    --no-binary six\n", 2),
        # A comment is skipped; the first real option is the line reported.
        (f"{PIN}# use --no-binary six here\n-c c.txt\n--index-url https://example.invalid\n", 4),
        # uv drops a UTF-8 byte-order mark and reads the option after it.
        (f"﻿--no-binary six\n{PIN}", 1),
        # The check does not parse markers: any word that starts with '-' stops it.
        ('six==1.17.0 ; platform_version != "x - y" \\\n    --hash=sha256:' + "0" * 64 + "\n", 1),
    ],
)
def test_project_uv_settings_ignore_refuses_an_option_in_the_requirements_file(tmp_path, text, line):
    (tmp_path / "r.txt").write_text(text, encoding="utf-8")
    r = check_hashed_wheels_ignore(tmp_path, "r.txt")
    assert r.returncode == 1
    assert r.stdout.splitlines() == [
        f"::error::requirements-file: line {line} holds text that starts with '-'. With "
        "project-uv-settings: ignore, use only pins and --hash=VALUE."
    ]


def test_project_uv_settings_ignore_refuses_a_missing_requirements_file(tmp_path):
    r = check_hashed_wheels_ignore(tmp_path, "r.txt")
    assert r.returncode == 1
    assert r.stdout.splitlines() == [f"::error::requirements-file: '{tmp_path / 'r.txt'}' is not a readable file."]


def test_project_uv_settings_ignore_refuses_a_requirements_file_that_is_not_utf_8(tmp_path):
    # uv reads a UTF-16 file by its byte-order mark; this check reads UTF-8 only.
    (tmp_path / "r.txt").write_text(f"--no-binary six\n{PIN}", encoding="utf-16")
    r = check_hashed_wheels_ignore(tmp_path, "r.txt")
    assert r.returncode == 1
    assert r.stdout.splitlines() == [f"::error::requirements-file: '{tmp_path / 'r.txt'}' is not UTF-8."]


def test_project_uv_settings_ignore_refuses_a_requirements_file_url(tmp_path):
    r = check_hashed_wheels_ignore(tmp_path, "https://example.invalid/r.txt")
    assert r.returncode == 1
    assert r.stdout.splitlines() == [
        "::error::requirements-file: must be a local file with project-uv-settings: ignore, not a URL."
    ]


@pytest.mark.parametrize("name", ["UV_CONSTRAINT", "UV_NO_BINARY_PACKAGE", "UV_WORKING_DIR"])
def test_project_uv_settings_ignore_refuses_uv_settings_from_the_job(name):
    # A constraints file can hold --no-binary; so can the others in the list.
    r = check_hashed_wheels_ignore(FIXTURES / "hashed", "requirements.txt", **{name: "x"})
    assert r.returncode == 1
    assert r.stdout.splitlines() == [f"::error::project-uv-settings: ignore does not apply when the job sets {name}."]


def test_project_uv_settings_ignore_keeps_also_install_without_deps_out():
    # An also-install-without-deps item installs without hashes or wheels-only.
    r = check_hashed_wheels_ignore(FIXTURES / "hashed", "requirements.txt", WITHOUT_DEPS="./pkg")
    assert r.returncode == 1
    assert r.stdout.splitlines() == ["::error::also-install-without-deps: does not apply to versions: hashed-requirements."]


@pytest.mark.parametrize("versions, extra", LOCKED_OR_HASHED)
def test_project_uv_settings_apply_is_accepted_with_locked_and_hashed(versions, extra):
    r = check_install(VERSIONS=versions, PYTHON_VERSION="3.11", PROJECT_UV_SETTINGS="apply", **extra)
    assert r.returncode == 0, r.stdout


def test_unlocked_skip_that_installs_nothing_is_rejected():
    r = check_install(VERSIONS="unlocked", PYTHON_VERSION="3.11", PROJECT_INSTALL="skip", ACTIONS_CACHE="none", PROJECT_UV_SETTINGS="ignore")
    assert r.returncode == 1
    assert "::error::project-install/also-install-unlocked/also-install-without-deps:" in r.stdout


def test_unlocked_skip_with_only_also_install_without_deps_is_accepted():
    r = check_install(VERSIONS="unlocked", PYTHON_VERSION="3.11", PROJECT_INSTALL="skip", WITHOUT_DEPS="./pkg", ACTIONS_CACHE="none", PROJECT_UV_SETTINGS="ignore")
    assert r.returncode == 0, r.stdout


def test_script_not_with_environment_dir():
    r = check_install(VERSIONS="locked", PYTHON_VERSION="3.11", SCRIPT="s.py", ENVIRONMENT_DIR="/tmp/env")
    assert r.returncode == 1 and "::error::environment-dir: does not apply with script." in r.stdout


def test_script_not_with_also_install_without_deps():
    r = check_install(VERSIONS="locked", PYTHON_VERSION="3.11", SCRIPT="s.py", WITHOUT_DEPS="./pkg")
    assert r.returncode == 1 and "::error::also-install-without-deps: does not apply with script." in r.stdout


@pytest.mark.parametrize(
    "name, env",
    [
        ("extras", {"EXTRAS": "doc"}),
        ("default-dependency-groups", {"DEFAULT_GROUPS": "exclude"}),
        ("project-install", {"PROJECT_INSTALL": "skip"}),
    ],
)
def test_script_rejects_a_project_only_input(name, env):
    # uv sync --script takes no extras, groups or project; install.sh drops them.
    r = check_install(VERSIONS="locked", PYTHON_VERSION="3.11", SCRIPT="s.py", **env)
    assert r.returncode == 1 and f"::error::{name}: does not apply with script." in r.stdout


def test_a_second_call_must_match_the_recorded_setup():
    r = check_install(VERSIONS="locked", PYTHON_VERSION="3.12", ACTIONS_CACHE="read-write", RECORDED_SETUP="3.11/read-write")
    assert r.returncode == 1 and "::error::python-version/actions-cache:" in r.stdout


def test_a_second_call_that_matches_the_recorded_setup_is_accepted():
    r = check_install(VERSIONS="locked", PYTHON_VERSION="3.11", ACTIONS_CACHE="read-write", RECORDED_SETUP="3.11/read-write")
    assert r.returncode == 0, r.stdout


# --- install.sh builds the exact uv commands of today's call sites -------------


def test_locked_runs_uv_sync_locked(tmp_path):
    calls = run_install(tmp_path, VERSIONS="locked")
    assert calls == ["sync --locked"]


def test_locked_adds_extras_groups_and_project_flags(tmp_path):
    calls = run_install(tmp_path, VERSIONS="locked", EXTRAS="doc\ndist", DEFAULT_GROUPS="exclude", PROJECT_INSTALL="skip")
    assert calls == ["sync --locked --extra doc --extra dist --no-default-groups --no-install-project"]


def test_locked_script_runs_uv_sync_locked_script(tmp_path):
    calls = run_install(tmp_path, VERSIONS="locked", SCRIPT="s.py")
    assert calls == ["sync --locked --script s.py"]


def test_locked_also_install_without_deps_gets_no_deps(tmp_path):
    calls = run_install(tmp_path, VERSIONS="locked", WITHOUT_DEPS="./a\n./b")
    assert calls[0] == "sync --locked"
    assert calls[1].startswith("pip install --python ") and calls[1].endswith(" --no-deps ./a")
    assert calls[2].endswith(" --no-deps ./b")


def test_hashed_runs_venv_then_require_hashes_no_deps(tmp_path):
    calls = run_install(tmp_path, VERSIONS="hashed-requirements", ENVIRONMENT_DIR="/tmp/env", REQUIREMENTS_FILE="r.txt")
    assert calls[0] == "venv /tmp/env"
    assert calls[1] == "pip install --python /tmp/env --require-hashes --reinstall --no-deps -r r.txt"


def test_hashed_wheels_only_adds_only_binary(tmp_path):
    calls = run_install(tmp_path, VERSIONS="hashed-requirements", ENVIRONMENT_DIR="/tmp/env", REQUIREMENTS_FILE="r.txt", PACKAGE_FORMAT="wheels-only")
    assert calls[1] == "pip install --python /tmp/env --require-hashes --reinstall --only-binary :all: --no-deps -r r.txt"


def test_hashed_wheels_only_with_ignore_installs_only_hashed_wheels(tmp_path):
    # check_inputs allows ignore here because this call resolves and builds nothing.
    calls = run_install(
        tmp_path,
        VERSIONS="hashed-requirements",
        ENVIRONMENT_DIR="/tmp/env",
        REQUIREMENTS_FILE="r.txt",
        PACKAGE_FORMAT="wheels-only",
        PROJECT_UV_SETTINGS="ignore",
    )
    assert calls == [
        "venv --no-config /tmp/env",
        "pip install --no-config --python /tmp/env --require-hashes --reinstall --only-binary :all: --no-deps -r r.txt",
    ]


def test_unlocked_runs_venv_then_pip_install_with_exclude_newer_false(tmp_path):
    calls = run_install(tmp_path, VERSIONS="unlocked", ENVIRONMENT_DIR="/tmp/env", EXTRAS="dev", UNLOCKED_EXTRA="pytest-timeout", PROJECT_UV_SETTINGS="ignore")
    assert calls[0] == "venv --no-config /tmp/env"
    assert calls[1] == 'pip install --no-config --python /tmp/env --exclude-newer false --upgrade -e .[dev] pytest-timeout'


def test_unlocked_skip_project_install_drops_the_dash_e(tmp_path):
    calls = run_install(tmp_path, VERSIONS="unlocked", ENVIRONMENT_DIR="/tmp/env", PROJECT_INSTALL="skip", UNLOCKED_EXTRA=".[doc]", PROJECT_UV_SETTINGS="ignore")
    assert calls[1] == "pip install --no-config --python /tmp/env --exclude-newer false --upgrade .[doc]"


def test_unlocked_no_deps_items_use_exclude_newer_false_and_never_only_binary(tmp_path):
    calls = run_install(tmp_path, VERSIONS="unlocked", ENVIRONMENT_DIR="/tmp/env", WITHOUT_DEPS="./pkg", PACKAGE_FORMAT="wheels-only", PROJECT_UV_SETTINGS="ignore")
    # wheels-only reaches the main install, never the --no-deps item.
    assert calls[1] == "pip install --no-config --python /tmp/env --exclude-newer false --upgrade --only-binary :all: -e ."
    assert calls[2] == "pip install --no-config --python /tmp/env --exclude-newer false --upgrade --no-deps ./pkg"


def test_unlocked_skip_with_only_no_deps_items_skips_the_main_install(tmp_path):
    calls = run_install(tmp_path, VERSIONS="unlocked", ENVIRONMENT_DIR="/tmp/env", PROJECT_INSTALL="skip", WITHOUT_DEPS="./pkg", PROJECT_UV_SETTINGS="ignore")
    assert calls == [
        "venv --no-config /tmp/env",
        "pip install --no-config --python /tmp/env --exclude-newer false --upgrade --no-deps ./pkg",
    ]


@pytest.mark.parametrize("env_dir", ["--seed", "python3", "3.12"])
def test_a_relative_environment_dir_reaches_uv_as_an_absolute_path(tmp_path, env_dir):
    # uv reads a bare --seed as an option and a bare python3 or 3.12 as a Python
    # request. install.sh gives uv $PWD/<environment-dir> (this step runs in
    # <project-dir>, here tmp_path).
    path = f"{tmp_path}/{env_dir}"
    calls = run_install(tmp_path, VERSIONS="hashed-requirements", ENVIRONMENT_DIR=env_dir, REQUIREMENTS_FILE="r.txt")
    assert calls == [
        f"venv {path}",
        f"pip install --python {path} --require-hashes --reinstall --no-deps -r r.txt",
    ]
    (tmp_path / "uv_calls").unlink()
    calls = run_install(tmp_path, VERSIONS="unlocked", ENVIRONMENT_DIR=env_dir, PROJECT_UV_SETTINGS="ignore")
    assert calls == [
        f"venv --no-config {path}",
        f"pip install --no-config --python {path} --exclude-newer false --upgrade -e .",
    ]
    (tmp_path / "uv_calls").unlink()
    (tmp_path / "uv_calls.env").unlink()
    calls = run_install(tmp_path, VERSIONS="locked", ENVIRONMENT_DIR=env_dir, WITHOUT_DEPS="./pkg")
    assert calls == ["sync --locked", f"pip install --python {path} --no-deps ./pkg"]
    assert (tmp_path / "uv_calls.env").read_text().splitlines() == [path, path]


def test_an_absolute_environment_dir_is_kept(tmp_path):
    calls = run_install(tmp_path, VERSIONS="hashed-requirements", ENVIRONMENT_DIR="/tmp/env", REQUIREMENTS_FILE="r.txt")
    assert calls[0] == "venv /tmp/env"


@pytest.mark.parametrize("versions", ["hashed-requirements", "unlocked"])
def test_venv_reuses_only_an_existing_python_environment(tmp_path, versions):
    # Without --allow-existing, uv venv refuses a non-empty directory, so a
    # directory that is not a Python environment (here the project directory)
    # stays as it is.
    env_dir = tmp_path / "env"
    env_dir.mkdir()
    (env_dir / "keep.txt").write_text("x")
    inputs = {"VERSIONS": versions, "ENVIRONMENT_DIR": str(env_dir)}
    if versions == "hashed-requirements":
        inputs["REQUIREMENTS_FILE"] = "r.txt"
        venv = "venv"
    else:
        inputs["PROJECT_UV_SETTINGS"] = "ignore"
        venv = "venv --no-config"
    assert run_install(tmp_path, **inputs)[0] == f"{venv} {env_dir}"
    (tmp_path / "uv_calls").unlink()
    (env_dir / "pyvenv.cfg").write_text("home = /usr/bin\n")
    assert run_install(tmp_path, **inputs)[0] == f"{venv} --allow-existing {env_dir}"


def test_only_unlocked_installs_upgrade(tmp_path):
    # A reused Python environment must not keep an older version of an unlocked item.
    calls = run_install(tmp_path, VERSIONS="unlocked", ENVIRONMENT_DIR="/tmp/env", WITHOUT_DEPS="./pkg", PROJECT_UV_SETTINGS="ignore")
    assert [c for c in calls if "--upgrade" in c] == calls[1:3]
    (tmp_path / "uv_calls").unlink()
    calls = run_install(tmp_path, VERSIONS="locked", WITHOUT_DEPS="./pkg")
    assert not any("--upgrade" in c for c in calls)
    (tmp_path / "uv_calls").unlink()
    calls = run_install(tmp_path, VERSIONS="hashed-requirements", ENVIRONMENT_DIR="/tmp/env", REQUIREMENTS_FILE="r.txt")
    assert not any("--upgrade" in c for c in calls)


def test_only_the_hashed_install_reinstalls(tmp_path):
    # uv does not check the hash of a package that a reused Python environment
    # already has. --reinstall installs it again from a hash-checked file.
    for versions, extra in [
        ("locked", {"WITHOUT_DEPS": "./pkg"}),
        ("unlocked", {"ENVIRONMENT_DIR": "/tmp/e", "PROJECT_UV_SETTINGS": "ignore", "WITHOUT_DEPS": "./pkg"}),
    ]:
        calls = run_install(tmp_path, VERSIONS=versions, **extra)
        assert not any("--reinstall" in c for c in calls), (versions, calls)
        (tmp_path / "uv_calls").unlink()


def test_an_empty_environment_dir_is_project_dir_venv(tmp_path):
    calls = run_install(tmp_path, VERSIONS="locked", WITHOUT_DEPS="./pkg")
    assert calls[1] == f"pip install --python {tmp_path}/.venv --no-deps ./pkg"
    # uv sync keeps its own default; install.sh does not set UV_PROJECT_ENVIRONMENT.
    assert (tmp_path / "uv_calls.env").read_text().splitlines()[0] == ""


STALE_LOCK = "error: The lockfile at `uv.lock` needs to be updated, but `--locked` was provided."
MISSING_LOCK = (
    "error: Unable to find lockfile at `uv.lock`, but `--locked` was provided. "
    "To create a lockfile, run `uv lock` or `uv sync` without the flag."
)
LOCK_ERROR = "::error::uv.lock is missing or out of date. Run uv lock and commit it."


@pytest.mark.parametrize("uv_output", [STALE_LOCK, MISSING_LOCK])
def test_locked_names_uv_lock_when_uv_reports_a_lock_problem(tmp_path, uv_output):
    r = run_install_process(tmp_path, VERSIONS="locked", FAKE_UV_FAIL_STATUS="2", FAKE_UV_FAIL_OUTPUT=uv_output)
    assert r.returncode == 1
    assert uv_output in r.stdout
    assert LOCK_ERROR in r.stdout


def test_locked_claims_no_cause_for_another_uv_failure(tmp_path):
    uv_output = "error: Extra `x` is not defined in the project's `optional-dependencies` table"
    r = run_install_process(tmp_path, VERSIONS="locked", FAKE_UV_FAIL_STATUS="2", FAKE_UV_FAIL_OUTPUT=uv_output)
    assert r.returncode == 1
    assert uv_output in r.stdout
    assert "::error::uv sync --locked failed. The uv output above gives the cause." in r.stdout
    assert LOCK_ERROR not in r.stdout


def test_only_unlocked_sets_exclude_newer_false(tmp_path):
    for versions, extra in [("locked", {}), ("hashed-requirements", {"ENVIRONMENT_DIR": "/tmp/e", "REQUIREMENTS_FILE": "r.txt"})]:
        calls = run_install(tmp_path, VERSIONS=versions, **extra)
        assert not any("--exclude-newer" in c for c in calls), (versions, calls)


def test_no_command_runs_uv_lock(tmp_path):
    for versions, extra in [
        ("locked", {}),
        ("locked", {"SCRIPT": "s.py"}),
        ("hashed-requirements", {"ENVIRONMENT_DIR": "/tmp/e", "REQUIREMENTS_FILE": "r.txt"}),
        ("unlocked", {"ENVIRONMENT_DIR": "/tmp/e", "PROJECT_UV_SETTINGS": "ignore"}),
    ]:
        calls = run_install(tmp_path, VERSIONS=versions, **extra)
        assert all(not c.startswith("lock") and " lock" not in c for c in calls), (versions, calls)


def test_every_uv_sync_has_locked(tmp_path):
    for extra in [{}, {"SCRIPT": "s.py"}, {"EXTRAS": "doc"}]:
        calls = run_install(tmp_path, VERSIONS="locked", **extra)
        for c in calls:
            if c.startswith("sync"):
                assert "--locked" in c, c


# --- Static rules across this repo's workflows ---------------------------------

WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))


def job_has_unlocked_step(job: dict) -> bool:
    if not isinstance(job, dict):
        return False
    for s in job.get("steps", []) or []:
        with_ = s.get("with") or {}
        if str(with_.get("versions", "")).strip() == "unlocked":
            return True
    return False


def comment_block_above(text: str, job_name: str) -> str:
    """The contiguous comment lines directly above a job's key line."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith(f"  {job_name}:"):
            out = []
            j = i - 1
            while j >= 0 and lines[j].lstrip().startswith("#"):
                out.append(lines[j])
                j -= 1
            return "\n".join(reversed(out))
    return ""


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_every_unlocked_job_sets_a_safe_cache_mode_and_warns(workflow):
    wf = yaml.safe_load(workflow.read_text())
    text = workflow.read_text()
    workflow_mode = wf.get("cache-mode")
    for name, job in (wf.get("jobs") or {}).items():
        if not job_has_unlocked_step(job):
            continue
        mode = job.get("cache-mode", workflow_mode)
        assert mode in ("none", "read"), f"{workflow.name} / {name}: unlocked job needs cache-mode none or read, got {mode!r}"
        comment = comment_block_above(text, name).lower()
        assert "unlocked" in comment and "malicious" in comment, f"{workflow.name} / {name}: unlocked job needs the warning comment"


# A job that runs an installer can fetch a release nobody reviewed, and that
# code runs with the job's cache token. Unless the job sets cache-mode none or
# read, at job or workflow level, the token can save an Actions cache entry
# that later runs restore, whether or not the job has a cache step. So such a
# job sets a safe cache-mode, or INSTALLER_ALLOWLIST names it with the reason
# its installs are safe. The check matches installer names in the run: text
# of the job and of the composite actions in this repository it uses (read
# from this tree, not the commit a step pins). It does not tell a locked
# install from an unlocked one: the reviewer of an allowlist entry does.
INSTALLER = re.compile(
    r"(?<![\w-])(apt|apt-get|brew|bun|cargo|conda|curl|gem|npm|npx|pip|pip3|pipx|pnpm|pnpx|poetry|uv|uvx|wget|yarn)(?![\w-])"
)
LOCAL_ACTION = re.compile(r"(?:\./|\$/|meridianlabs-ai/actions/)([\w.-]+(?:/[\w.-]+)*)(?:@\S+)?")

INSTALLER_ALLOWLIST = {
    ("release-please-python.yml", "release-please"): "curl POST to Slack, no download",
    ("release-please-vscode.yml", "release-please"): "curl POST to Slack, no download",
    ("self-test-python-actions.yml", "locked-read-write"): (
        "cache-mode: write on purpose for check-action-save; its run: steps only print uv --version"
    ),
}


def run_texts(steps: list[dict] | None, root: Path, seen: frozenset[str] = frozenset()) -> list[str]:
    """The run: text of these steps and of the composite actions in this
    repository they use."""
    texts = []
    for step in steps or []:
        if "run" in step:
            texts.append(str(step["run"]))
        uses = str(step.get("uses", ""))
        m = LOCAL_ACTION.fullmatch(uses)
        if not m and uses.lower().startswith(("./", "$/", "meridianlabs-ai/actions/")):
            # GitHub also resolves a trailing slash or other owner/repo casing;
            # nothing here uses them, so refuse rather than skip the scan.
            raise ValueError(f"unfamiliar spelling of a first-party action: {uses!r}")
        if m and m.group(1) not in seen:
            directory = root / m.group(1)
            manifest = directory / "action.yml"
            if not manifest.exists():
                manifest = directory / "action.yaml"  # GitHub accepts either name
            action = yaml.safe_load(manifest.read_text())
            texts += run_texts(action["runs"].get("steps"), root, seen | {m.group(1)})
    return texts


def installer_problems(workflow: str, text: str, root: Path = ROOT, allowlist: dict = INSTALLER_ALLOWLIST) -> list[str]:
    """Each job of a workflow that runs an installer with a cache token that
    can save, and is not in the allowlist."""
    wf = yaml.safe_load(text)
    problems = []
    for name, job in (wf.get("jobs") or {}).items():
        if not isinstance(job, dict) or (workflow, name) in allowlist:
            continue
        if job.get("cache-mode", wf.get("cache-mode")) in ("none", "read"):
            continue
        found = sorted({m.group(1) for t in run_texts(job.get("steps"), root) for m in INSTALLER.finditer(t)})
        if found:
            problems.append(
                f"{workflow} / {name}: runs {', '.join(found)} with a cache token that can save;"
                " set cache-mode none or read, or add the job to INSTALLER_ALLOWLIST with the reason"
            )
    return problems


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_every_job_that_runs_an_installer_sets_a_safe_cache_mode(workflow):
    assert installer_problems(workflow.name, workflow.read_text()) == []


def one_job_workflow(steps: list[dict], job_mode: str | None = None, workflow_mode: str | None = None) -> str:
    job: dict = {"runs-on": "ubuntu-latest", "steps": steps}
    if job_mode:
        job["cache-mode"] = job_mode
    wf: dict = {"on": "push", "jobs": {"build": job}}
    if workflow_mode:
        wf["cache-mode"] = workflow_mode
    return yaml.safe_dump(wf)


CACHE_SAVE = {"uses": "actions/cache/save@55cc8345863c7cc4c66a329aec7e433d2d1c52a9", "with": {"path": "x", "key": "k"}}


@pytest.mark.parametrize("install", ["npm install", "pip install requests"])
@pytest.mark.parametrize("cache_step", [False, True], ids=["no-cache-step", "cache-save-step"])
def test_an_installer_needs_a_safe_cache_mode(install, cache_step):
    steps = [{"run": f"set -e\n{install}\n"}, *([CACHE_SAVE] if cache_step else [])]
    (problem,) = installer_problems("t.yml", one_job_workflow(steps))
    assert problem.startswith(f"t.yml / build: runs {install.split()[0]} ")
    assert installer_problems("t.yml", one_job_workflow(steps, job_mode="none")) == []
    assert installer_problems("t.yml", one_job_workflow(steps, job_mode="read")) == []
    assert installer_problems("t.yml", one_job_workflow(steps, workflow_mode="read")) == []
    assert installer_problems("t.yml", one_job_workflow(steps, job_mode="write", workflow_mode="read")) != []


def test_an_allowlisted_job_passes():
    text = one_job_workflow([{"run": "npm ci"}])
    assert installer_problems("t.yml", text) != []
    assert installer_problems("t.yml", text, allowlist={("t.yml", "build"): "npm ci from package-lock.json"}) == []


def test_the_installer_allowlist_has_no_stale_entries():
    # Each entry names a job that still runs an installer with a cache token
    # that can save, so it still needs the entry.
    for (workflow, job), reason in INSTALLER_ALLOWLIST.items():
        assert reason.strip(), (workflow, job)
        path = ROOT / ".github" / "workflows" / workflow
        problems = installer_problems(workflow, path.read_text(), allowlist={})
        assert any(p.startswith(f"{workflow} / {job}: ") for p in problems), (workflow, job)


def test_the_installer_check_follows_this_repository_s_composite_actions(tmp_path):
    # A nested path, and a manifest named action.yaml.
    inner = tmp_path / ".github" / "actions" / "inner"
    inner.mkdir(parents=True)
    (inner / "action.yaml").write_text(yaml.safe_dump({"runs": {"using": "composite", "steps": [{"run": "npx some-cli", "shell": "bash"}]}}))
    (tmp_path / "outer").mkdir()
    (tmp_path / "outer" / "action.yml").write_text(yaml.safe_dump({"runs": {"using": "composite", "steps": [{"uses": "$/.github/actions/inner"}]}}))
    for uses in ("./outer", "meridianlabs-ai/actions/outer@" + "0" * 40):
        (problem,) = installer_problems("t.yml", one_job_workflow([{"uses": uses}]), root=tmp_path)
        assert "runs npx " in problem


@pytest.mark.parametrize("uses", ["./outer/", "MeridianLabs-AI/Actions/outer@" + "0" * 40])
def test_the_installer_check_refuses_an_unfamiliar_first_party_reference(uses):
    with pytest.raises(ValueError, match="unfamiliar spelling of a first-party action"):
        installer_problems("t.yml", one_job_workflow([{"uses": uses}]))


def install_steps(job: dict) -> list[dict]:
    return [s for s in job["steps"] if "install-python-dependencies" in str(s.get("uses", "")) or "setup-uv" in str(s.get("uses", ""))]


SAVE_CHECK_JOBS = {"locked-read-write", "locked-restore-only", "locked-none"}


def test_only_the_jobs_check_action_save_reads_can_write_the_actions_cache():
    # The fixtures' [build-system] requires hatchling from PyPI (held to
    # releases at least 7 days old), so a job that builds a fixture runs build
    # code nobody here reviewed. Such code can save any key in the
    # branch's cache scope. So the workflow's token refuses a save, and only
    # the three jobs check-action-save reads get one that can save (so a
    # regression in setup-uv's save rule shows). Those build nothing: their
    # installs skip the project, UV_NO_BUILD refuses a dependency sdist (uv
    # still builds the project itself, hence the skip), and no other step
    # runs uv.
    wf = yaml.safe_load(SELF_TEST.read_text())
    assert wf["cache-mode"] == "read"
    writers = {name: job["cache-mode"] for name, job in wf["jobs"].items() if job.get("cache-mode", "read") not in ("read", "none")}
    assert writers == {name: "write" for name in SAVE_CHECK_JOBS}
    assert set(wf["jobs"]["check-action-save"]["needs"]) == SAVE_CHECK_JOBS
    for name in SAVE_CHECK_JOBS:
        job = wf["jobs"][name]
        assert job.get("env") == {"UV_NO_BUILD": "1"}, name
        steps = install_steps(job)
        assert steps, f"{name} must still install"
        for step in steps:
            w = step.get("with", {})
            assert w.get("versions") == "locked", (name, w)
            assert w.get("project-install") == "skip", (name, w)
            assert not w.get("also-install-without-deps"), (name, w)
        for step in job["steps"]:
            for line in (step.get("run") or "").splitlines():
                assert not re.search(r"\buv\b(?! --version)|\buvx\b|\bpip\b", line), (name, line)


def test_the_pytest_job_restores_no_actions_cache():
    # pytest backs the check on every pull request. Other jobs in this
    # repository run code nobody reviewed and can save cache entries in the
    # scope pytest would restore, so it installs fresh and its token can
    # neither restore nor save.
    job = yaml.safe_load((ROOT / ".github" / "workflows" / "tests.yml").read_text())["jobs"]["pytest"]
    assert job.get("cache-mode") == "none"
    steps = install_steps(job)
    assert steps
    for step in steps:
        assert step["with"].get("actions-cache") == "none", step


def test_the_self_test_workflow_has_an_unlocked_job():
    # Guard the test above against passing because nothing is unlocked.
    wf = yaml.safe_load(SELF_TEST.read_text())
    assert any(job_has_unlocked_step(job) for job in wf["jobs"].values())


# --- setup-uv pins uv 0.13.5 or later -----------------------------------------


def _version_tuple(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in v.split("."))


def test_setup_uv_pins_uv_0_13_5_or_later():
    steps = yaml.safe_load((SETUP_UV / "action.yml").read_text())["runs"]["steps"]
    uv_steps = [s for s in steps if str(s.get("uses", "")).startswith("astral-sh/setup-uv@")]
    assert len(uv_steps) == 1, uv_steps
    version = str(uv_steps[0]["with"]["version"])
    assert _version_tuple(version) >= (0, 13, 5), version


def test_setup_uv_pins_astral_setup_uv_by_sha_with_a_version_comment():
    text = (SETUP_UV / "action.yml").read_text()
    lines = [l for l in text.splitlines() if "astral-sh/setup-uv@" in l]
    assert len(lines) == 1, lines
    # uses: astral-sh/setup-uv@<40-hex> # vX.Y.Z
    import re

    assert re.search(r"astral-sh/setup-uv@[0-9a-f]{40} # v\d+\.\d+\.\d+", lines[0]), lines[0]


# --- The Actions-cache check scripts of the self-test workflow ------------------
#
# check-action-save and cache-mode-read-blocks-write each read the Actions cache
# list with `gh api` and decide pass or fail from it. The runner proves the real
# cache behavior; these tests lift the run: script from the YAML and run it under
# bash with a stand-in gh on PATH that returns canned API JSON, so the check logic
# is covered off a runner.

FAKE_GH = r'''#!/usr/bin/env python3
"""Stand-in for `gh api`: serve the Actions cache list from $FAKE_GH_DIR, then
apply --jq with the real jq."""
import os, pathlib, re, subprocess, sys

args = sys.argv[1:]
store = pathlib.Path(os.environ["FAKE_GH_DIR"])
assert args[0] == "api", args
path = args[1].split("?")[0]
if re.fullmatch(r"repos/[^/]+/[^/]+/actions/caches", path):
    data = (store / "caches.json").read_text()
else:
    sys.exit(f"fake gh: unexpected call {args}")
if "--jq" in args:
    data = subprocess.run(["jq", "-r", args[args.index("--jq") + 1]], input=data, text=True, capture_output=True, check=True).stdout
sys.stdout.write(data)
'''


def run_bash(script: str, *, cwd: Path, env: dict) -> subprocess.CompletedProcess:
    # GitHub runs `run:` scripts with `bash --noprofile --norc -eo pipefail`.
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        cwd=cwd,
        env={**os.environ, **env},
        text=True,
        capture_output=True,
        check=False,
    )


def fake_gh_on_path(tmp_path: Path, *, caches: list[dict]) -> dict:
    """Write the canned API JSON and return the PATH-with-fake-gh env fragment."""
    store = tmp_path / "gh"
    store.mkdir(exist_ok=True)
    (store / "caches.json").write_text(json.dumps({"actions_caches": caches}))
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir(exist_ok=True)
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    return {"PATH": f"{gh.parent}:{os.environ['PATH']}", "FAKE_GH_DIR": str(store)}


def run_step(job: str, name_prefix: str) -> dict:
    """The step of a self-test job whose name starts with name_prefix."""
    for s in yaml.safe_load(SELF_TEST.read_text())["jobs"][job]["steps"]:
        if str(s.get("name", "")).startswith(name_prefix):
            return s
    raise KeyError(f"{job}/{name_prefix}")


def cache(key: str, created: str) -> dict:
    return {"key": key, "created_at": created}


STARTED = "2026-01-01T00:00:00Z"  # each job's recorded before-install time
FRESH = "2026-01-01T00:00:01Z"  # at or after the recorded time
OLD = "2025-12-31T23:59:59Z"  # before the recorded time
SAME_SECOND = "2026-01-01T00:00:00.500Z"  # fractional, same whole second as STARTED


def run_check_action_save(tmp_path: Path, caches: list[dict]) -> subprocess.CompletedProcess:
    path_env = fake_gh_on_path(tmp_path, caches=caches)
    s = run_step("check-action-save", "Only the read-write job saved")
    env = {
        **path_env,
        "GH_TOKEN": "fake",
        "REPO": REPO,
        "REF": "refs/heads/main",
        "RW_STARTED": STARTED,
        "RO_STARTED": STARTED,
        "NONE_STARTED": STARTED,
    }
    return run_bash(s["run"], cwd=tmp_path, env=env)


def test_check_action_save_passes_with_a_fresh_3_11_key(tmp_path):
    r = run_check_action_save(tmp_path, [cache("setup-uv-Linux-X64-python-3.11-abc", FRESH)])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "read-write saved this attempt" in r.stdout


def test_check_action_save_fails_when_only_an_old_3_11_key_exists(tmp_path):
    # An entry from before this attempt started is a leftover, not this attempt's save.
    r = run_check_action_save(tmp_path, [cache("setup-uv-Linux-X64-python-3.11-abc", OLD)])
    assert r.returncode == 1
    assert "no setup-uv Action save for the read-write job" in r.stdout


@pytest.mark.parametrize("py", ["3.12", "3.13"])
def test_check_action_save_fails_when_a_restore_only_or_none_job_saved(tmp_path, py):
    r = run_check_action_save(
        tmp_path,
        [cache("setup-uv-Linux-X64-python-3.11-abc", FRESH), cache(f"setup-uv-Linux-X64-python-{py}-abc", FRESH)],
    )
    assert r.returncode == 1
    assert "a restore-only or none job saved a setup-uv cache this attempt" in r.stdout


def test_check_action_save_fails_on_a_pruned_key(tmp_path):
    r = run_check_action_save(
        tmp_path,
        [cache("setup-uv-Linux-X64-python-3.11-abc", FRESH), cache("setup-uv-Linux-X64-python-3.11-abc-pruned", FRESH)],
    )
    assert r.returncode == 1
    assert "a setup-uv Actions cache key is pruned" in r.stdout


def test_check_action_save_ignores_non_setup_uv_keys(tmp_path):
    # A fresh 3.12 key that is not a setup-uv key must not look like a restore-only save.
    r = run_check_action_save(
        tmp_path,
        [cache("setup-uv-Linux-X64-python-3.11-abc", FRESH), cache("some-other-cache-python-3.12", FRESH)],
    )
    assert r.returncode == 0, r.stdout + r.stderr


def test_check_action_save_passes_with_a_same_second_fractional_3_11_key(tmp_path):
    # created_at carries a fraction of the same second as the recorded time; it is
    # a save made in that second, so it must count, not sort as older.
    r = run_check_action_save(tmp_path, [cache("setup-uv-Linux-X64-python-3.11-abc", SAME_SECOND)])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "read-write saved this attempt" in r.stdout


def test_check_action_save_fails_on_a_same_second_fractional_3_12_key(tmp_path):
    # A 3.12 save in the same second as the restore-only time is a restore-only save.
    r = run_check_action_save(
        tmp_path,
        [cache("setup-uv-Linux-X64-python-3.11-abc", FRESH), cache("setup-uv-Linux-X64-python-3.12-abc", SAME_SECOND)],
    )
    assert r.returncode == 1
    assert "a restore-only or none job saved a setup-uv cache this attempt" in r.stdout


@pytest.mark.parametrize("py", ["3.12", "3.13"])
def test_check_action_save_ignores_an_old_restore_only_or_none_key(tmp_path, py):
    # A 3.12/3.13 key from before its job time is a leftover, not this attempt's save.
    r = run_check_action_save(
        tmp_path,
        [cache("setup-uv-Linux-X64-python-3.11-abc", FRESH), cache(f"setup-uv-Linux-X64-python-{py}-abc", OLD)],
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "read-write saved this attempt" in r.stdout


def run_cache_mode_check(tmp_path: Path, caches: list[dict]) -> subprocess.CompletedProcess:
    path_env = fake_gh_on_path(tmp_path, caches=caches)
    s = run_step("cache-mode-read-blocks-write", "No Actions cache entry was made")
    key = "self-test-cache-mode-123-1"
    env = {**path_env, "GH_TOKEN": "fake", "REPO": REPO, "REF": "refs/heads/main", "KEY": key}
    return run_bash(s["run"], cwd=tmp_path, env=env)


def test_cache_mode_check_passes_when_the_key_is_absent(tmp_path):
    r = run_cache_mode_check(tmp_path, [cache("another-cache-key", FRESH)])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "no Actions cache entry made" in r.stdout


def test_cache_mode_check_fails_when_the_key_was_written(tmp_path):
    r = run_cache_mode_check(tmp_path, [cache("self-test-cache-mode-123-1", FRESH)])
    assert r.returncode == 1
    assert "an Actions cache entry was made despite cache-mode: read" in r.stdout


# --- The remote-reference jobs run the pull request's actions remotely ---------


REMOTE_JOBS = {"remote-reference-install": "$/install-python-dependencies", "remote-reference-setup": "$/setup-uv"}


def test_the_remote_reference_jobs_load_the_actions_with_dollar_slash_and_no_action_sources():
    # $/ loads the action at the running commit without the checkout; a sparse
    # checkout of the fixtures leaves no action folder for a ./ or workspace path.
    jobs = yaml.safe_load(SELF_TEST.read_text())["jobs"]
    for name, action in REMOTE_JOBS.items():
        job = jobs[name]
        assert "if" not in job, name
        steps = job["steps"]
        assert steps[0]["uses"].startswith("actions/checkout@"), name
        assert steps[0]["with"]["sparse-checkout"] == "tests/fixtures/python-actions", name
        assert [s["uses"] for s in steps[1:] if "uses" in s] == [action], name
    # No other job loads an action of this repository by owner/repo@ref.
    assert not [
        s["uses"] for job in jobs.values() for s in job.get("steps", []) if str(s.get("uses", "")).startswith(f"{REPO}/")
    ]


# --- The self-test workflow has the per-ref concurrency group ------------------


def test_self_test_workflow_has_a_per_ref_concurrency_group():
    wf = yaml.safe_load(SELF_TEST.read_text())
    conc = wf["concurrency"]
    assert conc["group"] == "self-test-python-actions-${{ github.ref }}"
    assert conc["cancel-in-progress"] is False


def test_the_self_test_checks_the_stale_lock_text_that_install_sh_matches():
    # The runner step fails when uv changes this text. install.sh must match the same text.
    text = "The lockfile at `uv.lock` needs to be updated"
    assert text in run_step("stale-lock", "uv prints the stale-lock text")["run"]
    assert text in (INSTALL / "install.sh").read_text()


@pytest.mark.parametrize("fixture", ["locked-project", "stale-lock"])
def test_the_locked_fixtures_stop_uv_at_their_own_tool_uv_table(fixture):
    # Keep these fixture locks independent of future changes to the root's cooldown.
    assert "uv" in tomllib.loads((FIXTURES / fixture / "pyproject.toml").read_text())["tool"]


def backend_is_pinned(data: dict) -> bool:
    """Whether a hatchling.build backend is pinned with == in [build-system] requires.

    The fixtures all use hatchling; a pin on any other backend is not recognised.
    """
    if data["build-system"].get("build-backend") != "hatchling.build":
        return False
    return any(re.fullmatch(r"hatchling\s*==\s*[0-9][0-9A-Za-z.]*", r.strip(), re.IGNORECASE) for r in data["build-system"]["requires"])


def build_cooldown_problem(pyproject: Path, root_cooldown: str) -> str | None:
    """Say why a fixture's build is not held to the cooldown, or None if it is.

    It passes if its own [tool.uv] sets the root's exclude-newer, or if its
    build backend is pinned with ==.
    """
    data = tomllib.loads(pyproject.read_text())
    if root_cooldown and data.get("tool", {}).get("uv", {}).get("exclude-newer") == root_cooldown:
        return None
    if backend_is_pinned(data):
        return None
    backend = data["build-system"].get("build-backend")
    if backend != "hatchling.build":
        return f"{pyproject}: set exclude-newer = {root_cooldown!r} in its [tool.uv]; a pin is recognised only for hatchling.build, not {backend!r}"
    return f"{pyproject}: set exclude-newer = {root_cooldown!r} in its [tool.uv] or pin hatchling with =="


ROOT_COOLDOWN = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["uv"]["exclude-newer"]
BUILT_FIXTURES = sorted(p for p in FIXTURES.rglob("pyproject.toml") if "build-system" in tomllib.loads(p.read_text()))


@pytest.mark.parametrize("pyproject", BUILT_FIXTURES, ids=lambda p: str(p.parent.relative_to(FIXTURES)))
def test_every_built_fixture_holds_its_build_to_the_cooldown(pyproject):
    assert build_cooldown_problem(pyproject, ROOT_COOLDOWN) is None


def test_local_pkg_pins_its_build_backend():
    # The self-test builds local-pkg unlocked, where install.sh ignores uv
    # settings and turns the cooldown off, so only a pin holds its build. Add
    # any other fixture the self-test builds that way here.
    local_pkg = FIXTURES / "local-pkg" / "pyproject.toml"
    assert local_pkg in BUILT_FIXTURES
    assert backend_is_pinned(tomllib.loads(local_pkg.read_text()))


BUILD_SYSTEM = '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n'


@pytest.mark.parametrize(
    "build_system",
    [BUILD_SYSTEM, '[build-system]\nrequires = ["setuptools==80.9.0"]\nbuild-backend = "setuptools.build_meta"\n'],
    ids=["unpinned", "pin-on-another-backend"],
)
def test_the_cooldown_check_refuses_a_fixture_with_neither(tmp_path, build_system):
    (tmp_path / "pyproject.toml").write_text(f"{build_system}[tool.uv]\n")
    assert build_cooldown_problem(tmp_path / "pyproject.toml", "7 days")


def test_a_pin_is_recognised_in_any_case_and_spacing():
    assert backend_is_pinned(tomllib.loads(BUILD_SYSTEM.replace('"hatchling"', '"Hatchling == 1.33.0"')))


def test_an_own_cooldown_is_not_a_pin():
    assert not backend_is_pinned(tomllib.loads(f'{BUILD_SYSTEM}[tool.uv]\nexclude-newer = "7 days"\n'))


def test_the_check_inputs_step_passes_project_uv_settings_unchanged():
    # check_inputs.py can refuse ignore only if the composite passes the caller's value.
    steps = yaml.safe_load((INSTALL / "action.yml").read_text())["runs"]["steps"]
    check = next(s for s in steps if s.get("name") == "Check inputs")
    assert check["env"]["PROJECT_UV_SETTINGS"] == "${{ inputs.project-uv-settings }}"
    # And Install acts on the same values check_inputs allowed: ignore only with wheels-only.
    install = next(s for s in steps if s.get("name") == "Install")
    for env, name in (("PROJECT_UV_SETTINGS", "project-uv-settings"), ("PACKAGE_FORMAT", "package-format")):
        assert check["env"][env] == install["env"][env] == f"${{{{ inputs.{name} }}}}"


def test_self_test_locked_and_hashed_installs_apply_the_project_uv_settings():
    # Outside the ignore cases named here, a locked or hashed call that set ignore
    # could stop in check_inputs. A step that expects to fail (the missing hash)
    # would then pass for the wrong reason.
    jobs = yaml.safe_load(SELF_TEST.read_text())["jobs"]
    # Each ignore step: its versions, whether it has a script, whether it is
    # wheels-only, and whether it must pass. A refusal case that changed shape
    # could stop for another reason (a requirements-file with locked) or install.
    ignore_steps = {
        "ignore_locked": ("locked", False, False, False),
        "ignore_script": ("locked", True, False, False),
        "ignore_hashed": ("hashed-requirements", False, False, False),
        "ignore_hashed_wheels": ("hashed-requirements", False, True, True),
    }
    seen = []
    ignore_ids = []
    for name, job in jobs.items():
        for step in job["steps"]:
            inputs = step.get("with") or {}
            if "install-python-dependencies" not in str(step.get("uses", "")):
                continue
            if step.get("id") in ignore_steps:
                versions, script, wheels_only, passes = ignore_steps[step["id"]]
                assert inputs["project-uv-settings"] == "ignore", step
                assert inputs["versions"] == versions, step
                assert bool(inputs.get("script")) == script, step
                assert (inputs.get("package-format", "any") == "wheels-only") == wheels_only, step
                if versions == "hashed-requirements":
                    # A missing or bad file would stop the call for another reason.
                    assert inputs["requirements-file"] == "${{ env.HASHED_DIR }}/requirements.txt", step
                if passes:
                    assert "continue-on-error" not in step and "if" not in step, step
                else:
                    assert step["continue-on-error"] is True, step
                    # The job's check counts each refusal's outcome once.
                    check = next(s for s in job["steps"] if s.get("name") == "Every invalid call failed in check_inputs")
                    assert check["env"]["OUTCOMES"].count(f"steps.{step['id']}.outcome") == 1, step
                ignore_ids.append(step["id"])
                continue
            if inputs.get("versions") not in ("locked", "hashed-requirements"):
                continue
            assert inputs.get("project-uv-settings", "apply") == "apply", (name, step.get("name"))
            seen.append(step.get("id"))
    assert "missing_hash" in seen
    assert sorted(ignore_ids) == sorted(ignore_steps)


def test_the_script_fixture_sets_the_cooldown_its_lock_records():
    # The script call applies the uv settings. Its inline [tool.uv] wins over the
    # root's, so the lock does not go stale when the root cooldown changes.
    text = (FIXTURES / "script" / "do_thing.py").read_text()
    block = re.search(r"^# /// script\n(.*?)^# ///$", text, re.S | re.M)
    assert block, "do_thing.py has no inline script metadata"
    metadata = tomllib.loads("\n".join(line.removeprefix("#").removeprefix(" ") for line in block.group(1).splitlines()))
    lock = tomllib.loads((FIXTURES / "script" / "do_thing.py.lock").read_text())
    assert metadata["tool"]["uv"]["exclude-newer"] == "7 days"
    assert lock["options"]["exclude-newer-span"] == "P7D"


@pytest.mark.parametrize("event", ["pull_request", "push"])
def test_the_self_test_runs_when_the_root_uv_config_changes(event):
    # The root pyproject.toml and uv.lock reach the fixtures; a change to them must run the self-test.
    paths = yaml.safe_load(SELF_TEST.read_text())["on"][event]["paths"]
    assert {"pyproject.toml", "uv.lock"} <= set(paths)


# --- The locked-hashed-validation guard counts its outcomes --------------------


@pytest.mark.parametrize(
    "outcomes, ok",
    [
        (" ".join(["failure"] * 11), True),
        ("", False),
        (" ".join(["failure"] * 10), False),
        (" ".join(["failure"] * 10 + ["success"]), False),
    ],
)
def test_the_locked_hashed_validation_guard_needs_11_failures(tmp_path, outcomes, ok):
    s = run_step("locked-hashed-validation", "Every invalid call failed")
    assert s["env"]["OUTCOMES"].count("steps.") == 11
    r = run_bash(s["run"], cwd=tmp_path, env={"OUTCOMES": outcomes})
    assert (r.returncode == 0) == ok, r.stdout
