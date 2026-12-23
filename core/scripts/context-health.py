#!/usr/bin/env python3
"""The boot report's context-health checks, computed once.

/boot Step 5b read the whole tree index, the pattern index and sources.yaml
into the model's context, then had it walk every node, every pattern, every
source and (for temporal validity) every node article by hand. Each check is a
filter over fields, so this script runs them and prints one JSON object; the
model renders the table and decides what to do about each flag.

Checks (each carries `fields_seen`, a positive control: how many records held
the field the check reads, so a zero means "none flagged", not "never looked"):

  stale_knowledge   nodes whose index `last_updated` is more than 14 days old,
                    and the ones among them a CORRECTED hypothesis read
                    (`context_manifest.tree_nodes_read` or
                    `context_consulted.tree_nodes_read` on the pipeline record)
  declining_patterns active pattern signatures with `outcome_stats.total` >= 5
                    and accuracy under 50%. The signature keeps no per-use
                    history, so this is the lifetime rate, not the last 10 uses
  contradictions    nodes with a non-empty `interference_with`
  unreliable_sources sources with reliability under 50% over more than 5 uses
                    (`total_signals`, the counter reflect-on-outcome writes;
                    `times_used` is read where a source has no `total_signals`)
  context_quality   the agent's experiential-index `by_context_quality`
                    roll-up: helpful, misleading and irrelevant counts
  temporal_validity node articles whose front-matter
                    `temporal_validity.last_confirmed` is older than its
                    `staleness_days` (default 7, knowledge-conventions.md)

Node articles are read from the local world directory, as
tree-last-updated-drift-check.py reads them. Every list is capped at 20 with
its full count beside it. A source that cannot be read is named in `errors`
and its checks report nothing, so the flags are a floor. Always exits 0.
"""

import argparse
import json
import re
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

STALE_DAYS = 14
PATTERN_MIN_USES = 5
SOURCE_MIN_USES = 5
LOW_RATE = 0.5
DEFAULT_STALENESS_DAYS = 7
CAP = 20
FM_RE = re.compile(r"\A---\s*\n(.*?)\n---", re.DOTALL)


def default_run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd("core/scripts/" + script, *args)


def _yaml(text):
    import yaml
    return yaml.safe_load(text)


def _to_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and len(value) >= 10:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _capped(rows):
    return {"count": len(rows), "items": rows[:CAP]}


