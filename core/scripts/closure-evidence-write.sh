#!/usr/bin/env bash
# closure-evidence-write — the ONE implementation of "put the closure narrative
# on the goal record", shared by both loop orchestrators.
#
# WHY THIS FILE EXISTS (). Closure evidence is the `outcome_note`
# field on a goal record. Until now exactly one thing produced it on the close
# path: `iteration-close.sh do_verify` Step 3 (), which the REDUCER
# runs every iteration. A WORKER Body deliberately skips verify — worker-loop
# Phase 4 says so and names do_verify Step 3 by name — so no code produced a
# worker's evidence at all. Measured 2026-08-09 on : the live worker sat
# at 48/48 notes, which looks fine and is the trap — that rate was DISPOSITIONAL
# (one agent following the contract by hand), not mechanical. Nothing would have
# caught the next worker that skipped it, and arming any enforcement gate on
# outcome_note would have refused 100% of worker closures while passing reducer
# ones — manufacturing the very asymmetry  exists to prevent.
#
# WHY A SHARED SCRIPT AND NOT A SECOND COPY IN worker-loop. guard-2676 (the
# no-transcription contract): a worker capability is a scoped CALL into the
# shared component, never a restatement of its steps. Two copies of the
# never-clobber rule would drift the first time one side is edited, and nothing
# would fail when they did. Both orchestrators now call THIS.
#
# WHAT IS DELIBERATELY NOT CHANGED. This script writes evidence only: it does
# not clear team-state in_flight (-d: a second clear on the worker path
# would defeat the claimed_by_sid ownership test in worker_close_in_flight_clear.py),
# does not set status and does not close the goal. The STATUS write is a
# separate step — the reducer's do_verify, and since 2026-08-16 the worker's
# too (worker-loop Phase 4a calls `iteration-close.sh --phase verify` right after
# this producer, ordered so this rich narrative wins over do_verify's one-line
# write-if-absent note; ). state-update / learning-gate / spark /
# productivity-check remain reducer-only and this script touches none of them.
#
# WHAT THE NARRATIVE MUST CARRY (). On a completed goal the note opens
# with the per-outcome evidence table, one row per verification outcome:
#   OUTCOME <n>: MET — <measured value>. Source: <command + output | path | store key | sha | two timestamps>
#   OUTCOME <n>: NOT MET — <what is missing>; deferred to <goal-id>
# This script writes whatever it is given. The CHECK is closure-evidence-gate.py,
# which do_verify runs before the status write. Because this script never
# clobbers, a note it writes without the table stays on the record. The fix is
# an appended corrected row, whose command the refusal prints (), or a
# re-run with --outcome-note-file. Spec:
# core/config/conventions/goal-schemas.md § Closure Evidence Table.
#
# CONTRACT
#   closure-evidence-write.sh --goal <id> --source <world|agent> \
#       (--summary <text> | --summary-file <path>) [--prefix <label>]
#       -> write-if-absent on a ONE-SHOT goal (never clobber) — EXCEPT a note
#          carrying this script's own marker stamped at an EARLIER non-terminal
#          close status: a later TERMINAL close supersedes it, header first and
#          the interim text kept below (). With --stage-file, a terminal
#          --closing-status is the status a ONE-SHOT note is judged and stamped
#          at, because the note lands with that status write (); on a RECURRING
#          goal at achievedCount >= 2 the prior occurrence's note is SUPERSEDED
#          with a header naming its length and the run stamp (, and
#          see the block at the write site for why replace beats append).
#          A ONE-SHOT note made only of release blocks is not a closing summary
#          (): a terminal close (the record's status, or
#          --closing-status <s> from a caller that has not written it yet) writes
#          its summary first and keeps the release text below.
#          ALWAYS exits 0 (see NON-FATAL below).
#   closure-evidence-write.sh --goal <id> --source <world|agent> \
#       (--summary <text> | --summary-file <path>) --stage-file <path> [--prefix <label>]
#       -> the same decisions, but a note that WOULD be written goes to <path> and the
#          store is not touched (): the caller lands it on its status write,
#          one rewrite where this write plus that one made two. <path> is removed on
#          entry, so a file there after the call was staged by THIS call (guard-7385).
#          A RECURRING goal is still written directly (its status carries no note).
#   closure-evidence-write.sh --goal <id> --source <world|agent> --probe-only
#       -> prints the existing outcome_note (empty if absent/unknown), exit 0.
#
# NON-FATAL BY CONTRACT. On the reducer path the goal's status is already
# committed before this runs, so a non-zero exit would strand the close in a
# state the caller cannot read from the rc. On the worker path a hard failure
# here would abort a work unit whose real output already landed. Failures are
# ANNOUNCED on stderr with the exact recovery command, never swallowed and never
# fatal. Callers must not branch on the rc.
#
# FAIL-OPEN PROBE. Any error, unparseable payload, or missing goal yields the
# empty string. Empty means "unknown or absent", never "verified absent" — which
# is safe in the only direction that matters here: empty => write,
# non-empty => refuse to overwrite.
set -uo pipefail

# Skinny PROJECT_ROOT resolve, matching the sibling wrappers (no _paths.sh —
# this runs on the close path of every iteration).
_SELF="$(cd "$(dirname "$0")" && pwd)"
# py -3 on Windows, python3 elsewhere: never a bare `py -3` (, guard-1098).
source "$_SELF/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3
PROJECT_ROOT="$(cd "$_SELF/../.." && pwd)"
SCRIPT_DIR="$PROJECT_ROOT/core/scripts"
# Hand python a native path (). iteration-close.sh sources _platform.sh, so it
# runs this with MSYS_NO_PATHCONV=1 inherited: MSYS then passes the /c/... form `pwd` gave
# through unconverted, Windows python opens C:\c\..., the stale-source gate never ran and a
# worker note went out unsigned. SCRIPT_DIR stays POSIX: the PATH prepend and the bash calls
# below need that form. No cygpath off Windows.
_PY_SCRIPT_DIR="$SCRIPT_DIR"
if command -v cygpath >/dev/null 2>&1; then _PY_SCRIPT_DIR="$(cygpath -m "$SCRIPT_DIR")"; fi

#  BELT: resolve `python3` independently of the CALLER's PATH. The
# probe below pipes into a bare `python3`, and on a box where that name does not
# resolve (measured: Git-bash, where /usr/bin is C:\Program Files\Git\usr\bin and
# carries no python3) the probe emits NOTHING — which the caller could not tell
# from "this goal has no note". One PATH prepend, guarded on the dir existing,
# keeps the deliberate no-_paths.sh posture above intact. This is the belt; the
# fail-CLOSED branch at the probe consumer is the braces, and it is the half that
# must hold when python3 fails for a reason a shim cannot fix (a poisoned
# PYTHONHOME, a daemon refusal, a timeout).
[[ -d "$SCRIPT_DIR/.python-shim" ]] && PATH="$SCRIPT_DIR/.python-shim:$PATH"

GOAL_ID=""
SOURCE=""
SUMMARY=""
SUMMARY_FILE=""
OVERRIDE_STALE_SOURCE=""
STAGE_FILE=""
CLOSING_STATUS=""
# : caller asserts achievedCount has NOT been incremented for THIS
# occurrence yet (the worker path stages/writes BEFORE complete-by bumps it),
# so the effective occurrence is _ach + 1, not the stored _ach. The recurring
# supersede compares the deferral stamp against that effective occurrence, not
# the stored count. Never passed by the reducer path, whose evidence write runs
# AFTER complete-by incremented.
PRE_INCREMENT=0
# The caller supplies its OWN bracketed prefix so each orchestrator's existing
# message shape survives verbatim — do_verify's lines were "[iteration-close]
# verify: ..." before this extraction and must stay byte-identical, since
# operators grep for them and the retry hint is copy-pasted from them.
PREFIX="[closure-evidence]"
PROBE_ONLY=0

