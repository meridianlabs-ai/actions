# shellcheck shell=bash
# What a reusable release workflow (release-please-python.yml,
# release-please-vscode.yml) may release: only the merge commit of a pull
# request the Release Please App opened into the release branch from this
# repository's own release-please--branches--<branch> branch. The workflows'
# steps fetch this file from this repository at their own commit
# (job.workflow_sha) and source it. Every function reads RELEASE_BRANCH,
# RELEASE_AUTHOR (the App's bot login, <app-slug>[bot]) and GH_REPO from the
# environment, except published_release and release_commit at the end, which
# build-python-dist.yml and publish-docs.yml use. Errors never print a value
# that failed its shape check, so a value with a line break cannot become a
# workflow command.

# One line per pull request, the fields is_release_pr reads, as jq prints them
# from a REST pull request object.
RELEASE_PR_FIELDS='"\(.number) \(.user.login) \(.merge_commit_sha) \(.base.ref) \(.head.repo.full_name // "-") \(.head.ref)"'

# A plain release tag: an optional component prefix that starts with a letter
# and holds no period (so a version is never read as a prefix), an optional
# v, and X.Y.Z. No caller releases a prerelease. Only letters, digits,
# periods and hyphens, none of which means anything in Slack mrkdwn.
RELEASE_TAG_RE='^([A-Za-z][A-Za-z0-9-]*-)?v?[0-9]+\.[0-9]+\.[0-9]+$'

# The label Release Please releases from, its default; no caller sets another.
PENDING_LABEL="autorelease: pending"

# gh_read ARGS...
# Runs `gh ARGS` and prints its output. A failed call is tried again after 2
# and then 5 seconds, and a failed attempt's output is discarded. gh's own
# error messages are not printed: they can name the path, and so a tag.
gh_read() {
  local out delay
  for delay in 2 5 ""; do
    if out="$(gh "$@" 2>/dev/null)"; then
      printf '%s\n' "$out"
      return 0
    fi
    [ -n "$delay" ] || return 1
    sleep "$delay"
  done
}

# is_release_pr AUTHOR BASE HEAD_REPO HEAD_REF
# True when the pull request was opened by the App, into RELEASE_BRANCH, from
# this repository's release-please--branches--RELEASE_BRANCH head (plain, or
# followed by --components--<name> or --groups--<name>, the forms Release
# Please 17 names).
is_release_pr() {
  local prefix="release-please--branches--$RELEASE_BRANCH"
  [ "$1" = "$RELEASE_AUTHOR" ] && [ "$2" = "$RELEASE_BRANCH" ] && [ "$3" = "$GH_REPO" ] \
    && { [ "$4" = "$prefix" ] || [[ "$4" == "$prefix--components--"?* || "$4" == "$prefix--groups--"?* ]]; }
}

# release_pr_of_commit SHA
# Prints the number of the merged release PR (is_release_pr) whose merge
# commit is SHA; fails when there is none, or when the lookup fails.
release_pr_of_commit() {
  local rows number author merge_sha base head_repo head_ref pr=""
  rows="$(gh api "repos/$GH_REPO/commits/$1/pulls?per_page=100" --jq ".[] | select(.merged_at != null) | $RELEASE_PR_FIELDS")" || return 1
  while read -r number author merge_sha base head_repo head_ref; do
    if [ "$merge_sha" = "$1" ] && is_release_pr "$author" "$base" "$head_repo" "$head_ref"; then
      pr="$number"
    fi
  done <<< "$rows"
  [[ "$pr" =~ ^[0-9]+$ ]] || return 1
  echo "$pr"
}

# is_merged_release_pr NUMBER SHA
# True when pull request NUMBER is merged, is a release PR (is_release_pr),
# and its merge commit is SHA. Returns 2 when the lookup fails after its
# retries, and 1 when the pull request is not such a one.
is_merged_release_pr() {
  local row number author merge_sha base head_repo head_ref
  row="$(gh_read api "repos/$GH_REPO/pulls/$1" --jq "select(.merged_at != null) | $RELEASE_PR_FIELDS")" || return 2
  read -r number author merge_sha base head_repo head_ref <<< "$row"
  [ "$number" = "$1" ] && [ "$merge_sha" = "$2" ] && is_release_pr "$author" "$base" "$head_repo" "$head_ref"
}

