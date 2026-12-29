# Threat model

What the workflows and actions in this repository trust and guarantee. To
report a vulnerability, see [`SECURITY.md`](SECURITY.md).

## Trust boundaries specific to this repo

- **`workflow_dispatch` inputs are data, never syntax.** Only people with
  write access can dispatch, and no input reaches a shell script as
  syntax. Shape validation is per workflow: the scheduled suites validate
  their ref characters and pytest arguments and test only a commit of the
  upstream repository (see "Upstream `main` is trusted").
- **Prior-run artifacts are trusted by provenance where a workflow checks
  it, and a run is not a producer.** A push or dispatch run executes
  whatever copy of a workflow its branch carries, so the scheduled-test
  skip cache accepts a last-tested SHA only from a successful scheduled run
  on the default branch. Within a run, the artifact namespace is shared by
  every job, and the scheduled run's `slow-tests` and `static-analysis`
  jobs execute third-party code before the `report` job uploads, so the
  name `triage-context` in a failed scheduled run proves nothing about who
  wrote it. The `report` job therefore records the id and digest of the
  `triage-context` it uploaded in its own job log (a channel no other job of
  the run can write to), for a triage consumer to bind to; no workflow here
  consumes it. Artifact names are unique within a run attempt, not within a
  run: a re-run is a new attempt and uploads the names again, so a run's
  artifact list can hold one of each name per attempt. The `report` job
  refuses to upload a name that an artifact created since its own attempt
  started already carries (no `overwrite`; only another job of the attempt
  can have made it), fails, and so fails the run, while it notes and
  uploads beside an artifact from a previous attempt. The skip cache's
  `last-inspect-ai-sha` has no log binding. The skip cache selects the
  newest unexpired `last-inspect-ai-sha` from a successful scheduled run.
  This does not independently authenticate its producer: a later
  successful attempt that skips `report` (its `check-commit` found the
  commit already tested) can leave an earlier attempt's artifact eligible.
  The upload-conflict check protects attempts whose `report` actually
  uploads. A forged SHA can cause incorrect skipping in later runs while
  that artifact remains selected. What this rests on: a job's log is
  written by that job's steps alone; `actions/upload-artifact`
  refuses a duplicate name within an attempt unless told to overwrite, and
  its client documents re-runs as a source of same-named artifacts in one
  run; the API's `run_started_at` is the latest attempt's start. Not
  established here: that code in a test job can recover the runner's
  artifact-service token and upload (a published technique, not
  reproduced); a consumer that takes the attempt's own `report` job as the
  producer and its recorded id as the artifact does not depend on it.