# guard-1224: every value-taking arm uses `shift $(( $# >= 2 ? 2 : 1 ))`, never a
# bare `shift 2`. With the flag passed LAST and no value, `${2:-}` substitutes
# empty and `shift 2` FAILS at $#==1; this script sets `-uo pipefail` but not
# `-e`, so the failure is not fatal, $1 never advances, and the loop spins
# forever. Caught here by the repo-wide scanner test_shift2_argv_hang.py on the
# first full-suite run after this file was written — the 12 targeted tests in
# test_worker_closure_evidence.py all passed, because none of them passes a flag
# last with no value.
while [[ $# -gt 0 ]]; do
    case "$1" in
        --goal|--goal-id) GOAL_ID="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        --source)         SOURCE="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        --summary)        SUMMARY="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        --summary-file)   SUMMARY_FILE="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        --override-stale-source) OVERRIDE_STALE_SOURCE="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        --stage-file)     STAGE_FILE="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        # : the status the caller is about to write. A staged narrative is
        # composed BEFORE that write, while the record still reads open. The release-only
        # arm below reads it, and so does a staged note's one-shot stamp ().
        --closing-status) CLOSING_STATUS="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        --prefix)         PREFIX="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        --probe-only)     PROBE_ONLY=1; shift;;
        # : caller asserts achievedCount has NOT been bumped for this
        # occurrence yet (worker recurring write before complete-by), so the
        # effective occurrence number is _ach + 1, not the stored _ach.
        --pre-increment-count) PRE_INCREMENT=1; shift;;
        # : caller asserts a note may ALREADY have been written for
        # THIS occurrence, so an existing note is NOT prior-occurrence residue
        # and the recurring-supersede branch below must not fire. Set by
        # iteration-close.sh do_verify on the WORKER path, where worker-loop
        # Phase 3.9 writes the rich narrative seconds before Phase 4a calls
        # do_verify. Never set on the reducer path, where do_verify's write IS
        # the first write of the occurrence and superseding is correct.
        --no-supersede)   NO_SUPERSEDE=1; shift;;
        *)
            # Refuse rather than silently absorbing ( / : a
            # write-only PASSTHROUGH array is how a value meant for a flag gets
            # dropped while the command still exits 0).
            echo "$PREFIX closure-evidence-write: unknown argument '$1'" >&2
            exit 2;;
    esac
done

if [[ -z "$GOAL_ID" ]]; then
    echo "$PREFIX closure-evidence-write: --goal is required" >&2
    exit 2
fi

# , guard-7385: a staged file is only ever the product of THIS call. Removed
# before any decision below, so no decline (existing note, stale source, failed probe)
# can leave an earlier call's file in place for the caller to land as this goal's note.
[[ -n "$STAGE_FILE" ]] && rm -f -- "$STAGE_FILE"

# --- probe -----------------------------------------------------------------
# Deliberately aspirations-query.sh --full, NOT aspirations-read.sh: read
# returns the WHOLE aspiration ( measured at 15 MB on 2026-08-08) and
# this runs on the close path of every iteration. --full projects outcome_note
# on a single-goal query.
#
# ONE call, and deliberately NO --source and NO --json (, merged in
# from origin/main while this file was being written). That wrapper never parsed
# either flag — both hit its catch-all arm and landed in a write-only PASSTHROUGH
# array nothing read — and as of 21c516981 it REFUSES unknown flags with rc=2
# instead of swallowing them. The endpoint is union-by-design (aspirations_query.py
# builds `sources` from world + agent unconditionally), so one invocation already
# covers both queues and the `for src in ${SOURCE:-world agent}` loop this
# replaced was running the identical query twice.
#
# THE ORDER MATTERED AND IT NEARLY INVERTED.  deliberately fixed the
# caller BEFORE landing the refusal, precisely because a refused query returns
# empty here and empty means "no note -> safe to write" — a refusal would have
# silently disarmed the never-clobber guard below. That care was defeated by the
# merge: this file was new and unconflicted, so it re-introduced the exact caller
# shape they had removed, invisibly. Extracting the probe is what makes this a
# ONE-PLACE port instead of a second silent re-introduction.
#
# --source is still a real flag on THIS script — it is forwarded to the WRITE
# (aspirations-update-goal.sh does parse it). It is only the QUERY that must not
# receive it. That asymmetry is deliberate, not an oversight.
#
# RESIDUAL, stated rather than hidden: 2>/dev/null on the query keeps a future
# unknown-flag refusal quiet, which is the same silence that let the original
# defect live. Kept to match 's own shape in iteration-close.sh rather
# than diverging (guard-2676); the real protection is that no unknown flag is
# passed. Keep the invocation on ONE line — shape-based test pins locate this
# call by source text and stop matching if it is reshaped (guard-2921).
# ONE query, TWO consumers. _probe_record emits a single metadata line followed
# by the raw note; _probe_note keeps its original contract by dropping line 1.
# The recurring metadata rides along on the query that already runs, so the
# close path pays for no second round trip ().
#
# FAIL-OPEN DIRECTION IS PRESERVED AND IS NOT SYMMETRIC. Any failure yields
# `recurring=0 achieved=0` plus an empty note. Empty note => write (as before).
# A present note with unreadable metadata => recurring=0 => REFUSE, i.e. exactly
# today's behaviour. So a broken probe can never turn the supersede branch on.
_probe_record() {
    bash "$SCRIPT_DIR/aspirations-query.sh" --goal-field id "$GOAL_ID" --full 2>/dev/null \
          | CEW_GID="$GOAL_ID" CEW_SCRIPTS="$_PY_SCRIPT_DIR" python3 -c '
import hashlib, json, os, sys
# UTF-8 and a bare "\n" on every platform: a Windows text stream writes "\n" as
# "\r\n", so the note read back here would never match the text it was written from.
sys.stdout.reconfigure(encoding="utf-8", newline="\n")
try:
    rows = json.load(sys.stdin)
except Exception:
    sys.stdout.write("recurring=0 achieved=0\n")
    sys.exit(0)
gid = os.environ["CEW_GID"]
for g in rows or []:
    if g.get("id") == gid or g.get("goal_id") == gid:
        try:
            ach = int(g.get("achievedCount") or 0)
        except Exception:
            ach = 0
        note = g.get("outcome_note") or ""
        # sha= is the hash of the stored text byte for byte (): the
        # bash capture below strips trailing newlines, so the compare-and-swap of
        # the shrink-floor override cannot be computed from the captured copy.
        # status= (): the CURRENT status of the goal rides the same
        # read — the one-shot arm needs to tell a TERMINAL close (the interim
        # note is a superseded partial) from a still-open one (never-clobber
        # holds). Absent or empty status prints an empty field: unknown is never
        # read as terminal, and an unreadable status fails closed into
        # never-clobber.
        # release_only= (): 1 when every block of the note is a released
        # pass summary. x means the classifier did not load, which is never read as 1.
        try:
            sys.path.insert(0, os.environ["CEW_SCRIPTS"])
            from gates.closure_evidence import release_only_note
            release_only = "1" if release_only_note(note) else "0"
        except Exception:
            release_only = "x"
        sys.stdout.write("recurring=%d release_only=%s status=%s sha=%s achieved=%d\n" % (
            1 if g.get("recurring") else 0,
            release_only,
            (g.get("status") or "").replace("\n", "").replace(" ", ""),
            hashlib.sha256(note.encode("utf-8")).hexdigest(), ach))
        sys.stdout.write(note)
        break
else:
    sys.stdout.write("recurring=0 status= achieved=0\n")
' 2>/dev/null
    return 0
}

# . EMPTY PROBE OUTPUT IS PROOF OF PROBE FAILURE, and it needs no rc
# plumbing: EVERY success path of the embedded Python above writes a
# `recurring=N achieved=N` line FIRST — the parse-error path, the match path, and
# the not-found for/else. So a run that produced no output at all cannot have
# reached any of them. That makes the discriminator box-independent, which the
# original trigger (a PATH with no python3) is not.
#
# WHY THIS IS NOT COVERED BY THE FAIL-OPEN COMMENT ON _probe_record. That comment
# defends the fail-open direction on the SUPERSEDE branch only: a present note
# with unreadable metadata yields recurring=0 and therefore REFUSES. It says
# nothing about the WRITE-IF-EMPTY branch, and that is the branch a failed probe
# lands in — the caller sees an empty note, concludes there is nothing to
# protect, and overwrites whatever is actually on the record. Measured on Linux
# 2026-09-07 by stubbing `python3` to exit 127 with everything else intact: a
# 35-char note on the record was replaced by a 20-char verify summary, at rc=0,
# under the message "outcome_note written".
_probe_failed() {
    [[ -z "${1//[[:space:]]/}" ]]
}

_probe_note() {
    _probe_record | tail -n +2
    return 0
}

if [[ "$PROBE_ONLY" -eq 1 ]]; then
    _probe_note
    exit 0
fi

