# shellcheck shell=bash
# What a reusable release workflow (release-please-python.yml,
# release-please-vscode.yml) may release: only the merge commit of a pull
# request the Release Please App opened into the release branch from this
# repository's own release-please--branches--<branch> branch. The workflows'
# steps fetch this file from this repository at their own commit
# (job.workflow_sha) and source it. Every function reads RELEASE_BRANCH,
# RELEASE_AUTHOR (the App's bot login, <app-slug>[bot]) and GH_REPO from the
# environment. Errors never print a value that failed its shape check, so a
# value with a line break cannot become a workflow command.

# One line per pull request, the fields is_release_pr reads, as jq prints them
# from a REST pull request object.
RELEASE_PR_FIELDS='"\(.number) \(.user.login) \(.merge_commit_sha) \(.base.ref) \(.head.repo.full_name // "-") \(.head.ref)"'

# A plain release tag: an optional component prefix, an optional v, and
# X.Y.Z. No caller releases a prerelease. Only letters, digits, periods and
# hyphens, none of which means anything in Slack mrkdwn.
RELEASE_TAG_RE='^([A-Za-z0-9][A-Za-z0-9.-]*-)?v?[0-9]+\.[0-9]+\.[0-9]+$'

# is_release_pr AUTHOR BASE HEAD_REPO HEAD_REF
# True when the pull request was opened by the App, into RELEASE_BRANCH, from
# this repository's release-please--branches--RELEASE_BRANCH head (plain,
# --components-- or --groups--, the forms Release Please 17 names).
is_release_pr() {
  local prefix="release-please--branches--$RELEASE_BRANCH"
  [ "$1" = "$RELEASE_AUTHOR" ] && [ "$2" = "$RELEASE_BRANCH" ] && [ "$3" = "$GH_REPO" ] \
    && { [ "$4" = "$prefix" ] || [[ "$4" == "$prefix--components--"* || "$4" == "$prefix--groups--"* ]]; }
}

# check_pending_release_prs
# Run before Release Please. Release Please (17.6.0, the version
# release-please-action v5.0.0 locks) releases every merged pull request into
# its target branch that carries its label, `autorelease: pending` (no caller
# sets another), whoever opened it and from wherever. Fails unless every such
# pull request is a release PR (is_release_pr), so Release Please then
# releases nothing else. It lists every closed pull request into the branch,
# a superset of the 200 merged ones Release Please reads. Writes the merge
# commits of the release PRs it found to the step's `merge_commits` output.
check_pending_release_prs() {
  if ! [[ "$RELEASE_BRANCH" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ ]] || [[ "$RELEASE_BRANCH" == *..* ]]; then
    echo "::error::the release branch must be a plain branch name"
    return 1
  fi
  local prs number author merge_sha base head_repo head_ref merge_commits="" refused=""
  if ! prs="$(gh api --paginate "repos/$GH_REPO/pulls?state=closed&base=$RELEASE_BRANCH&sort=updated&direction=desc&per_page=100" \
      --jq ".[] | select(.merged_at != null and any(.labels[]; .name == \"autorelease: pending\")) | $RELEASE_PR_FIELDS")"; then
    echo "::error::could not list the merged pull requests into $RELEASE_BRANCH"
    return 1
  fi
  while read -r number author merge_sha base head_repo head_ref; do
    [ -n "$number" ] || continue
    if ! [[ "$number" =~ ^[0-9]+$ ]]; then
      echo "::error::could not read the merged pull requests into $RELEASE_BRANCH"
      return 1
    fi
    if is_release_pr "$author" "$base" "$head_repo" "$head_ref" && [[ "$merge_sha" =~ ^[0-9a-f]{40}$ ]]; then
      merge_commits="$merge_commits $merge_sha"
    else
      echo "::error::merged pull request #$number into $RELEASE_BRANCH is labelled 'autorelease: pending' but is not a release PR the Release Please App opened from this repository's release-please--branches--$RELEASE_BRANCH branch; nothing is released until the label is removed from it"
      refused=1
    fi
  done <<< "$prs"
  [ -z "$refused" ] || return 1
  { echo "merge_commits<<EOF"; echo "${merge_commits# }"; echo "EOF"; } >> "$GITHUB_OUTPUT"
}

# check_created_release
# Run after Release Please, when it created a release. TAG and SHA are its
# tag_name and sha outputs; MERGE_COMMITS is check_pending_release_prs's
# output. Fails unless the tag is a plain release tag and the commit is one
# of those merge commits (a pull request labelled after the check ran is not),
# and only then writes release_created and tag_name to the step's outputs.
check_created_release() {
  if ! [[ "$TAG" =~ $RELEASE_TAG_RE ]]; then
    echo "::error::Release Please created a release whose tag is not a plain release tag such as v1.2.3"
    return 1
  fi
  # shellcheck disable=SC2153 # MERGE_COMMITS is the step's env, not merge_commits above
  if ! [[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || [[ " $MERGE_COMMITS " != *" $SHA "* ]]; then
    echo "::error::Release Please released a commit that is not the merge commit of a release PR checked before it ran"
    return 1
  fi
  {
    echo "release_created<<EOF"; echo "true"; echo "EOF"
    echo "tag_name<<EOF"; echo "$TAG"; echo "EOF"
  } >> "$GITHUB_OUTPUT"
}