- **Jobs that run the dependency closure hold nothing that reaches beyond
  the job.** The scheduled inspect_ai suites install upstream's dev closure
  from inspect_ai's uv.lock at the tested commit, and the inspect_swe
  nightly installs its dev closure from inspect_swe's uv.lock; either way the
  closure is code this repository does not review, and these jobs execute
  it. The inspect_ai suites also run the two Docker images that inspect_ai
  pins by digest for its litellm-proxy tests, and those tests pass the
  provider keys to the LiteLLM container. Their job token is
  declared read-only in the workflow (`permissions: contents: read`, with
  `actions: read` only on the jobs that read this repository's run data),
  so its reach does not depend on the repository's default token setting;
  the checkouts do not persist it; and no Actions cache is restored or
  saved in those jobs, because a cache written after that code ran would
  be installed by every later scheduled run, before the keys-bearing step,
  and would outlive the offending release and a key rotation. The token
  enforces the save half: both workflows declare `cache-mode: read` at
  workflow level, so the runtime token that Runner.Worker holds, as the same
  user as the closure, cannot save a cache entry. The inspect_swe test
  step also receives that read-only token as `GITHUB_TOKEN`, which
  inspect_swe sends to api.github.com to stay under the unauthenticated
  rate limit; the closure could already read it from Runner.Worker, so
  this gives it nothing new. The default
  token setting itself was not read (the API query needs repository
  administration), and no write exploit was observed: the job logs of runs
  before the declaration already listed Contents, Metadata and Packages as
  read-only, so the declaration fixes in the file what a setting provided.
- **A built `.vsix` is repo output, not evidence.** In
  `release-please-vscode.yml` the `build` job runs the consuming repo's
  install hooks, scripts, tests and `vsce:package`, so the package it
  uploads, that file's name and any version it reports are repo-controlled,
  and vsce and ovsx publish to whatever publisher, name and version the
  package's own manifests declare. Separating build from publish confines
  where that code runs; it does not bind the Marketplace credential, which
  covers the whole publisher, to one extension. The "Verify VSIX" step of
  `vscode-publish`, which runs in the caller's own `publish` job, does that
  (see the guarantees below); what it cannot do is stop a compromised release commit
  from becoming the content of the one extension version it authorizes,
  which is what building is.
  Neither registry is published to with a PAT. `vsce publish --oidc`
  exchanges the job's GitHub OIDC token for a 15-minute credential requested
  for the one publisher, and `ovsx publish --trusted-publishing` for a
  short-lived token requested for the one extension. Each registry issues it
  only to a trusted publisher registered for the caller's repository and
  workflow file; the environment is checked when the registration names it,
  which the caller setup asks for. The Marketplace matches the token's
  `job_workflow_ref`, so the publish job is the caller's own (a job inside
  the reusable workflow names this repo's file and the exchange is refused),
  which puts that job's definition in the caller's `release.yml`, already
  inside the trust boundary. The Marketplace's policy names a repository,
  workflow file and environment but no branch, so the caller's environment
  should allow only the release branch.
  The publish job holds `id-token: write` for these exchanges, so every step
  in it, vsce, ovsx and their dependencies included, can mint a token for
  either registry. That code is the tree in `vscode-publish/package-lock.json`,
  which `npm ci` installs exactly, by version and integrity hash; a new
  registry release reaches the job only through a reviewed change to that
  lock file. Dependabot waits 7 days before proposing a new vsce or ovsx,
  and `vscode-publish/.npmrc` sets npm's `min-release-age` to 7 days for a
  lock file regenerated by hand. A Dependabot security update skips its
  cooldown, so its lock file diff is what the reviewer checks. `publish-tag` lets a
  workflow_dispatch rebuild and publish an existing release tag; it is
  validated as a tag shape, must name an immutable, published release the
  Release Please App created at the tag's current commit, that commit must be
  the merge commit of a Release Please PR into the default branch, which
  must be protected, and it goes through the same environment approval. The
  run's ref is chosen by whoever starts the run, so every run, with or
  without `publish-tag`, fails before Release Please runs unless its full
  ref is the default branch recorded in the triggering event
  (`refs/heads/<default>`, so a tag of the same name is refused). A rerun
  keeps that recorded default, so after the repository changes its default
  branch, a rerun of an earlier run still checks against the old one.
  Someone who can push workflow files to another branch could still call an older
  pin of this workflow from it; the caller's publish environment, whose
  deployment branch policy allows only the default branch, is what stops
  that branch from publishing. Immutability stops later edits to a release
  published while the setting is on, and the author check a release made by
  hand. Neither stops
  a release made by a workflow that reads the App key, which is an org
  secret, or a release published before the setting, edited and published
  again. The merge-commit check is the bound for all of these: the commit
  must be the merge of a PR the App opened from its release branch, so it
  was the branch's head when a Release Please PR merged. That PR was reviewed only
  as far as the branch's rules require review: `main` in inspect_vscode
  requires an approval.
- **A merged PR's `autorelease: pending` label is not provenance.**
  Release Please considers up to 200 merged PRs into the target branch, most
  recently updated first. It selects pending PRs it can parse without
  checking the author or head repository, and reads release metadata from
  the selected PR's title and body. The workflow reads every PR in the
  repository, oldest first, for pending merges into the target branch, and
  counts each PR once. Before Release Please runs, both release
  workflows, with or without `publish-tag`, fail the job unless the release
  config holds one root package and the default label, the target branch's
  name holds neither `--components--` nor `--groups--`, and at most one PR
  is pending, one the Release Please App opened into the target branch from
  this repository's `release-please--branches--<branch>` branch (the check
  `publish-tag` uses for its commit). The pinned Release Please action has no input that names
  the pull requests to release. When Release Please succeeds and reports a release, the
  workflow checks it before passing it on: it is handed on only when it is the run's one release, of
  the root package, published, immutable and the App's, its tag is a plain
  release tag that points at the release's commit (GitHub keeps a tag that
  already exists) and whose URL the release has, and that commit is the merge commit of the release PR
  Release Please names, which must be such a pull request. If the action or
  the check fails, the workflow withholds `release_created`, `tag_name`, the
  Python workflow's `html_url` and `body` (read with the checked release),
  and the approval ping. A read
  that still fails after the check's retries withholds them too, and
  rerunning the normal workflow will not return that release. For Python
  jobs that depend on these outputs, follow the recovery rules under
  "Publishing in the release run" in `README.md`; a separate workflow that publishes on the release event has its own
  run to check first. For VS Code, dispatch the release workflow from the
  default branch with `publish-tag`. The existing-tag check described above
  validates the supplied tag and requires a qualifying release PR for its
  commit. On a normal run, the created-release check verifies the specific
  PR Release Please reports. It reads the tag from the API before passing it
  to later steps and never prints a rejected tag. Release Please's messages
  and step debug logs are outside that guarantee. The outputs gate only the callers' jobs that
  read them: a caller workflow that publishes on the `release` event rather
  than from these outputs is outside that gate until it moves to them. The
  release PR was reviewed only as far as the target branch's rules require
  review.
