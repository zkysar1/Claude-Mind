#!/usr/bin/env bash
# fleet-reconcile-preflight.sh — READ-ONLY preflight probe for a fleet fork
# reconciliation (forged-skill companion, gap-15 / ).
#
# Emits a single JSON object measuring everything the reconcile playbook
# (world/knowledge/tree/system/fleet-git-divergence-reconciliation.md, sig-29,
# rb-3161) needs BEFORE any mutation:
#   - two-sided divergence (ahead/behind vs origin/<branch>) + merge-base
#   - working-tree churn (modified tracked files) that must be committed first
#   - untracked-collision list (untracked local files that origin tracks —
#     the class that ABORTS `git merge`; archive-before-delete applies)
#   - constitutional-anchor delta (anchor files differing HEAD vs origin —
#     resolution rule: take origin side untouched)
#   - conflict preview via `git merge-tree --write-tree` when supported
#   - incoming: the first 50 commits of HEAD..origin/<branch> (sha, subject)
#   - merge_base_count (git merge-base --all) and history_purge_pending: true when
#     core/config/history-purges.tsv at origin/<branch> lists a commit this clone
#     still descends from and origin/<branch> no longer holds, i.e. a registered
#     history purge this clone has not run (route: history-purge-check.sh, convention
#     core/config/conventions/history-purge.md). REPORT ONLY: it never migrates.
#
# --evidence: during a merge paused on conflicts, one JSON object with every
# unmerged path's evidence (status, anchor, is_test, local/upstream commits
# with files_touched, base diffstats, upstream_has_path); no fetch. Exit 1 when
# git cannot read the repo, 3 when no merge is in progress, never an empty
# list. Logic: _fleet_reconcile_evidence.py.
#
# READ-ONLY CONTRACT: the ONLY ref this script touches is refs/remotes/* via
# `git fetch` (skippable with --no-fetch). It never modifies the working tree,
# index, HEAD, or local branches. Mutations (branch, commit, tarball, merge)
# belong to the LLM following the reconcile-fleet-fork skill.
#
# Usage: bash core/scripts/fleet-reconcile-preflight.sh [--no-fetch] [--branch main]
#        [--evidence] [--repo <path>, default this checkout]
set -euo pipefail

BRANCH="main"
DO_FETCH=1
EVIDENCE=0
REPO=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-fetch) DO_FETCH=0; shift ;;
    --branch) BRANCH="${2:?--branch needs a value}"; shift 2 ;;
    --evidence) EVIDENCE=1; shift ;;
    --repo) REPO="${2:?--repo needs a value}"; shift 2 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "${REPO:-$SCRIPT_DIR/../..}" 2>/dev/null && pwd)" || { echo '{"error":"cannot enter the repo path"}'; exit 1; }
ANCHORS=".claude/settings.local.json core/scripts/settings-structural-validator.py core/scripts/settings-structural-validator.sh"
if [[ "$EVIDENCE" -eq 1 ]]; then
  source "$SCRIPT_DIR/_paths.sh"
  exec python3 "$CORE_ROOT/scripts/_fleet_reconcile_evidence.py" --repo "$REPO" --branch "$BRANCH" --anchors "$ANCHORS"
fi
cd "$REPO"

command -v git >/dev/null || { echo '{"error":"git not found"}'; exit 1; }
git rev-parse --git-dir >/dev/null 2>&1 || { echo '{"error":"not a git repo"}'; exit 1; }

FETCH_STATUS="skipped"
if [[ "$DO_FETCH" -eq 1 ]]; then
  if git fetch origin "$BRANCH" --quiet 2>/dev/null; then FETCH_STATUS="ok"; else FETCH_STATUS="failed"; fi
fi

UPSTREAM="origin/$BRANCH"
git rev-parse --verify "$UPSTREAM" >/dev/null 2>&1 || { echo "{\"error\":\"$UPSTREAM not found\",\"fetch\":\"$FETCH_STATUS\"}"; exit 1; }

# Two-sided divergence + merge base
read -r BEHIND AHEAD < <(git rev-list --left-right --count "$UPSTREAM"...HEAD)
MERGE_BASE="$(git merge-base "$UPSTREAM" HEAD)"
MERGE_BASE_COUNT="$(git merge-base --all "$UPSTREAM" HEAD | wc -l | tr -d ' ')"

