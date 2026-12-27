#!/usr/bin/env bash
# fresh-eyes-series-n.sh — the Phase 2.0(a) series-index probe of /fresh-eyes-review.
#
# Prints the highest series index N found in THIS agent's directive-lane series shard,
# read from the AUTHORITATIVE store copy. The next point is that value + 1.
#
# --prior: after N, print the prior point from the SAME read, so the model never re-opens
# the shard (or the mirror) to find it. A heading point prints its heading through the line
# before the next heading of the same or higher level (capped at 200 lines, with the command
# that prints the rest); a table point prints every row whose OWN index (branch 3's rule) is
# N, each after its header and separator when its block opens with them. A point it cannot place prints
# `prior: UNLOCATED (N=k)`, never an empty block. Line 1 is always the bare N; without
# --prior the output is only that line (the Phase 5.6 write-time re-run uses it).
#
# --rules (only with --prior; item 494): after the prior point, print `rules:` and the
# headers and rule starts (`^(##|[0-9]+\. \*)`, grep -n) of the parent node
# directive-lane-compliance.md and its folder's *rules-*.md, the read Phase 2.0(b) made by
# hand. They come from the STORE copy, through backend-cat.sh like the shard, never the
# mirror. The step runs only on the success path, after N and the prior point are printed,
# and never changes the exit code. Anything short of a full read (a failed list or read,
# no rules file, grep trouble, no line matched) prints `rules: not read (<why>)`, never an
# empty list; the skill keeps its by-hand grep for that case.
#
# WHY A SCRIPT AND NOT A LINE IN THE SKILL (, guard-5508): a skill body is
# rewritten with its invocation arguments before the model reads it. Under `--cadence`,
# the only automatic path, the awk positional parameter of the old inline probe became
# `match(--cadence, ...)`: valid awk, exit 0, no output — so branch 3 silently vanished
# and a table-only shard read 34 against a true 202. A script file is never rewritten.
# Edit the probe HERE; never inline it back into a SKILL.md
# (core/scripts/tests/test_fresh_eyes_series_n_probe.py pins both halves).
#
# THE THREE BRANCHES. Each is load-bearing and each filter has a measured reason in
# core/config/rationale/fresh-eyes-series-index-probe.md — read it BEFORE touching one:
#   1. heading lines carrying N=, minus "handoff to N=" forward references (any casing)
#   2. table rows whose FIRST cell is a bold N=k
#   3. table rows whose index sits in a LATER cell. A row's OWN index is the bold N=k that
#      OPENS a cell (`| **N=k`), leftmost in the row. The row's first N= anywhere is NOT its
#      index: a cell reading "carried from N=182" ahead of its own **N=183 returned 182, and
#      a value row reading "carry it to N=196" returned 196 (guard-5784). The match is on
#      the token, never a [^N]* prefix, so a capital-N word ahead of the index (NEW, NOT,
#      UNCHANGED) cannot drop the row ().
# A row whose own index is not bold contributes nothing: write your own index bold
# (`| **N=k`) and re-run this AFTER the write; it must return the N you wrote (guard-4614).
#
# FAIL LOUD, NEVER FALL BACK TO THE MIRROR: a failed authoritative read means N is
# unallocatable this pass (, guard-157). Exit 1, reason on stderr.
# A world whose store has no series folder keeps no series, so there is no N to collide with:
# `series: none`, exit 0. A folder without this agent's shard stays fatal.
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PRIOR=0
RULES=0
for a in "$@"; do
    case "$a" in
        --prior) PRIOR=1 ;;
        --rules) RULES=1 ;;
        *) echo "usage: fresh-eyes-series-n.sh [--prior] (unknown argument: $a)" >&2; exit 2 ;;
    esac
done
if [ "$RULES" = 1 ] && [ "$PRIOR" = 0 ]; then
    echo "usage: fresh-eyes-series-n.sh [--prior [--rules]] (--rules needs --prior)" >&2; exit 2
fi
AGENT="${MIND_AGENT:-}"
if [ -z "$AGENT" ]; then
    echo "FATAL: MIND_AGENT is unset — cannot name this agent's series shard, so N is UNALLOCATABLE this pass." >&2
    exit 1
fi

P="world/knowledge/tree/system/directive-lane-compliance/directive-lane-series-${AGENT}.md"
S="$(mktemp)"
ERR="$(mktemp)"
trap 'rm -f "$S" "$ERR"' EXIT

bash "$SCRIPT_DIR/backend-cat.sh" cat "$P" > "$S" 2> "$ERR" || {
    if grep -q 'not found in' "$ERR" && bash "$SCRIPT_DIR/backend-cat.sh" list "${P%/*}" 2>&1 >/dev/null | grep -q 'empty or absent in'; then
        echo "series: none (this world keeps no directive-lane series)"
        exit 0
    fi
    echo "FATAL: authoritative read of $P failed — N is UNALLOCATABLE this pass. Do NOT fall back to \$WORLD_PATH (g-115-8055). Reason: $(head -c 300 "$ERR" | tr '\n' ' ')" >&2
    exit 1
}
test -s "$S" || {
    echo "FATAL: authoritative read returned 0 bytes — refusing to allocate N from an empty file." >&2
    exit 1
}

