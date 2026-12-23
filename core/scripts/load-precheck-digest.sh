#!/usr/bin/env bash
# Load the aspirations-precheck digest — returns path only if not already in context.
# Follows load-loop-digest.sh / load-iteration-close-digest.sh pattern for
# context-reads integration.
#
# The digest (core/config/aspirations-precheck-digest*.md, three parts) holds the per-phase
# BODIES of the 19 `deferrable`-tier precheck sweeps. It is NOT the precheck
# spec: the phase tier TABLE stays in aspirations-precheck/SKILL.md and already
# carries each lane's exact Invocation, so the common path runs every deferrable
# sweep without loading this at all. Load it when a lane needs its full body —
# measured markers, parse-shape warnings, incident traces.
#
# It also holds the bodies of the always-run and medium lanes that iteration-open.sh
# runs before the skill loads, and of the sentinel consumers 0-pre..0-pre6: their
# TRIGGER is a battery stage, not a sentence the skill must be read for, so an
# on-demand body no longer recreates . The sentinel battery's own phase,
# the cadence battery 0.5e and the 0.5g.7 CNC drain stay inline. .
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
# _platform.sh MUST source before deriving paths — it normalizes REPO_ROOT on Windows/MSYS2
source "$CORE_ROOT/scripts/_platform.sh"

# THREE PARTS, each under one Read: the single file outgrew the Read tool's cap
# (118,952 B against ~65 KB), and a paged read never counts as loaded, so this
# loader kept printing the path. Part 1 is aspirations-precheck-digest.md
# (0.5b.6-0.5c), part 2 is -2.md (0.5g-0.5k), part 3 is -3.md (the entry
# battery's lanes). `load-precheck-digest.sh <N>` prints part N's path if it is
# not in context yet; with no argument it checks every part.
#
# ONE SECTION, the call every `▸ Body` line in the SKILL.md carries:
# `load-precheck-digest.sh <N> --section '<§ id>'` prints only the
# `## ` section of part N whose id (the heading's text before its first `:`, the
# rule test_precheck_digest_pointer_integrity.py uses) equals the argument
# exactly, up to the next `## ` heading. A finding needs one 2-4 KB body, not a
# 25-52 KB part. An id with no heading exits 2 and lists the part's ids, even
# when the part is in context, so a stale pointer fails loudly; it never falls
# back to the whole part. Stdout carries only the body. When part N or this
# section is already in context it prints nothing on stdout and says so on
# stderr, exit 0. The read is recorded as `<part path>#<id>`, never as the part
# path, so the part still counts as unread for a whole Read, for the dedup gate
# and for Q4's whole-read citation credit.
usage() { echo "usage: load-precheck-digest.sh [part-number [--section '<§ id>']]" >&2; exit 2; }
part="${1:-all}"
section=""
if [ $# -gt 1 ]; then
    { [ $# -eq 3 ] && [ "$2" = "--section" ] && [ -n "$3" ] && [ "$part" != all ]; } || usage
    section="$3"
fi
case "$part" in
    all) set -- "$CONFIG_DIR"/aspirations-precheck-digest.md \
                "$CONFIG_DIR"/aspirations-precheck-digest-[0-9]*.md ;;
    1)   set -- "$CONFIG_DIR/aspirations-precheck-digest.md" ;;
    *[!0-9]*|'') usage ;;
    *)   set -- "$CONFIG_DIR/aspirations-precheck-digest-$part.md" ;;
esac
for f in "$@"; do
    [ -f "$f" ] || { echo "load-precheck-digest: no such part: $f" >&2; exit 2; }
done

if [ -z "$section" ]; then
    python3 "$CORE_ROOT/scripts/context-reads.py" check-file "$@"
    exit
fi

f="$1"
# The id of each `## ` heading, the same way the pointer-integrity test cuts it.
ids_awk='/^##[ \t]+/ { h = $0; sub(/^##[ \t]+/, "", h); sub(/:.*/, "", h); sub(/[ \t]+$/, "", h); id = h "" }'
body=$(SECTION="$section" awk "$ids_awk"'
    id != "" { if (on) exit; if (id == ENVIRON["SECTION"] "") on = 1; id = "" }
    on { print }' "$f")
if [ -z "$body" ]; then
    echo "load-precheck-digest: no section '$section' in part $part ($f). Its section ids:" >&2
    awk "$ids_awk"' id != "" { print "  " id; id = "" }' "$f" >&2
    exit 2
fi

# One check-file call answers both questions. The probe key is never recorded, so
# a working tracker always prints it: no probe line means the tracker failed
# open, and the body is printed rather than taken as already read.
key="$f#$section"
probe="$f#load-precheck-digest-probe"
part_unread="" sec_unread="" tracker_ok=""
while IFS= read -r line; do
    case "${line%$'\r'}" in
        *"#load-precheck-digest-probe") tracker_ok=1 ;;
        *"#$section") sec_unread=1 ;;
        *.md) part_unread=1 ;;
    esac
done < <(python3 "$CORE_ROOT/scripts/context-reads.py" check-file "$f" "$key" "$probe")
if [ -n "$tracker_ok" ] && [ -z "$part_unread" ]; then
    echo "load-precheck-digest: part $part is already in context; § $section is in it" >&2
    exit 0
fi
if [ -n "$tracker_ok" ] && [ -z "$sec_unread" ]; then
    echo "load-precheck-digest: § $section (part $part) is already in context, printed earlier" >&2
    exit 0
fi
printf '%s\n' "$body"
python3 "$CORE_ROOT/scripts/context-reads.py" record "$key" >/dev/null 2>&1 || true
