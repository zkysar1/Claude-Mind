#!/usr/bin/env bash
# _argv_strict.sh — shared strict-argv parser for the positional store wrappers.
#
# WHY THIS EXISTS ( / )
# Fifteen wrappers parsed their arguments with a bare `-*) shift;;` arm, which
# SILENTLY DISCARDED any unrecognized flag. So
#     guardrails-update-field.sh <id> <field> --value-file <path>
# slid the PATH into <value> and overwrote the record with rc=0 and no error.
# On 2026-08-01 that replaced guard-1615 (times_active 677, 1400+ chars) with an
# 87-char tmp path; only a mandated read-back caught it. Six of the fifteen
# MUTATE records, so the same shape was live on equally load-bearing stores.
#
# WHY SHARED RATHER THAN INLINED
# Seven call sites exist today, so the helper clears implementation-discipline
# rule 3's two-call-site bar with room to spare, and inlining seven copies of a
# safety guard is precisely the sig-21 "drift between two consumers of shared
# state" class. Sourcing costs one file read and happens BEFORE _runtime.sh, so
# the refusal stays cheap and cannot be masked by a daemon failure.
#
# CONTRACT
#   argv_strict_parse <script-name> <max-positionals> "$@"
# On success, exports:
#   ARGV_POS[]      the positionals, in order (0-indexed)
#   ARGV_VALUE_FILE path given to --value-file, or ""
#   ARGV_VALUE_STDIN 1 if --value-stdin was passed, else 0
#   ARGV_EXPECT_KEY  the content key given to --expect-key, or "" (OPT-IN: the flag exists only for
#                   a wrapper that sets ARGV_ALLOW_EXPECT_KEY=1 before the parse; see
#                   argv_strict_expect_echo_check at the end of this file, )
# On refusal it prints a diagnostic to stderr and exits 2.
#
# EXIT 2 IS PART OF THE CONTRACT — not merely "non-zero". The wrappers' daemon
# path also exits non-zero on transport failure, so a test asserting `rc != 0`
# stays GREEN with this guard reverted (measured: the reverted unknown-flag path
# exits 1). Callers and tests MUST pin rc == 2 specifically.

argv_strict_usage() {
    local script="$1" maxpos="$2"
    {
        printf 'Usage: %s takes exactly %s positional argument(s).\n' "$script" "$maxpos"
        printf '  Optional: --value-file <path> | --value-stdin  (for long values)\n'
        if [ "${ARGV_ALLOW_EXPECT_KEY:-0}" = "1" ]; then
            printf '  Optional: --expect-key <content key>  (refuse the write unless the record this id holds has that key)\n'
        fi
        printf '  There are no other flags; anything else is refused (exit 2).\n'
    } >&2
}

