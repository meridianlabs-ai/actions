# actions
This repository holds shared GitHub Actions and workflows: release automation, Slack actions and Python CI actions. The Meridian repos use them. UKGovernmentBEIS/inspect_ai uses the Python CI actions and `pr-title-lint.yml`. This repository also runs the scheduled tests of inspect_ai and inspect_swe, a weekly docs link check, and the hourly sync of the inspect_ai fork's `main`. To report a vulnerability, read [SECURITY.md](SECURITY.md). For what these workflows trust and guarantee, read [THREAT_MODEL.md](THREAT_MODEL.md).

## Reusable release workflows

Shared release automation for the Meridian repos. UKGovernmentBEIS/inspect_ai also uses `pr-title-lint.yml`. **See the [release runbook](https://github.com/meridianlabs-ai/meridian-docs/tree/main/releases) in meridian-docs** — how releases work, cadence, who-can-release, hotfixes, and per-repo specifics. Standardized on Release Please, authed by the "Meridian Release Bot" GitHub App (secrets `RELEASE_PLEASE_APP_ID` / `RELEASE_PLEASE_APP_PRIVATE_KEY`; the key is a secret of each caller's `release-please` environment, see below). Callers pin a commit SHA on `main`, with `# main` (for example `@<commit SHA> # main`). Dependabot moves the pin in each repository's weekly `github-actions` group.

- **`.github/workflows/pr-title-lint.yml`** — enforce Conventional Commits on PR titles (we squash-merge, so the PR title becomes the commit). Allowed types are read from `conventional-commit-types.json`.
- **`.github/workflows/release-please-vscode.yml`** + **`vscode-publish/`** — Release Please, build and publish for a VS Code extension (Marketplace + Open VSX; no `.vsix` release asset, so callers can turn on immutable releases). The reusable workflow runs Release Please and the build; the caller's own `publish` job runs the `vscode-publish` composite action, because the Marketplace's Trusted Publishing only matches a token from the caller's workflow file, not from a job inside a reusable workflow. The action verifies that the built `.vsix` names exactly `extension-id` at the release tag's version before any credential is used, then publishes to the Marketplace and Open VSX with Trusted Publishing only, holding no stored token (the caller's publish job has `environment` and `id-token: write`, and each registry has a trusted publisher for the caller's repo, workflow file and environment). A `publish-tag` input rebuilds and publishes an existing release that never reached the marketplaces; it needs the caller to have immutable releases turned on, and a release from before that must be republished first. Releases, normal runs and `publish-tag` retries alike, run only from the repository's default branch (the default the run's event recorded when it started); a run on any other branch, or on a tag, fails before Release Please runs. A hotfix release from another branch needs that check widened in a PR here and the deployment branch policies of the caller's `release-please` and publish environments widened in its settings. See the header comments and [THREAT_MODEL.md](THREAT_MODEL.md).
- **`.github/workflows/release-please-python.yml`** — Release Please for Python packages (release-please only; publishing stays in the repo's `publish.yaml`, auto-triggered by the GitHub Release — PyPI trusted publishing can't run from a cross-repo reusable workflow).
- **`.github/workflows/publish-docs.yml`** — render a repo's Quarto docs site at a release tag and deploy it to GitHub Pages, so the site matches the released package. Callers run it as a job after their PyPI publish job, either on `release: published` or, passing the release's tag as `tag`, in the release workflow run that created the release; it refuses any ref that is not the tag of a published release. With `tag`, it renders the commit the release recorded, so the release must record a commit SHA (Release Please's releases do; one made by hand records a branch and is refused). The calling repo's Pages source must be "GitHub Actions" and its `github-pages` environment needs a deployment rule for the run's ref (the release tags, or `main` for a caller that passes `tag`); see the header comment.
- **`.github/workflows/build-python-dist.yml`** — build a Python repo's release distributions in a job that holds no publishing credential, and upload them as an artifact. The caller publishes from its own job, which downloads that artifact by ID and runs `pypa/gh-action-pypi-publish` (PyPI trusted publishing can't run from a cross-repo reusable workflow); see the header comment.
- **`conventional-commit-types.json`** — single source of truth for commit types, feeding both PR-title lint and the release-please changelog sections.
- **`scripts/gen-release-please-config.sh`** — generate a repo's committed `.release-please-config.json` from the shared type list.
- **`slack-approval-ping/`** — composite action: post an "awaiting approval" ping to `#release-approvals`, @-mentioning approvers, **deep-linking to the exact paused run**. Call it from a non-gated notify job in the *same run* as the gated publish (so `run-url` = `github.run_id` is the paused run). Reads `slack-ids.json` via `$GITHUB_ACTION_PATH`.
- **`slack-release-announce/`** — composite action: post a release *announcement* (release notes → Slack mrkdwn) to a per-repo Slack webhook. Distinct from the approval ping; call it after a release is created, passing the reusable workflow's `html_url`/`body` outputs + a per-repo `SLACK_WEBHOOK_URL`.

