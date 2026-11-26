#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-29. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
# wm-append — daemon-aware wrapper. Appends a JSON item to an array slot
# in working memory.
#
# Hot path:
#   1. Skinny PROJECT_ROOT resolve (no _paths.sh)
#   2. Read stdin body (JSON item to append)
#   3. POST /v1/wm/append?slot=<name>
#   4. On 200, print nothing (CLI printed nothing on success)
#
# Usage: echo '{"key":"value"}' | bash core/scripts/wm-append.sh <slot>
set -euo pipefail

# --- Skinny PROJECT_ROOT resolve ------------------------------------------
_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# --- Parse args -----------------------------------------------------------
# EXACTLY ONE positional — the slot name. No flags, no second argument.
#
# : this was a bare catch-all (`case "$1" in *) SLOT="$1"; shift;;`)
# that ASSIGNED on every token, so the LAST one won and any token at all became
# the slot name. Both halves have to be refused, and only one of them is a flag:
#
#   `wm-append.sh spark_capture --json`        -> slot=--json. Caught downstream
#       since , but the wrapper discards the daemon's stderr, so the
#       operator sees rc=1 with EMPTY stdout and stderr (measured 2026-08-19,
#       alpha worker Body, uname -r 6.8.0-137-generic).
#   `wm-append.sh spark_capture exp_capture`   -> slot=exp_capture. BOTH names
#       are registered, so the unknown-lane refusal has no basis to object: the
#       entry lands in the WRONG lane at HTTP 200. Nothing downstream can catch
#       this one — it is the half a leading-dash-only fix misses.
#
# Refuse HERE rather than leaning on the daemon: this is the call site, the
# offending token can be named verbatim, and no round trip is spent. guard-4437
# is the general form — last-wins arg handling silently voids the earlier value
# and still exits 0.
SLOT=""
_seen=0
for arg in "$@"; do
    case "$arg" in
        -*)
            echo "Error: '$arg' starts with '-', so it is a command-line flag, not a slot name. wm-append.sh accepts no flags — pass the slot as the only argument. Usage: wm-append.sh <slot>" >&2
            exit 1;;
    esac
    if [ "$_seen" -ne 0 ]; then
        echo "Error: unexpected second argument '$arg' — the slot is already '$SLOT'. wm-append.sh takes exactly one positional, and silently preferring one over the other is the defect this refusal exists to prevent. Usage: wm-append.sh <slot>" >&2
        exit 1
    fi
    SLOT="$arg"
    _seen=1
done

if [ -z "$SLOT" ]; then
    echo "Error: slot name required. Usage: wm-append.sh <slot>" >&2
    exit 1
fi

# Read stdin (the JSON item) BEFORE invoking the daemon. Bounded: an open-but-idle
# stdin exits 2 with a usage error instead of wedging ().
source "$CORE_ROOT/scripts/_stdin_body.sh"
stdin_body_read "wm-append.sh" "<slot>"
BODY="$STDIN_BODY"

# --- Daemon path ----------------------------------------------------------
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_runtime.sh"

