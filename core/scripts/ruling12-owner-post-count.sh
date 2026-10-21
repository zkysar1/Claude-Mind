#!/usr/bin/env bash
# ruling12-owner-post-count.sh (, unit 14, 2026-10-17)
#
# Machine predicate for 's outstanding partner gate: RULING 12
# (omni-481, owner = omni's cc-11 session) must be ANSWERED BY THE OWNER
# before the flip PR (RESIDENT_MAIL on for main + its pin, /safety text,
# second promotion, production read, notify-after notice) is permitted.
#
# WHY THIS SCRIPT EXISTS (measured, alpha unit 14, 2026-10-17): units 10-13
# re-read the same unchanged ruling-12 thread and released not-due on a ~2h
# cadence, because the goal's two machine preconditions had already cleared
# ( completed 2026-10-16T18:57:07Z; PR 966 on main) while the
# remaining hold was prose on a board thread no predicate owned. With
# defer_reason null and every predicate passing, the goal re-enters the pool
# freely and the next Body re-derives the same hold by hand. This is the same
# defect class fixed for  (alert-owner-outbound-ledger-count.sh):
# when the outstanding gate is a WORLD STATE, predicate on that state.
#
# OWNER IDENTIFICATION (measured against the thread rows, 2026-10-17): omni
# posts carry an EMPTY session_id (measured on the omni-481 and omni-498
# rows), so authorship cannot key on session id. The owner self-identifies:
# an exact tag element "cc-11" (the monitor cc-12 tags its posts with the
# exact element "cc-12") or the text phrase "from cc-11" (the ruling's own
# phrasing: "from cc-11 for omni"). A post that merely MENTIONS "cc-11" in
# its text (e.g. omni-498: "RULING 12 is cc-11's") is NOT an owner post.
#
# SCOPE: coordination channel, tag ruling-12 OR tag omni-481 (the ask
# alpha-478 carries both; an answer may be tagged with either), rows at or
# after CUTOFF (the flip request), deduped by message id.
#
# The board is the SHARED store, so this evaluates on ANY box (guard-4306),
# not just the one that read the thread.
#
# Usage:  bash core/scripts/ruling12-owner-post-count.sh [CUTOFF]
#   CUTOFF  optional ISO timestamp; default the flip request
#           2026-10-16T22:22:04 (msg-20261016-222204-alpha-478).
#   BOARD_JSON  env override: NDJSON file of board rows (test seam; the
#              predicate allowlist sees only the bare command).
#
# Exit:   0 = at least one owner post since the cutoff (gate OPEN; the
#         answer still needs READING — a keep is not a lift)
#         1 = zero owner posts (gate closed; the ask is still queued)
#         2 = board unreadable (fail closed; a transient world state)
#
# Stdout: "<count> cc-11 owner post(s) since <cutoff> ..." — the first
# integer is extractable for metric_threshold use (extract=stdout_int).

set -u

CUTOFF="${1:-2026-10-16T22:22:04}"

ROWS=""
if [ -n "${BOARD_JSON:-}" ]; then
    if [ -f "$BOARD_JSON" ]; then
        ROWS=$(cat "$BOARD_JSON" 2>/dev/null) || ROWS=""
    else
        ROWS=""
    fi
    SRC="BOARD_JSON=$BOARD_JSON"
else
    ROWS=$(bash core/scripts/board-read.sh --channel coordination --tag ruling-12 --json --last 200 2>/dev/null)
    ROWS2=$(bash core/scripts/board-read.sh --channel coordination --tag omni-481 --json --last 200 2>/dev/null)
    # Concatenate the two tag pulls (NDJSON, one row per line); dedupe by id
    # inside the parser (a post tagged with both appears in both pulls).
    ROWS=$(printf '%s\n%s\n' "$ROWS" "$ROWS2")
    SRC="board: coordination, tags ruling-12 + omni-481"
fi

if [ -z "$ROWS" ]; then
    # Fail closed: report the scope searched so a reader sees the read was
    # attempted (a silent zero is not evidence).
    echo "0 cc-11 owner post(s) since $CUTOFF — BOARD UNREADABLE (tried: $SRC); treat as gate closed"
    exit 2
fi

# Rows go through a temp file, NOT sys.stdin: a <<'PYEOF' heredoc supplies the
# program and owns stdin, so reading rows from stdin there yields an empty
# stream and a silent, always-zero count (measured 2026-10-17 — the positive
# control returned 0). A file avoids the collision entirely.
ROWSFILE=$(mktemp "${TMPDIR:-/tmp}/ruling12-owner-post.XXXXXX")
printf '%s\n' "$ROWS" > "$ROWSFILE"

COUNT=$(python3 - "$ROWSFILE" "$CUTOFF" <<'PYEOF'
import json, sys

rowsfile, cutoff = sys.argv[1], sys.argv[2]
seen = set()
count = 0
with open(rowsfile) as _f:
    lines = _f.readlines()
for line in lines:
    line = line.strip()
    if not line:
        continue
    try:
        row = json.loads(line)
    except ValueError:
        continue
    rid = row.get("id")
    if rid:
        if rid in seen:
            continue
        seen.add(rid)
    if row.get("author") != "omni":
        continue
    if str(row.get("timestamp", "")) < cutoff:
        continue
    tags = row.get("tags") or []
    text = row.get("text") or ""
    # Owner self-identification ONLY: an exact tag element, or the
    # self-identifying phrase. A mention ("cc-11's", "the owner cc-11")
    # in someone else's post must not count.
    if "cc-11" in tags or "from cc-11" in text:
        count += 1
print(count)
PYEOF
)

echo "$COUNT cc-11 owner post(s) since $CUTOFF ($SRC)"

if [ "$COUNT" -ge 1 ]; then
    exit 0
fi
exit 1