# --- write -----------------------------------------------------------------
if [[ -n "$SUMMARY_FILE" ]]; then
    if [[ -r "$SUMMARY_FILE" ]]; then
        # === stale-narrative-source gate () ===
        # Same predicate as iteration-close.sh's, at this script's own
        # --summary-file read: worker-loop calls HERE directly, so a gate wired
        # only into iteration-close would be inert on the worker path (the path
        # the incident was measured on). Refusal posture matches THIS script's
        # existing one for a bad --summary-file: say so loudly and write no
        # note, rc=0 — a provenance fault must not break the close itself.
        # Exit 3 is the ONLY refusal; any other non-zero means the gate could
        # not run (this script is STAGED into a tmp core/scripts by its own
        # tests, where the gate file is absent), and a gate that cannot run
        # must not silently stop every close. Fail OPEN, loudly.
        _sss_rc=0
        $PYLAUNCH "$_PY_SCRIPT_DIR/stale-summary-source-gate.py" \
            --path "$SUMMARY_FILE" --goal "${GOAL_ID:-}" --source "${SOURCE:-}" \
            --caller "closure-evidence-write.sh:summary-file-read" \
            ${OVERRIDE_STALE_SOURCE:+--override-stale-source "$OVERRIDE_STALE_SOURCE"} \
            >/dev/null || _sss_rc=$?
        if [[ "$_sss_rc" -eq 3 ]]; then
            echo "$PREFIX ⚠ closure-evidence-write: refusing stale narrative source; no note written." >&2
            echo "$PREFIX   Re-write the narrative for THIS goal, or pass --override-stale-source \"<why>\"." >&2
            exit 0
        fi
        # Read the file whole, minus every CR (, the second home of
        # ). Command substitution strips only TRAILING newlines, so a
        # narrative written in text mode on Windows (CRLF on every line) kept each
        # inner CR, and Linux bash keeps even the last one: the note, written or
        # staged, carried a CR before every line break. tr drops them in one linear
        # pass; ${SUMMARY//$'\r'/} is quadratic in the CR count (guard-7491) and
        # ${SUMMARY%$'\r'} leaves the inner ones. Before the empty check below, so a
        # file of bare line endings still writes no note. Same read as
        # iteration-close.sh's --summary-file (efdea048a8).
        SUMMARY="$(tr -d '\r' < "$SUMMARY_FILE")"
    else
        echo "$PREFIX ⚠ closure-evidence-write: --summary-file '$SUMMARY_FILE' is not readable; no note written" >&2
        exit 0
    fi
fi

# Guarded on non-empty SUMMARY so a caller passing none reaches none of this and
# closes exactly as before (guard-1423).
if [[ -z "$SUMMARY" ]]; then
    exit 0
fi

# A WORKER BODY'S OWN LINE, COPIED INTO ITS TEXT, IS DROPPED HERE ():
# every exact copy of the line the signing block below adds, except one that
# already ends the text. Bodies imitate the stored format, and a copy above the
# end left the note with the line twice (measured 2026-10-05: one text in 44 h,
# sent once to each writer).
# HERE, before the idempotency compare, and not in the signing block: that
# compare looks for this SUMMARY inside the stored note, so the note must be
# written from the same normalized text a retry produces. A text without the
# line is not touched and stays byte-exact. awk rather than a read loop keeps an
# unterminated final line (guard-3915); the line rides ENVIRON because awk -v
# would rewrite backslashes; an empty or failed result is not taken. A helper
# failure is quiet HERE only because the signing block below calls the same
# helper and says that failure aloud.
if [[ "${BODY_ROLE:-}" == "worker" ]] \
   && _ce_own="$($PYLAUNCH "$_PY_SCRIPT_DIR/_body_stamp.py" line 2>/dev/null)" \
   && [[ -n "$_ce_own" && "$SUMMARY" == *"$_ce_own"* ]]; then
    if _ce_norm="$(printf '%s\n' "$SUMMARY" | CE_OWN="$_ce_own" awk '
            { line[NR] = $0; t = $0; sub(/^[ \t\r]+/, "", t); sub(/[ \t\r]+$/, "", t)
              trim[NR] = t; if (t != "") last = NR }
            END { for (i = 1; i <= NR; i++) if (trim[i] != ENVIRON["CE_OWN"] || i == last) print line[i] }')" \
       && [[ -n "$_ce_norm" ]]; then
        SUMMARY="$_ce_norm"
    fi
fi

# PROVENANCE MARKER (). The recurring supersede branch below needs to
# tell a PRIOR-occurrence note (safe to replace) from one an agent hand-wrote for
# THIS occurrence (must never be replaced), and the goal record carries NO signal
# for it — measured 2026-08-25 over all 98 recurring goals / 80 with a note:
# there is no outcome_note_set_at, `outcome_notes` is a plain string not a
# timestamped list, and the only time-ish fields (lastAchievedAt, last_modified,
# last_substantive_at) are all restamped by complete-by BEFORE this script
# runs, so none of them separates the two cases. The signal therefore has to be
# one we WRITE. Every write below appends this token, so its ABSENCE means "not
# written by this script" = hand-written (or pre-dating this change).
#
# TRAILING, NOT LEADING, AND THAT IS MEASURED. `_emit_e9_skip_observation` (in
# aspirations.py, and in the daemon's aspirations_write.py) previews the note as
# `outcome_note[:300]`; a leading marker is charged against that window.
# The supersede header already costs ~200 of those 300 chars, so prepending a
# second banner would leave previews almost entirely boilerplate.
#
# FAILS CONSERVATIVE BY CONSTRUCTION. Every note written before this change is
# unmarked and is therefore protected, so superseding re-arms one occurrence
# later per goal.
#
# ⚠ THAT RE-ARM CLAIM WAS TRUE ONLY ON THE NOTE-ABSENT PATH, AND THIS FILE
# ASSERTED IT UNCONDITIONALLY FOR A DAY (). "The first close after
# this change writes a marked note and the NEXT one may supersede it" holds
# where NO note exists — the write-if-absent path reaches the stamp at the
# bottom of this file and marks it. Where a note is PRESENT, the decline branch
# below used to `exit 0` BEFORE that stamp, so the note could never acquire the
# marker, every later occurrence re-entered the same branch, and the goal was
# WEDGED PERMANENTLY: occurrence N's evidence dropped silently at rc=0 behind a
# message that reads like correct behaviour.
#
# Measured twice, independently, against world/aspirations.jsonl:
#   box A 2026-08-26 — recurring=90, note-absent=17, note-present=73, marked=0,
#                      wedged (unmarked, achievedCount>=2) = 63
#   box B 2026-08-26 — same file at 19,263,903 B / 2,978 goals parsed as a
#                      positive control: 90 / 17 / 73 / 0, wedged = 64
# The counts agree; the extra wedged goal is one that closed in between. Skewed
# to the HIGHEST-frequency goals —  (achievedCount 349), 
# (342),  (277),  (187, the inbound email-directive lane).
#
# THE FIX IS A SECOND, DISTINCT MARKER — NOT A BACKFILL OF THE FIRST. Stamping
# CE_AUTO_MARK on the decline path would be the smaller diff and it is the wrong
# one: that token's own text asserts "written ... by closure-evidence-write.sh",
# so putting it on a note this script did NOT write is a false provenance claim,
# and it would authorize destroying a genuine hand-written artifact one
# occurrence later. Measured on the same corpus: 41 of the 73 note-present goals
# carry this file's older "[closure-evidence]" prefix (so they ARE script
# output), and 32 do not. A single token cannot describe both populations
# honestly.
#
# CE_DEFER_MARK says only what is true — "provenance unknown, supersede DEFERRED
# at occurrence N, preserved" — and it carries the achievedCount it was stamped
# at. That count is what separates a NEXT OCCURRENCE (recorded N < current) from
# a SAME-OCCURRENCE RETRY (recorded N == current), which a bare presence test
# cannot do: recurring-close.sh documents retrying a failed verify by name, and
# a retry that superseded would destroy the artifact inside the very occurrence
# that just preserved it. Cost is exactly one deferred note per goal — the trade
# this file already declares cheaper ("one conservative miss costs a deferred
# note, one over-eager supersede costs a hand-written artifact").
CE_AUTO_MARK="[closure-evidence:auto]"
CE_DEFER_MARK="[closure-evidence:deferred]"

