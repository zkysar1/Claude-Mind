#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-14. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
# aspirations-update-goal — daemon-aware wrapper (PR 7f → 7j).
#
# Hot path:
#   1. Skinny PROJECT_ROOT resolve (no _paths.sh)
#   2. Parse args (positional goal_id, field, value + override flags)
#   3. JSON-encode value via py -3 (mirrors aspirations.py parse_value)
#   4. POST /v1/aspirations/update-goal with overrides mapped to headers
#   5. On 200, print `goal` field from response to stdout (matches legacy
#      `json.dumps(goal, indent=2, ensure_ascii=False)`)
#
# As of PR 7j the daemon handles every field write end-to-end,
# INCLUDING Layer-D auto-
# Unblock filing on defer-time capability blocks. The old capability_blocked
# fallback was retired — the daemon now files the Unblock atomically with
# the refusal under the same aspirations.jsonl lock and surfaces
# `filed_unblock_id` in the 400 response body.
#
# ── WRITING A NARRATIVE FIELD? USE goal-field-append.sh INSTEAD ────────────
# This wrapper REPLACES the field. For the prose fields that accumulate across
# sessions and contributors — progress_note, outcome_note, description — a
# plain set is destructive by default, and the loss is invisible at the call
# site: the write returns rc=0 with the full record echoed either way.
#
#   bash core/scripts/goal-field-append.sh [--source world|agent] \
#        <goal-id> <field> <marker> [--value-file <path> | --value-stdin]
#
# That script exists for exactly this and carries what a hand-rolled
# read-modify-write cannot: a CAS conflict check (the value moving under you
# between read and write), post-state verification (post_len + delta +
# confirm_read:agreed), and marker-keyed idempotency so a retry cannot
# double-paste. Note rc=0 with `changed:false` means NOTHING was written —
# never read the exit code as "landed" (guard-3381).
#
# The field-shrink guard below does NOT cover this: it fires on the SHRINK
# direction past a 25% floor, so a same-size or modestly-smaller replacement —
# the ordinary addendum-clobber — passes it silently (guard-5228, which
# measured four clobbers in one session).
#
# Do NOT "fix" this by adding an --append flag here. That was considered and
# rejected (guard-2525 / guard-2460 / guard-1047 / guard-1488): this wrapper
# hand-rolls its parser, and a distinct script name cannot be swallowed by a
# flag-parsing arm. Rationale lives in goal-field-append.sh's own header.
#
# HARD LIMIT: if the field has a concurrent CROSS-BOX writer, neither this
# wrapper nor goal-field-append.sh can win — the loss happens at the sync
# merge, between the read and the write, and local .history never captures a
# pre-image. Move the content to an append-only channel (a board post) and
# reference it from the field instead (guard-5234).
set -euo pipefail

# --- Skinny PROJECT_ROOT resolve ------------------------------------------
_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# --- Mind-store write guard ( OUTCOME 3) -----------------------
# Researcher (and unmarked-default-researcher) subagent contexts are refused
# before any store write; fail-open on identification error AND on an absent
# guard script (a sandbox copy or a half-promoted tree, ). Role rule:
# core/config/conventions/agent-spawning.md. One shared module (guard-2676).
if [ -f "$CORE_ROOT/scripts/subagent-write-guard.sh" ] \
   && ! bash "$CORE_ROOT/scripts/subagent-write-guard.sh" "$0"; then exit 3; fi

# Normalize --goal/--goal-id flag aliases → positional goal id (rewrites $@).
# SSOT for the dual-accept goal-id contract; verify-learning enforces that this
# wrapper sources the normalizer (12-wrapper coverage grep). Restored 2026-05-29
# — dropped by a prior daemon cutover, which silently broke dual-accept and the
# verify-learning normalizer-coverage check.
GOAL_NORMALIZE_TARGET=positional source "$CORE_ROOT/scripts/_goal-arg-normalize.sh"

# Shared unknown-flag refusal (). Sourced BEFORE _runtime.sh so the
# refusal is cheap and cannot be masked by a daemon failure.
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_argv_strict.sh"
# ONE literal, referenced by BOTH the --help arm and the refusal (
# fresh-eyes F-002). These were two copies until the review: the helper's own
# comment asserted they came from one, which was simply false, and two strings
# that must agree are the drift surface the refusal exists to remove.
_ACCEPTED_FLAGS="--source --force-defer --override-agent-match --override-uncommitted --cross-lane --override-missing-artifact --override-residual --override-shrink --override-title --override-net-backoff --blocker-ref --force-unstructured-defer --override-blocker-gate --allow-new-field --value-stdin --override-narrative-replace --outcome-note --outcome-note-file --ledger-evidence --ledger-verdict --commit-sha --expect-sha256"

# --- Parse args -----------------------------------------------------------
SOURCE_VAL="world"
FORCE_DEFER=""
OVERRIDE_UNCOMMITTED=""
OVERRIDE_MISSING_ARTIFACT=""
OVERRIDE_RESIDUAL=""
OVERRIDE_SHRINK=""
OVERRIDE_TITLE=""
OVERRIDE_NET_BACKOFF=""
BLOCKER_REF=""
FORCE_UNSTRUCTURED_DEFER=""
OVERRIDE_BLOCKER_GATE=""
ALLOW_NEW_FIELD=""
CROSS_LANE=""
VALUE_STDIN=""
OUTCOME_NOTE=""
OUTCOME_NOTE_FILE=""
LEDGER_EVIDENCE=""
LEDGER_VERDICT=""
COMMIT_SHA=""
EXPECT_SHA256=""
declare -a PASSTHROUGH=()
declare -a PASSTHROUGH_SOURCE=()
declare -a POSITIONALS=()

