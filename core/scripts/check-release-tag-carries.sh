#!/usr/bin/env bash
# core/scripts/check-release-tag-carries.sh — is a release tag's commit an ancestor of a given sha?
#
# WHY THIS EXISTS (). A goal merges a change into main and then waits on the
# release train: "the change is on main AND in a release tag". The remaining gate is a
# structured precondition — "a v* tag whose peeled commit is a descendant of the merge
# sha exists on origin" — and the precondition evaluator only runs allowlisted commands
# ("bash core/scripts/..."). No existing probe answers the containment question
# (framework_pull.py names the newest tag; commit-reachability.py triages ONE sha's
# home refs; check-tag-in-releases.py only checks a version is recorded). This answers
# the single question a release wait needs, in one allowlisted command.
#
# Usage: check-release-tag-carries.sh <sha>
#   exit 0 = a release tag on origin carries <sha> (tag commit or its peeled object is
#            a descendant of <sha>)
#   exit 1 = no such tag yet
#   exit 2 = usage error or a git probe that could not run (fail-closed, never 0)
set -euo pipefail

sha="${1:-}"
if [ -z "$sha" ]; then
  echo "usage: check-release-tag-carries.sh <sha>" >&2
  exit 2
fi
if ! git rev-parse --verify --quiet "$sha^{commit}" >/dev/null; then
  echo "ERROR: $sha is not a commit object in this clone" >&2
  exit 2
fi

cd "$(git rev-parse --show-toplevel)"
git fetch --tags --quiet origin 2>/dev/null || true

# List release tags (v*) with their peeled commit, newest first, and test containment.
# A tag whose peeled object is missing (dangling) is skipped, not treated as a carrier.
while IFS= read -r line; do
  tag="${line%%[[:space:]]*}"
  commit="${line#*[[:space:]]}"
  case "$tag" in v*) ;; *) continue ;; esac
  if git merge-base --is-ancestor "$sha" "$commit" 2>/dev/null; then
    echo "release tag $tag ($commit) carries $sha"
    exit 0
  fi
done < <(git for-each-ref --sort=-creatordate --format='%(refname:short) %(objectname)' 'refs/tags/v*')

echo "no release tag carries $sha yet"
exit 1