# ANCHORED, LITERAL MARKER MATCH ( outcome 3). The old discriminator
# was `"$_existing" != *"$CE_AUTO_MARK"*` — a bare substring test over the whole
# note, so a note that merely MENTIONS the token anywhere, in any prose, was
# misclassified as script-written and became eligible for destruction. That is
# not hypothetical: the worker that filed this goal quoted the token in its own
# close note to EXPLAIN the decline, which armed the test against both that
# evidence and a preserved 2026-06-30 artifact, and caught it only at read-back.
# Any diagnostic note about this mechanism arms the old test — including a
# regression test that stores a sample note inline.
#
# This matcher requires the token to START a line AND that line to carry the
# full written shape. `index()` is a LITERAL search, deliberately: the tokens
# contain `[` and `]`, and a regex-escaping matcher would have to escape them
# correctly in every caller — one missed escape silently turns the anchor into a
# character class that matches almost anything. Nothing here is escaped because
# nothing here is a pattern. Interval expressions ({4}) are avoided too; not
# every awk in the fleet supports them.
#
# Prints the achievedCount recorded on the marker's own line, or nothing when
# the marker is absent. Empty means absent — callers must not read it as zero.
_ce_marker_ach() {
    printf '%s\n' "$1" | awk -v tok="$2" '
        index($0, tok) == 1 &&
        index($0, " by closure-evidence-write.sh (achievedCount=") > 0 {
            if (match($0, /achievedCount=[0-9]+/)) {
                print substr($0, RSTART + 14, RLENGTH - 14)
                exit
            }
        }'
}

# The close status recorded on the marker's own line (), or nothing
# when the line carries none — a note written before this goal's one-shot arm,
# which is exactly the population that must NOT be superseded. Anchored and
# literal like the matcher above: a marker line that merely MENTIONS the token
# in prose is not a provenance claim ( outcome 3). The LAST mark is read:
# a superseding note keeps the older text, mark included, above its own new mark
# ().
_ce_marker_close() {
    printf '%s\n' "$1" | awk -v tok="$2" '
        index($0, tok) == 1 &&
        index($0, " by closure-evidence-write.sh (achievedCount=") > 0 &&
        index($0, "closeStatus=") > 0 {
            if (match($0, /closeStatus=[a-z-]+/)) {
                last = substr($0, RSTART + 12, RLENGTH - 12)
            }
        }
        END { if (last != "") print last }'
}

_record="$(_probe_record)"

#  FAIL-CLOSED. Placed BEFORE the record is split, because after the
# split a failed probe is indistinguishable from an absent note and the
# write-if-empty branch below fires and CLOBBERS. Fail-closed is correct here and
# the asymmetry is the whole argument: a declined write loses a narrative that is
# still recoverable from the execution diary and the board, while a clobber
# destroys a hand-written one irrecoverably.
# rc stays 0 — this script is NON-FATAL BY CONTRACT (see the header) and callers
# must not branch on it. What changed is only that it no longer fails open into a
# destructive write.
if _probe_failed "$_record"; then
    echo "$PREFIX the record probe for $GOAL_ID produced no output, so an existing note cannot be ruled out — verify summary NOT written (fail-closed, g-115-9315). It is in the execution diary and the board." >&2
    exit 0
fi

_meta="$(printf '%s\n' "$_record" | head -n 1)"
_existing="$(printf '%s\n' "$_record" | tail -n +2)"

# HOISTED out of the `if [[ -n "$_existing" ]]` block below (). The
# provenance stamp at the write site needs `_rec` on the path where NO note
# exists yet — that is the FIRST close of a recurring goal, and it is precisely
# the write whose marker lets the NEXT occurrence recognise a prior-occurrence
# note. Left inside the block, `_rec` was unset on exactly that path, no marker
# was written, and the supersede branch could never re-arm.
_rec=0
[[ "$_meta" == *"recurring=1"* ]] && _rec=1
_ach="${_meta##*achieved=}"
[[ "$_ach" =~ ^[0-9]+$ ]] || _ach=0
# : the EFFECTIVE occurrence number. On the WORKER recurring path the
# evidence write runs BEFORE complete-by bumps achievedCount (iteration-close's
# do_verify fires the write, then runs complete-by), so the stored _ach is the
# PREVIOUS occurrence's count. The occurrence being closed is therefore _ach + 1.
# On the REDUCER path complete-by runs first inside do_verify, so _ach IS the
# effective count and PRE_INCREMENT stays 0. Every comparison and stamp below uses
# _eff_ach, NOT _ach, so a reducer-path deferral stamp (written post-increment at
# N+1) is recognised as PRIOR by the next worker occurrence (pre-increment, also
# reading N+1 -> effective N+2 > N+1) instead of being mistaken for a same-
# occurrence retry. See NOTES-g115-14386.md.
_eff_ach="$_ach"
if [[ "$PRE_INCREMENT" -eq 1 ]]; then _eff_ach=$(( _ach + 1 )); fi
# status= (): the goal's CURRENT status rides the same probe read.
# Empty on a failed probe and on a record without one — both must fail CLOSED
# into never-clobber, so only a known terminal value arms the new one-shot arm.
_status=""
[[ "$_meta" == *" status="* ]] && { _status="${_meta#* status=}"; _status="${_status%% *}"; }
# : a caller that names a TERMINAL --closing-status has not written it yet.
# A STAGED note lands together with that status write, so judge and stamp a ONE-SHOT
# one by the status it closes WITH. Stamped in-progress, the close's own one-line
# write read the narrative as an interim note and put a SUPERSEDES header and its one
# line above it. A direct write keeps the probed status: its status write can still be
# refused, and the retry must be able to supersede it.
if [[ "$_rec" -eq 0 && -n "$STAGE_FILE" ]]; then
    case "$CLOSING_STATUS" in
        completed|blocked|skipped|expired|decomposed|superseded) _status="$CLOSING_STATUS" ;;
    esac
fi
# The stored note's hash, for the shrink-floor override's compare-and-swap. Empty
# when the probe did not report one (the fail-open meta line has none).
_sha=""
[[ "$_meta" == *" sha="* ]] && { _sha="${_meta#* sha=}"; _sha="${_sha%% *}"; }
[[ "$_sha" =~ ^[0-9a-f]{64}$ ]] || _sha=""

# RELEASE-ONLY note (). When every block on a one-shot goal's note is a
# released pass's summary, nobody has written a closing summary yet, so a terminal
# close writes its own and keeps that text below it (the gate reads the kept rows as
# history for the outcomes the new summary states). A note with anything else on it
# takes the arms below unchanged.
_CE_KEEP_BELOW=""
if [[ "$_rec" -eq 0 && "$_meta" == *" release_only=1 "* ]]; then
    case "${CLOSING_STATUS:-$_status}" in
        completed|blocked|skipped|expired|decomposed|superseded)
            _status="${CLOSING_STATUS:-$_status}"
            _CE_KEEP_BELOW="$_existing"
            echo "$PREFIX outcome_note on $GOAL_ID holds only release notes (${#_existing} chars) — writing this summary above them (closeStatus=${_status})."
            ;;
    esac
elif [[ "$_meta" == *" release_only=x "* && "$_existing" == *"[appended:released-"* ]]; then
    echo "$PREFIX could not classify the outcome_note on $GOAL_ID (gates/closure_evidence.py did not load), so it is treated as hand-written." >&2
fi