# Value-arg pattern: "${2-}" + safe shift handle the no-value case under
# set -u (see _runtime.sh "Convention: value-arg parsing under set -u").
while [[ $# -gt 0 ]]; do
    case "$1" in
        --source)
            SOURCE_VAL="${2-}"
            PASSTHROUGH_SOURCE=(--source "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --force-defer)
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            FORCE_DEFER="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --override-agent-match)
            # : wrong-context flag on the defer path (it is the
            # CREATE_BLOCKER bypass). Enumerated here so the flag+value pair is
            # CONSUMED as a pair and the daemon can redirect the caller to
            # --force-defer. Does NOT honor the defer bypass.
            # Comment corrected : the original said this kept argparse
            # able to recognize the flag "instead of the bare -* fallback dropping
            # the value into POSITIONALS". There is no argparse — the 2026-05-14
            # cutover deleted it — and the bare -* arm no longer drops anything;
            # it refuses (below). The ENUMERATION is still load-bearing, because
            # without it this flag's VALUE would be the token that gets refused.
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --override-uncommitted)
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            OVERRIDE_UNCOMMITTED="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --cross-lane)
            # : bypass the cross-lane TAKEOVER guard
            # (status->in-progress / claimed_by on another agent's goal).
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            CROSS_LANE="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --override-missing-artifact)
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            OVERRIDE_MISSING_ARTIFACT="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --override-residual)
            # : bypass the Layer-B residual-work completion gate
            # (outcome_note names undone work, no live carrier cited).
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            OVERRIDE_RESIDUAL="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --override-title)
            # Write a title that breaks a REFUSING rule of the goal-title
            # standard (core/config/conventions/goal-titles.md). Rules that
            # only warn never refuse, so this is needed only for a rule listed
            # in refuse_rules of core/config/goal-titles.yaml.
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            OVERRIDE_TITLE="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --override-shrink)
            # : bypass the field-shrink guard (a description /
            # outcome_note write dropping to under 25% of its current length,
            # when that length exceeds 2000 chars). Deliberate condense only.
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            OVERRIDE_SHRINK="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --override-net-backoff)
            # Lifts the daemon's net-backoff gate (Layer 0g, gates/net_backoff.py)
            # for one write; goal-precondition-set.py passes it with its own
            # --override-net-backoff so the client and daemon gates agree.
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            OVERRIDE_NET_BACKOFF="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --outcome-note)
            # : companion outcome_note riding a status write — the
            # daemon lands both fields in ONE locked RMW (one S3 PUT instead
            # of the measured 2-call close ritual). Only valid with
            # <field>=status; refused otherwise below.
            # A one-word --flag here is a flag swallowed as the note: on
            # 2026-11-13 13:52:06Z (, a reducer box) `--outcome-note
            # --value-stdin` stored the literal '--value-stdin' as the goal's
            # whole outcome_note (guard-1047, guard-2460). Narrower than
            # argv_strict_refuse_flaglike_value on purpose: that refuses any
            # value starting with '-', which would refuse a prose note that
            # opens with a '- ' bullet.
            if [[ "${2-}" =~ ^--[A-Za-z][A-Za-z0-9-]*$ ]]; then
                echo "Error: --outcome-note takes the note TEXT, but was given the flag '${2}'. The note would have been that literal word. Give the text itself, or a file with --outcome-note-file <path>; to append from stdin use goal-field-append.sh --source <s> <goal> outcome_note <marker> --value-stdin." >&2
                exit 2
            fi
            OUTCOME_NOTE="${2-}"
            shift $(( $# >= 2 ? 2 : 1 ));;
        --outcome-note-file)
            # : same as --outcome-note but reads the text from a
            # file — the safe transport for multi-KB notes (argv caps:
            # guard-5634 CreateProcess ~32k / guard-1187 MAX_ARG_STRLEN).
            OUTCOME_NOTE_FILE="${2-}"
            shift $(( $# >= 2 ? 2 : 1 ));;
        --ledger-evidence|--ledger-verdict)
            # : the writer's half of the §5 candidate ledger row, riding
            # a status write the way --outcome-note does (body keys, not headers).
            # This arm only TRANSPORTS: the daemon validates both values with
            # gates.candidate_transition.caller_channel, so the policy exists
            # once. --ledger-evidence takes a JSON object (today
            # {"promoted_by":"<kebab-name>"}, plus "cites" on a promote, which
            # promote_check reads: P5, 2026-11-29); --ledger-verdict names the §5
            # verdict when the status default is not the writer's (rb-route
            # lands as `skipped`, whose default is close-moot). An empty value
            # is refused, as --expect-sha256 does: it would send no stamp at
            # all while the caller believes it stamped.
            if [ -z "${2-}" ]; then
                echo "Error: $1 needs a value; an empty one would skip the ledger stamp silently." >&2
                exit 2
            fi
            if [ "$1" = "--ledger-evidence" ]; then LEDGER_EVIDENCE="$2"; else LEDGER_VERDICT="$2"; fi
            shift 2;;
        --commit-sha)
            # : the deliverable sha of a worker's close, riding the terminal
            # status write as a body key (the way --outcome-note does) so the daemon
            # registers it in the SAME write that releases the goal's dependents, where
            # its delivery gate can read it. Stamped afterwards it never could be. Valid
            # only with <field>=status and the value completed; refused otherwise below.
            # An empty value is refused: it would send no sha while the caller believes
            # one was registered.
            if [ -z "${2-}" ]; then
                echo "Error: --commit-sha needs a value (a 7 to 64 character hex git sha); an empty one would register nothing silently." >&2
                exit 2
            fi
            COMMIT_SHA="$2"
            shift 2;;
        --expect-sha256)
            # : compare-and-swap precondition. The daemon refuses the
            # write (409 field_precondition_failed, nothing written) unless the
            # field's CURRENT text hashes to this value, compared inside its
            # write lock. A 200 that ran the compare echoes it on stderr as
            # `[update-goal] precondition_checked field-sha256=<hex>`; a caller
            # must require that line, because a daemon predating the header
            # ignores it and still answers 200 (guard-5505). An empty value is
            # refused: it would silently send no precondition at all.
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            EXPECT_SHA256="${2-}"
            if [ -z "$EXPECT_SHA256" ]; then
                echo "Error: --expect-sha256 needs a value (the sha256 hex of the field's current text); an empty one would skip the precondition silently." >&2
                exit 2
            fi
            shift $(( $# >= 2 ? 2 : 1 ));;
        --blocker-ref)
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            BLOCKER_REF="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --force-unstructured-defer)
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            FORCE_UNSTRUCTURED_DEFER="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --override-blocker-gate)
            # : bypass the credential-enumeration check on a
            # credentials-required blocker_ref. Same flag name + same ledger
            # as blocker-create-gate.py's override (Door A).
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            OVERRIDE_BLOCKER_GATE="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --allow-new-field)
            # : bypass the goal-field allowlist. Justification-bearing
            # and audited to world/override-bypass-ledger.jsonl by the daemon, so
            # a genuinely new field stays a readable decision rather than a
            # keystroke slip that silently mutates the shared goal schema.
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            ALLOW_NEW_FIELD="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --override-narrative-replace)
            # : justification-bearing bypass of the narrative-replace
            # refusal below. Takes an argument like every other override on this
            # wrapper, so `shift $(( $# >= 2 ? 2 : 1 ))` (guard-1224) — NOT the
            # bare shift the flagless --value-stdin arm uses.
            OVERRIDE_NARRATIVE_REPLACE="${2-}"
            shift $(( $# >= 2 ? 2 : 1 ));;
        --value-stdin)
            # : take VALUE from stdin so it never enters argv. A
            # composed prose value passed as an argv element is bounded by the
            # OS — Windows CreateProcess caps the whole command line at ~32,767
            # chars (guard-5634) and Linux MAX_ARG_STRLEN at ~128KB per string
            # (guard-1187) — which made a growing progress_note PERMANENTLY
            # unwritable from every Windows box once it crossed the ceiling.
            # The bound is on the COMPOSED TOTAL, so no smaller append helps.
            # Takes NO argument, so this is a BARE shift — deliberately NOT the
            # `shift $(( $# >= 2 ? 2 : 1 ))` form every value-taking flag above
            # uses (guard-1224 governs those; copying it here would silently eat
            # the next token, which on this wrapper is a POSITIONAL).
            # Not appended to PASSTHROUGH: this selects an INPUT SHAPE for this
            # wrapper and is not a daemon-side override (and PASSTHROUGH has no
            # reader here anyway — see the -*) arm below).
            VALUE_STDIN=1; shift;;
        -h|--help)
            # BEFORE the -*) arm: --help is a `-*` token, and refusing it with
            # exit 2 would be a regression the refusal introduced rather than a
            # defect it fixed (). Help exits 0.
            argv_strict_help "$(basename "$0")" "<goal-id> <field> <value>" \
                "$_ACCEPTED_FLAGS";;
        -*)
            # REFUSE (). This arm used to append the unknown flag to
            # PASSTHROUGH and shift, on the strength of a comment promising that
            # "argparse on the fallback path surfaces a canonical error message".
            # That fallback was deleted by the 2026-05-14 daemon-only cutover this
            # file announces at line 2, and PASSTHROUGH has no reader in this script
            # at all — so the flag vanished and the NEXT token landed in POSITIONALS[2],
            # the VALUE slot. Measured casualty: a --value-file path overwrote a live
            # 1606-char description with rc=0, and a second agent hit the identical
            # shape ~24h later on a different box.
            argv_strict_refuse_unknown "$(basename "$0")" "$1" "$_ACCEPTED_FLAGS";;
        *)
            POSITIONALS+=("$1")
            PASSTHROUGH+=("$1"); shift;;
    esac
