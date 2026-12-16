#!/usr/bin/env python3
"""Check the inputs of the install-python-dependencies action.

GitHub does not stop a call with a missing required input or a bad value, so
this script does. It reads each input from an environment variable and stops
before uv runs. Each error is a GitHub ::error:: line that names the input.

The rules:
  - versions and python-version are required.
  - each enumerated input holds one of its values.
  - a one-line input holds no newline and no carriage return, and a list input
    holds no carriage return (the runner also starts a line at a carriage
    return).
  - a list item does not start with '-' (so a caller cannot add a uv option)
    and holds no '::', '%0a' or '%0d' (uv can show an item on its own line,
    uv decodes '%0a' and '%0d' in a URL to a line break, and the runner reads
    a line that starts with '::' as a workflow command).
  - requirements-file is not '-' (uv reads standard input).
  - an input applies only to the versions value its table row allows.
  - unlocked needs actions-cache none and project-uv-settings ignore.
  - project-uv-settings ignore is only for unlocked, and for
    hashed-requirements with package-format wheels-only. locked, and
    hashed-requirements that may build, keep the project uv settings, so the
    cooldown still holds back the build requirements uv resolves at install
    time. A hashed wheels-only install resolves and builds nothing, so long as
    its requirements file is a local UTF-8 file of pins and --hash=VALUE
    (--no-binary <package> would build that package) and the job sets no uv
    setting that brings in another file or a --no-binary.
  - unlocked with project-install skip installs at least one package and has
    no extras.
  - wheels-only is not for locked.
  - a non-local also-install-without-deps item is not for locked, and no such
    item is for hashed-requirements.
  - script is not with environment-dir, also-install-without-deps, extras,
    default-dependency-groups exclude or project-install skip.
  - a call that uses the project has <project-dir>/pyproject.toml (if not, uv
    uses a project in a parent directory).
  - a second call matches the setup-uv already run in this job.
"""

from __future__ import annotations

import os
import re
import sys

VERSIONS_VALUES = ("locked", "hashed-requirements", "unlocked")
CACHE_VALUES = ("read-write", "restore-only", "none")
ENUMS = {
    "project-install": ("editable", "skip"),
    "default-dependency-groups": ("include", "exclude"),
    "project-uv-settings": ("apply", "ignore"),
    "package-format": ("any", "wheels-only"),
    "actions-cache": CACHE_VALUES,
}
ONE_LINE = (
    "versions",
    "python-version",
    "project-dir",
    "environment-dir",
    "project-install",
    "default-dependency-groups",
    "requirements-file",
    "script",
    "project-uv-settings",
    "package-format",
    "actions-cache",
)
LIST_INPUTS = ("extras", "also-install-unlocked", "also-install-without-deps")

ENV = {
    "versions": "VERSIONS",
    "python-version": "PYTHON_VERSION",
    "project-dir": "PROJECT_DIR",
    "environment-dir": "ENVIRONMENT_DIR",
    "project-install": "PROJECT_INSTALL",
    "extras": "EXTRAS",
    "default-dependency-groups": "DEFAULT_GROUPS",
    "requirements-file": "REQUIREMENTS_FILE",
    "script": "SCRIPT",
    "also-install-unlocked": "UNLOCKED_EXTRA",
    "also-install-without-deps": "WITHOUT_DEPS",
    "project-uv-settings": "PROJECT_UV_SETTINGS",
    "package-format": "PACKAGE_FORMAT",
    "actions-cache": "ACTIONS_CACHE",
}


def fail(name: str, message: str) -> None:
    print(f"::error::{name}: {message}")
    sys.exit(1)


def items(value: str) -> list[str]:
    """Split a list input into its non-blank lines."""
    return [line for line in value.split("\n") if line.strip()]


def is_local_path(item: str) -> bool:
    return item.startswith(("/", "./", "../")) or item in (".", "..")