if [[ -n "$_existing" && -z "$_CE_KEEP_BELOW" ]]; then

    # RECURRING SUPERSEDE (). Never-clobber is CORRECT for a one-shot
    # goal, where a pre-existing note can only mean the agent wrote the richer
    # artifact by hand before closing. It is WRONG for a recurring goal, because
    # the goal RECORD persists across occurrences: status flips back to pending
    # and lastAchievedAt is restamped, but outcome_note is never cleared. So
    # occurrence N's note is still on the record when N+1 closes, this guard
    # cannot tell that from the hand-written case, and every occurrence after
    # the first loses its evidence silently at rc=0 behind a message that reads
    # as correct behaviour.
    #
    # REPLACE, NOT APPEND, AND THAT CHOICE IS NOT FREE-HAND. guard-3626 says
    # never bare-set this field because on a recurring goal it is "accumulated
    # evidence of every prior cycle"; guard-3983 — measured 2026-08-16 over 85
    # recurring goals, and naming this file — says "Replace rather than append:
    # a goal at achievedCount 308 cannot carry 308 appended notes", with a
    # one-line header naming the run and the superseded length, the prior text
    # staying recoverable from git history of the queue file. The header is what
    # reconciles them: guard-3626's real concern is silent destruction, not
    # replacement. The header deliberately opens with '[' — guard-3626's second
    # clause records that aspirations-update-goal.sh parses a leading '-' as a
    # flag, so a '---' banner would die with 'unknown option'.
    #
    # THRESHOLD IS achievedCount >= 2, AND IT FAILS CLOSED. complete-by bumps
    # achievedCount BEFORE this runs on the reducer path (both in do_verify of
    # iteration-close.sh), so >= 2 means "at least one PRIOR
    # occurrence exists". At the FIRST close (1) an existing note can only be
    # hand-written, so it is still refused — that is verification outcome 2.
    # On the WORKER path the order is inverted (worker-loop Phase 4a calls this
    # producer BEFORE `iteration-close --phase verify`, ), so the count
    # lags by one and superseding starts at the third occurrence instead of the
    # second. Deliberate: one conservative miss costs a deferred note, one
    # over-eager supersede costs a hand-written artifact.
    # : THE SUPERSEDE PREMISE IS FALSE ON THE WORKER PATH. The branch
    # below reasons that on a recurring goal an existing note can only be a
    # PRIOR-occurrence leftover, because status flips back to pending and
    # outcome_note is never cleared. True on the REDUCER path, where do_verify's
    # write is the first write of the occurrence. FALSE on the WORKER path:
    # worker-loop Phase 3.9 deliberately writes the rich narrative in THIS
    # occurrence, and Phase 4a then calls do_verify with a one-line --summary
    # seconds later. The branch cannot tell stale-prior from fresh-this-occurrence
    # and guesses stale, so it destroyed the richest artifact a worker produces.
    # Measured 3x in one session on a fleet box (4916 chars -> 563 on ;
    # 5454 -> 380 on ), each at rc=0 behind a message reading as
    # correct behaviour. Compounded by : the header's "recoverable from
    # git history" recovery route does not exist on own-cloud, so the loss is
    # silent AND irrecoverable.
    # The caller knows which path it is on; it says so with --no-supersede. This
    # errs toward the direction this file already declares safe ("one
    # conservative miss costs a deferred note, one over-eager supersede costs a
    # hand-written artifact") — a worker whose 3.9 did NOT run keeps a stale note
    # rather than risking destruction of a fresh one.
    if [[ "${NO_SUPERSEDE:-0}" -eq 1 && "$_rec" -eq 1 && "$_ach" -ge 2 ]]; then
        # DISTINCT marker, deliberately not reusing the never-clobber text
        # below: guard-2536 requires a negative assertion ("the note was NOT
        # superseded") to be paired with positive proof the path was REACHED,
        # and a test cannot distinguish "declined here" from "never ran" unless
        # this branch says so in its own words. STDOUT for the guard-772 reason
        # the supersede branch documents — a stderr-only notice is invisible to
        # a backgrounded or piped caller.
        echo "$PREFIX outcome_note on $GOAL_ID (${#_existing} chars) is THIS occurrence's note (--no-supersede) — recurring supersede DECLINED, note preserved."
        exit 0
    fi

    # WHICH OCCURRENCE STAMPED THE DEFERRAL (). Empty when absent —
    # never read empty as zero, which is why this is compared explicitly below
    # rather than defaulted.
    _defer_ach="$(_ce_marker_ach "$_existing" "$CE_DEFER_MARK")"
    [[ "$_defer_ach" =~ ^[0-9]+$ ]] || _defer_ach=""

    # May this note be superseded? TWO independent grants, and the second is the
    # one this goal added:
    #   1. it carries CE_AUTO_MARK on its own line  -> this script wrote it
    #   2. it carries CE_DEFER_MARK stamped at a STRICTLY EARLIER achievedCount
    #      -> a previous occurrence preserved it and warned that the next one
    #         may replace it, and that next occurrence is now here
    # A deferral stamped at the CURRENT count grants nothing: that is a retry of
    # the same occurrence, and recurring-close.sh documents retrying a failed
    # verify by name. Presence alone would let a retry destroy the artifact
    # inside the very occurrence that just preserved it.
    _may_supersede=0
    _ce_grant=""
    if [[ -n "$(_ce_marker_ach "$_existing" "$CE_AUTO_MARK")" ]]; then
        _may_supersede=1
        _ce_grant="$CE_AUTO_MARK on the prior note"
    elif [[ -n "$_defer_ach" && "$_defer_ach" -lt "$_eff_ach" ]]; then
        # : compare against _eff_ach, not _ach. On the worker recurring
        # path (PRE_INCREMENT=1) the stored _ach is the PREVIOUS occurrence's count
        # and the occurrence being closed is _eff_ach = _ach + 1. Scenario: a
        # reducer occurrence stamps a deferral post-increment at N+1, then the next
        # worker occurrence probes _ach = N+1 and its effective occurrence is N+2.
        # N+1 < N+2 -> GRANT (correct). Before this fix the comparison was
        # N+1 < N+1 (false), so the deferral read as a same-occurrence retry and the
        # note was wrongly preserved instead of superseded.
        _may_supersede=1
        _ce_grant="$CE_DEFER_MARK stamped at achievedCount=${_defer_ach}"
    fi

    if [[ "$_rec" -eq 1 && "$_ach" -ge 2 && "$_may_supersede" -eq 0 ]]; then
        # RECURRING BUT HAND-WRITTEN (). Recurring and past the first
        # occurrence, so the branch below would have superseded — but the note
        # carries no CE_AUTO_MARK, so this script did not write it. It is either
        # an agent's hand-written note for THIS occurrence or a note pre-dating
        # the marker; both are richer artifacts than a one-line summary and both
        # must survive. This is the SILENT half of the defect: field-shrink-guard
        # only refuses below 25%, so a hand-written note merely longer than the
        # summary but under 4x used to be replaced with no warning anywhere.
        #
        # DISTINCT message text, deliberately not shared with the one-shot
        # never-clobber below: guard-2536 requires a negative assertion ("the
        # note was NOT superseded") to be paired with positive proof the path was
        # REACHED, and a test cannot tell "declined here" from "never ran" unless
        # this branch says so in its own words. STDOUT per guard-772.
        #
        # THE DECLINE NOW STAMPS, AND THAT IS THE WHOLE FIX (). This
        # branch used to `exit 0` here, which preserved the note correctly and
        # dropped THIS occurrence's evidence on the floor — permanently, because
        # nothing downstream could ever mark the note and every later occurrence
        # re-entered this same branch. Preserving the old artifact and recording
        # that a decision was made are not in tension: the note is rewritten as
        # ITSELF plus one stamped line.
        if [[ -n "$_defer_ach" && "$_defer_ach" -eq "$_eff_ach" ]]; then
            # Already stamped at THIS occurrence: a retry. Write nothing at all
            # — re-stamping would append a second identical line every retry and
            # grow the note without bound.
            echo "$PREFIX outcome_note on $GOAL_ID (${#_existing} chars) already carries $CE_DEFER_MARK for occurrence ${_eff_ach} — recurring supersede DECLINED (idempotent re-run), note preserved."
            exit 0
        fi
        echo "$PREFIX outcome_note on $GOAL_ID (${#_existing} chars) carries no $CE_AUTO_MARK — provenance unknown, recurring supersede DECLINED (achievedCount=${_eff_ach}), note preserved and stamped $CE_DEFER_MARK so the NEXT occurrence may supersede."
        # ASCII-ONLY IN THE STAMPED LINE, for the reason the provenance stamp
        # below states in full: ${#_existing} counts BYTES under a non-UTF-8
        # locale, so a non-ASCII character here inflates the length the next
        # occurrence reports. This line is STORED; the prose above is printed.
        # : remember what the CALLER passed before we overwrite it.
        # The line below reassigns SUMMARY to the preserved note + stamp, so
        # from here on ${#SUMMARY} measures text the caller never supplied.
        # Without this the terminal success line reports a length that is true
        # of the wrong text (see the report branch at the bottom of this file).
        _CE_DROPPED_SUMMARY_LEN=${#SUMMARY}
        SUMMARY="$_existing

$CE_DEFER_MARK written $(date +%Y-%m-%dT%H:%M:%S) by closure-evidence-write.sh (achievedCount=${_eff_ach}) - the note above predates the provenance marker or was hand-written, so THIS occurrence preserved it rather than superseding it. The NEXT occurrence (achievedCount > ${_eff_ach}) MAY supersede it. Prior text is recoverable from world/.history/snapshots/aspirations.jsonl/; see g-115-7853."
        # Suppress the auto-mark at the bottom of this file. That token asserts
        # this script AUTHORED the note, and the note being written here is the
        # caller's preserved artifact with one line appended — stamping it would
        # re-tell the exact lie this branch exists to avoid.
        _CE_DEFER_STAMPED=1
    elif [[ "$_rec" -eq 1 && "$_ach" -ge 2 ]]; then
        # IDEMPOTENCY IS PRESERVED, AND IT HAD TO BE RESTORED EXPLICITLY. The
        # refusal branch below gets it free ("a re-run finds the note it wrote
        # and declines") and this branch does not. recurring-close.sh documents
        # retrying a failed verify by name (its REPAIR FIRST banner), so a retry
        # would re-supersede the note this script just wrote and the header's
        # "superseded N chars" would be counting its own previous header.
        if [[ "$_existing" == *"$SUMMARY"* ]]; then
            echo "$PREFIX outcome_note on $GOAL_ID already carries THIS summary (${#_existing} chars) — not re-written (idempotent re-run)."
            exit 0
        fi
        # THE RECOVERY ROUTE IS NAMED BECAUSE IT IS THE MITIGATION, and until
        #  it named a route that does not exist here. The comment on
        # --no-supersede above already records that "the 'recoverable from git
        # history' route does not exist on own-cloud" — world/ is external and
        # gitignored, so on a STORAGE_BACKEND=own-cloud box git carries no
        # version of this file at all. It was still what this line, the one text
        # actually STORED in the superseded note, told every future reader.
        # The route that does exist was measured on a fleet box 2026-08-26:
        # world/.history/snapshots/aspirations.jsonl/ held 5,309 versioned
        # snapshots, newest 2026-08-26T02-14-29, i.e. current to the minute on an
        # own-cloud box. Both are named rather than one swapped for the other —
        # git IS the route on a local-backend deployment, and this file ships to
        # all of them.
        # The header is kept in its own variable and _CE_SUPERSEDING is set so the
        # write-refusal handler at the bottom knows THIS write is the supersede
        # (): the refusal means something different here than on the
        # note-absent write, and it needs the header to add the archive pointer.
        _CE_SUP_HDR="[closure-evidence] SUPERSEDES a prior-occurrence note of ${#_existing} chars — recurring occurrence achievedCount=${_eff_ach}, superseded $(date +%Y-%m-%dT%H:%M:%S). Prior text recoverable from world/.history/snapshots/aspirations.jsonl/ (all deployments), or from git history of the queue file where world/ is git-tracked (guard-3983)."
        _CE_SUPERSEDING=1
        SUMMARY="$_CE_SUP_HDR

$SUMMARY"
        # STDOUT, not stderr: this is a successful write, and guard-772 records
        # that a stderr-only notice is invisible to a backgrounded or piped
        # caller — which is exactly how the refusal below stayed unnoticed.
        echo "$PREFIX superseding prior-occurrence outcome_note on $GOAL_ID (recurring, achievedCount=${_eff_ach}; ${#_existing} chars superseded)"
    else
        # ONE-SHOT INTERIM-SUPERSEDE ( ask 1). A one-shot goal that was
        # RELEASED as a partial () keeps its interim note as the record the
        # next executor inherits; when the SAME goal later completes, that interim
        # note would otherwise block the completion summary forever (write-if-absent,
        # never clobber, on the premise that an existing note can only be a richer
        # hand-written artifact — false here, because this script wrote the interim
        # note itself at the non-terminal close).
        #
        # The discriminator is the marker's recorded CLOSE STATUS, not presence.
        # The interim note carries CE_AUTO_MARK stamped at closeStatus=pending (the
        # status the goal held when this script wrote it); the record now reads a
        # TERMINAL status. Terminal-now vs pending-then marks the pair. A note this
        # script wrote AT the terminal close carries closeStatus=completed and is
        # NOT superseded (its own text is the completion summary), so a re-run of
        # the same terminal close declines — today's idempotency preserved by the
        # status the marker records, exactly as the goal's ask requires.
        #
        # A HAND-WRITTEN note carries no marker at all and stays protected: the
        # grant below requires CE_AUTO_MARK, so an unmarked note falls through to
        # the never-clobber arm unchanged.
        _os_close="$(_ce_marker_close "$_existing" "$CE_AUTO_MARK")"
        case "$_status" in
            completed|blocked|skipped|expired|decomposed|superseded)
                if [[ -n "$_os_close" && "$_os_close" != "$_status" ]]; then
                    # Same shape as the recurring supersede: header names the
                    # superseded length and the run stamp, then the interim text
                    # is KEPT below the header (it is the measurement the interim
                    # carried; the snapshots and git history are the deeper
                    # recovery route, not the only one), then the new summary.
                    _CE_SUP_HDR="[closure-evidence] SUPERSEDES the interim note of ${#_existing} chars written at closeStatus=${_os_close} — one-shot goal now closing ${_status}, superseded $(date +%Y-%m-%dT%H:%M:%S). Prior text recoverable from world/.history/snapshots/aspirations.jsonl/ (all deployments), or from git history of the queue file where world/ is git-tracked (guard-3983)."
                    _CE_SUPERSEDING=1
                    SUMMARY="$_CE_SUP_HDR

