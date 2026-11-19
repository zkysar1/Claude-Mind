#!/usr/bin/env python3
"""guardrail-recategorize.py -- move guardrails between categories in ONE locked write.

guardrails-update-field.sh changes one record per call, and every call rewrites
and pushes the whole store. A reviewed mapping of dozens or thousands of rules
would therefore cost that many whole-store pushes. This tool applies the mapping
in a single locked read-modify-write instead.

What it writes, per mapped rule, and nothing else:
  category         the new category
  tags             the mapping's add_tags, appended when not already present
  amended_fields   category (and tags, when tags changed) stamped with now

The stamp is the one the per-record writer makes (the daemon's set-field,
amended_fields[<field>] = now, same format as `created`). The cross-box merge
resolves category and tags by that stamp, so a change written here wins over the
unstamped copy another box still holds. Without it the merge falls back to a
byte-order tiebreak and can put the old category back.

The mapping is written against a reading of the store, so each row names the
category the rule had when it was reviewed. The run REFUSES, writing nothing,
when any row cannot be applied as reviewed: an id that is gone or carried by two
records, a rule whose category has changed to something else, or a tags value
that is not a list. The checks run inside the lock, on the records that are
about to be written.

What this tool does NOT do is run the store's record validator, which the
per-record writer runs on every call. The live validator is the daemon's, and a
core script may not import the daemon. A record that validator refuses (an old
record that carries a field the allowlist does not know, for example) is moved
here without complaint, and stays as unwritable for the per-record writer as it
was before. The tests pin the record shape this tool writes against the daemon's
validator. Whether the store holds records the validator refuses is a question
about the data: measure it before a large run.

A rule that is already in its new category is left as it is. The same mapping can
therefore be run again after an interrupted or reverted write: it moves what is
still to move, and writes nothing when nothing is.

After the write the tool reads the store back and compares it with what it read
inside the lock: every rule it moved has the new category, its tags and its
stamps, no other field of those records changed, and every other record is as
it was. A record another writer appended in the meantime is expected.

Mapping file: JSON Lines, one object per rule.
    {"id": "guard-123", "from": "<category it has now>", "to": "<new category>",
     "add_tags": ["optional", "tags"]}
A category is lower-case kebab-case. add_tags is where the old category goes
when its words are worth keeping searchable: the text fallback of retrieval
reads tags, and no new record field is needed (the store's field allowlist is
strict, so a new field would be refused on a box that does not know it). That
fallback needs two distinct query words of five letters or more, so a tag does
not make a short old name findable by itself. A tag
is written as given, so it must already be in the store's tag form (lower-case,
words joined by single hyphens), the form every later write would turn it into.

Review a mapping against everything that reads a category, not against this
store alone. Retrieval matches a rule when the query contains the rule's
category or the category contains the query, and the queries are goal
categories and knowledge-tree keys: a tree node whose key begins with the old
name stops matching once the name changes. A lesson in the reasoning bank
carries the category of the rule filed from the same goal, so a rule renamed
alone no longer shares a category with its lessons. Before the write, count per
rename the lessons under the old and the new name and the live queries that gain
or lose a match. On the first use of this tool that count put 17 of 35 reviewed
renames back (g-115-15274).

Default is a DRY RUN: it reads the store, runs the same checks and prints the
plan. Pass --apply to write, and --ledger <file> to keep one JSON line per
changed rule (id, from, to, tags_added, stamp), which is what a reversal reads.

Usage (source _paths.sh first: on a remote-storage backend the write only
reaches the store when the world path is in the environment):
  source core/scripts/_paths.sh && python3 core/scripts/guardrail-recategorize.py --mapping <file>
  source core/scripts/_paths.sh && python3 core/scripts/guardrail-recategorize.py --mapping <file> --apply --ledger <file>
A rehearsal on a copy (--store <copy> --apply) runs only on the local backend:
  STORAGE_BACKEND=local python3 core/scripts/guardrail-recategorize.py --mapping <file> --store <copy> --apply

Exit codes: 0 planned, applied, or nothing left to move | 1 usage or mapping error |
            2 the store does not match the mapping (nothing written) | 3 write failed |
            4 written, but the read-back differs from what was intended
"""

from __future__ import annotations

import argparse
import collections
import copy
import hashlib
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

ID_RE = re.compile(r"^guard-[0-9]+$")
CATEGORY_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
STAMP_FIELD = "amended_fields"
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%S"
OWN_FIELDS = ("category", "tags", STAMP_FIELD)   # the only fields this tool writes


class MappingError(ValueError):
    """The mapping file itself is wrong. Nothing was read from the store."""


