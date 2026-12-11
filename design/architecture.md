# Architecture

How agent work runs at Meridian, and two pieces of Meridian's GitHub setup
that the rest of the org relies on: the inspect_ai fork and the Claude
GitHub App. This file moved here from the archived
`meridianlabs-ai/agents`.

## Agent work

Agent work runs from maintainers' workstations, not from GitHub Actions
(decision: Ransom, 2026-12-01).

## The inspect_ai fork

Meridian cannot add workflows or secrets to `UKGovernmentBEIS/inspect_ai`,
so its automation runs on the fork, `meridianlabs-ai/inspect_ai`. Work
branches are pushed to the fork, and their PRs are opened upstream.

### Branch layout: `main` pristine, `meridian` default

Event and scheduled workflows fire only from the default branch. If the
default branch were a mirror of upstream `main`, adding workflows to it
would make it diverge from upstream and put Meridian's files into every
branch cut from it. So the fork has two branches:

- `main` is a byte-pristine mirror of upstream `main`. Work branches are
  cut from it, so their diff against it is what upstream sees.
- `meridian` is the default branch: `main` plus the Meridian-only
  workflows.

The delta branch is named for who owns it, not for what it holds today.

### Keeping the fork in sync

`sync-upstream.yml`, on `meridian`, runs hourly and on dispatch: it
fast-forwards `main` to upstream `main` and merges upstream into
`meridian`. A conflict fails the run for a person to resolve. The
workflow's header describes its identity and credentials.

Two rulesets guard both branches. "Sync branch integrity" blocks deletion
and force-push; "Sync branch updates" also blocks updates, so a PR into the
mirror cannot be merged by accident. Repository admins may bypass both;
the sync's App may bypass the second.

## The Claude GitHub App

Claude Security's hosted scanner needs the Claude GitHub App to read a
repository, so the App is installed only on the repositories Claude
Security scans (decision: Ransom, 2026-10-05). It is no longer suspended
between scans (decision: Ransom, 2026-12-01).

The rule for the Claude GitHub App is in
[`THREAT_MODEL.md`](../THREAT_MODEL.md), under "Trust boundaries specific
to this repo": the App is trusted nowhere, and a job that runs untrusted
code never holds `id-token: write`.