# argv_strict_take_expect_key <script> <maxpos> <usage-hint> <flag> [<next-arg>]   ()
#
# Consumes ONE --expect-key occurrence for a parse loop. <flag> is `--expect-key` (the key is
# the NEXT argument) or `--expect-key=<key>`. Sets ARGV_EXPECT_KEY and ARGV_SHIFT, the number of
# arguments it used (1 or 2), so the caller runs: shift "$ARGV_SHIFT". A key that is missing,
# empty or flag-like is refused HERE (exit 2), before any daemon call: an empty key would send
# no assertion at all while the caller believes it made one. argv_strict_parse passes an empty
# <usage-hint> (its generic usage is right for the wrappers it serves); a wrapper with its own
# parse loop and no --value-file passes the usage line to print instead. Opt-in stays with the
# caller: only a wrapper whose daemon route reads expect_key may reach this.
argv_strict_take_expect_key() {
    local script="$1" maxpos="$2" hint="$3" err=""
    shift 3
    if [ "$1" = "--expect-key" ]; then
        if [ $# -lt 2 ]; then
            err="--expect-key requires a content key"
        else
            ARGV_EXPECT_KEY="$2"; ARGV_SHIFT=2
        fi
    else
        ARGV_EXPECT_KEY="${1#--expect-key=}"; ARGV_SHIFT=1
    fi
    if [ -z "$err" ] && [ -z "$ARGV_EXPECT_KEY" ]; then
        err="--expect-key needs the content key, got an empty value — refusing."
    fi
    if [ -n "$err" ]; then
        printf '%s: %s\n' "$script" "$err" >&2
        if [ -n "$hint" ]; then printf '  %s\n' "$hint" >&2; else argv_strict_usage "$script" "$maxpos"; fi
        exit 2
    fi
    argv_strict_refuse_flaglike_value "$script" --expect-key "$ARGV_EXPECT_KEY"
}

argv_strict_parse() {
    local script="$1" maxpos="$2"
    shift 2

    ARGV_POS=()
    ARGV_VALUE_FILE=""
    ARGV_VALUE_STDIN=0
    ARGV_EXPECT_KEY=""

    while [ $# -gt 0 ]; do
        # --expect-key is OPT-IN (). This parser is shared by wrappers whose daemon
        # endpoint never reads the parameter, and accepting a flag they would then DROP is the
        # defect this file exists to remove: without the opt-in it falls through to the
        # unknown-option refusal below, exit 2, as before.
        if [ "${ARGV_ALLOW_EXPECT_KEY:-0}" = "1" ]; then
            case "$1" in
                --expect-key|--expect-key=*)
                    argv_strict_take_expect_key "$script" "$maxpos" "" "$@"
                    shift "$ARGV_SHIFT"
                    continue;;
            esac
        fi
        case "$1" in
            --value-file)
                if [ $# -lt 2 ]; then
                    printf '%s: --value-file requires a path\n' "$script" >&2
                    argv_strict_usage "$script" "$maxpos"; exit 2
                fi
                ARGV_VALUE_FILE="$2"; shift 2;;
            --value-file=*)
                ARGV_VALUE_FILE="${1#--value-file=}"; shift;;
            --value-stdin)
                ARGV_VALUE_STDIN=1; shift;;
            -h|--help)
                argv_strict_usage "$script" "$maxpos"; exit 0;;
            --)
                shift;;
            -*)
                printf "%s: unknown option '%s' — refusing.\n" "$script" "$1" >&2
                printf '  An unrecognized flag used to be silently discarded, which slid the\n' >&2
                printf '  NEXT argument into a value slot and overwrote the record (g-115-4501).\n' >&2
                argv_strict_usage "$script" "$maxpos"; exit 2;;
            *)
                if [ "${#ARGV_POS[@]}" -ge "$maxpos" ]; then
                    printf "%s: unexpected extra argument '%s' (expected %s positional(s)) — refusing.\n" \
                        "$script" "$1" "$maxpos" >&2
                    argv_strict_usage "$script" "$maxpos"; exit 2
                fi
                ARGV_POS+=("$1"); shift;;
        esac
    done
}

# argv_strict_refuse_unknown <script-name> <flag>
#
# WHY A SECOND ENTRY POINT ()
# argv_strict_parse above owns the WHOLE argv for wrappers whose only flags are
# --value-file / --value-stdin. Four wrappers cannot use it: aspirations-update-goal,
# aspirations-update, aspirations-add-goal and pipeline-update-field each carry a real
# flag table of their own (--source, --override-*, --blocker-ref, --cross-lane, ...).
# They kept hand-rolled parsers and therefore kept the silent `-*)` arm the parser above
# was written to kill — the busiest write path in the loop was the half that was skipped.
#
# This gives them the REFUSAL without the parse. That split is deliberate rather than a
# shortcut:  tracks two live defects inside argv_strict_parse / _resolve_value
# (the `--` end-of-options latch and the empty `--value-file=` payload), and this goal is
# sequenced AFTER it precisely so adopting the parser does not inherit them. A refusal
# helper touches neither code path, so the four can be fixed now and adopt the full parser
# later if their flag tables ever collapse.
#
# Exit 2, same contract as argv_strict_parse — see the EXIT 2 note in the header. Tests
# MUST pin rc == 2, not merely non-zero: the daemon transport path also exits non-zero.
#
# THE THIRD ARGUMENT IS NOT DECORATION. Pass the wrapper's accepted flags,
# space-separated. Without it the refusal can only say "the flags in this script's
# case block", which sends the caller to read source — so the message names the
# defect but not the fix. A refusal is only better than a silent swallow if the
# caller can act on it. `argv_strict_help` prints the same list — so each adopting
# wrapper MUST hold it in a single `_ACCEPTED_FLAGS` variable and pass that to both,
# never two literals. (This comment originally ASSERTED the single-literal property
# as though it were already true; it was not, and fresh-eyes on this goal's own diff
# caught the claim before the duplication could drift. Two strings that must agree
# is precisely the failure class the refusal exists to remove.)
argv_strict_refuse_unknown() {
    local script="$1" flag="$2" accepted="${3-}"
    {
        printf "%s: unknown option '%s' — refusing.\n" "$script" "$flag"
        printf '  This flag used to be appended to a PASSTHROUGH array that nothing reads,\n'
        printf '  so it vanished silently and the NEXT argument slid into a positional slot\n'
        printf '  — writing the wrong value with exit status 0 (g-115-4733).\n'
        if [ -n "$accepted" ]; then
            printf '  Accepted flags: %s\n' "$accepted"
        else
            printf '  Accepted flags are exactly those named in this script'"'"'s case block.\n'
        fi
    } >&2
    exit 2
}