N="$({
    grep -E '^#{1,4} ' "$S" | grep -viE 'handoff to N=' | grep -oE 'N=[0-9]+'
    grep -oE '^\| \*\*N=[0-9]+' "$S"
    grep -viE 'handoff to N=' "$S" | grep -E '^\|' | awk 'match($0, /[|][ \t]*[*][*][ \t]*N=[0-9]+/) { print substr($0, RSTART, RLENGTH) }'
} | grep -oE '[0-9]+' | sort -n | tail -1)"
# No index in a readable shard prints nothing, as before --prior existed.
[ -n "$N" ] || exit 0
echo "$N"
[ "$PRIOR" = 1 ] || exit 0

# The prior point, from the same temp copy. No interval expressions ({1,4}): older mawk
# builds read them literally and would match nothing.
OUT="$(awk -v n="$N" -v cap=200 -v p="$P" '
function own_tok(s,   i, c) {
    for (;;) {
        i = index(s, "N=" n); if (i == 0) return 0
        c = substr(s, i + length("N=" n), 1)
        if (c !~ /[0-9]/) return 1
        s = substr(s, i + 1)
    }
}
{ L[NR] = $0 }
END {
    for (i = 1; i <= NR; i++)
        if (L[i] ~ /^(#|##|###|####) / && tolower(L[i]) !~ /handoff to n=/ && own_tok(L[i])) { h = i; break }
    if (h) {
        match(L[h], /^#+/); lvl = RLENGTH; e = NR
        for (j = h + 1; j <= NR; j++) if (match(L[j], /^#+ /) && RLENGTH - 1 <= lvl) { e = j - 1; break }
        last = (e - h + 1 > cap) ? h + cap - 1 : e
        print "prior: N=" n " heading, shard lines " h "-" e
        for (j = h; j <= last; j++) print L[j]
        if (last < e) print "prior: TRUNCATED at " cap " of " (e - h + 1) " lines; the rest: bash core/scripts/backend-cat.sh cat " p " | sed -n \047" (last + 1) "," e "p\047"
        exit
    }
    for (i = 1; i <= NR; i++) {
        if (L[i] !~ /^[|]/ || !match(L[i], /[|][ \t]*[*][*][ \t]*N=[0-9]+/)) continue
        k = substr(L[i], RSTART, RLENGTH); sub(/.*N=/, "", k)
        if (k + 0 != n + 0) continue
        t = i; while (t > 1 && L[t - 1] ~ /^[|]/) t--
        print "prior: N=" n " table row, shard line " i
        # A header is a line with a separator under it. A blank line inside the table
        # (echo, 2026-12-22) leaves a block that opens on the row of another reading.
        if (t + 1 < i && L[t + 1] ~ /^[|][ \t:|-]*$/) { print L[t]; print L[t + 1] }
        print L[i]; found = 1
    }
    if (!found) print "prior: UNLOCATED (N=" n ")"
}' "$S")"
RC=$?
if [ "$RC" = 0 ] && [ -n "$OUT" ]; then printf '%s\n' "$OUT"; else echo "prior: UNLOCATED (N=$N)"; fi
ST=$?
[ "$RULES" = 1 ] || exit "$ST"

# --rules. The shard's temp copy ($S, $ERR) is done with, so each read reuses it.
not_read() { echo "rules: not read ($1)"; exit "$ST"; }
D="${P%/*}"
NAMES="$(bash "$SCRIPT_DIR/backend-cat.sh" list "$D" 2> "$ERR")" || not_read "list of $D failed: $(head -c 200 "$ERR" | tr '\n' ' ')"
FILES=("$D.md")
while IFS= read -r nm; do
    case "$nm" in *rules-*.md) FILES+=("$D/$nm") ;; esac
done < <(printf '%s\n' "$NAMES" | LC_ALL=C sort)
[ "${#FILES[@]}" -gt 1 ] || not_read "no *rules-*.md file in $D"
HITS=""
for f in "${FILES[@]}"; do
    bash "$SCRIPT_DIR/backend-cat.sh" cat "$f" > "$S" 2> "$ERR" || not_read "read of $f failed: $(head -c 200 "$ERR" | tr '\n' ' ')"
    h="$(grep -nE '^(##|[0-9]+\. \*)' "$S")"; g=$?
    [ "$g" -le 1 ] || not_read "grep over $f exited $g"
    [ -z "$h" ] || HITS="$HITS$(printf '%s\n' "$h" | sed "s#^#$f:#")"$'\n'
done
[ -n "$HITS" ] || not_read "no header or rule start in ${#FILES[@]} files"
echo "rules: store copy; a range: bash core/scripts/backend-cat.sh cat <file> | sed -n 'a,bp'"
printf '%s' "$HITS"
exit "$ST"