$SUMMARY

$_existing"
                    echo "$PREFIX superseding the interim outcome_note on $GOAL_ID (one-shot, closeStatus=${_os_close} -> ${_status}; ${#_existing} chars superseded)"
                else
                    # Terminal close, but the note was written AT this terminal status
                    # (a re-run) or carries no interim marker (hand-written or
                    # pre-dating this arm): never clobber, announce the skip.
                    echo "$PREFIX outcome_note already present on $GOAL_ID (${#_existing} chars) — verify summary NOT written (never clobber). It is in the execution diary and the board." >&2
                    exit 0
                fi
                ;;
            *)
                # OPEN goal (pending / in-progress) or unknown status: a pre-existing
                # note can only be the richer hand-written artifact, so the
                # pre- rule holds unchanged. Unknown status fails CLOSED
                # into this arm — a broken probe must never arm a supersede.
                echo "$PREFIX outcome_note already present on $GOAL_ID (${#_existing} chars) — verify summary NOT written (never clobber). It is in the execution diary and the board." >&2
                exit 0
                ;;
        esac
    fi
fi

# Stamp provenance LAST, so the marker rides every note this script writes and
# the branch above can recognise its own work next occurrence. Appended after the
# idempotency compare deliberately: that test looks for the bare summary inside
# the existing note, which still matches once the marker is on the end.
# ASCII-ONLY IN THE MARKER TEXT, and that is not cosmetic. The supersede header
# reports the superseded length as ${#_existing}, which counts BYTES whenever the
# locale is not UTF-8 (it is unset in the loop's own environment). Every non-ASCII
# character this script writes INTO a note therefore inflates the "N chars" the
# next occurrence reports by its extra byte count -- measured here: one em-dash
# made a 255-character note report as 257. The rest of this file's prose may use
# em-dashes freely because it is printed, never stored; this one line is stored.
#
# RECURRING ONLY, and the narrowing is deliberate. The discriminator exists to
# serve the supersede branch, which only runs on recurring goals; a one-shot goal
# takes never-clobber and needs no marker, so its notes stay BYTE-EXACT (a worker
# Body's gains only its signature, below) — a contract this suite pins on the
# summary-file and metacharacter paths.  later added a one-shot
# INTERIM stamp (below the recurring arm), but it too is NARROWED: it rides only
# NON-TERMINAL one-shot writes, where a later terminal close needs to recognise
# an interim note. Marking every write would have bought nothing and broken
# those byte-exact contracts.
# NOT on the deferral path (). `_CE_DEFER_STAMPED` means SUMMARY is
# the CALLER'S preserved artifact with a deferral line appended, not this
# script's own narrative. CE_AUTO_MARK asserts authorship; adding it there would
# claim this script wrote a note it deliberately declined to touch, and would
# grant the next occurrence a supersede on the wrong evidence.
#
# A WORKER BODY'S NARRATIVE IS SIGNED HERE, never by the Body (): one
# line naming its sid and this box, read from its own environment (why the writer
# signs: _body_stamp.py). It goes before the auto-mark, beside the narrative it
# signs, and the idempotency compare above still finds the bare summary. Not on
# the deferral path, for the reason just given: SUMMARY is then the caller's
# preserved note, which this Body did not write. The line is ASCII, as above. A
# failure to sign is said aloud and the note is written unsigned. A narrative
# whose last line already is this Body's line is left as it is, the way
# aspirations-update-goal.sh leaves one (). Measured 2026-10-04: 2 of 26
# notes worker Bodies wrote through this script and goal-field-append.py carried
# the line twice, each because the text the Body sent already ended with it.
if [[ "${BODY_ROLE:-}" == "worker" && "${_CE_DEFER_STAMPED:-0}" -eq 0 ]]; then
    if _ce_signed="$($PYLAUNCH "$_PY_SCRIPT_DIR/_body_stamp.py" line)"; then
        # The last non-blank line, trimmed, by expansion. A read loop would drop
        # an unterminated final line (guard-3915).
        _ce_last="${SUMMARY%"${SUMMARY##*[![:space:]]}"}"
        _ce_last="${_ce_last##*$'\n'}"
        _ce_last="${_ce_last#"${_ce_last%%[![:space:]]*}"}"
        [[ -n "$_ce_signed" && "$_ce_last" != "$_ce_signed" ]] && SUMMARY="$SUMMARY

$_ce_signed"
    else
        echo "$PREFIX could not sign this worker narrative (_body_stamp.py failed); writing it unsigned." >&2
    fi
fi
if [[ "$_rec" -eq 1 && "${_CE_DEFER_STAMPED:-0}" -eq 0 ]]; then
    SUMMARY="$SUMMARY

$CE_AUTO_MARK written $(date +%Y-%m-%dT%H:%M:%S) by closure-evidence-write.sh (achievedCount=${_eff_ach:-0}) - absence of this line on a recurring goal means a human wrote the note, so it is never superseded; see g-115-7733."
elif [[ "${_CE_DEFER_STAMPED:-0}" -eq 0 ]]; then
    # ONE-SHOT INTERIM stamp (). The marker rides EVERY one-shot write
    # this script makes — status known (pending/in-progress) or unknown — so the
    # provenance is on the record when a LATER terminal close looks for it. The
    # status recorded is the goal's status at PROBE time; an unknown status
    # stamps closeStatus=unknown, which never arms a supersede (the one-shot
    # arm's fail-closed default), so this is safe where it is written.
    _os_stamp_status="${_status:-unknown}"
    [[ "$_os_stamp_status" =~ ^[a-z-]+$ ]] || _os_stamp_status="unknown"
    SUMMARY="$SUMMARY

$CE_AUTO_MARK written $(date +%Y-%m-%dT%H:%M:%S) by closure-evidence-write.sh (achievedCount=${_ach:-0}, closeStatus=${_os_stamp_status}) - written by closure-evidence-write.sh at closeStatus=${_os_stamp_status}; a later terminal close supersedes this interim note, and this status is what a re-run of the SAME close declines on; see g-115-11614."
fi

# : the closing summary goes first and the release notes stay below it. The
# line between them names the release blocks this summary was written over, so a release
# appended later is not read as history.
if [[ -n "$_CE_KEEP_BELOW" ]]; then
    _over="$(printf '%s\n' "$_CE_KEEP_BELOW" | sed -n 's/^\[appended:\(released-[^]]*\)\].*$/\1/p' | tr '\n' ' ')"
    SUMMARY="$SUMMARY
[appended:closure-evidence-close-$(date +%Y%m%dT%H%M%S) ${_over% }]

$_CE_KEEP_BELOW"
fi

# : STAGE instead of write when the caller lands the note on its own status
# write (iteration-close.sh --narrative-file). SUMMARY is final here (signed, marked),
# the text the write below would send, so the file holds exactly the stored value. Every
# decision above already ran: a decline exits before this point and leaves no file.
# A RECURRING goal is written directly, because its status goes through complete-by,
# which carries no companion note. A staging failure falls through to the direct write,
# so the narrative still lands (one extra rewrite, the old cost).
if [[ -n "$STAGE_FILE" && "$_rec" -eq 0 ]]; then
    if printf '%s' "$SUMMARY" > "$STAGE_FILE.$$" && mv -f -- "$STAGE_FILE.$$" "$STAGE_FILE"; then
        echo "$PREFIX outcome_note STAGED for $GOAL_ID (${#SUMMARY} chars); the status write lands it."
        exit 0
    fi
    rm -f -- "$STAGE_FILE.$$" "$STAGE_FILE"
    echo "$PREFIX ⚠ could not stage the note for $GOAL_ID at '$STAGE_FILE'; writing it directly." >&2
fi

# What a landed note write printed, without the goal record it echoes ().
# The capture below merges the writer's stderr, so it holds its warnings and its
# precondition line as well as the record, the whole goal as indent=2 JSON. Until
# 2026-11-28 the record was re-emitted verbatim "for callers reading its record echo";
# none did, and inside a close it was one of up to seven copies that pushed the
# close's verdict past the tool-output cap. record_echo_digest.py keeps every line
# that is not a goal record; the caller's next line says what landed. A failure of
# the digest prints the capture whole, as before.
_ce_show_write_output() {
    [[ -n "$1" ]] || return 0
    printf '%s\n' "$1" | $PYLAUNCH "$_PY_SCRIPT_DIR/record_echo_digest.py" --label "$PREFIX" \
        || printf '%s\n' "$1"
}

# . THE RECURRING SUPERSEDE WAS REFUSED BY THE SHRINK FLOOR. The
# supersede above composed a note under 25% of the prior one and field-shrink-guard
# refused it. The old handler then told the closer THE NARRATIVE IS ON THE RECORD;
# NO ACTION IS NEEDED, which is false on this branch: a grant was needed to get
# here, so the longer note is the PRIOR occurrence's and this occurrence's summary
# was on no record at all. It also ratcheted: a refused supersede leaves the large
# note, the closer's workaround appends to it, and the next ratio is worse.
# Measured on 9 goals at 20+ recurrences; census and datapoints are in .
#
# In the only order that loses nothing:
#   1. ARCHIVE the prior note first (closure-note-archive.py: the sink the note
#      rotation uses, fsync, read back), because a lesson that lives only in a
#      hand-written note is not recoverable from a snapshot pointer (guard-3230).
#      Any archive failure stops here and nothing is overridden.
#   2. RETRY the same write with --override-shrink naming the provenance grant and
#      the archive, plus --expect-sha256 of the note read at probe time: a peer
#      append that landed in between refuses the write instead of being replaced.
# The override is reachable ONLY from the supersede branch, i.e. only after the
# grant held; a one-shot goal never gets here (its longer note IS the narrative,
# guard-5049's original case, kept below). Text written by hand AFTER the last
# provenance mark is outside what the grant covers: it goes to the archive whole
# and the message says how much of it there was. The shrink floor, the CE_DEFER_MARK
# promise and the header's .history pointer are unchanged.
# EVERY OUTCOME IS STATED. Landed: stdout names the archive. Not landed: stderr says
# THIS occurrence's summary is NOT on the record and prescribes the re-runs that need
# no override. rc stays 0 (NON-FATAL BY CONTRACT).
_ce_over_floor() {
    local _prior="${_old_len:-${#_existing}}" _floor _why="" _arch="" _k _v _line
    local _sink="" _asha="" _achars="" _pm=0 _just _upd2 _rc2
    _floor=$(( (_prior + 3) / 4 ))
    if ! _arch="$(printf '%s' "$_existing" | $PYLAUNCH "$_PY_SCRIPT_DIR/closure-note-archive.py" \
            --goal "$GOAL_ID" --field outcome_note --achieved "$_ach" 2>/dev/null)"; then
        _why="the prior note was not archived: ${_arch#error=}"
        [[ -z "$_arch" ]] && _why="the prior note was not archived: closure-note-archive.py gave no output (missing or crashed)"
    else
        while IFS='=' read -r _k _v; do
            case "$_k" in
                sink) _sink="$_v";; sha256) _asha="$_v";;
                chars) _achars="$_v";; post_mark_chars) _pm="$_v";;
            esac
        done <<< "$_arch"
        [[ -n "$_sink" && -n "$_asha" ]] || _why="the archive helper reported success without a sink and a hash"
    fi
    if [[ -z "$_why" ]]; then
        # The new note opens with the same header as before; the archive pointer
        # rides on the line below it, inside the first paragraph. patsub_replacement
        # off: '&' in a path must not expand to the matched header.
        shopt -u patsub_replacement 2>/dev/null
        _line="Archived copy of the prior note (${_achars} chars, read back, sha256 ${_asha}): ${_sink}"
        [[ "$_pm" =~ ^[0-9]+$ && "$_pm" -gt 0 ]] && _line+=". ${_pm} chars of it follow its last provenance mark: written after the supersede grant, so kept in the archive."
        SUMMARY="${SUMMARY/"$_CE_SUP_HDR"/"$_CE_SUP_HDR"$'\n'"$_line"}"
        _just="recurring supersede, g-115-9996: provenance grant (${_ce_grant}); prior note ${_achars} chars archived to ${_sink##*/} and read back before this write"
        _upd2="$(MIND_NOTE_SIGNED=1 bash "$SCRIPT_DIR/aspirations-update-goal.sh" ${SOURCE:+--source "$SOURCE"} \
                --override-shrink "$_just" ${_sha:+--expect-sha256 "$_sha"} "$GOAL_ID" outcome_note "$SUMMARY" 2>&1)"
        _rc2=$?
        if [[ "$_rc2" -eq 0 ]]; then
            _ce_show_write_output "$_upd2"
            echo "$PREFIX supersede of $GOAL_ID outcome_note was refused by field-shrink-guard (prior note ${_prior} chars, floor 25%) and LANDED under the provenance grant (${_ce_grant}) after the prior note was archived to ${_sink} and read back (sha256 ${_asha}). outcome_note written to $GOAL_ID (${#SUMMARY} chars)"
            [[ -n "$_sha" && "$_upd2" != *precondition_checked* ]] \
                && echo "$PREFIX note: the daemon did not confirm the concurrent-append check on this write (a build predating g-115-10535 ignores it)."
            return 0
        fi
        printf '%s\n' "$_upd2" >&2
        _why="the override write was refused (rc=${_rc2}, reason above)"
    fi
    echo "$PREFIX ⚠ outcome_note on $GOAL_ID was NOT updated: field-shrink-guard refused the recurring supersede (prior note ${_prior} chars, this occurrence's note ${#SUMMARY} chars, floor 25%) and the archive-first override did not complete: ${_why}. THIS occurrence's summary is NOT on the goal record; the note there is the PRIOR occurrence's. Nothing was overwritten. To land it without --override-shrink: re-run this script with a --summary-file of at least ${_floor} chars (25% of ${_prior}), or append it with bash core/scripts/goal-field-append.sh --source ${SOURCE:-world} $GOAL_ID outcome_note <marker> --value-stdin and the summary on stdin. Read the note back afterwards: bash core/scripts/completed-not-closed-slate.sh --show $GOAL_ID --note-chars 400" >&2
    return 0
}