# argv_strict_refuse_extra_positional <script-name> <extra-arg> <max-positionals> [accepted-flags]
#
# WHY A THIRD ENTRY POINT ()
# argv_strict_refuse_unknown above gives a hand-rolled loop the FLAG half of the
# guarantee. It does not give the POSITIONAL half, and the two fail the same way:
# an argument the parser did not expect is dropped on the floor and the command
# succeeds against the wrong target. argv_strict_parse enforces a ceiling at
# L71-77, but it owns the whole argv and knows only --value-file/--value-stdin,
# so the five wrappers with real flag tables of their own cannot use it. They
# adopted the refusal, inherited the flag guarantee, and kept the swallow.
#
# MEASURED on aspirations-release.sh (2026-08-07), which is what this was
# written for. Its catch-all arm was `[ -z "$GOAL_ID" ] && GOAL_ID="$1"; shift`,
# so a queue name passed as a bare second positional vanished and the release went
# to the DEFAULT queue with no complaint:
#     aspirations-release.sh <id> agent          -> "not found in world queue"
#     aspirations-release.sh <id> --source agent -> "not found in agent queue"
# Same intent, opposite target, and only the second is what the caller meant. That
# mis-invocation became plausible only once --source existed () — the
# flag's existence is what teaches a caller the wrapper has a queue argument.
#
# ONLY aspirations-release.sh adopts this today; stating that plainly because the
# two-call-site bar (implementation-discipline rule 3) is met by CANDIDATES, not by
# current callers. It lives here rather than inline for the reason the header gives
# for the parser: aspirations-update.sh, aspirations-update-goal.sh,
# aspirations-add-goal.sh and pipeline-update-field.sh all carry the same
# catch-all shape today, and five hand-rolled copies of one safety refusal is the
# drift class this file exists to remove. Whether each of those four is actually
# WRONG to swallow was not measured here — several collect positionals into an
# array and may validate the arity later; check before adopting.
#
# Exit 2, same contract as the two helpers above — see the EXIT 2 note in the
# header. Tests MUST pin rc == 2, not merely non-zero.
argv_strict_refuse_extra_positional() {
    local script="$1" extra="$2" maxpos="$3" accepted="${4-}"
    {
        printf "%s: unexpected extra argument '%s' (expected %s positional(s)) — refusing.\n" \
            "$script" "$extra" "$maxpos"
        printf '  Extra positionals used to be discarded silently, so a value meant for a\n'
        printf '  flag was accepted, dropped, and the command ran against the DEFAULT\n'
        printf '  target with exit status 0 (g-306-259).\n'
        if [ -n "$accepted" ]; then
            printf '  Did you mean to pass it with a flag? Accepted flags: %s\n' "$accepted"
        fi
    } >&2
    exit 2
}