# Unrun history purge: a registry line (<commit><TAB><path>...) at the fetched remote ref
# whose commit this clone still holds and the remote no longer does. Read-only git calls.
PURGE_ROWS=""
PURGE_REG="$(git show "$UPSTREAM:core/config/history-purges.tsv" 2>/dev/null || true)"
while IFS= read -r pline || [[ -n "$pline" ]]; do
  pline="${pline%$'\r'}"
  case "$pline" in ''|'#'*) continue ;; esac
  psha="${pline%%$'\t'*}"
  [[ ${#psha} -eq 40 && -z "${psha//[0-9a-f]/}" ]] || continue
  git cat-file -e "${psha}^{commit}" 2>/dev/null || continue
  if [[ -z "$(git for-each-ref --count=1 --contains "$psha" --format='%(refname)' 2>/dev/null)" ]] \
     && ! git merge-base --is-ancestor "$psha" HEAD 2>/dev/null; then continue; fi
  prc=0; git merge-base --is-ancestor "$psha" "$UPSTREAM" 2>/dev/null || prc=$?
  [[ "$prc" -eq 1 ]] || continue
  PURGE_ROWS="${PURGE_ROWS}${pline}"$'\n'
done <<<"$PURGE_REG"

# Working-tree churn: tracked files with unstaged or staged modifications
CHURN_COUNT="$(git status --porcelain=v1 --untracked-files=no | wc -l | tr -d ' ')"

# Untracked collisions: untracked locally AND tracked in origin tree (merge-abort class)
UNTRACKED_COLLISIONS="$(comm -12 \
  <(git ls-files --others --exclude-standard | sort) \
  <(git ls-tree -r --name-only "$UPSTREAM" | sort) || true)"

# Constitutional-anchor delta: anchor files whose content differs HEAD vs origin.
# Resolution rule for these is fixed: take the origin side untouched.
ANCHOR_DELTAS=""
for a in $ANCHORS; do
  if ! git diff --quiet HEAD "$UPSTREAM" -- "$a" 2>/dev/null; then
    ANCHOR_DELTAS="${ANCHOR_DELTAS}${a}"$'\n'
  fi
done

# Conflict preview (git >= 2.38): merge-tree --write-tree lists conflicted paths
# without touching the worktree. Older git: preview unsupported, report null.
# --no-messages is REQUIRED (fresh-eyes F1, msg-3113): without it the
# informational-messages section (Auto-merging.../CONFLICT...) follows the
# conflicted-file section after a blank line, and a strip-all-blanks parse
# folds ~3x message lines into the file list (probe: 119 vs 32 lines on the
# 35d21a5 parents, 31 real conflicts).
CONFLICT_PREVIEW_SUPPORTED=0
CONFLICT_FILES=""
if git merge-tree --write-tree "$UPSTREAM" HEAD >/dev/null 2>&1 || [[ $? -eq 1 ]]; then
  CONFLICT_PREVIEW_SUPPORTED=1
  # Exit 0 = clean merge, exit 1 = conflicts; with --no-messages --name-only
  # the output is exactly: OID line, then one conflicted path per line.
  MT_OUT="$(git merge-tree --write-tree --name-only --no-messages "$UPSTREAM" HEAD 2>/dev/null || true)"
  CONFLICT_FILES="$(printf '%s\n' "$MT_OUT" | tail -n +2 | sed '/^$/d' || true)"
fi

# What is incoming (Phase 0): first 50 of HEAD..origin/<branch>, sha<US>subject.
INCOMING="$(git log -n 50 --format='%h%x1f%s' HEAD.."$UPSTREAM")"

# python3 with _paths.sh sourced (python-invocation convention for .sh scripts;
# fresh-eyes F2, msg-3114 — the py launcher is not guaranteed fleet-wide).
# Multi-line values travel via exported env vars, not argv-after-heredoc.
source "$SCRIPT_DIR/_paths.sh"
export PF_PURGES="$PURGE_ROWS" PF_UNTRACKED="$UNTRACKED_COLLISIONS" PF_ANCHORS="$ANCHOR_DELTAS" PF_CONFLICTS="$CONFLICT_FILES" PF_INCOMING="$INCOMING"
python3 - "$BEHIND" "$AHEAD" "$MERGE_BASE" "$FETCH_STATUS" "$CHURN_COUNT" "$CONFLICT_PREVIEW_SUPPORTED" "$MERGE_BASE_COUNT" <<'PYEOF'
import json, os, sys
behind, ahead, base, fetch, churn, mt_supported, base_count = sys.argv[1:8]
purges = [dict(zip(("commit", "paths"), (p[0], p[1:]))) for p in (l.split("\t") for l in os.environ.get("PF_PURGES", "").splitlines() if l.strip())]
def env_lines(name):
    return [l for l in os.environ.get(name, "").splitlines() if l.strip()]
print(json.dumps({
    "behind": int(behind), "ahead": int(ahead), "merge_base": base,
    "merge_base_count": int(base_count),
    "history_purge_pending": bool(purges),
    "history_purge_rows": purges,
    "history_purge_route": "bash core/scripts/history-purge-check.sh (core/config/conventions/history-purge.md)" if purges else None,
    "fetch": fetch, "working_tree_churn": int(churn),
    "untracked_collisions": env_lines("PF_UNTRACKED"),
    "anchor_deltas": env_lines("PF_ANCHORS"),
    "conflict_preview": {"supported": mt_supported == "1", "files": env_lines("PF_CONFLICTS")},
    "incoming": [dict(zip(("sha", "subject"), l.split("\x1f", 1))) for l in env_lines("PF_INCOMING")],
    "reconcile_needed": int(behind) > 0,
    "safety_rails_needed": {
        "churn_commit": int(churn) > 0,
        "collision_tarball": len(env_lines("PF_UNTRACKED")) > 0,
    },
}, indent=1))
PYEOF
