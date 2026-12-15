# GitHub App keys in AWS KMS

## Overview

The two jobs here that act as a GitHub App, the hourly Dependabot merge and
the inspect_ai fork sync, stop holding the App's private key. Each App's key
lives in AWS KMS as a sign-only key that nobody can read back. At run time
the job proves who it is to AWS with GitHub's OIDC token, has KMS sign the
short-lived JWT that GitHub requires, and exchanges that JWT for the same
one-hour installation token it uses today. One small standard-library
script in this repository does the minting for both jobs, and the
private-key secrets leave the environments.

## Why

GitHub's guidance, [Managing private keys for GitHub Apps, "Storing private
keys"](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/managing-private-keys-for-github-apps#storing-private-keys),
calls the private key "the single most valuable secret for a GitHub App". It
recommends a key vault with a sign-only key, because "once the private key
is uploaded to the key vault, it can never be read from there", and warns
that a key in the environment lets an attacker who reaches it "gain
persistent authentication as the GitHub App".

Today both jobs keep the raw key in an environment secret:

- `dependabot-merge.yml` mints its token from
  `DEPENDABOT_MERGER_PRIVATE_KEY`, the key of `meridian-dependabot-merger`,
  a secret of the `dependabot-merger` environment (no required reviewer,
  deployment branches: `main` only). That App's approval meets each
  participating repository's one-approval rule
  ([design](dependabot-merge.md#identity-and-credentials)).
- `inspect-ai-fork-sync.yml` (moving here in actions#236) mints its token
  from `SYNC_APP_PRIVATE_KEY`, the key of `meridian-inspect-sync`, a secret
  of the `inspect-ai-fork-sync` environment with the same shape. That App
  can bypass the fork's update ruleset on `main` and has Workflows write.

Anyone who lands a workflow change on `main` can print or send either key,
and a copied key keeps working, from anywhere, until someone notices and
rotates it. The key also has copies outside GitHub (the download, a
backup).

## Goals and non-goals

Goals:

- No copy of either App's private key exists anywhere but KMS, and nothing,
  the workflows included, can read it from there.
- Only a run that passes the job's environment gate, and AWS admins of the
  account holding the keys, can have a JWT signed.
- Losing access ends with the access: revoking the job's AWS role stops new
  tokens, with no key to rotate. Every signing is recorded in CloudTrail.
- Each job gets the token it gets today: same App, same repositories, same
  permissions, one hour.
- One minting script shared by both jobs, standard library only, so the
  jobs keep running only first-party code.

Non-goals:

- Changing who can change `main` here. The environments still admit only
  `main`, so `main`'s ruleset stays the real gate; requiring an approval
  nobody can bypass there is a separate change.
- How `meridianlabs-ai/aws-config` builds the keys, roles and OIDC provider.
  This design states what it needs from there.
- Other App keys held in Actions (see [Not this design](#not-this-design)).

## Current behaviour

- Both jobs run on `ubuntu-latest` in an environment whose deployment-branch
  policy admits only `main`, declare a read-only job token
  (`contents: read`), use no cache, and run only first-party code: the
  Dependabot job runs `actions/checkout`, `actions/create-github-app-token`
  and `.github/scripts/dependabot_merge.py` under `python3 -I -S`; the fork
  sync runs `actions/create-github-app-token` and git in shell, with no
  checkout (decision: Ransom, 2026-12-11; `tests/test_dependabot_merge.py`,
  and `tests/test_inspect_ai_fork_sync.py` on actions#236's branch).
- `create-github-app-token` takes `app-id` (the environment variables
  `DEPENDABOT_MERGER_APP_ID` and `SYNC_APP_ID`), `private-key`, `owner`
  (`meridianlabs-ai`), optionally `repositories` (the fork sync names
  `inspect_ai`; the Dependabot job names none, so its token covers every
  repository of the installation) and `permission-*` inputs. It signs an
  RS256 JWT, finds the installation, requests an installation token
  limited to those repositories and permissions, masks it in the log, and
  revokes it in its post-job step.
- Neither job holds `id-token: write`; no job in this repository that runs
  here (as opposed to in a caller's repository) uses an OIDC trust today.
  The repository uses GitHub's default OIDC subject template
  (`GET repos/meridianlabs-ai/actions/actions/oidc/customization/sub`
  returns `use_default: true`), so a job in environment `<env>` gets the
  subject `repo:meridianlabs-ai/actions:environment:<env>`.
- GitHub's App keys are 2048-bit RSA, downloaded once as PKCS#1 PEM; GitHub
  keeps only the public half and shows a SHA-256 fingerprint of it in the
  App's settings. GitHub accepts a JWT signed RS256 with `iss` the App ID
  (or client ID), `iat` and an `exp` at most ten minutes ahead. An App may
  hold several keys at once, so a new key can be added before the old one
  is deleted.
- The runner image `ubuntu-latest` ships the AWS CLI (listed in
  `actions/runner-images`' Ubuntu image readmes), which can assume a
  role from a web-identity token file (`AWS_ROLE_ARN`,
  `AWS_WEB_IDENTITY_TOKEN_FILE`) without any other credential.

## Design

### What aws-config provides, per job

For each of `dependabot-merger` and `inspect-ai-fork-sync`, in one AWS
account whose admins are a separate group from GitHub's org and repository
admins:

- **A KMS key**: key spec `RSA_2048`, usage `SIGN_VERIFY`, origin `EXTERNAL`
  (imported key material, no expiry), holding a newly generated private key
  of that job's App. KMS cannot generate it: GitHub generates App keys and
  cannot take a public key made elsewhere. The key policy allows `kms:Sign`
  to that job's role and to no other principal, whatever IAM policies grant;
  account admins keep key administration.
- **An IAM role** trusted through the account's GitHub OIDC provider
  (`token.actions.githubusercontent.com`) with exactly
  `aud = sts.amazonaws.com` and
  `sub = repo:meridianlabs-ai/actions:environment:<env>` (string equality,
  no wildcards). Its only permission is `kms:Sign` on that job's key.

The trust pins the environment, not `job_workflow_ref` or the workflow file.
Whoever can change `main` can change the workflow too, so pinning it adds
little (decision: Ransom, 2026-12-15). This is an exception to the
`AGENTS.md` rule that a new OIDC trust pins `job_workflow_ref` or its own
workflow file; the implementation amends that rule to name it. A change to
the repository's OIDC subject template changes `sub`, and the trust then
refuses every run until aws-config follows: it fails closed.

The environments gain two variables each, under the same names so the
minting step is identical in both jobs: `APP_SIGNING_ROLE_ARN` and
`APP_SIGNING_KEY_ARN`. The App ID variables stay as they are. Neither ARN
is a secret.

### The minting script

`.github/scripts/mint_app_token.py`, run as `python3 -I -S` with the
standard library only, like `dependabot_merge.py`:

```
mint_app_token.py --owner meridianlabs-ai [--repository NAME ...]
                  --permission NAME=LEVEL [--permission NAME=LEVEL ...]
  env: APP_ID, APP_SIGNING_ROLE_ARN, APP_SIGNING_KEY_ARN
  writes: output `token` to $GITHUB_OUTPUT (heredoc delimiter), masked first

mint_app_token.py --revoke
  env: GH_TOKEN
```

To mint, it:

1. Checks its inputs against their shapes (a numeric App ID, an IAM role
   ARN, a KMS key ARN, the region taken from the key ARN, at least one
   permission, each `read` or `write`) and refuses anything else.
2. Requests the job's OIDC token with audience `sts.amazonaws.com`.
3. Builds the JWT (`alg RS256`, `iss` the App ID, `iat` 60 s in the past,
   `exp` under ten minutes ahead), and has KMS sign the SHA-256 digest of
   its signing input with `RSASSA_PKCS1_V1_5_SHA_256` through the runner's
   AWS CLI, which assumes the role from the OIDC token. The role session
   name carries the run ID and attempt, so each signing in CloudTrail names
   its run.
4. Finds the App's installation on the owner and requests an installation
   token for the named repositories (all of the installation's when none
   are named) and permissions, as `create-github-app-token` does today.

`--revoke` revokes the token, replacing the action's post-job step.

Guarantees:

- **The key is never read.** Nothing in the job holds or asks for the
  private key; KMS returns only signatures.
- **Credentials stay in the step.** The OIDC token, the AWS credentials and
  the JWT exist only inside the minting step: none is written to the
  step's outputs, the job's environment file or the log, or left on disk
  after the step. The signing uses only the role assumed from the job's
  OIDC token and never falls back to other AWS credentials.
- **Same token as today.** The token covers the same App, repositories and
  permissions as the `create-github-app-token` step it replaces, is masked
  before it is written as an output, and is revoked by a final step that
  runs whenever a token was minted. If that step does not run, the token
  expires an hour after minting, as today.
- **Failure is loud and has no fallback.** An invalid input, an OIDC, STS or
  KMS error, or a non-success response from GitHub fails the step with the
  failing call and status in the log, and no token, JWT or credential in
  it. Nothing falls back to another identity or key; the job fails, as it
  does today when minting fails.

### The jobs

Each job gains `permissions: id-token: write` (on the job; the workflow's
`contents: read` stays) and replaces its `create-github-app-token` step
with the script, passing the same owner, repositories and permissions, and
adds the revoke step. Each job still runs only first-party code: GitHub's
actions, the runner image's Python, git and AWS CLI, and this repository's
scripts. Every step of a job with `id-token: write` can request its OIDC
token, so that rule now also protects the signing.

- **Dependabot merge**: checkout, mint, merge, revoke. The token is still
  minted just before the one step that uses it.
- **Fork sync**: gains a sparse checkout of this repository at the run's
  commit (`.github/scripts` only, `persist-credentials: false`), in a
  directory apart from the one its push step uses; then mint, push,
  revoke.

The `DEPENDABOT_MERGER_PRIVATE_KEY` and `SYNC_APP_PRIVATE_KEY` secrets are
deleted from the environments, and the workflows name no secret in those
jobs.

## Alternatives considered

- **Keep the key in the environment secret.** What GitHub calls the weaker
  option: a `main` change can read it, and a copy works until rotated.
- **`aws-actions/configure-aws-credentials` to assume the role.** The
  common pattern. It would be the only
  third-party code in jobs that run only first-party code (decision:
  Ransom, 2026-12-11), and by default it exports the credentials to every
  later step. The runner's AWS CLI assumes the role from the OIDC token
  itself, so the script needs no action. See
  [Open questions](#open-questions).
- **A third-party action that signs App JWTs with KMS.** Same objection,
  and it would run where the token is minted.
- **A key generated in KMS.** GitHub generates App keys and cannot register
  a public key made elsewhere, so the key material must be imported.

## Compatibility and migration

- Workflows: two jobs change steps and gain `id-token: write`; their
  triggers, schedules, tokens and behaviour are unchanged.
- Environments: lose one secret each, gain `APP_SIGNING_ROLE_ARN` and
  `APP_SIGNING_KEY_ARN`.
- Repository rules and docs that name the key or the token action change
  with the code: the `AGENTS.md` rules on App tokens (minted by the job's
  first step; OIDC trusts pin the workflow), `THREAT_MODEL.md` (the
  Dependabot job's key and first-party guarantees, and the list of jobs
  holding `id-token: write` under the Claude GitHub App boundary), and
  [the Dependabot merge design](dependabot-merge.md) (Tokens, The key, What
  runs with the key, Creating the App).
- No other repository, stored format or caller is affected: neither job is
  reusable.

## Security

- **Nobody can read the key**, the workflows included: KMS holds the only
  copy, and every other copy is deleted.
- **Who can sign.** A run of a job in the environment, which admits only
  `main`; so anyone who can change `main` here, or a repository admin who
  widens an environment's deployment-branch policy, can mint a token, as
  today. `main`'s ruleset remains the real gate, and this design does not
  replace it. AWS admins of the account can also sign (by changing the key
  policy or the role), and they are a separate group from GitHub admins.
- **What a breach yields.** Tokens, only while the access lasts, never a
  key: disabling the job's role (or its trust) stops all signing at once,
  with no key to rotate. Every `AssumeRoleWithWebIdentity` and `Sign` call
  is in CloudTrail, with the run in the session name.
- **Untrusted input.** None reaches the script: its inputs are the
  workflow's own literals and environment variables only admins set, and
  it validates their shape anyway. GitHub's and AWS's responses are parsed
  as JSON and only the fields used are read; none is logged unmasked.
- **`id-token: write`.** Both jobs now hold it. They run only first-party
  code, so they keep `AGENTS.md`'s rule that a job running untrusted code
  never holds it. Where the Claude GitHub App is installed, any such job
  could exchange its OIDC token for that App's token
  ([`THREAT_MODEL.md`](../THREAT_MODEL.md)); these two join the list of
  jobs that hold it.
- **Recovery.** With no backup, a deleted KMS key or lost account means
  generating a new App key and importing it, which an App owner can do at
  any time; the job fails until then.

## Test environment

None. The script's tests run under pytest with a stand-in `aws` on `PATH`
and a local HTTP server for GitHub's API, like the other workflow tests;
no AWS account, network or secret in CI. The real path is checked once per
job by the dispatched run in the rollout below.

## Implementation plan

1. **Script and Dependabot job.** Add `.github/scripts/mint_app_token.py`
   and its tests; change `.github/workflows/dependabot-merge.yml` to
   `id-token: write`, the script and the revoke step; update
   `tests/test_dependabot_merge.py` and `tests/test_repository.py` (every
   App token step names its permissions, whichever way it mints); update
   `AGENTS.md`, `THREAT_MODEL.md` and `design/dependabot-merge.md`. The
   private-key secret reference goes in this step; the secret itself is
   deleted in the rollout.
2. **Fork sync.** After actions#236 merges: change
   `.github/workflows/inspect-ai-fork-sync.yml` the same way, with its
   sparse checkout, and `tests/test_inspect_ai_fork_sync.py`.

## Rollout order

Per job, Dependabot merge first. The fork sync waits for actions#236 to
merge and its environment to be in use, then follows the same order.

1. An App owner generates a new private key for the App. aws-config imports
   it into the job's KMS key and builds the role; the KMS key's public-key
   fingerprint (SHA-256 of `GetPublicKey`'s DER) must match the new key's
   fingerprint in the App's settings. Then every copy of the new PEM is
   deleted.
2. Set the environment's `APP_SIGNING_ROLE_ARN` and `APP_SIGNING_KEY_ARN`.
3. Merge the workflow change and dispatch the workflow once; it must
   succeed. Until then the old key still works, so the job can be reverted.
4. Delete the private-key secret from the environment, delete the old key
   in the App's settings, and delete every copy of the old PEM (the
   1Password backup included). From here, KMS holds the App's only key.

## Open questions

- Should the jobs assume the role with the runner's AWS CLI, as designed,
  or with `aws-actions/configure-aws-credentials`, the common pattern?

  What I found: the Dependabot job runs only first-party code by decision
  (Ransom, 2026-12-11), pinned by `tests/test_dependabot_merge.py` and
  `THREAT_MODEL.md`; the fork sync is built the same way. The AWS CLI on
  `ubuntu-latest` assumes a role from a web-identity token file, so the
  script can fetch the OIDC token and call `aws kms sign` with no action.
  `configure-aws-credentials` would run third-party code in the job that
  then mints the token, and exports the credentials to later steps unless
  told otherwise (`output-env-credentials: false`).

  Options:
  - (a) Runner AWS CLI from the script (this design): keeps the
    first-party rule; the script owns a few more lines.
  - (b) `configure-aws-credentials`, pinned, with credentials passed only
    to the mint step: the common pattern; relaxes the 2026-12-11 rule for
    one AWS-maintained action.

  Recommendation: (a).

  Confidence: low, because the task named `configure-aws-credentials`;
  (a) departs from it to keep the first-party rule.

## Not this design

- The Release Please App key (`RELEASE_PLEASE_APP_PRIVATE_KEY`, an org
  secret) used by the reusable release workflows in callers' repositories.
  The same pattern would need a trust per calling repository.
- Requiring an approval nobody can bypass on `main` here, which remains the
  real gate on both jobs.
