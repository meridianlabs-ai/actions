# The inspect_ai fork

How Meridian's fork of inspect_ai, `meridianlabs-ai/inspect_ai`, is laid
out and kept in sync. This file moved here from the archived
`meridianlabs-ai/agents`.

A change to inspect_ai itself goes on a work branch pushed to the fork,
with its PR opened upstream in `UKGovernmentBEIS/inspect_ai`. Meridian
cannot add workflows or secrets upstream, and any file added to the fork
would make it diverge from upstream, so the sync runs in this repository.
A change to the sync workflow or its test is a PR here.

## Branch layout: `main` only

The fork has one long-lived branch, `main`, its default branch. It is a
byte-pristine mirror of upstream `main` and carries no Meridian files.
Work branches are cut from it, so their diff against it is what upstream
sees.

## Keeping the fork in sync

`.github/workflows/inspect-ai-fork-sync.yml` in this repository runs
hourly and on dispatch, from `main` here only. It fast-forwards the fork's
`main` to upstream `main` and never merges or forces; if the fork's `main`
has a commit upstream lacks, the run fails and posts to Slack. Its test is
`tests/test_inspect_ai_fork_sync.py`. The workflow's header describes its
identity and credentials: the GitHub App `meridian-inspect-sync`,
installed only on the fork, with its key in this repository's
`inspect-ai-fork-sync` environment.

Two rulesets on the fork guard `main`. "Sync branch integrity" blocks
deletion and force-push; "Sync branch updates" also blocks updates, so a
PR into the mirror cannot be merged by accident. The sync App is the only
bypass actor of both. A third ruleset, "Protect tags", blocks creating,
updating and deleting any tag.
