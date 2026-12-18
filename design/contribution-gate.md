# The contribution gate

UKGovernmentBEIS/inspect_ai asks outside contributors to start from an issue
a maintainer has accepted, closes PRs that don't, and defers issue reports
found by scanning the code. This design brings the same rules to the Meridian
repositories, from one copy held in this repository.

## Why

The Meridian repositories get the same unrequested, often agent-written PRs
and issues that inspect_ai does. In the 90 days to 2026-12-17, people outside
the organization opened 258 PRs and 162 issues across 16 public repositories;
one account opened PRs or issues on 14 of them. Each one costs a maintainer a
read, and most are closed.

Today the rule is written down in two repositories only (inspect_scout and
inspect_sentinel, through `policy/` here), and nothing enforces it anywhere.
The shared text says such PRs "may be closed", and has no rule for issues
found by scanning.

## What inspect_ai has

1. The written rule: outside contributors need a linked issue labeled
   `accepted`; a qualified list of account ids may open PRs directly.
2. "What we accept": the grounds on which an issue is accepted, and the rule
   that findings from reading or scanning the code are labeled `deferred`
   without individual review.
3. A gate (`pr-gate.yml`, `pr_gate.py`) that comments on and closes a PR that
   fails the rule, and re-checks it on every push and edit.
4. A stale closer: a non-draft PR idle for 60 days is warned, and closed 7
   days later.
5. An issue template that asks for what was seen and how it was found.

## Approaches

- **Copy inspect_ai's files into each repository.** Sixteen copies of a
  450-line script, its tests and a qualified list. They drift, and a fix to
  the gate is sixteen PRs. Rejected.
- **Keep the written rule only, and close by hand.** This is what
  inspect_scout has today. It drew 65 outside PRs in 90 days. Rejected.
- **One copy here, a small caller in each repository.** Chosen. It is how
  the repositories already share the policy text, the labels and the title
  lint.

## Design

### Shared text (`policy/`)

`policy/CONTRIBUTING.md` gains, from inspect_ai's CONTRIBUTING.md:

- The gate's behavior: a PR with no accepted issue is closed automatically
  with a comment. Once a linked issue is accepted and none is deferred or
  maintainer-only, comment on the PR asking a maintainer to reopen it. The
  gate will check it again. An outside author often cannot reopen a PR that
  someone else closed (the author of inspect_ai#5280 could not, by CLI or
  API), and accepting an issue starts no run, so the text and the close
  comment send them to a maintainer. The words "may be closed" go.