# argv_strict_refuse_flaglike_value <script-name> <flag> <value> [accepted-flags]
#
# WHY A FOURTH ENTRY POINT ()
# The three helpers above guard the FLAG position and the POSITIONAL position.
# All three are structurally blind to the VALUE position, and not by oversight: a
# token consumed as a flag's value never reaches the `-*)` arm at all, so the
# unknown-flag refusal cannot see it no matter how strict it becomes. A
# value-taking flag whose value is MISSING therefore swallows the NEXT FLAG as its
# value, and the command answers a question nobody asked with exit 0.
#
# MEASURED on aspirations-query.sh (uname -r 6.8.0-136-generic,
# 2026-08-10), same store, same term, varying only the trailing flag:
#     --title-contains 'directive-lane'                         -> n=20
#     --title-contains 'directive-lane' --goal-field status pending -> n=12  (composes)
#     --title-contains 'directive-lane' --goal-field id --full  -> n=0   (id == "--full")
#     --title-contains 'directive-lane' --goal-status --full    -> n=0   (status == "--full")
# Note the second line: the composition works. The zeros come from the value slot
# eating a flag, NOT from the filters conflicting — which is what  was
# filed believing, on a reading taken before the unknown-flag refusal existed.
#
# WHY IT REFUSES EVEN A PLAUSIBLE-LOOKING VALUE. 306 of 6086 live goal titles
# contain a `--token` (122 distinct), so `--title-contains '--apply'` is a real
# thing to want, and this refusal blocks it. That trade is deliberate and cheap in
# ONE direction only: --title-contains is a SUBSTRING match, so dropping the
# leading dashes never loses a match, while a silent zero is a false negative that
# ends an investigation. The message therefore names the workaround rather than
# just the rule.
#
# Exit 2, same contract as the three helpers above. Tests MUST pin rc == 2, not
# merely non-zero: the daemon transport path also exits non-zero.
argv_strict_refuse_flaglike_value() {
    local script="$1" flag="$2" value="$3" accepted="${4-}"
    # An EMPTY value is a different defect (value missing at end of argv, or an
    # unset variable) — do not claim it here. A wrapper's "filter required" check
    # catches it only when no other filter is left, so a wrapper that would drop
    # it silently must refuse it itself (aspirations-query.sh does, ).
    case "$value" in
        -?*) ;;
        *) return 0;;
    esac
    {
        printf "%s: %s was given '%s', which is a flag, not a value — refusing.\n" \
            "$script" "$flag" "$value"
        printf '  A value-taking flag whose value is MISSING swallows the NEXT FLAG as its\n'
        printf '  value, so the command silently answers a different question and still exits\n'
        printf '  0 (g-115-5128). A token eaten as a value never reaches the unknown-flag\n'
        printf '  refusal, so that guard structurally cannot catch this one.\n'
        printf '  If you did mean a literal value starting with "-": substring filters match\n'
        printf '  anywhere, so drop the leading dashes — "apply" matches "--apply".\n'
        if [ -n "$accepted" ]; then
            printf '  Accepted flags: %s\n' "$accepted"
        fi
    } >&2
    exit 2
}