- **A built docs site is repo output.** In `publish-docs.yml` the `build`
  job runs the calling repo's code at the release tag (its install, Quarto's
  pre- and post-render scripts, any executed cells), and the `deploy` job
  publishes whatever site it uploaded. Separating build from deploy keeps
  `pages: write` and the OIDC token out of the job that runs that code; it
  does not check the site's content, which is the release commit's to decide.
- **Release notes are contributor text.** The announce action reads notes
  assembled from merged commit subjects in the calling repo and treats them
  as untrusted when it builds Slack mrkdwn.
- **Dependabot's PRs are untrusted beyond the facts the merge job
  checks.** The Dependabot merge job (`dependabot-merge.yml`) acts on every
  repository the GitHub App `meridian-dependabot-merger` is installed on.
  It trusts that App and accounts with write access. It reads a PR's
  author, branch name, push record and checks, GitHub's comparison of the
  default branch with the head, and the head commit's message, and trusts
  nothing else in the PR's content. Its approval is the one a writer lacks
  to merge alone, so a writer retargeting a Dependabot PR onto the default
  branch from a branch with other commits is within what it defends.
  Rewinding the default branch is not: the job serves only repos that block
  non-fast-forward updates to it, so that needs an actor on that rule's
  bypass list, which enrolling a repo assumes names only actors who can
  bypass the approval rule too (decision: Ransom, 2026-12-11). Its
  rules are in
  [`design/dependabot-merge.md`](design/dependabot-merge.md).
- **The inspect_ai fork sync's key is as safe as `main` here.** The
  sync job (`inspect-ai-fork-sync.yml`) holds the key of the GitHub App
  `meridian-inspect-sync`, which is installed only on the fork
  meridianlabs-ai/inspect_ai. After the fork's cutover, the App is the
  only bypass actor of the fork's "Sync branch updates" ruleset, which
  blocks updates to `main`, and "Sync branch integrity", which blocks
  deletion and force-push, has no bypass actors, so GitHub refuses a
  non-fast-forward update even from the App. Until then the fork's admins
  can bypass both. Its token has
  Contents and Workflows write on the fork. The key is a secret of the `inspect-ai-fork-sync` environment,
  which only `main` here may use, so anyone who can change `main` here can
  run code with it. So can anyone who can change the environment's
  settings: a repository admin can widen its deployment-branch policy. Moving the job here takes the key out of reach of the
  upstream workflows the fork merged and of the fork's admins only once the
  fork's `upstream-sync` environment is deleted and the App key it holds is
  revoked; until then the fork's old key still works. Deleting the key
  stops new tokens only: an installation token the old workflow minted
  before then can still act as the App until it is revoked or expires,
  one hour after minting. The move is only as
  strong as the rules on `main` here and the control of who administers
  this repository. The job trusts
  upstream's `main` (see "Upstream `main` is trusted"): whatever commit it
  fetches becomes the fork's `main`, as long as that is a fast-forward.
