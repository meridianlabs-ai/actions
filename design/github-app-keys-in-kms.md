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

Both jobs keep the raw key in an environment secret. Each environment admits
only `main` and requires no reviewer:

- `dependabot-merge.yml` reads `DEPENDABOT_MERGER_PRIVATE_KEY`, the key of
  `meridian-dependabot-merger`, from the `dependabot-merger` environment.
  That App's approval meets each participating repository's one-approval
  rule ([design](dependabot-merge.md#identity-and-credentials)).
- `inspect-ai-fork-sync.yml`, the fork's upstream sync
  ([design](inspect-ai-fork.md#keeping-the-fork-in-sync)), reads
  `SYNC_APP_PRIVATE_KEY`, the key of `meridian-inspect-sync`, from the
  `inspect-ai-fork-sync` environment. That App can update the fork's `main`
  past its update ruleset and has Workflows write.

So anyone who lands a workflow change on `main` can print or send either
key, and a copied key keeps working, from anywhere, until someone notices
and deletes it from the App.

## Goals and non-goals

Goals:

- No readable copy of either App's private key exists; signing with it goes
  through KMS.
- Each job keeps the token and gate it has today, and the first-party
  rule, which now admits the runner's AWS CLI.

Non-goals:

- Changing who can change `main` here.
- How `meridianlabs-ai/aws-config` builds the keys, roles and OIDC provider.
  This design states what it needs from there.
- Other App keys held in Actions (see [Not this design](#not-this-design)).

## Current behaviour

- Both jobs run on `ubuntu-latest`, declare only `contents: read` for the
  job token, use no cache, and run only first-party code (decision: Ransom,
  2026-12-11; `tests/test_dependabot_merge.py`, and
  `tests/test_inspect_ai_fork_sync.py`). The Dependabot
  job checks out this repository and runs its script under `python3 -I -S`
  with the standard library; the fork sync checks out nothing and runs
  only the token action and git in shell.
- Each mints its token with `actions/create-github-app-token`, from its App
  ID variable (`DEPENDABOT_MERGER_APP_ID`, `SYNC_APP_ID`) and key secret.
  The action masks the token, and its post-job step tries to revoke it,
  logging a warning, not failing the job, when that fails. It requires
  `private-key` and takes no pre-signed JWT or external signer, so it
  cannot be kept.
- Neither job holds `id-token: write`. The repository uses GitHub's default
  OIDC subject template, so a job in environment `<env>` gets the subject
  `repo:meridianlabs-ai/actions:environment:<env>`, which names no branch.
- GitHub generates App keys (2048-bit RSA) and hands over the private key
  once, as a PEM; it keeps only the public half and shows its fingerprint,
  the base64 SHA-256 of the DER public key, in the App's settings. An App
  may hold several keys at once, and App owners can add one at any time.

## Design

### What aws-config provides, per job

In one AWS account whose admins are a separate group from GitHub's org and
repository admins, aws-config provides once the account's GitHub OIDC
provider, for issuer `https://token.actions.githubusercontent.com` with
audience `sts.amazonaws.com`, which both roles trust. Then for each of
`dependabot-merger` and `inspect-ai-fork-sync`:

- **A KMS key**: key spec `RSA_2048`, usage `SIGN_VERIFY`, imported key
  material with no expiry, holding a newly generated private key of that
  job's App. The material must be imported because GitHub generates App
  keys and cannot take a public key made elsewhere. The key policy allows
  `kms:Sign` to that job's role and to no other principal, whatever IAM
  policies grant, and no KMS grant on the key allows signing; account
  admins keep key administration.
- **An IAM role** trusted through the account's GitHub OIDC provider with
  exactly `aud = sts.amazonaws.com`,
  `sub = repo:meridianlabs-ai/actions:environment:<env>` and
  `job_workflow_ref = meridianlabs-ai/actions/.github/workflows/<file>@refs/heads/main`
  (string equality, no wildcards), where `<file>` is
  `dependabot-merge.yml` or `inspect-ai-fork-sync.yml`. Its only
  permission is `kms:Sign` on that job's key.

The trust pins `job_workflow_ref`, following the `AGENTS.md` rule that an
OIDC trust pins its workflow, because the claim also names the branch
(decision: Ransom, 2026-12-15). AWS accepts the claim as a condition key with string operators
in a role trust policy, for the initial `AssumeRoleWithWebIdentity` only
([IAM condition keys, "Available keys for AWS OIDC federation", GitHub
tab](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_iam-condition-keys.html)).
GitHub's [OIDC reference](https://docs.github.com/en/actions/reference/security/oidc)
defines the claim only for jobs that call a reusable workflow, which
neither job does; that GitHub sets it to the job's own workflow file and
ref, as above, is observed, not documented. Minting fails closed whenever
the running workflow file differs from the trusted path, so renaming or
moving either file changes its trust first. After the move, start a
fresh run: a re-run that uses the old workflow path still fails.

### The minting script

`.github/scripts/mint_app_token.py`, run as `python3 -I -S` with the
standard library only, replaces `create-github-app-token` in both jobs and
supports exactly the two grants they use today: Metadata read, Pull requests
write and Contents write across the Dependabot App's whole installation, and
Contents write and Workflows write on `meridianlabs-ai/inspect_ai` alone for
the sync App; it refuses any other request. It fetches the job's OIDC token
for audience `sts.amazonaws.com`, assumes the role with the runner's AWS CLI
(`aws sts assume-role-with-web-identity`) rather than
`aws-actions/configure-aws-credentials` (decision: Ransom, 2026-12-15, to
keep the first-party rule), has `aws kms sign` sign the SHA-256 digest of
the JWT's signing input (`MessageType DIGEST`, `RSASSA_PKCS1_V1_5_SHA_256`,
in the region named by the key's ARN), and exchanges the signed JWT for an
installation token.

Guarantees:

- **The key is never read.** Nothing in the job holds or asks for the
  private key; KMS returns only signatures.
- **Credentials stay in the signing call.** The temporary AWS credentials
  reach only the environment of the `aws kms sign` subprocess: no profile,
  no on-disk session cache, no export to later steps, and no other AWS
  credentials on the runner take precedence over them. The OIDC token, the
  credentials and the JWT are never written to the step's outputs, the
  job's environment file or the log.
- **Same token as today, revoked as today.** Same App, repositories and
  permissions as the step it replaces, masked before it becomes an output.
  GitHub fixes an installation token's lifetime at one hour and its token
  endpoint takes no expiry, so revocation (`DELETE /installation/token`) is
  the only early end. A final step attempts it whenever it receives a
  token, whether the job's work succeeded, failed or was cancelled, as long
  as the runner still runs it, as the action's post step does today; a
  failed attempt logs a warning and does not change the job's result.
  Unless revocation is confirmed (it may fail, the job may be cancelled,
  time out or be terminated before it completes, or a token's issue
  response may be lost or its output not written), the token is treated
  as valid until its hour is up.
- **Minting failure is loud and has no fallback.** Any failing call while
  minting (OIDC, STS, KMS, GitHub) fails the job with the call and status
  in the log and no token, JWT or credential in it. Nothing falls back to
  another identity or key.

### The jobs

Only the minting jobs, `merge` and `sync`, get job-level permissions:
`contents: read` and `id-token: write`. The workflow-level `contents: read`
stays, so any other job, such as the fork sync's `notify`, gets no OIDC
access. Each minting job replaces its `create-github-app-token` step with the script and adds the
revoke step. The Dependabot job keeps its order (checkout, mint, merge).
The fork sync gains a sparse checkout of this repository's
`.github/scripts` at the run's commit, without persisted credentials and
apart from the directory its push step uses. Each environment loses its
key secret and gains two variables, `APP_SIGNING_ROLE_ARN` and
`APP_SIGNING_KEY_ARN`; both steps share the script and these variable
names, and keep their own App ID variable, repositories and permissions.

## Compatibility and migration

The two jobs' steps, permissions and environment settings change; their
triggers and what a successful run does do not. Neither job is reusable, so
no caller workflow needs updating. Both jobs now depend on AWS and the runner's AWS
CLI: when either is unavailable, minting fails, so the Dependabot job merges
nothing across its installation and the fork's `main` waits for the next
successful sync. The repository's rules and docs that name the key or the token
action change with the code, as listed in rollout step 2.

## Security

- **Custody.** KMS holds the only copy of each App key once the rollout
  below has deleted every other key of the App and every copy of the new
  key outside KMS. Nothing, the workflows included, can read it from KMS.
  An App owner can still add a key to the App at any time, outside this
  design; the guarantees below are about the KMS key.
- **What each role can do.** AWS confines each role to signing with one
  App's key. A signed JWT is that App's full identity: whoever can sign can
  mint a token with any of the App's installed permissions on any
  repository of its installation. The script's two grants limit what the
  jobs ask for, not what a signer could.
- **Who can sign.** Every step of `merge` or `sync`, checkout and
  cleanup included, is trusted to sign for its App when the job runs its
  own workflow file from `main` in its environment, since GitHub grants
  OIDC access to the whole job; the fork sync's `notify` job is not. So
  anyone who can change `main` here can mint a token,
  as today. `main`'s ruleset remains the real gate, and this design does
  not replace it. A widened environment branch policy, or a deleted and
  recreated environment, admits no other branch or workflow, since the
  trust also pins `job_workflow_ref`. That pin admits any run of the file
  on `main`, a re-run of an earlier KMS-enabled run included, since a
  re-run keeps its original commit and ref. AWS admins of the account can also
  sign, by changing the key policy or the role, and they are a separate
  group from GitHub admins.
- **Trust conditions fail closed.** AWS rejects a token whose `sub` or
  `job_workflow_ref` differs from the configured value, so a change to the
  repository's OIDC subject template or to the claim's format stops
  minting rather than widening it.
- **Containment.** These steps close the vulnerability. All start at once,
  and none waits for another, for affected runs to stop, for KMS
  provisioning or for the jobs to run again. They contain misuse of a
  job's signing access while the AWS account's administration is trusted;
  a compromise of that administration is outside what the role's controls
  can contain.
  - Cancel every running and queued attempt of the affected workflow and
    confirm that each has stopped. Cancelling does not confirm that a
    token the attempt held was revoked; see the last step.
  - Disable the affected job's KMS key. Its role's only permission is to
    sign with that key, so once the disable takes effect no session, OIDC
    token or run of that role can sign. The key is never enabled again;
    restoring uses a new key and a new role.
  - Retire every key the affected App holds, at once: the KMS-backed key
    and, while the rollout keeps one, the
    rollback key, deleting its environment secret too. GitHub requires an
    App to keep at least one key, so the owner first generates a
    temporary key and discards its PEM unused, then deletes the App's
    other keys as soon as GitHub lists it. GitHub then accepts no JWT
    signed with a retired key, and no one can sign with the temporary
    key. It is deleted on restoring (see "Restoring signing").
  - Have an owner of `meridianlabs-ai`, the organization both Apps are
    installed on, suspend each affected installation at once in the
    organization's GitHub settings, while responders revoke each exposed
    installation token whose value they hold (GitHub revokes only the
    token presented). Only the party that suspended an installation can lift the
    suspension, so the hold does not depend on the affected App's
    identity. It stays until the owners decide to lift it, and never less
    than the minimum under "Restoring signing".
- **Restoring signing.** Nothing from before the incident is reused, and
  the owners decide when to restore (decision: Ransom, 2026-12-16).
  Restoring provisions a new App key generated by GitHub, a new KMS key,
  a new role and a newly named environment that no earlier run used
  (decision: Ransom, 2026-12-17, from the PR review), in this order:
  1. **Name.** The owners choose the new environment name and, before
     aws-config creates any trust for it, confirm that no affected
     revision, any revision without the fix, can select it on a run or a
     re-run (a re-run keeps its original commit). GitHub allows
     expressions in an environment name, so both jobs keep a literal
     name. The exclusion must hold for as long as the replacement role
     trusts that environment; if the owners cannot establish it, they
     stop before provisioning.
  2. **Provision.** As in rollout step 1, but with no rollback key: the
     new App key is imported into the new KMS key and its fingerprint
     verified, the new role's trust pins `sub` to the new name, the new
     key's policy names only the new role, and the new environment admits
     only `main` and holds the App ID and the two ARN variables.
  3. **Rename.** The first revision of `main` that names the new
     environment contains the fix to the workflow and the scripts it
     checks out, even if the fix landed earlier: both jobs run hourly and
     on dispatch at the latest commit of `main`, so a revision naming the
     new environment without the fix would let affected code sign. The rename updates every
     reference to the environment in the workflow, its tests and the
     repository's documentation, this design included.
  4. **Resume.** The owners lift the installation's suspension, never
     less than one hour after the last deletion of an App key that could
     have signed: containment's deletion of the keys the App held before
     the temporary key was generated, or the deletion of an abandoned
     restore's replacement key, which may have minted tokens. A dispatch on
     `main` must mint and succeed as in rollout step 2. Then the old
     role, the old environment and the temporary App key are deleted, so
     the App holds one key, as after rollout step 3. The old KMS key stays
     disabled.

  If restoring is abandoned at any point, the replacement KMS key is
  disabled, the replacement App key is deleted (the temporary key keeps
  the App's one required key), every recoverable copy of it and its
  import files is destroyed, and the installation stays suspended or is
  suspended again.
- **What outlives a cutoff.** Disabling the KMS key stops new signatures,
  but not what was already issued. An App JWT already signed stays valid
  until its own `exp`, which GitHub accepts at most ten minutes ahead
  when it verifies it; once the App's key is retired GitHub accepts no
  new JWT authentication under it. An installation token already issued
  lasts until it is revoked or its hour is up; while its installation is
  suspended the App cannot access the organization's resources, which
  covers the tokens nobody can revoke for as long as the suspension lasts
  (see "Restoring signing"). No wait on OIDC tokens or AWS sessions is
  needed: the new role's trust rejects OIDC tokens for the old
  environment, and sessions of the old role can sign only with the
  disabled key.
- **Audit.** CloudTrail records each successful assumption of the role and
  each `Sign` with the KMS key. The role session name carries the run ID
  and attempt as a correlation hint; it is chosen by the caller, and the
  trust checks only `sub`, `aud` and `job_workflow_ref`.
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

Dependabot merge first. The fork sync follows once an owner has confirmed
that `inspect-ai-fork-sync.yml` runs from `main` here and that the fork's
own `upstream-sync` environment and the sync key it held are deleted.

1. **AWS.** Check that the job's environment admits only `main`, and
   keep it so while it holds the rollback key, whose secret the
   environment's branch policy protects; the trust's pin on `main` does
   not depend on it. An App
   owner lists the App's existing keys by fingerprint, with what uses each:
   the key in the job's environment secret, kept as the rollback key
   through step 2, and any backup of it. (For the sync App the fork's own
   key is already gone: its cutover comes first.) The owner then generates
   a new private key; aws-config imports it into the job's KMS key and
   builds the role. The base64 SHA-256 of the
   KMS key's DER public key (`GetPublicKey`) must equal the new key's
   fingerprint in the App's settings. Then every recoverable copy of the
   new key outside KMS is deleted: the downloaded PEM and every file made
   from it for the import, such as the PKCS#8 conversion and the wrapped
   key material. That includes copies in aws-config's stack configuration,
   its state and their earlier versions, and Git history, encrypted or
   not: key material never enters them. If the cutover is abandoned at
   any point up to step 3, the KMS key is disabled, the new key is
   deleted from the App and every copy of it destroyed, and the job keeps
   its rollback key. This holds for a cutover abandoned without an
   incident; an incident during rollout retires the rollback key too, and
   the job comes back only through "Restoring signing".
2. **Code.** Add `.github/scripts/mint_app_token.py` with its tests (with
   the first job) and change the job's workflow and its tests. Update what
   names the key or the token action: `tests/test_repository.py`'s
   App-token check, extended so every mint, the script's included, still
   names its permissions; `AGENTS.md`, its rule that a job's App token is
   minted by its first step, and its rules on where the job's key lives,
   which tools the job runs and that every App token step names its
   permissions; `THREAT_MODEL.md`, the job's key guarantees, its list of
   first-party code and the list of jobs holding `id-token: write`;
   `README.md`, whose fork sync entry names its key secret; and the job's
   design doc (`design/dependabot-merge.md` or `design/inspect-ai-fork.md`).
   The tools rule and the first-party list name, for both jobs, the
   runner's AWS CLI and the isolated Python script, and for the fork sync
   its new sparse checkout, where they now say it checks out nothing. Set
   the environment's two variables, merge, and dispatch the workflow on
   `main` once: the minting job must run, not be skipped by a guard, mint
   through KMS and finish successfully using that token (a run with
   nothing to change suffices). That first mint is also the check of the
   trust's `job_workflow_ref` value: a wrong value fails closed, AWS
   refusing the assume-role, and is corrected in the trust before step 3.
   Until step 3 the old key still works, so the change can be reverted,
   with the cleanup of step 1 for an abandoned cutover, unless an
   incident has retired it.
3. **Retire the old key.** Delete the key secret from the environment,
   delete each other key in the App's settings once nothing listed in step
   1 still uses it, and delete every copy of their PEMs (the 1Password
   backup included). KMS holds the App's only key once the App's settings
   list exactly one key, with the KMS key's fingerprint. A re-run of a run
   from before the change uses its original workflow, which needs the
   deleted secret, and fails; start a fresh run on `main` instead.

## Not this design

- The Release Please App key (`RELEASE_PLEASE_APP_PRIVATE_KEY`, an org
  secret) used by the reusable release workflows in callers' repositories.
  The same pattern would need a trust per calling repository.
- Requiring an approval nobody can bypass on `main` here.
