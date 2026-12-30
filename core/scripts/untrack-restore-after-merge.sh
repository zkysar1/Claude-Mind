#!/usr/bin/env bash
# untrack-restore-after-merge.sh <pre-merge-commit> - put back what a landed merge
# removed from disk because the incoming side stopped tracking it AND ignores it
# (). A plain git pull, or any merge with no untrack-ahead step of its own,
# deletes this checkout's copy of such a file. The bytes stay in <pre-merge-commit>,
# and this writes back only the paths missing from disk: nothing is overwritten,
# staged or committed. core/githooks/post-merge calls it with ORIG_HEAD and
# post-commit with HEAD^1 after a merge commit. By hand it recovers a checkout: the
# pre-merge commit is in git reflog.
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_PREFIX   # a git hook sets these; the scratch repo below must not see them
[ -n "${1:-}" ] || { echo "usage: untrack-restore-after-merge.sh <pre-merge-commit>" >&2; exit 2; }
REPO="$(git rev-parse --show-toplevel 2>/dev/null)" || exit 1
PRE="$(git -C "$REPO" rev-parse --verify -q "${1}^{commit}")" || { echo "untrack-restore: $1 is not a commit" >&2; exit 1; }
GITDIR="$(git -C "$REPO" rev-parse --absolute-git-dir)" || exit 1
UPSTREAM=HEAD
. "$(dirname "${BASH_SOURCE[0]}")/_git_untrack.sh"
gone=()
while IFS= read -r -d '' p; do
  [ -e "$REPO/$p" ] || [ -L "$REPO/$p" ] || gone+=("$p")
done < <(git -C "$REPO" diff -z -M --name-only --diff-filter=D "$PRE" HEAD 2>/dev/null)
[ "${#gone[@]}" -gt 0 ] || exit 0
_IP_UC_KEPT=()
while IFS= read -r -d '' p; do _IP_UC_KEPT+=("$p"); done < <(printf '%s\0' "${gone[@]}" | _ip_upstream_ignored_subset HEAD)
[ "${#_IP_UC_KEPT[@]}" -gt 0 ] || exit 0
_IP_UC_PRE="$PRE"
_IP_UC_WHY=hook
_ip_untrack_restore 0
exit 0