- The draft rule (don't open a draft before the issue is accepted) and the
  stale rule (60 days, then 7).
- "What we accept" and "Writing a report we can act on", with the
  inspect_ai-only wording made general. The fourth ground, "it silently
  gives a wrong score", becomes "it silently gives a wrong result": a
  documented feature, used as documented, produces a wrong value without an
  error, on input that real use produces.

`policy/AGENTS.md` gains inspect_ai's "Filing issues" checks for agents.

A repository's docs carve-out and anything else particular to it stay
outside the shared text markers, as now.

### The gate (`pr-gate/`)

A composite action holding `pr_gate.py`, ported from inspect_ai with its
tests (`tests/test_pr_gate.py`). The full statement of the rule is the
header of `pr_gate.py`, and `policy/CONTRIBUTING.md` states it for
contributors; this section gives the shape and the reasons. A PR passes if
its author is on the qualified list, is team (below), the PR carries the
`qualified` label, it is a trivial docs fix, or a linked issue is
`accepted`. A linked issue counts while it is open, and after that only if
it was closed since the PR was opened. A closed issue grants acceptance only
if it was closed as completed: closing one as not planned withdraws it,
whether or not the label came off (inspect_ai#6692 kept `accepted` after
such a close, and inspect_ai#6746 kept `good first issue`). Its `deferred`
or `maintainer-only` label vetoes whatever the reason it was closed. An
issue closed before the PR existed
grants nothing and vetoes nothing: an old accepted issue would otherwise
pass whoever links it.

**Paired fixes.** A fix often needs two PRs, one in ts-mono and one in the
repository that pins it, and the first to merge closes the issue both link.
ts-mono#966 and inspect_scout#886 were such a pair for inspect_scout#882:
scout's CI needs ts-mono merged first, then the scout PR is pushed to again
to move its pointer. Counting an issue closed during the PR's life is what
keeps that push from finding the scout PR unlinked. Both PRs link the same
issue; the ts-mono one writes `Fixes meridianlabs-ai/inspect_scout#882`,
which counts because ts-mono names inspect_scout in `accepted-issue-repos`.
The close comment in a repository with named repositories lists them and
shows that form.

That covers a pair opened before either merges. ts-mono's submodule guide
also describes the other order, which inspect_scout#478 followed: merge the
ts-mono PR, then open the parent PR that pins it. By then the issue is
closed, and it was closed before the parent PR existed, so it grants
nothing. Two ways through, both stated in the rollout PRs' repository text:

- open and link both PRs before the first one merges; or
- ask a maintainer to label the later PR `qualified` while it is still a
  draft. This is also the way when the only issue lives in ts-mono, whose
  labels the parent repository does not count.

`good first issue` counts
as `accepted`, as in inspect_ai, both for the repository's own issues and
for those of a repository named in `accepted-issue-repos`: it is a label a
maintainer applies to invite a fix, and the shared text says so. Qualified
PRs pass; for all others, a linked `deferred` issue, then a linked
`maintainer-only` issue, takes precedence over an accepted issue or a
trivial docs fix. `maintainer-only` is the veto inspect_ai added on
2026-12-17 (inspect_ai#7240) for work the project wants but has reserved
for a maintainer; it counts for the repository's own issues and for those of
a named repository, and the shared text carries the rule. PRs opened before
the repository's start date are never touched.

What differs from inspect_ai's copy:

- **Team is a permission lookup.** inspect_ai's copy trusts the event's
  `author_association`, which is fixed when the event is made, so a queued
  or re-run job would still pass someone whose access was removed. This
  gate asks GitHub what the author holds on the repository now
  (`GET /repos/{repo}/collaborators/{user}/permission`) and counts triage,
  write, maintain or admin as team. Read does not count: everyone has it on
  a public repository. The answer is read from the role, the base
  permission or the per-level flags, whichever it carries, and one that
  names no qualifying level and is not a plain read or none stops the run.
  The lookup fails closed. A failed permission lookup stops further writes
  to that PR. Any comment already posted remains. A PR event job stops
  immediately. A daily or manual run continues with the other PRs and
  finishes with an error. The organization's base permission is none, so a
  member with no access to a repository is not team there; they are on the
  shared list or get the `qualified` label. The lookup uses the author's
  login as it is now, not the one in the event, and stops the run if the
  answer is for a different account id: a login can pass to someone else
  after a rename.
- **`qualified` is applied only by a maintainer.** inspect_ai's gate labels
  every qualified-tier pass as a review-priority marker. Here the label
  passes a PR by itself from then on, so a label the gate applied would
  keep exempting an author whose access or listing had ended, which defeats
  the live lookup. The gate never applies it. If a priority marker is
  wanted later, it gets a label of its own that exempts nothing.
- **A partial answer decides nothing.** If a PR links more issues, or an
  issue carries more labels, than one page of 100, the run stops without
  writing: an unread `accepted` or `deferred` could change the verdict
  either way.
- **Only the default branch is gated.** GitHub ignores closing keywords on
  a PR into any other branch, so `Fixes #NNN` on an accepted issue would
  look unlinked and a valid PR would be closed (contributors have targeted
  feature branches in inspect_swe#53 and inspect_petri#6). The gate leaves
  those PRs alone; a maintainer handles them. A PR retargeted to the
  default branch is gated then.
- **A dry run writes only the label.** It applies `gate-dry-run` to a PR it
  would close. In either mode the gate takes the label off a PR that
  carries it and now passes.
- **The gate decides again before every write**, in both modes, including
  between its comment and the close. It fetches the linked issues and their
  labels afresh, in the repository and in any named one, and reads the PR
  again. It writes nothing more if the verdict is no longer the same (a
  maintainer accepted the issue meanwhile, which starts no run of its own),
  if the recheck is incomplete, or if the PR was closed, made a draft,
  pushed to, edited, retargeted or endorsed, or no longer targets the
  default branch.
- **Automation qualifies by account id.** inspect_ai's copy skips every
  author whose login ends in `[bot]`. That is a pass decided by a name,
  and `AGENTS.md` asks that every author check be a lookup that fails
  closed. Here there is no pass for bots as such. The two bots that open
  PRs in these repositories, `dependabot[bot]` (49699333) and
  `meridian-release-bot[bot]` (301467749), are on the shared list by
  account id, and a listed account passes without a permission lookup. Any
  other App's PR is judged like anyone's, which the trial will show.
- **The list must be read whole.** A line of `qualified.yml` the gate does
  not understand stops the run, where inspect_ai's parser skips it: a
  skipped line is a person closed in silence.
- **Settings are inputs.** `dry-run`, `policy-start` (the date the rule
  starts in that repository, checked to be a real UTC date and time),
  `docs-globs` (which files count as docs for
  the trivial carve-out) and `project-name` (for the comment).
- **`accepted-issue-repos`.** Other repositories whose issue labels count
  (`accepted`, `good first issue`, `deferred`, `maintainer-only`), as
  `owner/name`. Empty by default, so only the
  PR's own repository counts, as in inspect_ai. ts-mono sets it to
  `UKGovernmentBEIS/inspect_ai meridianlabs-ai/inspect_scout`, because a
  ts-mono fix often belongs to an issue in one of those. The repositories
  named are ones whose labels our own maintainers apply.
- **The close comment** drops inspect_ai's extension-package door, which
  the other repositories don't have.

The caller is a workflow on `pull_request_target`, the same shape as
inspect_ai's, with a daily `schedule` and `workflow_dispatch` added for the
daily check (below):

```yaml
on:
  pull_request_target:
    types: [opened, reopened, ready_for_review, synchronize, edited]
  schedule:
    - cron: "17 6 * * *"
  workflow_dispatch:
permissions: {}
concurrency:
  group: pr-gate-${{ github.event.pull_request.number || 'daily' }}
  cancel-in-progress: false
jobs:
  gate:
    if: github.event_name != 'pull_request_target' || (github.event.pull_request.draft == false && github.event.pull_request.state == 'open')
    runs-on: ubuntu-latest
    permissions:
      contents: read
      pull-requests: write
      issues: read        # the gate never writes to an issue
    steps:
      - uses: meridianlabs-ai/actions/pr-gate@<full commit SHA> # main
        with:
          dry-run: "true"
          policy-start: "2027-01-05T00:00:00Z"
```

**Security.** `pull_request_target` gives the job a write token, so the job
checks nothing out and runs nothing from the PR. The script reads API data
only, takes the PR's number through `env:` (the author and dates are
read from the API), and never passes the title or body through a
shell. The action is pinned by commit SHA. `THREAT_MODEL.md` gets an entry
for it.

### The qualified list (`qualified.yml`)

One list in this repository, seeded with the 45 account ids in inspect_ai's
`.github/qualified.yml`. The gate reads it from its own commit, and adds the
calling repository's `.github/qualified.yml` if there is one. It reads that
file through the API, from the default branch as it is at that moment, on
every decision, including the one before each write. A checkout would hold
the file as it was when the event was made, so an author a maintainer added
while the run was queued would still be closed. If the file cannot be read
(anything but the file or "not found"), the run stops without further writes.
The daily check reads it the same way. The shared list stays pinned. Starting from
the whole inspect_ai list, not only the people who have contributed to each
repository, is deliberate: the first weeks should not close a real
contributor's PR.

A change to the shared list is a PR here, and reaches a repository when its
pin moves (Dependabot, weekly). In the meantime a maintainer can apply the
`qualified` label to a PR, which passes it on every later run, or add the
id to that repository's own list. Labelling starts no run: for a PR the gate
already closed, the maintainer applies the label first and then reopens it.
A removal from the shared list reaches a repository the same way, when its
pin moves.

The list is not synced with inspect_ai's. A person added there is added
here by hand.

### The stale closer (`stale-prs/`)

A composite action around `actions/stale` with inspect_ai's settings: PRs
only, never issues; drafts exempt; warn at 60 days, close 7 days later. The
one input is `start-date`, so PRs opened at or before it are left to be
handled by hand. The action stops unless it is a real UTC date and time,
because `actions/stale` reads an empty one as no cutoff. The caller runs it
daily.

### Labels (`labels.json`)

Adds `maintainer-only`, `qualified`, `gate-dry-run` and `stale`, so
`sync-labels` creates them.

### Issues

There is no gate for issues. The scanning rule is carried by the written
text, which maintainers cite when they label an issue `deferred`, and by an
issue template (`policy/ISSUE_TEMPLATE.md`, copied into each repository's
`.github/`) that asks what happened and how it was found.

A suspected vulnerability is the exception to the public issue path. The
template says so before it asks for a reproduction, and so do the shared
contributor text, the agents' filing checks and the gate's close comment:
nothing public, report it privately as the repository's `SECURITY.md`
says. That only works where there is a private route (see the rollout
conditions).

## Rollout

Each repository gets one PR that adds the shared text between markers in
`CONTRIBUTING.md` and `AGENTS.md`, the policy text check and label sync
where they are missing, the issue template, the stale closer, and the gate
with `dry-run: "true"`. In dry run the gate only labels the PRs it would
have closed. After a week, every PR the gate labeled in that week is read:
a real contributor among them is added to a qualified list. A second PR then
sets `dry-run: "false"`.

Nine conditions on those PRs:

- **The gate must be allowed to run.** GitHub's default policy can block
  `pull_request_target` workflows in public repositories, and an exception
  a repository already has may cover only other workflow files. Before the
  trial is counted, the policy is checked for the new workflow file, an
  exception for that file is added where needed, and a PR from a fork is
  seen to be flagged by the gate in dry run. A green run is not enough: the
  gate exits green without deciding for a PR opened before the cutoff, and
  for an author who qualifies it writes nothing unless the PR carries
  `gate-dry-run`, which it takes off. The PR that counts is opened
  after the cutoff, from a fork, ready for review, into the default branch,
  by an account that is neither team nor listed, changing a non-docs file
  and linking no issue. A contributor's real PR that fits serves; a
  maintainer's own account cannot open it, since team passes. It must receive `gate-dry-run`, get no comment and
  stay open. That shows the workflow is allowed to run, that it reaches a
  verdict, and that its token can write the label. The evidence is the
  `pull_request_target` run for that PR, whose log shows the verdict and
  the label being applied; the rollout notes link it. The label on the PR
  is not evidence by itself, because the daily run can apply it too, and
  the daily run is checked separately (see "The daily check").

- **The trial is seven days in which the gate can judge PRs.**
  `policy-start` and the stale closer's `start-date` are one UTC time, the
  cutoff, and it is never earlier than the moment the rule is published in
  that repository. Midnight on the merge day would not do: a PR opened that
  morning, before the text merged, would fall under a rule its author could
  not have read (inspect_scout#802 and #803 were opened two hours before
  that repository's policy merged). So the rollout PR names a cutoff a
  little ahead, says so in its description, and merges before it. PRs opened
  before the cutoff are exempt, so the trial is counted from it and not
  from the merge. `sync-labels` reads `labels.json` from its own pinned
  commit, so the first PR moves the `sync-labels` pin as well as the policy
  check's. The seven days are counted from the latest of three moments: that
  fork PR flagged in dry run, the labels
  (`gate-dry-run`, `qualified`, `maintainer-only`, `stale`) confirmed to
  exist in the repository, and `policy-start`.
- **The list is every PR the gate flagged, not the ones still labeled.**
  A PR can lose `gate-dry-run` during the trial and still be the evidence
  the trial exists to collect. A maintainer who labels a flagged PR
  `qualified` has vouched for that one PR; its author's next PR without an
  issue would be closed. A flagged PR may also have been merged or closed
  by the time the list is read. So the list comes from the label's history,
  not from a search for the label: every PR that had `gate-dry-run` applied
  since the cutoff (the repository's issue events, `labeled` with that
  name), open, merged or closed, whether or not it still carries it. Every
  one of them stays in the review, including a PR a maintainer has since
  labelled `qualified`. Whether its author goes on a qualified list is a
  separate decision, made for each author and written in the enabling PR:
  the label vouches for one PR (a maintainer may vouch for a single
  submodule update whose issue has closed), while a listing lets every
  later PR by that account through without an issue and past both vetoes.
  A regular contributor is listed; a one-off is not. The week's failed gate runs are read as well: a PR the gate could
  not judge has a red job and no label.
- **The settings reproduce what the repository has published.** Where a
  repository already tells contributors what they may send without an
  issue, the gate's settings must allow exactly that, or the rollout PR
  changes the published text. The known case is the docs exception: the
  default `docs-globs` is `README.md docs/*.qmd`, and repositories publish
  docs in other files. inspect_scout's rule allows small documentation
  fixes and its site includes Markdown files under `docs/` (a one-line fix
  to `docs/_llm_scanner.md` would be closed under the default), and
  ts-mono's docs are all `docs/*.md`. Each rollout PR therefore lists the
  files the repository publishes as documentation, sets `docs-globs` to
  match them (inspect_scout: `README.md docs/*.qmd docs/*.md`; ts-mono:
  `README.md docs/*.md`), and says which paths count in the repository's
  `CONTRIBUTING.md`, outside the shared markers, since the shared text
  says only "docs files". The gate's close comment already names the
  globs in force. The same reading covers any other exception a
  repository has published (ts-mono's text asks for an issue only "for
  anything non-trivial", which the shared text replaces with the narrower
  docs exception); the PR description says what was compared.
- **A private route for vulnerabilities exists before the template does.**
  The shared text sends a suspected vulnerability to `SECURITY.md`. Six of
  the sixteen repositories have one, with GitHub's private vulnerability
  reporting switched on (inspect_scout, ts-mono, inspect_swe, inspect_flow,
  inspect_viz, inspect_vscode). The other ten have neither. Their rollout
  PR adds a `SECURITY.md`, and a repository admin switches private
  reporting on before it merges; the PR description says both were
  checked. A template that asks for reproduction steps does not land in a
  repository with no private place to send one.
- **What is enabled is what was tried.** The last dry run before closing
  is switched on uses the pin and the settings that will enforce. If the
  only change the trial calls for is adding people, the tested pin stays
  and their ids go in the repository's own `.github/qualified.yml`. If the
  pin has to move, for instance to pick up a fix, the daily run is tried
  again in dry run at the new pin and its list read before closing is
  enabled: a newer revision can also remove someone or change a veto.
- **The enabling PR changes `dry-run` and nothing else about the gate.**
  It never moves the gate pin. The people the trial adds go in the
  repository's own `.github/qualified.yml`, which the gate reads live from
  the default branch, so that PR merges first. Changing `dry-run` alone could close that contributor's PR on
  their next push. If the pin has to move before enabling, a PR of its own
  moves it with dry run still on, and closing is enabled only after a
  daily run at that pin has been read. A scheduled run uses the default
  branch, so no run at the new pin exists until that PR has merged.
- **The last look before enabling is a full run and the history since the
  review.**
  The history misses a PR whose event run is still queued, one whose run
  ended green without writing (the gate leaves a PR alone when it or its
  target changed under the run), and a quiet PR whose issue lost `accepted`
  since the last daily run. So just before the enabling PR merges, a
  maintainer starts the daily check by hand, in dry run, from the default
  branch. It judges every eligible PR from its live state. The run must end
  green, with no PR skipped or left alone; if it does not, it is run again.
  Every PR it would close is read against the decisions already made, any
  addition merges first, and the check is run once more after an addition.
  Gate runs still in progress for the repository are waited for.

  The run does not replace the history. A PR flagged after the review and
  then labelled `qualified` passes the run, and one closed or merged since
  is not in it, yet each may belong to a regular contributor nobody has
  decided about. So the review records the time it read up to, and the
  label's history and the failed runs from that time are read together
  with the run's would-be closes, with the same per-author decision. They
  are read last, once the final run and every gate run being waited for
  have finished, so that a label one of those runs applies is in what is
  read. The enabling PR links the run and merges right
  after it.

  What remains is the few minutes between that run and the merge. A PR
  opened in them by a regular contributor nobody has listed is closed with
  the comment that explains why. That is the cost the rollout accepts: a
  maintainer reopens it with `qualified` and lists the author. No rule
  here removes that window; the trial makes it small.
- **Every caller's pin keeps moving, and after enabling a pin move is a
  rule change.** Later additions to the shared list reach a repository
  only through its pin. Fifteen of the sixteen repositories have weekly
  Dependabot updates for GitHub Actions; inspect-skills has no Dependabot
  configuration, so its first rollout PR adds one (`github-actions`,
  weekly). Once a repository closes PRs, a pin move can close more: a
  removal from the shared list or a new veto takes effect on the next run.
  A change here that can turn a pass into a close says so in its title
  and description, and whoever merges the pin update in a calling
  repository reads what changed in `pr-gate/` and `qualified.yml` between
  the two pins first.

- **First:** inspect_petri, inspect_scout, ts-mono, inspect_swe,
  inspect_flow, inspect_ranges, petri_bloom, inspect_harbor.
- **Then:** inspect_sandboxes, inspect_steward, inspect_swarm, petri_dish,
  inspect_viz, inspect_vscode, inspect_sentinel, inspect-skills.

inspect_scout and inspect_sentinel already hold the shared text and a
`sync-labels` pin that knows only `accepted` and `deferred`. Their policy
text check fails when its pin moves past the text change, until the new text
is copied in; that is the check working. Their rollout PR moves both pins
and copies the text at once.

## What the gate does not defend against

The gate's mistakes are cheap to undo: a maintainer reopens a PR, or applies
`qualified`. These limits are accepted, and are not reasons to add more
checks:

- **The last second.** The gate decides again before each write, but
  between its last read and the write a maintainer can still accept the
  issue or endorse the PR. More reads only narrow that.
- **A comment without a close.** If the recheck after the comment stops
  the run, the PR stays open with the comment on it. If it still fails, its
  next run or the next daily check closes it without repeating the comment.
- **Changes that start no run.** A label added to or taken off an issue or
  a PR, an author's access ending, or an issue linked from the sidebar,
  takes effect at the PR's next push, edit or reopen, or at the next daily
  check: up to a day later.
- **A run that keeps failing.** Every stop on a failed read leaves the
  PR open with a red job. A maintainer sees it; the daily check tries the
  PR again each day and stays red while it fails.
- **Two runs on one PR.** A PR's own run and the daily check can judge the
  same PR at once. Each decides again before every write. Both may post the
  same comment. When both take the dry-run label off, the second finds it
  gone and goes on.
- **The same reason, explained once.** The comment is not repeated while
  the gate's latest comment on the PR gives the same reason. A PR that was
  closed, reopened once it passed, and later fails for that same reason is
  closed again without a new comment.
- **Re-running an old run.** It uses the workflow file, pin and settings of
  the day it first ran.
- **The stale closer's writes are first tried on day 60.** It has no dry
  run, and no PR opened after `start-date` can be idle for 60 days before
  then, so the trial shows only that it runs and lists. A maintainer
  reads its first run that warns a PR.
- **A scheduled workflow that GitHub switches off.** GitHub disables
  scheduled workflows in a public repository after 60 days without
  activity, which stops the stale closer and the daily check in a quiet
  repository. The gate's runs on PR events go on; what the daily check adds
  (acting on a label within a day, trying a failed PR again) stops until a
  maintainer switches the workflow back on.
- **A PR that can never be judged.** A PR whose state cannot be read whole
  on any run (more linked issues than one page, an author whose permission
  lookup settles nothing) keeps the daily check red every day until a
  maintainer closes or fixes that PR. Its author can cause that. A red
  daily run still judges every other PR, but it does not count toward a
  rollout condition, and a red run that is always red hides a new failure:
  a maintainer reads which PRs it names.
- **The daily check's API budget.** Each PR costs several requests (about
  five to pass, about twenty to close) against the job token's hourly
  limit of 1,000 for the repository. With some 150 or more open PRs opened
  since the start date, the last ones are reported as not judged and the
  run ends red. PRs are judged oldest first, so those are the newest, which
  their own events judge. On 2026-12-18 the most open PRs any repository in
  the rollout had was 51 (inspect_petri), all from before any start date.

## The daily check

Three limits of a gate that only looks at a PR when an event for that PR
arrives (changes that start no run, a run that keeps failing, a dry-run
label that stays on a PR that now passes) have that one cause. So the gate
also runs once a day, and by hand: it
judges every open PR opened since the start date from its live state, takes
`gate-dry-run` off a PR that now passes, and keys the explanatory comment on
the reason for the close, not on the event. Each of the gate's comments
names its reason next to the marker, and the comment is skipped when the
gate's latest comment on the PR already gives the same one. The gate takes
one value from an event, the PR's number; the author, dates, labels and
state are read from the API in both kinds of run. It was a separate change
from the gate itself so that each stayed small enough to review, and it
lands before the first rollout PR. A scheduled workflow runs from the
default branch, so a repository cannot gain the daily run by moving a pin:
its caller workflow needs the `schedule` trigger. Every repository's first
rollout PR therefore installs the caller with both triggers
(`pull_request_target` and a daily `schedule`, plus `workflow_dispatch`),
in dry run, as the sample in `pr-gate/action.yml` shows.

Three rules for that run:

- **One PR's failure does not hide the others.** In the event-driven gate
  a failed lookup or an incomplete issue list stops the run, and the run
  is about one PR. In the daily run the same failure stops every write for
  that PR only: its number and the reason are reported, the run goes on to
  the next PR, and it ends red if any PR could not be judged. Otherwise one
  PR with a lasting error would keep the run from ever reaching a quiet PR
  whose issue lost `accepted`. A red run is a partial one and does not
  count toward a rollout condition.
- **A run not started by a PR writes only from the default branch.** A
  maintainer can start a manual run from any branch, and it would use that
  branch's workflow file: from an unmerged enabling branch it would close
  PRs with `dry-run: "false"` before that change was reviewed or merged.
  The scheduled and manual runs therefore stop, with nothing written,
  unless they run from the repository's default branch.
  (`pull_request_target` always uses the base branch's file, and the gate
  already ignores PRs into any other branch.) The run holds to the branch
  it verified: GitHub moves open PRs to a renamed default branch, so if the
  list or any read of a PR later reports a different default branch
  (the first read, a recheck before a write, the read after a refused
  label removal), the whole run stops there with an error and no further
  write, and reads no other PR.
- **A list that is whole, or a red run.** The open PRs are listed a page at
  a time, and the list can change between two pages. The gate reads it by
  cursor in order of creation, so a PR that closes does not move the
  others across a page boundary. A reading is valid only if every
  row names a PR, none is named twice, and the number named equals the
  count of open PRs GitHub reports with the first page and with the last.
  That catches a PR gained or lost between pages. A matching count does not
  prove the list complete: one PR closing while another reopens behind the
  cursor keeps the count. So a list of more than one page is used only when
  two valid readings in a row name the same PRs. That narrows the chance of
  a missed PR and does not rule it out: the same swap would have to happen
  the same way in both readings, and a PR that reopens gets a run of its
  own. The list is read up to four times, and if that never happens the run
  stops before it judges any PR. A
  row sets a PR aside (a draft, older than the start, into another branch)
  only on what the row itself says. A row missing one of those fields is
  read as a PR of its own, and if that read fails the PR is reported like
  any other that could not be judged.

The daily run can find PRs the trial never labelled: one that passed when
it was opened and whose issue then lost `accepted` starts no run and
carries no label. So the daily run is itself tried first. Each repository
has one daily run in dry run that ended green, so it judged every eligible
PR, and that itself applied `gate-dry-run` to a PR that did not carry it. A
failing verdict in the log is not enough: the gate can reach that verdict
and still write nothing, as it does when the PR changed under it. The fork
PR from the first condition serves: once its event run is recorded, a
maintainer takes the label off and leaves the PR otherwise unchanged, and
the next daily run must put it back. The evidence is the new label event
on the PR, matched to that run's log. The list the daily run labels is read
(from the label's history, as for the trial week, since the daily run also
takes the label off)
before the PR that enables closing is merged; anyone that review adds goes
in the repository's own list first, like the additions from the trial
week.

## Not in this design

- **inspect_ai.** It keeps its own gate. Two copies drift: inspect_ai added
  the `maintainer-only` veto on the day this one was ported. It should move
  to this gate once it has run elsewhere for a few weeks, with its
  extension-package door added as an input; until then a change to either
  gate is checked against the other by hand.
- **PR templates.** Each repository keeps its own.
- **The existing open PRs.** PRs opened before a repository's start date are
  never gated or marked stale. Maintainers work through them by hand.
- **This repository, canaries, inspect_charxiv, inspect-docs,** the test
  repositories, the forks and the private repositories. None gets outside
  PRs.
- **An organization `.github` repository** to supply the issue template by
  default. It would save a file per repository; it is a new public
  repository, and can come later.