# uv settings from the environment that can make a hashed wheels-only install
# build (a --no-binary setting, or a config, constraints or overrides file that
# can hold one) or read requirements-file from another directory.
UV_ENV_REFUSED_WITH_IGNORE = (
    "UV_CONFIG_FILE",
    "UV_CONSTRAINT",
    "UV_OVERRIDE",
    "UV_NO_BINARY",
    "UV_NO_BINARY_PACKAGE",
    "UV_WORKING_DIR",
)


def dash_line(path: str) -> int:
    """Return the number of the first line of a requirements file that holds
    text starting with '-' other than --hash=VALUE, or 0 if none does. Stop if
    the file is missing or not UTF-8.

    Each physical line is checked on its own, so an option is found wherever a
    continuation puts it. uv reads a UTF-8 or a UTF-16 byte-order mark;
    utf-8-sig drops the UTF-8 one, and a UTF-16 file is not UTF-8.
    """
    try:
        with open(path, encoding="utf-8-sig") as f:
            lines = f.read().split("\n")
    except OSError:
        fail("requirements-file", f"'{path}' is not a readable file.")
    except UnicodeDecodeError:
        fail("requirements-file", f"'{path}' is not UTF-8.")
    for number, text in enumerate(lines, 1):
        # A comment starts at '#' at the line start or after whitespace.
        text = re.sub(r"(^|\s)#.*", "", text)
        if any(t.startswith("-") and not t.startswith("--hash=") for t in text.split()):
            return number
    return 0


