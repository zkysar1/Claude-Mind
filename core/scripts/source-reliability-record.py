#!/usr/bin/env python3
"""source-reliability-record — hypothesis reflection Steps 4 and 5's counting in one call.

reflect-modes/outcome-hypothesis-2.md Step 5 had the model read
world/sources.yaml, find or create an entry per source, bump total_signals and
correct_signals, recompute reliability, set last_seen, count unanimous,
contested and minority appearances, merge the hypothesis category, and write
the file back by hand: an unlocked read-modify-write of a shared world file.
Step 4 had it count earlier violations of the same root cause to fill in
"Times this cause category has occurred: N".

  source-reliability-record.sh --hypothesis <id> [--source <id>:<right|wrong> ...]
                               [--violation-cause <category>] [--dry-run]

  1. Reads the record (pipeline-read.sh --id). Only CONFIRMED and CORRECTED are
     scored. With `source_validation`, its sources are used and --source is
     ignored: a verdict is "does this source support the hypothesis?" (resolve
     Step 2.5), so YES is right on CONFIRMED, NO is right on CORRECTED, and
     UNCLEAR counts as neither (it is not a signal). Without it (the legacy
     path), the --source pairs name the sources the model used.
  2. Updates world/sources.yaml in ONE locked_modify_yaml cycle, keeping the
     shape it finds (`sources` as a list of {id: ...} rows or a dict keyed by
     id, or a flat dict of entries): creates missing entries, bumps the counters, recomputes reliability,
     sets last_seen, adds the category without duplicates, and on the
     structured path times_in_unanimous, times_in_contested and
     times_was_minority. Sets the top-level last_updated and total_sources.
  3. With --violation-cause (one of the eight root-cause categories), counts the
     earlier "**Root cause category**: <cat>" lines in
     world/knowledge/patterns/violations.md and prints the occurrence number for
     the new entry. It never writes violations.md: the entry's text is the model's.

Prints one summary line, then the JSON. Exits 0, or 2 (nothing written) on bad
arguments, an unreadable or unscoreable record, or an unreadable sources.yaml.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TIMEOUT = 120
CAUSES = ("polling-error", "resolution-ambiguity", "black-swan", "information-lag",
          "overconfidence", "model-error", "crowd-was-right", "timing-error")
SCORED = ("CONFIRMED", "CORRECTED")
COUNTERS = ("total_signals", "correct_signals")


def _run(script, *args):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    p = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=TIMEOUT)
    return p.returncode, p.stdout, p.stderr


def world_dir():
    from _paths import WORLD_DIR
    if not WORLD_DIR:
        raise OSError("the world directory is not configured")
    return Path(WORLD_DIR)


def read_record(hid, run=_run):
    rc, out, err = run("pipeline-read.sh", "--id", hid)
    if rc != 0:
        return None, "pipeline-read rc %d: %s" % (rc, (err or out).strip()[-200:])
    try:
        rec = json.loads(out)
    except ValueError:
        return None, "pipeline-read printed no JSON"
    if not isinstance(rec, dict):
        return None, "pipeline-read printed a %s" % type(rec).__name__
    if rec.get("error"):
        return None, "pipeline-read error: %s" % rec.get("error")
    return rec, None


def parse_pairs(pairs):
    """[(source_id, right_bool)] from 'id:right' / 'id:wrong'; raises ValueError."""
    out = []
    for p in pairs or []:
        sid, sep, verdict = p.rpartition(":")
        verdict = verdict.strip().lower()
        if not sep or not sid.strip() or verdict not in ("right", "wrong"):
            raise ValueError("--source wants <id>:<right|wrong>, got %r" % p)
        out.append((sid.strip(), verdict == "right"))
    return out


def signals(rec, pairs):
    """(rows, agreement, path). rows: [{id, right}] where right is True, False or None (UNCLEAR)."""
    sv = rec.get("source_validation")
    if isinstance(sv, dict) and isinstance(sv.get("sources"), list) and sv["sources"]:
        confirmed = rec.get("outcome") == "CONFIRMED"
        rows = []
        for s in sv["sources"]:
            if not isinstance(s, dict) or not s.get("source_id"):
                continue
            v = str(s.get("verdict") or "").upper()
            right = None if v not in ("YES", "NO") else ((v == "YES") == confirmed)
            rows.append({"id": str(s["source_id"]), "right": right})
        return rows, sv.get("agreement"), "source_validation"
    return [{"id": sid, "right": ok} for sid, ok in pairs], None, "legacy"


def _entries(data):
    """(container, flat). A flat file is a dict of id -> entry with no `sources`
    key, which context-health.py also reads; it is kept flat. Otherwise the
    `sources` list or dict, created as a list when absent."""
    src = data.get("sources")
    if isinstance(src, (list, dict)):
        return src, False
    if src is None and data and all(isinstance(v, dict) for k, v in data.items()
                                    if k not in ("last_updated", "total_sources")):
        return data, True
    data["sources"] = []
    return data["sources"], False


def _find_or_create(src, sid):
    if isinstance(src, dict):
        if not isinstance(src.get(sid), dict):
            src[sid] = {}
            return src[sid], True
        return src[sid], False
    for e in src:
        if isinstance(e, dict) and (e.get("id") or e.get("name")) == sid:
            return e, False
    e = {"id": sid}
    src.append(e)
    return e, True


def _bump(e, key, n=1):
    v = e.get(key)
    e[key] = (v if isinstance(v, int) and not isinstance(v, bool) else 0) + n


def apply(data, rows, agreement, category, today):
    """Mutate the parsed sources.yaml; return the per-source summary."""
    if not isinstance(data, dict):
        raise ValueError("sources.yaml is a %s, not a mapping" % type(data).__name__)
    src, flat = _entries(data)
    done = []
    for r in rows:
        e, created = _find_or_create(src, r["id"])
        if r["right"] is not None:
            _bump(e, "total_signals")
            if r["right"]:
                _bump(e, "correct_signals")
        for k in COUNTERS:
            e.setdefault(k, 0)
        total, correct = e["total_signals"], e["correct_signals"]
        e["reliability"] = round(correct / total, 4) if total else None
        e["last_seen"] = today
        if agreement == "unanimous":
            _bump(e, "times_in_unanimous")
        elif agreement == "contested":
            _bump(e, "times_in_contested")
            if r["right"] is False:
                _bump(e, "times_was_minority")
        if category:
            cats = e.get("categories") if isinstance(e.get("categories"), list) else []
            if category not in cats:
                cats.append(category)
            e["categories"] = cats
        done.append({"id": r["id"], "created": created, "right": r["right"],
                     "correct": correct, "total": total, "reliability": e["reliability"]})
    if not flat:
        data["last_updated"] = today
        data["total_sources"] = len(src)
    return done


def violation_count(path, cause):
    """How many earlier entries name this root cause (0 when the file is missing)."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return 0
    pat = re.compile(r"^\s*-\s*\*\*Root cause category\*\*:\s*`?%s`?\s*$" % re.escape(cause), re.M)
    return len(pat.findall(text))


