# AGENTS.md — actions

Instructions for any agent working in this repository. Tool-agnostic; an
agent's own entry file (`CLAUDE.md`) imports this rather than duplicating
it.

## What this repo is

`meridianlabs-ai/actions` holds the GitHub Actions shared by the Meridian
repos: reusable release workflows and composite actions (`README.md`,
`RELEASING.md`), the scheduled test runs of `inspect_ai` and `inspect_swe`
(`INSPECT_AI_TESTS.md`), a weekly link check of the published docs
sites, the hourly Dependabot merge job (`design/dependabot-merge.md`), and the
hourly fast-forward of the inspect_ai fork's `main` to upstream. It also holds
`DEPENDENCIES.md`, the one description of how the Inspect repositories
install and change dependencies. The
workflows are the product; there is no application code.

## The workflow scripts are tested

The `run:` blocks and job permissions in `.github/workflows/*.yml` are
tested in `tests/`: each test file lifts the scripts out of the YAML and
executes them under bash, with stand-ins for `gh`, `pytest`, `uv`, `curl` and `docker` on `PATH`
where the script calls them (`tests/test_scheduled_workflows.py`,
`tests/test_docs_link_check_workflow.py`, `tests/test_publish_docs_workflow.py`;
`tests/test_slack_release_announce.py` covers the announce converter,
`tests/test_slack_approval_ping.py` the approval pings' use of `slack-ids.json`,
`tests/test_release_notes_heading.py` the release workflows' heading rename,
`tests/test_release_pr_provenance.py` the release workflows' release PR and tag checks,
`tests/test_build_python_dist_workflow.py` the shared build job's permissions and steps,
`tests/test_dependabot_merge.py` the Dependabot merge job's script and workflow,
`tests/test_inspect_ai_fork_sync.py` the fork sync's workflow and its push,
`tests/test_pr_gate.py` the contribution gate's script and action,
`tests/test_app_token_minting.py` that no workflow hardcodes the machine account's identity, and
`tests/test_repository.py` checks that every App token step names its
permissions, that `tests.yml` runs on every pull request, and that every job
that reads a provider API key or the Slack bot token declares the main-only
environment that holds it).
`.github/workflows/tests.yml` runs them in CI on every pull request, and on
every push to `main` that touches a path in its `push.paths` list.

So a change to a workflow script is not done until:

- its test is added or updated in the matching `tests/` file (a task that
  says "keep the diff to the workflow file" is about churn elsewhere, not a
  reason to leave new logic untested);
- the workflow's path is in the `push.paths` list of `tests.yml` if it is new;
- the checks below pass.

## Checks

```
uv sync --locked                 # pytest and PyYAML from uv.lock
uv run python3 -m pytest -q tests
actionlint .github/workflows/<changed>.yml
python3 -c 'import yaml,sys; yaml.safe_load(open(sys.argv[1]))' .github/workflows/<changed>.yml
```

`actionlint` over the whole repo reports pre-existing findings in
`inspect-ai-scheduled-tests.yml` and `inspect-swe-nightly-tests.yml`; a
change is held to its own file being clean. actionlint 1.7.12 also doesn't know the `job.workflow_repository` and
`job.workflow_sha` contexts (rhysd/actionlint#707), which `pr-title-lint.yml`
and the two release-please workflows use to read files from their own commit,
or the `$/` form of `uses:` (rhysd/actionlint#711), which the remote-reference
jobs of `self-test-python-actions.yml` use to load this repository's actions at
the running commit; those findings don't count against a change. Neither does
`unexpected key "cache-mode"`: actionlint 1.7.12 predates that key.

## Workflow security rules

- Untrusted text is never parsed as syntax: no `${{ inputs.* }}`, event
  text or step output appears inside a `run:` block. These, artifacts from
  earlier runs and test output reach bash through `env:` or
  files as quoted variables, are validated against a shape (a 40-hex SHA, a
  Slack channel ID) before they become a ref, an output or a destination,
  and step outputs are written with heredoc delimiters.
- A job that installs and runs third-party dependencies (the scheduled
  inspect_ai suites install from inspect_ai's `uv.lock` at the tested
  commit; the inspect_swe nightly from inspect_swe's `uv.lock`)
  holds nothing that reaches beyond the job: the
  workflow declares a read-only token, its checkouts set
  `persist-credentials: false`, and it restores and saves no Actions cache
  (workflow-level `cache-mode: read`, so the token refuses a save).
  An artifact a later trusted step consumes is bound to its producer, not to
  its name: the scheduled run's `report` job refuses a name another job of
  its attempt took (a re-run may upload the names again) and records the id
  and digest of the `triage-context` it uploaded in its own log; the skip
  cache takes the newest `last-inspect-ai-sha` of a successful run (see the
  header of `inspect-ai-scheduled-tests.yml`).
- Write credentials (app secrets, tokens, webhooks) stay out of any job
  that runs an agent or third-party code; such a job gets the job token and
  nothing else, and its writes land in a separate job from what it
  produced. Mint the narrowest token for a write, in the job that writes;
  every App token step names its permissions (`permission-*`). The
  Dependabot merge job and the inspect_ai fork sync hold their App keys and
  run only first-party actions, the standard library and plain shell (see
  `THREAT_MODEL.md`).

These rules hold as well. Review checks them; no test checks them in every
workflow.

- A GitHub App's token is minted by its job's first step, for only the
  repositories the job uses (`owner` and `repositories`; by default the
  job's own), and later steps read it only from that step's
  `outputs.token`. The Dependabot merge job mints it after its checkout,
  just before the one step that uses it (decision: Ransom, 2026-12-11).
- A step that fetches or pushes authenticates through a step-scoped
  credential helper defined in that step's `GIT_CONFIG_*` env, reading the
  token from `GIT_TOKEN`, under the key
  `credential.${{ github.server_url }}.helper` so no other host is answered
  with it. Never put a token in a URL or an `http.*.extraheader` (a URL
  credential wins over a helper), and never rely on `.git/config`.
- A job requests `id-token: write` only where it uses an OIDC trust. Where
  the Claude GitHub App is installed, such a job can mint the App's token,
  which has Workflows write, so a job that runs untrusted code never holds
  it ([`THREAT_MODEL.md`](THREAT_MODEL.md), trust boundaries, "The Claude
  GitHub App is trusted nowhere"). A new OIDC trust, whether a cloud role, a publisher or
  a model provider, pins `job_workflow_ref` or its own workflow file and
  never matches on `repository_owner` alone.
- Every author check goes through a permission lookup that fails closed,
  never a substring of a comment or issue body.

## PRs

- Titles are Conventional Commits (we squash-merge, so the title becomes
  the commit); allowed types are in `conventional-commit-types.json`.
- Say why in the commit message and the PR body, and list adjacent
  problems you did not fix under "Not this PR" rather than fixing them.
- **Tests run.** Before opening any PR, run the tests that cover your
  change, including any opt-in suites (slow, API-key, Docker) that cover it.
  The PR description must state that you ran them, name them, and give their
  results. A PR without that statement is not ready for review.

## Reviewing other people's pull requests

Unless a maintainer asked for your review, submit any review on someone else's pull request as a **Comment**, never **Approve** or **Request changes**. In this repository those are maintainer decisions: a non-maintainer's verdict doesn't count toward merging and misleads the author about where their PR stands. Put any confirmation or concern in the comment text, and say that you are an AI agent and not a maintainer. This does not apply to agents acting for project maintainers.