- **The Claude GitHub App is trusted nowhere, and a job that runs untrusted
  code never holds `id-token: write`.** The App is installed only on the
  repositories Claude Security scans, because its hosted scanner needs the
  App to read a repository (decision: Ransom, 2026-10-05), and it is not
  suspended between scans (decision: Ransom, 2026-12-01). While it is
  installed, any job there with `id-token: write` can exchange its OIDC
  token at Anthropic's endpoint for an installation token with Contents,
  Pull requests and Workflows write.
  GitHub cannot limit the audiences a job requests, and the exchange checks
  only that the actor has write access. The scanner only reads, so any
  push, comment, label, review or PR by `claude[bot]` is unexpected.
  The reusable workflows and actions here run in their callers'
  repositories, which the scanner may cover. Three jobs hold
  `id-token: write`, and none runs the caller's code:
  - the `deploy` job of `publish-docs.yml` runs only `actions/deploy-pages`;
  - the caller's `publish` job that runs `vscode-publish` checks out
    nothing and reads the `.vsix` as data. Besides pinned actions and the
    action's own steps, it runs only vsce, ovsx and their dependencies,
    installed by hash from the reviewed `vscode-publish/package-lock.json`
    (see "A built `.vsix` is repo output" above);
  - the caller's PyPI publish job, shown in the header of
    `build-python-dist.yml`, runs only `actions/download-artifact` and
    `pypa/gh-action-pypi-publish`.

  The jobs that run the caller's code, the `build` jobs of
  `publish-docs.yml`, `release-please-vscode.yml` and
  `build-python-dist.yml`, hold no `id-token: write`, and those workflows'
  tests check it.

  The three publishing jobs still trust the code they do run: the pinned
  actions, and vsce, ovsx and their locked dependencies. That code runs
  with the job's OIDC token, so where the App is installed it could obtain
  the App's token.
- **A pull request the gate judges is untrusted, and the gate runs none of
  it.** `pr-gate/` runs in a caller's `pull_request_target` workflow, so its
  job token can write to the caller's pull requests while the
  pull request comes from anyone. The action executes only `pr_gate.py`
  from the commit the caller pinned. The caller's workflow checks nothing
  out; the gate reads the caller's `.github/qualified.yml` through the API,
  from the default branch. The script reads API data: the pull
  request (its body and comments are only compared against fixed strings),
  the changed files' names and line counts, labels, the author's permission,
  and the linked issues' state, labels and repositories. Whether the author is team comes from a lookup of what the
  account holds on the repository now, never from the event's author
  association. A failed permission lookup stops further writes to that PR.
  Any comment already posted remains. A PR event job stops immediately. A
  daily or manual run continues with the other PRs and finishes with an
  error.
  The pull request's title and body never reach a shell. Its number is
  the one value taken from the event, through `env:`; the author, dates,
  labels and state are read from the API. A daily or manual run takes
  nothing from an event and acts only when it is on the default branch,
  because a manual run uses the workflow file of the branch it is started
  from, and an unmerged one could turn closing on. A label counts only
  from the caller's own repository or one the caller names in
  `accepted-issue-repos`, because whoever can label there can pass or close
  a pull request here. The script comments, labels and
  closes. Its token (`pull-requests: write`, `issues: read`) could also edit
  or relabel pull requests, but cannot write to issues; it
  cannot merge or push. A bot is trusted only by its account id on the
  qualified list, never for being a bot. `qualified.yml` here is trusted
  as `main` is: a change to it is a reviewed pull request, and reaches a
  caller only when its pin moves.
