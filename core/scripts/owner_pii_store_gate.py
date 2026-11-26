#!/usr/bin/env python3
"""owner_pii_store_gate.py -- the store-write owner-address gate (, guard-4061).

WHY IT EXISTS. guard-4061 says the owner's PERSONAL email address may enter a durable record only in shape
(`o***@e***.com`). owner_pii_write_gate.py is chokepoint 1 (Write / Edit / MultiEdit) and states its own
blind spot: a record written through the store scripts is not seen. The measured recurrences came through exactly
that surface: a pipeline outcome_note (2026-08-24), a goal progress_note filled by a shell command substitution
that materialised the address between the author and the writer (2026-09-01), a guardrail action_hint
(2026-09-03). This module is chokepoint 2, at the place every store script's JSONL write ends:
core/scripts/_fileops.py. A guardrail rule, a reasoning-bank title and a pattern-signature name are in their
store's immutable_fields (mind_api/src/store_registry.py), so for them the add is the ONLY control that can work:
a leak found afterwards cannot be repaired by a later write.

The predicate is outbound_data_class's, so every surface agrees what "the owner's address" is: USER_EMAIL (the
environment, then .env.local), in full, case-insensitive, unanchored (test_owner_pii_store_gate.py pins this
module's count to outbound_data_class.scan's). The owner's work/role address and the fleet's own mailboxes are
not matched, as guard-4061 permits them in full. One class, nothing wider.

WHERE IT RUNS. _fileops calls it from the three append primitives (locked_append_jsonl, locked_append_jsonl_many,
locked_append_jsonl_with_allocator) and from _atomic_write_with_fallback for a .jsonl target. That one site is
where locked_write_jsonl, locked_modify_jsonl AND every endpoint-local _atomic_write_jsonl wrapper in mind_api
(aspirations, store, pipeline, pattern signatures, experience) write a whole file, so the daemon routes are
covered without a second copy of the check. A text with no '@' cannot carry an address and costs one substring
test. A store outside GATED_STORES costs a file-name comparison and nothing else.

SCOPE, DECIDED WITH EVIDENCE (g-115-15557; counts only, no text read; 2026-11-24, on a fleet box). GATED_STORES is the
five stores that take AUTHORED free text. On the authoritative copy all five read 0 lines carrying the address
(aspirations 42,613,279 B, pipeline 979,022, guardrails 22,442,290, reasoning-bank 45,229,637,
pattern-signatures 603,502; control: 23, 147, 7,442, 14,560 and 123 lines holding an id), so a refusal there can
only meet a NEW leak, and the author is at the command and can write again. Across this box's 3,326 JSONL files
36 carry it (259 lines), every one a derived or archival store: capture-evictions-archive 55 lines
(entry.observation), board coordination-archive 110 and findings-archive 23 (text), experience and journal
summaries, worker-to-reducer carriers, archived goals, a guardrail rule in the archive. Those stores are written
by MOVERS (body-merge's capture eviction, board rotation, archival, carriers) copying rows that already exist, so
a refusal on them would stop the mover on every pass until someone hand-edits a row the mover did not author: the
fleet-wide write wedge the goal forbids. They are NOT judged. The source of that derived contamination is a
surface this gate does not touch: working-memory capture lanes (wm-append.sh, YAML) are an ungated authoring
surface.

REFUSE, NOT SHAPE. A refused write names the shape form and the author writes again, exactly as the Write/Edit
gate does. Shaping in place was rejected: on a rewrite primitive it would edit occurrences the caller did not
author, which the net-increase rule says must pass untouched, and it would hide the leak from the one party who
can stop making it. A writer with no author to retry is a mover, and movers are outside the scope above.

NET-INCREASE RULE (rewrites, g-306-572). A whole-file write is refused only when its text holds MORE occurrences than the
file it replaces; the file is read only when the new text holds one. A rewrite that keeps or removes an
occurrence passes, so a cleanup is never blocked. An append has no baseline: it adds whatever it carries.

FAIL-OPEN, LOUDLY (guard-142, guard-3737). USER_EMAIL unreadable, a payload that is not text, any error in this
module: the write is ALLOWED and a fail_open firing row is left (at most one per kind per store per minute per
process), so an inert gate cannot pass for a clean one. A scan that finds nothing leaves no row: the cost of a
row per store write is not paid, and the fail_open rows are what show an inert gate. Other rows: block on a
refusal, pass when the address was present and the count did not grow. No row carries the address or any text.
There is no bypass flag; a value that must exist in full is read from the environment at run time, never written.

KNOWN LIMITS, stated so a clean verdict is not over-read: a store outside GATED_STORES is not judged; a write that
reaches a file without _fileops (board_write.py and experience_write.py append through the backend directly, a
heredoc, sed -i) is not seen; a rewrite that removes one occurrence and adds another nets zero and passes; under
own-cloud the baseline is the local mirror; an address that is spelled out, URL-encoded or split across fields is
not matched; PII other than the owner's address is not matched (chokepoint map g-115-6702, this gate g-115-15557).
"""
from __future__ import annotations

