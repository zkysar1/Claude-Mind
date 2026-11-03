#!/usr/bin/env python3
"""evolution_collision_census.py -- read-only census of colliding revision_id families.

g-115-8256. ``merge_evolution_stream`` keys every row by ``revision_id`` and
resolves a same-id pair winner-takes-all (``_merge_evolution_record`` returns
whole record ``a`` or ``b``), so N rows that share one id collapse to ONE at the
next cross-box merge and N-1 contents are destroyed, silently: every survivor
is well-formed. The collapse that destroyed 120 rows of one stream ran ~9 days
before forensics found it, and the only recovery source (.history) turns
metadata-only after 7 days, so the DETECTION deadline is the tighter one.

This module is the detector. It reads each stream's bytes, counts rows PER ID,
and reports every family (an id carried by 2+ rows of DISTINCT content) in
which at least one content has no rescue twin: a row whose
``_collision_rescue_of`` names the id, under a different ``revision_id``, and
whose content (the row minus ``revision_id`` / ``_collision_rescue_of`` /
``_rescue_source``) is equal. A family every content of which has a twin loses
nothing at the merge and stays quiet.

Two traps, both measured (guard-5474; tree node
evolution-stream-union-by-id-collapse), and what keeps this clear of each:

  * An id-SET comparison cannot see a collapse: the survivor keeps the id. So
    the unit here is rows PER ID, and ``shrinkage`` is rows minus distinct merge
    keys -- exactly what ``merge_evolution_stream`` drops.
  * The row count FALLS when a rescue works, so no row-count threshold is a
    valid signal in either direction. Nothing here compares a count to a
    baseline: a family is present or it is not.

The streams are ENUMERATED through ``coordination_merge.merge_handler_for``,
never a hardcoded list or a grep of the handler table: the goal that found this
defect found the canonical list was five streams where its own description said
four, and it is six now.

Exit codes: 0 clean | 1 an unrescued family | 2 blind (no stream was
enumerated, one could not be read, or a line did not parse as a JSON object --
a census that read nothing is not a clean reading, guard-2273).
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Iterable, Optional

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import coordination_merge as cm  # noqa: E402

# What a rescue row changes about a row: stripped before two rows are compared
# as CONTENT, so a twin and its original are equal exactly when the rescue kept
# the content (tree node evolution-stream-union-by-id-collapse).
PROVENANCE_FIELDS = frozenset({"revision_id", "_collision_rescue_of", "_rescue_source"})
EXIT = {"clean": 0, "families": 1, "blind": 2}
_DIFFERING_CAP = 8


def default_roots() -> list:
    """World, meta, and every agent dir: the places a stream file can sit."""
    from _paths import META_DIR, WORLD_DIR, agents_root
    roots = [Path(WORLD_DIR), Path(META_DIR)]
    ar = agents_root()
    if ar.is_dir():
        roots += sorted(p for p in ar.iterdir() if p.is_dir())
    return roots


def stream_paths(roots: Iterable) -> list:
    """Every ``*.jsonl`` directly under a root that the merge dispatcher maps to
    merge_evolution_stream. Asked of the dispatcher per file, so a stream
    registered tomorrow is censused with no change here."""
    found, seen = [], set()
    for root in roots:
        try:
            entries = sorted(Path(root).glob("*.jsonl"))
        except OSError:
            continue
        for p in entries:
            key = str(p)
            if key in seen or not p.is_file():
                continue
            if cm.merge_handler_for(key) is cm.merge_evolution_stream:
                seen.add(key)
                found.append(p)
    return found


def _content_key(rec: dict) -> str:
    return cm._canon({k: v for k, v in rec.items() if k not in PROVENANCE_FIELDS})


def _merge_key(rec: dict):
    """The key merge_evolution_stream files this row under (kept in step with it)."""
    rid = rec.get("revision_id")
    return ("rev", str(rid)) if rid else ("canon", cm._canon(rec))


def _differing(recs: list) -> list:
    """Top-level fields whose value differs across the family's distinct contents:
    the first thing a reader needs to tell a real collision from a lifecycle pair."""
    fields = sorted({k for r in recs for k in r} - PROVENANCE_FIELDS)
    out = [f for f in fields
           if len({cm._canon(r[f]) if f in r else "<absent>" for r in recs}) > 1]
    return out[:_DIFFERING_CAP]


def census_bytes(raw: bytes) -> dict:
    """One stream's reading. Never raises on a malformed line: it counts it."""
    rows, unparseable, non_dict = [], 0, 0
    # splitlines() and strip(), because merge_evolution_stream reads the bytes
    # that way: a census that split lines differently would census another file.
    for line in raw.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            unparseable += 1
            continue
        if isinstance(rec, dict):
            rows.append(rec)
        else:
            non_dict += 1
    keys = [_merge_key(r) for r in rows]
    per_key = Counter(keys)
    family_ids = {k[1] for k, n in per_key.items() if k[0] == "rev" and n > 1}

    members: dict = {}
    twins: dict = {}
    rescue_rows = 0
    for rec, key in zip(rows, keys):
        of = rec.get("_collision_rescue_of")
        if of:
            rescue_rows += 1
        if key[0] == "rev" and key[1] in family_ids:
            members.setdefault(key[1], []).append(rec)
        # A twin that kept the family's own id collapses WITH the family: it is a
        # member, not protection.
        if of and str(of) in family_ids and str(rec.get("revision_id")) != str(of):
            twins.setdefault(str(of), set()).add(_content_key(rec))

    collisions, identical = [], 0
    for fid in sorted(family_ids):
        by_content: dict = {}
        for rec in members[fid]:
            by_content.setdefault(_content_key(rec), rec)
        if len(by_content) < 2:
            identical += 1       # byte-equal copies: the merge drops rows, loses nothing
            continue
        covered = twins.get(fid, set()) & set(by_content)
        unrescued = len(by_content) - len(covered)
        collisions.append({
            "revision_id": fid,
            "rows": len(members[fid]),
            "distinct_contents": len(by_content),
            "rescued_contents": len(covered),
            "unrescued_contents": unrescued,
            "rescued": unrescued == 0,
            "differing_fields": _differing(list(by_content.values())),
        })
    return {
        "lines": len(rows) + unparseable + non_dict,
        "rows": len(rows),
        "unparseable": unparseable,
        "non_dict": non_dict,
        "distinct_keys": len(per_key),
        # Rows the next merge drops whatever their content: rows minus distinct
        # merge keys, the arithmetic merge_evolution_stream itself performs.
        "shrinkage": len(rows) - len(per_key),
        "duplicate_only_families": identical,
        "rescue_rows": rescue_rows,
        "collisions": collisions,
    }