# : capture the response instead of discarding it. The daemon has
# reported `evicted` since , and this `> /dev/null` is why no operator
# ever saw it — that field had never once reached a caller in the whole time it
# existed. A fix is not shipped when the producer emits it; it is shipped when a
# consumer displays it (guard-742/547 one layer further out — daemon-vs-wrapper
# rather than CLI-vs-daemon).
#
# WHAT AN EVICTION MEANS HERE, post-: the newcomer is now protected, so
# the entry destroyed is always an OLD one. WHICH old one is NOT fixed, and this
# comment asserted the wrong half of it until . Victim selection became
# floor-aware in  (wm_write.py::append_slot):
#   flagged > (limit - _unflagged_floor)  -> the oldest FLAGGED entry goes
#   otherwise                             -> the oldest UNFLAGGED entry goes
# Those two victims have OPPOSITE recoverability. A flagged entry was mirrored to
# this Body's session/-rooted carrier at append time, which is uncapped and lives
# in the store, and capture_fast_lane delivers from there — so evicting it drops a
# redundant second copy. An unflagged entry was never mirrored anywhere: the WM
# slot is its only existence, so its eviction is the unrecoverable one.
# THE WRAPPER CANNOT TELL THEM APART. The daemon reports `evicted` as a bare
# COUNT, so this layer must not name a victim class it did not observe
# (guard-2947). Saying "the one that has waited longest for the reducer"
# unconditionally is false in the flagged branch, and it is not a harmless
# imprecision: a prior Body read that line, concluded that relaying through this
# lane would destroy another goal's undelivered observation, and routed around the
# lane entirely — when the append it declined to make would have evicted a
# carrier-backed peer. Measured 2026-08-22 on the live path: spark_capture at
# 50/50 with flagged=40 == limit-floor, one flagged append, unflagged held at 10.
# That is worth one stderr line.
# STDOUT stays silent on success (the documented contract above, and callers
# parse it); diagnostics go to STDERR, which is the channel a non-blocking
# notice belongs on.
rc=0
# RELAY THE DAEMON'S STDERR ON FAILURE (). This call used to end in
# `2>/dev/null`, which discarded the one thing a caller needs when the append is
# REFUSED. wm.py's _validate_knowledge_debt_entry rejects an unresolvable
# node_key with a 250-byte diagnostic naming the three valid forms; through this
# wrapper the caller saw rc=1 and ZERO bytes, so a correct, deliberate refusal
# was indistinguishable from an unexplained failure -- and the comment at the
# top of this file already recorded that the stderr was being discarded.
# guard-3662 exactly: `2>/dev/null` on a deliberately-hardened script re-buries
# the refusal that was built to save you. guard-114: wrappers invoking external
# commands must not suppress stderr.
# Relayed ONLY on non-zero rc, so the success path stays as quiet as before and
# the stdout contract (silent on success; callers parse it) is untouched.
_WM_ERR="$(mktemp 2>/dev/null || echo /tmp/wm-append-err.$$)"
RESP="$(rt_call POST /v1/wm/append \
    --query "slot=$(rt_url_encode "$SLOT")" \
    --body-string "$BODY" 2>"$_WM_ERR")" || rc=$?
if [ "$rc" != "0" ] && [ -s "$_WM_ERR" ]; then cat "$_WM_ERR" >&2; fi
rm -f "$_WM_ERR"