# ── THE VALUE-POSITION RESIDUAL: DECIDED ONCE FOR THE SWEEP () ──
#
# argv_strict_refuse_flaglike_value above refuses a dash-prefixed VALUE. Whether
# every adopting wrapper should call it at every value-taking flag was left open
# per-site, which meant re-deriving it once per wrapper — 22 times as originally
# scoped. Decided here instead, so an adopter reads one rule.
#
# DECISION: refuse a dash-prefixed value at EVERY value-arg site. No numeric
# carve-out. Measured on the sweep's own value domains, 2026-08-22 (echo):
#
#   enum   (--source: world|agent)      no legitimate dash value exists.
#   id     (--id: asp-NNN)              no legitimate dash value exists.
#   text   (--text/--find: substring)   already settled by the  header
#                                       above — substring match means dropping the
#                                       leading dashes never loses a match.
#   int    (--limit, --top)             THE ONLY ARGUABLE CLASS, and it resolves
#                                       the same way. `--limit -1` looks like an
#                                       "unlimited" idiom; it is not one here.
#                                       The daemon's stepping_stones read
#                                       (mind_api/src/endpoints/aspirations.py)
#                                       keeps the raw int on purpose and does
#                                       `archived[:limit]`, so a negative value
#                                       is a PYTHON SLICE — `archived[:-1]`
#                                       silently drops the last record and exits
#                                       0. Refusing converts a silent wrong
#                                       answer into a loud one, which is this
#                                       whole family's purpose.
#
# So the numeric class — the one that looked like it needed an exception — is the
# strongest case FOR the refusal, not against it. Do not add a numeric escape
# hatch without re-measuring the consumer: the question is never "is a negative
# number syntactically plausible" but "what does THIS endpoint do with it".
#
# argv_strict_help <script-name> <positional-form> <accepted-flags> [<extra-note>]
#
# <extra-note> is OPTIONAL and prints last, after the refusal explanation. It
# exists for facts a caller needs that are not flags — e.g. what keys a wrapper's
# default projection emits (), which is invisible from the flag list
# and is exactly what a caller guesses wrong. All 7 existing callers pass three
# args and are unaffected: the parameter defaults to empty and prints nothing.
# Deliberately NOT folded into <accepted-flags>: that literal is shared with the
# REFUSAL messages, so anything added there would print on every unknown-flag
# error too.
#
# WHY THIS SHIPS ALONGSIDE THE REFUSAL ()
# `--help` is a `-*` token, so the refusal above catches it too — and turning
# `--help` into an exit-2 error is a REGRESSION the refusal introduced, not a
# defect it fixed. It is also the worst possible token to regress: the
#  addendum measured that an unfamiliar wrapper's `--help` is the
# first thing a caller types, and on the stdin-reading members of that family it
# already HANGS for 120s. Refusing it merely swaps one unhelpful answer for
# another.
#
# So each wrapper adopting the refusal gets an `-h|--help)` arm BEFORE the `-*)`
# arm, calling this. Exits 0 — help is a successful invocation, not an error, and
# a caller piping `--help` into a script must not see rc=2.
argv_strict_help() {
    local script="$1" form="$2" accepted="$3" extra="${4:-}"
    printf 'Usage: %s %s\n' "$script" "$form"
    printf '  Accepted flags: %s\n' "$accepted"
    printf '  Any other flag is REFUSED with exit 2 (g-115-4733) — it is not silently\n'
    printf '  dropped, and the token after it is not promoted into a positional slot.\n'
    # An `if`, NOT `[ -n "$extra" ] && printf`: adopting wrappers run under
    # `set -e`, where that && list returns 1 whenever extra is empty (the case
    # for all 7 three-arg callers) and would kill the script before `exit 0` —
    # turning --help into a non-zero exit, which is precisely the regression
    # the block above says this function exists to prevent.
    if [ -n "$extra" ]; then printf '%s\n' "$extra"; fi
    exit 0
}

# argv_strict_refuse_multiline_value <script-name> <flag> <value>
#
# WHY A FIFTH ENTRY POINT ()
# The refusals above guard WHICH token lands in which slot. This one guards what
# a value may CONTAIN when the wrapper ships it as an HTTP HEADER — which is how
# every --override-* style justification on the goal and aspiration writers
# travels. A header cannot carry a line break, so a multi-line value malforms the
# request and the daemon answers with an EMPTY-BODY error that blames stdin:
#     aspirations-add-goal.sh --override-duplication $'a\nb'  < valid.json
#       -> {"error": "invalid_body", "detail": "body must be JSON goal object: empty body"}
#     the same value on one line -> aspiration_not_found (the body arrived)
# (echo, 2026-09-26; first hit 2026-09-22 with a 3596-byte justification,
# guard-7278). It is worst for the CAREFUL caller: a long, structured
# justification is exactly where the line breaks come from.
#
# REFUSE, DO NOT STRIP. The value is an audited justification; rewriting it
# silently is worse than refusing it, and the collapse is one idiom the caller
# applies knowingly. CR counts too — `tr '\n' ' '` alone leaves a CRLF file's CRs.
#
# Call it in every arm whose value becomes a header, passing "$1" so the message
# names the flag exactly as typed. test_unknown_flag_refusal.py derives those
# arms from each wrapper's source and fails on one that lacks the call.
# Exit 2, same contract as the helpers above.
argv_strict_refuse_multiline_value() {
    local script="$1" flag="$2" value="${3-}"
    case "$value" in
        *$'\n'*|*$'\r'*) ;;
        *) return 0;;
    esac
    local idiom=$'"$(tr \'\\r\\n\' \'  \' < reason.txt | tr -s \' \')"'
    {
        printf "%s: the value given to %s contains a line break — refusing.\n" "$script" "$flag"
        printf '  %s is sent to the daemon as an HTTP header, which cannot carry a line\n' "$flag"
        printf '  break: the request arrives malformed and the daemon reports an EMPTY BODY,\n'
        printf '  blaming stdin rather than this argument (g-115-10545, guard-7278).\n'
        printf '  Collapse the value to one line and re-run:\n'
        printf '    %s %s\n' "$flag" "$idiom"
    } >&2
    exit 2
}

