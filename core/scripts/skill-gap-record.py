#!/usr/bin/env python3
"""skill-gap-record.py — register a new skill gap, count a new encounter of one, or find one.

The forge lanes (aspirations-spark forge awareness, encode-session Lane 4.4,
/forge-skill request) each carried the same write protocol for
meta/skill-gaps.yaml as prose: next id from the parsed file, one whole-element
append for a new gap, two per-field dotpaths for an existing one, one retry on
a refusal, and a read-back that is a separate question from the exit code.
This script is that protocol. Whether the procedure IS a new gap or an existing
one stays the caller's judgement: the caller passes `gap_id` for an existing gap
and omits it for a new one.

Input (stdin, one JSON object):

  Lookup:       {"find": "<procedure name + what its steps do>"} — writes nothing;
                prints the 10 nearest gaps of any status, so the identity
                judgement reads those, never the whole registry.
  New gap:      {"procedure_name": str, "type": "utility"|"analytical",
                 "estimated_value": str, "description": str (optional),
                 "encounter": {...}, "reason": str (optional),
                 ...any other gap field to store as given, such as
                 "times_encountered" or "requested_by"}
  Existing gap: {"gap_id": "gap-NNN", "encounter": {...}, "reason": str (optional),
                 "by": int (optional, default 1)}

`by` is how many encounters the one encounter record stands for: experience
mining counts a cluster of N records as N - 1 new encounters of a gap that
already exists (aspirations-consolidate Step 7.5).

The script owns `id` and `status` on a new gap (it refuses input that sets
them), and `times_encountered` defaults to 1. `encounter` becomes the new gap's
encounter_log, or is appended to an existing gap's log.

Output: one JSON line on stdout.

  verdict found        a lookup's matches (procedure_name, description, field)
          registered   new gap written and read back by content
          incremented  existing gap's counter and log written and read back
          unconfirmed  every write exited 0 but the read-back missed it. Do NOT
                       write again: encounter_log is append-only, so a second
                       write succeeds and duplicates (guard-1578).
          failed       a write exited non-zero (stderr carried). present_after_failure
                       says whether a fresh read finds the gap anyway; when it is
                       false, the caller files the Investigate goal.

Exit 0 registered|incremented|unconfirmed, 1 failed, 2 refused input or an
unreadable store (nothing written).

Why each step is what it is: core/config/rationale/forge-gap-write.md.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from _runtime_bash import BASH  # type: ignore  # guard-580: never a bare "bash" argv[0]
from tree_idf import build_index, cosine, query_vector  # type: ignore

PROJECT_ROOT = SCRIPTS_DIR.parent.parent
CONFIG_PATH = PROJECT_ROOT / "core" / "config" / "skill-gaps.yaml"
STORE = "skill-gaps.yaml"
_GAP_ID_RE = re.compile(r"^gap-(\d+)$")
_REFUSALS = ("duplicate_id", "id_mismatch")
# A lookup's output is bounded so one command result holds all of it (about 30k chars).
_FIND_TOP, _NAME_CHARS, _DESC_CHARS = 10, 200, 1500


class _Refused(Exception):
    """Refuse the input or the store before anything is written (exit 2)."""


def _emit(payload, code):
    print(json.dumps(payload, ensure_ascii=False))
    return code


def _run(name, *argv):
    """Run a core/scripts wrapper; return (rc, stdout, stderr)."""
    try:
        cp = subprocess.run(
            [BASH, (SCRIPTS_DIR / name).as_posix(), *argv], capture_output=True,
            text=True, encoding="utf-8", timeout=180, cwd=str(PROJECT_ROOT))
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, "", f"{name}: {type(exc).__name__}"
    return cp.returncode, cp.stdout, cp.stderr


def _gap_types():
    import yaml
    try:
        cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise _Refused(f"config_unreadable: {CONFIG_PATH.name}: {type(exc).__name__}") from None
    types = cfg.get("gap_types")
    if not isinstance(types, dict) or not types:
        raise _Refused("config_unreadable: gap_types missing from core/config/skill-gaps.yaml")
    return set(types)


def _read_gaps():
    """Parse the WHOLE store (a printed capture truncates, guard-7990); return the gaps list."""
    rc, out, err = _run("meta-read.sh", STORE, "--json")
    if rc != 0:
        raise _Refused(f"store_unreadable: meta-read.sh rc={rc}: {err.strip()[:200]}")
    try:
        data = json.loads(out)
    except ValueError:
        raise _Refused(f"store_unparsable: meta-read.sh printed {len(out)} bytes that are not JSON") from None
    gaps = data.get("gaps") if isinstance(data, dict) else None
    if not isinstance(gaps, list):
        raise _Refused("store_malformed: skill-gaps.yaml has no gaps list")
    return gaps


def _next_id(gaps):
    """Max over EVERY id in the list, plus one: never the length (guard-2159)."""
    nums = [int(m.group(1)) for g in gaps if isinstance(g, dict)
            for m in [_GAP_ID_RE.match(str(g.get("id") or ""))] if m]
    return f"gap-{(max(nums) if nums else 0) + 1:03d}"


def cmd_find(text):
    """The nearest existing gaps to a procedure text, by TF-IDF over name and description."""
    rows = [(i, g) for i, g in enumerate(_read_gaps()) if isinstance(g, dict) and g.get("id")]
    index = build_index({g["id"]: {"summary": f"{g.get('procedure_name') or ''} {g.get('description') or ''}"}
                         for _, g in rows})
    query = query_vector(text, index["idf"])
    scored = sorted(((cosine(query, index["vectors"][g["id"]]), i, g) for i, g in rows),
                    key=lambda t: (-t[0], t[1]))
    matches = [{"gap_id": g["id"], "field": f"gaps[{i}]", "status": g.get("status"),
                "type": g.get("type"), "times_encountered": g.get("times_encountered"),
                "source": g.get("source"),
                "score": round(score, 3),
                "procedure_name": str(g.get("procedure_name") or "")[:_NAME_CHARS],
                "description": str(g.get("description") or "")[:_DESC_CHARS]}
               for score, i, g in scored[:_FIND_TOP] if score > 0]
    return _emit({"action": "find", "verdict": "found", "scanned": len(rows),
                  "full_record": f"meta-read.sh {STORE} --field <field>", "matches": matches}, 0)


def _matches(gaps, gap_id):
    return [i for i, g in enumerate(gaps) if isinstance(g, dict) and g.get("id") == gap_id]


def _set(dotpath, value, reason):
    text = str(value) if isinstance(value, int) else json.dumps(
        value, ensure_ascii=False, separators=(",", ":"))
    return _run("meta-set.sh", STORE, dotpath, text, "--reason", reason)


def _registered_by_content(gaps, gap_id, procedure_name):
    """Exactly one gap carries the id, its procedure_name is ours, its type is set.

    Id presence alone passes on a colliding record (guard-2159)."""
    hits = _matches(gaps, gap_id)
    return (len(hits) == 1 and gaps[hits[0]].get("procedure_name") == procedure_name
            and gaps[hits[0]].get("type") is not None)


def _validate_new(req, types):
    if {"id", "status", "encounter_log"} & set(req):
        raise _Refused("bad_input: a new gap's id, status and encounter_log are set here; "
                       "omit them and pass the encounter as `encounter`")
    for field in ("procedure_name", "estimated_value"):
        if not isinstance(req.get(field), str) or not req[field].strip():
            raise _Refused(f"bad_input: {field} is required (non-empty string)")
    if req.get("type") not in types:
        raise _Refused(f"bad_input: type must be one of {sorted(types)} (g-115-3131)")
    tc = req.get("times_encountered", 1)
    if not isinstance(tc, int) or isinstance(tc, bool) or tc < 1:
        raise _Refused("bad_input: times_encountered must be a positive integer")


def cmd_register(req, reason, types):
    _validate_new(req, types)
    fields = {k: v for k, v in req.items() if k not in ("encounter", "reason")}
    attempts = 0
    while True:
        gaps = _read_gaps()
        gap_id = _next_id(gaps)
        record = {"id": gap_id, "status": "registered", "times_encountered": 1,
                  **fields, "encounter_log": [req["encounter"]]}
        attempts += 1
        rc, _out, err = _set(f"gaps[{len(gaps)}]", record, reason)
        if rc != 0 and attempts == 1 and any(r in err for r in _REFUSALS):
            # Nothing was written: the id or the slot is taken, never proof that
            # this gap landed (rb-3044). Recompute both from a fresh parse, once.
            continue
        break
    base = {"action": "register", "gap_id": gap_id, "attempts": attempts}
    if rc != 0:
        try:
            present = _registered_by_content(_read_gaps(), gap_id, req["procedure_name"])
        except _Refused:
            present = False
        return _emit({**base, "verdict": "failed", "stderr": err.strip()[:600],
                      "present_after_failure": present}, 1)
    # rc == 0 IS the write's verdict; the read-back answers a different question ().
    try:
        seen = _registered_by_content(_read_gaps(), gap_id, req["procedure_name"])
    except _Refused:
        seen = False
    return _emit({**base, "verdict": "registered" if seen else "unconfirmed"}, 0)


def cmd_increment(req, reason):
    gap_id = req["gap_id"]
    gaps = _read_gaps()
    hits = _matches(gaps, gap_id)
    if len(hits) != 1:
        raise _Refused(f"bad_input: {len(hits)} gaps carry id {gap_id}; expected exactly one")
    i = hits[0]
    gap = gaps[i]
    prior = gap.get("times_encountered")
    n = (prior if isinstance(prior, int) and not isinstance(prior, bool) else 0) + req.get("by", 1)
    log = gap.get("encounter_log") if isinstance(gap.get("encounter_log"), list) else []
    new_log = [*log, req["encounter"]]
    base = {"action": "increment", "gap_id": gap_id, "index": i, "times_encountered": n}
    for dotpath, value in ((f"gaps[{i}].times_encountered", n), (f"gaps[{i}].encounter_log", new_log)):
        rc, _out, err = _set(dotpath, value, reason)
        if rc != 0:
            return _emit({**base, "verdict": "failed", "failed_field": dotpath.split(".")[-1],
                          "stderr": err.strip()[:600], "present_after_failure": True}, 1)
    try:
        after = _read_gaps()
        hits = _matches(after, gap_id)
        seen = (len(hits) == 1 and after[hits[0]].get("times_encountered") == n
                and (after[hits[0]].get("encounter_log") or [None])[-1] == req["encounter"])
    except _Refused:
        seen = False
    return _emit({**base, "verdict": "incremented" if seen else "unconfirmed"}, 0)


def main(argv=None):
    raw = sys.stdin.read()
    try:
        req = json.loads(raw)
    except ValueError:
        return _emit({"verdict": "refused", "error": "bad_input: stdin is not JSON"}, 2)
    try:
        if not isinstance(req, dict):
            raise _Refused("bad_input: stdin must be one JSON object")
        if "find" in req:
            if set(req) != {"find"} or not isinstance(req["find"], str) or not req["find"].strip():
                raise _Refused('bad_input: a lookup takes only a non-empty "find" string')
            return cmd_find(req["find"])
        if not isinstance(req.get("encounter"), dict) or not req["encounter"]:
            raise _Refused("bad_input: encounter is required (a non-empty object)")
        reason = req.get("reason") or "skill-gap-record"
        if not isinstance(reason, str):
            raise _Refused("bad_input: reason must be a string")
        if "gap_id" in req:
            if set(req) - {"gap_id", "encounter", "reason", "by"}:
                raise _Refused("bad_input: an existing gap takes only gap_id, encounter, reason and by")
            by = req.get("by", 1)
            if not isinstance(by, int) or isinstance(by, bool) or by < 1:
                raise _Refused("bad_input: by must be a positive integer")
            if not _GAP_ID_RE.match(str(req["gap_id"])):
                raise _Refused("bad_input: gap_id must look like gap-NNN")
            return cmd_increment(req, reason)
        return cmd_register(req, reason, _gap_types())
    except _Refused as exc:
        return _emit({"verdict": "refused", "error": str(exc)}, 2)


if __name__ == "__main__":
    sys.exit(main())
