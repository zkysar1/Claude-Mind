#!/usr/bin/env python3
"""replay-batch: draw /replay's batch from the replay-candidate pool, in code.

/replay Step 1 used to hand the model the whole candidate pool and five ranking
rules, all of whose inputs are record fields, plus a proportional draw across
`replay_count`. The fleet then wrote a fresh draw script on most runs
(agents/*/experience/replay-harness/run*/r*_draw.py), and the write-ups list the
draw errors the prose invited: the 7-day skip read as inclusive, routine picks
dropped, the band list changed run to run. This script is that draw, once.

Input: the JSON list `pipeline-read.sh --replay-candidates` prints, on stdin or
from --pool FILE. Output: JSON with each pick, the rule that chose it, and what
was left out and why. Reads only; never writes a store.

THE RULES (replay/SKILL.md Step 1), as fields. THE FIELD IS `surprise`, never the
write-side alias `surprise_level` (pipeline.py normalizes it away at write time;
keying on the alias empties rules 1 and 2 silently).
  rule 2  surprise >= 7                       (high impact; a subset of rule 1, so
                                               it is drawn first)
  rule 1  surprise 5 or 6                     (violations), band 6 then band 5
  rule 3  pattern-signature mismatch          NO RECORD FIELD CARRIES IT, so it is
                                               not ranked; the output says so
  rule 4  type calibration or exploration,    (still learning)
          surprise below 5
  rule 5  `--routine` (default 2) records with surprise below 5, reserved first so
          the extremes cannot crowd them out (prevents overfitting to extremes)

Only CONFIRMED and CORRECTED records are drawn (the scoreable outcomes; the
fleet's own draw scripts filter the same way). Records with no `surprise` are
not drawn. Both are counted under `left_out`.

THE SPACED-REPETITION SKIP is the endpoint's own: a record is left out when
`replay_metadata.next_review_date` is after today, or `last_replayed` is after
today minus REPLAY_WINDOW_DAYS. A record replayed exactly 7 days ago is ELIGIBLE
(the window is exclusive, as in mind_api/src/world/pipeline.py). The endpoint
already applies it; it is applied again here so a stale pool file cannot slip a
record stamped since the read, and because the model read it as inclusive.
`encoded_via_chronic` and `replay_count >= 5` are left out the same way.

THE DRAW WITHIN A BAND. When a band holds no more records than the batch still
needs, all of them are taken. Otherwise the band is STRATIFIED across
`replay_count`, PROPORTIONAL allocation with largest remainders (never equal or
round-robin, which weights strata by count), then a seeded random sample within
each stratum. Never sorted by replay_count: rc and surprise are anti-correlated
in the pool, and a sort in either direction bets on a gradient whose sign has
flipped between measurements (replay/SKILL.md's 2026-08-19 and 2026-09-15
readings, world/readings/replay-instrument-readings.md). Never stratified on
`outcome`, the variable every later rate is computed over.

THE SEED defaults to a hash of today's date and the agent's name, so a rerun on
the same pool gives the same batch and two agents drawing on one day do not draw
the same sample. Rows another agent drew but has not stamped yet can still
collide; Step 4.5's per-record read-back before the stamp stays the guard.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import random
import sys
from datetime import date, timedelta

# Must equal mind_api/src/world/pipeline.py REPLAY_WINDOW_DAYS (a test pins it).
REPLAY_WINDOW_DAYS = 7
REPLAY_COUNT_CAP = 5
SCOREABLE = ("CONFIRMED", "CORRECTED")
LEARNING_TYPES = ("calibration", "exploration")


def _rm(r):
    m = r.get("replay_metadata")
    return m if isinstance(m, dict) else {}


def replay_count(r):
    try:
        return int(_rm(r).get("replay_count") or 0)
    except (TypeError, ValueError):
        return 0


def surprise(r):
    s = r.get("surprise")
    if s is None or isinstance(s, bool):
        return None
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return None


def _day(v):
    if not v:
        return None
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def skip_reason(r, today):
    """Why the record is not drawable, or None. Same order as the endpoint."""
    m = _rm(r)
    if m.get("encoded_via_chronic") is True:
        return "encoded_via_chronic"
    if replay_count(r) >= REPLAY_COUNT_CAP:
        return "replay_count_cap"
    nrd = _day(m.get("next_review_date"))
    if nrd is not None and nrd > today:
        return "next_review_future"
    lr = _day(m.get("last_replayed"))
    if lr is not None and lr > today - timedelta(days=REPLAY_WINDOW_DAYS):
        return "replayed_within_window"
    if r.get("outcome") not in SCOREABLE:
        return "outcome_not_scoreable"
    if surprise(r) is None:
        return "no_surprise"
    return None


def proportional(strata, k):
    """Largest-remainder allocation of k picks across strata sized by count."""
    total = sum(len(v) for v in strata.values())
    quota = {s: k * len(v) / total for s, v in strata.items()}
    alloc = {s: int(q) for s, q in quota.items()}
    left = k - sum(alloc.values())
    for s, _ in sorted(quota.items(), key=lambda kv: (-(kv[1] - int(kv[1])), kv[0]))[:left]:
        alloc[s] += 1
    return alloc


def draw_band(pool, need, rng):
    """Take all of a small band; stratify a large one across replay_count."""
    if need <= 0 or not pool:
        return [], None
    if len(pool) <= need:
        return list(pool), None
    strata = collections.defaultdict(list)
    for r in pool:
        strata[replay_count(r)].append(r)
    alloc = proportional(strata, need)
    chosen = []
    for s in sorted(alloc):
        chosen += rng.sample(strata[s], min(alloc[s], len(strata[s])))
    return chosen, {str(s): {"pool": len(strata[s]), "drawn": alloc[s]} for s in sorted(strata)}


def default_seed(today, agent):
    h = hashlib.sha256(f"{today.isoformat()}:{agent}".encode()).hexdigest()
    return int(h[:12], 16)


def build_batch(rows, n=10, routine=2, today=None, seed=0, category=None):
    today = today or date.today()
    rng = random.Random(seed)
    left_out = collections.Counter()
    elig = []
    for r in rows:
        if not isinstance(r, dict) or r.get("id") is None:
            left_out["not_a_record"] += 1
            continue
        if category and r.get("category") != category:
            left_out["other_category"] += 1
            continue
        why = skip_reason(r, today)
        if why:
            left_out[why] += 1
        else:
            elig.append(r)
    elig.sort(key=lambda r: str(r["id"]))   # input order must not change the draw

    picks, taken, strata_log = [], set(), {}

    def take(rule, chosen, strata):
        for r in chosen:
            picks.append((rule, r))
            taken.add(r["id"])
        if strata:
            strata_log[rule] = strata

    def pool(pred):
        return [r for r in elig if r["id"] not in taken and pred(r)]

    low = pool(lambda r: surprise(r) < 5)
    take("rule5_routine", rng.sample(low, min(routine, len(low), n)), None)
    take("rule2_high_impact", *draw_band(pool(lambda r: surprise(r) >= 7), n - len(picks), rng))
    for band in (6, 5):
        take(f"rule1_violation_s{band}",
             *draw_band(pool(lambda r, b=band: surprise(r) == b), n - len(picks), rng))
    take("rule4_still_learning",
         *draw_band(pool(lambda r: surprise(r) < 5 and r.get("type") in LEARNING_TYPES),
                    n - len(picks), rng))

    by_surprise = collections.Counter(surprise(r) for r in elig)
    return {
        "today": today.isoformat(),
        "seed": seed,
        "n": n,
        "pool": len(rows),
        "eligible": len(elig),
        "eligible_by_surprise": {str(k): by_surprise[k] for k in sorted(by_surprise)},
        "left_out": dict(sorted(left_out.items())),
        "rule3_pattern_mismatch": "not ranked: no record field carries it",
        "strata": strata_log,
        "short_by": max(0, n - len(picks)),
        "picks": [
            {"n": i, "rule": rule, "id": r["id"], "outcome": r.get("outcome"),
             "surprise": surprise(r), "replay_count": replay_count(r),
             "type": r.get("type"), "category": r.get("category")}
            for i, (rule, r) in enumerate(picks, 1)
        ],
    }


def _selftest():
    today = date(2026, 12, 18)
    recent = (today - timedelta(days=6)).isoformat()
    edge = (today - timedelta(days=7)).isoformat()
    rows = [
        {"id": "a", "outcome": "CORRECTED", "surprise": 8},
        {"id": "b", "outcome": "CONFIRMED", "surprise": 6, "replay_metadata": {"last_replayed": edge}},
        {"id": "c", "outcome": "CONFIRMED", "surprise": 6, "replay_metadata": {"last_replayed": recent}},
        {"id": "d", "outcome": "EXPIRED", "surprise": 9},
        {"id": "e", "outcome": "CONFIRMED", "surprise": 2, "type": "calibration"},
        {"id": "f", "outcome": "CONFIRMED", "surprise": 2, "type": "high-conviction"},
        {"id": "g", "outcome": "CONFIRMED", "surprise_level": 9},
    ]
    out = build_batch(rows, n=10, routine=2, today=today, seed=1)
    ids = {p["id"] for p in out["picks"]}
    assert ids == {"a", "b", "e", "f"}, ids
    assert out["left_out"] == {"no_surprise": 1, "outcome_not_scoreable": 1,
                               "replayed_within_window": 1}, out["left_out"]
    print("replay-batch selftest OK")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Draw /replay's batch from the candidate pool.")
    ap.add_argument("--pool", help="pool JSON file (default: stdin)")
    ap.add_argument("--n", type=int, default=10, help="batch size (max_replay_items)")
    ap.add_argument("--routine", type=int, default=2, help="routine picks reserved (rule 5)")
    ap.add_argument("--category", help="draw only this category (/replay --category)")
    ap.add_argument("--seed", type=int, help="default: hash of today and the agent")
    ap.add_argument("--today", help="YYYY-MM-DD (default: today)")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return _selftest()
    today = date.fromisoformat(a.today) if a.today else date.today()
    text = open(a.pool, encoding="utf-8").read() if a.pool else sys.stdin.read()
    if not text.strip():
        print("replay-batch: the pool is empty input -- the candidate read failed or "
              "printed nothing; refusing to report an empty batch", file=sys.stderr)
        return 1
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        print(f"replay-batch: the pool is not JSON ({e}); {len(text)} bytes read", file=sys.stderr)
        return 1
    rows = data if isinstance(data, list) else data.get("candidates", data.get("records"))
    if not isinstance(rows, list):
        print("replay-batch: the pool JSON holds no list of records", file=sys.stderr)
        return 1
    agent = os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT") or ""
    seed = a.seed if a.seed is not None else default_seed(today, agent)
    json.dump(build_batch(rows, a.n, a.routine, today, seed, a.category), sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
