## How contributions work

**Security first:** a suspected vulnerability is the exception to
everything below. Do not describe it in a public issue, comment or pull
request; report it privately as [SECURITY.md](SECURITY.md) says.

There are two paths:

- **Qualified contributors**: maintainers and collaborators (anyone with
  triage access or more to this repository) and accounts on the shared
  roster at the pinned version of `meridianlabs-ai/actions`
  ([latest roster](https://github.com/meridianlabs-ai/actions/blob/main/qualified.yml)) may open PRs directly. This repository
  can add accounts in `.github/qualified.yml`. To check whether you
  qualify here, find the SHA after `pr-gate@` in this repository's gate
  workflow. Open `qualified.yml` in `meridianlabs-ai/actions` at that SHA.

- **Everyone else**: Start from an open issue a maintainer has labeled `accepted`
  before writing code, and reference it from your PR (`Fixes #NNN`).
  `good first issue` counts as `accepted`. This
  applies regardless of your contribution history here, and regardless of
  who filed the issue — what matters is that a maintainer has accepted it.
  Link an open, accepted issue in this repository or in another repository
  the project explicitly allows. In enforcement mode, PRs that aren't
  linked to one are closed automatically, with a comment explaining the way
  forward. During a dry run, the gate only adds the `gate-dry-run` label to
  PRs it would close, and takes it off a PR that passes again. The gate
  counts open issues and issues closed as completed since the PR opened. A
  `deferred` or `maintainer-only` label on an issue closed since then still
  counts, whatever the reason it was closed. It ignores
  issues closed before the PR opened, including their `deferred` and
  `maintainer-only` labels. Once a
  linked issue is accepted and none is deferred or maintainer-only, comment
  on the PR asking a maintainer to reopen it. The gate will check it again.
  **Exception:** trivial documentation fixes (typos, broken links — docs
  files only, under 25 changed lines) are welcome directly. Every file
  must have at least one added or deleted line. For a rename, both paths
  must count as docs. The gate
  checks a PR again whenever it is pushed to or edited, and once a day. It checks PRs into
  the default branch only, because GitHub ignores `Fixes #NNN` on any other
  target; a maintainer handles the rest by hand.

On the issue-first path, please don't open a pull request, draft or
otherwise, until its issue is `accepted`. A draft isn't checked by the gate,
but it still appears in everyone's queue, and work on an issue we go on to
defer is wasted effort for you. If you want to show a failing test or a
reproduction, put it in the issue.

The gate checks PRs opened at or after this repository's policy start time.
Stale warnings and closure for inactivity apply only to PRs opened after that
time. Maintainers handle older PRs by hand.

After 60 days of inactivity, a non-draft PR gets a warning. If there's no
further activity for 7 days, it closes; to pick it up again, comment on it
and ask a maintainer to reopen it. And
whatever your path, check for an existing open PR
addressing the same problem before opening yours: duplicates are closed in favor of the earlier
PR unless a maintainer has asked for an alternative.

Every PR must state that you ran the tests that cover your change, including
any opt-in suites (slow, API-key, Docker) that cover it, name them, and give
their results. A PR without that statement is not ready for review.

Issues a maintainer has labeled `deferred` are decisions not to prioritize
that work right now. Comment on a deferred issue with new evidence or
demand if you think it should be revisited.

Issues labeled `maintainer-only` are work we want done but have reserved for
a maintainer, usually because it touches a design or an area we need to own
directly. Use cases and evidence are still welcome as comments on the issue.

The gate passes PRs from qualified contributors and PRs a maintainer labels
`qualified`. For other PRs, a linked `deferred` or `maintainer-only` issue
overrides acceptance and the trivial docs exception. In enforcement mode,
such a PR is closed automatically, even when it also links an accepted issue.

**Why:** like most open-source projects, we now receive a large volume of
unrequested, often agent-generated PRs. Reviewing a PR is time-consuming;
agreeing on a direction in an issue first is much easier. This policy spends
our review time on work we've agreed we want and spares you writing code we
can't merge.

## What we accept

Accepting an issue commits maintainer time to reviewing a fix, so `accepted`
is a decision that the work is worth doing now, not a confirmation that the
report is correct. We accept issues that meet at least one of these:

- **Someone hit it.** You, or a user you are reporting for, ran into the
  problem while using the project for real work, and it had a consequence: a
  failed run, a wrong result, lost time.
- **It affects typical usage.** The behavior is reached through documented,
  ordinary use, not only through an unusual construction.
- **It is a regression.** It worked in an earlier release and no longer does.
  Tell us the last version that worked.
- **It silently gives a wrong result.** A documented feature, used as
  documented, produces a wrong value without an error, on input that real
  use actually produces. Show that input in the report; an input constructed
  to reach the code path does not count. We take these even when nobody has
  reported hitting one, because a silently wrong result is the failure
  nobody can report. Crashes, hangs and crafted inputs are judged by the
  other criteria.

Reports that are technically correct but meet none of these are usually
labeled `deferred`. That covers most findings from reading or scanning the
code: edge cases that need a mock or a hand-built input to trigger,
inconsistencies with no visible effect, and small gaps between the docs and
the code. Findings from reading or scanning the code are labeled `deferred`
without individual review unless they meet the silently-wrong-result
criterion above. Deferred is not rejected. If you later hit the problem in
real use, comment with what happened and we will look again.

### Writing a report we can act on

- **Lead with what you saw.** Put the command you ran, what happened and what
  you expected first. Root-cause analysis and a proposed fix are welcome, but
  after that.
- **Say how you found it.** Tell us whether you hit this while using the
  project or found it by reading or scanning the code, and with which tool.
  The two are weighed differently, and saying so up front saves us asking.
- **Show a realistic trigger.** A reproduction using a mock or a hand-built
  input is fine for demonstrating a bug, but tell us how ordinary use reaches
  the same path. If you can't, expect a deferral.
- **One issue per problem.** Separate reports for separate bugs; don't
  bundle several findings into one issue.