- **Upstream `main` is trusted.** The scheduled suites run upstream
  `inspect_ai` and `inspect_swe` code unpinned with the provider keys the
  tests need; Meridian maintains those repositories, so a compromise there
  is a larger incident than these workflows. A dispatch of a scheduled suite may also
  name a branch or tag of the upstream repository, which only accounts with
  write access and their automation (Dependabot, agents) can push, or a
  commit on its `main`; the suite resolves it to a SHA in a
  job that runs no upstream code and refuses anything else, so a pull
  request's head or a fork's commit, which GitHub serves from the upstream
  URL too, never runs with the keys. This is a deliberate exception to the
  rule that a credentialed workflow a person runs on a chosen ref trusts
  only trusted refs: the suites trust upstream branches, so maintainers can
  test a branch before it merges (decision: Matt, 2026-11-30).

## Guarantees (true on `main`)

- No `workflow_dispatch` input, step output or event field is expanded
  inside a `run:` script; they reach bash through `env:` and are quoted.
- Artifact content is validated against a shape before it becomes a ref, an
  output or a destination, and a value that fails its check is dropped, not
  passed on; the scheduled-test skip cache also checks the producing run's
  event and branch (see the trust boundaries above for where that check
  stops).
- The scheduled test workflows declare a read-only job token, persist no
  credential into a checkout and use no Actions cache, and their
  workflow-level `cache-mode: read` makes the token refuse a cache save;
  the `report` job refuses to upload an artifact name another job of its
  attempt took.
- The provider API keys are secrets of the `provider-api-keys`
  environment, and the Slack bot token is a secret of the `slack-bot`
  environment. Where only `main` may use either environment and neither is
  also a repository or organization secret (all repository settings), only
  runs on `main` can read the provider keys and the Slack bot token,
  whatever workflow another branch carries: GitHub blocks a job that names
  either environment there. The Slack environment also stores the channel
  IDs, which are not kept secret: the scheduled `report` job writes its
  channel ID into the `triage-context` artifact. Every job here that
  references one of these secrets declares the environment that holds it
  (`tests/test_repository.py`). The jobs that run third-party code with the
  keys, `slow-tests` and `nightly-tests`, are in the environment without
  the Slack token; the Slack jobs pass the token to the pinned
  `slackapi/slack-github-action` and hold no provider key. A repository
  admin can widen the branch policies or add the secrets back at repository
  level.
- The docs link check declares a read-only job token, persists no
  credential into its checkout and uses no Actions cache. Its `check` job,
  which runs lychee over pages fetched from the live docs sites, holds only
  that token. lychee-action downloads the lychee binary by release tag,
  not by digest, so that token is all a replaced binary would hold. The
  Slack token is in the `report` job, which reads nothing from `check` but
  its result.
- The docs publish workflow deploys only from the tag of a published,
  non-draft release: its `build` job's release check, run after fetching
  the shared script and before checking out the caller, refuses any other
  ref. When a caller passes `tag`, that step takes the
  commit the release recorded and refuses unless the tag still points at it
  and it is on the run's branch: the run's commit, an ancestor of it, or an
  ancestor of the branch's current head. The `github-pages` environment
  admits the run's branch, not the tag, so this keeps a commit the branch
  never held off the site. The checkout uses that commit, so moving the tag
  later, or before a re-run, changes nothing. A writer who moves the tag and
  also edits the release's target_commitish to match can still choose
  another commit on the branch; that needs the same access as moving the
  tag. That job, which runs the calling repo's code, holds
  only the read-only job token, persists no credential into its checkout and
  restores and saves no Actions cache. Only the `deploy` job holds
  `pages: write` and `id-token: write`, and it runs no step but
  `actions/deploy-pages`.
