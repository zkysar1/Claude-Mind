#!/usr/bin/env bash
# framework-merge.sh — bring a cloned (git-fed) install to a framework release, newer or older, keeping its own commits.
#
#   bash core/scripts/framework-merge.sh v2.12.150         # a release tag that is here: git fetch --all --tags
#   git show HEAD:core/scripts/framework-merge.sh | bash -s -- v2.12.150 [--cut-off]
#                                                          # the same from a tree that is half one release, half another
#
# FORWARD AND BACK ARE ONE STEP: a three-way merge whose base is the release this checkout HOLDS (its committed
# mind_api/src/__init__.py names it), so exactly the difference between the two releases is applied and this install's own
# edits stay. `git merge <tag>` has that base only while no release was ever left. After a step back, or in a copy, its base
# is another release or none: it then keeps the old files without a word, or refuses. Where the bases differ, the release
# is merged as one commit on top of the held one instead.
#
# A CLONE MADE BEFORE 19 DECEMBER 2026 IS REFUSED: the releases' history starts anew since then, and the two are never
# joined. Its owner clones again (SETUP.md, step 7).
#
# AN UPDATE THAT WAS CUT OFF (a kill, a full disk, a power loss): run the same command again. It puts back the files that
# were being replaced and starts over. A file there that neither release holds is kept in a commit under
# refs/framework-merge/ first. An update that a plain `git merge` started left no note of itself: say so with --cut-off.
#
# Needs git and coreutils and nothing of this repository: the tree it repairs may be half of anything. Never stashes,
# rebases or forces, and resets nothing but git's index. Contract and the measured cases:
# core/config/conventions/pull-promotion.md, addendum h.
#
# Exit: 0 the checkout holds the release | 2 refused or conflicting, nothing changed | 1 files are still not put back

say()  { printf '[framework-merge] %s\n' "$*"; }
stop() { say "$*" >&2; exit 2; }
fail() { say "$*" >&2; exit 1; }

# version_of <commit>: the release its files say they are ("v2.12.150"), or nothing.
version_of() {
  git show "$1:mind_api/src/__init__.py" 2>/dev/null | sed -n "s/^__version__ *= *[\"']\([^\"']*\)[\"'].*/v\1/p" | head -n 1
}

# is_release <commit> <version>: its files say so, and it holds no agents: a release has none, an install does.
is_release() { [ "$(version_of "$1")" = "$2" ] && [ -z "$(git ls-tree "$1" agents/)" ]; }

# release_commit <version>: the commit that brought that release, or nothing. The newest release's history has it, with or
# without a tag of its own; the newest itself is where its own tag says. A tag of the install's own may have either name.
# Never look on a branch: origin may be this install's own repository, and a merge from a commit with own files in it takes
# those files away.
release_commit() {
  local tag newest="" c
  for tag in $(git tag --list 'v*' --sort=-version:refname); do
    if [ "$tag" != "$1" ] && is_release "refs/tags/$tag" "$tag"; then newest="$tag"; break; fi
  done
  for tag in $newest "$1"; do
    for c in $(git rev-list --first-parent "refs/tags/$tag" -- mind_api/src/__init__.py 2>/dev/null); do
      if is_release "$c" "$1"; then echo "$c"; return; fi
    done
  done
}

# cloned_before <held>: for a checkout that has no commit in common with a release: is its history the one the releases had
# before 19 December 2026? Then commits up to the held release are in it under their old ids, with the same times and title.
# One of them is enough: the held one's own may be missing, where its files were copied in.
cloned_before() {
  local as='--format=%at %ct %s'
  git log "$as" "$1" > "$t/theirs" || stop "no room for a list in $t; nothing changed"
  [ "$(git log "$as" HEAD | grep -cxFf "$t/theirs")" != 0 ]
}

# started <pid>: when that process began. With the pid it names one process: a restarted machine hands the same pids out again.
started() { if [ -r "/proc/$1/stat" ]; then sed 's/.*) //' "/proc/$1/stat" | cut -d' ' -f20; else ps -p "$1" -o lstart= 2>/dev/null | tr -s ' ' '_'; fi; }