# CAPTURE the writer's output instead of letting it stream past. The refusal is
# an error-JSON the caller must READ to answer "did this actually fail?"
# (guard-1007), and the old code discarded it and then asserted an outcome it had
# no evidence for. Merged 2>&1 because the CLI path prints its refusal on stderr
# and the daemon path on stdout; dropping either would re-bury the one line that
# explains the exit code (guard-3662).
# MIND_NOTE_SIGNED=1: SUMMARY is already signed above, or deliberately not (the
# deferral path's preserved note), so the wrapper must not add the line it adds
# to a note a worker Body sends it directly ().
_upd_out="$(MIND_NOTE_SIGNED=1 bash "$SCRIPT_DIR/aspirations-update-goal.sh" ${SOURCE:+--source "$SOURCE"} \
        "$GOAL_ID" outcome_note "$SUMMARY" 2>&1)"
_upd_rc=$?

if [[ "$_upd_rc" -eq 0 ]]; then
    # The writer's warnings are re-emitted; its goal-record echo is not (see
    # _ce_show_write_output). The line below says what landed.
    _ce_show_write_output "$_upd_out"
    # : the DEFERRED path must not report as a plain write. There,
    # SUMMARY is the PRESERVED note plus the stamp -- so "outcome_note written
    # to X (N chars)" is true of text the caller never passed, and the caller's
    # own narrative was dropped. Measured 2026-08-27T16:50:06 (one box,
    # ): a 6,744-byte --summary-file was dropped and the run printed
    # "written to  (8265 chars)" -- 8265 being preserved+stamp.
    # iteration-close then compounded it with its own literally-true line, so
    # two success-shaped messages covered a dropped artifact. The decline itself
    # is CORRECT and stays (preserving a hand-written note is the whole point of
    # the branch, ); what changes is that the drop is now stated
    # rather than implied, and the dropped length is named so a caller can tell
    # its summary went nowhere. Emitter-located defect, fixed at the emitter
    # (guard-3299).
    if [[ "${_CE_DEFER_STAMPED:-0}" -eq 1 ]]; then
        echo "$PREFIX outcome_note on $GOAL_ID PRESERVED + stamped (${#SUMMARY} chars = prior note + $CE_DEFER_MARK). YOUR SUMMARY (${_CE_DROPPED_SUMMARY_LEN:-0} chars) WAS NOT WRITTEN -- this occurrence declined to supersede a note of unknown provenance. Re-run at the NEXT occurrence (achievedCount > ${_eff_ach}), which may supersede; or write it yourself with aspirations-update-goal.sh if it must land now."
    else
        echo "$PREFIX outcome_note written to $GOAL_ID (${#SUMMARY} chars)"
    fi