# check_pending_release_prs
# Run before Release Please. Release Please (17.6.0, the version
# release-please-action v5.0.0 locks) considers up to 200 merged pull
# requests into the target branch, most recently updated first. It selects
# pending ones it can parse without checking the author or head repository.
# Fails unless the release config (CONFIG_FILE, read at RELEASE_BRANCH as
# Release Please reads it) has one package, at the root, and the default
# label, and exactly one or no merged pull request into the branch with that
# label, a release PR. It reads every pull request in the repository, oldest
# first by creation, and keeps the merged ones into the branch: a pull request
# created, closed, reopened or retargeted during the read moves no other one
# to another page. A pull request read twice counts once.
check_pending_release_prs() {
  # Release Please joins --components-- and --groups-- to the branch name in
  # its head branches, so a branch name holding one could pass for another
  # branch's release PR head.
  if ! [[ "$RELEASE_BRANCH" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ ]] || [[ "$RELEASE_BRANCH" == *..* ]] \
      || [[ "$RELEASE_BRANCH" == *--components--* || "$RELEASE_BRANCH" == *--groups--* ]]; then
    echo "::error::the release branch must be a plain branch name"
    return 1
  fi
  if ! [[ "$CONFIG_FILE" =~ ^[A-Za-z0-9._][A-Za-z0-9._/-]*$ ]] || [[ "$CONFIG_FILE" == *..* ]]; then
    echo "::error::the release config file must be a plain path in the repository"
    return 1
  fi
  local config
  if ! config="$(gh api "repos/$GH_REPO/contents/$CONFIG_FILE?ref=$RELEASE_BRANCH" \
      --jq '.content | gsub("\n"; "") | @base64d | fromjson | ((.packages | keys) == ["."]) and ((has("label") | not) or .label == "'"$PENDING_LABEL"'")')"; then
    echo "::error::could not read or parse the release config for $RELEASE_BRANCH"
    return 1
  fi
  if [ "$config" != "true" ]; then
    echo "::error::the release config must hold one package, at the root (\".\"), and keep Release Please's default label"
    return 1
  fi
  local prs row number author merge_sha base head_repo head_ref refused="" pending=""
  local -A seen=()
  if ! prs="$(gh api --paginate "repos/$GH_REPO/pulls?state=all&sort=created&direction=asc&per_page=100" \
      --jq ".[] | select(.merged_at != null and any(.labels[]; .name == \"$PENDING_LABEL\")) | $RELEASE_PR_FIELDS")"; then
    echo "::error::could not list the merged pull requests into $RELEASE_BRANCH"
    return 1
  fi
  while read -r row; do
    [ -n "$row" ] || continue
    read -r number author merge_sha base head_repo head_ref <<< "$row"
    if ! [[ "$number" =~ ^[0-9]+$ ]]; then
      echo "::error::could not read the merged pull requests into $RELEASE_BRANCH"
      return 1
    fi
    [ "$base" = "$RELEASE_BRANCH" ] || continue
    if [ -n "${seen[$number]+x}" ]; then
      if [ "${seen[$number]}" != "$row" ]; then
        echo "::error::merged pull request #$number into $RELEASE_BRANCH changed while the pull requests were read; run the workflow again"
        return 1
      fi
      continue
    fi
    seen[$number]="$row"
    if ! is_release_pr "$author" "$base" "$head_repo" "$head_ref" || ! [[ "$merge_sha" =~ ^[0-9a-f]{40}$ ]]; then
      echo "::error::merged pull request #$number into $RELEASE_BRANCH is labelled '$PENDING_LABEL' but is not a release PR the Release Please App opened from this repository's release-please--branches--$RELEASE_BRANCH branch; nothing is released until the label is removed from it"
      refused=1
    else
      pending="$pending #$number"
    fi
  done <<< "$prs"
  [ -z "$refused" ] || return 1
  # One root package gets one release per run; Release Please would release
  # each of these.
  if [[ "$pending" == *" #"*" #"* ]]; then
    echo "::error::more than one merged release PR into $RELEASE_BRANCH is labelled '$PENDING_LABEL' (${pending# }); nothing is released until the label is removed from all but one"
    return 1
  fi
}

# check_created_release [notes]
# Run after Release Please, when it created releases. Release Please picks the
# pull requests to release itself, so this checks what it created.
# PATHS_RELEASED, RELEASE_ID and RELEASE_PR are its `paths_released`, `id`
# and `prNumber` outputs; the tag and commit are read from the API here, so a
# tag reaches no step's environment before it passes. The check never prints
# a rejected tag. Fails unless Release Please created one release, of the
# root package; the release is published, immutable and the App's; its tag is
# a plain release tag that points at the release's commit (GitHub keeps a tag
# that already exists), and its URL is that of the tag; and that commit is
# the merge commit of the release PR Release Please released. Only then
# writes release_created, tag_name, sha and html_url to the step's outputs;
# with the argument notes, also body (the release's notes, from the same read
# as its URL), and fails when it cannot write them. Each read is
# retried (gh_read). Release Please has removed the PR's pending label by
# now, so when the reads still fail, rerunning the normal workflow will not
# return that release; README.md says how each kind of caller recovers it.
check_created_release() {
  if [ "$PATHS_RELEASED" != '["."]' ]; then
    echo "::error::Release Please created more than one release, or a release of a package other than the root; none is handed on"
    return 1
  fi
  if ! [[ "$RELEASE_ID" =~ ^[0-9]+$ ]] || ! [[ "$RELEASE_PR" =~ ^[0-9]+$ ]]; then
    echo "::error::could not determine the release Release Please created"
    return 1
  fi
  local release draft immutable author sha url notes tag tagged merged=0 random delimiter
  # The trailing | marks the end of the tag, so a tag that ends in a line
  # break is not shortened by the command substitution. The notes come in
  # base64, so they hold no space or line break; notes holding a NUL, which
  # a shell variable cannot carry, come as "-".
  if ! release="$(gh_read api "repos/$GH_REPO/releases/$RELEASE_ID" --jq '"\(.draft) \(.immutable) \(.author.login) \(.target_commitish) \(.html_url) \(.body // "" | if any(explode[]; . == 0) then "-" else @base64 end) \(.tag_name)|"')" \
      || [[ "$release" != *"|" ]]; then
    echo "::error::could not read release $RELEASE_ID"
    return 1
  fi
  release="${release%|}"
  draft="${release%% *}"
  release="${release#* }"
  immutable="${release%% *}"
  release="${release#* }"
  author="${release%% *}"
  release="${release#* }"
  sha="${release%% *}"
  release="${release#* }"
  url="${release%% *}"
  release="${release#* }"
  notes="${release%% *}"
  tag="${release#* }"
  if ! [[ "$tag" =~ $RELEASE_TAG_RE ]]; then
    echo "::error::Release Please created a release whose tag is not a plain release tag such as v1.2.3"
    return 1
  fi
  if [ "$draft" != "false" ] || [ "$immutable" != "true" ]; then
    echo "::error::could not confirm that release $RELEASE_ID is published and immutable"
    return 1
  fi
  if [ "$author" != "$RELEASE_AUTHOR" ] || ! [[ "$sha" =~ ^[0-9a-f]{40}$ ]]; then
    echo "::error::release $RELEASE_ID was not created by $RELEASE_AUTHOR at a commit"
    return 1
  fi
  if [ "$url" != "$GITHUB_SERVER_URL/$GH_REPO/releases/tag/$tag" ]; then
    echo "::error::the URL of release $RELEASE_ID is not that of its tag"
    return 1
  fi
  if ! tagged="$(gh_read api "repos/$GH_REPO/commits/refs/tags/$tag" --jq .sha)"; then
    echo "::error::could not read the commit of the tag of release $RELEASE_ID after three attempts"
    return 1
  fi
  if [ "$tagged" != "$sha" ]; then
    echo "::error::the tag of release $RELEASE_ID does not point at $sha"
    return 1
  fi
  is_merged_release_pr "$RELEASE_PR" "$sha" || merged=$?
  if [ "$merged" = 2 ]; then
    echo "::error::could not read release PR #$RELEASE_PR after three attempts"
    return 1
  elif [ "$merged" != 0 ]; then
    echo "::error::release $RELEASE_ID is of $sha, which is not the merge commit of release PR #$RELEASE_PR into $RELEASE_BRANCH"
    return 1
  fi
  if [ "${1:-}" = "notes" ]; then
    if [ "$notes" = "-" ]; then
      echo "::error::the notes of release $RELEASE_ID hold a NUL character, which a step output cannot carry"
      return 1
    fi
    # The x keeps the notes' trailing line breaks from the command substitution.
    if ! notes="$(base64 -d <<< "$notes" && echo x)"; then
      echo "::error::could not read the notes of release $RELEASE_ID"
      return 1
    fi
    notes="${notes%x}"
    # The notes are any text, so they end at a random delimiter.
    random="$(od -An -N16 -tx1 /dev/urandom)" || random=""
    delimiter="EOF_${random//[$' \n']/}"
    if ! [[ "$delimiter" =~ ^EOF_[0-9a-f]{32}$ ]]; then
      echo "::error::could not make a delimiter for the notes of release $RELEASE_ID"
      return 1
    fi
  fi
  # The runner reads the outputs even from a failed step, so the flag comes
  # last: a write cut short never says the release was handed on.
  {
    if [ "${1:-}" = "notes" ]; then
      echo "body<<$delimiter"; printf '%s\n' "$notes"; echo "$delimiter"
    fi
    echo "sha<<EOF"; echo "$sha"; echo "EOF"
    echo "html_url<<EOF"; echo "$url"; echo "EOF"
    echo "tag_name<<EOF"; echo "$tag"; echo "EOF"
    echo "release_created<<EOF"; echo "true"; echo "EOF"
  } >> "$GITHUB_OUTPUT"
  echo "Release $tag at $sha, merged in #$RELEASE_PR"
}

# published_release TAG
# Prints the release whose tag is TAG; fails unless GH_REPO has a published
# (not draft) release with exactly that tag, or when the lookup fails.
published_release() {
  local encoded release
  encoded="$(jq -rn --arg t "$1" '$t | @uri')" || return 1
  release="$(gh api "repos/$GH_REPO/releases/tags/$encoded")" || return 1
  jq -e --arg t "$1" '.tag_name == $t and .draft == false' <<< "$release" > /dev/null || return 1
  printf '%s\n' "$release"
}

# compare_status BASE HEAD
# Prints GitHub's status of HEAD against BASE: identical, ahead (BASE is an
# ancestor of HEAD), behind or diverged. Fails on any other answer.
compare_status() {
  local compare status
  compare="$(gh api "repos/$GH_REPO/compare/$1...$2")" || return 1
  status="$(jq -r .status <<< "$compare")" || return 1
  case "$status" in
    identical | ahead | behind | diverged) echo "$status" ;;
    *) return 1 ;;
  esac
}