done

GOAL_ID="${POSITIONALS[0]-}"
FIELD="${POSITIONALS[1]-}"
VALUE="${POSITIONALS[2]-}"

# --value-stdin: the value arrives on stdin, so POSITIONALS carries only
# <goal-id> <field>. READ IT ONLY WHEN THE FLAG WAS PASSED. An ungated
# `$(cat)` — the shape the stdin-JSON wrapper family uses — does not reject a
# bad call, it HANGS: with no redirect the read blocks on an empty-but-open
# stdin until the caller's 2-minute timeout kills the turn with exit 143, no
# message and no write, which reads as a wedged daemon rather than a wrong call
# shape (guard-3173). Refusing on a terminal keeps the failure fast and named.
if [ -n "$VALUE_STDIN" ]; then
    if [ -n "$VALUE" ]; then
        echo "Error: --value-stdin was passed AND a positional value is present ('${VALUE:0:40}...'). Supply the value on stdin OR positionally, never both." >&2
        exit 1
    fi
    if [ -t 0 ]; then
        echo "Error: --value-stdin was passed but stdin is a terminal — there is nothing to read. Pipe the value in or redirect a file (< payload.txt). Refusing rather than blocking (guard-3173)." >&2
        exit 1
    fi
    # `$(cat)` alone STRIPS trailing newlines — a command-substitution property, not a
    # cat one. The positional path preserves them, so a bare $(cat) would make the two
    # call shapes store DIFFERENT bytes for the same value, and the caller's post-write
    # confirm-read (which compares against the value it composed) would disagree for a
    # reason nothing in the output names. The sentinel-x idiom is byte-exact.
    VALUE="$(cat; printf x)"
    VALUE="${VALUE%x}"
