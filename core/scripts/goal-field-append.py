#!/usr/bin/env python3
"""goal-field-append — safe read-modify-write append onto ONE goal text field.

WHY THIS EXISTS (g-115-4717, residual of the gap-023 dismissal g-115-4690)

``aspirations-update-goal.sh <id> <field> <value>`` REPLACES the field. It does
not append, and the prior value is not recoverable in the general case:
``world/.history`` snapshots are periodic and may predate the value by weeks,
and ``changelog.jsonl`` records the write EVENT, never the VALUE. So every
"annotate an existing record" write is a read-modify-write the author has to
remember to perform by hand — and zeta hand-rolled that same script four times
in a single session.

WHY A SEPARATE SCRIPT AND NOT AN ``--append`` FLAG
This was the goal's other option and it is the one the evidence refuses.
``aspirations-update-goal.sh`` is one of FOUR wrappers in this family that
hand-roll their arg parser and end in a silent ``-*) PASSTHROUGH+=("$1")`` arm
(the others: ``aspirations-update.sh``, ``aspirations-add-goal.sh``,
``pipeline-update-field.sh``; measured with ``grep -l _argv_strict``). On those,
an unrecognized flag is DROPPED and the next token is promoted into the value
slot — rc=0, a full pretty-printed record on stdout, field destroyed
(guard-2460, guard-1047, guard-1488). guard-2525 exists specifically to say
"never pass --append", and guard-1047's own retrospective records that the
DANGEROUS case is a REAL flag transferred between sibling wrappers that do not
share a parser. Adding a real ``--append`` to one of the four would manufacture
exactly that transfer hazard for the other three. A distinct script NAME cannot
be swallowed by a PASSTHROUGH arm, needs no daemon change (so guard-742's
half-a-fix hazard does not apply), and follows the eight per-store append
helpers this codebase already has (wm-append, journal-append,
evolution-log-append, decision-rules-append, health-ledger-append,
meta-log-append, mind-append) — of which zero are generic.

CORRECTION (2026-08-31, g-115-8406): that PASSTHROUGH mechanism is FIXED and the
paragraph above is kept only as the history that produced this script. Measured on
all four: every one now ends in ``argv_strict_refuse_unknown`` (g-115-4733), so an
unrecognized flag is REFUSED at exit 2, never swallowed, and no token is promoted
into the value slot. The transfer hazard that argued against a flag is therefore
gone in the form described — which is what makes it safe for this script to pass
the real ``--value-stdin`` flag below. The conclusion still stands on its other
legs (a distinct name needs no daemon change and matches the eight per-store append
helpers); only the swallowing mechanism is out of date.

READ-SOURCE SAFETY (guard-1251 / guard-1912)
Those guardrails say never RMW a goal field from ``aspirations-query.sh``,
because its projection omits large text fields and an append onto an empty read
silently destroys the original. Measured 2026-08-04: the DEFAULT projection
returns exactly six keys (asp_id, category, goal_id, source, status, title) —
the guardrails are exactly right about it — but ``--full`` is an unprojected
passthrough (46 keys on g-115-22, description 1678 chars, outcome_note 5673
chars, defer_reason present as null). This script uses ``--full`` AND defends
the hazard mechanically rather than by avoiding the accessor: it refuses to
compose anything unless the record it read carries keys the default projection
cannot produce. A projected read therefore aborts loudly instead of reading
empty and overwriting. That discriminator matters because appending to a
legitimately-empty field is a valid first-note case, so "the field is empty"
alone can never distinguish a lying read from a true one.

WHAT IT REFUSES, and why each refusal is a real failure someone hit
  - a projected/absent/ambiguous read            -> nothing is composed
  - a non-text field (dict/list)                 -> guard-2444 nested-parent
                                                    replace drops sibling keys
  - an unknown flag                              -> _argv_strict, exit 2
  - an outcome_note row still holding a blank    -> g-250-363: the close gate's
    of the close gate's example rows                example appended as printed

IDEMPOTENCY
The caller supplies a marker. The script appends a one-line sentinel
``[appended:<marker>]`` after the text, and on a re-run sees that sentinel as a
whole line of the CURRENT value and exits 0 having changed nothing — so a retry
after a partial failure is safe. A sentinel quoted inside a sentence is text,
not a landed write (g-375-132).

VERIFICATION (sig-40 / guard-2444 / guard-2525 / guard-1870)
The post-write assertion compares against the PRE value, never against the
string this script constructed — comparing to your own construction only proves
the write echoed. It asserts the sentinel is present, that PRE survived
verbatim, and that the length GREW.

RETENTION POLICY IS FIELD-SPECIFIC (g-115-10533)
``rotate_oversize`` moves the OLDEST blocks to the archive and keeps the newest
that fit. For a progress_note that polarity is right: recent history is what a
reader needs. For a description it is WRONG: the oldest blocks are the ORIGINAL
GOAL STATEMENT — the executable task definition — and a keep-newest rotation
there archives the task and keeps the amendments. Measured, not inferred:
2026-09-22T01:39:29 an ordinary description append on g-115-817 rotated the 30
oldest blocks out — evicting the unit-lease STEP 0, the PULL-FIRST step, and the
alert ROUTING TABLE, and leaving fourteen later lesson blocks that commented on
all three (guard-7281; the mechanism wrote a correct, readable archive and lost
exactly nothing, which is what makes the loss invisible to every integrity
check).

The two properties a description bound owes are (a) the executable task
statement SURVIVES every eviction and (b) the field STAYS under the read cap.
Keep-newest satisfies (b) and fails (a); a bare exemption from rotation
satisfies (a) and fails (b) — it restores unbounded growth on the one field
that already reached 111 KB once, and its failure mode is SILENT TRUNCATION
(guard-1478): the reader gets a prefix and cannot tell (bravo).

The policy that satisfies both: a pin marker the AUTHOR writes makes a block
non-evictable. ``[hoisted:...]`` is the measured in-corpus spelling (the evicted
STEP 0 carried it); ``[pin:...]`` is the named form new blocks should use.
Pinning is on the MARKER, not on position — the executable head is a RUN of
blocks (statement + protocol + routing table) and its length is not knowable
from position alone; a first-block pin saved STEP 0 while a measured rotation
still cut the Step-1 and routing-table blocks that made it runnable. Every
pinned block is written to the archive sink on rotation (provenance) but never
cut from the live field; the REST rotates keep-newest as before. ON TOP of the
marked set, block 0 is pinned UNCONDITIONALLY: the goal's check is absolute —
the FIRST block is never the block that gets archived — and a later marked
block must not re-arm keep-newest over an unmarked original statement. When
the pinned head ALONE exceeds the keep bound, rotation fails open (returns the
field untouched): (a) beats (b), and a field that no bound can shrink is a
curation job for a human, not a reason to cut the statement.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _body_stamp import stamp_line  # noqa: E402  (a worker Body's note is signed, )
from _runtime_bash import bash_cmd  # noqa: E402  (guard-580/581: never bare "bash")
from aspirations import VALID_GOAL_STATUSES  # noqa: E402  (the owner of the status set)
from gates.closure_evidence import template_blank_rows  # noqa: E402  (the blanks the gate prints, )
from _goal_wait_waits import advisory_line as _wait_advisory_line  # noqa: E402  ( leg 2)
from _goal_wait_waits import find_named_waits as _find_named_waits  # noqa: E402  ( leg 2)

SCRIPTS = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS.parent.parent

# Every status a goal can hold. The read below filters by id, but
# aspirations-query.sh REQUIRES a status filter, so this enumerates all of them
# rather than guessing the goal's current one. It is derived from the owner, not
# copied: a hand-kept copy here lacked `candidate` and `superseded`, so an append
# to a newly filed goal failed as an empty read of the agent queue (measured
# 2026-10-02 on ; rb-6371).
ALL_STATUSES = ",".join(sorted(VALID_GOAL_STATUSES))

# Keys the DEFAULT six-key projection cannot produce. Seeing at least one of
# these is the proof that --full actually returned the stored record. This is
# the mechanical defense against guard-1251's "the read is lying, not the
# record" case.
UNPROJECTED_CANARIES = ("priority", "created_at", "participants", "verification", "description")
DEFAULT_PROJECTION_KEYS = {"asp_id", "category", "goal_id", "source", "status", "title"}

RC_OK = 0
RC_USAGE = 2
RC_READ_UNSAFE = 3
RC_FIELD_SHAPE = 4
RC_VALUE_SHAPE = 5
RC_WRITE_FAILED = 6
RC_VERIFY_FAILED = 7
# 8 is deliberately UNUSED here: store-field-append.py already ships
# RC_ANCHOR_ABSENT = 8 (a store-only concept). These two scripts are one family
# with a shared contract, so a caller wrapping both must not have to remember
# that rc 8 means different things on each side. Concurrent-modification is 9 on
# BOTH — the aligned number is worth more than the smaller one.
RC_CONCURRENT_MODIFICATION = 9

# Writes attempted when the daemon-side compare keeps refusing (a peer appended after our
# read each time). The third refusal exits RC_CONCURRENT_MODIFICATION with nothing written.
MAX_CAS_WRITES = 3


def _run(argv, **kw):
    """subprocess.run for the store wrappers; the reply comes back as text.

    A value sent on stdin (input=) goes as UTF-8 BYTES (g-115-11615): text-mode
    stdin on Windows rewrites every '\\n' as '\\r\\n', so a multi-line value was
    stored with CRs that were never in it. The reply is decoded the way text
    mode decodes it (universal newlines), so callers see what they saw before.
    """
    value = kw.pop("input", None)
    if value is None:
        return subprocess.run(argv, capture_output=True, text=True, cwd=str(PROJECT_ROOT), **kw)
    res = subprocess.run(argv, capture_output=True, input=value.encode("utf-8"),
                         cwd=str(PROJECT_ROOT), **kw)

    def _text(raw: bytes) -> str:
        return raw.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")

    return subprocess.CompletedProcess(res.args, res.returncode, _text(res.stdout), _text(res.stderr))


def _signed_env():
    """This process's environment plus MIND_NOTE_SIGNED=1, for every write this
    script sends through aspirations-update-goal.sh. That wrapper signs a note value
    a worker Body sends it (g-375-115) unless the caller says the value is already
    signed. Here it always is, or deliberately is not: a worker's block carries its
    line inside the block (main), and a description append and a rotation carry
    none. Without the marker a worker's block would get a second line after its
    sentinel.

    GFA_ADVISORY_HANDLED=1 (g-353-13660 leg 2) tells the wrapper's own progress_note
    wait advisory to stay quiet: THIS script prints the advisory for delegated
    progress_note writes (main(), after a successful write), so without the marker
    one delegated write would print two ADVISORY lines. Direct .sh writers (no
    marker) still get the wrapper's advisory — one source per write path."""
    return {**os.environ, "MIND_NOTE_SIGNED": "1", "GFA_ADVISORY_HANDLED": "1"}