def _rate(value):
    """A 0-1 rate from a 0-1 float or a 0-100 percentage; None if not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value / 100.0 if value > 1 else float(value)


# --- checks (pure) ---------------------------------------------------------

def _node_refs(node_key, node):
    """Every spelling a hypothesis might use to cite this node."""
    refs = {node_key}
    f = node.get("file")
    if isinstance(f, str) and f:
        refs.add(f)
        refs.add(f[len("world/"):] if f.startswith("world/") else "world/" + f)
        refs.add(Path(f).stem)
    return refs


def _cited_nodes(rec):
    out = []
    for field in ("context_manifest", "context_consulted"):
        block = rec.get(field)
        if not isinstance(block, dict):
            continue
        for item in block.get("tree_nodes_read") or []:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, dict):
                for k in ("key", "node", "file", "path"):
                    if isinstance(item.get(k), str):
                        out.append(item[k])
    return out


def stale_knowledge(nodes, corrected, today):
    stale, dated = [], 0
    for key, node in nodes.items():
        if not isinstance(node, dict):
            continue
        d = _to_date(node.get("last_updated"))
        if d is None:
            continue
        dated += 1
        age = (today - d).days
        if age > STALE_DAYS:
            stale.append((age, key, node, d))
    stale.sort(key=lambda t: (-t[0], t[1]))
    with_manifest = 0
    cites = {}
    for rec in corrected:
        refs = _cited_nodes(rec)
        if refs:
            with_manifest += 1
        for r in refs:
            cites.setdefault(r, []).append(rec.get("id"))
    flagged = []
    for age, key, node, d in stale:
        hyps = sorted({h for r in _node_refs(key, node) for h in cites.get(r, []) if h})
        if hyps:
            flagged.append({"node": key, "last_updated": d.isoformat(), "days": age,
                            "corrected_hypotheses": hyps})
    return {
        "stale": _capped([{"node": k, "last_updated": d.isoformat(), "days": a}
                          for a, k, _n, d in stale]),
        "stale_and_corrected": _capped(flagged),
        "fields_seen": {"nodes": len(nodes), "nodes_with_last_updated": dated,
                        "corrected_hypotheses": len(corrected),
                        "corrected_with_tree_nodes_read": with_manifest},
    }


def declining_patterns(signatures):
    rows, with_stats = [], 0
    for s in signatures:
        st = s.get("outcome_stats")
        if not isinstance(st, dict):
            continue
        total = st.get("total")
        if isinstance(total, bool) or not isinstance(total, int):
            continue
        with_stats += 1
        if total < PATTERN_MIN_USES:
            continue
        conf = st.get("confirmed")
        acc = conf / total if isinstance(conf, int) and not isinstance(conf, bool) and total else _rate(st.get("accuracy"))
        if acc is not None and acc < LOW_RATE:
            rows.append({"id": s.get("id"), "confirmed": conf, "total": total,
                         "pct": round(acc * 100, 1)})
    rows.sort(key=lambda r: (r["pct"], str(r["id"])))
    return {"flags": _capped(rows),
            "fields_seen": {"signatures": len(signatures), "with_outcome_stats": with_stats}}


def contradictions(nodes):
    rows, seen = [], 0
    for key, node in sorted(nodes.items()):
        if not isinstance(node, dict) or "interference_with" not in node:
            continue
        seen += 1
        other = node.get("interference_with")
        others = other if isinstance(other, list) else [other] if other else []
        for o in others:
            rows.append({"node": key, "with": o if isinstance(o, str) else json.dumps(o)})
    return {"flags": _capped(rows), "fields_seen": {"nodes_with_interference_with": seen}}


def _source_rows(sources):
    if isinstance(sources, dict) and isinstance(sources.get("sources"), (dict, list)):
        sources = sources["sources"]
    if isinstance(sources, dict):
        return [(k, v) for k, v in sources.items() if isinstance(v, dict)]
    if isinstance(sources, list):
        return [(v.get("id") or v.get("name"), v) for v in sources if isinstance(v, dict)]
    return []


def unreliable_sources(sources):
    rows, rated = [], 0
    pairs = _source_rows(sources)
    for sid, s in pairs:
        uses = s.get("total_signals", s.get("times_used"))
        rel = _rate(s.get("reliability"))
        if rel is None and isinstance(uses, int) and uses and isinstance(s.get("correct_signals"), int):
            rel = s["correct_signals"] / uses
        if rel is None or isinstance(uses, bool) or not isinstance(uses, int):
            continue
        rated += 1
        if rel < LOW_RATE and uses > SOURCE_MIN_USES:
            rows.append({"source": sid, "pct": round(rel * 100, 1), "uses": uses})
    rows.sort(key=lambda r: (r["pct"], str(r["source"])))
    return {"flags": _capped(rows),
            "fields_seen": {"sources": len(pairs), "with_reliability_and_uses": rated}}


def context_quality(index):
    roll = (index or {}).get("by_context_quality") if isinstance(index, dict) else None
    totals = {"total": 0, "helpful": 0, "neutral": 0, "misleading": 0, "irrelevant": 0}
    misleading = []
    cats = 0
    if isinstance(roll, dict):
        for cat, row in sorted(roll.items()):
            if not isinstance(row, dict):
                continue
            cats += 1
            for k in totals:
                v = row.get(k)
                if isinstance(v, int) and not isinstance(v, bool):
                    totals[k] += v
            if isinstance(row.get("misleading"), int) and row["misleading"] > 0:
                misleading.append({"category": cat, "misleading": row["misleading"],
                                   "total": row.get("total")})
    out = dict(totals)
    out["helpful_pct"] = round(totals["helpful"] / totals["total"] * 100, 1) if totals["total"] else None
    out["categories_with_misleading_context"] = _capped(misleading)
    out["fields_seen"] = {"categories": cats}
    return out


def temporal_validity(articles, today):
    """articles: iterable of (node_key, front_matter dict or None, error or None)."""
    rows, read, errors, with_tv = [], 0, 0, 0
    for key, fm, err in articles:
        if err:
            errors += 1
            continue
        read += 1
        tv = fm.get("temporal_validity") if isinstance(fm, dict) else None
        if not isinstance(tv, dict):
            continue
        last = _to_date(tv.get("last_confirmed"))
        if last is None:
            continue
        with_tv += 1
        limit = tv.get("staleness_days")
        if isinstance(limit, bool) or not isinstance(limit, (int, float)) or limit <= 0:
            limit = DEFAULT_STALENESS_DAYS
        days = (today - last).days
        if days > limit:
            rows.append({"node": key, "last_confirmed": last.isoformat(), "days": days,
                         "staleness_days": limit})
    rows.sort(key=lambda r: (-(r["days"] - r["staleness_days"]), r["node"]))
    return {"stale": _capped(rows),
            "fields_seen": {"articles_read": read, "read_errors": errors,
                            "with_temporal_validity": with_tv}}


# --- loading ---------------------------------------------------------------

def read_front_matter(path):
    try:
        raw = Path(path).read_bytes().decode("utf-8")
    except Exception as e:  # noqa: BLE001
        return None, "read_error: %s" % type(e).__name__
    m = FM_RE.match(raw.replace("\r\n", "\n"))
    if not m:
        return {}, None
    try:
        fm = _yaml(m.group(1))
    except Exception:  # noqa: BLE001
        return None, "fm_parse_error"
    return (fm if isinstance(fm, dict) else {}), None


def iter_articles(nodes, world_dir):
    for key, node in sorted(nodes.items()):
        f = node.get("file") if isinstance(node, dict) else None
        if not isinstance(f, str) or not f.endswith(".md"):
            continue
        rel = f[len("world/"):] if f.startswith("world/") else f
        fm, err = read_front_matter(Path(world_dir) / rel)
        yield key, fm, err


def _run_json(run, cmd, label, errors):
    try:
        rc, so, se = run(cmd)
    except Exception as e:  # noqa: BLE001
        errors.append("%s could not run: %s" % (label, e))
        return None
    if rc != 0:
        errors.append("%s rc=%s: %s" % (label, rc, (se or so or "").strip()[:200]))
        return None
    try:
        return json.loads(so or "null")
    except ValueError:
        errors.append("%s: output is not JSON" % label)
        return None


def _read_yaml_file(path, label, errors):
    try:
        return _yaml(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        errors.append("%s: not found" % label)
    except Exception as e:  # noqa: BLE001
        errors.append("%s: %s" % (label, type(e).__name__))
    return None


def corrected_records(run, errors):
    by_id = {}
    for stage in ("resolved", "archived"):
        recs = _run_json(run, _bash("pipeline-read.sh", "--stage", stage),
                         "pipeline " + stage, errors)
        for r in recs if isinstance(recs, list) else []:
            if isinstance(r, dict) and r.get("id") is not None:
                by_id[r["id"]] = r  # archived read second: the archive copy wins
    return [r for r in by_id.values() if r.get("outcome") == "CORRECTED"]


def health(run=default_run, world_dir=None, agent_index=None, today=None):
    today = today or date.today()
    errors = []
    if world_dir is None:
        try:
            from _paths import WORLD_DIR
            world_dir = WORLD_DIR
        except Exception as e:  # noqa: BLE001
            errors.append("world dir could not be resolved: %s" % e)
    if agent_index is None:
        try:
            from _paths import AGENT_NAME, agent_dir
            agent_index = agent_dir(AGENT_NAME) / "experiential-index.yaml" if AGENT_NAME else None
        except Exception:  # noqa: BLE001
            agent_index = None

    nodes = {}
    sources = None
    if world_dir is not None:
        tree = _read_yaml_file(Path(world_dir) / "knowledge" / "tree" / "_tree.yaml",
                               "tree index", errors)
        if isinstance(tree, dict) and isinstance(tree.get("nodes"), dict):
            nodes = tree["nodes"]
        sources = _read_yaml_file(Path(world_dir) / "sources.yaml", "sources.yaml", errors)

    sigs = _run_json(run, _bash("pattern-signatures-read.sh", "--active"),
                     "pattern signatures", errors)
    sigs = [s for s in sigs if isinstance(s, dict)] if isinstance(sigs, list) else []
    index = _read_yaml_file(agent_index, "experiential index", errors) if agent_index else None
    if not agent_index:
        errors.append("experiential index: no agent bound")

    articles = iter_articles(nodes, world_dir) if world_dir is not None else []
    return {
        "today": today.isoformat(),
        "stale_knowledge": stale_knowledge(nodes, corrected_records(run, errors), today),
        "declining_patterns": declining_patterns(sigs),
        "contradictions": contradictions(nodes),
        "unreliable_sources": unreliable_sources(sources),
        "context_quality": context_quality(index),
        "temporal_validity": temporal_validity(articles, today),
        "errors": errors,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.parse_args(argv)
    try:
        out = health()
    except Exception as e:  # noqa: BLE001 - fail-open by contract
        out = {"errors": ["context-health failed: %s" % e]}
    print(json.dumps(out, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