fi

# ── --value-stdin ON A NARRATIVE FIELD: REFUSE () ─────────────────
# `--value-stdin` is a flag on TWO scripts with OPPOSITE semantics: here it
# REPLACES the field, on goal-field-append.sh it APPENDS. Same store, same flag
# name, same argument position. That makes the DESTRUCTIVE call look like the
# APPENDING one at the call site, which is the narrow re-opening of exactly the
# confusion the separate-script design (see this file's header) exists to close.
#
# MEASURED COST, not hypothetical: 2026-09-12T08:40 this shape destroyed a
# 9,789-char accumulated progress_note on  carrying three boxes'
# first-person machine-local measurements that no other Body could re-derive.
# Recovered field-level from a .history blob; a whole-store restore was rejected
# because it would have reverted an unrelated live lane.
#
# WHY A REFUSAL AND NOT A BETTER BANNER. The banner already existed — it names
# these three fields, names the sibling script, and says the shrink guard does
# not cover this — and the clobber happened anyway. The two other candidates
# were weighed: renaming the flag breaks callers on both scripts for a defect
# that is really about the TARGET, and "the banner is sufficient" is falsified
# by the measurement above.
#
# SCOPED TO --value-stdin DELIBERATELY. The POSITIONAL replace is guard-4876's
# already-owned class (both its measured instances are positional); this is the
# gap that guardrail does not name. Widening the refusal to every form would
# refuse the documented general-purpose path (implementation-discipline: touch
# only what the goal requires).
#
# FIELD-NAME KEYED, so there is no daemon round-trip: a read-then-refuse would
# add a request to every --value-stdin call to learn something argv already
# carries. A legitimate whole-field replacement still exists (the recovery above
# wrote a verified union), which is what the override is for.
case "$FIELD" in
    progress_note|outcome_note|description)
        if [ -n "$VALUE_STDIN" ] && [ -z "${OVERRIDE_NARRATIVE_REPLACE:-}" ]; then
            cat >&2 <<EOF
Error: --value-stdin REPLACES '${FIELD}' on this wrapper — it does not append.
  goal-field-append.sh takes the SAME flag name and APPENDS, so this call shape
  reads like the appending one and is not (g-115-9835; measured clobber of a
  9,789-char progress_note on 2026-09-12).

  To APPEND (almost always what you want):
    bash core/scripts/goal-field-append.sh --source ${SOURCE:-world} ${GOAL_ID} ${FIELD} <marker> --value-stdin
  It adds a CAS conflict check, post-state verification and marker-keyed
  idempotency that a replace cannot.

  To genuinely REPLACE the whole field, say why:
    --override-narrative-replace "<justification>"
EOF
            exit 6
        fi
        ;;
esac

# Missing positionals → error
if [ -z "$GOAL_ID" ] || [ -z "$FIELD" ] || [ -z "$VALUE" ]; then
    echo "Error: goal_id, field, and value are all required." >&2
    exit 1
fi

# --source takes a STORE name, and the daemon reads it as "agent or not-agent"
# (aspirations_write.py: `if source == "agent" … else world`) — so any other
# token silently becomes a world lookup. Measured 2026-08-29 (coach reducer):
# `--source aspirations-execute` (a skill name) → `goal_not_found … (world)`
# three times over, an error that named the wrong cause. Refuse here, name the
# two values, exit 2 like the unknown-flag arm.
case "$SOURCE_VAL" in
    world|agent) ;;
    *)
        echo "Error: --source takes 'world' or 'agent' (the store the goal lives in), got '${SOURCE_VAL}'." >&2
        exit 2;;
esac

# --- Daemon path ---------------------------------------------------------
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_runtime.sh"

# : resolve the companion outcome_note BEFORE the encode step below
# (which wraps it into the body via MIND_COMPANION_NOTE — env transport,
# never argv interpolation, guard-165). File form wins the size problem;
# both forms refuse on a non-status field so the flag can never silently
# no-op.
if [ -n "$OUTCOME_NOTE_FILE" ]; then
    if [ -n "$OUTCOME_NOTE" ]; then
        echo "Error: pass --outcome-note OR --outcome-note-file, not both." >&2
        exit 1
    fi
    if [ ! -f "$OUTCOME_NOTE_FILE" ]; then
        echo "Error: --outcome-note-file not found: $OUTCOME_NOTE_FILE" >&2
        exit 1
    fi
    OUTCOME_NOTE="$(cat "$OUTCOME_NOTE_FILE"; printf x)"
    OUTCOME_NOTE="${OUTCOME_NOTE%x}"
fi
if [ -n "$OUTCOME_NOTE" ] && [ "$FIELD" != "status" ]; then
    echo "Error: --outcome-note/--outcome-note-file ride only a status write (g-358-36). For a standalone note use: aspirations-update-goal.sh <id> outcome_note <text>." >&2
    exit 1