def _parse_json_tail(raw: str):
    """Parse the JSON body out of wrapper stdout that may carry a banner line.

    Several wrappers print a human banner to stderr that gets merged into the
    captured stream. Find the first '[' or '{' and decode from there.
    """
    starts = [i for i in (raw.find("["), raw.find("{")) if i >= 0]
    if not starts:
        raise ValueError("no JSON found in wrapper output")
    return json.loads(raw[min(starts):])


def read_goal(goal_id: str, source: str, named: bool = True) -> dict:
    """Return the goal's FULL stored record, or exit loudly.

    Never returns a projected record — that is the whole point (guard-1251).
    `named`: the caller chose `source`; False when it is only the default queue.
    """
    res = _run(bash_cmd(
        SCRIPTS / "aspirations-query.sh",
        "--goal-status", ALL_STATUSES,
        "--goal-field", "id", goal_id,
        "--full",
    ))
    if res.returncode != 0:
        _die(RC_READ_UNSAFE, f"read failed (rc={res.returncode}): {res.stderr.strip()[:400]}")
    try:
        parsed = _parse_json_tail(res.stdout)
    except Exception as exc:  # noqa: BLE001
        _die(RC_READ_UNSAFE, f"read returned unparseable output: {exc}")
    rows = parsed if isinstance(parsed, list) else (parsed.get("goals") or parsed.get("results") or [])
    if len(rows) > 1:
        # A same-id rehome () leaves a `superseded` POINTER under the id beside
        # the adopted live copy, so the all-status read above returns both. The write
        # lookup (aspirations_write._find_goal) takes the first non-superseded copy; take
        # the same one here or this read and the write address different records. Two live
        # copies, or no live copy, stay ambiguous and fall through to the refusal.
        live = [r for r in rows if isinstance(r, dict) and r.get("status") != "superseded"]
        if named and len(live) > 1:
            # One id can name a different goal in each queue (guard-5887): take the queue the
            # caller named, which is where the write goes (). Without a named queue the
            # refusal stands, so a forgotten --source cannot write to the other goal.
            live = [r for r in live if r.get("source") == source]
        if len(live) == 1:
            rows = live
    if len(rows) != 1:
        _die(RC_READ_UNSAFE,
             f"expected exactly 1 record for {goal_id}, got {len(rows)}. "
             "An empty result is a FAILED measurement, not a measurement of empty (guard-1091).")
    row = rows[0]
    if not isinstance(row, dict):
        _die(RC_READ_UNSAFE, "read returned a non-object record")
    # The projection discriminator. A six-key row means --full did not widen
    # the projection on this daemon build; composing from it would append onto
    # an empty read and destroy the field (guard-1251).
    if not any(k in row for k in UNPROJECTED_CANARIES) or set(row.keys()) <= DEFAULT_PROJECTION_KEYS:
        _die(RC_READ_UNSAFE,
             f"read returned a PROJECTED record ({len(row)} keys: {sorted(row)[:8]}). "
             "Large text fields are omitted from the default projection, so appending "
             "onto this read would silently destroy the field. Refusing (guard-1251).")
    return row


def _die(code: int, msg: str):
    print(json.dumps({"ok": False, "rc": code, "error": msg}, indent=2), file=sys.stderr)
    sys.exit(code)


# --- pure helpers (shared by main() and the regression tests) --------------
# Extracted rather than inlined because the SAFETY INVARIANTS live here: a test
# that cannot call them can only assert on process exit codes, which is exactly
# the weak-predicate shape (guard-2460's "rc=0 and a printed record prove
# nothing"). Two call sites today — main() and test_goal_field_append.py.

#: ONE literal, shared by `sentinel_for` and the refusal below — the same
#: single-source idiom the .sh wrapper uses for its store list, and for the same
#: reason: two strings that must agree were asserted to be one and were not.
SENTINEL_PREFIX = "[appended:"


def sentinel_for(marker: str) -> str:
    return f"{SENTINEL_PREFIX}{marker}]"


def is_block_boundary(line: str) -> bool:
    """True for a line split_blocks ends a block on: the sentinel shape, unindented.

    One predicate for both of its readers, split_blocks and the worker-text refusal
    in main() (g-375-130), so the line the refusal names is exactly the line that
    would cut a block in two.
    """
    return line.startswith(SENTINEL_PREFIX) and line.rstrip().endswith("]")


def has_sentinel_line(value: str, sentinel: str) -> bool:
    """True when `sentinel` is a whole line of `value`: the shape compose() writes.

    THE IDEMPOTENCY KEY IS A LINE, NOT A SUBSTRING (g-375-132). compose() ends every
    block with its sentinel alone on a line, and has since its first version. A
    substring test also matched a sentinel quoted inside a sentence, so an append
    whose marker a note merely MENTIONED returned changed:false, stored nothing, and
    still read as success to its caller. Measured 2026-10-06 over the 4444 goals of
    the world's active aspirations: 163 (field, marker) pairs held their sentinel
    only inside a longer line, 144 of them on pending goals, against 5829 with a
    whole-line copy.

    rstrip() keeps a CRLF or trailing-space copy matching; an indented copy does not
    match, the rule is_block_boundary applies. goal-note-tail.py's SENTINEL_RE is
    stricter and wants `]` last on the line; compose() writes no trailing whitespace,
    so the two agree on every sentinel this script writes.

    Every check below that asks "did my sentinel land?" uses this and never `in`,
    and they must change together: with only the first one moved, a field that
    mentions the sentinel gets past it, and a read-back still testing `in` then takes
    the mention for the write and reports a write that never landed as a success.
    """
    return any(ln.rstrip() == sentinel for ln in value.split("\n"))


