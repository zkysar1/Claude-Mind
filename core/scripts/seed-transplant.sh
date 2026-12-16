#!/usr/bin/env bash
# /seed plant <destination> — orchestrate full plant (publish) flow.
# (Implements the renamed '/seed plant' verb, formerly '/seed transplant'.
#  Filename keeps 'transplant' to avoid churning the CLAUDE.md AGENTS_PARENT_DIR
#  audit table + tests. The word 'transplant' now means relocating a LIVING
#  mind WITH its state to another machine — see the /transplant skill.)
#
# Usage:
#   seed-transplant.sh <destination> [--dry-run] [--diff] [--no-backup]
#                       [--force] [--manifest <path>] [--fresh-git] [--commit]
#                       [--no-clean-cruft] [--remove-registry-entries <file>]
#                       [--purity-baseline <rev>]
#
# --purity-baseline <rev>: the commit the domain purity gate (Step 12.45) compares the planted
#   tree with, instead of the destination's HEAD. promote-to-upstream.sh --pr passes the commit
#   its PR branch forked from, so a commit that reached a re-used branch without a plant counts
#   as growth instead of hiding in the baseline. A rev that names no commit refuses (exit 15).
#   Absent = the destination's HEAD.
#
# --remove-registry-entries <file> (env SEED_REMOVE_REGISTRY_ENTRIES): a deployment-local
#   list, one repo-relative path per line, of deployment registry entries to REMOVE at the
#   destination (). The seed never carries those entries and the orphan sweep
#   preserves the ones already there, so this is the only way to retire one. Each is
#   archived and checksum-verified before deletion; a non-registry path in the list is
#   refused (exit 2). Absent = behaviour unchanged.
#
# Exits non-zero on failure. See .claude/skills/seed/SKILL.md for the spec.
#
# EXIT CODES (SSOT — test_seed_commit_refusal_exit_code.py cites this block):
#   0     success (including a genuine no-op re-plant)
#   2-8   usage / pre-flight refusal / build-plan / swap faults
#   9     destination commit REFUSED (e.g. a dest pre-commit hook) — 
#   10    post-plant verification FAILED — 
#   11    exec-bit carry into the destination INDEX failed (git-level carry
#         after `git add -A`; a plant that cannot prove its modes must not
#         commit them) — 
#   12    confidentiality scan BLOCKED: the staged destination tree carries private
#         data, so NOTHING was staged or committed — 
#   13    confidentiality scan COULD NOT RUN, or returned anything other than
#         clean/blocked; a verdict that cannot be read is not a pass — 
#   14    domain purity gate BLOCKED: the plant would raise a domain term's count
#         above the destination's HEAD, so NOTHING was staged or committed
#   15    domain purity gate COULD NOT RUN, or returned anything other than
#         pass/blocked; a verdict that cannot be read is not a pass
#   20/21 --plan verdicts only (REVIEW REQUIRED / DO NOT PROMOTE) — 
# 9 through 15 sit above the pre-existing 2-8 range and clear of the plan
# verdicts so a refusal can never be read as a usage error or as a blast-radius
# verdict.
set -e
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/_paths.sh"
# py -3 on Windows, python3 elsewhere: never a bare `py -3` (, guard-1098).
source "$SCRIPT_DIR/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3

DEST=""
DRY_RUN=0
DO_DIFF=0
NO_BACKUP=0
FORCE=0
DO_YES=0
LIVING_PROD=0
MANIFEST="$CONFIG_DIR/seed-manifest.yaml"
FRESH_GIT=0
DO_COMMIT=0
NO_CLEAN_CRUFT=0
SKIP_PREFLIGHT_JUSTIFICATION=""
PLAN=0
REMOVE_REGISTRY_FILE="${SEED_REMOVE_REGISTRY_ENTRIES:-}"
PURITY_BASELINE=""

# Parse args
while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY_RUN=1 ;;
        --diff) DO_DIFF=1 ;;
        --no-backup) NO_BACKUP=1 ;;
        --backup) NO_BACKUP=0 ;;
        --force) FORCE=1 ;;
        --manifest) MANIFEST="$2"; shift ;;
        --fresh-git) FRESH_GIT=1 ;;
        --commit) DO_COMMIT=1 ;;
        --no-clean-cruft) NO_CLEAN_CRUFT=1 ;;
        --clean-cruft) NO_CLEAN_CRUFT=0 ;;
        --yes) DO_YES=1 ;;
        --living-prod) LIVING_PROD=1 ;;
        --remove-registry-entries)
            REMOVE_REGISTRY_FILE="${2:-}"
            if [ -z "$REMOVE_REGISTRY_FILE" ] || [[ "$REMOVE_REGISTRY_FILE" == --* ]]; then
                echo "ERROR: --remove-registry-entries requires a file path" >&2
                exit 2
            fi
            shift
            ;;
        --purity-baseline)
            PURITY_BASELINE="${2:-}"
            if [ -z "$PURITY_BASELINE" ] || [[ "$PURITY_BASELINE" == --* ]]; then
                echo "ERROR: --purity-baseline requires a commit" >&2
                exit 2
            fi
            shift
            ;;
        --plan) PLAN=1 ;;
        --skip-preflight)
            SKIP_PREFLIGHT_JUSTIFICATION="$2"
            if [ -z "$SKIP_PREFLIGHT_JUSTIFICATION" ] || [[ "$SKIP_PREFLIGHT_JUSTIFICATION" == --* ]]; then
                echo "ERROR: --skip-preflight requires a justification string" >&2
                echo '  Example: --skip-preflight "emergency hotfix, publishability gates already verified manually"' >&2
                exit 2
            fi
            shift
            ;;
        -*) echo "Unknown flag: $1" >&2; exit 2 ;;
        *) if [ -z "$DEST" ]; then DEST="$1"; else echo "Extra arg: $1" >&2; exit 2; fi ;;
    esac
    shift