def record(hid, pairs=(), cause=None, dry_run=False, run=_run, world=None, today=None):
    today = today or date.today().isoformat()
    rec, err = read_record(hid, run)
    if err:
        return 2, {"error": err}
    if rec.get("outcome") not in SCORED:
        return 2, {"error": "outcome %r is not scored (only CONFIRMED or CORRECTED)" % rec.get("outcome")}
    rows, agreement, path = signals(rec, pairs)
    out = {"hypothesis": hid, "outcome": rec["outcome"], "path": path, "agreement": agreement}
    world = Path(world) if world else world_dir()
    sources = world / "sources.yaml"
    if rows:
        import yaml
        if dry_run:
            try:
                data = yaml.safe_load(sources.read_text(encoding="utf-8")) if sources.exists() else {}
                out["sources"] = apply(data or {}, rows, agreement, rec.get("category"), today)
            except (OSError, ValueError, yaml.YAMLError) as exc:
                return 2, {"error": "sources.yaml unreadable: %s" % exc}
            out["dry_run"] = True
        else:
            from _fileops import locked_modify_yaml
            box = {}

            def mod(data):
                box["done"] = apply(data if data is not None else {}, rows, agreement,
                                    rec.get("category"), today)
                return data
            try:
                locked_modify_yaml(sources, mod, initial={"last_updated": None, "total_sources": 0, "sources": []})
            except (OSError, ValueError, yaml.YAMLError) as exc:
                return 2, {"error": "sources.yaml unreadable: %s" % exc}
            out["sources"] = box.get("done", [])
    else:
        out["sources"] = []
    if cause:
        n = violation_count(world / "knowledge" / "patterns" / "violations.md", cause)
        out["violation"] = {"cause": cause, "earlier": n, "occurrence": n + 1}
    return 0, out


def summary(out):
    if "error" in out:
        return "source-reliability-record: %s (nothing written)" % out["error"]
    rows = out.get("sources", [])
    made = sum(1 for r in rows if r["created"])
    parts = ["%s %s/%s=%s" % (r["id"], r["correct"], r["total"], r["reliability"]) for r in rows[:5]]
    line = "sources: %d updated (%s)%s, %d created" % (len(rows) - made, ", ".join(parts) or "none",
                                                     " ..." if len(rows) > 5 else "", made)
    if out.get("agreement"):
        minority = sum(1 for r in rows if r["right"] is False) if out["agreement"] == "contested" else 0
        line += "; agreement=%s, minority=%d" % (out["agreement"], minority)
    if out.get("violation"):
        line += "; violation cause %s: occurrence %d" % (out["violation"]["cause"], out["violation"]["occurrence"])
    return line + (" (dry run)" if out.get("dry_run") else "")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--hypothesis", required=True)
    ap.add_argument("--source", action="append", default=[], metavar="ID:right|wrong")
    ap.add_argument("--violation-cause", choices=CAUSES)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    try:
        pairs = parse_pairs(a.source)
    except ValueError as exc:
        ap.error(str(exc))
    rc, out = record(a.hypothesis, pairs, a.violation_cause, a.dry_run)
    print(summary(out))
    print(json.dumps(out, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