def census_stream(path) -> dict:
    p = Path(path)
    try:
        raw = p.read_bytes()
    except OSError as exc:
        return {"path": str(p), "error": "%s: %s" % (type(exc).__name__, exc)}
    out = census_bytes(raw)
    out["path"] = str(p)
    out["bytes"] = len(raw)
    return out


def census(roots: Optional[Iterable] = None) -> dict:
    """Every stream the dispatcher maps, read once. ``verdict`` is ``families``
    (an unrescued collision), ``blind`` (nothing enumerated, a stream unreadable
    or partly unparseable) or ``clean``; ``families`` wins over ``blind``."""
    paths = stream_paths(default_roots() if roots is None else roots)
    streams = [census_stream(p) for p in paths]
    read = [s for s in streams if "error" not in s]
    unreadable = [s["path"] for s in streams if "error" in s]
    partial = [s["path"] for s in read if s["unparseable"] or s["non_dict"]]
    unrescued = [dict(f, stream=s["path"]) for s in read
                 for f in s["collisions"] if not f["rescued"]]
    if unrescued:
        verdict = "families"
    elif not paths or unreadable or partial:
        verdict = "blind"
    else:
        verdict = "clean"
    return {
        "verdict": verdict,
        "streams_enumerated": len(paths),
        "streams_read": len(read),
        "unreadable": unreadable,
        "partial": partial,
        "rows": sum(s["rows"] for s in read),
        "bytes": sum(s["bytes"] for s in read),
        "shrinkage": sum(s["shrinkage"] for s in read),
        "unrescued_families": unrescued,
        "unrescued_contents": sum(f["unrescued_contents"] for f in unrescued),
        "streams": streams,
    }


def _render(rep: dict) -> str:
    lines = []
    for s in rep["streams"]:
        if "error" in s:
            lines.append("  %s: UNREADABLE (%s)" % (s["path"], s["error"]))
            continue
        lines.append("  %s: rows=%d distinct_keys=%d shrinkage=%d collisions=%d "
                     "rescue_rows=%d unparseable=%d non_dict=%d"
                     % (s["path"], s["rows"], s["distinct_keys"], s["shrinkage"],
                        len(s["collisions"]), s["rescue_rows"], s["unparseable"],
                        s["non_dict"]))
    for f in rep["unrescued_families"]:
        lines.append("  UNRESCUED %s :: %s rows=%d distinct=%d unrescued=%d differs_in=%s"
                     % (f["stream"], f["revision_id"], f["rows"], f["distinct_contents"],
                        f["unrescued_contents"], ",".join(f["differing_fields"]) or "-"))
    lines.append("streams enumerated=%d read=%d | rows=%d bytes=%d | unrescued families=%d "
                 "(contents at risk=%d)"
                 % (rep["streams_enumerated"], rep["streams_read"], rep["rows"],
                    rep["bytes"], len(rep["unrescued_families"]), rep["unrescued_contents"]))
    lines.append("VERDICT: " + {
        "clean": "CLEAN -- every enumerated stream was read and no colliding family lacks a rescue twin",
        "families": "FAMILIES -- the next cross-box merge destroys content in the rows above",
        "blind": "BLIND -- not a clean reading (nothing enumerated, or a stream unreadable/"
                 "partly unparseable: %s)" % (", ".join(rep["unreadable"] + rep["partial"]) or "none"),
    }[rep["verdict"]])
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", action="append", default=None,
                    help="directory to scan (repeatable); default: world, meta, every agent dir")
    ap.add_argument("--json", action="store_true", help="machine-readable report")
    args = ap.parse_args(argv)
    rep = census(args.root)
    print(json.dumps(rep, indent=2) if args.json else _render(rep))
    return EXIT[rep["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