fi
if { [ -n "$LEDGER_EVIDENCE" ] || [ -n "$LEDGER_VERDICT" ]; } && [ "$FIELD" != "status" ]; then
    echo "Error: --ledger-evidence/--ledger-verdict ride only a status write (g-353-166)." >&2
    exit 1
fi
if [ -n "$COMMIT_SHA" ]; then
    if [ "$FIELD" != "status" ] || [ "$VALUE" != "completed" ]; then
        echo "Error: --commit-sha rides only a status completed write (g-378-18223)." >&2
        exit 1
    fi
    if ! [[ "$COMMIT_SHA" =~ ^[0-9a-fA-F]{7,64}$ ]]; then
        echo "Error: --commit-sha must be a 7 to 64 character hex git sha, got '$COMMIT_SHA'." >&2
        exit 2
    fi
fi

# : A WORKER BODY'S NOTE IS SIGNED HERE, the way goal-field-append.py and
# closure-evidence-write.sh sign the notes they write (; why the writer
# signs, never the Body: _body_stamp.py). This wrapper REPLACES the field, so the
# line ends the whole value it writes. Measured over the 8 zc worker Bodies'
# transcripts from 2026-10-02T18:44 to 2026-10-03T23:10: 35 of their 100 note
# writes came through here and none was signed, while worker-loop tells a Body
# never to type its host or sid because scripts add them. Signed: a progress_note
# or outcome_note value, and an outcome_note riding a status write (the encoder
# below adds the line). goal-field-append.py and closure-evidence-write.sh pass
# MIND_NOTE_SIGNED=1 on their call here: their value is already signed, or
# deliberately unsigned (a preserved note), and a second line would misstate it.
# A failure to sign is said aloud and the note is written unsigned. A worker with
# no agent or sid in its environment gets no line and no warning: no line beats a
# wrong one (_body_stamp.py).
NOTE_STAMP=""
if [[ "${BODY_ROLE:-}" == "worker" && -z "${MIND_NOTE_SIGNED:-}" ]] \
        && [[ "$FIELD" == "progress_note" || "$FIELD" == "outcome_note" || -n "$OUTCOME_NOTE" ]]; then
    # Hand python a native path (): iteration-close.sh inherits MSYS_NO_PATHCONV=1
    # from _platform.sh, so the /c/... form is not converted and the helper cannot be opened.
    _bs_py="$CORE_ROOT/scripts/_body_stamp.py"
    if command -v cygpath >/dev/null 2>&1; then _bs_py="$(cygpath -m "$_bs_py")"; fi
    if ! NOTE_STAMP="$($(rt_python_launcher) "$_bs_py" line)"; then
        NOTE_STAMP=""
        echo "Warning: could not sign this worker note (_body_stamp.py failed); writing it unsigned." >&2
    fi
fi

# Encode value as JSON, mirroring aspirations.py parse_value. Single py -3
# call (~30-50ms on Windows) vs full aspirations.py module load (~400-500ms).
# : VALUE travels on STDIN, never argv. Passing it as `-c '...' "$VALUE"`
# re-spawned the WHOLE value through CreateProcess (~32,767-char cap on the composed
# command line, guard-5634) / execve (MAX_ARG_STRLEN ~128KB, guard-1187), so fixing only
# the caller's hop would have moved WinError 206 here instead of removing it. `printf`
# is a bash BUILTIN, so the pipe adds no process and no argv.
# The program still arrives via `-c` (argv), which is what keeps stdin free for the
# data: `python3 -` or a heredoc-fed program would consume stdin ITSELF and silently
# discard the piped value (guard-4740 / guard-4728).
# The parser below imports _goal_fields from MIND_SCRIPTS_DIR when a value opens with
# '{' or '[' but is not JSON. Hand native python a mixed path, as for _bs_py above: under
# an inherited MSYS_NO_PATHCONV=1 the /c/... form is not converted, the import fails, and
# every note write whose stored head opens with '[' dies rc 1 on Windows (2026-11-30).
_scripts_dir="$CORE_ROOT/scripts"
if command -v cygpath >/dev/null 2>&1; then _scripts_dir="$(cygpath -m "$_scripts_dir")"; fi
# Setting a category the registry does not hold: says so and how to register it; never blocks
# (). A tree that does not carry the helper stays quiet.
if [ "$FIELD" = "category" ] && [ -f "$_scripts_dir/category_label_advise.py" ]; then
    # shellcheck disable=SC2046
    $(rt_python_launcher) "$_scripts_dir/category_label_advise.py" --store goals --label "$VALUE" || true
