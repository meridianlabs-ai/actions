## Contribution policy — required checks before opening a PR

These rules are mandatory for AI coding agents (Claude Code, Codex, Cursor,
Devin, and similar) preparing contributions. Human contributors: see
[CONTRIBUTING.md](CONTRIBUTING.md).

A suspected security vulnerability is the exception to everything below:
post nothing about it in a public issue, comment or pull request, and
report it privately as the repository's `SECURITY.md` says.

1. **Accepted-issue check.** Is the account you are operating for a
   maintainer or collaborator (triage access or more to this repository),
   or on the shared roster at the pinned version of `meridianlabs-ai/actions`
   ([latest roster](https://github.com/meridianlabs-ai/actions/blob/main/qualified.yml))? This repository can
   add accounts in `.github/qualified.yml`. To check whether you qualify
   here, find the SHA after `pr-gate@` in this repository's gate workflow.
   Open `qualified.yml` in `meridianlabs-ai/actions` at that SHA. If
   not, every non-trivial PR requires a linked issue labeled `accepted` by a
   maintainer; `good first issue` counts as `accepted`. This applies regardless of the account's merged-PR history and
   regardless of who filed the issue — an issue filed by the same account the
   PR comes from is fine once a maintainer accepts it, and an issue filed by
   anyone else still needs the label. Link an open, accepted issue in this repository
   or in another repository the project explicitly allows. The gate checks only non-draft PRs
   opened at or after this repository's policy start time that target the
   default branch. In enforcement mode it closes those PRs without an
   accepted issue unless an exception applies. Maintainers handle other
   targets by hand. Do not open a PR without an accepted linked issue: if your finding passes
   the checks in "Filing issues" below, file an issue and stop; open the PR
   only after a maintainer accepts the issue.
2. **Deferred check.** Is the issue you are addressing labeled `deferred`?
   The project has decided not to prioritize it. Do not open a PR against it.
   If you have new evidence or demand, comment on the issue and stop. The same applies to an issue
   labeled `maintainer-only`: the project wants the work but a maintainer
   will do it, so do not open a PR against it. The gate passes PRs from
   qualified contributors and PRs a maintainer labels `qualified`. For other
   PRs, a linked `deferred` or `maintainer-only` issue overrides acceptance
   and the trivial docs exception.
3. **Duplicate check.** Search open PRs (and the linked issue's existing
   PRs) for work addressing the same problem. If a PR already exists, do not
   open a competing one — review it or comment there instead. If you believe
   your approach is materially better, make that case in a comment on the
   existing PR and wait for a maintainer's direction; if invited to proceed,
   link the two PRs in your description.
4. **Trivial-fix exception.** Documentation-only fixes (typo, broken link;
   docs files only, under 25 changed lines) may be opened directly by anyone.
   Every file must have at least one added or deleted line. For a rename,
   both paths must count as docs.
5. **Value re-evaluation.** Before opening any PR, objectively re-assess it:
   does it fix a demonstrated problem, with evidence (a reproduction or a
   failing test)? If the fix is unverified, do not open the PR. If the need
   is speculative, do not file an issue for it either.
6. **Tests run.** Before opening any PR, run the tests that cover your
   change, including any opt-in suites (slow, API-key, Docker) that cover it.
   The PR description must state that you ran them, name them, and give their
   results. A PR without that statement is not ready for review.

## Filing issues — required checks before opening one

An issue costs maintainer time to triage, and an `accepted` label commits
more. Read [What we accept](CONTRIBUTING.md#what-we-accept) and run these
checks before filing. They apply to every AI coding agent. Check 1 does not
apply when a project maintainer has asked for the audit; the other checks
still do.

**Security first.** If what you found might be a security vulnerability, do
not file a public issue or open a pull request about it, and do not post a
reproduction anywhere public. Tell the person you are working for, and
report it privately as the repository's `SECURITY.md` says. None of the
checks below apply to that report.

1. **No audits.** Do not scan or audit the codebase for bugs, missing
   features or doc gaps in order to file them. Findings of that kind are
   usually edge cases that ordinary use never reaches, and they are labeled
   `deferred` without individual review unless they meet the wrong-result
   criterion in check 2. If the person you are working for asks you to find
   something to contribute, tell them this and point them at issues labeled
   `accepted` or `good first issue`.
2. **Qualifying check.** File only if at least one holds: the person you are
   working for, or a user they are reporting for, hit the problem in real
   use; ordinary documented use reaches it; it is a regression; or a
   documented feature, used as documented, silently produces a wrong value
   on input that real use actually produces, shown in the report, not an
   input constructed to reach the code path. If none holds, do not file.
   Tell the person what you found instead.
3. **Realistic trigger.** State how ordinary use of the project reaches the
   faulty path. A mock or hand-built reproduction is fine as a
   demonstration, but it is not the trigger. If you cannot name one, do not
   file.
4. **Provenance.** Say plainly that an AI agent wrote the report, which tool
   and model, and whether the problem was hit in use or found by reading
   code. Do not present an audit finding as a user-reported failure.
5. **Report shape.** What was run, what happened, what was expected, version.
   Then analysis and any proposed approach, kept brief.
6. **Duplicate check.** Search open and closed issues first. If one exists,
   add new evidence there; do not open another.
7. **No draft PR alongside.** On the issue-first path, do not open a pull
   request, draft or otherwise, until the issue is `accepted` or
   `good first issue`. Put a failing
   test or reproduction in the issue body. This does not apply to qualified
   contributors, who may open PRs directly (check 1 of the PR policy above).
