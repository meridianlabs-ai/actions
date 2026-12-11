# Inspect AI Scheduled Tests

`.github/workflows/inspect-ai-scheduled-tests.yml` runs the slow tests of
upstream [inspect_ai](https://github.com/UKGovernmentBEIS/inspect_ai)
against the provider APIs, which its regular CI leaves out. The workflow's
own header has the details and its security contract. A plan to move these
tests and their triage onto the fork's `meridian` branch was dropped with
the CI agent workflows (decision: Ransom, 2026-12-01).

## Triggers

- **Schedule:** every two hours.
- **Push:** a push, on any branch, that changes the workflow file.
- **Dispatch:** by hand from the Actions tab ("Inspect AI Scheduled Tests",
  "Run workflow"), with these inputs:
  - `run_slow_tests` (default true): run the tests.
  - `inspect_ai_ref`: an inspect_ai branch, a tag, or a commit on its
    `main`. Empty means `main`.
  - `pytest_args`: more pytest arguments, split on spaces. Only letters,
    digits and `_./=:,-` are allowed, so no quoting.
  - `test_slack_access` (default false): post a test message to the Slack
    channel. For a Slack-only check, also set `run_slow_tests` to false.
    Otherwise the run also tests any commit that is not in the skip cache.

## Jobs

- **`check-commit`** resolves the inspect_ai commit to test. Any run,
  scheduled, push or dispatch, skips the tests when that commit matches
  the `last-inspect-ai-sha` of the newest successful scheduled run on the
  default branch that has one (of the last ten).
- **`slow-tests`** runs `pytest --runslow --runapi` with the provider keys,
  as two matrix legs, asyncio and trio (`--runtrio`), on the larger
  `slow_test_runner` runner. It installs inspect_ai's dev dependencies
  from its `uv.lock` at the tested commit, on Python 3.11. Before the tests
  it pulls the two images that inspect_ai's litellm-proxy tests run in
  Docker, a LiteLLM proxy and Postgres; inspect_ai pins both by digest in
  `tests/test_helpers/litellm_proxy/compose.yaml`, and its tests skip when
  the images are absent. The job times out after 180 minutes. The default
  pytest timeout of each test is 900 seconds (asyncio) or 1500 seconds
  (trio). A test's own `timeout` marker overrides it, and so does a
  `--timeout` in the dispatch `pytest_args`. Each leg uploads
  `test-durations-<mode>`, per-test timings for people to read, when the
  tested commit has the reportlog plugin (inspect_ai 0.3.259 and later).
- **`static-analysis`** runs upstream's `ruff check`, `ruff format --check`
  and `mypy` with the same locked dependencies.
- **`report`** posts the result to Slack only when the tested ref is
  inspect_ai `main` and neither test job was cancelled. It uploads at most
  one of the two artifacts below.
- **`test-slack-access`** runs only on a dispatch with `test_slack_access`,
  and posts a test message.

`slow-tests` and `static-analysis` run code this repository does not
control: the job token is read-only, and `cache-mode: read` stops either
job saving a cache.

## Outputs

The `report` job uploads these artifacts after the test jobs finish, at
most one of them per attempt. A dispatch or push run whose tests pass
uploads neither.

- `last-inspect-ai-sha`: the tested commit, uploaded only by a scheduled run
  whose `slow-tests` and `static-analysis` both passed. `check-commit` reads
  it to decide the skip.
- `triage-context`: uploaded only when `slow-tests` or `static-analysis` did
  not pass and the Slack post succeeded. It is one JSON file,
  `slack_thread.json`, with the Slack `channel` and `thread_ts`, the tested
  `inspect_ai_sha` and the `inspect_ai_ref`, kept for 7 days. The job logs the artifact's id and
  digest on one line (`triage-context-artifact id=... digest=sha256:...`)
  so a triage consumer can check it downloaded the artifact this job
  uploaded. No workflow here consumes it: the `triage-test-failures.yml`
  workflow that did was removed with the CI agent workflows.