fi
ENCODED_VALUE=$(printf '%s' "$VALUE" | MIND_NOTE_STAMP="$NOTE_STAMP" MIND_NOTE_FIELD="$FIELD" MIND_SCRIPTS_DIR="$_scripts_dir" MIND_COMPANION_NOTE="$OUTCOME_NOTE" MIND_COMPANION_LEDGER_EVIDENCE="$LEDGER_EVIDENCE" MIND_COMPANION_LEDGER_VERDICT="$LEDGER_VERDICT" MIND_COMPANION_COMMIT_SHA="$COMMIT_SHA" $(rt_python_launcher) -c '
import json, sys
v = sys.stdin.read()
if v == "true":
    r = True
elif v == "false":
    r = False
elif v == "null":
    r = None
elif v == "[]":
    r = []
elif v.startswith("{") or v.startswith("["):
    try:
        r = json.loads(v)
    except json.JSONDecodeError:
        r = v
        # : a list or object field is never stored as broken JSON text.
        # The daemon refuses the same write; refusing here too names the error
        # before any POST. Text fields keep the raw string.
        import os
        sys.path.insert(0, os.environ["MIND_SCRIPTS_DIR"])
        from _goal_fields import malformed_structured_error
        _err = malformed_structured_error(os.environ.get("MIND_NOTE_FIELD"), v)
        if _err:
            sys.exit(_err)
else:
    try:
        r = int(v)
    except ValueError:
        try:
            r = float(v)
        except ValueError:
            r = v
# : companion outcome_note rides the same POST as the status value —
# the daemon unwraps {"value": ..., "outcome_note": ...} and lands both
# fields in one locked RMW. Empty env var (flag not passed) leaves the body
# byte-identical to the historical shape.
# : the §5 ledger companions ride the same body under ledger_evidence /
# ledger_verdict. Non-JSON evidence is sent as the raw string so the daemon
# refuses it with caller_channel own message instead of this encoder guessing.
import os
_n = os.environ.get("MIND_COMPANION_NOTE", "")
_le = os.environ.get("MIND_COMPANION_LEDGER_EVIDENCE", "")
_lv = os.environ.get("MIND_COMPANION_LEDGER_VERDICT", "")
# : the deliverable sha rides the same body, under commit_sha.
_cs = os.environ.get("MIND_COMPANION_COMMIT_SHA", "")
# : a worker Body note ends with the signature line bash put in
# MIND_NOTE_STAMP (empty for anyone else, and for a writer that signed its own
# value). A note whose last line already is that line is left as it is, so a
# Body that re-sends a note it signed never stacks a second line. Only text is
# signed: a value read as JSON, a number or a literal is stored as before.
_stamp = os.environ.get("MIND_NOTE_STAMP", "")
def _signed(t):
    b = t.rstrip()
    if not _stamp or not b or b.rsplit("\n", 1)[-1].strip() == _stamp:
        return t
    return b + "\n\n" + _stamp
if os.environ.get("MIND_NOTE_FIELD") in ("progress_note", "outcome_note") and isinstance(r, str):
    r = _signed(r)
if _n or _le or _lv or _cs:
    r = {"value": r}
    if _n:
        r["outcome_note"] = _signed(_n)
    if _le:
        try:
            r["ledger_evidence"] = json.loads(_le)
        except json.JSONDecodeError:
            r["ledger_evidence"] = _le
    if _lv:
        r["ledger_verdict"] = _lv
    if _cs:
        r["commit_sha"] = _cs.lower()
sys.stdout.write(json.dumps(r))
')

#  leg 2: ADVISORY only, on a DIRECT progress_note write. A note that
# NAMES a goal it waits on ('waits on', 'waiting on/for', 'blocked on/by', 'held
# until') but whose blocked_by never recorded that edge reads READY to the selector,
# and the stranded-claim sweep then keeps releasing it (rb-12760). Print ONE line
# naming each unrecorded wait plus the exact command that would encode it. Never
# refuses, never writes blocked_by: a prose match is fuzzy and freezing a goal on
# a wrong match is the worse error (the goal's own words). This wrapper REPLACES
# the field, so the written VALUE is the whole signal; the prior blocked_by is
# read from the goal's own record. Best-effort: a failure prints nothing and the
# write still stands (an advisory never blocks the write).
_wait_advisory() {
    [ "${FIELD:-}" = "progress_note" ] || return 0
    # goal-field-append.py prints the advisory itself for the writes it delegates
    # here and marks its subprocess env GFA_ADVISORY_HANDLED=1, so one delegated
    # write prints one ADVISORY line, not two. Direct .sh writers carry no marker.
    [ -n "${GFA_ADVISORY_HANDLED:-}" ] && return 0
    local resp advisory
    # The query endpoint's filter params are goal_field_name/goal_field_value +
    # full=true (aspirations-query.sh's --goal-field id X --full shape); `id`,
    # `source` and `fields` are NOT params it reads. full=true is load-bearing:
    # the default projection drops blocked_by, so a projected row would always
    # read as "no recorded wait" and the advisory would fire on every wait note.
    resp="$(rt_call GET /v1/aspirations/query --query "goal_field_name=id&goal_field_value=${GOAL_ID}&full=true" 2>/dev/null)" || return 0
    # ONE stream on stdin: the goal's JSON row, a delimiter line, then the note.
    # Neither rides argv or the environment: the note can be the whole progress_note
    # and the row a whole goal record, and both are capped (guard-5634). A raw line
    # break cannot occur inside JSON text, so the first delimiter line is the one
    # printed here. MIND_SCRIPTS_DIR must be set HERE: without it the import falls
    # back to "." (cwd), the module is not found, and 2>/dev/null + `|| return 0`
    # would swallow the crash into a silent no-advisory (measured 2026-12-07: the
    # first fixture run printed nothing for exactly that).
    advisory="$({ printf '%s\n@@@NOTE@@@\n' "$resp"; printf '%s' "$VALUE"; } | MIND_SCRIPTS_DIR="$CORE_ROOT/scripts" $(rt_python_launcher) -c '
import json, os, sys
sys.path.insert(0, os.environ.get("MIND_SCRIPTS_DIR", "."))
from _goal_wait_waits import advisory_line, find_named_waits
head, sep, note = sys.stdin.read().partition("\n@@@NOTE@@@\n")
if not sep:
    sys.exit(0)
try:
    resp = json.JSONDecoder().raw_decode(head.lstrip())[0]
except ValueError:
    sys.exit(0)
# The endpoint returns a bare JSON ARRAY of goal rows (measured 2026-12-07); a
# dict-wrapped {"goals": ...} / {"results": ...} shape is tolerated too. The list
# case MUST be handled before any .get(): resp.get on a list raises AttributeError,
# which 2>/dev/null + `|| return 0` would swallow into a silent no-advisory.
if isinstance(resp, dict):
    resp = resp.get("goals") or resp.get("results") or []
goal_id, source = sys.argv[1], sys.argv[2]
row = next((g for g in resp if isinstance(g, dict)
            and goal_id in (g.get("id"), g.get("goal_id"))), None) if isinstance(resp, list) else None
if row is None:
    sys.exit(0)  # without the record there is no blocked_by to compare against
blocked = row.get("blocked_by")
unrecorded = find_named_waits(note, blocked, self_id=goal_id)[1]
if unrecorded:
    print(advisory_line(goal_id, source, blocked, unrecorded))
' "$GOAL_ID" "$SOURCE_VAL" 2>/dev/null)" || return 0
    [ -n "$advisory" ] || return 0
    printf '%s\n' "$advisory" >&2
}

QUERY="id=${GOAL_ID}&field=${FIELD}&source=${SOURCE_VAL}"
# Session identity () — mirrors aspirations-complete-by.sh. This is the
# MOST-TRAVELLED terminal door (status->completed/skipped/expired lands here), so
# without it `completed_by_sid` would always inherit the CLAIM's sid rather than
# recording the body that actually closed the goal. The daemon reads it via
# ctx.query only; `_nonholder_claim_warning` is called from complete_by/release
# ONLY (measured), so adding the param changes no other endpoint behavior.
# Best-effort; omitted when unset.
if [ -n "${MIND_SID:-}" ]; then
    QUERY="${QUERY}&sid=$(rt_url_encode "$MIND_SID")"
fi
# Cross-lane override () — MUST travel as a QUERY param, mirroring
# aspirations-claim.sh. update_goal() reads `ctx.query.get("cross_lane")`; it is
# the one override on this wrapper that is NOT read via `_header_override`, so
# the header below reaches nothing on its own. This wrapper is daemon-only (no
# CLI fallback since the 2026-05-14 cutover), so until this line existed the
# flag was inert for EVERY production caller — including anyone following
# update_goal's own refusal text, which says "Pass cross_lane=<justification>
# to override". Regression: test_update_goal_takeover_guard.py
# ::test_wrapper_cross_lane_flag_reaches_the_daemon (drives THIS wrapper; the
# CLI-driven override test was green throughout the defect).
if [ -n "$CROSS_LANE" ]; then
    QUERY="${QUERY}&cross_lane=$(rt_url_encode "$CROSS_LANE")"
fi

declare -a HEADER_ARGS=()
[ -n "$FORCE_DEFER" ] && HEADER_ARGS+=(--header "X-Mind-Force-Defer: $FORCE_DEFER")
[ -n "$OVERRIDE_UNCOMMITTED" ] && HEADER_ARGS+=(--header "X-Mind-Override-Uncommitted: $OVERRIDE_UNCOMMITTED")
# : carry this Body's role to the daemon so the uncommitted-work
# gate can enforce its DELIVERY half. BODY_ROLE is injected into every Bash
# call by the PreToolUse hook (bash-agent-inject.py), so it is present here
# and absent inside the daemon process -- which is why it has to travel as a
# header rather than being read on the far side. Empty when unset, and the
# gate treats an unknown role as report-but-do-not-block.
[ -n "${BODY_ROLE:-}" ] && HEADER_ARGS+=(--header "X-Mind-Body-Role: $BODY_ROLE")
[ -n "$OVERRIDE_MISSING_ARTIFACT" ] && HEADER_ARGS+=(--header "X-Mind-Override-Missing-Artifact: $OVERRIDE_MISSING_ARTIFACT")
[ -n "$OVERRIDE_RESIDUAL" ] && HEADER_ARGS+=(--header "X-Mind-Override-Residual: $OVERRIDE_RESIDUAL")
[ -n "$OVERRIDE_SHRINK" ] && HEADER_ARGS+=(--header "X-Mind-Override-Shrink: $OVERRIDE_SHRINK")
[ -n "$OVERRIDE_TITLE" ] && HEADER_ARGS+=(--header "X-Mind-Override-Title: $OVERRIDE_TITLE")
[ -n "$OVERRIDE_NET_BACKOFF" ] && HEADER_ARGS+=(--header "X-Mind-Override-Net-Backoff: $OVERRIDE_NET_BACKOFF")
[ -n "$BLOCKER_REF" ] && HEADER_ARGS+=(--header "X-Mind-Blocker-Ref: $BLOCKER_REF")
[ -n "$FORCE_UNSTRUCTURED_DEFER" ] && HEADER_ARGS+=(--header "X-Mind-Force-Unstructured-Defer: $FORCE_UNSTRUCTURED_DEFER")
[ -n "$OVERRIDE_BLOCKER_GATE" ] && HEADER_ARGS+=(--header "X-Mind-Override-Blocker-Gate: $OVERRIDE_BLOCKER_GATE")
[ -n "$ALLOW_NEW_FIELD" ] && HEADER_ARGS+=(--header "X-Mind-Allow-New-Field: $ALLOW_NEW_FIELD")
[ -n "$CROSS_LANE" ] && HEADER_ARGS+=(--header "X-Mind-Cross-Lane: $CROSS_LANE")
[ -n "$EXPECT_SHA256" ] && HEADER_ARGS+=(--header "X-Mind-Expect-Field-Sha256: $EXPECT_SHA256")

# : rt_call buffers the reply and prints it LAST (since ce44c5c2e5,
# 2026-07-18;  kept the order), so the `[runtime]` lines it prints for a
# stale daemon reach this 2>&1 capture BEFORE the body. raw_decode
# below tolerates only TRAILING residue (), so a write that LANDED exited
# 1 with a traceback. Pass everything ahead of the first line opening with `{`
# through to stderr unchanged, and keep the body.
_split_leading_diag() {
    if [ "${COMBINED:0:1}" != "{" ] && [[ "$COMBINED" == *$'\n{'* ]]; then
        printf '%s\n' "${COMBINED%%$'\n{'*}" >&2
        COMBINED="{${COMBINED#*$'\n{'}"
    fi
}

rc=0
COMBINED="$(rt_call POST /v1/aspirations/update-goal \
    --query "$QUERY" \
    --body-string "$ENCODED_VALUE" \
    "${HEADER_ARGS[@]+"${HEADER_ARGS[@]}"}" 2>&1)" || rc=$?
_split_leading_diag

case $rc in
    0)
        # 200: re-emit warnings[] to stderr (matches add-goal wrapper), then
        # print `goal` to stdout (legacy CLI shape). If `goal` is missing the
        # response is from an older daemon — print the ack body so wrappers
        # calling THIS script still get parseable JSON during a rolling
        # daemon upgrade.
        # shellcheck disable=SC2086
        printf '%s' "$COMBINED" | $(rt_python_launcher) -c "