# held_open <file>: a live process has it open, as git has its lock while it writes.
held_open() {
  case "$(uname -s)" in
    Linux) [ -n "$(ls -l /proc/[0-9]*/fd 2>/dev/null | grep -F -- "$1")" ] ;;
    Darwin) lsof -- "$1" >/dev/null 2>&1 ;;
    *) ! { mv -- "$1" "$1.held" 2>/dev/null && mv -- "$1.held" "$1"; } ;;
  esac
}

# unlike_head <base> <release>: the files a merge of the release may write that are not as HEAD has them. Fails when it
# cannot tell: a list that found no room reads as an empty one, and an empty answer says that the tree is whole.
unlike_head() {
  git diff --name-only --no-renames "$1" "$2" | sort > "$t/moved" || return 1
  git ls-tree -r --name-only HEAD | sort > "$t/head" || return 1
  { git diff --name-only --no-renames HEAD | sort | comm -12 - "$t/moved" || exit 1
    comm -13 "$t/head" "$t/moved" | while IFS= read -r p; do if [ -e "$p" ] || [ -L "$p" ]; then printf '%s\n' "$p"; fi; done
  } | sort -u
}

# put_back <base> <release>: those files as HEAD has them again. One that the release does not hold either is kept first.
put_back() {
  local ref tree left
  # An abort writes the files first and the index last. One that had no room for the index is refused from then on, although
  # the files are back. Then the index alone is made anew. Nothing is lost: git begins a merge only with an index like HEAD.
  [ ! -f "$(git rev-parse --git-path MERGE_HEAD)" ] || git merge --abort || git reset -q || return 1
  unlike_head "$1" "$2" > "$t/left" || return 1
  [ -s "$t/left" ] || return 0
  GIT_INDEX_FILE="$t/index" git read-tree "$2" || return 1
  git ls-tree -r --name-only "$2" | sort > "$t/release" || return 1
  GIT_INDEX_FILE="$t/index" git diff --name-only --no-renames | sort | comm -23 "$t/release" - \
    | comm -13 - "$t/left" | while IFS= read -r p; do if [ -e "$p" ] || [ -L "$p" ]; then printf '%s\n' "$p" || exit 1; fi; done > "$t/odd" || return 1
  if [ -s "$t/odd" ]; then
    ref="refs/framework-merge/cut-off-$(date -u +%Y%m%dT%H%M%S)-$$"
    tree="$(GIT_INDEX_FILE="$t/index" git read-tree HEAD \
            && tr '\n' '\0' < "$t/odd" | GIT_INDEX_FILE="$t/index" xargs -0 git add -f -- \
            && GIT_INDEX_FILE="$t/index" git write-tree)" || return 1
    tree="$(GIT_AUTHOR_NAME=framework-merge GIT_AUTHOR_EMAIL=framework-merge@localhost GIT_COMMITTER_NAME=framework-merge \
            GIT_COMMITTER_EMAIL=framework-merge@localhost git commit-tree "$tree" -p HEAD -m 'Files a cut-off update left')" \
      && git update-ref "$ref" "$tree" || return 1
    say "$(wc -l < "$t/odd" | tr -d ' ') file(s) that neither release holds are kept in $ref"
  fi
  comm -23 "$t/left" "$t/head" | tr '\n' '\0' > "$t/new" || return 1
  comm -12 "$t/left" "$t/head" | tr '\n' '\0' > "$t/old" || return 1
  if [ -s "$t/new" ]; then
    xargs -0 git rm -q -f --cached --ignore-unmatch -- < "$t/new" || return 1
    xargs -0 rm -f -- < "$t/new" || return 1
  fi
  [ ! -s "$t/old" ] || xargs -0 git checkout -q HEAD -- < "$t/old" || return 1
  say "put back $(wc -l < "$t/left" | tr -d ' ') file(s) an update had begun to replace"
  left="$(unlike_head "$1" "$2")" && [ -z "$left" ]
}

# own_edits <release>: say which of the release's files this install holds in a version of its own.
own_edits() {
  say "$(git diff --name-only --no-renames --diff-filter=MD "$1" HEAD \
    | awk -v s="of the release's files differ here, by this install's own commits" 'NR < 9 { s = s (NR > 1 ? ", " : ": ") $0 } END { print NR, s }')"
}

