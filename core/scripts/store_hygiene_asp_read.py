#!/usr/bin/env python3
"""Zero-goal reading of active aspirations: zero-goal shells and projection key drift.

Promoted from the g-115-1651 occ-65→93 audit-reports kit (asp.py).

usage: py -3 store_hygiene_asp_read.py <active json>
"""
import json
import sys
from collections import Counter

raw = open(sys.argv[1], encoding="utf-8").read()
doc = json.loads(raw)
print(f"bytes={len(raw)} top-level type={type(doc).__name__}", end="")
if isinstance(doc, dict):
    print(f" keys={sorted(doc.keys())}")
    asps = doc.get("aspirations") or doc.get("active") or next((v for v in doc.values() if isinstance(v, list)), [])
else:
    print()
    asps = doc
print(f"active aspirations={len(asps)}")


def goals_n(a):
    g = a.get("goals")
    if isinstance(g, list):
        return len(g)
    if isinstance(g, int):
        return g
    return None


counts = [(goals_n(a), a.get("id")) for a in asps]
vals = [c for c, _ in counts if c is not None]
print(f"goals per aspiration: min={min(vals)} max={max(vals)} (aspirations with a countable goals field: {len(vals)} of {len(asps)})")
keys = Counter()
for a in asps:
    keys.update(a.keys())
print(f"projection keys ({len(keys)}): {sorted(keys)}")
for k in ("created", "description", "source"):
    n = sum(1 for a in asps if a.get(k) not in (None, "", [], {}))
    print(f"  non-null {k}: {n}/{len(asps)}   `{k} is None` true for {len(asps) - n}")
zero = [a for a in asps if goals_n(a) == 0]
print(f"zero-goal shells={len(zero)}")
for a in zero:
    print("  id:", a.get("id"), "| title:", a.get("title"), "| priority:", a.get("priority"), "| status:", a.get("status"))
    print("     tags:", a.get("tags"), "| origin_signal:", a.get("origin_signal"), "| created_by_agent:", a.get("created_by_agent"),
          "| initial_goal_count:", a.get("initial_goal_count"))
    print("     description:", (a.get("description") or "")[:300].replace("\n", " "))
    print("     motivation:", (a.get("motivation") or "")[:300].replace("\n", " "))