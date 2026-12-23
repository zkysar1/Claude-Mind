#!/usr/bin/env python3
"""encoding-select.py — /aspirations-consolidate's encoding selection, as code.

Before any tree write, consolidation decides WHICH session observations get
encoded: a dynamic budget, the overflow queue carried from earlier sessions
(boost on re-encounter, decay after three deferrals, drop below the floor),
one ranked competition, top-K, and the overflow queue rewritten with what
lost. Every step is arithmetic over two stores, so it lives here; what each
selected item SAYS and where it goes in the tree stays with the model.

  select [--new-domains N] [--violations N] [--surprise-gt7 N] [--write-overflow]

Reads the encoding queue and the recent_violations slot (`wm-read.sh --json`)
and `<agent>/session/overflow-queue.yaml`, then:

  budget     min(max, max(min, base + violations*violation_weight
             + new_domains*domain_weight + surprise_gt7)) with every number
             from core/config/memory-pipeline.yaml `consolidation_budget`.
             violations defaults to len(recent_violations); surprise_gt7 to the
             queue items whose scores.surprise > 0.7 (the 0-1 scale of a queue
             item, i.e. a surprise rating over 7); new_domains to 0 — pass the
             count of categories first touched this session.
  overflow   an overflow item whose observation matches a queue item's
             (case and whitespace folded) is RE-ENCOUNTERED: current_score
             +0.15, deferred_count reset, and it merges into that queue item
             (it competes at the higher of the two scores, once). Otherwise
             deferred_count >= 3 decays current_score x0.8, and an item under
             the 0.25 floor is dropped.
  compete    queue items, plus overflow items at or above the 0.40 encode
             floor, ranked by replay_priority (the order in
             memory-pipeline.yaml `consolidation.replay_priority_order`; an
             unknown or missing class ranks last), then score, descending.
             The first `budget` are `selected`.
  overflow'  everything not selected with score >= 0.25 (new deferrals
             deferred_count 1, carried items +1), plus carried items under the
             encode floor that did not compete, capped at 20 by score then
             age. With --write-overflow it replaces overflow-queue.yaml
             atomically (an empty result removes nothing and writes []).

Output: one JSON object {budget, budget_inputs, selected, deferred, dropped,
overflow_after, overflow_written, failures}. Each selected item is the stored
item with `_source` (queue|overflow) and `_score`.

Exit: 0 ok; 1 a read or the write failed (`failures` names it); 2 usage.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from _runtime_bash import BASH  # noqa: E402  guard-580

import yaml  # noqa: E402

CONFIG = PROJECT_ROOT / "core" / "config" / "memory-pipeline.yaml"
BOOST = 0.15
DECAY = 0.8
DECAY_AFTER = 3
KEEP_FLOOR = 0.25
ENCODE_FLOOR = 0.40
QUEUE_CAP = 20
SURPRISE_GT7 = 0.7


def _run(name, *argv, stdin=None):
    """Run core/scripts/<name> through bash, from the project root."""
    p = subprocess.run([BASH, (SCRIPTS_DIR / name).as_posix(), *argv], input=stdin,
                       capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _overflow_path():
    from _paths import AGENT_DIR  # bound per call so a test seam can set it
    return Path(AGENT_DIR) / "session" / "overflow-queue.yaml"


def _now():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _key(item):
    return re.sub(r"\s+", " ", str(item.get("observation") or "")).strip().lower()


def load_config(path=CONFIG):
    cfg = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    b = cfg.get("consolidation_budget") or {}
    order = (cfg.get("consolidation") or {}).get("replay_priority_order") or []
    return {"base": int(b.get("base", 10)), "violation_weight": int(b.get("violation_weight", 2)),
            "domain_weight": int(b.get("domain_weight", 3)), "min": int(b.get("min", 5)),
            "max": int(b.get("max", 15)), "order": [str(x) for x in order]}


def compute_budget(cfg, violations, new_domains, surprise_gt7):
    raw = cfg["base"] + violations * cfg["violation_weight"] + new_domains * cfg["domain_weight"] + surprise_gt7
    return min(cfg["max"], max(cfg["min"], raw))


def read_overflow(path):
    """Return (items, error). A missing file is an empty queue, not an error."""
    if not path.exists():
        return [], None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return None, f"overflow queue unreadable: {exc}"
    if data is None:
        return [], None
    if isinstance(data, dict):
        data = data.get("items", data.get("queue"))
    if not isinstance(data, list):
        return None, "overflow queue is neither a list nor a mapping with an items/queue list"
    return [x for x in data if isinstance(x, dict)], None


def write_overflow(path, items):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".overflow-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml.safe_dump(items, f, sort_keys=False, allow_unicode=True)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def select(queue, overflow, cfg, budget, now=None):
    now = now or _now()
    rank = {c: i for i, c in enumerate(cfg["order"])}
    last = len(rank)

    by_key = {}
    for q in queue:
        by_key.setdefault(_key(q), q)

    carried, dropped, matched = [], [], {}
    for o in overflow:
        o = dict(o)
        cur = _num(o.get("current_score", o.get("original_score", o.get("curator_score"))))
        k = _key(o)
        if k and k in by_key:
            o["current_score"] = round(cur + BOOST, 4)
            o["deferred_count"] = 0
            prev = matched.get(k)
            if prev is None or o["current_score"] > prev["current_score"]:
                matched[k] = o
            continue
        if int(_num(o.get("deferred_count"), 0)) >= DECAY_AFTER:
            cur = round(cur * DECAY, 4)
        o["current_score"] = cur
        if cur < KEEP_FLOOR:
            dropped.append(o)
        else:
            carried.append(o)

    candidates = []
    for q in queue:
        c = dict(q)
        score = _num(q.get("encoding_score"))
        m = matched.get(_key(q))
        if m is not None:
            score = max(score, m["current_score"])
            c["_merged_overflow"] = True
        c["_source"], c["_score"] = "queue", score
        candidates.append(c)
    below = []
    for o in carried:
        if o["current_score"] >= ENCODE_FLOOR:
            c = dict(o)
            c["_source"], c["_score"] = "overflow", o["current_score"]
            candidates.append(c)
        else:
            below.append(o)

    candidates.sort(key=lambda c: (rank.get(str(c.get("replay_priority") or ""), last), -c["_score"]))
    selected, deferred = candidates[:budget], candidates[budget:]

    keep = []
    for c in deferred:
        if c["_score"] < KEEP_FLOOR:
            continue
        item = {k: v for k, v in c.items() if not k.startswith("_")}
        if c["_source"] == "queue":
            item.setdefault("original_score", c["_score"])
            item["current_score"] = c["_score"]
            item["deferred_count"] = 1
            item.setdefault("first_seen", now)
            item.setdefault("session_first_seen", now)
            item.setdefault("origin", "consolidation_deferred")
        else:
            item["deferred_count"] = int(_num(item.get("deferred_count"), 0)) + 1
        keep.append(item)
    for o in below:
        o["deferred_count"] = int(_num(o.get("deferred_count"), 0)) + 1
        keep.append(o)
    keep.sort(key=lambda x: (-_num(x.get("current_score")), str(x.get("first_seen") or "")))
    capped = keep[QUEUE_CAP:]
    keep = keep[:QUEUE_CAP]
    return {"selected": selected, "deferred": deferred, "dropped": dropped + capped, "overflow_after": keep}


def main(argv=None):
    ap = argparse.ArgumentParser(description="consolidation encoding selection")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("select")
    s.add_argument("--new-domains", type=int, default=0)
    s.add_argument("--violations", type=int)
    s.add_argument("--surprise-gt7", type=int)
    s.add_argument("--write-overflow", action="store_true")
    a = ap.parse_args(argv)

    failures = []
    rc, out, err = _run("wm-read.sh", "--json")
    wm = {}
    if rc != 0:
        failures.append(f"wm-read.sh --json rc={rc}: {err.strip()[:200]}")
    else:
        try:
            wm = json.loads(out) or {}
        except ValueError as exc:
            failures.append(f"wm-read.sh --json unparseable: {exc}")
    queue = [x for x in (wm.get("encoding_queue") or []) if isinstance(x, dict)]
    slots = wm.get("slots") or {}
    violations = a.violations if a.violations is not None else len(slots.get("recent_violations") or [])
    surprise = a.surprise_gt7 if a.surprise_gt7 is not None else sum(
        1 for q in queue if _num((q.get("scores") or {}).get("surprise")) > SURPRISE_GT7)

    path = _overflow_path()
    overflow, oerr = read_overflow(path)
    if oerr:
        failures.append(oerr)
        overflow = None

    cfg = load_config()
    budget = compute_budget(cfg, violations, a.new_domains, surprise)
    result = select(queue, overflow or [], cfg, budget)

    written = False
    if a.write_overflow:
        if failures:
            failures.append("overflow queue not rewritten: an input could not be read")
        else:
            try:
                write_overflow(path, result["overflow_after"])
                written = True
            except OSError as exc:
                failures.append(f"overflow queue write failed: {exc}")

    print(json.dumps({
        "budget": budget,
        "budget_inputs": {"violations": violations, "new_domains": a.new_domains,
                          "surprise_gt7": surprise, "queue": len(queue),
                          "overflow": len(overflow or [])},
        **result,
        "overflow_written": written,
        "failures": failures,
    }, default=str))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
