# Dependabot merge job

Status: accepted (Eric, 2026-11-10). The job moved here from
meridianlabs-ai/agents, and runs live here.

## Goal

Routine Dependabot version and security updates across Meridian repos merge
without a person, once the repo's required CI checks pass. One scheduled job
in this repo does it for every participating repo, so no repo needs its own
workflow file or config to take part. A bump merges only when the merge policy allows
it and the required checks pass. Anything else stays open for a person.

Out of scope: GitHub Actions bumps (see [Identity](#identity-and-credentials))
and inspect_ai on UKGovernmentBEIS.

## How it fits together

```mermaid
flowchart LR
    D[Dependabot<br/><i>opens update PRs</i>]
    subgraph actions [actions repo]
        J[Scheduled job<br/><i>hourly, holds the App key</i>]
    end
    T[GitHub token exchange<br/><i>JWT in, 1-hour token out</i>]
    subgraph repo [Each participating repo]
        PR[Dependabot PR<br/><i>approved by the App</i>]
        CI[Required CI checks]
        M[The PR merges<br/><i>only when every check passes</i>]
    end
    J <-->|1 · get a token| T
    D -->|opens PRs| PR
    J -->|2 · once the checks pass:<br/>approve, then merge| PR
    PR --> CI --> M
```

The job approves and merges a PR only once the repo's required checks have
passed. If they are still running, it leaves the PR for a later run, so an
eligible PR merges on the first hourly run after its checks pass. The job
does not use GitHub's auto-merge: GitHub would merge later, after the job's
last look at the PR's base (decision: Ransom, 2026-12-11). If a check never
passes, the PR stays open for a person. The job never updates a branch.

## Each run

```mermaid
flowchart TD
    A[Get a 1-hour token for the App] --> B[For each installed repo:<br/>read its rules and settings]
    B --> S{Repo meets the<br/>participation rules?}
    S -- no --> SK[Skip the repo]
    S -- yes --> P[For each open PR<br/>dependabot opened]
    P --> R{Only Dependabot pushed,<br/>merge brings in only<br/>Dependabot's commit,<br/>no no-auto-merge label?}
    R -- no --> L[Leave it]
    R -- yes --> Q{Policy allows every<br/>package in the PR?}
    Q -- no --> L
    Q -- yes --> C{Required checks<br/>all passed?}
    C -- no --> L2[Leave it for a later run]
    C -- yes --> AP[Approve at the head commit,<br/>unless already approved there]
    AP --> MG[Squash-merge, pinned to the head]
```

**Participation rules.** On every run the job reads each repo's default
branch rules and settings, and skips the whole repo when any of these holds:

- No required status checks. Without them a PR could merge the moment it
  opens, before CI has run.
- No required approval.
- The approval rule neither dismisses stale approvals nor requires approval
  of the most recent push. Otherwise the App's approval would still count
  after someone else pushed.
- Branches must be up to date before merging, or the branch has a merge
  queue. The job never updates a branch or adds a PR to a queue, so a merge
  would fail after the approval. Like the approval rule, the job sees these
  only in a ruleset, not in classic branch protection.
- Squash merging is off, so a merge would fail after the approval.
- No rule blocks non-fast-forward updates to the default branch. The PR
  rules below rely on the default branch only moving forward. The job
  checks only that the rule exists, not who may bypass it. Enrolling a repo
  assumes the rule's bypass list names only actors who may already bypass
  the approval rule; in inspect_flow and inspect_swarm it names only
  organization admins.

Code-owner review over a manifest or lockfile also blocks the merge, but the
job does not check it: inspect_scout requires code-owner review for its
CHANGELOG and release manifest, and telling those apart from dependency files
would mean matching CODEOWNERS patterns. It stays a Rollout preparation step.
A PR it blocks waits for a person, and each run logs a failing merge call
(see below).

**PR rules.** A PR is left alone when:

- Anyone but `dependabot[bot]` pushed to its branch, by GitHub's record of
  pushes to the branch. Who a commit is credited to is not enough, because
  someone with write access can push a commit credited to Dependabot.
- It does not target the default branch.
- The merge into the default branch would bring in anything but
  Dependabot's commit: by GitHub's comparison of the default branch with the
  head, the head must be exactly one commit ahead, that commit must be the
  head Dependabot's push produced, and it must have one parent. Only the
  head is shown to be Dependabot's, by the push that produced it; an earlier
  commit has only its message, which anyone can write. A default branch that
  has moved on since Dependabot built the PR still qualifies.

  So a retargeted PR is judged by what its merge brings in. A person with
  write access cannot merge alone, and the App's approval is the one they
  lack (decision: Ransom, 2026-12-11). A PR retargeted onto the default
  branch from a branch with commits the default branch lacks is left for a
  person. A PR GitHub retargeted to the default branch after its first base
  merged there qualifies when the commit's parent is in the default
  branch's history, as after a merge commit, and merges if it passes the
  other rules. After a squash or rebase merge the parent is not, so the
  merge would bring in more than Dependabot's commit and the PR is left for
  a person. The rule holds because the default branch only moves forward,
  so the commit's parent stays on it: the job skips a repo without a
  non-fast-forward rule. Rewinding the branch takes an actor on that rule's
  bypass list, who can bypass the approval rule too, so it is outside what
  the job defends. If the PR's diff changes after the App approved it,
  GitHub dismisses that approval as stale, under the rule every
  participating repo must have.

  One gap remains. GitHub's approve call pins the head, not the base. A
  person who retargets the PR onto another protected branch in the seconds
  between the job's read and its approval could have that approval count
  there. The merge would then bring default-branch commits, which are
  trusted, into that branch along with Dependabot's.
- It closed while the job worked through earlier PRs, for example when
  Dependabot superseded it.
- It carries the `no-auto-merge` label.
- The merge policy doesn't allow every package it updates.
- Its required checks have not all passed yet. A later run looks again.

Running the job twice does no harm. For a PR the App has already approved at
its current head, the next run tries the merge again without approving again,
so a merge call that failed after the approval is retried every hour. A repo
rule the job does not check then shows as a failing call in each run's log.
If a later push cancels the approval, for example when Dependabot rebases the
PR after another bump merges, the next run approves it again once the checks
on the new head pass.

## Identity and credentials

The job acts as a GitHub App, `meridian-dependabot-merger`, not as a person
and not as Marvin. If its key leaks, the damage stays within this one job, on
the installed repos only.

| App permission | Level | Why it's needed |
| --- | --- | --- |
| Metadata | Read | Required by GitHub for every App |
| Pull requests | Write | List Dependabot PRs, approve them and merge them |
| Contents | Write | Needed for a merge to write to the default branch |
| Workflows | None | See below |

GitHub won't merge a PR that changes `.github/workflows/` without Workflows:
write. That permission is the riskiest one: a stolen token could change
workflow files, and workflows can read a repo's secrets. So the App doesn't
have it. A GitHub Actions bump can also change only a composite action's
`action.yml`, which needs no Workflows permission, so the policy also leaves
out `github_actions`. People merge GitHub Actions bumps by hand. Most repos batch those into one PR a week.

The check-run and commit-status reads work without Checks or Commit statuses
permissions only because every participating repo is public. A private repo
needs both, read-only.

**Approvals.** Every Meridian repo requires 1 approval, with the Meridian team
on the ruleset's bypass list. The App is on no bypass list, because a bypass
skips every rule in the ruleset, required checks included. Instead the job
approves each PR that passes its rules, and that approval meets the 1-approval
rule. So the App's token can approve PRs: anyone holding it could approve and
merge a branch they pushed, as long as its required checks pass. That is the
main reason the key is restricted to `main`. Files with a code owner still
wait for that person, because the App's approval doesn't count as a code
owner's.

**Tokens.** Each run exchanges the App's private key for an installation
token, in the step just before the one that uses it. The token lasts one hour, covers only the installed
repos, and carries only the permissions above.

**The key.** The private key is the secret `DEPENDABOT_MERGER_PRIVATE_KEY` in
this repo's `dependabot-merger` environment, which only the `main` branch can
use, so a workflow on any other branch can't read it. The App ID is the
environment variable `DEPENDABOT_MERGER_APP_ID`. To revoke the job's access,
delete the App's private key or uninstall the App.

**What runs with the key.** Only first-party code: `actions/checkout`,
`actions/create-github-app-token`, and the script on the runner's own Python
with the standard library, run with `-I -S` so no site package or `.pth`
startup hook loads. No setup action, package install or cache, so no
third-party code ever runs where it could read the key or the token
(decision: Ransom, 2026-12-11). The token action stays because the standard
library cannot sign the App's JWT. The script reads the policy as JSON, and
reads Dependabot's `updated-dependencies` block line by line in the shape
Dependabot writes, without a YAML parser.

**Never install the App on actions.** Its token could then change the job's
own code here.

### Creating the App

A Meridian org owner does this once:

1. Create the App at
   `https://github.com/organizations/meridianlabs-ai/settings/apps/new`:
   name `meridian-dependabot-merger`, homepage
   `https://github.com/meridianlabs-ai/actions`, webhook **Active** unchecked,
   the repository permissions in the table above and nothing else,
   installable **Only on this account**.
2. Note the App ID, and generate a private key.
3. Install the App on the participating repos only, with **Only select
   repositories**.
4. In actions, create the environment `dependabot-merger`, limit its
   deployment branches to `main`, and add the secret and variable named under
   [The key](#identity-and-credentials).
5. Delete the local `.pem`. A backup copy goes in 1Password, never in Slack
   or email.
6. Don't add the App to any ruleset's bypass list.

## Merge policy

The policy file, `.github/dependabot-merge-policy.json`, sets which bump types
may merge for each dependency type (`allow`), and lists packages that always
wait for a person, whatever the bump (`always_ask`):

```json
{
  "allow": {
    "uv": ["patch", "minor", "major"],
    "pip": ["patch", "minor", "major"],
    "npm_and_yarn": ["patch", "minor", "major"]
  },
  "always_ask": []
}
```

A dependency type left out of `allow` never merges on its own;
`github_actions` waits for a person until the App has Workflows: write.
Every bump type merges for Python and npm. To make major bumps wait for a
person in every repo, change `["patch", "minor", "major"]` to `["patch", "minor"]`. To
hold back one package, add its name to `always_ask`. Python names compare
without their extras on both sides, so `setuptools-scm` holds
`setuptools-scm[toml]`, and `pyjwt[crypto]` holds `pyjwt` and `pyjwt[cli]`.

**How the job reads a PR.** The dependency type comes from Dependabot's branch
name, such as `dependabot/uv/...`. The bump type comes from the
`updated-dependencies` block in the message of Dependabot's commit, such as
`update-type: version-update:semver-minor`, the same places the
`dependabot/fetch-metadata` action reads. A block in any other shape is not
read, and the PR waits for a person. A grouped PR merges only if every
package in it is allowed.

Dependabot leaves `update-type` out of a security update's entries, and
out of some entries of ordinary groups. An entry without it needs no bump
type where its dependency type allows all three and its `dependency-version`
is a stable release number, such as `8.23.4`, once the cooldown below has
passed. Elsewhere it waits for a person, as do a bump
between commit SHAs, whose version is a SHA, a pre-release such as `0.66b3`,
which Dependabot also writes with no `update-type`, and an `update-type` the
job does not know.

`always_ask` and the bump limits apply only to the packages Dependabot names
in that block, not to other packages a lockfile update moves along with them.
For example, inspect_scout PR 822 named only pandas, pydantic and
arize-phoenix-client, and its `uv.lock` change also moved pydantic-core.

**Opting a PR out.** `no-auto-merge` is an ordinary repo label; GitHub has no
built-in equivalent. The job creates it in each repo it serves. To stop a
Dependabot PR merging on its own, for example before a release or when the
new version is known to break something:

1. Add the `no-auto-merge` label. Every later run skips the PR. The label
   only stops the job: if auto-merge is on, also turn it off on the PR.
2. To hand the PR back, remove the label. The next hourly run picks it up.

Closing the PR, or commenting `@dependabot ignore this version`, also works
and needs no label.

**Cooldown.** Each repo's `dependabot.yml` sets a `cooldown`, so Dependabot
only proposes releases that are some days old. Dependabot's cooldown counts
whole days, so a repo that wants a shorter wait for a fast-moving package
leaves it out of the Dependabot cooldown and enforces the wait elsewhere.
inspect_scout, for example, gives anthropic, google-genai, openai and
inspect-swe a 6-hour cooldown through uv's `exclude-newer-package`. To make
such a package wait for a person instead, add it to `always_ask`.

Security updates skip Dependabot's cooldown, and for npm nothing else
enforces one. The missing `update-type` cannot show why Dependabot opened a
PR, so the job waits on every PR with an entry that lacks it: such a PR merges
only once the push that produced its head is 7 days old. The seven-day wait
applies to any otherwise eligible PR with a missing update-type, including
security updates. Until then each run logs
`missing update-type: 7-day cooldown until <time> UTC`. Everything the head
locks was published before that push, transitive packages included, so it is
then at least 7 days old too, with no registry call and no rule per package
manager.
The push time comes from the branch's activity record, which the job already
trusts for who pushed, never from the commit's date, which its author sets.
A rebase by Dependabot is a new push and starts the wait again. A person can
merge such a PR sooner.

## Rollout

```mermaid
flowchart TD
    P0[0 · Prepare<br/>required checks, 1 approval, up-to-date rule off,<br/>no catch-all CODEOWNERS line. Create and install the App]
    P1[1 · Dry run<br/>the job runs on inspect_scout, logs each decision, changes nothing]
    P2[2 · Pilot<br/>the job goes live on inspect_scout]
    P3[3 · All ready repos<br/>install the App on each repo that meets the participation rules]
    P0 -->|gate: required checks show on an open PR| P1
    P1 -->|gate: a week of logged decisions all match what a person would do| P2
    P2 -->|gate: first merges land with green CI and nothing to undo| P3
```

**Live mode**: the workflow's run step passes `--live`, and the token is
minted with `permission-pull-requests: write` and
`permission-contents: write`. Without `--live` the script writes nothing: it
logs every write it would make.

**Switching from auto-merge.** Before 2026-12-11 the job turned on GitHub's
auto-merge for a PR whose checks were still running. A request it turned on
then stays on, and GitHub can finish it without the job's checks at merge
time. When the job that merges only after the checks pass goes live, turn
those off once that job is on `main` and no run of the workflow from an
earlier commit is queued or running, since such a run can still turn
auto-merge on. These list the runs not yet finished, with their commits:

```sh
gh run list --repo meridianlabs-ai/actions --workflow dependabot-merge.yml --status queued --json databaseId,headSha
gh run list --repo meridianlabs-ai/actions --workflow dependabot-merge.yml --status in_progress --json databaseId,headSha
```

Then turn the requests off. The listing stops with an error if the search
has more than one page of open Dependabot PRs:

```sh
urls=$(gh api graphql -f query='query{search(query:"org:meridianlabs-ai is:pr is:open author:app/dependabot",type:ISSUE,first:100){issueCount nodes{... on PullRequest{url autoMergeRequest{enabledBy{login}}}}}}' \
  --jq 'if .data.search.issueCount > (.data.search.nodes | length)
        then error("\(.data.search.issueCount) open Dependabot PRs, more than one page: list them by repository instead")
        else .data.search.nodes[] | select(.autoMergeRequest.enabledBy.login == "meridian-dependabot-merger") | .url end') &&
  printf '%s\n' "$urls" | xargs -r -n1 gh pr merge --disable-auto
```

The listing runs first, so a failed listing stops the command with an error
before it changes any PR.

"Require branches to be up to date" must stay off in participating repos, and
the job skips a repo that turns it on in a ruleset. With it on, every merge
puts the other open PRs behind main, and the job would have to update each
one and wait for CI again. That update would also add a commit that isn't
Dependabot's.

## Failure handling

Kept to the minimum on purpose. A PR whose required checks fail stays open,
the job adds no approval to it, and a person sees the red check. A failed PR or repo is
logged as an error and fails the run. The next hourly run is the only retry.
A merge refused because the PR has merge conflicts with the base, for example
after the job merged another PR, is logged as a skip for that PR, not as a
failure; Dependabot rebases it, and a later run merges it. The job matches
gh's whole error output, as the live run logged it. Any other refusal still
fails the run.
There are no alerts or dashboard; add one only when a real failure shows
it's needed.
