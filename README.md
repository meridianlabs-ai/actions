# actions
This repository holds shared GitHub Actions and workflows: release automation, Slack actions and Python CI actions. The Meridian repos use them. UKGovernmentBEIS/inspect_ai uses the Python CI actions and `pr-title-lint.yml`. This repository also runs the scheduled tests of inspect_ai and inspect_swe, a weekly docs link check, and the hourly sync of the inspect_ai fork's `main`. To report a vulnerability, read [SECURITY.md](SECURITY.md). For what these workflows trust and guarantee, read [THREAT_MODEL.md](THREAT_MODEL.md).

## Reusable release workflows

Shared release automation for the Meridian repos. UKGovernmentBEIS/inspect_ai also uses `pr-title-lint.yml`. **See the [release runbook](https://github.com/meridianlabs-ai/meridian-docs/tree/main/releases) in meridian-docs** — how releases work, cadence, who-can-release, hotfixes, and per-repo specifics. Standardized on Release Please, authed by the "Meridian Release Bot" GitHub App (org secrets `RELEASE_PLEASE_APP_ID` / `RELEASE_PLEASE_APP_PRIVATE_KEY`). Callers pin a commit SHA on `main`, with `# main` (for example `@<commit SHA> # main`). Dependabot moves the pin in each repository's weekly `github-actions` group.

- **`.github/workflows/pr-title-lint.yml`** — enforce Conventional Commits on PR titles (we squash-merge, so the PR title becomes the commit). Allowed types are read from `conventional-commit-types.json`.
- **`.github/workflows/release-please-vscode.yml`** + **`vscode-publish/`** — Release Please, build and publish for a VS Code extension (Marketplace + Open VSX; no `.vsix` release asset, so callers can turn on immutable releases). The reusable workflow runs Release Please and the build; the caller's own `publish` job runs the `vscode-publish` composite action, because the Marketplace's Trusted Publishing only matches a token from the caller's workflow file, not from a job inside a reusable workflow. The action verifies that the built `.vsix` names exactly `extension-id` at the release tag's version before any credential is used, then publishes to the Marketplace and Open VSX with Trusted Publishing only, holding no stored token (the caller's publish job has `environment` and `id-token: write`, and each registry has a trusted publisher for the caller's repo, workflow file and environment). A `publish-tag` input rebuilds and publishes an existing release that never reached the marketplaces; it needs the caller to have immutable releases turned on, and a release from before that must be republished first. Releases, normal runs and `publish-tag` retries alike, run only from the repository's default branch (the default the run's event recorded when it started); a run on any other branch, or on a tag, fails before Release Please runs. A hotfix release from another branch needs that check widened in a PR here and the caller's publish environment's deployment branch policy widened in its settings. See the header comments and [THREAT_MODEL.md](THREAT_MODEL.md).
- **`.github/workflows/release-please-python.yml`** — Release Please for Python packages (release-please only; publishing stays in the repo's `publish.yaml`, auto-triggered by the GitHub Release — PyPI trusted publishing can't run from a cross-repo reusable workflow).
- **`.github/workflows/publish-docs.yml`** — render a repo's Quarto docs site at a release tag and deploy it to GitHub Pages, so the site matches the released package. Callers run it as a job after their PyPI publish job, either on `release: published` or, passing the release's tag as `tag`, in the release workflow run that created the release; it refuses any ref that is not the tag of a published release. With `tag`, it renders the commit the release recorded, so the release must record a commit SHA (Release Please's releases do; one made by hand records a branch and is refused). The calling repo's Pages source must be "GitHub Actions" and its `github-pages` environment needs a deployment rule for the run's ref (the release tags, or `main` for a caller that passes `tag`); see the header comment.
- **`.github/workflows/build-python-dist.yml`** — build a Python repo's release distributions in a job that holds no publishing credential, and upload them as an artifact. The caller publishes from its own job, which downloads that artifact by ID and runs `pypa/gh-action-pypi-publish` (PyPI trusted publishing can't run from a cross-repo reusable workflow); see the header comment. With `tag`, it builds the commit that release recorded and fails unless the wheel and sdist carry the tag's version; see [Publishing in the release run](#publishing-in-the-release-run).
- **`conventional-commit-types.json`** — single source of truth for commit types, feeding both PR-title lint and the release-please changelog sections.
- **`scripts/gen-release-please-config.sh`** — generate a repo's committed `.release-please-config.json` from the shared type list.
- **`slack-approval-ping/`** — composite action: post an "awaiting approval" ping to `#release-approvals`, @-mentioning approvers, **deep-linking to the exact paused run**. Call it from a non-gated notify job in the *same run* as the gated publish (so `run-url` = `github.run_id` is the paused run). Reads `slack-ids.json` via `$GITHUB_ACTION_PATH`.
- **`slack-release-announce/`** — composite action: post a release *announcement* (release notes → Slack mrkdwn) to a per-repo Slack webhook. Distinct from the approval ping; call it after a release is created, passing the reusable workflow's `html_url`/`body` outputs + a per-repo `SLACK_WEBHOOK_URL`.

