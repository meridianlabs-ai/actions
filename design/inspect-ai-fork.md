# The inspect_ai fork

How Meridian's fork of inspect_ai, `meridianlabs-ai/inspect_ai`, is laid
out and kept in sync. This file moved here from the archived
`meridianlabs-ai/agents`.

Meridian cannot add workflows or secrets to `UKGovernmentBEIS/inspect_ai`,
so the upstream sync runs on the fork. A change to inspect_ai itself goes
on a work branch pushed to the fork, with its PR opened upstream. A change
to the sync workflow or its test is a PR into the fork's `meridian` branch,
as meridianlabs-ai/inspect_ai#656 was.

## Branch layout: `main` pristine, `meridian` default

Scheduled workflows run only on the default branch. If the default
branch were a mirror of upstream `main`, adding a workflow to it would
make it diverge from upstream and put Meridian's files into every
branch cut from it. So the fork has two branches:

- `main` is a byte-pristine mirror of upstream `main`. Work branches are
  cut from it, so their diff against it is what upstream sees.
- `meridian` is the default branch: `main` plus the Meridian-only files,
  `.github/workflows/sync-upstream.yml` and its test
  `tests/test_sync_upstream_workflow.py`.

The delta branch is named for who owns it, not for what it holds today.

## Keeping the fork in sync

`sync-upstream.yml`, on `meridian`, runs hourly and on dispatch: it
fast-forwards `main` to upstream `main` and merges upstream into
`meridian`. A conflict fails the run for a person to resolve. The
workflow's header describes its identity and credentials.

Two rulesets guard both branches. "Sync branch integrity" blocks deletion
and force-push; "Sync branch updates" also blocks updates, so a PR into the
mirror cannot be merged by accident. Repository admins may bypass both;
the sync's App, `meridian-inspect-sync`, may bypass the second. A third
ruleset, "Protect tags", blocks creating, updating and deleting any tag.