def wrapped_marker_refusal(marker: str) -> "str | None":
    """Refusal text for an ALREADY-WRAPPED marker or one with a line break, else None.

    This script OWNS the wrapping — `sentinel_for` turns `m` into `[appended:m]`
    — but the only place that convention is ever VISIBLE is inside a record,
    where it appears already wrapped. An author who has read a record therefore
    has every reason to pass the wrapped form, and the usage line (`<marker>`)
    says nothing to stop them. Doing so writes `[appended:[appended:m]]` at rc=0
    with `"changed": true`.

    That is worse than an ugly string, because THE MARKER IS THE IDEMPOTENCY KEY.
    After a double-wrap the record answers to a sentinel that no correct retry
    will ever test for: a retry with the bare form finds its own sentinel present
    (from the caller's prose) and correctly refuses, while a retry with the
    malformed form tests for the doubled one and APPENDS AGAIN. The failure is
    silent at write time and visible only by reading the field back and counting.
    Measured 2026-09-15 on guard-1067: pre_len 483 -> 2360, repaired to 2312, the
    48-byte delta being exactly the doubled sentinel (g-001-847).

    REFUSE, DO NOT UNWRAP. Silently accepting both spellings recreates the same
    ambiguity one layer down — the caller still cannot tell which key their
    record carries — and quietly widens a matcher over a live corpus. rb-233
    (fail-closed by type-distinctness): make the wrong shape a DISTINCT, refused
    input rather than a silently-accepted one. guard-1338: refuse it BY NAME
    rather than letting it reach code that produces a confusing result.

    A LINE BREAK IN THE MARKER IS REFUSED HERE TOO (g-375-132). The idempotency
    test matches the sentinel as a whole line, so a sentinel that a newline splits
    over two lines is never found, and every re-run appends again. This is the one
    marker check both writers import (store-field-append takes it along with
    verify_post), so the refusal lives here rather than beside one call site.
    """
    if "\n" in marker:
        return (
            f"refusing a marker with a line break in it {marker!r} — the sentinel "
            f"must stay on one line, or the idempotency test, which matches it as a "
            f"whole line, never finds it and every re-run appends again. Pass a "
            f"one-line token."
        )
    if not marker.startswith(SENTINEL_PREFIX):
        return None
    bare = marker[len(SENTINEL_PREFIX):]
    if bare.endswith("]"):
        bare = bare[:-1]
    return (
        f"refusing an already-wrapped marker {marker!r} — this script wraps the "
        f"marker for you, so passing the wrapped form writes a doubled sentinel "
        f"and breaks the idempotency key. Pass the BARE token: {bare!r}"
    )


def is_read_projected(row: dict) -> bool:
    """True when the record came back through the six-key default projection.

    A projected read omits large text fields, so composing from it appends onto
    an empty string and destroys the field (guard-1251). Presence of any key the
    default projection cannot produce is the proof the read is the real record.
    """
    if not isinstance(row, dict):
        return True
    if set(row.keys()) <= DEFAULT_PROJECTION_KEYS:
        return True
    return not any(k in row for k in UNPROJECTED_CANARIES)


# ── Field-size bound at the WRITE site () ─────────────────────────
# A recurring goal never closes, so its note is an unbounded accumulator: every
# cycle appends a block and nothing ever removes one. Measured on 
# (2026-09-21, alpha): progress_note 206,540 B across 45 blocks written by
# five agents on five boxes, a read surface 5.19x over the 62,500 B cap, so the
# claim gate correctly refused to let the goal be read whole and it drifted
# toward unexecutable. Detection already existed downstream (the claim gate,
# goal-note-tail's read_surface_vs_cap); nothing governed the WRITE. This does.
#
# KEYED ON BYTES, NEVER ON BLOCK OR MARKER COUNT (guard-6707): the [appended:]
# marker count is not the block count and the gap is silent, so a count-keyed
# bound is wrong in a way nothing reports. Bytes are what the read cap measures.
#
# ROTATION IS ITS OWN WRITE, DELIBERATELY NOT PART OF THE APPEND. verify_post()
# asserts `pre in post` AND `len(post) > len(pre)` — both are FALSE for a
# rotation, which shrinks the field and drops old text on purpose. Smuggling the
# cut through the append's verification would have required weakening the exact
# assertions that catch a real clobber. So rotation runs BEFORE compose, as a
# separate CAS-protected write, and the append then proceeds normally against the
# reduced value with its verification fully intact.
#
# FAIL-OPEN: any rotation failure leaves the field untouched and the append
# proceeds. A note write must never be lost because its bound could not run.
ROTATE_AT_BYTES = int(os.environ.get("GOAL_NOTE_ROTATE_BYTES", "32768"))
ROTATE_KEEP_BYTES = int(os.environ.get("GOAL_NOTE_KEEP_BYTES", "16384"))
ROTATE_DISABLED = os.environ.get("GOAL_NOTE_ROTATE", "").lower() in ("0", "off", "no")
# Must not begin with '{' or '[' — the update wrapper JSON-decodes a value that
# does (aspirations-update-goal.sh parse_value), storing an object instead of
# text. That is why this reads "NOTE HISTORY ROTATED" and not "[ROTATED ...]".
ROTATE_NOTICE_HEAD = "NOTE HISTORY ROTATED"

# Pin markers for a goal DESCRIPTION's non-evictable head ().
# "[hoisted:..." is the measured in-corpus spelling — the STEP 0 that the
# 2026-09-22 rotation evicted from  carried it — and "[pin:..." is the
# named form new blocks should use. The marker is the AUTHOR's declaration that
# a block is executable head; no rotation may cut a block carrying one. Pinning
# is on the marker, never on position: the executable head is a RUN of blocks
# (statement + protocol + routing table) and its length is not knowable from
# position alone — a first-block pin saved STEP 0 while the measured rotation
# still cut the Step-1 and routing-table blocks that made it runnable.
PIN_MARKERS = ("[hoisted:", "[pin:")

# Hold markers for a goal PROGRESS_NOTE's non-evictable blocks ().
# A progress_note accumulates READ BEFORE / [hold:...] directives whose whole
# purpose is to be re-read before the next action on the goal; keep-newest
# rotation must never archive one while newer blocks push it past the keep
# bound. "[hold:..." is the named form; "READ BEFORE" is the in-corpus spelling
# (measured on : the PR 1403 and PR 1142 promotion holds). Matching is
# case-insensitive so "Read before" and "READ BEFORE" both pin.
PROGRESS_HOLD_MARKERS = ("[hold:", "READ BEFORE")
# "READ BEFORE" as words of their own: as a bare substring "the PR thread before
# closing" pinned too, and a block that is pinned for no reason is never rotated
# (research desk, 2026-12-13).
_READ_BEFORE_RE = re.compile(r"\bread before\b", re.IGNORECASE)


def split_blocks(value: str) -> "list[str]":
    """Split an append-ordered field into blocks, oldest first.

    compose() builds each block as `<text>\n[appended:<marker>]`, blocks joined
    by a blank line, so a block ENDS at its sentinel line. Text before the first
    sentinel is legacy pre-sentinel content and is returned as the first element
    so it is never silently dropped.
    """
    if not value:
        return []
    out, buf = [], []
    for line in value.split("\n"):
        buf.append(line)
        if is_block_boundary(line):
            out.append("\n".join(buf).strip("\n"))
            buf = []
    tail = "\n".join(buf).strip("\n")
    if tail:
        out.append(tail)
    return out


def pinned_description_indices(blocks: "list[str]") -> "list[int]":
    """Indices of the non-evictable blocks of a description ().

    A block the AUTHOR pinned — it carries a ``[pin:...]`` or ``[hoisted:...]``
    marker — is executable head and no rotation may cut it. The marker is the
    pin, never the position: the executable head is a run of blocks (statement
    + protocol + routing table) and its length is not knowable from position
    alone, so pinning "block 0" by ordinal saved STEP 0 while the measured
    2026-09-22 rotation still cut the Step-1 and routing-table blocks that made
    it runnable.

    BLOCK 0 IS PINNED UNCONDITIONALLY, on top of the marked set. The goal's
    check is absolute — the FIRST block is never the block that gets archived,
    marker or no marker — and a later marked block must not quietly re-arm
    keep-newest over an unmarked original statement: the measured g-115-817
    record reached exactly that state (12 live blocks, block 0 a rotation
    notice, the author-marked STEP 0 already in the sink).
    """
    marked = [i for i, b in enumerate(blocks)
              if any(m in b for m in PIN_MARKERS)]
    if not blocks:
        return []
    if 0 in marked:
        return marked
    return [0] + marked


