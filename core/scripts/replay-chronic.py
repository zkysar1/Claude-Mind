#!/usr/bin/env python3
"""replay-chronic — the two mechanical parts of /replay Step 3.6 (chronic-CORRECTED nucleation).

Step 3.6 sweeps the FULL replay-candidate pool, not only the replay batch
(g-115-1421), for hypotheses with replay_count >= 3, outcome CORRECTED and no
replay_metadata.encoded_via_chronic flag. For each it decides how to encode the
wrong-prediction shape (credit a covering guardrail, label the lesson, or, with a
size-matched measurement in hand, nucleate one), then marks the record so neither
this step nor Step 1 re-selects it. The judgment stays with the model. Two parts
had been hand-work on every run and are here:

  candidates   The filter. replay_count is stored as a string on some records, so
               it is coerced to int before the comparison; a value that is not an
               integer is reported under `unreadable_replay_count`, never dropped
               silently. Input: `pipeline-read.sh --replay-candidates` (run here,
               or --pool FILE for a saved copy).

  mark ID      The marker. Dotted field names are refused by the pipeline
               update-field endpoint (`dotted_field_rejected`), so the flag goes
               in by the whole-object pattern: read the record, merge
               encoded_via_chronic=true into replay_metadata, write the whole
               object back. The record the write returns is read back, and the
               command fails unless it carries the flag.

Exit: 0 done; 1 refused (no such record, or the flag did not read back); 2 usage;
3 a store read or write failed.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _runtime_bash import bash_cmd  # noqa: E402  # guard-580: never a bare "bash"

CHRONIC_MIN = 3


class StoreError(Exception):
    """A pipeline read or write failed."""


def _run(script, *args, stdin=None):
    try:
        proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120)
    except Exception as e:  # noqa: BLE001
        raise StoreError("%s: %s" % (script, e))
    if proc.returncode != 0:
        raise StoreError("%s rc=%d: %s" % (script, proc.returncode,
                                           (proc.stderr or proc.stdout).strip()[:300]))
    try:
        return json.loads(proc.stdout) if proc.stdout.strip() else None
    except ValueError as e:
        raise StoreError("%s printed no JSON: %s" % (script, e))


def _records(data):
    if isinstance(data, dict):
        for key in ("records", "candidates", "items"):
            if isinstance(data.get(key), list):
                return data[key]
        return [data]
    return data if isinstance(data, list) else []


def select(pool):
    """{candidates: [...], unreadable_replay_count: [...], counts: {...}} for the pool."""
    chosen, unreadable = [], []
    counts = {"pool": 0, "corrected": 0, "already_encoded": 0}
    for r in _records(pool):
        if not isinstance(r, dict):
            continue
        counts["pool"] += 1
        if r.get("outcome") != "CORRECTED":
            continue
        counts["corrected"] += 1
        rm = r.get("replay_metadata") if isinstance(r.get("replay_metadata"), dict) else {}
        if rm.get("encoded_via_chronic") is True:
            counts["already_encoded"] += 1
            continue
        raw = rm.get("replay_count", 0)
        try:
            rc = int(str(raw).strip() or 0)
        except ValueError:
            unreadable.append({"id": r.get("id"), "replay_count": raw})
            continue
        if rc >= CHRONIC_MIN:
            chosen.append({"id": r.get("id"), "category": r.get("category"),
                           "replay_count": rc, "title": r.get("title")})
    chosen.sort(key=lambda c: (-c["replay_count"], str(c["id"])))
    counts["chronic_to_encode"] = len(chosen)
    return {"candidates": chosen, "unreadable_replay_count": unreadable, "counts": counts}


def mark(rec_id, run=None):
    """(rc, result) after merging encoded_via_chronic=true into the record's replay_metadata."""
    run = run or _run
    recs = [r for r in _records(run("pipeline-read.sh", "--id", rec_id))
            if isinstance(r, dict) and r.get("id") == rec_id]
    if not recs:
        return 1, {"id": rec_id, "result": "refused", "why": "no pipeline record with this id"}
    rm = recs[0].get("replay_metadata")
    rm = dict(rm) if isinstance(rm, dict) else {}
    if rm.get("encoded_via_chronic") is True:
        return 0, {"id": rec_id, "result": "already marked"}
    rm["encoded_via_chronic"] = True
    back = run("pipeline-update-field.sh", rec_id, "replay_metadata", "--value-stdin",
               stdin=json.dumps(rm, ensure_ascii=False))
    got = [r for r in _records(back) if isinstance(r, dict)]
    got_rm = got[0].get("replay_metadata") if got else None
    if not (isinstance(got_rm, dict) and got_rm.get("encoded_via_chronic") is True):
        return 1, {"id": rec_id, "result": "refused",
                   "why": "the write returned a record without the flag; read it back by hand"}
    lost = sorted(k for k in rm if k not in got_rm)
    out = {"id": rec_id, "result": "marked"}
    if lost:
        out["keys_missing_after_write"] = lost
    return 0, out


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="replay-chronic.sh",
        description="/replay Step 3.6: list the chronic-CORRECTED candidates to encode, or mark "
                    "one encoded_via_chronic with a whole-object write.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("candidates", help="replay_count >= 3, CORRECTED, not yet encoded")
    c.add_argument("--pool", help="a saved `pipeline-read.sh --replay-candidates` JSON (default: read it now)")
    mk = sub.add_parser("mark", help="set replay_metadata.encoded_via_chronic=true on one record")
    mk.add_argument("id")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "candidates":
            if args.pool:
                try:
                    pool = json.loads(Path(args.pool).read_text(encoding="utf-8"))
                except (OSError, ValueError) as e:
                    print("replay-chronic: cannot read --pool: %s" % e, file=sys.stderr)
                    return 2
            else:
                pool = _run("pipeline-read.sh", "--replay-candidates")
            print(json.dumps(select(pool), indent=1, ensure_ascii=False))
            return 0
        rc, out = mark(args.id)
        print(json.dumps(out, indent=1))
        return rc
    except StoreError as e:
        print(json.dumps({"result": "store error", "why": str(e)}))
        return 3


if __name__ == "__main__":
    sys.exit(main())
