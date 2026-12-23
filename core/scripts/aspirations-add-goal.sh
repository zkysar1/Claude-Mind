#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-14. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
# aspirations-add-goal — daemon-aware wrapper (PR 7d).
#
# Hot path:
#   1. Skinny PROJECT_ROOT resolve (no _paths.sh)
#   2. Parse args + read stdin body
#   3. POST /v1/aspirations/add-goal with --override-* mapped to headers
#   4. On 200, re-emit `warnings[]` to stderr and print `goal` to stdout
#      (matches legacy `json.dumps(goal, indent=2, ensure_ascii=False)`)
#
# --override-all maps to the X-Mind-Override-All header. The daemon
# add_goal endpoint owns the bulk fan-out (origin-signal / duplication /
# no-investigate slots) and writes the blast-radius audit via
# _override_helpers.audit_bulk_override — single source of truth, no
# bash-side fan-out to split-brain with.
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

# --- Help (must precede main parse so it works even with no args) ---------
# Scans ALL of "$@", not just $1 ( fresh-eyes F-001). The $1-only form
# was harmless while an unrecognised flag was silently swallowed: `--source world
# --help` simply fell through and printed nothing. Once the `-*)` arm began
# REFUSING, that same call started exiting 2 — the refusal turned a latent
# asymmetry into a live regression, in the one wrapper of the four whose help
# lives here rather than in an `-h|--help)` case arm. The new test only exercised
# --help at position 1, so the suite was green over it.
for _a in "$@"; do
    case "$_a" in -h|--help) set -- "--help"; break;; esac
done
if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ]; then
    cat <<'USAGE'
Usage: aspirations-add-goal.sh [options] <asp_id>
       echo '<json-goal-body>' | aspirations-add-goal.sh [options] <asp_id>

Files a single goal under <asp_id>. The goal body comes from STDIN as JSON,
NOT as CLI flags.

Required:
  <asp_id>                     The aspiration to file under: an id THIS world holds
                               (list them: aspirations-read.sh --source world --summary).
                               Or pass via --aspiration <id>.
  <JSON body via stdin>        Goal object with at least: title, priority,
                               participants. Optional: description, category,
                               skill, origin_signal, etc.

Title: one line, at most 80 characters, starting with the action (a verb) or
an allowed label (Idea:, Recurring:, Residual:). No goal ids, PR numbers,
hashes, dates or file paths: put those in the description or a field. Checked
at every write (warnings on stderr): core/config/conventions/goal-titles.md.

Options:
  --help, -h                       Show this help.
  --aspiration <id>                Alias for positional <asp_id>.
  --source world|<agent>           Source aspirations file (default: world).
  --override-signal <reason>       Bypass origin-signal gate.
  --override-duplication <reason>  Bypass goal-duplication gate.
  --override-no-investigate <reason>  Bypass no-investigate-slots gate.
  --override-deadline <reason>     Bypass deadline-date gate (goal text
                                   promises a deadline but carries no
                                   resolves_by/expires_at/deadline/due_date).
  --override-offload <reason>      Bypass operator-offload gate (recurring
                                   goals must otherwise carry offload_decision).
  --override-title <reason>        Bypass goal-title gate (needed only for a rule
                                   listed in refuse_rules; warn-only rules never
                                   block: core/config/conventions/goal-titles.md).
  --override-all <reason>          Bulk-override all gates (audited).
  --allow-new-field <reason>       Register-later escape for the unknown-field
                                   allowlist (g-115-6573 item 3): lets the goal
                                   body carry a field not yet in
                                   _goal_fields.GOAL_KNOWN_FIELDS. Audited.
                                   NOT covered by --override-all (mirrors
                                   aspirations-update-goal.sh).

Goal fields go in the JSON body — NOT as CLI flags. The following are
rejected as flags with an explicit error:
  --title, --description, --priority, --status, --participants,
  --category, --skill, --asp-id

Example:
  printf '%s' '{
    "title": "Idea: ...",
    "priority": "MEDIUM",
    "participants": ["agent"],
    "description": "...",
    "origin_signal": "idea:g-NNN-NN-<short-tag>",
    "category": "framework-architecture"
  }' | bash core/scripts/aspirations-add-goal.sh <asp_id>

origin_signal is REQUIRED on agent-sourced goals (the origin-signal gate
refuses without it). Match the title prefix (investigate:/idea:/unblock:/
maintain:) and end it with a short tag for THIS goal's work, e.g.
maintain:g-NNN-NN-<fix-tag>: the duplication gate reads an exact
origin_signal match against another goal as a duplicate. Use
"user_directive" for user-instructed goals.

For full goal schema see core/config/conventions/aspirations.md.
USAGE
    exit 0