# argv_strict_resolve_value <script-name> <positional-value-or-empty>
# Echoes the resolved value on stdout. Refuses (exit 2) if more than one source
# was supplied, or if --value-file names a path that does not exist.
argv_strict_resolve_value() {
    local script="$1" positional="${2:-}"
    local srcs=0
    [ -n "$positional" ] && srcs=$((srcs + 1))
    [ -n "$ARGV_VALUE_FILE" ] && srcs=$((srcs + 1))
    [ "$ARGV_VALUE_STDIN" = 1 ] && srcs=$((srcs + 1))
    if [ "$srcs" -gt 1 ]; then
        printf '%s: give the value ONCE — positional, --value-file, or --value-stdin.\n' "$script" >&2
        exit 2
    fi
    if [ -n "$ARGV_VALUE_FILE" ]; then
        if [ ! -f "$ARGV_VALUE_FILE" ]; then
            printf '%s: --value-file not found: %s\n' "$script" "$ARGV_VALUE_FILE" >&2
            exit 2
        fi
        cat "$ARGV_VALUE_FILE"
    elif [ "$ARGV_VALUE_STDIN" = 1 ]; then
        cat
    else
        printf '%s' "$positional"
    fi
}

# argv_strict_expect_echo_check <script-name> <response-json>   ()
#
# WHAT --expect-key PROMISES AND WHAT CAN BREAK THE PROMISE. The daemon refuses a write by id
# (set-field, and since  replace, merge and increment) whose id no longer names the
# record the caller means (the record's content key is not
# the one asserted, or the id has a re-id'd successor and no key was given). The refusal is
# the daemon's, and a daemon that PREDATES the parameter ignores it and still answers 200
# (guard-5505): the write lands unasserted while the caller believes it was checked. So a
# caller that sent a key must see proof the compare RAN. The daemon echoes it as
# precondition{checked, expect_key}; this prints it on stderr as
#     [<script>] precondition_checked record-key=<key>
# and, when the echo is missing or names another key, exits 5 — distinct from the argv
# refusal (2), the guard refusal (3) and the daemon's own refusals (1). The write HAS landed
# in that case, which the message says: the record was already printed above it.
#
# Call it after the wrapper has printed a 200. A no-op when no --expect-key was given.
# Needs rt_python_launcher, so source _runtime.sh first. Same shape as the update-goal
# wrapper's precondition_checked line, whose callers also require it.
argv_strict_expect_echo_check() {
    local script="$1" resp="$2" got
    [ -n "${ARGV_EXPECT_KEY:-}" ] || return 0
    # shellcheck disable=SC2086
    got="$(printf '%s' "$resp" | EXPECT="$ARGV_EXPECT_KEY" $(rt_python_launcher) -c "
import json, os, sys
want = os.environ['EXPECT'].strip().lower()
pc = json.load(sys.stdin).get('precondition') or {}
print(want if pc.get('checked') and pc.get('expect_key') == want else '')
")"
    if [ -n "$got" ]; then
        printf '[%s] precondition_checked record-key=%s\n' "$script" "$got" >&2
        return 0
    fi
    {
        printf '%s: --expect-key was sent but the daemon answered 200 with no precondition echo — the\n' "$script"
        printf '  compare did NOT run: this daemon predates --expect-key and ignored it (guard-5505).\n'
        printf '  The write HAS landed (the record is printed above). Check it is the record you meant,\n'
        printf '  and restart the daemon so it loads this release before relying on --expect-key.\n'
    } >&2
    exit 5
}
