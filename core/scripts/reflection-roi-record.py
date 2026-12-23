#!/usr/bin/env python3
"""reflection-roi-record — /reflect --full-cycle Steps 5.7 and 5.8's bookkeeping in one call.

5.7 had the model pipe a {date, modes_invoked, artifacts_produced, roi, session}
row to `meta-yaml.py append`, verify it by counting len(roi_history) +1 (fire
#110 once retried on a failed VERIFICATION and wrote a duplicate row), then trim
the list to the last 20, checking by hand that every evicted entry's date is in
the journal first (archive before delete: a trim is destructive). 5.8 had it
count reflection_quality_log rows per type, by id prefix, and write
reflection_effectiveness_by_type with meta-set.sh. All of it is counting.

  reflection-roi-record.sh --modes-invoked N --artifacts N [--session N] [--note "<n>"]
                           [--keep 20] [--dry-run]

  1. Reads meta/reflection-strategy.yaml and works out which oldest roi_history
     entries the append would push past --keep; journal-read.sh --date <d>
     must show an entry for each one's date, or that entry is KEPT and named
     (kept_unjournaled). Nothing unarchived is deleted.
  2. In ONE locked_modify_yaml cycle (the lock meta-yaml.py append and
     utilization-feedback.py use on this fence-only store): appends the row,
     checks the list grew by exactly one, evicts only the journaled entries
     chosen in step 1 (matched by value, oldest first).
  3. Recomputes reflection_effectiveness_by_type from reflection_quality_log
     (no type field, so the prefix heuristic: ref-2026-* and ref-hyp* are
     hypothesis rows, everything else execution; spark 0/0) and writes it with
     meta-set.sh, as 5.8 did.
--session defaults to aspirations-read.sh --meta's session_count.
Prints `roi: A/M=R appended (len X->Y, evicted E, kept_unjournaled K);
effectiveness: hypothesis e/t, execution e/t`, then the JSON. Always exits 0,
except 2 for bad arguments. What counted as an artifact stays the model's call.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TIMEOUT = 120
FILE = "reflection-strategy.yaml"


def _run(script, *args):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    p = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=TIMEOUT)
    return p.returncode, p.stdout, p.stderr


def strategy_path():
    from _paths import META_DIR
    if not META_DIR:
        raise OSError("the meta directory is not configured")
    return Path(META_DIR) / FILE


def _read_yaml(path):
    import yaml
    return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}


def _modify(path, fn):
    from _fileops import locked_modify_yaml
    locked_modify_yaml(path, fn)


def journaled(d, run):
    """True when journal-read.sh --date d shows at least one entry."""
    rc, out, _err = run("journal-read.sh", "--date", str(d))
    if rc != 0 or not (out or "").strip():
        return False
    try:
        data = json.loads(out)
    except ValueError:
        return False
    if isinstance(data, dict):
        data = data.get("entries") or data.get("results") or ([data] if data.get("date") else [])
    return isinstance(data, list) and len(data) > 0


def effectiveness(log):
    out = {t: {"total": 0, "effective": 0, "rate": 0.0} for t in ("execution", "hypothesis", "spark")}
    for row in log if isinstance(log, list) else []:
        if not isinstance(row, dict):
            continue
        rid = str(row.get("reflection_id") or "")
        t = "hypothesis" if rid.startswith(("ref-2026-", "ref-hyp")) else "execution"
        out[t]["total"] += 1
        if row.get("helpful") is True:
            out[t]["effective"] += 1
    for v in out.values():
        v["rate"] = round(v["effective"] / v["total"], 4) if v["total"] else 0.0
    return out


def default_session(run):
    rc, out, _err = run("aspirations-read.sh", "--meta")
    try:
        return json.loads(out).get("session_count") if rc == 0 else None
    except (ValueError, AttributeError):
        return None


def record(modes, artifacts, session=None, note=None, keep=20, today=None, dry_run=False,
           run=None, path=None, read=None, modify=None):
    run = run or _run
    read = read or _read_yaml
    modify = modify or _modify
    path = path or strategy_path()
    if session is None:
        session = default_session(run)
    roi = round(artifacts / modes, 4) if modes else 0.0
    row = {"date": (today or date.today()).isoformat(), "modes_invoked": modes,
           "artifacts_produced": artifacts, "roi": roi, "session": session}
    if note:
        row["note"] = note
    data = read(path)
    hist = data.get("roi_history") if isinstance(data.get("roi_history"), list) else []
    over = max(0, len(hist) + 1 - keep)
    candidates = hist[:over]
    evict, kept = [], []
    seen = {}
    for e in candidates:
        d = (e or {}).get("date") if isinstance(e, dict) else None
        if d not in seen:
            seen[d] = bool(d) and journaled(d, run)
        (evict if seen[d] else kept).append(e)
    out = {"row": row, "len_before": len(hist), "evicted": len(evict),
           "kept_unjournaled": [e.get("date") if isinstance(e, dict) else e for e in kept]}
    if dry_run:
        out.update(result="dry-run", len_after=len(hist) + 1 - len(evict))
        return out
    box = {}

    def _mut(cur):
        if not isinstance(cur, dict):
            cur = {}
        h = cur.get("roi_history")
        if not isinstance(h, list):
            h = []
        n0 = len(h)
        h.append(row)
        if len(h) != n0 + 1:
            raise RuntimeError("roi_history did not grow by exactly one")
        for e in evict:
            if e in h[:-1]:
                h.remove(e)
        cur["roi_history"] = h
        box.update(n0=n0, n1=len(h))
        return cur

    try:
        modify(path, _mut)
        out.update(result="appended", len_before=box.get("n0"), len_after=box.get("n1"))
    except Exception as e:  # noqa: BLE001 - reported, never raised
        out.update(result="append-failed", error=str(e)[:300])
        return out
    eff = effectiveness(read(path).get("reflection_quality_log"))
    out["effectiveness"] = eff
    rc, _o, err = run("meta-set.sh", FILE, "reflection_effectiveness_by_type", json.dumps(eff))
    out["effectiveness_written"] = rc == 0
    if rc != 0:
        out["effectiveness_error"] = (err or "").strip()[:300]
    return out


def line(res):
    r = res["row"]
    head = f"roi: {r['artifacts_produced']}/{r['modes_invoked']}={r['roi']:.2f} {res['result']}"
    if res["result"] in ("appended", "dry-run"):
        head += (f" (len {res['len_before']}->{res['len_after']}, evicted {res['evicted']}, "
                 f"kept_unjournaled {len(res['kept_unjournaled'])})")
    else:
        head += f" ({res.get('error')})"
    eff = res.get("effectiveness")
    if eff:
        head += "; effectiveness: " + ", ".join(
            f"{t} {eff[t]['effective']}/{eff[t]['total']}" for t in ("hypothesis", "execution"))
        if not res.get("effectiveness_written"):
            head += " (NOT written)"
    return head


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="reflection-roi-record.sh",
        description="Record /reflect --full-cycle's ROI row (append, check, trim to --keep after a journal "
                    "check) and recompute reflection_effectiveness_by_type. One line, then JSON.")
    ap.add_argument("--modes-invoked", type=int, required=True)
    ap.add_argument("--artifacts", type=int, required=True)
    ap.add_argument("--session", type=int)
    ap.add_argument("--note")
    ap.add_argument("--keep", type=int, default=20)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.modes_invoked < 0 or a.artifacts < 0 or a.keep < 1:
        print("reflection-roi-record: counts must be >= 0 and --keep >= 1", file=sys.stderr)
        return 2
    try:
        res = record(a.modes_invoked, a.artifacts, a.session, a.note, a.keep, dry_run=a.dry_run)
    except Exception as e:  # noqa: BLE001 - fail-open: an unreadable store is reported
        res = {"row": {"artifacts_produced": a.artifacts, "modes_invoked": a.modes_invoked,
                       "roi": (a.artifacts / a.modes_invoked) if a.modes_invoked else 0.0},
               "result": "unreadable", "error": str(e)[:300]}
    print(line(res))
    print(json.dumps(res, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
