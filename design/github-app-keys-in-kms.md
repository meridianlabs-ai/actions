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

Both jobs keep the raw key in an environment secret that only `main` may
use:

- `dependabot-merge.yml` reads `DEPENDABOT_MERGER_PRIVATE_KEY`, the key of
  `meridian-dependabot-merger`, from the `dependabot-merger` environment.
  That App's approval meets each participating repository's one-approval
  rule ([design](dependabot-merge.md#identity-and-credentials)).
- `inspect-ai-fork-sync.yml` reads `SYNC_APP_PRIVATE_KEY`, the key of
  `meridian-inspect-sync`, from the `inspect-ai-fork-sync` environment.
  That App can update the fork's `main` past its update ruleset and has
  Workflows write.

Anyone who lands a workflow change on `main` can print or send either key,
and a copied key keeps working, from anywhere, until someone notices and
deletes it from the App.

## Goals and non-goals

Goals:

- KMS holds the only copy of each App's private key, and nothing, the
  workflows included, can read it from there.
- Signing needs a run that passes the job's environment gate, or an AWS
  admin of the account holding the keys, and every signing is in
  CloudTrail.
- Each job gets the token it gets today: same App, repositories,
  permissions and lifetime.
- The jobs keep running only first-party code.

Non-goals:

- Changing who can change `main` here; `main`'s ruleset stays the real
  gate.
- How `meridianlabs-ai/aws-config` builds the keys, roles and OIDC provider.
  This design states what it needs from there.
- Other App keys held in Actions (see [Not this design](#not-this-design)).

## Current behaviour

- Both jobs (the fork sync as it moves here from the fork's own
  repository) run on `ubuntu-latest`, declare only `contents: read` for the
  job token, use no cache, and run only first-party code: GitHub's own
  actions, git, and scripts on the runner's Python with the standard
  library (decision: Ransom, 2026-12-11; `tests/test_dependabot_merge.py`,
  `tests/test_inspect_ai_fork_sync.py`). The Dependabot job checks out this
  repository; the fork sync checks out nothing.
- Each mints its token with `actions/create-github-app-token`, from its App
  ID variable (`DEPENDABOT_MERGER_APP_ID`, `SYNC_APP_ID`) and key secret.
  The Dependabot job asks for Metadata read, Pull requests write and
  Contents write on every repository of its installation; the fork sync for
  Contents write and Workflows write on `meridianlabs-ai/inspect_ai` alone.
  The action masks the token and revokes it in its post-job step. It
  requires `private-key` and takes no pre-signed JWT or external signer, so
  it cannot be kept.
- An installation token lasts one hour. GitHub fixes that lifetime, and the
  token endpoint takes no expiry; the only way to end a token early is to
  revoke it (`DELETE /installation/token`).
- Neither job holds `id-token: write`. The repository uses GitHub's default
  OIDC subject template, so a job in environment `<env>` gets the subject
  `repo:meridianlabs-ai/actions:environment:<env>`.
- GitHub generates App keys (2048-bit RSA) and keeps only the public half,
  showing its fingerprint, the base64 SHA-256 of the DER public key, in the
  App's settings. An App may hold several keys at once.

## Design

### What aws-config provides, per job

For each of `dependabot-merger` and `inspect-ai-fork-sync`, in one AWS
account whose admins are a separate group from GitHub's org and repository
admins:

- **A KMS key**: key spec `RSA_2048`, usage `SIGN_VERIFY`, imported key
  material with no expiry, holding a newly generated private key of that
  job's App. The material must be imported because GitHub generates App
  keys and cannot take a public key made elsewhere. The key policy allows
  `kms:Sign` to that job's role and to no other principal, whatever IAM
  policies grant; account admins keep key administration.
- **An IAM role** trusted through the account's GitHub OIDC provider with
  exactly `aud = sts.amazonaws.com` and
  `sub = repo:meridianlabs-ai/actions:environment:<env>` (string equality,
  no wildcards). Its only permission is `kms:Sign` on that job's key.

Each environment gains two variables, under the same names so the minting
step is identical in both jobs: `APP_SIGNING_ROLE_ARN` and
`APP_SIGNING_KEY_ARN`. The App ID variables stay.

### The minting script

`.github/scripts/mint_app_token.py` replaces `create-github-app-token` in
both jobs, run on the runner's Python with the standard library only. It
takes the owner, repositories and permissions from the workflow step, and
supports exactly the two grants the jobs use: the Dependabot job's
permissions across its whole installation, and the fork sync's on
`inspect_ai` alone. It refuses any other request.

The script fetches the job's OIDC token, assumes the role itself with
`aws sts assume-role-with-web-identity` through the runner's AWS CLI, and
has `aws kms sign` sign the RS256 JWT: it hashes the JWT's signing input
once with SHA-256 and KMS signs that digest (`MessageType DIGEST`,
`RSASSA_PKCS1_V1_5_SHA_256`). It then exchanges the JWT for an installation
token and writes the token as a masked step output. The role assumption
through the runner's AWS CLI, not `aws-actions/configure-aws-credentials`,
keeps these jobs to first-party code (decision: Ransom, 2026-12-15). A
final step in each job revokes the token.

Guarantees:

- **The key is never read.** Nothing in the job holds or asks for the
  private key; KMS returns only signatures.
- **Credentials stay in the signing call.** The temporary AWS credentials
  reach only the environment of the `aws kms sign` subprocess: no profile,
  no on-disk session cache, no export to later steps, and no other AWS
  credentials on the runner take precedence over them. The OIDC token, the
  credentials and the JWT are never written to the step's outputs, the
  job's environment file or the log.
- **Same token as today.** Same App, repositories and permissions as the
  `create-github-app-token` step it replaces, masked before it becomes an
  output, and revoked by a final step that runs whenever a token was
  minted. A job cancelled before that step leaves the token valid until
  GitHub expires it, an hour after minting.
- **Failure is loud and has no fallback.** Any failing call (OIDC, STS,
  KMS, GitHub) fails the step with the call and status in the log and no
  token, JWT or credential in it. Nothing falls back to another identity
  or key.

### The jobs

Each job's permissions become `contents: read` and `id-token: write`. Each
replaces its `create-github-app-token` step with the script and adds the
revoke step. The Dependabot job keeps its order (checkout, mint, merge).
The fork sync gains a sparse checkout of this repository's
`.github/scripts` at the run's commit, without persisted credentials and
apart from the directory its push step uses. The private-key secrets are
deleted from both environments.

## Compatibility and migration

- Workflows: the two jobs' steps and permissions change; their triggers,
  tokens and behaviour do not. Neither job is reusable, so no other
  repository is affected.
- Environments: each loses its key secret and gains the two variables.
- Rules and docs that name the key or the token action change with the
  code: the `AGENTS.md` rules on App tokens (minted by the job's first
  step; an OIDC trust pins its workflow), `THREAT_MODEL.md` (both jobs' key
  guarantees and the list of jobs holding `id-token: write`),
  [the Dependabot merge design](dependabot-merge.md) and
  [the inspect_ai fork doc](inspect-ai-fork.md).

## Security

- **Nobody can read the key**, the workflows included. KMS holds the only
  copy once the rollout below has deleted every other key of the App.
- **Who can sign.** A run of a job in the environment, which admits only
  `main`; so anyone who can change `main` here, or a repository admin who
  widens an environment's deployment-branch policy, can mint a token, as
  today. `main`'s ruleset remains the real gate, and this design does not
  replace it. For the same reason the trust pins the environment, not
  `job_workflow_ref` or the workflow file: whoever can change `main` can
  change the workflow too, so pinning it adds little (decision: Ransom,
  2026-12-15). This is an exception to the `AGENTS.md` rule that a new OIDC
  trust pins its workflow, and the implementation amends that rule. AWS
  admins of the account can also sign, by changing the key policy or the
  role, and they are a separate group from GitHub admins.
- **Environments and the trust.** The trust names the environment, so
  deleting an environment would let it be recreated without its `main`-only
  policy while AWS still trusts the name. Before deleting or recreating
  either environment, suspend its role's trust, and restore it once the
  `main`-only policy is back. A change to the repository's OIDC subject
  template changes `sub` and fails closed.
- **Ending access.** Removing the role's trust stops new sessions. Revoking
  the role's active sessions or disabling the KMS key stops further
  signing, after AWS propagates it. Neither ends what was already issued:
  a signed JWT can be exchanged until its `exp`, and an installation token
  lasts its hour unless revoked. KMS does not check the JWT's times, so
  whoever could sign may have signed JWTs with any validity; a breach is
  closed for certain only by deleting the App's key at GitHub, which means
  importing a new one. Short of that, there is no key to rotate.
- **Audit.** Every `AssumeRoleWithWebIdentity` and `Sign` call is in
  CloudTrail. The role session name carries the run ID and attempt as a
  correlation hint; it is chosen by the caller, and the trust checks only
  `sub` and `aud`.
- **Untrusted input.** None reaches the script: its inputs are workflow
  literals and environment variables only admins set, and it parses only
  the fields it needs from GitHub's and AWS's responses.
- **`id-token: write`.** Both jobs run only first-party code, so they keep
  the `AGENTS.md` rule that a job running untrusted code never holds it.
  Where the Claude GitHub App is installed, such a job could exchange its
  OIDC token for that App's token ([`THREAT_MODEL.md`](../THREAT_MODEL.md));
  these two join the list there.

## Test environment

None.

## Implementation and rollout

Dependabot merge first. The fork sync follows once `inspect-ai-fork-sync.yml`
runs from `main` here and the fork's cutover has deleted its `upstream-sync`
environment and the old sync key.

1. **AWS.** An App owner generates a new private key for the App.
   aws-config imports it into the job's KMS key and builds the role. The
   base64 SHA-256 of the KMS key's DER public key (`GetPublicKey`) must
   equal the new key's fingerprint in the App's settings. Then every copy
   of the new PEM is deleted.
2. **Code.** Add `.github/scripts/mint_app_token.py` with its tests (with
   the first job) and change the job's workflow, its tests,
   `tests/test_repository.py`'s App-token check, `AGENTS.md`,
   `THREAT_MODEL.md`, and the job's design doc (`design/dependabot-merge.md`
   or `design/inspect-ai-fork.md`). Set the environment's two variables,
   merge, and dispatch the workflow once; it must succeed. Until step 3 the
   old key still works, so the change can be reverted.
3. **Retire the old key.** Delete the key secret from the environment,
   delete every other key in the App's settings, and delete every copy of
   their PEMs (the 1Password backup included). KMS holds the App's only key
   once the App's settings list exactly one key, with the KMS key's
   fingerprint.

## Not this design

- The Release Please App key (`RELEASE_PLEASE_APP_PRIVATE_KEY`, an org
  secret) used by the reusable release workflows in callers' repositories.
  The same pattern would need a trust per calling repository.
- Requiring an approval nobody can bypass on `main` here.