def main() -> None:
    v = {name: os.environ.get(env, "") for name, env in ENV.items()}

    versions = v["versions"]
    if not versions:
        fail("versions", "is required. Use one of: " + ", ".join(VERSIONS_VALUES) + ".")
    if not v["python-version"]:
        fail("python-version", "is required.")

    # Before any error that shows an input value, so no value adds a line.
    for name in ONE_LINE:
        if "\n" in v[name] or "\r" in v[name]:
            fail(name, "must be one line.")
    for name in LIST_INPUTS:
        if "\r" in v[name]:
            fail(name, "must hold no carriage return.")

    if versions not in VERSIONS_VALUES:
        fail("versions", f"unknown value '{versions}'. Use one of: {', '.join(VERSIONS_VALUES)}.")

    for name, allowed in ENUMS.items():
        if v[name] not in allowed:
            fail(name, f"unknown value '{v[name]}'. Use one of: {', '.join(allowed)}.")

    for name in LIST_INPUTS:
        for item in items(v[name]):
            if "::" in item:
                fail(name, "an item holds '::'. List items are packages or paths.")
            if "%0a" in item.lower() or "%0d" in item.lower():
                fail(name, "an item holds '%0a' or '%0d'. List items are packages or paths.")
            if item.lstrip().startswith("-"):
                fail(name, f"item '{item}' starts with '-'. List items are packages or paths, not options.")

    # requirements-file applies only to hashed-requirements, and is required there.
    if versions == "hashed-requirements":
        if not v["requirements-file"]:
            fail("requirements-file", "is required with versions: hashed-requirements.")
    elif v["requirements-file"]:
        fail("requirements-file", "applies only to versions: hashed-requirements.")
    if v["requirements-file"] == "-":
        fail("requirements-file", "must be a file, not '-' (standard input).")

    # Inputs that apply to one versions value only.
    if v["script"] and versions != "locked":
        fail("script", "applies only to versions: locked.")
    if v["default-dependency-groups"] != "include" and versions != "locked":
        fail("default-dependency-groups", "applies only to versions: locked.")
    if v["also-install-unlocked"].strip() and versions != "unlocked":
        fail("also-install-unlocked", "applies only to versions: unlocked.")
    if v["extras"].strip() and versions == "hashed-requirements":
        fail("extras", "does not apply to versions: hashed-requirements.")
    if v["project-install"] != "editable" and versions == "hashed-requirements":
        fail("project-install", "does not apply to versions: hashed-requirements.")

    # also-install-without-deps rules.
    without_deps = items(v["also-install-without-deps"])
    if without_deps and versions == "hashed-requirements":
        fail("also-install-without-deps", "does not apply to versions: hashed-requirements.")
    if versions == "locked":
        for item in without_deps:
            if not is_local_path(item):
                fail("also-install-without-deps", f"item '{item}' must be a local path with versions: locked.")

    # package-format: wheels-only is not for locked.
    if v["package-format"] == "wheels-only" and versions == "locked":
        fail("package-format", "wheels-only does not apply to versions: locked.")

    # unlocked has no cooldown, so it restores no Actions cache and ignores the
    # project uv settings.
    if versions == "unlocked":
        if v["actions-cache"] != "none":
            fail("actions-cache", "must be none with versions: unlocked.")
        if v["project-uv-settings"] != "ignore":
            fail("project-uv-settings", "must be ignore with versions: unlocked.")
        if v["project-install"] == "skip" and not items(v["also-install-unlocked"]) and not without_deps:
            fail(
                "project-install/also-install-unlocked/also-install-without-deps",
                "project-install: skip installs nothing. Give also-install-unlocked or also-install-without-deps.",
            )
        if v["project-install"] == "skip" and v["extras"].strip():
            fail("extras", "does not apply with versions: unlocked and project-install: skip.")

    # locked, and hashed-requirements without wheels-only, still resolve build
    # requirements (the project's build backend, a package with no wheel) at
    # install time. The project uv settings, the cooldown among them, hold
    # those back. A hashed wheels-only install (--no-deps, --only-binary :all:)
    # resolves and builds nothing, and a hash pins every file it installs.
    hashed_wheels = versions == "hashed-requirements" and v["package-format"] == "wheels-only"
    if v["project-uv-settings"] == "ignore" and versions != "unlocked" and not hashed_wheels:
        fail(
            "project-uv-settings",
            "ignore applies only to versions: unlocked, and to versions: hashed-requirements "
            "with package-format: wheels-only.",
        )
    if v["project-uv-settings"] == "ignore" and hashed_wheels:
        # An option in the file can undo wheels-only (--no-binary <package>
        # builds that package) or bring in lines not checked here (-r, -c), and
        # so can uv settings from the environment. The install step runs in
        # project-dir, so the path is relative to it.
        for name in UV_ENV_REFUSED_WITH_IGNORE:
            if os.environ.get(name):
                fail("project-uv-settings", f"ignore does not apply when the job sets {name}.")
        if "://" in v["requirements-file"]:
            fail("requirements-file", "must be a local file with project-uv-settings: ignore, not a URL.")
        path = os.path.join(v["project-dir"], v["requirements-file"])
        line = dash_line(path)
        if line:
            fail(
                "requirements-file",
                f"line {line} holds text that starts with '-'. With project-uv-settings: ignore, "
                "use only pins and --hash=VALUE.",
            )

    # script runs its own Python environment in the uv cache.
    if v["script"]:
        if v["environment-dir"]:
            fail("environment-dir", "does not apply with script.")
        if without_deps:
            fail("also-install-without-deps", "does not apply with script.")
        if v["extras"].strip():
            fail("extras", "does not apply with script.")
        if v["default-dependency-groups"] != "include":
            fail("default-dependency-groups", "does not apply with script.")
        if v["project-install"] != "editable":
            fail("project-install", "does not apply with script.")

    # uv finds the project in project-dir or a parent directory. Without
    # <project-dir>/pyproject.toml, the environment is not <project-dir>/.venv.
    # This step runs in the workspace root, the same root as project-dir.
    uses_project = (versions == "locked" and not v["script"]) or (
        versions == "unlocked" and v["project-install"] == "editable"
    )
    if uses_project and not os.path.isfile(os.path.join(v["project-dir"], "pyproject.toml")):
        fail("project-dir", f"'{v['project-dir']}' has no pyproject.toml.")

    # A later call in the job reuses the setup-uv already run. It must match.
    recorded = os.environ.get("RECORDED_SETUP", "")
    if recorded:
        current = f"{v['python-version']}/{v['actions-cache']}"
        if recorded != current:
            fail(
                "python-version/actions-cache",
                f"'{current}' differs from the setup-uv already run in this job ('{recorded}'). "
                "Every install-python-dependencies call in a job uses the same python-version and actions-cache.",
            )


if __name__ == "__main__":
    main()
