# Inspect AI Scheduled Tests

The scheduled workflow, `.github/workflows/inspect-ai-scheduled-tests.yml`,
runs the test suite of upstream
[inspect_ai](https://github.com/UKGovernmentBEIS/inspect_ai) with
`--runslow` and `--runapi`. It supplies credentials for the live provider
API tests. The workflow's
own header has the details and its security contract. A plan to move these
tests and their triage onto the fork's `meridian` branch was dropped with
the CI agent workflows (decision: Ransom, 2026-12-01).

## Triggers

- **Schedule:** every two hours.
- **Push:** a push to `main` that changes the workflow file.
- **Dispatch:** by hand from the Actions tab ("Inspect AI Scheduled Tests",
  "Run workflow"), with these inputs:
  - `run_slow_tests` (default true): run the tests.
  - `inspect_ai_ref`: an inspect_ai branch, a tag, or a commit on its
    `main`. Empty means `main`. When the tests run, only an empty ref or
    `main` is eligible for a Slack report.
  - `pytest_args`: more pytest arguments, split on spaces. Only letters,
    digits and `_./=:,-` are allowed, so no quoting.
  - `test_slack_access` (default false): post a test message to the Slack
    channel. For a Slack-only check, also set `run_slow_tests` to false.
    Then confirm that the test message for your run appears in the
    channel, because the job can succeed when Slack rejects the post.

Only runs on `main` get the provider keys and the Slack token: they are
secrets of the `provider-api-keys` and `slack-bot` environments, which only
`main` may use. On other branches, the inputs and the commit check still
decide which jobs run. GitHub blocks any of `slow-tests`, `report` and
`test-slack-access` that would run.

A run can skip the tests when its commit was already tested. The workflow
file is the source for the exact skip, report and artifact conditions.

## Jobs

- **`check-commit`** resolves the inspect_ai commit to test and decides the
  skip.
- **`slow-tests`** runs `pytest --runslow --runapi` with the provider keys,
  as two matrix legs, asyncio and trio (`--runtrio`), on the larger
  `slow_test_runner` runner. It installs inspect_ai's dev dependencies
  from its `uv.lock` at the tested commit, on Python 3.11. Before the tests
  it pulls the two images that inspect_ai's litellm-proxy tests run in
  Docker, which inspect_ai pins by digest in
  `tests/test_helpers/litellm_proxy/compose.yaml`. The job times
  out after 180 minutes. The default pytest timeout of each test is 900
  seconds (asyncio) or 1500 seconds (trio). A test's own `timeout` marker
  overrides it, and so does a `--timeout` in the dispatch `pytest_args`.
- **`static-analysis`** runs upstream's `ruff check`, `ruff format --check`
  and `mypy` with the same locked dependencies.
- **`report`** can post the result to Slack, and can upload the artifacts
  `last-inspect-ai-sha` (read by the skip) and `triage-context`.
- **`test-slack-access`** runs only on a dispatch with `test_slack_access`,
  and posts a test message.

`slow-tests` and `static-analysis` run code this repository does not
control: the job token is read-only, and `cache-mode: read` stops either
job saving a cache.