done

if [ -z "$DEST" ]; then
    echo "Usage: seed-transplant.sh <destination> [flags]" >&2
    exit 2
fi

# Explicit registry-entry removals (): forwarded to the engine's plan and
# remove-orphans steps. Empty array = behaviour unchanged.
REMOVAL_ARGS=()
if [ -n "$REMOVE_REGISTRY_FILE" ]; then
    REMOVAL_ARGS=(--remove-registry-entries "$REMOVE_REGISTRY_FILE")
    # Validate BEFORE any mutation: a bad list must stop the plant here at rc 2, not
    # after the swap has already rewritten the destination.
    $PYLAUNCH "$SCRIPT_DIR/_seed_engine.py" check-registry-removals "${REMOVAL_ARGS[@]}" >/dev/null || exit 2
    echo "[seed-transplant] registry removals=$REMOVE_REGISTRY_FILE"
fi

# Resolve dest to absolute path (allow it to not exist yet)
if [ -d "$DEST" ]; then
    DEST="$(cd "$DEST" && pwd)"
fi

echo "[seed-transplant] source=$PROJECT_ROOT"
echo "[seed-transplant] dest=$DEST"
echo "[seed-transplant] manifest=$MANIFEST"
if [ $LIVING_PROD -eq 1 ]; then
    echo "[seed-transplant] mode=living-prod (deployment-local + domain files preserved)"
fi

# --plan: read-only blast-radius report, then exit. Runs BEFORE the pre-flight
# refusals (uncommitted-changes / running-agent) because those guard MUTATION —
# the plan touches nothing, so a dirty or live destination must not block it.
# It is precisely the tool an operator runs to decide whether a plant is safe,
# so it must work against exactly the destination state a plant would see.
# (P0 keystone,  / . --plan as a promote GATE is P1.5.)
if [ $PLAN -eq 1 ]; then
    if [ ! -d "$DEST" ]; then
        echo "[seed-transplant] --plan needs an existing destination to inspect: $DEST" >&2
        exit 2
    fi
    PLAN_FLAGS=""
    [ $LIVING_PROD -eq 1 ] && PLAN_FLAGS="--living-prod"
    # PROPAGATE the engine's rc — do NOT hardcode `exit 0` here ().
    # The engine encodes its verdict in the exit code (0 SAFE / 20 REVIEW
    # REQUIRED / 21 DO NOT PROMOTE; SSOT comment at _seed_engine.py `plan`
    # dispatch). This line previously read `exit 0`, which discarded that rc and
    # made promote-to-upstream.sh's `|| fail` unreachable for every real verdict:
    # it could only ever fire if bash failed to launch the command at all. Two
    # layers hardcoded 0 while the third called itself a gate.
    #
    # `set -e` is why this needs the explicit capture rather than a bare call:
    # a non-zero rc from the engine would otherwise kill the script here with no
    # diagnostic, turning a legible refusal into an opaque death.
    set +e
    $PYLAUNCH "$SCRIPT_DIR/_seed_engine.py" plan \
        --manifest "$MANIFEST" --source "$PROJECT_ROOT" --dest "$DEST" $PLAN_FLAGS \
        ${REMOVAL_ARGS[@]+"${REMOVAL_ARGS[@]}"}
    PLAN_RC=$?
    set -e
    exit $PLAN_RC
fi

# Step 3: Pre-flight checks
echo "[seed-transplant] Pre-flight checks..."

# 3a. Destination exists or can be created
if [ ! -d "$DEST" ]; then
    if [ $FORCE -eq 1 ]; then
        mkdir -p "$DEST"
        DEST="$(cd "$DEST" && pwd)"
        echo "  Created destination: $DEST"
    else
        echo "  Destination does not exist: $DEST"
        echo "  Run with --force to create it, or create the dir first." >&2
        exit 2
    fi
fi

# FAIL CLOSED (). Two call sites below (3b destination, 3e source)
# both sent stderr to /dev/null and dropped the exit code — so ANY git failure
# produced an empty string that both callers read as "working tree is clean".
# (The old form is DESCRIBED, not quoted: a verbatim copy would be the only
# match left for the very grep that verifies this fix, so the check would flag
# its own documentation — guard-1099.) On this fleet the likeliest failure is
# .git/index.lock contention from a partner's concurrent iteration-commit.sh,
# which makes the check least trustworthy exactly when partners are committing.
#
# Echoes a marker line on failure so the result is NON-empty and every caller's
# existing `[ -n ... ]` test trips into its dirty branch unchanged — the callers
# keep their own semantics (3b REFUSES, 3e only WARNS). --no-optional-locks
# stops the probe contending for index.lock at all; verified by running it on
# git 2.43.0 rather than assumed (the flag was absent from core/scripts before
# this fix). Sanctioned sibling idiom: iteration-commit.sh:492.
git_status_or_dirty() {
    _gs_out="$(git --no-optional-locks -C "$1" status --porcelain 2>&1)" || {
        printf 'git status failed (rc=%s) — treating as DIRTY: %s\n' \
            "$?" "${_gs_out:-<no stderr>}"
        return 0
    }
    printf '%s' "$_gs_out"
}

