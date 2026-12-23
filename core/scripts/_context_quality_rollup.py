"""Per-category context-quality rollup for experiential-index.yaml.

reflect-on-outcome used to keep `by_context_quality` by hand: on every full
reflection the model read experiential-index.yaml, bumped counters and a rate,
and wrote the file back. recompute-index rewrites that file from the pipeline
and never carried the section, so every recompute erased it. This module
derives the section from the resolved pipeline records instead, so
`experience-recompute-index.sh` keeps it and the reflection makes one call.

Pure standard library and no `_paths` import: the daemon's recompute_index
(mind_api/src/endpoints/experience_write.py) imports it beside experience.py's
cmd_recompute_index, so both write the same bytes.

Per category, over resolved records that carry a `context_consulted` block:
  total                   records with a context manifest
  reviewed                of those, records already reflected (Step 7.7 ran)
  context_gap_identified  records with at least one context gap
  full_context            reviewed records with no context gap
  helpful / neutral / misleading / irrelevant / pending
                          context_quality.usefulness (missing counts as pending)
  rated                   helpful + neutral + misleading + irrelevant
  helpful_rate            helpful / rated (0.0 when nothing is rated)
  gap_types               context gaps by `type`
  source_helpful          most_valuable_source by layer (the part before ':')
  source_noise            least_valuable_source by layer
"""
from __future__ import annotations

import json

BUCKETS = ("helpful", "neutral", "misleading", "irrelevant")


def _gaps(rec, manifest):
    gaps = manifest.get("context_gaps_identified")
    if not gaps:
        gaps = rec.get("context_gaps_identified")
    return gaps if isinstance(gaps, list) else []


def _layer(source):
    if not isinstance(source, str):
        return None
    source = source.strip()
    if not source or source.lower() == "none":
        return None
    return source.split(":", 1)[0].strip() or None


def rollup(resolved):
    """{category: stats} over records that carry a context_consulted dict."""
    out = {}
    for rec in resolved:
        manifest = rec.get("context_consulted")
        if not isinstance(manifest, dict):
            continue
        cat = rec.get("category", "unknown")
        s = out.setdefault(cat, {
            "total": 0, "reviewed": 0, "context_gap_identified": 0, "full_context": 0,
            "helpful": 0, "neutral": 0, "misleading": 0, "irrelevant": 0, "pending": 0,
            "gap_types": {}, "source_helpful": {}, "source_noise": {},
        })
        s["total"] += 1
        gaps = _gaps(rec, manifest)
        if gaps:
            s["context_gap_identified"] += 1
            for g in gaps:
                t = g.get("type", "unknown") if isinstance(g, dict) else "unknown"
                s["gap_types"][t] = s["gap_types"].get(t, 0) + 1
        if rec.get("reflected"):
            s["reviewed"] += 1
            if not gaps:
                s["full_context"] += 1
        cq = manifest.get("context_quality")
        cq = cq if isinstance(cq, dict) else {}
        use = cq.get("usefulness")
        s[use if use in BUCKETS else "pending"] += 1
        for field, key in (("most_valuable_source", "source_helpful"),
                           ("least_valuable_source", "source_noise")):
            layer = _layer(cq.get(field))
            if layer:
                s[key][layer] = s[key].get(layer, 0) + 1
    for s in out.values():
        s["rated"] = sum(s[b] for b in BUCKETS)
        s["helpful_rate"] = round(s["helpful"] / s["rated"], 3) if s["rated"] else 0.0
    return out


SCALARS = ("total", "reviewed", "context_gap_identified", "full_context", "rated",
           *BUCKETS, "pending", "helpful_rate")
MAPS = ("gap_types", "source_helpful", "source_noise")


def yaml_lines(by_cq):
    """The section in the hand-formatted layout recompute-index writes."""
    lines = ["by_context_quality:"]
    if not by_cq:
        lines.append("  {}")
        return lines
    for cat in sorted(by_cq):
        s = by_cq[cat]
        lines.append(f"  {cat}:")
        for k in SCALARS:
            lines.append(f"    {k}: {s[k]}")
        for k in MAPS:
            lines.append(f"    {k}: {json.dumps(s[k], sort_keys=True, ensure_ascii=False)}")
    return lines