import json, sys
#  fix: raw_decode tolerates stale-daemon stderr-leakage appended
# after the JSON body (rt_call 2>&1 merges streams). Re-emit residual to
# stderr to preserve daemon-staleness warning visibility.
_src = sys.stdin.read()
resp, _idx = json.JSONDecoder().raw_decode(_src)
_residual = _src[_idx:].strip()
if _residual:
    print(_residual, file=sys.stderr)
for w in resp.get('warnings') or []:
    print(w, file=sys.stderr)
# : say that the --expect-sha256 compare RAN. Only a daemon that
# checked it returns a precondition block, and callers require this line
# (guard-5505: an older daemon ignores the header and still answers 200).
_pc = resp.get('precondition') or {}
if _pc.get('checked'):
    print('[update-goal] precondition_checked field-sha256=' + str(_pc.get('sha256')), file=sys.stderr)
goal = resp.get('goal')
if goal is None:
    print(json.dumps(resp, indent=2, ensure_ascii=False))
else:
    print(json.dumps(goal, indent=2, ensure_ascii=False))
"
        _wait_advisory
        exit 0;;
    2)
        # 4xx/5xx: terminal refusal — the daemon already handled side-effects
        # (Layer-D auto-Unblock filing for capability_blocked is now inline
        # per PR 7j). Print the body to stderr and exit 1. No fallback.
        printf '%s\n' "$COMBINED" >&2
        # : END on a verdict. Callers read long refusals through
        # `2>&1 | tail -N`, which also swaps this exit 1 for tail's 0; a worker
        # Body read one as "The update succeeded (exit code 0)".
        printf '%s' "$COMBINED" | $(rt_python_launcher) -c '