import json
import time

import outbound_data_class as odc

GATE_ID = "owner-pii-store-gate"

# The stores judged, by file name (the world queue and each agent's own queue share aspirations.jsonl). A name here
# is a decision with evidence behind it (SCOPE above), not a list to grow by reflex.
GATED_STORES = frozenset({
    "aspirations.jsonl",
    "pipeline.jsonl",
    "guardrails.jsonl",
    "reasoning-bank.jsonl",
    "pattern-signatures.jsonl",
})

_ROW_INTERVAL_S = 60.0      # a pass or fail_open row repeats at most this often per (decision, store, reason)
_CHUNK = 1 << 20            # the baseline read streams the file in chunks this size
_last_row = {}


class OwnerPiiRefused(ValueError):
    """The write was refused: it would ADD the owner's personal address, in full, to a governed store.

    A ValueError like the sibling surrogate refusal, so a caller that already turns a bad payload into an
    error response does the same here; mind_api's request handler maps it to HTTP 400 owner_address_refused."""


def store_name(path):
    return str(path).replace("\\", "/").rsplit("/", 1)[-1]


def in_scope(path):
    """True when a write to `path` is judged: one of the GATED_STORES."""
    return store_name(path) in GATED_STORES


def _owner(user_email=None):
    """The owner's address, or "" when the class cannot be checked here (never raises)."""
    owner = odc.owner_email() if user_email is None else (user_email or "")
    owner = owner.strip()
    return owner if "@" in owner else ""


def _shape(owner):
    """The shape form to name in a refusal. A USER_EMAIL that is not a bare address comes back from
    shape_email unchanged, and printing that would print the address: say how to shape it instead."""
    shaped = odc.shape_email(owner)
    if shaped.strip().lower() == owner.strip().lower():
        return "<first character>***@<first character>***.<final suffix>"
    return shaped


class _Tally:
    """Case-insensitive, non-overlapping count of one needle across a stream of text chunks, with the 1-based
    line of the first hit. Same answer as re.finditer(re.escape(needle), text, re.I) for an ASCII needle."""

    __slots__ = ("needle", "keep", "tail", "count", "lines", "first_line")

    def __init__(self, needle):
        self.needle = needle.lower()
        self.keep = max(len(self.needle) - 1, 0)    # a match can straddle two chunks by at most this many chars
        self.tail = ""
        self.count = 0
        self.lines = 1                              # the line the NEXT chunk starts on
        self.first_line = 0

    def feed(self, chunk):
        tail = self.tail
        if "@" in chunk or "@" in tail:             # every needle holds an '@': a chunk without one is skipped
            window = tail + chunk if tail else chunk
            low = window.lower()
            hits = low.count(self.needle)
            if hits:
                if not self.count:
                    self.first_line = self.lines - tail.count("\n") + window.count("\n", 0, low.find(self.needle))
                self.count += hits
        self.lines += chunk.count("\n")
        if self.keep:
            self.tail = chunk[-self.keep:] if len(chunk) >= self.keep else (tail + chunk)[-self.keep:]


def _count_in_file(path, needle):
    """Occurrences of needle in the file at path as it stands now: 0 for a file that is not there."""
    tally = _Tally(needle)
    try:
        with open(str(path), "r", encoding="utf-8", errors="replace") as fh:
            while True:
                chunk = fh.read(_CHUNK)
                if not chunk:
                    break
                tally.feed(chunk)
    except FileNotFoundError:
        return 0
    return tally.count


def _message(op, path, where, owner):
    """Built by concatenation, never str.format: a template that meets text with a brace in it raises, and a
    raise here is a silent fail-open (guard-3803)."""
    return (GATE_ID + ": REFUSED by the store-write PII gate (guard-4061, g-115-15557) -- this " + op
            + " would ADD the owner's personal address, in full, to " + store_name(path) + " (" + where
            + "). Nothing was written.\n"
            "Write it in shape instead: " + _shape(owner) + "   (the first character of the local part and of "
            "the domain, then ***, then the final suffix). Code that needs the address reads USER_EMAIL from the "
            "environment; it is never written into a record. The owner's work or role address and the fleet's "
            "own mailboxes are not matched. A rewrite that leaves the number of occurrences unchanged, or "
            "removes one, is never refused here.")


def _telemetry(decision, op, path, *, added=0, baseline=0, error=None):
    """One gate-firings row per judgment worth a row. Counts and names only; never raises (guard-3737)."""
    try:
        if decision != "refuse":
            key = (decision, store_name(path), error or "")
            now = time.monotonic()
            last = _last_row.get(key)
            if last is not None and now - last < _ROW_INTERVAL_S:
                return
            _last_row[key] = now
        import _gate_log
        _gate_log.log(
            GATE_ID, {"refuse": "block", "pass": "pass", "unavailable": "fail_open"}[decision],
            caller=op, trigger_matched="owner-email" if decision == "refuse" else None, gate_error=error,
            extra={"store": store_name(path), "op": op, "added": added, "baseline": baseline})
    except Exception:
        pass