# release_commit TAG
# For a job that builds or renders a release in a run that is not on its tag:
# a release workflow on push to a branch passes the tag Release Please created
# (the `tag` input of build-python-dist.yml and publish-docs.yml). Writes
# `sha`, the commit the release recorded (its target_commitish), to the step's
# outputs, for the job to check out by SHA. Fails unless TAG has a published
# release (published_release), that release records a commit SHA (Release
# Please's do; one made by hand records a branch name), the tag still points
# at that commit, and the commit is on the run's branch. The environments
# that guard publishing (pypi, github-pages) admit the run's branch, not the
# tag, so this is what keeps a commit the branch never held from being
# published. On the branch means the run's commit (RUN_SHA, github.sha) or an
# ancestor of it, or, when the run is on a branch (RUN_REF, github.ref, is
# refs/heads/<branch>), an ancestor of the current head of the branch of that
# name (not one GitHub redirects the name to): Release Please tags the
# pending release PR's merge commit, which can be earlier or later than the
# commit that triggered the run. A failed
# lookup has its own error, since re-running the job is its fix.
release_commit() {
  local tag="$1" release sha encoded tagged status branch head name
  if ! release="$(published_release "$tag")"; then
    echo "::error::no published release has the release tag; re-run if GitHub's API failed"
    return 1
  fi
  sha="$(jq -r '.target_commitish // ""' <<< "$release")"
  if ! [[ "$sha" =~ ^[0-9a-f]{40}$ ]]; then
    echo "::error::the release of the release tag records no commit, only a branch or nothing"
    return 1
  fi
  encoded="$(jq -rn --arg t "$tag" '$t | @uri')"
  if ! tagged="$(gh api "repos/$GH_REPO/commits/refs/tags/$encoded")" || ! tagged="$(jq -r .sha <<< "$tagged")"; then
    echo "::error::could not look up the commit of the release tag; re-run if GitHub's API failed"
    return 1
  fi
  if [ "$tagged" != "$sha" ]; then
    echo "::error::the release tag does not point at its release's commit $sha"
    return 1
  fi
  if ! status="$(compare_status "$sha" "$RUN_SHA")"; then
    echo "::error::could not compare $sha with the run's commit $RUN_SHA; re-run if GitHub's API failed"
    return 1
  fi
  if [ "$status" != identical ] && [ "$status" != ahead ]; then
    if [[ "$RUN_REF" != refs/heads/?* ]]; then
      echo "::error::the release commit $sha is not in this run's history ($RUN_SHA)"
      return 1
    fi
    branch="${RUN_REF#refs/heads/}"
    encoded="$(jq -rn --arg b "$branch" '$b | @uri')"
    if ! head="$(gh api "repos/$GH_REPO/branches/$encoded")" || ! name="$(jq -r '.name // ""' <<< "$head")"; then
      echo "::error::could not look up the run's branch $branch; re-run if GitHub's API failed"
      return 1
    fi
    # GitHub answers a renamed branch's old name with the new branch, which
    # the environment's rule for the run's branch does not cover.
    if [ "$name" != "$branch" ]; then
      echo "::error::the run's branch $branch no longer exists under that name"
      return 1
    fi
    if ! head="$(jq -r '.commit.sha // ""' <<< "$head")" || ! [[ "$head" =~ ^[0-9a-f]{40}$ ]] \
        || ! status="$(compare_status "$sha" "$head")"; then
      echo "::error::could not compare $sha with the head of the run's branch $branch; re-run if GitHub's API failed"
      return 1
    fi
    if [ "$status" != identical ] && [ "$status" != ahead ]; then
      echo "::error::the release commit $sha is neither in this run's history ($RUN_SHA) nor on its branch $branch"
      return 1
    fi
  fi
  { echo "sha<<EOF"; echo "$sha"; echo "EOF"; } >> "$GITHUB_OUTPUT"
}