Both release-please workflows post a **Slack "awaiting approval"** ping when a release is cut, if the secret `SLACK_APPROVALS_WEBHOOK_URL` is set (a **dedicated approvals channel** webhook, separate from any general update stream). GitHub's own deployment-review notifications are unreliable, so this ensures approvers hear about it. The ping fires from the release-please job (before the environment gate), links to the repo's Actions, no-ops silently if the secret is absent, and **@-mentions the approvers** passed via the `approvers` input (space/comma-separated GitHub logins), resolved to Slack IDs through **`slack-ids.json`** (login → Slack member ID). Values that aren't Slack member IDs are skipped. The workflows read the map from their own commit, so a caller sees a map change only after it re-pins this repo. Since the Slack app is incoming-webhook only (no bot token), mentions in the approvals channel are used rather than true DMs.

After Release Please runs, both release-please workflows rename its hard-coded `### ⚠ BREAKING CHANGES` heading to `### Breaking Changes` in the open release PR's body (which becomes the GitHub Release notes) and in the newest section of the release branch's root `CHANGELOG.md`. They do this only on a PR the Release Please App opened, whose head and added commits all come from the App's pushes. Callers need no change. While such a PR is open with a breaking change, every Release run rewrites it, because Release Please no longer finds its body unchanged.

Minimal caller examples are in each workflow's header comment.