Both release-please workflows post a **Slack "awaiting approval"** ping when a release is cut, if the secret `SLACK_APPROVALS_WEBHOOK_URL` is set in the caller's `release-please` environment (a **dedicated approvals channel** webhook, separate from any general update stream). GitHub's own deployment-review notifications are unreliable, so this ensures approvers hear about it. The ping fires from the release-please job (before the caller's publish approval), links to the repo's Actions, no-ops silently if the secret is absent, and **@-mentions the approvers** passed via the `approvers` input (space/comma-separated GitHub logins), resolved to Slack IDs through **`slack-ids.json`** (login → Slack member ID). Values that aren't Slack member IDs are skipped. The workflows read the map from their own commit, so a caller sees a map change only after it re-pins this repo. Since the Slack app is incoming-webhook only (no bot token), mentions in the approvals channel are used rather than true DMs.

After Release Please runs, both release-please workflows rename its hard-coded `### ⚠ BREAKING CHANGES` heading to `### Breaking Changes` in the open release PR's body (which becomes the GitHub Release notes) and in the newest section of the release branch's root `CHANGELOG.md`. They do this only on a PR the Release Please App opened, whose head and added commits all come from the App's pushes. Callers need no change. While such a PR is open with a breaking change, every Release run rewrites it, because Release Please no longer finds its body unchanged.

Both release-please workflows run their `release-please` job, the one that reads the App key, in the caller's `release-please` environment. Set up each calling repository this way:

1. Create the `release-please` environment. Under deployment branches choose "Selected branches and tags" and add only the release branch (the default branch). Add no required reviewers: the job runs on every push to the release branch. Every environment that holds this key, in any repository, must be limited to the release branch this way before the key is added to it.
2. Add `RELEASE_PLEASE_APP_PRIVATE_KEY` to the environment as an environment secret, and `SLACK_APPROVALS_WEBHOOK_URL` if the repository uses this workflow's approval ping. The App ID is not secret and can stay a repository or organization secret.
3. Keep passing the secrets in the caller's `secrets:` block, by name or with `secrets: inherit`. GitHub gives the job the environment's value.
4. Pin a commit of this repository that has the environment, on every branch that runs the release workflow.

A release from any branch other than the release branch is refused by the environment until that branch is added to its deployment branches (a VS Code hotfix also needs a workflow change here). Before adding a hotfix branch, protect it like the release branch, and remove its deployment rule once the hotfix is released; the release runbook covers the rest.

Then retire the other copies of the key, in this order:

1. Move every other job that reads the key into a `release-please` environment of its own repository, limited to the release branch as above, in a change of its own. inspect_harbor's registry update job (`update-registry.yml`, `open-pr`) mints a token with this key.
2. For each repository, once all its jobs that read the key take it from the environment: delete its repository copy of `RELEASE_PLEASE_APP_PRIVATE_KEY` and remove it from the repositories that can read the organization secret of that name. Then start fresh runs and check that each token step works on the environment's key alone: the release run's, and in inspect_harbor the registry update's, on a run that has an update to open.
3. Once every repository passes, delete the organization secret `RELEASE_PLEASE_APP_PRIVATE_KEY`.
4. Rotate the key: generate a new private key in the App's settings and put it in every environment that holds the key. Start a fresh run in each repository and check that its token step succeeds with the new key, then delete the old key from the App and check the next fresh run's token step in every repository again. Tokens already issued can remain valid until revoked or until they expire one hour after issuance.

The webhook is retired separately, and only where nothing else needs it. In inspect_flow, inspect_harbor, inspect_sandboxes and inspect_vscode, which use this workflow's approval ping, and only if no other job in the repository reads `SLACK_APPROVALS_WEBHOOK_URL`: delete the repository's copy and remove its access to the organization secret of that name. Then check that the ping arrives on the first newly queued run that posts one; the ping skips silently when the webhook is empty, so a missing environment value shows only as a missing message. Publish workflows that post their own ping keep theirs.

Minimal caller examples are in each workflow's header comment.

## Python CI actions

Two composite actions do the Python installs in CI. setup-uv holds the one uv
version for all callers; install-python-dependencies installs the packages, and
each call says where the versions come from. Pin both by the full commit SHA
with a `# vX.Y.Z` comment, as above; Dependabot bumps them. The self-test
workflow (`.github/workflows/self-test-python-actions.yml`) runs them on a
runner, and `tests/test_python_actions.py` tests their scripts.

[DEPENDENCIES.md](DEPENDENCIES.md) tells how the Inspect repositories install
and change dependencies with these actions: the lock file, the canaries, the
cooldown settings and the procedures to change a dependency. It is the one
description of these rules for all the Inspect repositories.

- **`setup-uv/`** — composite action: install the pinned uv (and, if asked, a
  Python) with a stated Actions cache rule. Inputs: `python-version` (empty
  installs no Python) and `actions-cache` (`read-write`, `restore-only` or
  `none`). It runs once per job. A job that needs uv but no packages calls it
  directly.
- **`install-python-dependencies/`** — composite action: install Python
  dependencies from `uv.lock` (`versions: locked`), from a hashed requirements
  file (`versions: hashed-requirements`) or at the newest releases
  (`versions: unlocked`). It calls `setup-uv` once per job. A job with an
  unlocked step must set `cache-mode: none` or `read`, because an unlocked
  install can run code nobody has reviewed. In a job with an unlocked step, a
  later locked or hashed-requirements step does not keep its guarantees,
  because the unlocked code can change the job. See the action's `action.yml`
  for the full input list.

## Accepted-issue rule

Shared labels for the accepted-issue rule, and the shared contribution policy
text (accepted-issue and tests-run rules). Pin
both actions by the full commit SHA with a version or branch comment;
Dependabot bumps the pin. `tests/test_accepted_issue_rule.py` tests their
scripts. Caller examples are in each `action.yml` header comment.

- **`labels.json`** — the labels of the rule (`accepted`, `deferred`), with
  color and description.
- **`sync-labels/`** — composite action: create each label in `labels.json`
  in the calling repo, or update its color and description. It never deletes
  or renames a label. The job needs `issues: write`. Run it on a schedule, by
  hand or on a push to main, never on `pull_request`.
- **`policy/`** — the shared text of `CONTRIBUTING.md` and `AGENTS.md`. A
  repo's copy of the text sits between the `BEGIN` and `END` shared text
  markers in its own file. Change the text here, not in the repo.
- **`policy-text-check/`** — composite action: a CI check that fails when the
  text between the markers in the repo's `CONTRIBUTING.md` or `AGENTS.md`
  differs from `policy/`, or when a file or its markers are missing.

## Workflows

### Dependabot Merge

Every hour, approves and merges the Dependabot version bumps that `.github/dependabot-merge-policy.json` allows, in every repository the GitHub App `meridian-dependabot-merger` is installed on, once their required checks pass.

- **File**: `.github/workflows/dependabot-merge.yml`, with the rules in `.github/scripts/dependabot_merge.py`
- **Design**: [design/dependabot-merge.md](design/dependabot-merge.md)
- Runs live: it logs every decision and every write it makes.

### Docs Link Check

Checks the published docs sites of inspect_ai, inspect_scout, inspect_viz, inspect_swe and inspect_flow for broken links and anchors every Monday at 12:00 UTC, and posts the result to Slack.

- **File**: `.github/workflows/docs-link-check.yml`, with lychee settings in `.github/lychee.toml`
- Reads each site's `sitemap.xml` and runs [lychee](https://github.com/lycheeverse/lychee) on every link of every page, including links between the sites. Changelogs are skipped.
- Checks the live sites, so a broken link shows up once it is deployed.
- The run summary lists each broken link and the page it is on. The Slack message links to it and does not ping the channel.
- A push that changes the workflow or `lychee.toml` runs the check without posting to Slack.

### Inspect AI Fork Sync

Every hour at :17, fast-forwards `main` of the fork meridianlabs-ai/inspect_ai to `main` of UKGovernmentBEIS/inspect_ai, so the fork stays a mirror of upstream.

- **File**: `.github/workflows/inspect-ai-fork-sync.yml`
- **Design**: [design/inspect-ai-fork.md](design/inspect-ai-fork.md)
- Pushes as the GitHub App `meridian-inspect-sync`, installed only on the fork. The job runs only on `main` of this repository, in the `inspect-ai-fork-sync` environment, which holds the App key (secret `SYNC_APP_PRIVATE_KEY`) and its ID (variable `SYNC_APP_ID`).
- Never merges or forces. If the fork's `main` has a commit upstream lacks, the push is rejected and the run fails.
- When GitHub runs the Slack job after a failed or cancelled sync, it posts to Slack with a link to that run attempt. A successful run posts nothing. A cancellation can stop the Slack job before it starts, and a force-cancel can prevent delivery, so a cancelled run may post nothing.

### Inspect AI Scheduled Tests

A GitHub Actions workflow that runs [inspect_ai](https://github.com/UKGovernmentBEIS/inspect_ai) slow tests on a regular schedule.

- **File**: `.github/workflows/inspect-ai-scheduled-tests.yml`
- **Documentation**: [INSPECT_AI_TESTS.md](INSPECT_AI_TESTS.md)
- **Purpose**: Execute slow tests (`--runslow`) that are excluded from regular CI

**Features:**
- Daily scheduled execution at 2 AM UTC
- Manual trigger capability
- 60-minute timeout for long-running tests
- Proper error handling and reporting