# 3b. Destination git status
# -e, not -d, at every $DEST/.git test in this file: a linked git WORKTREE has
# a .git FILE (gitdir pointer), and promote-to-upstream --pr plants into one.
# With -d, Step 12.5's auto-commit silently skipped there (731 files left
# uncommitted, empty branch pushed, "No commits between main and promote/…" —
# 2026-08-19 v2.9.3 run 2). git -C works identically in a worktree.
if [ -e "$DEST/.git" ]; then
    if [ -n "$(git_status_or_dirty "$DEST")" ]; then
        if [ $FORCE -eq 1 ]; then
            echo "  WARN: destination has uncommitted changes (--force overriding)"
        else
            echo "  REFUSE: destination has uncommitted changes." >&2
            echo "  Commit or stash, or run with --force." >&2
            exit 3
        fi
    fi
fi

# 3c. Destination session state (running agent at dest)
RUNNING_AT_DEST=0
if [ -d "$DEST/agents" ]; then
    for state_file in "$DEST"/agents/*/session/agent-state; do
        if [ -f "$state_file" ] && grep -q "RUNNING" "$state_file" 2>/dev/null; then
            RUNNING_AT_DEST=1
            echo "  REFUSE: agent RUNNING at $state_file" >&2
        fi
    done
    # Box question too (): agent-state is REDUCER-owned and a worker Body never
    # writes it, so a destination whose only Body is a worker reads IDLE above. Ask the
    # probe about THAT tree; proceed only on a NONE_SEEN verdict printed with exit 1.
    # BUSY (0), UNKNOWN (2), any other exit or a missing probe refuse.
    _bb_rc=0
    _bb_out="$(bash "$SCRIPT_DIR/box-busy.sh" --agents-root "$DEST/agents" 2>/dev/null)" || _bb_rc=$?
    _bb_first="$(printf '%s\n' "$_bb_out" | head -n 1)"
    _bb_ok=0
    case "$_bb_first" in *": NONE_SEEN"*) [ "$_bb_rc" -eq 1 ] && _bb_ok=1 ;; esac
    if [ "$_bb_ok" -ne 1 ]; then
        RUNNING_AT_DEST=1
        echo "  REFUSE: box-busy.sh did not report NONE_SEEN for $DEST/agents (exit $_bb_rc: ${_bb_first:-no output}) — a Body may be running there" >&2
    fi
    unset _bb_rc _bb_out _bb_first _bb_ok
fi
if ls "$DEST"/.active-agent-* >/dev/null 2>&1; then
    RUNNING_AT_DEST=1
    echo "  REFUSE: active-agent binding present at destination" >&2
fi
if [ $RUNNING_AT_DEST -eq 1 ]; then
    echo "  /stop the destination agent before planting (NO --force override)." >&2
    exit 4
fi

# 3d. Domain dirs at destination (info-only)
for d in agents world meta; do
    if [ -d "$DEST/$d" ]; then
        echo "  INFO: $DEST/$d/ exists and will NOT be touched."
    fi
done

# 3e. Source cleanliness (fail closed via git_status_or_dirty — )
if [ -n "$(git_status_or_dirty "$PROJECT_ROOT")" ]; then
    echo "  WARN: source has uncommitted changes — seed will include uncommitted modifications."
fi

# Step 3.5: Source publishability gate (preflight)
# Six publishability invariants run as a single aggregated check. Any FAIL
# refuses the plant — the bad source state must be fixed first, not
# carried into the destination. The --skip-preflight flag is an emergency
# override that requires a written justification (audited to stderr).
# See world/knowledge/tree/system/publication-pipeline.md for the gate
# inventory and rb-1108/1109/1110 for the lessons that motivated each gate.
if [ -n "$SKIP_PREFLIGHT_JUSTIFICATION" ]; then
    echo "[seed-transplant] Source publishability gate SKIPPED via --skip-preflight" >&2
    echo "  Justification: $SKIP_PREFLIGHT_JUSTIFICATION" >&2
    echo "  Timestamp: $(date -Iseconds)" >&2
    echo "  source=$PROJECT_ROOT  dest=$DEST" >&2
    echo "  (override is a last resort, never routine — preflight protects the public repo from broken-source promotions)" >&2
else
    echo "[seed-transplant] Running source publishability gate..."
    set +e
    bash "$SCRIPT_DIR/seed-preflight.sh" --quiet
    PREFLIGHT_RC=$?
    set -e
    if [ $PREFLIGHT_RC -ne 0 ]; then
        echo "" >&2
        echo "[seed-transplant] REFUSE: source publishability gate FAILED" >&2
        echo "  Re-run \`bash $SCRIPT_DIR/seed-preflight.sh\` for full per-check output." >&2
        echo "  Fix the failing checks at source, then re-attempt promotion." >&2
        echo "  Emergency override: re-run with --skip-preflight \"<justification>\" (audited to stderr)." >&2
        exit 7
    fi
    echo "  PASS: 6/6 publishability checks green"
fi

# Step 4: Build copy plan
# Don't merge stderr into PLAN (would break JSON parse). Capture stderr to a
# tempfile for diagnostic display on failure. set +e around the substitution
# is defensive against bash's varied set -e behavior with command substitution.
echo "[seed-transplant] Building copy plan..."
ERR_LOG="$(mktemp 2>/dev/null || echo "/tmp/seed-transplant-err.$$")"
set +e
PLAN="$($PYLAUNCH "$SCRIPT_DIR/_seed_engine.py" build-plan --manifest "$MANIFEST" --source "$PROJECT_ROOT" 2>"$ERR_LOG")"
RC=$?
set -e
if [ $RC -ne 0 ]; then
    echo "[seed-transplant] build-plan failed (rc=$RC):" >&2
    cat "$ERR_LOG" >&2
    rm -f "$ERR_LOG"
    exit 5
fi
rm -f "$ERR_LOG"
N_FILES="$(echo "$PLAN" | $PYLAUNCH -c "import sys,json; d=json.load(sys.stdin); print(len(d['files']))")"
N_TRANSFORMED="$(echo "$PLAN" | $PYLAUNCH -c "import sys,json; d=json.load(sys.stdin); print(sum(1 for f in d['files'] if f['transformations']))")"
N_PENDING="$(echo "$PLAN" | $PYLAUNCH -c "import sys,json; d=json.load(sys.stdin); print(sum(1 for f in d['files'] if f['pending_template_skip']))")"

echo "  $N_FILES files to copy"
echo "  $N_TRANSFORMED files with transformations"
if [ "$N_PENDING" -gt 0 ]; then
    echo "  WARN: $N_PENDING files have pending_template — will use inline+global transforms only"
    # NAME them (). A count alone reads as "N files did not promote",
    # which is the opposite of what pending_template does: the file_replace is
    # dropped and the file falls through to the chain. Naming the files lets a
    # reader check the residual instead of inferring a freeze that never happened.
    echo "$PLAN" | $PYLAUNCH -c "
import sys, json
d = json.load(sys.stdin)
pend = [f['rel_path'] for f in d['files'] if f['pending_template_skip']]
for p in pend[:10]:
    print(f'    ~ {p}')
if len(pend) > 10:
    print(f'    ... and {len(pend)-10} more')"
fi

# Step 5: Dry-run exit
if [ $DRY_RUN -eq 1 ]; then
    echo "[seed-transplant] Dry run complete. Re-run without --dry-run to apply."
    if [ $DO_DIFF -eq 1 ] && [ -e "$DEST/.git" -o -d "$DEST/CLAUDE.md" -o -d "$DEST/core" ]; then
        $PYLAUNCH "$SCRIPT_DIR/_seed_engine.py" diff --manifest "$MANIFEST" --source "$PROJECT_ROOT" --dest "$DEST"
    fi
    exit 0
fi

# Step 6: User confirmation (skip if --force or --yes)
if [ $FORCE -eq 0 ] && [ $DO_YES -eq 0 ]; then
    echo ""
    echo "Proceed with seed-plant to $DEST ? [y/N]"
    if [ ! -t 0 ]; then
        echo "  stdin is not a terminal and --yes was not passed. Aborting (pass --yes or --force)." >&2
        exit 2
    fi
    read -r ANSWER
    case "$ANSWER" in
        y|Y|yes|YES) ;;
        *) echo "Aborted."; exit 0 ;;
    esac
fi

# Step 7: Backup
if [ $NO_BACKUP -eq 0 ]; then
    echo "[seed-transplant] Backing up destination framework files..."
    BACKUP_JSON="$($PYLAUNCH "$SCRIPT_DIR/_seed_engine.py" backup --manifest "$MANIFEST" --source "$PROJECT_ROOT" --dest "$DEST")"
    BACKUP_DIR="$(echo "$BACKUP_JSON" | $PYLAUNCH -c "import sys,json; print(json.load(sys.stdin)['backup_dir'])")"
    echo "  Backup: $BACKUP_DIR"
fi

# Step 8: Staged copy
echo "[seed-transplant] Copying + transforming to staging..."
# --living-prod: preserve deployment-local + dest-owned files that already exist
# at the destination (do not stage the source's version over them). Mirrors the
# clean-cruft flag threading at Step 10 (Bug #1 — copy/swap previously ignored it).
COPY_EXTRA_FLAGS=""
if [ $LIVING_PROD -eq 1 ]; then
    COPY_EXTRA_FLAGS="--preserve-deployment-local"
fi
COPY_JSON="$($PYLAUNCH "$SCRIPT_DIR/_seed_engine.py" copy-staged --manifest "$MANIFEST" --source "$PROJECT_ROOT" --dest "$DEST" $COPY_EXTRA_FLAGS)"
echo "$COPY_JSON" | $PYLAUNCH -c "
import sys, json
d = json.load(sys.stdin)
print(f\"  staged: {d['staged']}, transformed: {d['transformed']}, binary: {d['binary']}\")
if d['pending_skip']:
    print(f\"  pending_template (used chain fallback): {len(d['pending_skip'])} files\")
preserved = d.get('preserved_deployment_local', [])
if preserved:
    print(f\"  preserved (living-prod, dest kept): {len(preserved)}\")
    for pf in preserved[:10]:
        print(f\"    + {pf}\")
    if len(preserved) > 10:
        print(f\"    ... and {len(preserved)-10} more\")"

# Step 9: Atomic swap
echo "[seed-transplant] Swapping staged files into place..."
# Defensive stderr-capture + explicit rc-check (mirrors the build-plan block
# above, L173-184). Without it, an engine crash that exits non-zero AFTER the
# moves land (a post-move cleanup/stat step raising, esp. on Windows) sends its
# traceback to STDERR — which the stdout-only $(...) capture drops — and the
# top-of-file `set -e` kills the wrapper SILENTLY before [moved: N] and before
# --commit. The operator then sees a scary mid-swap death on a tree that is
# actually fully swapped, with NO diagnostic (; v2.1.1 prod promotion
# 2026-07-05). Capture stderr, check rc, fail LOUD with the named diagnostic,
# and distinguish engine-crash-after-swap (exit 8) from per-file swap failures
# (exit 6) — both resolved in the rc-check block below by parsing stdout
# (: the exit-6 path was previously unreachable dead code).
SWAP_ERR="$(mktemp 2>/dev/null || echo "/tmp/seed-transplant-swaperr.$$")"
set +e
SWAP_JSON="$($PYLAUNCH "$SCRIPT_DIR/_seed_engine.py" swap --dest "$DEST" 2>"$SWAP_ERR")"
SWAP_RC=$?
set -e
if [ $SWAP_RC -ne 0 ]; then
    # Distinguish a PARTIAL swap (per-file failures) from an engine crash by
    # parsing stdout: the engine prints a structured result with failures[]
    # THEN exits 1 (swap dispatch, _seed_engine.py L1721-1722), whereas a
    # pre-print crash (the pre-move "No staging dir" SystemExit at do_swap L502,
    # or any traceback) leaves stdout empty/unparseable. : the old
    # blanket `exit 8` labeled EVERY non-zero rc a post-move crash — so the
    # per-file-failure exit-6 branch (formerly below) was unreachable and a
    # genuine partial swap printed the misleading "moves may have FULLY
    # COMPLETED" diagnostic. -1 = no parseable structured result.
    SWAP_NFAIL="$(echo "$SWAP_JSON" | $PYLAUNCH -c "
import sys, json
try:
    d = json.load(sys.stdin)
    print(len(d.get('failures', [])) if isinstance(d, dict) else -1)
except Exception:
    print(-1)" 2>/dev/null)"
    SWAP_NFAIL="${SWAP_NFAIL:--1}"
    if [ "$SWAP_NFAIL" -gt 0 ]; then
        # Structured result with per-file failures — a PARTIAL swap. The moves
        # did NOT all complete; the failing files are listed. This is the
        # (previously unreachable) exit-6 path, now correctly reached + labeled.
        echo "[seed-transplant] swap reported $SWAP_NFAIL per-file FAILURE(s) (rc=$SWAP_RC): a PARTIAL swap, NOT an engine crash — the moves did NOT all complete:" >&2
        echo "$SWAP_JSON" | $PYLAUNCH -c "import sys,json; [print('   ', f['rel_path'], ':', f['error']) for f in json.load(sys.stdin)['failures']]" >&2
        echo "[seed-transplant] Resolve the file locks/permissions above and re-run; verify state with:" >&2
        echo "                  bash \"$SCRIPT_DIR/seed-verify.sh\" \"$DEST\"" >&2
        rm -f "$SWAP_ERR"
        exit 6
    fi
    # No parseable structured result — the engine crashed BEFORE printing (the
    # pre-move SystemExit, or a traceback). The moves may have FULLY COMPLETED
    # or not started at all; seed-verify is the arbiter.
    echo "[seed-transplant] swap ENGINE exited non-zero (rc=$SWAP_RC) after the [Swapping...] step." >&2
    echo "[seed-transplant] This is an engine-crash-during/after-swap, NOT a per-file swap failure." >&2
    echo "[seed-transplant] The file moves may have FULLY COMPLETED — do NOT assume corruption; verify:" >&2
    echo "                  bash \"$SCRIPT_DIR/seed-verify.sh\" \"$DEST\"   (0 FAILS = tree is intact)" >&2
    echo "[seed-transplant] engine stderr diagnostic follows (names the failing step):" >&2
    cat "$SWAP_ERR" >&2
    rm -f "$SWAP_ERR"
    exit 8
fi
rm -f "$SWAP_ERR"
MOVED="$(echo "$SWAP_JSON" | $PYLAUNCH -c "import sys,json; print(json.load(sys.stdin)['moved'])")"
echo "  moved: $MOVED"
# rc==0 guarantees failures==0 (the engine exits non-zero on ANY per-file
# failure — swap dispatch above), so the former `if N_FAIL>0 -> exit 6` block
# here was unreachable; its logic is folded into the rc-check above ().
# Non-fatal post-move staging-cleanup error (moves already succeeded; only the
# staging-dir removal hiccupped). Surfaced by the engine as a NAMED field rather
# than silently swallowed ( fail-loud). Warn; do not fail the swap.
STAGING_ERR="$(echo "$SWAP_JSON" | $PYLAUNCH -c "import sys,json; print(json.load(sys.stdin).get('staging_cleanup_error') or '')" 2>/dev/null)"
if [ -n "$STAGING_ERR" ]; then
    echo "  WARN: post-move staging cleanup reported: $STAGING_ERR" >&2
    echo "        (moves succeeded; the .seed-staging dir may need manual removal)" >&2
fi

# Step 10: Clean cruft
if [ $NO_CLEAN_CRUFT -eq 0 ]; then
    echo "[seed-transplant] Cleaning cruft at destination..."
    CRUFT_EXTRA_FLAGS=""
    if [ $LIVING_PROD -eq 1 ]; then
        CRUFT_EXTRA_FLAGS="--preserve-deployment-local"
    fi
    CRUFT_JSON="$($PYLAUNCH "$SCRIPT_DIR/_seed_engine.py" clean-cruft --manifest "$MANIFEST" --dest "$DEST" $CRUFT_EXTRA_FLAGS)"
    echo "$CRUFT_JSON" | $PYLAUNCH -c "
import sys, json
d = json.load(sys.stdin)
if d['removed']:
    print(f\"  removed: {len(d['removed'])}\")
    for r in d['removed'][:10]:
        print(f\"    - {r}\")
    if len(d['removed']) > 10:
        print(f\"    ... and {len(d['removed'])-10} more\")
else:
    print('  no cruft found')
skipped = d.get('skipped_preserved', [])
if skipped:
    print(f\"  preserved (living-prod): {len(skipped)}\")
    for s in skipped[:10]:
        print(f\"    + {s}\")
    if len(skipped) > 10:
        print(f\"    ... and {len(skipped)-10} more\")"
fi

# Step 10.5: Remove orphans — files at destination that are NOT in the
# manifest-resolved include set (i.e. removed from source since last plant).
# This gives the destination true mirror semantics: source = dev, destination = prod.
echo "[seed-transplant] Removing orphans at destination..."
ORPHAN_JSON="$($PYLAUNCH "$SCRIPT_DIR/_seed_engine.py" remove-orphans --manifest "$MANIFEST" --source "$PROJECT_ROOT" --dest "$DEST" ${REMOVAL_ARGS[@]+"${REMOVAL_ARGS[@]}"})"
echo "$ORPHAN_JSON" | $PYLAUNCH -c "
import sys, json
d = json.load(sys.stdin)
a = d.get('archive') or {}
if d['removed']:
    print(f\"  removed: {len(d['removed'])} orphan(s)\")
    for r in d['removed'][:10]:
        print(f\"    - {r}\")
    if len(d['removed']) > 10:
        print(f\"    ... and {len(d['removed'])-10} more\")
    # An archive nobody can find is not an archive — always print the path
    # and the receipt location (archive-before-delete.md step 6, ).
    if a.get('archived'):
        print(f\"  archived {a.get('count')} file(s), {a.get('bytes')} byte(s) BEFORE deletion\")
        print(f\"    graveyard: {a.get('path')}\")
        print(f\"    receipt:   {a.get('path')}/RECEIPT.json\")
elif a.get('archived') and not a.get('verified'):
    # Fail-CLOSED fired: orphans were found but the archive did not verify,
    # so nothing was deleted. This is the safe outcome, but it is NOT a
    # no-op and must never read like one.
    print('  WARNING: orphans found but the pre-delete archive FAILED to verify')
    print('           -> NOTHING was deleted (fail-closed). Orphans remain at destination.')
    for f in (a.get('failures') or [])[:10]:
        print(f\"    ! {f.get('stage')}: {f.get('path')} — {f.get('error')}\")
    print(f\"    partial archive: {a.get('path')}\")
else:
    print('  no orphans found')
"

# Step 11: Handle git (init only — commit happens AFTER post-actions so
# their outputs land in the same commit as the planted files)
if [ $FRESH_GIT -eq 1 ]; then
    echo "[seed-transplant] Re-initializing git at destination..."
    rm -rf "$DEST/.git"
    git -C "$DEST" init -q
fi

# Step 12: Post-copy actions (MUST run before auto-commit — post-action A1
# regenerates _tree.yaml at destination, and previously its output landed as
# an uncommitted change after the commit had already fired. rb-1109-derived
# fix 2026-05-20.)
echo "[seed-transplant] Running post-copy actions..."
$PYLAUNCH "$SCRIPT_DIR/_seed_postactions.py" --manifest "$MANIFEST" --dest "$DEST" --source "$PROJECT_ROOT" || true

# Step 12.5: Auto-commit (runs AFTER post-actions so regenerated files are
# captured in the commit)
if [ $DO_COMMIT -eq 1 ] && [ -e "$DEST/.git" ]; then
    # Step 12.4: Confidentiality scan of the STAGED destination tree ().
    # Everything that lands here is about to be committed to a repo whose every
    # merge republishes the seed tarball, and the only older check (the project-term
    # blocklist, seed-preflight check 1) reads the SOURCE before the transforms:
    # nothing looked at the PLANTED output, which is how private data reached the
    # staging repo. This scans every file of the destination as it will be
    # committed -- including the destination's own preserved files, which is how a
    # client registry entry stayed published -- and runs BEFORE `git add -A`, so a
    # refusal leaves nothing staged. The wrapper's --gate mode owns the exit-code
    # mapping (0 / 12 BLOCKED / 13 everything else), so a missing or crashing
    # scanner can only ever refuse here, never pass. There is no flag to skip it.
    # The deployment's own sentinels (the world overlay's `sentinels:`: owner, handle, workspace directory) ride
    # this same scan as an optional term source (): the registry cannot name them, and one instrument
    # keeps one verdict. An absent list is a declared zero in the scan's summary, never a silent skip.
    echo "[seed-transplant] Scanning the staged tree for private data (confidentiality-scan)..."
    set +e
    bash "$SCRIPT_DIR/confidentiality-scan.sh" --gate "$DEST" --source "$PROJECT_ROOT"
    SCAN_RC=$?
    set -e
    case $SCAN_RC in
        0)  echo "  PASS: confidentiality scan CLEAN" ;;
        12) echo "[seed-transplant] REFUSE: the staged tree carries private data (confidentiality scan BLOCKED, g-115-13015)." >&2
            echo "  Nothing was staged or committed. Remove or redact the findings listed above at the SOURCE and re-plant;" >&2
            echo "  there is no override for these classes (core/config/conventions/confidentiality-scan.md)." >&2
            exit 12 ;;
        *)  echo "[seed-transplant] REFUSE: the confidentiality scan could not produce a verdict (rc=$SCAN_RC, g-115-13015)." >&2
            echo "  A verdict that cannot be read is not a pass. Nothing was staged or committed." >&2
            exit 13 ;;
    esac
    # Step 12.45: Domain purity of the STAGED destination tree. The scan above refuses PRIVATE
    # data and deliberately lets public deployment names and domain vocabulary through, and every
    # other domain check reads the SOURCE before the transforms, skips the source's own id and
    # honors the exemption marker. This gate compares the tree `git add -A` is about to stage with
    # the destination's own HEAD (or --purity-baseline) and refuses a plant that raises ANY domain
    # term's count: the backlog already in the seed is tolerated, a new mention is not. A destination
    # with no commit yet, or whose baseline never received a plant, has no baseline and passes,
    # loudly. The wrapper's --gate mode owns the exit-code mapping (0 / 14 BLOCKED / 15 everything
    # else), so a missing or crashing gate can only ever refuse here. There is no flag to skip it.
    echo "[seed-transplant] Comparing the staged tree's domain vocabulary with the destination at ${PURITY_BASELINE:-HEAD} (seed-purity-gate)..."
    set +e
    bash "$SCRIPT_DIR/seed-purity-gate.sh" --gate "$DEST" --source "$PROJECT_ROOT" \
        ${PURITY_BASELINE:+--baseline "$PURITY_BASELINE"}
    PURITY_RC=$?
    set -e
    case $PURITY_RC in
        0)  echo "  PASS: see the gate's verdict above" ;;
        14) echo "[seed-transplant] REFUSE: the plant would add domain vocabulary to the seed (seed-purity-gate BLOCKED)." >&2
            echo "  Nothing was staged or committed, but the planted files are still in $DEST's working tree" >&2
            echo "  (git -C \"$DEST\" status --short): commit nothing there. Pay for each new mention listed above" >&2
            echo "  at the SOURCE (remove it, remove an older one, or add a seed-manifest transform that scrubs it)" >&2
            echo "  and re-plant." >&2
            exit 14 ;;
        *)  echo "[seed-transplant] REFUSE: the domain purity gate could not produce a verdict (rc=$PURITY_RC)." >&2
            echo "  A verdict that cannot be read is not a pass. Nothing was staged or committed, but the planted" >&2
            echo "  files are still in $DEST's working tree (git -C \"$DEST\" status --short): commit nothing there." >&2
            exit 15 ;;
    esac
    echo "[seed-transplant] Committing planted files at destination..."
    # SAFE bare add-A + commit (reviewed ): $DEST is a fresh/re-init'd
    # (Step 11) single-purpose publication target, NOT the live shared
    # multi-agent tree. No concurrent autonomous agent stages WIP in $DEST, so
    # guard-741's whole-index-sweep hazard (which motivated the pathspec scoping
    # in iteration-commit.sh:1105 / release.sh Step 9) does not apply here; the
    # transplant intends to capture ALL planted + post-action files in one commit.
    git -C "$DEST" add -A
    # : carry the executable bit at the GIT level, now that the add has
    # staged the planted files. The copy step's chmod carry () is only
    # as real as the filesystem: on a Windows clone (core.fileMode=false) it is
    # a silent no-op, and `git add` records every NEW file at 100644 while the
    # copy counters still say "carried" -- measured on the v2.12.47 hop, 15
    # files. The index mode is the one that propagates, so set it there
    # directly (`git update-index --chmod=+x`) and re-read the index to prove
    # it. Fail CLOSED (exit 11 — see the EXIT CODES block): a plant that cannot
    # prove its modes must not commit them. stderr goes to a file, not a `2>&1`
    # capture, so the JSON parse below never reads hook chatter as data
    # (guard-659 shape).
    CARRY_ERR="$(mktemp)"
    set +e
    CARRY_JSON="$($PYLAUNCH "$SCRIPT_DIR/_seed_engine.py" carry-exec-bits --source "$PROJECT_ROOT" --dest "$DEST" 2>"$CARRY_ERR")"
    CARRY_RC=$?
    set -e
    if [ $CARRY_RC -ne 0 ]; then
        echo "[seed-transplant] FAIL: exec-bit carry into the destination index failed (rc=$CARRY_RC, g-360-16):" >&2
        printf '%s\n' "$CARRY_JSON" | tail -8 >&2
        tail -5 "$CARRY_ERR" >&2
        rm -f "$CARRY_ERR"
        exit 11
    fi
    rm -f "$CARRY_ERR"
    echo "$CARRY_JSON" | $PYLAUNCH -c 'import sys, json; d = json.load(sys.stdin); print("[seed-transplant] exec bits in destination index: %s set to 100755, %s already executable, %s source-executable path(s) not planted" % (d.get("updated", 0), d.get("already_executable", 0), d.get("not_in_dest", 0)))'
    TS="$(date +%Y-%m-%d)"
    # Generic, public-safe commit message — source path / repo name MUST NOT
    # appear here. The destination is a publication target; commits show on
    # the public GitHub home page.
    # SIGNATURE-COUPLED (): the `chore: sync framework` PREFIX is the
    # transplant-baseline signature that promotion-preflight.py greps
    # (`--grep=^chore: sync framework`, ~L144) to find this commit for the
    # recency-shadow guard (, rb-4253). Changing the prefix words here
    # silently degrades that guard to raw per-file timestamps. verify-learning
    # Section TCS asserts this literal stays in sync with the reader — keep both
    # in step.
    # CAPTURE the commit rc — do NOT `|| echo "(nothing to commit)"` ().
    # A non-zero rc here has TWO OPPOSITE causes and the old line collapsed them:
    #   - empty staging area  -> the plant was a genuine no-op (benign)
    #   - pre-commit hook REFUSED -> every planted file IS staged and was rejected
    # Conflating them discards the only signal that the payload did not land, and
    # because this was the last statement in the `if`, seed-transplant exited 0 —
    # which is what kept promote-to-upstream.sh's own `|| fail "seed plant failed"`
    # (its line 287) permanently dead. Same shape as the --plan verdict defect
    # fixed by ; this is that defect on the --commit path.
    #
    # DISCRIMINATOR: `git diff --cached --quiet` exits 0 when NOTHING is staged
    # and 1 when staged changes remain. Run it AFTER the failed commit — a hook
    # refusal leaves the index fully intact, an empty index stays empty.
    # Second paragraph = the hot-path size-budget override trailer ().
    # A plant legitimately REPLACES the destination's hot-path files with the
    # upstream versions, which may be larger; without the trailer the
    # destination's own core/githooks/commit-msg would refuse the plant. The
    # SUBJECT line above is unchanged, so the `^chore: sync framework` grep
    # still finds this commit.
    # FRAMEWORK_WRITE_OVERRIDE: on a destination whose registry entry names a
    # `framework_origin`, pre-commit Gate 15 refuses every local framework
    # commit — this plant IS the sanctioned framework writer, so it carries the
    # override (logged as an override firing, never silent).
    # Neutral author AND committer identity (). Left to git's own
    # resolution a plant commit carries whoever runs it: the box's host name when
    # no identity is configured, a personal address when one is, and a commit
    # identity is permanent once pushed. The env vars beat any user.name /
    # user.email in the destination or global config, and there is no override:
    # the identity is a fixed, non-routable noreply pair.
    SEED_COMMIT_NAME="Framework Seed"
    SEED_COMMIT_EMAIL="noreply@framework-seed.invalid"
    set +e
    COMMIT_OUT="$(FRAMEWORK_WRITE_OVERRIDE="seed-transplant plant — the promotion train is the sanctioned framework writer" \
        GIT_AUTHOR_NAME="$SEED_COMMIT_NAME" GIT_AUTHOR_EMAIL="$SEED_COMMIT_EMAIL" \
        GIT_COMMITTER_NAME="$SEED_COMMIT_NAME" GIT_COMMITTER_EMAIL="$SEED_COMMIT_EMAIL" \
        git -C "$DEST" commit -m "chore: sync framework ($TS)" \
        -m "size-budget-override: framework seed plant — hot-path files track the upstream versions" -q 2>&1)"
    COMMIT_RC=$?
    set -e
    if [ $COMMIT_RC -eq 0 ]; then
        # Capturing the output means a SUCCESSFUL commit's hook chatter (warnings,
        # advisories) no longer reaches the terminal on its own. Re-emit it, or
        # this fix would trade a swallowed failure for a swallowed warning.
        # Explicit `if`, not `[ -n ... ] && printf`. The && form is safe here
        # (measured: set -e tolerates a short-circuited && list), but this whole
        # fix exists because a terse shell construct swallowed a signal — a
        # second subtlety in the same block is the wrong thing to leave behind.
        if [ -n "$COMMIT_OUT" ]; then printf '%s\n' "$COMMIT_OUT"; fi
    else
        # CAPTURE the discriminator's rc — do NOT use it as a bare `if` condition.
        # It answers three ways, not two: 0 = index empty (benign no-op), 1 = staged
        # changes remain (a real refusal), anything else = git could NOT answer
        # (measured: 129 outside a repo; the index-lock and unborn-HEAD cases both
        # correctly return 1). A bare `if` collapses the third case into the second,
        # which printed "with 0 file(s) STILL STAGED" — a self-contradiction inside
        # the branch that exists BECAUSE files are staged, since the count comes from
        # a second command whose stderr is also discarded. The fail direction was
        # safe (still exit 9, still refuse), but  happened because a
        # message asserted the opposite of what occurred; reproducing that class in
        # the fix for it is not acceptable. (fresh-eyes-code, msg-20260731-203713.)
        set +e
        git -C "$DEST" diff --cached --quiet 2>/dev/null
        STAGED_RC=$?
        set -e
        if [ $STAGED_RC -eq 0 ]; then
            echo "  (nothing to commit — staging area empty, plant was a no-op)"
        else
            if [ $STAGED_RC -eq 1 ]; then
                N_STAGED="$(git -C "$DEST" diff --cached --name-only 2>/dev/null | wc -l | tr -d ' ')"
                STAGED_DESC="$N_STAGED file(s) STILL STAGED"
            else
                # Say what is actually known. An unknown count is not zero.
                STAGED_DESC="staged state UNKNOWN (git diff --cached exited $STAGED_RC)"
            fi
            echo "[seed-transplant] ERROR: commit REFUSED (rc=$COMMIT_RC) with $STAGED_DESC." >&2
            echo "[seed-transplant] This is NOT an empty diff — the payload was rejected, almost certainly by a destination pre-commit hook." >&2
            echo "[seed-transplant] Destination commit output follows:" >&2
            printf '%s\n' "$COMMIT_OUT" >&2
            echo "[seed-transplant] The plant did NOT land. Refusing to report success (g-115-3481)." >&2
            exit 9
        fi
    fi
fi

# Step 13: Verification
echo "[seed-transplant] Running verification..."
# The verify rc is this plant's verdict and MUST propagate. This line previously
# read `|| echo "  (verification reported issues — see above)"`, which made
# seed-transplant exit 0 on a plant its OWN verifier had just failed ().
# --expect-commit tells seed-verify that a commit was supposed to land here, which
# turns a post-plant dirty tree from "expected" into a hard FAIL.
EXPECT_FLAG=""
if [ $DO_COMMIT -eq 1 ] && [ -e "$DEST/.git" ]; then
    EXPECT_FLAG="--expect-commit"
fi
# Forward the SAME manifest this plant used. Omitting it made seed-verify fall
# back to the default manifest, so a plant driven by any non-default manifest was
# graded against a file list it never intended to copy — Check 1 reported the
# whole default include set "missing" and Check 6 failed on an unplanted
# prerequisite script. That mis-grading was INVISIBLE while the verify rc was
# swallowed one line below; propagating the rc (above) turns it fatal, so the
# forwarding is part of the same fix, not an unrelated tidy-up.
set +e
bash "$SCRIPT_DIR/seed-verify.sh" "$DEST" --manifest "$MANIFEST" $EXPECT_FLAG
VERIFY_RC=$?
set -e
if [ $VERIFY_RC -ne 0 ]; then
    echo "[seed-transplant] ERROR: post-plant verification FAILED (rc=$VERIFY_RC) — see the checks above." >&2
    echo "[seed-transplant] Refusing to report success on a plant its own verifier rejected (g-115-3481)." >&2
    exit 10
fi

echo "[seed-transplant] DONE. Planted $MOVED files to $DEST"