def pinned_progress_note_indices(blocks: "list[str]") -> "list[int]":
    """Indices of the non-evictable blocks of a progress_note ().

    A block the AUTHOR wrote as a HOLD — it carries a ``[hold:...]`` marker or
    the ``READ BEFORE`` in-corpus spelling, case-insensitive — is a directive
    whose whole purpose is to be re-read before the next action on the goal, so
    no rotation may archive it while newer blocks push it past the keep bound
    (measured on g-370-09: the PR 1403 and PR 1142 promotion holds were the
    next blocks evicted on the first rotation past the bound). Unlike a
    description, a progress_note has NO block-0 floor: its oldest block is
    ordinary history, not executable head, so only the marked set pins.
    """
    return [i for i, b in enumerate(blocks)
            if "[hold:" in b.lower() or _READ_BEFORE_RE.search(b)]


def _sink_path(goal_id: str, field: str):
    """Append-only archive sink, fleet-visible beside the other world records.

    Under an EXISTING world/ top-level dir on purpose: the L1 path-resolution
    hook refuses a NEW top-level entry under a governed root, and inventing one
    is the documented cruft failure (.claude/rules/path-resolution.md).
    """
    from _paths import WORLD_DIR  # resolved per-agent; never derived by hand
    d = Path(WORLD_DIR) / "audit-reports" / "goal-note-archive"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{goal_id}.{field}.md"


