# The inspect_ai fork

Meridian's fork of inspect_ai, `meridianlabs-ai/inspect_ai`, exists so
Claude Security can scan inspect_ai. The scanner needs the Claude GitHub
App, which Meridian can install only on repositories in its own
organization, so it scans the fork instead of `UKGovernmentBEIS/inspect_ai`.

The fork is a mirror of upstream, so no file may be added to it. Its sync
runs in this repository, and a change to the sync workflow or its test is
a PR here.

## Branch layout: `main` only

This section and the rulesets below describe the fork after its cutover,
which an owner does by hand: until then the fork's default branch is still
`meridian`, which carries the fork's old sync workflow, and admins can
bypass both sync rulesets.

The fork has one long-lived branch, `main`, its default branch. It is a
byte-pristine mirror of upstream `main` and carries no Meridian files.

## Keeping the fork in sync

`.github/workflows/inspect-ai-fork-sync.yml` in this repository runs
hourly and on dispatch, from `main` here only. It fast-forwards the fork's
`main` to upstream `main` and never merges or forces; if the fork's `main`
has a commit upstream lacks, the run fails. When GitHub runs the Slack
job after a failed or cancelled sync (one that hits its time limit can
end as cancelled), it posts to Slack. A cancellation can stop that job
before it starts, and a force-cancel can prevent delivery. Its
test is `tests/test_inspect_ai_fork_sync.py`. The workflow's header
describes its identity and credentials: the GitHub App
`meridian-inspect-sync`, installed only on the fork, with its key in this
repository's `inspect-ai-fork-sync` environment.

After the cutover, two rulesets on the fork guard `main`:

- "Sync branch updates" blocks updates, so a PR into the mirror cannot be
  merged by accident. Its only bypass actor is the sync App.
- "Sync branch integrity" blocks deletion and force-push. It has no bypass
  actors, so GitHub refuses a non-fast-forward update even from the App.

A third ruleset, "Protect tags", blocks creating, updating and deleting
any tag.

The dispatch an owner runs before the cutover checks the environment and
the App, but it runs under the old rulesets and may find nothing to push.
The cutover starts by disabling the fork's own "Sync upstream" workflow
while `meridian` is still the default branch, and waiting until none of
its runs is in progress (or cancelling them and waiting until they have
stopped). Its last step pushes `meridian`, so a run still going when the
branch is deleted could create it again. Only then does the owner change
the default branch and the rulesets and delete `meridian`.

After the cutover, the owner confirms that the first run after a new
upstream commit advances the fork's `main`.
