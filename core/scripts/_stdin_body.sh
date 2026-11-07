#!/usr/bin/env bash
# _stdin_body.sh — shared bounded stdin reader for the store-writer wrappers whose
# record arrives as a REQUIRED JSON body on stdin.
#
# WHY THIS EXISTS (, guard-2229, guard-3393 door (b))
# Eleven wrappers slurped their record with a bare BODY="$(cat)". `cat` waits for
# EOF and a non-tty stdin does not promise one: a backgrounded task inherits an
# open descriptor nobody ever writes to or closes. The call then blocks for the
# full tool timeout, or with NO timeout at all in a background task (measured
# ~4 h), and prints nothing: no usage line, no partial write. That silence reads
# exactly like a wedged daemon, so the caller waits, retries or files an infra
# blocker. `[ -t 0 ]` cannot tell the two apart (measured FALSE for both
# /dev/null and a never-EOF socket stdin), so the tty test only skips the
# interactive case and the BOUNDED PROBE is what closes the door.
#
# THE SHAPE: `IFS= read -r -N1 -t 2` waits for the first character, then `cat` reads
# the rest, and one command substitution holds both, so trailing newlines are trimmed
# exactly as $(cat) trims them. Real piped callers (`echo '<json>' | ...`) have data
# in the pipe buffer at exec, so the bound never fires for them. pipeline-move.sh,
# board-post.sh, tree-update.sh and aspirations-complete-intent.sh carry the same
# probe inline, because an idle stdin means something different to each of them.
#
# WHY ONE CHARACTER AND NOT THE FIRST LINE (, guard-7818)
# -t bounds the whole read, and bash reads a pipe one byte per call, so a first-line
# probe bounds the size of the line as well as idleness. A line still arriving at 2 s
# came back partial, and joining it to the rest injected a newline into the record.
# Measured past about 3 MB on Linux and past about 10 KB on a Windows box at 100% CPU.
#
# WHY A REFUSAL AND NOT pipeline-move.sh's DEGRADE (guard-664)
# guard-664 forbids guarding OPTIONAL stdin with a bare isatty test. These bodies
# are REQUIRED: the record IS the call, so an idle stdin means the call shape is
# wrong, and the only honest answer is a usage error. That is the materially
# easier case guard-664 exempts, and the guard here is a bounded read, not an
# isatty test.
#
# WHY SHARED RATHER THAN INLINED
# Eleven call sites exist today (_argv_strict.sh clears the same bar with seven),
# and inlining eleven copies of a safety guard is the sig-21 "drift between two
# consumers of shared state" class. Sourcing costs one file read and happens
# BEFORE _runtime.sh, so the refusal cannot be masked by a daemon failure.
#
# CONTRACT
#   stdin_body_read <script-name> [<args-hint>]
# Sets STDIN_BODY to exactly what BODY="$(cat)" would have produced (same bytes,
# same trailing-newline stripping) for every input that terminates.
#   * stdin open but idle for 2s -> diagnostic on stderr, EXIT 2. The exit code is
#     part of the contract, not merely "non-zero": the wrappers' daemon path also
#     exits non-zero on transport failure, so a test asserting rc != 0 stays
#     green with this guard reverted. Callers and tests MUST pin rc == 2.
#   * immediate EOF (</dev/null) is NOT idle: STDIN_BODY is "" and the caller's own
#     empty-body handling is unchanged.
#   * stdin is a terminal: nothing is read and STDIN_BODY is "" (the interactive
#     case; an agent's Bash tool never has a tty on stdin).
# <args-hint> is the part of the correct invocation that follows the script name
# (for example "<slot>"); it only shapes the diagnostic.

stdin_body_read() {
    local script="$1" hint="${2-}" first_char="" rc_read=0
    STDIN_BODY=""
    if ! [ -t 0 ]; then
        IFS= read -r -N1 -t 2 first_char || rc_read=$?
        if [ "$rc_read" -eq 0 ]; then
            STDIN_BODY="$(printf '%s' "$first_char"; cat)"
        elif [ "$rc_read" -gt 128 ]; then
            {
                echo "$script: stdin open but idle after 2s — refusing to wait for a record that is not coming (backgrounded-task guard, g-115-4765/g-115-2291)."
                echo "  The record is JSON on STDIN; there are no field flags."
                echo "  Correct: echo '<json>' | bash core/scripts/$script${hint:+ $hint}"
                echo "  Backgrounded, or the producer is slower than 2s? Write the JSON to a file and redirect FROM it: bash core/scripts/$script${hint:+ $hint} < record.json"
            } >&2
            exit 2
        fi
        # rc_read == 1: immediate EOF. Not idle; fall through with STDIN_BODY="" so
        # the caller's own empty-body handling answers.
    fi
}