main() {
  local to="" cut=0 a from base lock note msg target held tip join="" rc clash="" n_from n_to n_base n_pid n_started i n="${GIT_CONFIG_COUNT:-0}"
  set -uo pipefail
  export LC_ALL=C GIT_CONFIG_COUNT=$((n + 1)) "GIT_CONFIG_KEY_$n=core.quotePath" "GIT_CONFIG_VALUE_$n=false"
  for a in "$@"; do
    case "$a" in
      --cut-off) cut=1 ;;
      -*) stop "unknown option $a (usage: framework-merge.sh <release tag> [--cut-off])" ;;
      *) [ -z "$to" ] || stop "one release tag, not two: $to and $a"; to="$a" ;;
    esac
  done
  [ -n "$to" ] || stop "which release? usage: framework-merge.sh <release tag> [--cut-off]"
  a="$(git rev-parse --show-toplevel 2>/dev/null)" && cd -P "$a" || stop "this is not a git checkout"
  git rev-parse -q --verify "refs/tags/$to^{commit}" >/dev/null \
    || stop "no release tag $to here. Fetch it first: git fetch --all --tags"
  is_release "refs/tags/$to" "$to" \
    || stop "tag $to is not a release of this framework: its files say '$(version_of "$to")'. A tag of your own: git tag -d $to, then git fetch --all --tags"
  from="$(version_of HEAD)"
  [ -n "$from" ] || stop "the last commit does not say which release it holds (mind_api/src/__init__.py)"
  t="$(mktemp -d)" || stop "no room for a temp folder; nothing changed"; trap 'rm -rf "$t"' EXIT
  note="$(git rev-parse --git-path framework-merge)"

  # 1. An update that is still running, or was cut off.
  n_from="" n_to="" n_base="" n_pid="" n_started=""
  [ ! -f "$note" ] || read -r n_from n_to n_base n_pid n_started < "$note"
  if [ -n "$n_started" ] && [ "$(started "$n_pid")" = "$n_started" ]; then
    stop "an update from $n_from to $n_to is still running here (process $n_pid)"
  fi
  lock="$(cd -P "$(git rev-parse --git-dir)" && pwd)/index.lock"
  if [ -z "$n_base" ] && [ "$cut" = 0 ]; then  # perhaps another git command, about to be done
    for i in 1 2 3 4 5; do [ -e "$lock" ] || break; sleep 1; done
  fi
  if [ -e "$lock" ]; then
    if held_open "$lock"; then stop "a git command is still running here. Wait for it, then run this again."; fi
    [ -n "$n_base" ] || [ "$cut" = 1 ] \
      || stop "a git command was cut off here and left $lock. If it was an update, run this again with --cut-off."
    rm -f "$lock"
  fi
  if [ -n "$n_base" ]; then
    say "the update from $n_from to $n_to was cut off"
    put_back "$n_base" "$n_to" || fail "its files could not be put back (is the disk full, or ${TMPDIR:-/tmp}?). Run this again once they can."
  fi
  rm -f "$note"

  # 2. The base: the release this checkout holds, as a commit its history has.
  if [ "$from" = "$to" ]; then
    say "this checkout already holds $to"; own_edits "$to"; exit 0
  fi
  msg="Framework $from -> $to"
  base="$(git merge-base HEAD "$to" 2>/dev/null)"
  if [ -n "$base" ] && [ "$(version_of "$base")" = "$from" ]; then
    target="$to"
  else
    held="$(release_commit "$from")"
    [ -n "$held" ] || stop "this checkout holds $from, which is neither a release tag here nor in the history of one: git fetch --all --tags. A new release may get its tag some days later."
    if [ -z "$base" ]; then  # no commit in common: a copy in a repository of its own, which joins the releases here
      [ "$(git rev-parse --is-shallow-repository)" = false ] \
        || stop "a shallow clone does not show what it was made from: git fetch --unshallow --tags, then run this again. If it says the same then, clone again: SETUP.md, step 7"
      ! { cloned_before "$held" || git merge-base --is-ancestor f197e688a6cb7e6cbae26b42507b313d302ebff4 HEAD 2>/dev/null; } \
        || stop "this clone was made before 19 December 2026, when the framework's history started anew, and the two are never joined. Clone again and carry your own agents, world and meta folders over: SETUP.md, step 7"
    fi
    base="$(git log --format='%H %T' HEAD | awk -v t="$(git rev-parse "$held^{tree}")" '$2 == t && !f { print $1; f = 1 }')"
    if [ -z "$base" ]; then  # recorded as merged by a commit that HEAD gets only when the update begins (step 4)
      tip="$(git rev-parse HEAD)"
      join="$(git commit-tree "$tip^{tree}" -p "$tip" -p "$held" -m "This install already holds the files of $from")" \
        || stop "git would not make a commit; nothing changed"
      base="$held"
    fi
    target="$(git commit-tree "$to^{tree}" -p "$base" -m "$msg")" || stop "git would not make a commit; nothing changed"
  fi
  base="$(git rev-parse "$base^{commit}")"

  # 3. Nothing uncommitted may stand where the merge writes.
  if [ "$cut" = 0 ] && [ -f "$(git rev-parse --git-path MERGE_HEAD)" ]; then
    stop "a merge is in progress here. Finish it, or call it off with git merge --abort."
  fi
  unlike_head "$base" "$to" > "$t/busy" || stop "no room for a list in $t; nothing changed"
  if [ -s "$t/busy" ] || [ "$cut" = 1 ]; then
    [ "$cut" = 1 ] || stop "$(wc -l < "$t/busy" | tr -d ' ') file(s) that $to changes are not as the last commit has them:$(head -n 8 "$t/busy" | sed 's/^/ /' | tr -d '\n')
  This install's own work: commit it, then run this again. An update that was cut off: run this again with --cut-off."
    put_back "$base" "$to" || fail "the files could not be put back (is the disk full, or ${TMPDIR:-/tmp}?). Run this again once they can."
  fi

  # 4. The merge. Whatever stops it, the tree goes back to the release it held. What HEAD holds then decides, not git's
  # answer: with no room for its report git ends with 128 although the release is merged.
  printf '%s %s %s %s %s\n' "$from" "$to" "$base" "$$" "$(started "$$")" > "$note" || { rm -f "$note"; stop "no room to write $note; nothing changed"; }
  if [ -n "$join" ] && ! git update-ref HEAD "$join" "$tip"; then  # never over a commit an agent made in the meantime
    rm -f "$note"; stop "git would not record $from as merged; nothing changed. Run this again."
  fi
  git merge --ff --no-edit --no-stat -m "$msg" "$target" > "$t/out" 2>&1 </dev/null; rc=$?
  if [ "$rc" != 0 ]; then
    if [ "$rc" -gt 128 ] && [ -e "$lock" ] && ! held_open "$lock"; then rm -f "$lock"; fi  # that git was killed
    clash="$(git diff --name-only --diff-filter=U)"
    put_back "$base" "$to" || fail "the merge stopped (rc $rc) and its files could not be put back (is the disk full, or ${TMPDIR:-/tmp}?). Run this again once they can."
  fi
  rm -f "$note"
  if [ "$(version_of HEAD)" = "$to" ]; then
    say "this checkout holds $to (before: $from)"; own_edits "$to"
    say "next: bash core/scripts/mind-api-start.sh --restart, then bash core/scripts/framework-pull.sh --record-installed $to"
    git cat-file -e "$to:core/scripts/framework-merge.sh" 2>/dev/null \
      || say "$to is older than this command, and its own update instructions cannot take this install forward again. Take the next release, <tag>, with: git show <tag>:core/scripts/framework-merge.sh | bash -s -- <tag>"
    exit 0
  fi
  if [ -n "$clash" ]; then
    say "not merged: $to and this install's own commits change the same lines. The checkout holds $from as before. The files:" >&2
    printf '%s\n' "$clash" | sed 's/^/  /' >&2
    say "for each: commit the release's copy (git checkout $to -- <file>, or git rm <file> where it has none; git keeps yours), run this again, then make your change once more" >&2
  else
    say "not merged, git stopped with rc $rc. The checkout holds $from as before. What git said:" >&2
    tail -n 12 "$t/out" | sed 's/^/  /' >&2
  fi
  exit 2
}
main "$@"