fi

# Shared unknown-flag refusal (). Sourced BEFORE _runtime.sh so the
# refusal is cheap and cannot be masked by a daemon failure.
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_argv_strict.sh"

# --- Parse args -----------------------------------------------------------
SOURCE_VAL="world"
ASP_ID=""
OVERRIDE_SIGNAL=""
OVERRIDE_DUPLICATION=""
OVERRIDE_NO_INVESTIGATE=""
OVERRIDE_OFFLOAD=""
OVERRIDE_DEADLINE=""
OVERRIDE_TITLE=""
OVERRIDE_ALL=""
ALLOW_NEW_FIELD=""
SCHEMA=0
declare -a PASSTHROUGH=()
declare -a PASSTHROUGH_SOURCE=()

# Value-arg pattern: "${2-}" + safe shift handle the no-value case under
# set -u (see _runtime.sh "Convention: value-arg parsing under set -u").
while [[ $# -gt 0 ]]; do
    case "$1" in
        --source)
            SOURCE_VAL="${2-}"
            PASSTHROUGH_SOURCE=(--source "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --aspiration)
            # Named alias for the positional asp_id. Discoverable via --help;
            # common LLM-typed form. First --aspiration wins (matches positional
            # behavior below).
            [ -z "$ASP_ID" ] && ASP_ID="${2-}"
            shift $(( $# >= 2 ? 2 : 1 ));;
        --title|--description|--priority|--status|--participants|--category|--skill|--asp-id|--asp_id)
            # Field-shaped flags belong in the JSON body, not on the CLI.
            # Pre-cutover code silently passed these through to a now-removed
            # argparse fallback, producing an opaque "empty body" failure when
            # the LLM-typed --title pattern reached the daemon (alpha 2026-05-20).
            # Explicit reject + help pointer.
            echo "Error: '$1' is not a CLI flag for this script — goal fields go in the JSON body via stdin." >&2
            echo "Run: bash $0 --help" >&2
            exit 2;;
        --schema)
            SCHEMA=1
            PASSTHROUGH+=("$1"); shift;;
        --override-signal)
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            OVERRIDE_SIGNAL="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --override-duplication)
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            OVERRIDE_DUPLICATION="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --override-no-investigate)
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            OVERRIDE_NO_INVESTIGATE="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --override-deadline)
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            OVERRIDE_DEADLINE="${2-}"
            shift 2;;
        --override-offload)
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            OVERRIDE_OFFLOAD="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --override-title)
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            OVERRIDE_TITLE="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --override-all)
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            OVERRIDE_ALL="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        --allow-new-field)
            argv_strict_refuse_multiline_value "$(basename "$0")" "$1" "${2-}"
            ALLOW_NEW_FIELD="${2-}"
            PASSTHROUGH+=("$1" "${2-}")
            shift $(( $# >= 2 ? 2 : 1 ));;
        -*)
            # REFUSE (). The prior comment here was ACCURATE about the
            # mechanism — the 2026-05-14 cutover removed the Python CLI fallback, so
            # an unknown flag "just hit the daemon (which rejects unknown query/header
            # params silently)" — and that is precisely the defect. A silent reject is
            # indistinguishable from acceptance at the call site, and PASSTHROUGH has no
            # reader in this script, so the flag never reached the daemon either. Correct
            # diagnosis, wrong conclusion: describing a silent drop is a reason to refuse,
            # not a reason to keep passing it through.
            argv_strict_refuse_unknown "$(basename "$0")" "$1" "--help --aspiration --source --override-signal --override-duplication --override-no-investigate --override-offload --override-deadline --override-title --override-all --allow-new-field";;
        *)
            # Positional asp_id (first non-flag wins)
            [ -z "$ASP_ID" ] && ASP_ID="$1"
            PASSTHROUGH+=("$1"); shift;;
    esac
done