def _push_sink_to_store(sink: Path) -> bool:
    """Push the archive sink to the store and verify its store head ().

    ORDER IS ARCHIVE-BEFORE-DELETE, and on an own-cloud store the archive is not
    durable until the STORE holds it. rotate_oversize writes the sink with a
    plain local append and verifies it by a LOCAL read, so between the cut and
    the next sync the rotated blocks exist only in the writing box's local
    mirror: the store's record no longer holds them and the store's copy of the
    sink does not hold them yet. Measured on five boxes 2026-11-13..29 (relay
    g-374-1654; progress_note markers bravo-datum-sync-closed-20261118,
    sink-local-alpha-20261123, spark-relay-it984-g370120877,
    sink-existing-bravo-20261129): a store read of a freshly rotated sink gave
    rc=3 LOCAL-AHEAD (existing sink) or `exists: false` rc=1 (new sink), with
    the gap open at least 49 s and up to 8 min 17 s until an unidentified sync
    route closed it — and a box that stops inside that window takes the cut
    blocks with it.

    Fail-open: every unanswerable case returns False and the caller returns the
    field unchanged (the function's existing bail contract). True means the
    store copy of the sink was verified to agree with the local bytes AFTER the
    push, so the cut may proceed.

    Push: the daemon's per-file admin route, the same one owncloud-push-on-write
    uses — the daemon already carries the registry-derived backend context, and
    never auto-spawning a daemon from here applies too. `ok` is NOT "landed"
    (guard-5663): only a landing counter > 0 counts, and only for the verdicts
    owncloud-push-on-write classifies as landed (pushed / in_sync /
    local_wins_resolved / *_merged).

    Verify: backend-cat.sh head --exit-on-drift, whose exit code IS the
    store-vs-local verdict (rc 0 agree). rc 4 (indeterminate) and any other
    non-zero verdict refuse the cut.

    NOT OWN-CLOUD: a local backend needs no push, because the local write IS the
    store's copy, so the helper answers True before it reads a port file or calls
    the daemon. The backend is decided the way get_backend() will (owncloud_sync,
    g-115-12907; rb-8262): an explicit STORAGE_BACKEND (the guard-955 pin, any
    override) is used as given, and an unset one is resolved by
    _bootstrap_env_defaults. When the bootstrap cannot run the backend is
    unknown, so the helper pushes and verifies. The first version read the
    backend from the daemon's reply instead, and that failed both ways: a
    local-backend daemon answers 'non-own-cloud backend ...', which it read as a
    refusal, and with no daemon at all (a clone, CI) every rotation was refused.

    PATH: the route resolves a relative path against PROJECT_ROOT, so a virtual
    'world/...' path answers not_governed and verifies nothing (guard-5478,
    rb-6978). The first version sent that form and read not_governed as success,
    so on own-cloud the cut went ahead with no push. The helper now sends the
    absolute path, as owncloud-push-on-write.sh does, reads a 'non-own-cloud
    backend' reply as delivered (that daemon's files are the store, the reading
    carrier_push_retry.publish_via_daemon uses), and refuses the cut on
    not_governed, machine_local or any other skip reason.
    """
    kind = os.environ.get("STORAGE_BACKEND", "").strip().lower()
    if not kind:
        try:
            from storage_backend import _bootstrap_env_defaults
            _bootstrap_env_defaults()
            kind = os.environ.get("STORAGE_BACKEND", "local").strip().lower()
        except Exception:  # noqa: BLE001 - backend unknown: push and verify below
            kind = "unknown"
    if kind in ("local", "local-files"):
        return True

    port_file = os.environ.get("OWNCLOUD_PUSH_HOOK_PORT_FILE",
                               str(PROJECT_ROOT / "mind_api" / "state" / "daemon.port"))
    port = ""
    try:
        port = Path(port_file).read_text().strip()
    except OSError:
        return False  # no daemon port file: cannot push or verify -> refuse the cut
    if not port:
        return False

    enc = urllib.parse.quote(str(Path(sink).resolve()), safe="")

    token = os.environ.get("MIND_API_TOKEN", "").strip()
    if not token:
        # The same chain owncloud-push-on-write.sh uses: env first, then the
        # .env.local the daemon's launcher sources. A token-UNSET daemon skips
        # its auth gate, so an empty-Bearer header would 401 for nothing.
        try:
            env_local = PROJECT_ROOT / ".env.local"
            for line in env_local.read_text(encoding="utf-8", errors="replace").splitlines():
                s = line.strip()
                if s.startswith("MIND_API_TOKEN="):
                    token = s.split("=", 1)[1].strip().strip("'\"")
        except OSError:
            token = ""
    url = f"http://127.0.0.1:{port}/v1/admin/owncloud-sync-file?path={enc}"
    try:
        if token:
            req = urllib.request.Request(url, method="POST",
                                         headers={"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = resp.read().decode("utf-8", "replace")
        else:
            req = urllib.request.Request(url, method="POST")
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = resp.read().decode("utf-8", "replace")
    except Exception:
        # No daemon answered, the route refused, or the transport failed: the
        # sink is not confirmed in the store.
        return False
    try:
        d = json.loads(body)
    except ValueError:
        return False
    if not isinstance(d, dict) or d.get("ok") is not True:
        return False
    reason = d.get("reason")
    if str(reason or "").startswith("non-own-cloud backend"):
        return True  # that daemon's local files ARE the store
    if reason is not None:
        return False  # not_governed, machine_local or any other skip: no push (guard-5663)
    landing = sum(int(d.get(k) or 0) for k in
                  ("pushed", "in_sync", "local_wins_resolved",
                   "conflicts_merged", "diverged_merged", "both_diverged_merged"))
    if landing <= 0:
        return False  # ok, but nothing landed

    # Verify the store head: rc 0 means store, local and baseline agree.
    head = _run(bash_cmd(
        SCRIPTS / "backend-cat.sh", "head", str(sink), "--exit-on-drift"))
    return head.returncode == 0


def rotate_oversize(goal_id: str, field: str, source: str, pre: str) -> str:
    """Bound `pre` by moving the OLDEST blocks to an archive sink.

    Returns the reduced field value, or `pre` unchanged when rotation does not
    apply or could not be completed safely. Never raises.

    ORDER IS ARCHIVE-BEFORE-DELETE and is not negotiable: the sink is written
    and READ BACK before a single byte leaves the record, so a failure at any
    point leaves the live field whole.
    """
    if ROTATE_DISABLED or len(pre.encode("utf-8")) <= ROTATE_AT_BYTES:
        return pre
    try:
        blocks = split_blocks(pre)
        if len(blocks) < 2:
            return pre  # one block cannot be split; nothing safe to cut

        # RETENTION POLICY IS FIELD-SPECIFIC (). For a progress_note
        # keep-newest is right over its ORDINARY history, but NOT over the
        # author's HOLD blocks: a READ BEFORE / [hold:...] directive exists to
        # be re-read before the next action, so pinning those blocks is the
        # point (). For a description keep-newest is WRONG: the
        # oldest blocks are the executable task statement, and a keep-newest
        # rotation cuts exactly the part that makes the goal runnable (guard-7281).
        # So a description's author-pinned blocks are non-evictable and the
        # block 0 floor is pinned unconditionally (the goal's absolute check:
        # the FIRST block is never archived), and a progress_note's hold blocks
        # are non-evictable; the rest rotates keep-newest in both. When the
        # pinned head ALONE exceeds the keep bound, fail open: shrinking is
        # impossible without cutting the statement (or the holds), and (a) the
        # pinned blocks survive beats (b) the field is bounded.
        if field == "description":
            pinned = set(pinned_description_indices(blocks))
        elif field == "progress_note":
            pinned = set(pinned_progress_note_indices(blocks))
        else:
            pinned = set()
        pinned_bytes = sum(len(blocks[i].encode("utf-8")) for i in pinned)

        # Keep the pinned blocks whole, then add the NEWEST non-pinned blocks
        # under the SAME absolute bound the original loop used: kept (pinned
        # head + newest rest) fits in ROTATE_KEEP_BYTES. The break's guard
        # counts only NON-PINNED blocks already kept, so the first non-pinned
        # block is always admitted, exactly as the original loop always kept
        # its first (newest) block — the bound starts biting from the second
        # non-pinned block on. That guard is what keeps this from a worse
        # failure than the one it replaces: with a pinned head that alone
        # approaches the bound, counting pinned blocks in the guard would
        # refuse even the newest block, cut everything non-pinned, and leave
        # notice + pinned — which is LARGER than `pre` (measured: 852 B out of
        # 806 B in). The field's floor is the pinned head; rotation shrinks
        # toward it, never past it, and a field that IS its pinned head
        # (nothing cut) is returned whole by the `if not cut` guard below.
        keep = set(pinned)
        total = pinned_bytes
        nonpinned_kept = 0
        for i in range(len(blocks) - 1, -1, -1):  # newest -> oldest
            if i in keep:
                continue
            n = len(blocks[i].encode("utf-8"))
            if nonpinned_kept and total + n > ROTATE_KEEP_BYTES:
                break
            keep.add(i)
            total += n
            nonpinned_kept += 1
        kept = [blocks[i] for i in sorted(keep)]
        cut = [blocks[i] for i in range(len(blocks)) if i not in keep]
        if not cut:
            return pre
        stamp = _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        sink = _sink_path(goal_id, field)
        header = (f"\n\n<!-- rotated {stamp} from {goal_id}.{field}: "
                  f"{len(cut)} block(s), {sum(len(b.encode('utf-8')) for b in cut)} bytes -->\n")
        payload = header + "\n\n".join(cut) + "\n"
        before = sink.stat().st_size if sink.exists() else 0
        existing = sink.read_text(encoding="utf-8") if sink.exists() else ""
        # IDEMPOTENT ON RETRY. This function can legitimately bail AFTER the
        # archive and BEFORE the cut — measured 2026-09-21, the field-shrink
        # guard refused the reduction (6% of original, floor 25%) and fail-open
        # correctly returned the field whole. The blocks were then archived AND
        # still live, so the next attempt re-archived them: 2 rotation headers,
        # 84 chunks, every one redundant. Re-archiving is not a data risk, but an
        # append-only sink that doubles on every retry stops being readable.
        already = bool(existing) and cut[0][:200] in existing and cut[-1][:200] in existing
        if not already:
            with sink.open("a", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
        # VERIFY THE ARCHIVE BEFORE CUTTING — a write that returned is not a
        # write that landed. Confirm by an independent read, on content, not size.
        back = sink.read_text(encoding="utf-8")
        if (not already and sink.stat().st_size <= before) or cut[-1][:200] not in back:
            return pre  # archive unverified -> cut nothing
        # PUSH THE SINK TO THE STORE BEFORE THE CUT (): archive-before-
        # delete is not complete until the STORE holds the archive. On own-cloud a
        # local append is only half a write: measured 2026-11-13..29 on five boxes
        # the cut landed while the store's copy of the sink was still behind (rc 3
        # LOCAL-AHEAD) or absent (`exists: false`), gap open 49 s to 8 min 17 s
        # (evidence and marker names in _push_sink_to_store's docstring).
        if not _push_sink_to_store(sink):
            print(f"NOTE: note-history rotation of {goal_id}.{field} did NOT cut: the "
                  f"archive sink {sink.name} could not be pushed to the store, or its "
                  "store head could not be verified, so the record keeps its blocks "
                  "(archive-before-delete on own-cloud; g-115-15006).", file=sys.stderr)
            return pre  # push or store head unverified -> cut nothing
        # PROVENANCE IN THE SAME EDIT AS THE CUT (guard-6105): a reader of the
        # reduced field must be able to find what was removed without knowing
        # this code exists. For a description the cut is the oldest NON-PINNED
        # blocks (the pinned head stays), so the notice must not claim it cut
        # "the oldest" when a pinned head was deliberately kept. Same for a
        # progress_note whose hold blocks were pinned (): the cut
        # is the oldest non-hold blocks, not "the oldest".
        if pinned:
            cut_phrase = (f"the {len(cut)} oldest non-pinned block(s) "
                          f"({sum(len(b.encode('utf-8')) for b in cut)} bytes)")
            keep_phrase = (" the pinned (non-evictable) head was kept, "
                           "not just the newest blocks.")
        else:
            cut_phrase = (f"the {len(cut)} oldest block(s) "
                          f"({sum(len(b.encode('utf-8')) for b in cut)} bytes)")
            keep_phrase = " the newest blocks were kept."
        # The notice lands in a goal record every box reads, so it names the
        # archive by its world-relative path: this box's absolute path resolves
        # on no other box and shows this box's directory layout.
        from _paths import WORLD_DIR  # resolved per-agent; never derived by hand
        try:
            shown = "world/" + sink.relative_to(Path(WORLD_DIR)).as_posix()
        except ValueError:
            shown = str(sink)
        notice = (f"{ROTATE_NOTICE_HEAD} {stamp}: {cut_phrase} were moved to "
                  f"{shown} to keep this field readable.{keep_phrase} Nothing was "
                  f"deleted — read them there. This rotation is automatic at "
                  f"{ROTATE_AT_BYTES} bytes (GOAL_NOTE_ROTATE_BYTES); set "
                  f"GOAL_NOTE_ROTATE=off to disable.")
        reduced = notice + "\n\n" + "\n\n".join(kept)
        if reduced[:1] in ("{", "["):
            return pre
        # CAS: a peer may have appended since our read. Rotating from a stale
        # value would drop their block, which is the one thing worse than an
        # oversize field.
        fresh = read_goal(goal_id, source).get(field)
        if not isinstance(fresh, str) or fresh != pre:
            return pre
        # The re-read above narrows the window; it cannot close it. The write is
        # a separate process, so a peer append landing between that read and the
        # write would be overwritten, and no read taken afterwards could see it:
        # the clobbered store is byte-identical to `reduced` (). Only
        # a compare INSIDE the daemon's write lock is atomic with the write, so
        # the hash of the value we composed from rides along, and a mismatch is
        # refused with nothing written (rc!=0 -> `return pre` below, unless the
        # store shows this rotation landed anyway -> main()'s CAS reports the
        # concurrent modification and a re-run rotates cleanly).
        expect = hashlib.sha256(pre.encode("utf-8")).hexdigest()
        res = _run(bash_cmd(
            SCRIPTS / "aspirations-update-goal.sh",
            "--source", source, "--value-stdin",
            "--override-narrative-replace",
            f"note-history rotation to {sink.name} (g-115-10349); "
            "archive written and read-back-verified before the cut",
            # A rotation is a DELIBERATE large shrink, which is the case the
            # field-shrink guard explicitly carves out. Measured without it:
            # rc=1 field_shrink_blocked at 6% of original against a 25% floor,
            # so the bound could never reach the records that most need it. The
            # guard stays fully armed for every other writer.
            "--override-shrink",
            f"note-history rotation (g-115-10349): the removed blocks are in {sink.name}, "
            "written and read-back-verified BEFORE this cut, and the newest blocks are kept",
            "--expect-sha256", expect,
            goal_id, field,
        ), input=reduced, env=_signed_env())
        if res.returncode != 0:
            # A refusal is not proof that nothing landed (guard-7050). rt_call
            # re-sends the identical request after a stale-daemon recycle or a
            # timeout and keeps only the LAST reply, and the re-sent copy of a
            # write that already landed meets that write and is refused 409. So
            # confirm against the store, keyed on this rotation's own notice.
            try:
                landed = read_goal(goal_id, source).get(field)
            except SystemExit:
                landed = None
            if not (isinstance(landed, str) and notice in landed):
                return pre
            print(f"WARNING: note-history rotation of {goal_id}.{field} landed although "
                  f"the update wrapper exited {res.returncode} (e.g. a refused re-sent copy: "
                  "the transport re-sends after a timeout or a stale-daemon recycle), so "
                  "whether the send that landed was precondition-checked cannot be "
                  "confirmed from here.", file=sys.stderr)
            return landed
        # A daemon predating the precondition ignores the header and still
        # answers 200 (guard-5505). That write is no worse than before the fix,
        # so it stands, but it must not pass silently as a checked one.
        if f"precondition_checked field-sha256={expect}" not in (res.stderr or ""):
            print(f"WARNING: note-history rotation of {goal_id}.{field} was written, but "
                  "its concurrent-append precondition was NOT confirmed by the daemon (a "
                  "build predating g-115-10535 ignores the check and still answers 200; "
                  "restart it: bash core/scripts/mind-api-start.sh --restart). A peer "
                  "append landing in the write window would not have been refused.",
                  file=sys.stderr)
        after = read_goal(goal_id, source).get(field)
        if not isinstance(after, str) or ROTATE_NOTICE_HEAD not in after or kept[-1][:200] not in after:
            return pre  # could not confirm; caller continues against the original
        return after
    except Exception:  # noqa: BLE001
        return pre  # fail-open, always


def compose(pre: str, text: str, marker: str) -> str:
    """PRE + blank line + text + sentinel. Empty PRE yields no leading blank.

    The sentinel line also keeps the result from ever parsing as JSON, and main() relies
    on that (g-115-9103). The update wrapper decodes a value that opens with '{' or '['
    and stores an object when the decode succeeds. The last line here is
    "[appended:<marker>]": its '[' starts a line, so it is structural (a raw newline
    cannot sit inside a JSON string), and the 'a' after it opens no JSON token, so the
    decode always fails and the wrapper keeps the text. Keep the last line non-JSON;
    test_goal_field_append.py section 4b pins it.
    """
    return (pre + "\n\n" if pre else "") + text + "\n" + sentinel_for(marker)


def cas_conflict(pre: str, current) -> "str | None":
    """Describe a concurrent modification, or return None when it is safe to write.

    The compare half of a compare-and-swap. `pre` is the value this process read
    before composing; `current` is a re-read taken immediately before the write.
    Equal means no writer landed in between and the composed value is still
    correct — composing from `pre` is then identical to composing from `current`,
    which is what guard-3020 ("re-read IMMEDIATELY BEFORE composing") requires.

    The two unequal cases are reported apart on purpose: a pure APPEND by a peer
    is the expected race and retrying resolves it, while a REWRITE means the
    record no longer contains what this author read and a retry would land an
    amendment on content nobody reviewed (the guard-1615/anchor hazard).
    """
    if not isinstance(current, str):
        return f"pre-write re-read returned {type(current).__name__}, not text"
    if current == pre:
        return None
    if pre and pre in current:
        return (f"another writer appended {len(current) - len(pre)} chars between this "
                f"script's read and its write (pre={len(pre)} now={len(current)}); "
                "writing the value composed from the stale read would drop their text")
    if not pre:
        return (f"the field was empty at read time and now holds {len(current)} chars — "
                "another writer created it between this script's read and its write")
    return (f"the field changed between this script's read and its write "
            f"(pre={len(pre)} now={len(current)}) and the PRE content is no longer "
            "contained in it — the record was REWRITTEN, not appended to")


def verify_post(pre: str, post, sentinel: str) -> "list[str]":
    """Return the list of verification problems; empty means the write is sound.

    Compares against PRE, never against the composed string — comparing to your
    own construction only proves the write echoed (sig-40).
    """
    problems = []
    if not isinstance(post, str):
        return [f"post value is {type(post).__name__}, not text"]
    if not has_sentinel_line(post, sentinel):
        problems.append("marker sentinel absent from the stored value")
    if pre and pre not in post:
        problems.append("PRE content did NOT survive the write — the field was overwritten")
    if len(post) <= len(pre):
        problems.append(f"length did not grow (pre={len(pre)} post={len(post)})")
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="goal-field-append.py", add_help=True)
    ap.add_argument("--source", choices=("world", "agent"),
                    help="the goal's queue (default world); name it when the id is in both queues")
    ap.add_argument("goal_id")
    ap.add_argument("field")
    ap.add_argument("marker", help="idempotency token; a re-run with the same marker is a no-op")
    ap.add_argument("text", help="the text to append")
    ap.add_argument("--skip-if-present", action="append", default=[], metavar="TOKEN",
                    help="append nothing when EVERY such token is already in the field "
                         "(a reproduction, not news); repeatable")
    args = ap.parse_args(argv)
    named = args.source is not None
    args.source = args.source or "world"
    if any(not t.strip() for t in args.skip_if_present):
        _die(RC_USAGE, "refusing an empty --skip-if-present token: it is in every field")

    refusal = wrapped_marker_refusal(args.marker)
    if refusal:
        _die(RC_USAGE, refusal)

    sentinel = sentinel_for(args.marker)
    text = args.text.strip("\n")
    if not text:
        _die(RC_VALUE_SHAPE, "refusing to append empty text")
    # AN UNFILLED CLOSE-GATE ROW IS REFUSED (). A refused close prints its fix as outcome rows whose
    # angle-bracket parts are blanks. Appended as printed, the next close is refused again and offers the next
    # marker: one Body did that 56 times in 23 minutes. Only outcome_note, the field the gate reads.
    blanks = template_blank_rows(text) if args.field == "outcome_note" else []
    if blanks:
        n, blank = blanks[0]
        more = f" (and {len(blanks) - 1} more row(s) like it)" if len(blanks) > 1 else ""
        _die(RC_VALUE_SHAPE,
             f"the row for OUTCOME {n} still holds the blank '{blank}'{more}, copied from the close "
             "gate's example. The angle-bracket parts are blanks to fill, not values: write the "
             "measured value and its source, or what is missing and the id of a live goal that "
             "carries it. If you cannot, release the goal with --reason-kind progress and say what "
             "is missing. Nothing was written.")
    # A worker Body's NOTE block is signed here, never by the Body (): the
    # line names its sid and this box from its own environment. It ends the block,
    # above the sentinel, so it rotates with the text it signs. Only the two note
    # fields: a description is read as scope, where the line's sid would count as
    # a named entity (why: _body_stamp.py). Any other field, and anyone else's
    # text, is stored exactly as passed. Text whose last line already is this
    # Body's line is left as it is, the way aspirations-update-goal.sh leaves it
    # (): a Body that ends its text with its own line got two.
    #
    # A WORKER'S TEXT IS CLEARED OF THE LINES THIS SCRIPT WRITES, FIRST ().
    # Bodies imitate the stored format. Measured over 8 worker Bodies, 2026-09-27
    # to 2026-10-05: 18 of 93 texts sent here carried a line shaped like a
    # sentinel, 17 of them the sentinel of the very call that sent the text, and
    # one carried this Body's line above its end. A line equal to this call's own
    # sentinel, or to this Body's line anywhere but the end, is dropped: this
    # script writes both, so nothing is lost. Any other boundary-shaped line is
    # refused, because it would cut the block in two. An indented line, or a marker
    # inside a sentence, is not a boundary and is stored. It does not count as a
    # landed write either: the idempotency test below matches only a whole line
    # ().
    signed = stamp_line() if args.field in ("progress_note", "outcome_note") else None
    if signed:
        lines = text.split("\n")
        bad = next((n for n, ln in enumerate(lines, 1)
                    if ln.strip() != sentinel and is_block_boundary(ln)), None)
        if bad:
            _die(RC_VALUE_SHAPE,
                 f"line {bad} of the text reads as a block boundary: it starts with "
                 f"'{SENTINEL_PREFIX}' and its last visible character is ']'. This script "
                 "writes the block's sentinel itself, and a line of that shape inside the "
                 "text would cut the block in two. Remove the line. Nothing was written.")
        lines = [ln for ln in lines if ln.strip() != sentinel]
        last = max((n for n, ln in enumerate(lines) if ln.strip()), default=-1)
        text = "\n".join(ln for n, ln in enumerate(lines)
                         if ln.strip() != signed or n == last).strip("\n")
        if not text:
            _die(RC_VALUE_SHAPE, "refusing to append empty text")
        # rstrip: a blank line the dropped sentinel left below the line must not hide it.
        if text.rstrip().rsplit("\n", 1)[-1].strip() != signed:
            text = f"{text}\n{signed}"

    row = read_goal(args.goal_id, args.source, named)
    pre = row.get(args.field)

    if pre is None:
        pre = ""
    if not isinstance(pre, str):
        _die(RC_FIELD_SHAPE,
             f"field '{args.field}' is a {type(pre).__name__}, not text. This helper appends to "
             "TEXT fields only. A nested write means reconstructing the whole parent subdocument, "
             "and every sibling key you omit is dropped silently at HTTP 200 (guard-2444) — do "
             "that deliberately, by hand, with a PRE/POST sibling-survival assertion.")

    if has_sentinel_line(pre, sentinel):
        out = {"ok": True, "changed": False, "reason": "idempotent: marker already present",
               "goal_id": args.goal_id, "field": args.field, "marker": args.marker,
               "pre_len": len(pre)}
        print(json.dumps(out, indent=2))
        return RC_OK

    # A REPRODUCTION IS NOT NEWS (strategic-scan S2a attach, s2a-attach-stop-condition.md):
    # when every token the caller would add is already in the note, nothing is appended.
    if args.skip_if_present and all(t in pre for t in args.skip_if_present):
        out = {"ok": True, "changed": False,
               "reason": "reproduction: every --skip-if-present token is already in the field",
               "goal_id": args.goal_id, "field": args.field, "marker": args.marker,
               "tokens": args.skip_if_present, "pre_len": len(pre)}
        print(json.dumps(out, indent=2))
        return RC_OK

    # Bound the field BEFORE composing, so the append below runs against the
    # reduced value and verify_post's pre-survival assertions stay exact.
    #
    # KEEP THE PRE-ROTATION LENGTH: this call REBINDS `pre`, so every length the
    # caller is shown below is measured against the REDUCED value. Reporting that
    # as a bare `pre_len` is honest about a base the caller never saw, and it has
    # twice sent an agent hunting for data loss that never happened — a 77 KB
    # "discrepancy" chased against a hand pre-read (bravo), and a full
    # window spent building a recovery directory for 287 KB that was never at
    # risk (alpha, 2026-09-22). Both readers were doing the right thing:
    # the number really did not add up, and nothing in this output explained it.
    pre_unrotated_len = len(pre)
    pre = rotate_oversize(args.goal_id, args.field, args.source, pre)
    pre_rotated_len = len(pre)  # `pre` is rebound again if a peer append forces a recompose

    new = compose(pre, text, args.marker)

    # NO FIRST-CHARACTER CHECK HERE (). The update wrapper JSON-decodes a value
    # that opens with '{' or '[', but compose() ends every value with a non-JSON sentinel
    # line (see its docstring), so the decode always fails and the text is stored as built.
    # The check that stood here refused every note already opening with a bracket and
    # stopped no bad write. verify_post() below checks what was stored.

    # PRE-WRITE RE-READ (the compare half of a compare-and-swap) — .
    # read_goal() above and the write below are two separate subprocess
    # round-trips with NOTHING serializing the span between them. Two concurrent
    # invocations both read PRE, both compose PRE+their-own-text, and the second
    # write clobbers the first — while verify_post() passes for BOTH, because
    # each writer's own sentinel is present, its own PRE survived, and the length
    # grew. Neither ever learns the other's text is gone. The idempotence marker
    # does not cover this (it guards a retry of the SAME marker) and neither does
    # store-field-append's --anchor (it is evaluated against the value read
    # BEFORE the window opens, so both writers see it satisfied).
    #
    # WHY NOT locked_rmw, the goal's remedy (2): it is defined only in
    # mind_api/src/file_locks.py — a per-process threading.Lock plus a file lock
    # taken INSIDE the daemon. This script never opens the store; it shells out
    # to daemon-routed wrappers. No daemon-side lock can span two round-trips
    # this process issues, so remedy (2) is not implementable from here. Closing
    # the span properly needs a compare-and-swap on the field INSIDE the daemon's
    # write lock. That exists -- aspirations-update-goal.sh --expect-sha256
    # (, used by rotate_oversize above) -- and the WRITE below now sends
    # it (): this re-read only narrows the window, the daemon-side
    # compare closes it. Concurrent appends are the sanctioned pattern (every agent
    # appends a recheck line to the owner goal's progress_note), not an edge case.
    #
    # AND class (a) does NOT rescue this. Every target store is merge-protected
    # (core/config/conventions/governed-store-write-classes.md), but a merge
    # handler reconciles LOCAL vs REMOTE divergence — here both writes land
    # locally in sequence, so the handler never sees two versions to reconcile.
    # Even across boxes it would not conserve: both sides carry the SAME key
    # with different values, and _merge_goal's union-backfill only rescues keys
    # one side LACKS. Per that convention's own  section, class (a)
    # answers whether a reconciler runs below the write, never whether it
    # conserves.
    fresh = read_goal(args.goal_id, args.source)
    current = fresh.get(args.field)
    if current is None:
        current = ""
    if isinstance(current, str) and has_sentinel_line(current, sentinel):
        # A concurrent run of THIS marker landed while we were composing. That
        # is the idempotent case, not a conflict — report it and change nothing.
        out = {"ok": True, "changed": False,
               "reason": "idempotent: marker landed concurrently between read and write",
               "goal_id": args.goal_id, "field": args.field, "marker": args.marker,
               "pre_len": len(pre)}
        print(json.dumps(out, indent=2))
        return RC_OK
    conflict = cas_conflict(pre, current)
    if conflict:
        _die(RC_CONCURRENT_MODIFICATION,
             "refusing to write — " + conflict + ". NOTHING WAS WRITTEN and no text was "
             "lost. Re-run the identical command: the fresh read picks up their text and "
             "the marker keeps the retry idempotent (g-115-5638).")

    # WRITE — the value goes on STDIN, never argv (). Passing it
    # positionally bounded the field at the OS command-line limit: Windows
    # CreateProcess caps the COMPOSED total at ~32,767 chars (guard-5634), so once a
    # progress_note crossed that it became permanently unwritable from every Windows
    # box — WinError 206, and no smaller append helps, because the whole value is
    # re-sent on every append. Measured on  at 32,152 chars: a 2.6k and a 4.6k
    # append failed identically.
    # This SUBSUMES the guard-1047 / guard-2460 concern the old positional form managed
    # by ordering — a value beginning with '-' cannot be read as a flag when it is not
    # in argv at all — and sidesteps guard-5633 (Windows argv silently truncates on an
    # embedded double quote), which composed prose can trip at any length.
    # --override-narrative-replace is REQUIRED here, not optional ().
    # That wrapper now REFUSES --value-stdin on progress_note/outcome_note/
    # description, because the same flag name APPENDS on this script and
    # REPLACES there, and the destructive call reads like the appending one.
    # This call IS the appending one: `new` is the composed read-modify-write
    # result, and the CAS conflict check, marker idempotency and post-state
    # verification this script owns have already run. Without the override the
    # refusal fires on its own sanctioned remedy — measured immediately on the
    # first append after the refusal landed, which is how it was caught.
    #
    # The write carries --expect-sha256 of the value the composition was built from
    # (): the daemon compares it to the field's CURRENT text inside its
    # write lock and refuses a mismatch with 409 field_precondition_failed, nothing
    # written. A refusal means a peer appended after our re-read. Re-read, recompose
    # under the SAME marker (idempotent) and retry; after MAX_CAS_WRITES refusals,
    # or when the PRE content is gone (a rewrite, not an append), exit 9.
    refusals = 0
    while True:
        expect = hashlib.sha256(pre.encode("utf-8")).hexdigest()
        res = _run(bash_cmd(
            SCRIPTS / "aspirations-update-goal.sh",
            "--source", args.source, "--value-stdin",
            "--override-narrative-replace",
            "delegated append via goal-field-append.sh (CAS + marker idempotency applied)",
            "--expect-sha256", expect,
            args.goal_id, args.field,
        ), input=new, env=_signed_env())
        if res.returncode == 0 or "field_precondition_failed" not in (
                (res.stdout or "") + (res.stderr or "")):
            break
        refusals += 1
        fresh = read_goal(args.goal_id, args.source)
        current = fresh.get(args.field)
        if current is None:
            current = ""
        if isinstance(current, str) and has_sentinel_line(current, sentinel):
            out = {"ok": True, "changed": False,
                   "reason": "idempotent: marker landed concurrently between read and write",
                   "goal_id": args.goal_id, "field": args.field, "marker": args.marker,
                   "pre_len": len(pre)}
            print(json.dumps(out, indent=2))
            return RC_OK
        appended_only = isinstance(current, str) and (not pre or pre in current)
        if refusals >= MAX_CAS_WRITES or not appended_only:
            why = (cas_conflict(pre, current) or "the daemon refused the compare")
            _die(RC_CONCURRENT_MODIFICATION,
                 f"refusing to write — {why}; the daemon-side compare refused {refusals} "
                 f"write(s) (limit {MAX_CAS_WRITES}). NOTHING WAS WRITTEN and no text was "
                 "lost. Re-run the identical command: the fresh read picks up their text and "
                 "the marker keeps the retry idempotent (g-115-14435).")
        pre = current
        new = compose(pre, text, args.marker)
    if res.returncode == 0 and f"precondition_checked field-sha256={expect}" not in (res.stderr or ""):
        # A daemon predating the precondition ignores the header and still answers
        # 200 (guard-5505): the append stands, but it must not pass as a checked one.
        print(f"WARNING: append to {args.goal_id}.{args.field} was written, but its "
              "concurrent-append precondition was NOT confirmed by the daemon (a build "
              "predating g-115-10535 ignores the check). A peer append landing in the "
              "write window would not have been refused. Restart it: "
              "bash core/scripts/mind-api-start.sh --restart", file=sys.stderr)
    if res.returncode != 0:
        # The wrapper's rc is NOT the store of record (, rb-2648): its
        # OWN output handling can raise (e.g. a JSONDecodeError when the appended
        # text carries a dict/JSON literal) AFTER the field is already written —
        # the measured rc=6 false alarm. Confirm against an independent read
        # before declaring the write failed.
        recovered = None
        try:
            again = read_goal(args.goal_id, args.source)
            val = again.get(args.field)
            if isinstance(val, str) and has_sentinel_line(val, sentinel) and (not pre or pre in val):
                recovered = val
        except SystemExit:
            pass
        if recovered is None:
            _die(RC_WRITE_FAILED,
                 f"write failed (rc={res.returncode}) and an independent store read does not "
                 f"show it landed: {res.stderr.strip()[:400]}. Re-run the identical command — "
                 "the marker keeps the retry idempotent.")
        # Landed despite the wrapper's nonzero rc — verify against the
        # authoritative value the store returned, not the errored echo.
        written = {args.field: recovered}
    else:
        # VERIFY against PRE, never against `new` — comparing to your own
        # construction only proves the write echoed (sig-40).
        try:
            written = _parse_json_tail(res.stdout)
        except Exception as exc:  # noqa: BLE001
            _die(RC_VERIFY_FAILED, f"write returned unparseable output, cannot verify: {exc}")
    post = written.get(args.field)
    problems = verify_post(pre, post, sentinel)
    if problems:
        # The wrapper's stdout ECHO is NOT the store of record (,
        # sig-40, rb-2648, guard-1711): a full-field write can echo a
        # projected/omitted field while the store itself is written correctly —
        # the measured rc=7 "field was overwritten" false positive. Re-verify
        # against an INDEPENDENT fresh read before declaring failure or naming
        # any recovery. A sentinel-absent fresh read is own-cloud lag
        # (guard-1122), NOT a loss; only marker-present-AND-PRE-absent is a real
        # rewrite.
        confirmed_lost = None  # None = confirmation read unavailable
        try:
            again = read_goal(args.goal_id, args.source)
            val = again.get(args.field)
            if isinstance(val, str):
                landed = has_sentinel_line(val, sentinel)
                confirmed_lost = bool(landed and pre and pre not in val)
                if not confirmed_lost and landed:
                    post = val  # store is sound; report its authoritative value
        except SystemExit:
            pass
        if confirmed_lost is None or confirmed_lost:
            detail = ("confirmed against an independent read of the store"
                      if confirmed_lost
                      else "the wrapper echo failed verification and the confirmation read was unavailable")
            _die(RC_VERIFY_FAILED,
                 "write verification FAILED (" + detail + "): " + "; ".join(problems) +
                 ". Re-run the identical command — the marker keeps the retry idempotent. To "
                 "inspect this one field's history use core/scripts/history.py list "
                 "world/aspirations.jsonl; DO NOT run history.py restore — it rewrites the WHOLE "
                 "shared store in place and discards every other Body's writes since the snapshot "
                 "(g-115-8819).")
        # else: the echo was misleading; the authoritative store confirms the write.

    # Independent confirmation read. Under own-cloud a same-second re-read can
    # lag the authoritative store (guard-1122), so a disagreement here is
    # reported as a CONSISTENCY signal — the write response above already
    # proved the content survived, and it came from the same store of record.
    confirm = "agreed"
    try:
        again = read_goal(args.goal_id, args.source)
        val = again.get(args.field) or ""
        if not has_sentinel_line(val, sentinel):
            confirm = "LAGGING: independent re-read does not yet show the marker"
        elif pre and pre not in val:
            confirm = "DISAGREES: independent re-read is missing the PRE content"
    except SystemExit:
        confirm = "unavailable: confirmation re-read could not be performed"

    store = os.environ.get("WORLD_PATH") or str(PROJECT_ROOT / ".mind-data" / "world")
    store_file = f"{store}/aspirations.jsonl" if args.source == "world" else "agents/*/aspirations.jsonl"

    out = {
        "ok": True, "changed": True, "goal_id": args.goal_id, "field": args.field,
        "marker": args.marker, "source": args.source,
        "pre_len": len(pre), "post_len": len(post), "delta": len(post) - len(pre),
        "store": store_file, "confirm_read": confirm,
    }
    #  leg 2: ADVISORY only. A progress_note that NAMES a goal it
    # waits on ('waits on', 'waiting on/for', 'blocked on/by', 'held until') but
    # whose blocked_by never recorded that edge reads READY to the selector, and
    # the stranded-claim sweep then keeps releasing it (rb-12760). Print ONE line
    # naming each unrecorded wait plus the exact command that would encode it.
    # Never refuses, never writes blocked_by: a prose match is fuzzy and freezing
    # a goal on a wrong match is the worse error (the goal's own words). Only the
    # progress_note field; the appended text is the whole signal.
    if args.field == "progress_note":
        _unrecorded = _find_named_waits(text, row.get("blocked_by"), self_id=args.goal_id)[1]
        if _unrecorded:
            print(_wait_advisory_line(args.goal_id, args.source, row.get("blocked_by"),
                                      _unrecorded), file=sys.stderr)
    # Announce the rotation to the CALLER, not only to the field. The notice
    # written into the value is for whoever READS the goal later; this key is for
    # whoever just WROTE it and is about to reconcile lengths. Present only when a
    # rotation actually cut something, so its absence stays meaningful.
    if pre_unrotated_len != pre_rotated_len:
        out["rotated"] = {
            "pre_len_before_rotation": pre_unrotated_len,
            "moved_bytes": pre_unrotated_len - len(pre),
            "archive": str(_sink_path(args.goal_id, args.field)),
            "note": ("pre_len above is measured AFTER this rotation. Nothing was "
                     "deleted — the moved blocks are in `archive`. A large drop "
                     "here is expected, not data loss."),
        }
    print(json.dumps(out, indent=2))
    return RC_OK


if __name__ == "__main__":
    sys.exit(main())
