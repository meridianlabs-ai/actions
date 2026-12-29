# GitHub App tokens through workload federation

## Overview

The two jobs here that act as a GitHub App, the hourly Dependabot merge and
the inspect_ai fork sync, stop holding the App's private key. Each App gets
a workload federation policy in its own settings. The policy trusts one
workflow file in this repository, on `main`, for its scheduled and
dispatched runs. At run time the job's token step sends
GitHub the job's OIDC token instead of a JWT signed with the key, and gets
back the same one-hour installation token it uses today. The private-key
secrets and the environments that held them are deleted, and each App
keeps one key that nobody ever read.

## Why

GitHub's guidance, [Managing private keys for GitHub Apps, "Storing private
keys"](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/managing-private-keys-for-github-apps#storing-private-keys),
calls the private key "the single most valuable secret for a GitHub App",
and warns that a key in the environment lets an attacker who reaches it
"gain persistent authentication as the GitHub App". The same page adds that
"a source that the app trusts may not need a private key at all": a
GitHub Actions run can "authenticate as the app with an OIDC token, which
avoids storing the key as a secret".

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

- No readable copy of either App's private key exists, and neither job
  holds one.
- Each job keeps the token and grants it has today, still gated on `main`
  here (by the policy instead of an environment), and the first-party
  rule.

Non-goals:

