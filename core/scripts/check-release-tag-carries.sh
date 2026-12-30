#!/usr/bin/env bash
# core/scripts/check-release-tag-carries.sh — does a release tag carry a given change?
#
# WHY THIS EXISTS (). A goal merges a change into main and then waits on the
# release train: "the change is on main AND in a release tag". The precondition evaluator
# only runs allowlisted commands ("bash core/scripts/..."), and no other probe answers that
# question in one of them (framework_pull.py names the newest tag; commit-reachability.py
# triages ONE sha's home refs; check-tag-in-releases.py only checks a version is recorded).
#
# WHY IT COMPARES LINES TOO (). A release is cut from REPLAYED commits: its branch gets
# a new commit for each pull request it takes, so neither the pull request's own commit nor its
# merge commit on main is in the tag's history. Asking for ancestry alone kept three goals
# waiting for releases that already held their change. So when no tag contains the sha, this
# looks for the replay: a commit of a release that makes at least nine in ten of the same line
# changes, each behind the same line. Measured 2026-12-26 over the 142 pull requests landed since
# v2.12.147: the 29 that a release took whole match one of its commits at 0.94 or more, the 111
# that no release has at 0.10 or less. Two that a release took in other words (6 and 8 changed
# lines, 0.50 and 0.75) keep reading "not yet". Of 855 places where a commit that no release has
# changes one to three lines, 1 alone would read "carried" (2 without the line before).
#
# Name the merge commit of a pull request, or the one commit of the change: the last of several
# commits is compared alone, and any other merge is refused, because what it brings is not one
# change. A later revert inside the release is not looked for, and binary files are not compared.
#
# Usage: check-release-tag-carries.sh <sha>
#   exit 0 = a v* release tag contains <sha>, or a commit that makes the same change
#   exit 1 = no such tag yet
#   exit 2 = usage error, a sha this clone does not have even after a fetch, or a change that
#            cannot be read or compared (fail-closed, never 0)
set -euo pipefail

sha="${1:-}"
if [ -z "$sha" ]; then
  echo "usage: check-release-tag-carries.sh <sha>" >&2
  exit 2
fi

cd "$(git rev-parse --show-toplevel)"
# Before the sha is looked up: one that a peer has just released is not in this clone yet.
git fetch --tags --quiet origin 2>/dev/null || true
if ! git rev-parse --verify --quiet "$sha^{commit}" >/dev/null; then
  echo "ERROR: $sha is not a commit object in this clone" >&2
  exit 2
fi

# The first release whose history holds commit $1, or nothing.
first_release_with() {
  local tag=""
  read -r tag < <(git tag --list 'v*' --sort=creatordate --contains "$1") || true
  printf '%s' "$tag"
}

tag="$(first_release_with "$sha")"
if [ -n "$tag" ]; then
  echo "release tag $tag carries $sha"
  exit 0
fi

# From here on commits are compared by what they change. In two cases that would show too much.
if [ "$(git rev-parse --is-shallow-repository)" = true ]; then
  # The oldest commit of a cut-off history shows its whole files as its own change.
  echo "ERROR: this clone is shallow, so what a release commit changes cannot be told" >&2
  exit 2
fi
if git rev-parse --verify --quiet "$sha^2" >/dev/null &&
   [[ "$(git log -1 --format=%s "$sha")" != "Merge pull request #"* ]]; then
  # Main merged into somebody's work: the change it shows is main's.
  echo "ERROR: $sha is a merge, but not of a pull request: name that one, or the commit of the change" >&2
  exit 2
fi

# The release commit that makes the change from $1 to $2, as "<commit> <same lines> <all lines>".
# The change itself goes in first, then every release commit since $1 that touches its files,
# each under a line that starts with \001. A changed line counts with its file, its sign and the
# line before it (blank lines left out): "return 0" alone stands in many places of a file.
replay_of() {
  local as_diff=(-U3 --no-renames --no-color --no-ext-diff) change paths
  change="$(git diff "${as_diff[@]}" "$1" "$2")" || {
    echo "ERROR: the change from $1 to $2 cannot be read" >&2
    return 2
  }
  mapfile -d '' -t paths < <(git diff --name-only --no-renames -z "$1" "$2")
  [ "${#paths[@]}" -gt 0 ] || return 0
  {
    printf '%s\n' "$change"
    git log --format=%x01%H -p --diff-merges=first-parent "${as_diff[@]}" --tags='v*' --not "$1" -- "${paths[@]}"
  } | awk '
    /^\001/        { commit = substr($0, 2); hits = 0; body = 0; next }
    /^diff --git / { file = $0; body = 0; next }
    /^@@ /         { body = 1; before["-"] = before["+"] = ""; next }
    !body || !/^[-+ ].*[^[:space:]]/ { next }
    { side = substr($0, 1, 1); text = substr($0, 2) }
    side == " "    { before["-"] = before["+"] = text; next }
    { line = file SUBSEP before[side] SUBSEP $0; before[side] = text }
    commit == ""   { if (!(line in want)) { want[line] = ""; n++ }; next }
    (line in want) && want[line] != commit {
      want[line] = commit
      if (++hits >= 0.9 * n) { print commit, hits, n; exit }
    }' || true
}

replay="$(replay_of "$sha^1" "$sha")"
# A merge changes little or nothing on main when a release brought the lines there before it:
# then it is read as what its branch changed since it left main.
if [ -z "$replay" ] && git rev-parse --verify --quiet "$sha^2" >/dev/null; then
  replay="$(replay_of "$(git merge-base "$sha^1" "$sha^2")" "$sha^2")"
fi
if [ -n "$replay" ]; then
  read -r commit hits all <<<"$replay"
  echo "release tag $(first_release_with "$commit") carries the change of $sha: its commit ${commit:0:12} makes $hits or more of the same $all line changes"
  exit 0
fi

echo "no release tag carries $sha yet"
exit 1
