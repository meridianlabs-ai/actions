# The scheduled inspect_ai tests

The slow tests of upstream inspect_ai run in this repository, not on the
fork, in `.github/workflows/inspect-ai-scheduled-tests.yml`. The workflow's
own header has the details and its security contract.

This file moved here from the archived `meridianlabs-ai/agents`. The plan
it held there, moving the tests and their triage onto the
fork's `meridian` branch so the fork's dev agent could open fix PRs, was
dropped with the CI agent workflows (decision: Ransom, 2026-12-01). The
`triage-test-failures.yml` workflow that triaged failures in CI was removed
on the same day.

## `inspect-ai-scheduled-tests.yml`

- **Triggers:** every two hours, on a push that changes the workflow file,
  and by dispatch. A dispatch can name an inspect_ai branch, a tag or a
  commit on its `main`, and add pytest arguments.
- **Skip:** a run skips the tests when the commit that `check-commit`
  resolves is the one the last successful scheduled run on the default
  branch tested.
- **Tests:** `slow-tests` runs upstream's slow tests against the provider
  APIs, with the provider keys. `static-analysis` runs upstream's lint and
  type checks. Both run code this repository does not control: the job
  token is read-only and `cache-mode: read` stops either job saving a cache.
- **Report:** the `report` job posts the result to Slack only when the
  tested ref is inspect_ai `main` and neither test job was cancelled.

## Outputs

The `report` job uploads both artifacts after the test jobs finish.

- `last-inspect-ai-sha`: the tested commit, uploaded only by a scheduled run
  whose tests passed. `check-commit` reads it to decide the skip.
- `triage-context`: uploaded only when the tests failed and the Slack post
  succeeded. It is one JSON file, `slack_thread.json`, with the Slack
  `channel` and `thread_ts`, the tested `inspect_ai_sha` and the
  `inspect_ai_ref`, kept for 7 days. The job logs the artifact's id and
  digest on one line (`triage-context-artifact id=... digest=sha256:...`)
  so a triage consumer can check it downloaded the artifact this job
  uploaded.