- Changing who can change `main` here.
- Other App keys held in Actions (see [Not this design](#not-this-design)).

## Current behaviour

- Both jobs run on `ubuntu-latest`, declare only `contents: read` for the
  job token, use no cache, and run only first-party code (decision: Ransom,
  2026-12-11; `tests/test_dependabot_merge.py`,
  `tests/test_inspect_ai_fork_sync.py`). Neither holds `id-token: write`.
- Each mints its token with `actions/create-github-app-token`, pinned at a
  release whose [inputs](https://raw.githubusercontent.com/actions/create-github-app-token/v3.4.0/action.yml)
  require `private-key`, from its App ID variable
  (`DEPENDABOT_MERGER_APP_ID`, `SYNC_APP_ID`) and key secret. Both set
  `owner: meridianlabs-ai`. The Dependabot job omits `repositories`, so its
  token covers the App's whole installation, with Metadata read, Pull
  requests write and Contents write; the sync job sets `repositories:
  inspect_ai`, with Contents write and Workflows write. The action masks
  the token, and its post-job step tries to revoke it, logging a warning,
  not failing the job, when that fails.
- The action's [OIDC mode](https://github.com/actions/create-github-app-token/releases/tag/v3.5.0): with `client-id` and no
  `private-key`, in a job holding `id-token: write`, it requests an OIDC
  token for audience `https://github.com/login/oauth` and presents it,
  with the client ID, to GitHub's installation lookup and token endpoints
  (the action's `lib/create-oidc-auth.js`). The same narrowing inputs and post-job
  revocation apply. It requires a private App owned by the workflow
  repository's organization.
- GitHub's [workload federation for GitHub
  Apps](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/creating-a-workload-federation-policy-for-a-github-app)
  is a public preview, "subject to change". A policy, set in the App's
  settings, trusts "one workflow file in one repository, running on one
  branch", matched against the OIDC token's `repository`, `ref` and
  `workflow_ref` claims, and the run's `event_name` against the events it
  selects; it can also require other claims, such as `environment`. A
  token must meet every condition of at least one policy; an App may have
  up to 10. The App must be private ("Only on this account"). A policy
  cannot limit the token's permissions: a matching run may request any of
  the installation's.
- `meridian-dependabot-merger` was created as installable "Only on this
  account" ([setup](dependabot-merge.md#creating-the-app)); both Apps are owned by
  `meridianlabs-ai`, the organization that owns this repository. GitHub
  requires an App to keep at least one private key, and App owners can
  add one at any time.

## Design

### One policy per App

An App owner adds exactly one workload federation policy to each App, and
the App has no other. The policy requires, each by exact match:

- `repository`: `meridianlabs-ai/actions`;
- `ref`: `refs/heads/main`;
- `workflow_ref`: the job's top-level workflow file on `main`,
  `meridianlabs-ai/actions/.github/workflows/<file>@refs/heads/main`, where
  `<file>` is `dependabot-merge.yml` or `inspect-ai-fork-sync.yml`;
- `event_name`: `schedule` or `workflow_dispatch`, the jobs' only triggers.

This follows the `AGENTS.md` rule that an OIDC trust pins its own workflow
file, and pins no environment: the policy's branch and workflow pins are
the gate an environment gave (decisions: Ransom, 2026-12-29, from the PR
review). Renaming or moving either workflow file needs a policy change: runs under
the old name match until the policy changes, and after it they fail, a
re-run of an old revision included; a fresh run under the new name
matches.

### The jobs

Only the minting jobs, `merge` and `sync`, get job-level permissions:
`contents: read` and `id-token: write`. The workflow-level `contents: read`
stays, so any other job, such as the fork sync's `notify`, gets no OIDC
access. Each mint step keeps `actions/create-github-app-token`, pinned at a
release with OIDC mode, and its `owner`, `repositories` and `permission-*`
inputs as today, so each token keeps its scope and permissions; it drops
`private-key` and `app-id` and takes `client-id` as a literal in the
workflow file. A client ID is not secret, and as a literal it changes
only through `main`, not through a repository variable that people
without `main` access can edit. Both jobs drop `environment`, and the
environments are deleted with the keys they hold. `merge` gains the
job-level repository and `refs/heads/main` condition that `sync` already
has, as a check against accidental dispatches on other refs. It is not an
exact gate: GitHub's expressions compare strings ignoring case, and a
dispatch runs the workflow as it is on the chosen ref, so only revisions
that carry the condition apply it. A run that passes it, or runs a
revision without it, can start a runner with OIDC access, but cannot
mint: the App's policy, which matches `refs/heads/main` exactly, is the
gate. Step order, the action's post-job revocation and
the rest of each job are unchanged.

Guarantees:

- **No key in the job.** Nothing in either job holds or asks for an App
  private key; the only credential it presents to authenticate as the App
  is its own OIDC token.
- **Same token as today.** Same App, installation, repositories and
  permissions as the step it replaces, masked and revoked as today. GitHub
  fixes an installation token's lifetime at one hour, and only a
  successful `DELETE /installation/token` ends it early; cancellation can
  interrupt the post-job step that attempts it. Unless revocation is
  confirmed, the token is treated as valid until its hour is up.
- **Minting fails closed, with no fallback.** A minting job that runs and
  does not meet every condition of the App's policy gets no token, and
  fails; nothing falls back to a key or another identity.

## Compatibility and migration

The two jobs' permissions and mint inputs change, and their environments
are deleted; their triggers and what a successful run does do not. Neither job is
reusable, so no caller workflow needs updating. Both jobs now depend on
GitHub's workload federation preview (see Security, "Preview"). The
repository's rules, tests and docs that name the key, the App ID variable
or the mint inputs change with the code, as listed in rollout step 2.

## Security

- **Custody.** After rollout each App holds one private key, generated with
  its PEM discarded unread because GitHub requires the App to keep one.
  Nothing uses it. An App owner can still add a key or a policy at any
  time, outside this design.
- **Who can mint.** Every step of `merge` or `sync`, checkout included, can
  mint for its App when the job runs its own workflow file from `main` on a
  schedule or dispatch, since GitHub grants OIDC
  access to the whole job; the fork sync's `notify` job cannot. A re-run of
  such a run matches too, since a re-run keeps its commit, ref and event.
  So anyone who can change `main` here can mint a token, as today, and
  `main`'s ruleset remains the real gate. Anyone who can
  change the App's credentials or federation policies, its owners,
  organization owners and any delegated App managers, can mint by adding a
  key or a policy, as they can add a key today.
- **What a minted token can do.** The policy cannot limit permissions: a
  matching run can request any of the App's permissions on any repository
  of its installation. The mint inputs limit what the jobs ask for, not
  what a matching run could.
- **Preview.** Federation is a public preview, and its matching is
  subject to change. The risk accepted is an outage: if GitHub withdraws
  federation or the action's OIDC mode, or a change makes it reject the
  jobs' exchanges, the affected job stops until this design changes, with
  no key to fall back to (decision: Ransom, 2026-12-29).
- <a name="containment"></a>**Containment.** These steps close the vulnerability for the affected
  App, the merger or the sync App. All start at once, and none waits for
  another, for affected runs to stop or for the jobs to run again. Other
  credentials an affected run could reach, such as another App's token
  through the job's OIDC access where that App trusts it, need their own
  containment.
  - Cancel every running and queued attempt of the affected workflow and
    confirm that each has stopped. Cancelling does not confirm that a
    token the attempt held was revoked; see the last step.
  - Delete every workload federation policy on the affected App, not only
    the one this design adds, and confirm none remain: GitHub accepts a
    match against any of an App's policies, and an App manager may have
    added another. Once the deletions take effect, no OIDC token, one an
    affected run already fetched included, matches a policy of the App.
    GitHub does not document how soon a deletion takes effect; the last
    step covers the gap.
  - Retire every key the App holds, in case one was copied: generate a new
    key and discard its PEM unread, then delete every other key as soon as
    GitHub lists it. GitHub then accepts no JWT signed with a retired key.
  - Have an owner of `meridianlabs-ai`, the organization both Apps are
    installed on, suspend each affected installation in the organization's
    settings, while responders revoke each exposed installation token
    whose value they hold. Only the party that suspended an installation
    can lift the suspension, so the hold does not depend on the App's
    identity.
- **Restoring.** The owners decide when (decision: Ransom, 2026-12-16).
  Restoring keeps these rules; how its work is ordered and checked belongs
  to a runbook written with the implementation.
  - Signing returns under a new workflow file path that has never existed
    on `main`, which the new policy pins (decision: Ransom, 2026-12-29). A re-run keeps its original file,
    and a revision cannot choose the path its workflow runs from, so no
    earlier run, re-run or OIDC token matches the new policy. The commit
    that adds the file at the new path contains the fix, and updates
    everything that names the old path: the tests and checks that name
    it, the `push.paths` filter in `tests.yml`, and the documentation.
  - The owners lift the installation's suspension only once both hold:
    every superseded policy, a failed or abandoned restore's included, has
    stopped authorizing mints, and every installation token that any
    superseded policy or retired key could have issued has expired or been
    revoked; and at least one hour has passed since the deletion of the
    last key or policy that could have minted took effect, not since it
    was requested. That hour is a minimum, not proof of expiry: GitHub
    starts a token's hour when it issues the token and does not say that
    an exchange already accepted when a deletion takes effect is refused,
    so a token may have been issued later. The expiry or revocation
    condition stands on its own, and while either condition is uncertain
    the hold stays. A failed or abandoned restore keeps the
    suspension, or reinstates it at once, and deletes its policy.
- **What outlives a cutoff.** An installation token already issued lasts
  until it is revoked or its hour is up; while its installation is
  suspended the App cannot access the organization's resources, which
  covers the tokens nobody can revoke. A GitHub OIDC token already fetched
  lasts until its own expiry but stops matching the old policy when its
  deletion takes effect, and never matches the new one, which names
  another workflow file. A JWT signed with a copied key is accepted at most
  until its `exp`, which GitHub allows at most ten minutes ahead, and no
  longer once the key's retirement takes effect.
- **Untrusted input.** None reaches new code: the change is literal
  inputs to a first-party action, in a workflow file on `main`.
- **`id-token: write`.** Both jobs run only first-party code, so they keep
  the `AGENTS.md` rule that a job running untrusted code never holds it.
  Where the Claude GitHub App is installed, such a job could exchange its
  OIDC token for that App's token ([`THREAT_MODEL.md`](../THREAT_MODEL.md));
  these two join the list there.

## Test environment

None.

## Implementation and rollout

Dependabot merge first, then the fork sync.

1. **GitHub.** An App owner confirms the App is installable "Only on this
   account", lists its keys by fingerprint with what uses each (the key in
   the job's environment secret is kept as the rollback key through step
   2, and any backup of it) and adds the policy above. Keep the
   environment main-only while it holds the rollback key.
2. **Code.** Change the job's workflow and its tests: OIDC mode at a
   release that has it, a literal `client-id`, `id-token: write`, the
   job's repository and `main` condition, and no `environment`; the
   job's tests that bind it to a main-only environment
   (`tests/test_dependabot_merge.py`, `tests/test_inspect_ai_fork_sync.py`)
   change with it. Update what names the key, the environment, the App ID
   variable or the mint inputs: `AGENTS.md`, its rules
   on where the job's key lives and which jobs hold `id-token: write`;
   `THREAT_MODEL.md`, the job's key guarantees, its trust boundaries (the
   policy, not an environment, pins `main`) and the list of
   jobs holding `id-token: write`; `README.md`, whose fork sync
   entry names its environment, key secret and App ID; and the job's design doc. Since
   deleting a key no longer stops minting, every place that says to
   delete the key to revoke access links to Containment here instead:
   the revocation advice in `design/dependabot-merge.md`, a link beside
   the credential description in `design/inspect-ai-fork.md`, and in
   `THREAT_MODEL.md` the fork's cutoff explanation and the list of jobs
   holding `id-token: write`. Merge,
   and dispatch the workflow on `main` once: the minting job must run, not
   be skipped by a guard, mint through federation and finish successfully
   using that token (a run with nothing to change suffices). That first
   mint checks the policy for a dispatch: a mismatch fails closed, the
   action prints the token's claims, and the policy is corrected before
   step 3. A dispatch checks only one event and any one policy, so an
   owner also confirms before step 3 that the App has exactly one saved
   policy and that it requires every condition under "One policy per
   App", both events included. Until step 3
   the old key still works, so the change can be reverted, deleting the
   policy, unless an incident has retired the key.
3. **Retire the old key.** Delete the job's environment, with the key
   secret and App ID variable it holds, generate a new key and discard its PEM unread,
   delete every other key in the App's settings once nothing listed in
   step 1 still uses it, and delete every copy of their PEMs (the
   1Password backup included). The App's settings then list one key whose
   PEM nobody holds. A re-run of a run from before the change uses its
   original workflow file; if it reaches the mint step, that step reads
   the deleted secret and App ID variable, the action refuses to mint
   with those inputs empty, and the job fails. A re-run of a job that
   references the deleted environment can make GitHub recreate it, empty
   and with no branch rule; it holds nothing, gates nothing, and an owner
   deletes it again. Start a fresh run on `main`
   instead.

## Not this design

- The Release Please App key (`RELEASE_PLEASE_APP_PRIVATE_KEY`, an org
  secret) used by the reusable release workflows in callers' repositories.
  A policy cannot trust a reusable workflow for all its callers, so it
  would need a policy per calling workflow, beyond the App's limit of 10.
- Requiring an approval nobody can bypass on `main` here.