_emit_notice() {
    # : WHERE the write landed. wm-append routes some slots to the YAML
    # TOP LEVEL (TOP_LEVEL_KEYS in wm_write.py) and the rest under the `slots:`
    # mapping, and until now nothing at the call site said which. That is not a
    # cosmetic detail: a hand-rolled read of the wrong level returns a clean,
    # plausible 0 that is byte-identical to "this slot is empty", so the caller
    # gets no error to notice. Measured in ONE session, in BOTH directions
    # () — top-level `goals_completed_this_session` read as 0 under
    # `slots:`, and `spark_capture` read as 0 at the top level, each immediately
    # after a successful append. Placement is also consulted by the PRUNE path,
    # so it is not merely a cosmetic routing detail: wm.py's eviction loop
    # iterates the `slots:` mapping (`slots[slot_name] = None`), and
    # `_is_cadence_tracker` special-cases TOP_LEVEL_KEYS explicitly. The
    # eviction ASYMMETRY between a top-level key and a field nested inside a
    # slot is guard-1544's subject — read it there rather than inferring a
    # mechanism from this line; the two senses of "top-level" in play (YAML top
    # level vs slot-rather-than-nested-field) are easy to conflate, and an
    # earlier draft of this comment did exactly that.
    #
    # Printed on EVERY append, not just the surprising case: which case is
    # surprising depends on the reader's prior, and a notice that fires only when
    # someone already guessed right is the defect restated. Extract with
    # [^"]* rather than a greedy .* — the value is a short enum, and a greedy
    # match would swallow the rest of the JSON object.
    _p="$(printf '%s\n' "$RESP" \
        | sed -n 's/.*"placement"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -1)"
    # `if`/`case`, never an `&&` chain: this file runs under `set -e`, so a
    # trailing `&&` list whose final test fails returns non-zero from the
    # function and aborts the wrapper before its `exit 0` (the lesson already
    # learned one branch below). A null/absent placement prints nothing — the
    # resolver never ran, which is a third fact, not a placement.
    # The line opens with "OK: appended" and "Nothing to fix" because it prints on
    # EVERY successful append (rb-7658): worded as a warning, 18 of 27 worker-Body
    # appends were followed by re-appends and code reads, measured 2026-11-23.
    case "$_p" in
        top-level)
            echo "[wm-append] OK: appended to '$SLOT'. Nothing to fix. It lives at the YAML TOP LEVEL of working-memory.yaml, not under slots:, so read it back with wm-read.sh, which resolves both." >&2
            ;;
        slots)
            echo "[wm-append] OK: appended to '$SLOT'. Nothing to fix. It lives under slots: in working-memory.yaml, not at the top level, so read it back with wm-read.sh, which resolves both." >&2
            ;;
    esac
    # The captured group is a JSON string BODY, so its inner quotes are still
    # backslash-escaped; un-escape them or the operator reads `\"load_bearing\"`
    # in advice they are meant to copy.
    case "$RESP" in
        *'"warning"'*)
            printf '%s\n' "$RESP" \
                | sed -n 's/.*"warning"[[:space:]]*:[[:space:]]*"\(.*\)".*/[wm-append] \1/p' \
                | sed 's/\\"/"/g' \
                | head -1 >&2
            ;;
    esac
    # `evicted` is a plain int and carries no `warning`, so it needs its own
    # branch. EXTRACT then compare numerically. A `case` glob combining
    # [[:space:]] with an optional-zero prefix was tried first and matched
    # NEITHER `"evicted": 1` NOR `"evicted": 0` — i.e. it was silent always.
    # That defect is only visible if you positive-control the NON-ZERO shape
    # too (guard-2421): probing the zero shape alone returns "no match", which
    # is exactly what correct filtering looks like, so an always-quiet emitter
    # would have shipped looking right.
    _n="$(printf '%s\n' "$RESP" \
        | sed -n 's/.*"evicted"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' | head -1)"
    # `if`, not an `&&` chain: this file runs under `set -e`, so a trailing
    # `&&` list whose final test fails returns non-zero from the function and
    # aborts the wrapper BEFORE its `exit 0` — turning a successful append into
    # a failed one on the quiet path, which is the common path.
    if [ -n "${_n:-}" ] && [ "$_n" != "0" ]; then
        _plural="entries"
        [ "$_n" = "1" ] && _plural="entry"
        echo "[wm-append] '$SLOT' is at its cap — $_n older $_plural evicted to make room. Victim selection is floor-aware (g-306-316) and this wrapper sees only the COUNT, not the class: if flagged entries exceed (cap - unflagged_floor) the oldest FLAGGED one goes, and it is carrier-backed — which makes delivery POSSIBLE, not certain: the entry reaches the reducer only if this Body's carrier PUSH is working. That used to be structurally impossible on a non-reducer Body, because the carrier lived inside the claim-protected agent tree and a worker never holds the runner claim (measured: 101 undelivered rows on one worker box). g-306-420 moved it to world/body-carriers/<agent>/, which is claim-EXEMPT, so a worker push now WORKS — verified from a worker Body on 2026-09-03, 15,742 B present under that key in the authoritative store. It is still a precondition and not a guarantee: a transport failure, or a Body still running pre-g-306-420 code, leaves the entry undelivered. The tell is '[body-capture-carrier] push FAILED', and WHERE it lands depends on the write path: from the CLI it reaches your stderr, but this wrapper writes through the DAEMON, so there it goes to the daemon's log and NOT to your terminal — and only once per daemon LIFETIME, which can be days. Absence of that line in your terminal is therefore NOT evidence the carrier is delivering (g-306-420) -- but you no longer have to infer it from an absence: since g-318-156 F6 the daemon reports carrier_pushed on every append (true = the store write returned without raising, false = local-only, null = no carrier write attempted) and this wrapper prints it in both directions. Otherwise the oldest UNFLAGGED one goes, and the WM slot was its only copy — so what became of it is the archive line printed below for THIS append (g-115-9852): on a worker Body WM every capture victim is copied beside the WM before it is removed, which makes it a RECORD and not a delivery because nothing reads that copy (g-115-12905), and an unflagged entry of a goal this Body worked (claimed, released or completed) is not picked as the victim while the lane is under twice its cap; on any other WM the append path copies nothing. On a REDUCER, do not route around this lane on the assumption that every eviction destroys undelivered mail — there, on a lane saturated with flagged entries, it does not (g-306-353)." >&2
    fi
    # : what became of the victims, per append. The daemon reports
    # `evicted_archived` (null = no archive applies, else how many of `evicted`
    # were copied first) and `eviction_deferred` (victims KEPT because their copy
    # failed). Digits only: a null leaves _ea empty, which is its own fact.
    _ea="$(printf '%s\n' "$RESP" \
        | sed -n 's/.*"evicted_archived"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' | head -1)"
    _ed="$(printf '%s\n' "$RESP" \
        | sed -n 's/.*"eviction_deferred"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' | head -1)"
    # : WHY victims were kept. A quoted string or null; a null leaves
    # _edr empty, and an empty reason reads as the archive failure, the only
    # reason that existed before this field did.
    _edr="$(printf '%s\n' "$RESP" \
        | sed -n 's/.*"eviction_deferred_reason"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -1)"
    # : how many of the evicted were UNFLAGGED sq-013 relays mirrored
    # into this Body's carrier before removal. Digits only; a daemon that predates
    # the field leaves _erc empty and the line below stays silent. (Not `_rc`:
    # `$rc` is this wrapper's own exit-status variable.)
    _erc="$(printf '%s\n' "$RESP" \
        | sed -n 's/.*"evicted_relays_carried"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' | head -1)"
    # `if`, never an `&&` chain — the set -e lesson recorded above.
    if [ -n "${_n:-}" ] && [ "$_n" != "0" ] && [ -n "${_ea:-}" ]; then
        if [ "$_ea" != "0" ] && [ "$SLOT" = "knowledge_debt" ]; then
            # : a debt row is archived on EITHER WM, so the capture line below
            # (beside this Body's WM, deliver it with load_bearing) would misplace the file
            # and give advice that does not apply to a debt row.
            echo "[wm-append] archived: $_ea of the $_n evicted knowledge_debt rows copied to capture-evictions-archive.jsonl before removal (beside this Body's working-memory.yaml on a Body WM, under the agent's sessions/ directory on the agent-wide WM). Each row holds the whole entry: if that debt is still owed, re-append it or re-home it as a goal from there. The copy is a RECORD and nothing replays it (g-115-5034)." >&2
        elif [ "$_ea" != "0" ]; then
            echo "[wm-append] archived: $_ea of the $_n evicted copied to capture-evictions-archive.jsonl beside this Body's working-memory.yaml before removal. That copy is a RECORD, not a delivery: the file is staged with the Body WM at close and at reap, but no process reads it, so nothing replays those entries to the reducer. Treat an archived entry as NOT delivered (an sq-013 relay that a carried: line below reports is the exception: it was also mirrored to the carrier). To deliver one the reducer needs, append it with load_bearing set to true (the carrier), or write the experience with experience-add.sh on the box that holds the claim (g-115-12905)." >&2
        fi
        _un=$(( _n - _ea ))
        if [ "$_un" -gt 0 ]; then
            echo "[wm-append] UNARCHIVED: $_un of the $_n evicted had NO copy written — the archive kept failing and the lane had passed its growth ceiling, so the bound won. Those entries are gone from this Body." >&2
        fi
    fi
    # : an UNFLAGGED sq-013 relay is a filing request, and the archive
    # above is no delivery, so the daemon mirrors it into the carrier as a flagged
    # COPY while it is evicted. Nothing in the lane was re-flagged. Silent when
    # none were carried (0 or absent), like every other branch here.
    if [ -n "${_n:-}" ] && [ "$_n" != "0" ] && [ -n "${_erc:-}" ] && [ "$_erc" != "0" ]; then
        echo "[wm-append] carried: $_erc of the $_n evicted were UNFLAGGED sq-013 relays, mirrored into this Body's carrier as flagged copies before removal so they reach the reducer through the carrier instead of dying with the archive. Check the carrier: line for whether that push went through: if it reads NOT delivered, these relays are no longer in the working memory, so they wait in the local carrier until a later push succeeds (every later load-bearing or carried append re-pushes the whole file) (g-115-14735)." >&2
    fi
    if [ -n "${_ed:-}" ] && [ "$_ed" != "0" ]; then
        # : `eviction_deferred` counts what was KEPT over the cap, not what
        # this call POPPED, and one call can do both: pop an unprotected victim, then
        # stop at a protected one. "Nothing was lost by this append" used to print
        # beside "N older entries evicted" and said the opposite of it. Both counts
        # are stated here, side by side, and the all-clear is made only when nothing
        # was popped. `_n` is the popped count read above; null leaves it empty.
        _popped="${_n:-0}"
        if [ "$_popped" = "0" ]; then
            _popnote="Nothing was lost by this append."
        else
            _pl="entries"
            if [ "$_popped" = "1" ]; then _pl="entry"; fi
            _popnote="This append DID remove $_popped other $_pl (the lines above say what became of each); only the entries KEPT over the cap are still in the lane."
        fi
        case "${_edr:-}" in
            readable_protected)
                echo "[wm-append] KEPT: '$SLOT' is $_ed over its cap because every remaining eviction candidate is an unflagged entry of a goal this Body completed, claimed or released, which the reducer reads when the Body closes. POPPED by this append: $_popped. KEPT over the cap: $_ed. $_popnote The lane grows until its ceiling (EVICTION_ARCHIVE_CEILING times the cap, wm_write.py); past that the oldest candidate is removed and only archived, which is a record and not a delivery. To deliver one sooner, append it with load_bearing set to true." >&2
                ;;
            *)
                echo "[wm-append] ARCHIVE WRITE FAILED: $_ed entries KEPT over '$SLOT''s cap because their copy to capture-evictions-archive.jsonl could not be written. POPPED by this append: $_popped. KEPT over the cap: $_ed. $_popnote The lane now grows until its growth ceiling (EVICTION_ARCHIVE_CEILING times the cap, wm_write.py), past which victims are removed UNARCHIVED. Check that this Body's session dir is writable." >&2
                ;;
        esac
    fi
    #  F6: DELIVERY, stated positively. The carrier's own failure
    # message is written ONCE PER PROCESS to stderr, and on this wrapper's path
    # that stderr is the DAEMON's log — not your terminal — so a caller's only
    # available evidence of health used to be the ABSENCE of a string it could
    # never have seen anyway. rb-5828: a green check that cannot be shown to go
    # red is not evidence. The daemon now reports `carrier_pushed` on every
    # append and this branch is the consumer that makes it visible — a producer
    # nobody displays is not shipped (the  lesson, one layer out).
    #
    # Printed in BOTH directions on purpose, exactly as `placement` is: a reader
    # who has never seen the healthy line cannot read anything into its absence,
    # so the true case is what gives the false case meaning. It fires only on a
    # load_bearing capture append, so it is rare by construction.
    #
    # Extract a BARE WORD ([a-z]) — this value is an unquoted JSON literal
    # (true/false/null), unlike "placement" whose value is a quoted string.
    _cp="$(printf '%s\n' "$RESP" \
        | sed -n 's/.*"carrier_pushed"[[:space:]]*:[[:space:]]*\([a-z][a-z]*\).*/\1/p' | head -1)"
    # `case`, never an `&&` chain: this file runs under `set -e` and a trailing
    # `&&` whose final test fails returns non-zero from this function, aborting
    # the wrapper before its `exit 0` — the lesson the two branches above record.
    # null / absent prints NOTHING, deliberately: "no carrier write was
    # attempted for this append" is a THIRD FACT, not a failed delivery, and
    # collapsing it into the false branch would alarm on every ordinary append.
    case "$_cp" in
        true)
            echo "[wm-append] carrier: pushed — this load-bearing entry reached the store, so capture_fast_lane can deliver it to the reducer without waiting for consolidation. 'pushed' means the store write returned without raising; it is an ATTEMPT, not a verified read-back." >&2
            ;;
        false)
            echo "[wm-append] carrier: NOT delivered — the push failed, so this load-bearing entry exists only in the local carrier and will reach the reducer at the close-time full merge instead of through the priority lane. It is not lost; it loses the acceleration. A NoClaimError here is STRUCTURAL, not transient (g-306-420) — check the daemon log for '[body-capture-carrier] push FAILED', which names the exception class." >&2
            ;;
    esac
}

case $rc in
    0) _emit_notice; exit 0;;
    2) exit 1;;
    3)
        # DAEMON-ONLY (2026-05-29 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            # Same stderr relay as the primary call site above ().
            _WM_ERR2="$(mktemp 2>/dev/null || echo /tmp/wm-append-err2.$$)"
            RESP="$(rt_call POST /v1/wm/append \
                --query "slot=$(rt_url_encode "$SLOT")" \
                --body-string "$BODY" 2>"$_WM_ERR2")" || rc=$?
            if [ "$rc" != "0" ] && [ -s "$_WM_ERR2" ]; then cat "$_WM_ERR2" >&2; fi
            rm -f "$_WM_ERR2"
            if [ "$rc" = "0" ]; then _emit_notice; exit 0; fi
        fi
        rt_no_daemon_error "wm-append.sh";;
    *) exit $rc;;
esac