import json, sys
goal, field = sys.argv[1], sys.argv[2]
src = sys.stdin.read()
try:
    err = json.JSONDecoder().raw_decode(src[src.index("{"):])[0].get("error")
except Exception:
    err = None
if err == "internal_error":
    print(f"FAILED (internal_error): {goal} {field} may or may not have been written. Re-read the goal before retrying.", file=sys.stderr)
elif err:
    print(f"REFUSED ({err}): {goal} {field} was NOT changed. Exit code 1.", file=sys.stderr)
else:
    print(f"NOT CONFIRMED: {goal} {field}: the reply was not a refusal body. Re-read the goal before retrying.", file=sys.stderr)
' "$GOAL_ID" "$FIELD" || true
        exit 1;;
    3)
        # DAEMON-ONLY (2026-05-14 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            COMBINED="$(rt_call POST /v1/aspirations/update-goal \
                --query "$QUERY" \
                --body-string "$ENCODED_VALUE" \
                "${HEADER_ARGS[@]+"${HEADER_ARGS[@]}"}" 2>&1)" || rc=$?
            _split_leading_diag
            if [ "$rc" = "0" ]; then
                # shellcheck disable=SC2086
                printf '%s' "$COMBINED" | $(rt_python_launcher) -c "
import json, sys
#  fix: raw_decode tolerates stale-daemon stderr-leakage appended
# after the JSON body (rt_call 2>&1 merges streams). Re-emit residual to
# stderr to preserve daemon-staleness warning visibility.
_src = sys.stdin.read()
resp, _idx = json.JSONDecoder().raw_decode(_src)
_residual = _src[_idx:].strip()
if _residual:
    print(_residual, file=sys.stderr)
for w in resp.get('warnings') or []:
    print(w, file=sys.stderr)
# : say that the --expect-sha256 compare RAN. Only a daemon that
# checked it returns a precondition block, and callers require this line
# (guard-5505: an older daemon ignores the header and still answers 200).
_pc = resp.get('precondition') or {}
if _pc.get('checked'):
    print('[update-goal] precondition_checked field-sha256=' + str(_pc.get('sha256')), file=sys.stderr)
goal = resp.get('goal')
if goal is None:
    print(json.dumps(resp, indent=2, ensure_ascii=False))
else:
    print(json.dumps(goal, indent=2, ensure_ascii=False))
"
                _wait_advisory
                exit 0
            fi
        fi
        rt_no_daemon_error "aspirations-update-goal.sh";;
    *)
        exit $rc;;
esac