- The shared Python build, given `tag`, builds the commit the release
  recorded, with the same check as the docs publish workflow before any of
  the repo's code runs, and fetches no tag but the release's. It fails
  unless the wheel and sdist carry the tag's version. That version check
  runs after the repo's build backend, in the same job, so it guards against
  a wrong build, not against the repo's code.
- The release workflows' "Rename the breaking changes heading" step writes
  with the Release Please App's token only to an open release PR that the
  App opened from the calling repository's release branch, and only when the
  branch's activity record shows that the head and every commit the PR adds
  over the target came from the App's own pushes, back to its last force
  push or creation of the branch. Commit authors and signatures are not
  used: they do not show who pushed. The commit is made only if the branch
  is still at the checked head. The step does not check the PR or the
  target again between that check and its writes, because GitHub offers no
  condition on either for a write: a PR closed, retargeted or edited, or a
  target moved, in those seconds still gets the rename. The step never
  edits a PR opened by another account. It can
  retry an App-opened PR once GitHub shows the required activity
  (`tests/test_release_notes_heading.py`).
- The release-note converter escapes Slack control syntax and emits only
  `http(s)` links, and the notes go to Slack with automatic parsing off
  (`verbatim`), so plain words are shown as written and a bare URL is not
  made a link; callers must supply a trusted release URL for the
  separate full-release link, which is not converted.
- The reusable release workflows (`release-please-python.yml`,
  `release-please-vscode.yml`) fail before Release Please runs unless the
  release config holds one root package and the default label and at most
  one merged pull request into the target branch is labelled
  `autorelease: pending`, opened by the Release Please App from this
  repository's release branch. They output `release_created` and `tag_name` for a release Release
  Please creates only when it is the run's one release, of the root package,
  published, immutable and the App's, its tag is a plain
  release tag (an optional component prefix that starts with a letter and
  holds no period, an optional `v` and `X.Y.Z`, in letters, digits, periods
  and hyphens only) that points at the release's commit, and that commit is
  the merge commit of the release PR Release Please names, which must be
  such a pull request. The Python workflow's `html_url` and `body` are empty
  otherwise, its approval ping names only that checked tag, and the check
  never prints a rejected tag.
  A caller that publishes on the `release` event rather than from these
  outputs is not covered by the second check.
- The VS Code release workflow's `build` job, which runs the calling repo's
  code and its dependencies and produces the `.vsix` the `publish` job
  ships, holds only the read-only job token, persists no credential into
  its checkout and restores and saves no Actions cache (`cache-mode: none`;
  no step asks for a cache), so no cache entry from an earlier run decides
  what it installs and packages, and it can plant none for a later run.
- The VS Code publish job (`vscode-publish`) publishes only a package it has bound to the
  release: before either CLI is installed, its inline validator opens the
  downloaded `.vsix` without executing anything in it and fails the job
  unless `extension/package.json` and `extension.vsixmanifest` agree and
  name exactly the caller's `extension-id` at the version in the
  release-please tag (`vX.Y.Z`, `X.Y.Z`, or either with a release-please
  component prefix). The artifact directory must hold exactly one regular
  file with a plain name; an archive with repeated or case-variant manifest
  entries, unsafe entry names, symlinks or Info-ZIP Unicode Path fields
  (which rename an entry for vsce's reader only), a `package.json` with
  duplicate keys or the `NaN`/`Infinity` constants JavaScript rejects, or a
  `vsixmanifest` with a DTD or with more than one `Metadata` or `Identity`
  element in any namespace is rejected. Python's zipfile and yauzl (vsce's
  reader) find a zip's central directory differently (finding 4773470), so
  before zipfile reads the archive the validator checks its structure: the
  end-of-central-directory record must be the last 22 bytes of the file,
  with no comment, no Zip64 fields and one disk; no Zip64 end record, Zip64
  locator or second end-record signature may appear outside entry data; the
  central directory the end record names must end exactly at it and hold
  the number of entries it counts; zipfile must list those same entries;
  and each manifest's local header (or data descriptor) must match its
  directory record. The signature scan skips entry data, where compressed
  or stored bytes can match by chance (decision: Ransom, 2026-09-30,
  relaxing the fix's "anywhere in the archive" criterion so honest releases
  do not fail). That is safe because neither reader looks for these records
  there: the end record is pinned to the last 22 bytes, the only place a
  Zip64 locator is read from (the 20 bytes before it) lies in the central
  directory, and the directory and every local header lie outside the data
  ranges, which come from the checked directory and may not overlap. A
  later step, still before either publish command, reads the package
  with `readVSIXPackage` from the pinned vsce (the function and yauzl that
  `vsce publish --packagePath` uses) and fails unless both manifests there
  name the same identity and version. Nothing the build job output is
  used afterwards: the verified path, identity and version feed the publish
  commands, the already-published checks (exact JSON comparison of the
  listing's publisher, name and versions, a rerun convenience rather than a
  control). The checks do not defend against parser
  differentials beyond those they reject by name, and the marketplaces
  parse the uploaded package with their own readers.