# --- Pre-daemon validation ------------------------------------------------
# --schema: print the accepted stdin-body field schema (machine-readable JSON
# form of the --help field list above) + a pointer to the authoritative
# convention doc. Keep the field list in sync with the --help block above and
# core/config/conventions/goal-schemas.md (the SSOT).
if [ "$SCHEMA" = "1" ]; then
    cat <<'SCHEMA_JSON'
{
  "writer": "aspirations-add-goal.sh",
  "input": "JSON goal object on stdin; <asp_id> as positional arg or --aspiration <id>",
  "required": {
    "title": "string - one line, <=80 chars, verb first (or Idea:/Recurring:/Residual:); no ids, PR numbers, dates or paths (core/config/conventions/goal-titles.md)",
    "priority": "string - HIGH | MEDIUM | LOW",
    "participants": "string[] - [agent], [agent,user], or [user]",
    "origin_signal": "string - upstream cause; prefixes: user_directive, board_post:<id>, pending_question:<id>, failing_test:<id>, resolved_hypothesis:<id>, low_confidence_node:<path>, recurring_cadence:<id>, investigate:<...>, idea:<...>, parent_aspiration:<id>"
  },
  "optional": {
    "description": "string",
    "category": "string",
    "skill": "string - e.g. /forge-skill; omit/null for inline code goals",
    "status": "string - pending (default) | in-progress | completed | blocked | skipped | expired",
    "recurring": "boolean",
    "interval_hours": "number - positive; required when recurring=true",
    "offload_decision": "string - REQUIRED when recurring=true or interval_hours set (operator-offload gate, gh-005): why this stays on the LLM loop vs an operator job. e.g. 'stays-mind: judgement/retrieval-heavy (<what>)' , 'operator-pull: reads <JobName> audit rows' or 'timer: <monitor-id>' (an id in world/conventions/detection-monitors.yaml); a box-local-state reason alone also needs 'not timer: <why>'",
    "verification": "object - {outcomes: string[], checks: [{type,target,condition}], preconditions: [string | {type,id,...}]}",
    "handoff_to": "string - target agent for cross-agent handoff",
    "blocked_by": "string[] - goal-ids this goal is blocked on"
  },
  "auto_assigned": "id (format g-NNN-NN[N[N]]) and created - do NOT supply",
  "note": "Goal fields go in the JSON body via stdin, NOT as CLI flags.",
  "doc": "core/config/conventions/goal-schemas.md + core/config/conventions/aspirations.md"
}
SCHEMA_JSON
    exit 0
fi
if [ -z "$ASP_ID" ]; then
    echo "Error: asp_id is required." >&2
    exit 1
fi

# Read stdin (the JSON goal record) BEFORE invoking the daemon. The daemon
# expects the body as a request payload, not via stdin pipe.
BODY="$(cat)"

# --- Daemon path ----------------------------------------------------------
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_runtime.sh"

# A WORKER BODY'S FILING IS SIGNED HERE, never by the Body (): the
# description gains a last line saying a worker filed it on this box, read from
# its own environment (why the writer signs, and why a filing carries no sid:
# _body_stamp.py). worker-loop's "Mark it" rule leans on it, so the reducer can
# SEE that a worker filed the goal without trusting a host the model recalled. A
# body the helper cannot sign passes through unchanged; a helper failure files
# the goal unsigned, aloud.
if [ "${BODY_ROLE:-}" = "worker" ] && [ -n "$BODY" ]; then
    # Hand python a native path (): a caller that sourced _platform.sh exports
    # MSYS_NO_PATHCONV=1, so the /c/... form is not converted and the helper cannot be opened.
    _bs_py="$CORE_ROOT/scripts/_body_stamp.py"
    if command -v cygpath >/dev/null 2>&1; then _bs_py="$(cygpath -m "$_bs_py")"; fi
    # shellcheck disable=SC2046
    if _signed_body="$(printf '%s' "$BODY" | $(rt_python_launcher) "$_bs_py" description)" \
            && [ -n "$_signed_body" ]; then
        BODY="$_signed_body"
    else
        echo "Warning: could not sign this worker filing (_body_stamp.py failed); filing it unsigned." >&2
    fi
fi

# A category label the registry does not hold: says so and how to register it; never blocks
# (). It reads what the caller wrote: a goal filed with no category gets one from the
# daemon afterwards, and that one is not checked here. A tree that does not carry the helper
# stays quiet.
if [ -n "$BODY" ] && [ -f "$CORE_ROOT/scripts/category_label_advise.py" ]; then
    _cla_py="$CORE_ROOT/scripts/category_label_advise.py"
    if command -v cygpath >/dev/null 2>&1; then _cla_py="$(cygpath -m "$_cla_py" || printf '%s' "$_cla_py")"; fi
    # shellcheck disable=SC2046
    printf '%s' "$BODY" | $(rt_python_launcher) "$_cla_py" --store goals || true
fi

QUERY="asp_id=${ASP_ID}&source=${SOURCE_VAL}"