The `publish.yaml` setup above describes existing callers that publish on the release event. For new Python callers, publish in the same workflow when `release_created` is true and use the checked `tag_name`; see [Publishing in the release run](#publishing-in-the-release-run). Both release workflows stop before Release Please runs if they find a pending merged PR that the App did not open from this repository's release branch for the target branch; remove the `autorelease: pending` label from it to continue. Two pending release PRs at once also stop the run. Release Please makes its own selection, so a second check, after it runs, gates the release outputs and the approval ping. Callers that publish on the release event are outside that gate. The second check retries its reads. If they still fail, rerunning the normal workflow will not return that release. For Python jobs that depend on these outputs, a maintainer publishes that version by hand. If a separate workflow publishes on the release event, check that run first. For VS Code, dispatch the release workflow from the default branch with `publish-tag`. Both workflows need a release config with one package, at the root, and Release Please's default label, and immutable releases turned on.

### Publishing in the release run

A Python repo can publish the release in the Release run that creates it. The run calls `release-please-python.yml`, then `build-python-dist.yml` and `publish-docs.yml`, each with `tag: ${{ needs.release-please.outputs.tag_name }}`, and its own PyPI publish job. Gate every job after Release Please on both outputs: `${{ needs.release-please.outputs.release_created && needs.release-please.outputs.tag_name != '' }}`. Without a tag, the build is of the run's commit, unchecked. The header comment of each workflow has the caller's jobs.

Pin all three workflows to the same commit of this repository, one that has these checks. The release check behind the outputs, the build's `tag` input and the docs' branch rule work together. Moving one pin keeps the others' older behavior.

The run's commit is not always the release's. Release Please releases the head of the branch, so a run that waited behind a later push can release that push's merge. With `tag`, the build and the docs check out the commit the release recorded. They refuse it unless the tag still points at it and it is on the run's branch, and the build fails unless the wheel and sdist carry the tag's version. A failed approval ping does not stop the release. The caller needs no check of its own.

The approval ping comes from the release-please job. To keep it, remove `approval-ping: false` from that job if it has it, and pass it `approvers` and the `SLACK_APPROVALS_WEBHOOK_URL` secret.

#### Moving from an `on: release` publish workflow

Before you merge:

1. On PyPI, add a trusted publisher for the release workflow file (for example `release.yaml`) and the `pypi` environment. Keep the old one for now.
2. Make sure the repo has immutable releases turned on. The release workflows refuse a release that is not immutable.
3. In the migration PR, delete the old publish workflow, or at least its `release` trigger. Otherwise it can still build and try to publish each release the Release run publishes.
4. Stop new releases: merge no release PR and dispatch no Release run. A Release run that is already queued, even one for an ordinary push, runs the old workflow file and can release a merged release PR. Wait until no Release run is queued or running. If a merged release PR still has the `autorelease: pending` label, let a Release run release it first.
5. Let every waiting run of the old publish workflow publish its release. The new workflow never publishes a release made before the switch, so cancel a run only when its release is already on PyPI.

When you merge:

6. On PyPI, remove the trusted publisher for the old workflow file.
7. Then, in Settings, Environments, allow the branch `main` in `pypi` and in `github-pages`, and remove their tag rules. The publish and docs jobs now run on `main`, and GitHub checks the run's branch, not the tag. Keep the required reviewers.
8. Check again that no Release run or old publish run from before the merge is queued or waiting. Then releases can start again.

#### Recovery

- If a build, publish or docs job failed, use "Re-run failed jobs" on the Release run. The rerun keeps the release-please job's outputs, so it builds and publishes the same release, from the same commit. The jobs after the failed one run again too. "Re-run all jobs" cannot recover this release. It runs Release Please against the current branch and may create and publish a different pending release.
- The publish job uploads the artifact its run's build uploaded. If that artifact has expired or was deleted, re-run the build job, which also re-runs the publish job. The new build may not be byte for byte the same as one PyPI already has.
- PyPI may already have some of the files. It accepts a file it already has with the same content. It refuses a file with the same name and other content ("File already exists"). That means another build of this version reached PyPI. Stop and find out which build it was; do not upload over it.
- The docs deploy uses a Pages artifact that GitHub keeps for one day. After that, re-run the docs build job. Deploys do not check release order, so a retried deploy of an older release replaces the site of a newer one. That includes a docs job that runs again because a job before it was retried. Before retrying, check which release's docs should be live.
- A maintainer may upload to PyPI by hand only when the release checks could not finish: the Created release step failed because one of its reads (the release, the commit of its tag, or the release PR) still failed after its retries. Rerunning does not help then, because Release Please has already taken the pending label off the release PR. Never upload by hand after a check refused the release, its commit or the built version. Before uploading, check each of these, and stop if any fails or cannot be checked:
  - Release Please created one release in that run, of the root package (`paths_released` is `["."]`). The Created release step's log shows its `RELEASE_ID` and `RELEASE_PR`.
  - That release is published, immutable and made by the Release Please App. Its tag is a plain release tag such as `v1.2.3`, and its URL is that tag's.
  - The tag points at the commit the release recorded, and that commit is the merge commit of pull request `RELEASE_PR`.
  - The App opened that pull request from this repository's `release-please--branches--<branch>` branch into the branch the run released.
  - The commit is an ancestor of the head of the branch the `pypi` environment admits.
  - A build of that commit, with no tag but the release's, gives a wheel and an sdist whose names and metadata carry the tag's version.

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