- The Dependabot merge job's App key is a secret of the
  `dependabot-merger` environment, which only `main` may use, and it is the
  job's only secret. A run on any other branch cannot read it
  (`tests/test_dependabot_merge.py`; the environment's branch policy is a
  repository setting).
- The Dependabot merge job approves and merges only what the policy in
  `.github/dependabot-merge-policy.json` allows, pinned to the head commit
  it checked. It approves and merges only once the repository's required
  checks have passed, and never turns on auto-merge
  (`tests/test_dependabot_merge.py`).
- The Dependabot merge job acts only on a PR that targets the default
  branch and whose merge into it brings in only Dependabot's commit: the
  head, produced by Dependabot's push, one commit ahead of the default
  branch with one parent (`tests/test_dependabot_merge.py`). A retargeted
  PR is judged by the same rule. It serves only repos that block
  non-fast-forward updates to the default branch, so that commit's parent
  stays on it. GitHub's approve call pins the head, not the base: a person
  who retargets the PR onto another protected branch in the seconds between
  the job's read and its approval could have that approval count there,
  bringing default-branch commits, which are trusted, into that branch.
- The Dependabot merge job, which holds the `meridian-dependabot-merger` App
  key and token, runs only first-party code: `actions/checkout`,
  `actions/create-github-app-token`, and its script on the runner's Python
  with the standard library, with no site packages or startup hooks
  (`python3 -I -S`). No setup action, package install or cache
  (`tests/test_dependabot_merge.py`). This supersedes the exception that let
  it install and run PyYAML and the setup actions after its move from
  `meridianlabs-ai/agents` (decision: Eric, 2026-12-09; superseded:
  Ransom, 2026-12-11).
- The inspect_ai fork sync's App key is a secret of the
  `inspect-ai-fork-sync` environment, which only `main` may use, and the
  sync job refuses to start in any other repository or on any other ref.
  That job runs only first-party code: `actions/create-github-app-token`
  and git in plain shell, with no checkout, setup action, package install
  or cache. The token is minted for the fork alone with Contents and
  Workflows write, and git reads it only through a step-scoped credential
  helper keyed to the server URL. The mint action tries to revoke the
  token when the job ends; if that fails, it stays valid until it expires,
  one hour after minting. The job only fast-forwards the fork's
  `main` to the commit it fetched from upstream's `main`: the push is never
  forced and nothing is merged, so a fork `main` with a commit upstream
  lacks fails the run. Its Slack report runs in a separate job without the
  key (`tests/test_inspect_ai_fork_sync.py`; the environment's branch
  policy is a repository setting).

## By design, not a finding

- The merge job's App has no Workflows permission, so it cannot merge a
  change under `.github/workflows/`, and the policy leaves out GitHub
  Actions updates.
- The App is never installed on this repository: its token could then
  change the job's own code.

## Adding or changing a workflow here

The rules and checks for a workflow change are in [`AGENTS.md`](AGENTS.md).

## Further reading

- [`AGENTS.md`](AGENTS.md): the workflow security rules in this repo, and
  which of them the tests check.