declare -a HEADER_ARGS=()
[ -n "$OVERRIDE_SIGNAL" ] && HEADER_ARGS+=(--header "X-Mind-Override-Signal: $OVERRIDE_SIGNAL")
[ -n "$OVERRIDE_DUPLICATION" ] && HEADER_ARGS+=(--header "X-Mind-Override-Duplication: $OVERRIDE_DUPLICATION")
[ -n "$OVERRIDE_NO_INVESTIGATE" ] && HEADER_ARGS+=(--header "X-Mind-Override-No-Investigate: $OVERRIDE_NO_INVESTIGATE")
[ -n "$OVERRIDE_OFFLOAD" ] && HEADER_ARGS+=(--header "X-Mind-Override-Offload: $OVERRIDE_OFFLOAD")
[ -n "$OVERRIDE_DEADLINE" ] && HEADER_ARGS+=(--header "X-Mind-Override-Deadline: $OVERRIDE_DEADLINE")
[ -n "$OVERRIDE_TITLE" ] && HEADER_ARGS+=(--header "X-Mind-Override-Title: $OVERRIDE_TITLE")
[ -n "$OVERRIDE_ALL" ] && HEADER_ARGS+=(--header "X-Mind-Override-All: $OVERRIDE_ALL")
[ -n "$ALLOW_NEW_FIELD" ] && HEADER_ARGS+=(--header "X-Mind-Allow-New-Field: $ALLOW_NEW_FIELD")

# A refused filing tells the open goal it duplicates (). The 4xx body
# arrives on stderr, so this call's stderr is kept in a file and re-emitted unchanged.
_ERR_FILE="$(mktemp 2>/dev/null || true)"
[ -n "$_ERR_FILE" ] && trap 'rm -f "$_ERR_FILE"' EXIT

rc=0
RESPONSE="$(rt_call POST /v1/aspirations/add-goal \
    --query "$QUERY" \
    --body-string "$BODY" \
    "${HEADER_ARGS[@]+"${HEADER_ARGS[@]}"}" 2>"${_ERR_FILE:-/dev/stderr}")" || rc=$?
[ -n "$_ERR_FILE" ] && { cat "$_ERR_FILE" >&2 || true; }

case $rc in
    0)
        # 200: parse response. Re-emit warnings[] to stderr and print the
        # full goal record to stdout (matches legacy CLI shape).
        # py launcher is OS-portable (rt_python_launcher). jq is not a
        # guaranteed dep, so we use python for the one-shot JSON parse.
        # shellcheck disable=SC2086
        printf '%s' "$RESPONSE" | $(rt_python_launcher) -c "
import json, sys
resp = json.load(sys.stdin)
for w in resp.get('warnings') or []:
    print(w, file=sys.stderr)
goal = resp.get('goal')
if goal is None:
    # Older daemon revision without 'goal' field — print the ack shape so
    # the wrapper still produces parseable JSON. Wrappers calling this
    # script must tolerate either shape during a rolling daemon upgrade.
    print(json.dumps({k: v for k, v in resp.items() if k != 'warnings'},
                     indent=2, ensure_ascii=False))
else:
    print(json.dumps(goal, indent=2, ensure_ascii=False))
"
        exit 0;;
    2)
        # Daemon answered 4xx/5xx; body already written to stderr by rt_curl.
        _gn_py="$CORE_ROOT/scripts/gates/notify_goal.py"
        if [ -n "$_ERR_FILE" ] && [ -f "$_gn_py" ] && grep -q goal_duplication_blocked "$_ERR_FILE"; then
            _gn_err="$_ERR_FILE"
            if command -v cygpath >/dev/null 2>&1; then
                _gn_py="$(cygpath -m "$_gn_py")"; _gn_err="$(cygpath -m "$_ERR_FILE")"
            fi
            # shellcheck disable=SC2046
            printf '%s' "$BODY" | $(rt_python_launcher) "$_gn_py" duplicate --refusal-file "$_gn_err" || true
        fi
        exit 1;;
    3)
        # DAEMON-ONLY (2026-05-14 cutover): no Python CLI fallback. Try one
        # auto-spawn, then fail loud. See .claude/rules/no-python-cli-fallback.md.
        if rt_try_autospawn; then
            rc=0
            RESPONSE="$(rt_call POST /v1/aspirations/add-goal \
                --query "$QUERY" \
                --body-string "$BODY" \
                "${HEADER_ARGS[@]+"${HEADER_ARGS[@]}"}")" || rc=$?
            if [ "$rc" = "0" ]; then
                # shellcheck disable=SC2086
                printf '%s' "$RESPONSE" | $(rt_python_launcher) -c "
import json, sys
resp = json.load(sys.stdin)
for w in resp.get('warnings') or []:
    print(w, file=sys.stderr)
goal = resp.get('goal')
if goal is None:
    print(json.dumps({k: v for k, v in resp.items() if k != 'warnings'},
                     indent=2, ensure_ascii=False))
else:
    print(json.dumps(goal, indent=2, ensure_ascii=False))
"
                exit 0
            fi
        fi
        rt_no_daemon_error "aspirations-add-goal.sh";;
    *)
        exit $rc;;
esac