def _judge_append(path, records, op, user_email, record):
    """The refusal text for an append, or None. Raises only on this module's own failure."""
    if not in_scope(path):
        return None
    texts = []
    for index, rec in enumerate(records, 1):
        text = json.dumps(rec, ensure_ascii=True)       # the serialisation the store writes
        if "@" in text:
            texts.append((index, rec, text))
    if not texts:
        return None
    owner = _owner(user_email)
    if not owner:
        if record:
            _telemetry("unavailable", op, path, error="user_email_unset: owner-email class not checked")
        return None
    needle = owner.lower()
    added, first = 0, None
    for index, rec, text in texts:
        hits = text.lower().count(needle)
        if hits:
            added += hits
            if first is None:
                first = (index, rec)
    if not added:
        return None
    if record:
        _telemetry("refuse", op, path, added=added, baseline=0)
    index, rec = first
    where = "record " + str(index) + " of " + str(len(records))
    rid = rec.get("id") if isinstance(rec, dict) else None
    if isinstance(rid, str) and rid and "@" not in rid:
        where += ", id " + rid
    return _message(op, path, where, owner)


def check_append(path, records, *, op="append", user_email=None, record=True):
    """Judge records about to be appended to path. Raises OwnerPiiRefused, and NOTHING else: the gate's own
    failure is a fail_open row and the write goes on. user_email=None resolves the owner (environment, then
    .env.local); "" means deliberately none. record=False leaves no firing row."""
    try:
        refusal = _judge_append(path, records, op, user_email, record)
    except Exception as exc:
        if record:
            _telemetry("unavailable", op, path, error=type(exc).__name__)
        return
    if refusal:
        raise OwnerPiiRefused(refusal)


class _ScanHandle:
    """The writable handle a rewrite callback is given: every write goes to the real handle first, then the text
    is tallied. A failure of the tally is kept and never raised, so the write is never harmed by the gate."""

    def __init__(self, inner, owner):
        self._inner = inner
        self.owner = owner
        self.tally = _Tally(owner or "@")       # no owner: only note whether the text held an '@' at all
        self.error = None

    def write(self, text):
        out = self._inner.write(text)
        if self.error is None:
            try:
                self.tally.feed(text)
            except Exception as exc:
                self.error = exc
        return out

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def finish(self, path, op, record):
        """Judge the whole text once it is in (). Raises OwnerPiiRefused, and nothing else."""
        try:
            refusal = self._judge(path, op, record)
        except Exception as exc:
            if record:
                _telemetry("unavailable", op, path, error=type(exc).__name__)
            return
        if refusal:
            raise OwnerPiiRefused(refusal)

    def _judge(self, path, op, record):
        if self.error is not None:
            if record:
                _telemetry("unavailable", op, path, error=type(self.error).__name__)
            return None
        count = self.tally.count
        if not count:
            return None
        if not self.owner:      # the class was NOT checked, and an '@' was there to check
            if record:
                _telemetry("unavailable", op, path, error="user_email_unset: owner-email class not checked")
            return None
        baseline = _count_in_file(path, self.owner)
        if count > baseline:
            if record:
                _telemetry("refuse", op, path, added=count, baseline=baseline)
            return _message(op, path, "line " + str(self.tally.first_line) + " of the text being written",
                            self.owner)
        if record:
            _telemetry("pass", op, path, added=count, baseline=baseline)
        return None


def guard_rewrite(path, write_to_handle, *, op="rewrite", user_email=None, record=True):
    """The callback to hand the backend for a whole-file JSONL write to path. NEVER raises.

    Returns write_to_handle itself when the gate does not apply (a store outside GATED_STORES), so those writes
    pay one file-name comparison. Otherwise it returns a callback that runs write_to_handle against a handle that
    tallies the text as it goes and, once the whole text is in and BEFORE the backend publishes it, raises
    OwnerPiiRefused when the count went up. The backend discards the unpublished text on that raise
    (LocalBackend unlinks its temp file, OwnCloudBackend never reaches the PUT), so the store is untouched.

    The verdict is taken on the FIRST call only. LocalBackend calls the callback a second time, straight onto the
    live file, when its replace retries run out; the first call had already passed, and a raise there would leave
    that file truncated."""
    try:
        if not in_scope(path):
            return write_to_handle
        owner = _owner(user_email)
    except Exception:
        return write_to_handle
    state = {"judged": False}

    def _gated(handle):
        if state["judged"]:
            return write_to_handle(handle)
        state["judged"] = True
        scan = _ScanHandle(handle, owner)
        result = write_to_handle(scan)
        scan.finish(path, op, record)
        return result

    return _gated