else
    printf '%s\n' "$_upd_out" >&2
    _old_len="$(printf '%s' "$_upd_out" | sed -n 's/.*"old_len"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' | head -n 1)"
    [[ -z "$_old_len" ]] && _old_len="$(printf '%s' "$_upd_out" | sed -n 's/.*would shrink it from \([0-9][0-9]*\) chars.*/\1/p' | head -n 1)"

    _ce_shrink_refused=0
    [[ "$_upd_out" == *field_shrink_blocked* || "$_upd_out" == *field-shrink-guard* ]] && _ce_shrink_refused=1

    if [[ "$_ce_shrink_refused" -eq 1 && "${_CE_SUPERSEDING:-0}" -eq 1 ]]; then
        _ce_over_floor
    elif [[ "$_ce_shrink_refused" -eq 1 && "$_rec" -eq 1 && "$_ach" -ge 2 ]]; then
        # A RECURRING goal past its first occurrence whose write was refused WITHOUT
        # the supersede having been composed (the probe saw no note and one was
        # there at the write). The one-shot assertion below does not hold: there the
        # longer note is the goal's narrative, here it can be a PRIOR occurrence's,
        # and only its own stamp says which (guard-5049, amended 2026-10-21).
        echo "$PREFIX ⚠ outcome_note on $GOAL_ID was NOT updated: field-shrink-guard declined this ${#SUMMARY}-char summary because a LONGER note (${_old_len:-unknown} chars) is on the record, and on a recurring goal that note is not necessarily this occurrence's. Compare its last $CE_AUTO_MARK achievedCount with the goal's current count (${_ach}): a lower number means THIS occurrence's summary is NOT on the record. Nothing was overwritten. Do NOT re-run with --override-shrink. To land it: bash core/scripts/goal-field-append.sh --source ${SOURCE:-world} $GOAL_ID outcome_note <marker> --value-stdin with the summary on stdin. To see the note: bash core/scripts/completed-not-closed-slate.sh --show $GOAL_ID --note-chars 400" >&2
    elif [[ "$_ce_shrink_refused" -eq 1 ]]; then
        # NOT A FAILURE TO REPORT AS ONE ( defect 2, guard-5049). The
        # gate refused precisely BECAUSE a longer note is already on the record,
        # so "the narrative is NOT on the record" was false BY CONSTRUCTION here
        # — and the re-run the old message printed either failed identically or,
        # with --override-shrink, destroyed the very note the gate had just
        # saved. Both offered outcomes were wrong for the observed state. Say
        # what happened and prescribe nothing.
        echo "$PREFIX outcome_note NOT overwritten on $GOAL_ID — field-shrink-guard declined this ${#SUMMARY}-char summary because a LONGER note (${_old_len:-unknown} chars) is already on the record. THE NARRATIVE IS ON THE RECORD; NO ACTION IS NEEDED. Do NOT re-run with --override-shrink: that would replace the longer note with this summary (guard-5049). To see it: bash core/scripts/completed-not-closed-slate.sh --show $GOAL_ID --note-chars 400" >&2
    else
        # A genuine, unclassified failure. Still no bare re-run — verify FIRST,
        # because the same instruction that is right for an absent note is
        # destructive for a present one.
        echo "$PREFIX ⚠ outcome_note write FAILED for $GOAL_ID (rc=$_upd_rc) — reason above. VERIFY BEFORE WRITING: bash core/scripts/completed-not-closed-slate.sh --show $GOAL_ID --note-chars 400. Only if the read-back shows the narrative absent or truncated, write the FULL narrative (not a summary) with aspirations-update-goal.sh." >&2
    fi
fi
exit 0