class StoreMismatch(RuntimeError):
    """The store no longer matches what the mapping was written against."""

    def __init__(self, problems):
        super().__init__("%d row(s) do not match the store" % len(problems))
        self.problems = problems


class NothingToMove(Exception):
    """Every rule in the mapping is already in its new category. Nothing is written."""


def _in_tag_form(tag):
    """True when the store's tag rule (lower-case, runs of - _ and space become one -) leaves it as it is."""
    return tag == re.sub(r"[-_ ]+", "-", tag.lower().strip())


def load_mapping(path):
    """Rows of the mapping file, validated. Raises MappingError naming the line."""
    rows, seen = [], {}
    with open(path, "r", encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError as e:
                raise MappingError("line %d is not JSON: %s" % (n, e))
            if not isinstance(row, dict):
                raise MappingError("line %d is not an object" % n)
            gid, old, new = row.get("id"), row.get("from"), row.get("to")
            tags = row.get("add_tags", [])
            if not (isinstance(gid, str) and ID_RE.match(gid)):
                raise MappingError("line %d: id %r is not a guardrail id" % (n, gid))
            if gid in seen:
                raise MappingError("line %d: %s is already on line %d" % (n, gid, seen[gid]))
            if not (isinstance(old, str) and old):
                raise MappingError("line %d: %s has no 'from' category" % (n, gid))
            if not (isinstance(new, str) and CATEGORY_RE.match(new)):
                raise MappingError("line %d: %s 'to' %r is not lower-case kebab-case" % (n, gid, new))
            if new == old:
                raise MappingError("line %d: %s 'to' equals 'from' (%s)" % (n, gid, old))
            if not (isinstance(tags, list) and all(isinstance(t, str) and t.strip() for t in tags)):
                raise MappingError("line %d: %s add_tags must be a list of non-empty strings" % (n, gid))
            odd = [t for t in tags if not _in_tag_form(t)]
            if odd:
                raise MappingError("line %d: %s add_tags %r is not in the store's tag form "
                                   "(lower-case, words joined by single hyphens)" % (n, gid, odd[0]))
            seen[gid] = n
            rows.append({"id": gid, "from": old, "to": new, "add_tags": list(tags)})
    if not rows:
        raise MappingError("the mapping has no rows")
    return rows


def pending_rows(records, mapping):
    """The rows still to apply. A rule that is already in its 'to' category is done."""
    category = {}
    for rec in records:
        category.setdefault(rec.get("id"), rec.get("category"))
    return [row for row in mapping if category.get(row["id"]) != row["to"]]


def changed_record(rec, row, stamp):
    """The record as this row leaves it, and the tags the row adds. The input is not modified."""
    new = copy.deepcopy(rec)
    new["category"] = row["to"]
    stamps = new.get(STAMP_FIELD)
    stamps = dict(stamps) if isinstance(stamps, dict) else {}
    stamps["category"] = stamp
    added = []
    if row["add_tags"]:
        tags = new.get("tags")
        tags = list(tags) if isinstance(tags, list) else []
        added = [t for t in row["add_tags"] if t not in tags]
        if added:
            new["tags"] = tags + added
            stamps["tags"] = stamp
    new[STAMP_FIELD] = {k: stamps[k] for k in sorted(stamps)}
    return new, added


def check(records, mapping, stamp=None):
    """Problems that make the mapping unsafe to apply to these records; [] when none.

    A rule that is already in its 'to' category is not a problem: the run skips it.
    """
    stamp = stamp or datetime.now().strftime(STAMP_FORMAT)
    by_id = {}
    for rec in records:
        by_id.setdefault(rec.get("id"), []).append(rec)
    problems = []
    for row in mapping:
        gid = row["id"]
        hits = by_id.get(gid, [])
        if not hits:
            problems.append("%s: not in the store" % gid)
            continue
        if len(hits) > 1:
            problems.append("%s: %d records carry this id" % (gid, len(hits)))
            continue
        rec = hits[0]
        if rec.get("category") == row["to"]:
            continue
        if rec.get("category") != row["from"]:
            problems.append("%s: category is %r, the mapping expects %r" % (gid, rec.get("category"), row["from"]))
            continue
        tags, stamps = rec.get("tags"), rec.get(STAMP_FIELD)
        if row["add_tags"] and tags is not None and not isinstance(tags, list):
            problems.append("%s: tags is a %s, not a list, so a tag cannot be appended" % (gid, type(tags).__name__))
            continue
        if stamps is not None and not isinstance(stamps, dict):
            problems.append("%s: %s is a %s, not a map" % (gid, STAMP_FIELD, type(stamps).__name__))
    return problems


def apply_mapping(records, mapping, stamp):
    """Apply the mapping to the records in place; return one ledger row per rule it moved.

    Raises StoreMismatch before changing anything when check() finds a problem. A rule that
    is already in its 'to' category is left as it is and gets no ledger row.
    """
    problems = check(records, mapping, stamp)
    if problems:
        raise StoreMismatch(problems)
    by_id = {rec.get("id"): rec for rec in records}
    ledger = []
    for row in pending_rows(records, mapping):
        rec = by_id[row["id"]]
        new, added = changed_record(rec, row, stamp)
        for field in OWN_FIELDS:
            if field in new:
                rec[field] = new[field]
        ledger.append({"id": row["id"], "from": row["from"], "to": row["to"],
                       "tags_added": added, "stamp": stamp})
    return ledger


def _digest(rec, skip=()):
    body = {k: v for k, v in rec.items() if k not in skip}
    text = json.dumps(body, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def snapshot(records, mapping):
    """What a read-back is compared with. Take it before the mapping is applied.

    'others' counts every record the run will not touch, by id and content; 'moved' holds,
    for each rule the run will move, the content of the fields this tool does not write.
    """
    moving = {row["id"] for row in pending_rows(records, mapping)}
    return {
        "others": collections.Counter((rec.get("id"), _digest(rec)) for rec in records
                                      if rec.get("id") not in moving),
        "moved": {rec.get("id"): _digest(rec, skip=OWN_FIELDS) for rec in records
                  if rec.get("id") in moving},
    }


def verify(before, records, ledger):
    """Differences between a read-back and what the run intended; [] when there are none.

    before is snapshot() of the records read inside the lock; records is the read-back. A
    record that is in the read-back and was not in the store before is another writer's append.
    """
    moved = {row["id"]: row for row in ledger}
    others = collections.Counter()
    found = collections.defaultdict(list)
    for rec in records:
        if rec.get("id") in moved:
            found[rec.get("id")].append(rec)
        else:
            others[(rec.get("id"), _digest(rec))] += 1
    problems = []
    for gid in sorted({key[0] for key in (before["others"] - others)}, key=str):
        problems.append("%s: a record this run did not touch is gone or reads differently now" % gid)
    for gid, row in moved.items():
        hits = found.get(gid, [])
        if len(hits) != 1:
            problems.append("%s: %d records carry this id in the read-back" % (gid, len(hits)))
            continue
        rec = hits[0]
        stamps = rec.get(STAMP_FIELD) if isinstance(rec.get(STAMP_FIELD), dict) else {}
        tags = rec.get("tags") if isinstance(rec.get("tags"), list) else []
        if rec.get("category") != row["to"]:
            problems.append("%s: category reads %r, not %r" % (gid, rec.get("category"), row["to"]))
        if stamps.get("category") != row["stamp"]:
            problems.append("%s: the category stamp reads %r, not %r" % (gid, stamps.get("category"), row["stamp"]))
        missing = [t for t in row["tags_added"] if t not in tags]
        if missing:
            problems.append("%s: added tags are missing: %s" % (gid, ", ".join(missing)))
        if row["tags_added"] and stamps.get("tags") != row["stamp"]:
            problems.append("%s: the tags stamp reads %r, not %r" % (gid, stamps.get("tags"), row["stamp"]))
        if _digest(rec, skip=OWN_FIELDS) != before["moved"].get(gid):
            problems.append("%s: a field this tool does not write reads differently now" % gid)
    return problems


def summarize(records, mapping, out=None):
    """Print what the mapping does to the category histogram of these records."""
    out = out or sys.stdout            # looked up at call time, so a redirected stdout is honoured
    todo = pending_rows(records, mapping)
    before = collections.Counter(r.get("category") for r in records)
    after = collections.Counter(before)
    pairs = collections.Counter()
    for row in todo:
        after[row["from"]] -= 1
        after[row["to"]] += 1
        pairs[(row["from"], row["to"])] += 1
    after = +after
    print("records in the store:    %d" % len(records), file=out)
    print("rules to move:           %d" % len(todo), file=out)
    if len(todo) != len(mapping):
        print("already in the new category: %d" % (len(mapping) - len(todo)), file=out)
    print("categories before/after: %d / %d" % (len(before), len(after)), file=out)
    print("largest category before/after: %d / %d"
          % (max(before.values() or [0]), max(after.values() or [0])), file=out)
    for (old, new), n in sorted(pairs.items()):
        print("  %-45s -> %-45s %d" % (old, new, n), file=out)


def _read_jsonl(path):
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def _store_path(arg):
    if arg:
        return Path(arg)
    from _paths import WORLD_DIR
    return WORLD_DIR / "guardrails.jsonl"


def _backend_is_local():
    """True when the storage backend keeps every write on this box."""
    try:
        from storage_backend import LocalBackend, get_backend
        return isinstance(get_backend(), LocalBackend)
    except Exception:
        return True


def _remote_backend_without_world_path():
    """True when a write would be made on a remote backend with no world path in the environment."""
    if _backend_is_local():
        return False
    return not (os.environ.get("MIND_WORLD") or os.environ.get("WORLD_PATH"))


def main(argv=None):
    p = argparse.ArgumentParser(description="Move guardrails between categories in one locked write.",
                                epilog="Default is a dry run. Pass --apply to write.")
    p.add_argument("--mapping", required=True, help="JSON Lines mapping file (id, from, to, add_tags)")
    p.add_argument("--apply", action="store_true", help="write the change (default: dry run)")
    p.add_argument("--ledger", help="with --apply: write one JSON line per changed rule to this new file")
    p.add_argument("--store", help="a guardrail store other than the world's (a copy, for a rehearsal or a test)")
    args = p.parse_args(argv)

    try:
        mapping = load_mapping(args.mapping)
    except (OSError, MappingError) as e:
        print("guardrail-recategorize: mapping error: %s" % e, file=sys.stderr)
        return 1
    if args.ledger and not args.apply:
        print("guardrail-recategorize: --ledger needs --apply", file=sys.stderr)
        return 1
    if args.ledger and os.path.exists(args.ledger):
        print("guardrail-recategorize: ledger %s already exists; a ledger is never overwritten" % args.ledger,
              file=sys.stderr)
        return 1
    store = _store_path(args.store)

    if not args.apply:
        records = _read_jsonl(store)
        summarize(records, mapping)
        problems = check(records, mapping)
        if problems:
            for line in problems[:50]:
                print("MISMATCH %s" % line, file=sys.stderr)
            print("DRY RUN: %d row(s) do not match the store. --apply would refuse." % len(problems),
                  file=sys.stderr)
            return 2
        if not pending_rows(records, mapping):
            print("DRY RUN: every rule in the mapping is already in its new category. --apply would write nothing.")
            return 0
        print("DRY RUN: every row matches the store. Nothing was written. Pass --apply to write.")
        return 0

    if args.store and not _backend_is_local():
        print("guardrail-recategorize: --store with --apply is refused on a remote storage backend, where a copy's "
              "path can resolve to the live store's remote object. Rehearse on a copy with STORAGE_BACKEND=local.",
              file=sys.stderr)
        return 1
    if _remote_backend_without_world_path():
        print("guardrail-recategorize: the storage backend is remote and neither MIND_WORLD nor WORLD_PATH "
              "is set, so the write would stay on this box. Run `source core/scripts/_paths.sh` first.",
              file=sys.stderr)
        return 1

    from _fileops import locked_modify_jsonl
    stamp = datetime.now().strftime(STAMP_FORMAT)
    state = {}

    def _modifier(records):
        before = snapshot(records, mapping)
        ledger = apply_mapping(records, mapping, stamp)
        if not ledger:
            raise NothingToMove()
        state.update(before=before, ledger=ledger, count=len(records))
        return records

    try:
        locked_modify_jsonl(store, _modifier)
    except NothingToMove:
        print("NOTHING TO MOVE: every rule in the mapping is already in its new category. Nothing was written.")
        return 0
    except StoreMismatch as e:
        for line in e.problems[:50]:
            print("MISMATCH %s" % line, file=sys.stderr)
        print("REFUSED: %s. Nothing was written." % e, file=sys.stderr)
        return 2
    except Exception as e:  # lock, storage or serialization failure
        print("guardrail-recategorize: write failed: %s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 3

    ledger = state["ledger"]
    if args.ledger:
        with open(args.ledger, "w", encoding="utf-8", newline="\n") as f:
            for row in ledger:
                f.write(json.dumps(row, ensure_ascii=True) + "\n")
    print("APPLIED: %d rule(s) moved in one write of %d records, stamped %s%s"
          % (len(ledger), state["count"], stamp,
             "; ledger: %s" % args.ledger if args.ledger else ""))

    readback = _read_jsonl(store)
    problems = verify(state["before"], readback, ledger)
    if problems:
        for line in problems[:50]:
            print("DIFFERS %s" % line, file=sys.stderr)
        print("READ-BACK DIFFERS in %d place(s). The write was made; compare the store with the ledger."
              % len(problems), file=sys.stderr)
        return 4
    print("VERIFIED: read back %d records; the %d moved rule(s) carry the new category, tags and stamps, "
          "and every other record is as it was (%d appended by another writer)."
          % (len(readback), len(ledger), len(readback) - state["count"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
