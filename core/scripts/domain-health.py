#!/usr/bin/env python3
"""The boot report's domain health table, computed once.

/boot Step 6c had the model read every leaf under every L1 domain and work out,
by hand, coverage, mean confidence, mean capability score, the weighted health
figure and the most common capability level. All of that is arithmetic over
tree fields. This script does it and prints the Step 6c section; the model
keeps the judgement of what the numbers mean.

The weights, min_data_threshold and competence_mapping come from
core/config/tree.yaml `domain_health`, the one place they live (the skill text
no longer restates them). The L1 domains are the depth-1 nodes that
`tree-read.sh --stats --by-l1` reports; the leaves of each come from
`tree-read.sh --leaves-under <L1>`.

Per domain, a leaf is POPULATED when its article_count is above 0. With fewer
populated leaves than min_data_threshold the row reads "No data". Otherwise:
  coverage   = populated / all leaves
  confidence = mean numeric confidence of populated leaves
  capability = mean competence_mapping score of populated leaves' levels
  health     = w_capability*capability + w_coverage*coverage + w_confidence*confidence
A populated leaf with no numeric confidence, or a capability_level the mapping
does not know, is left out of that mean and counted (missing_confidence,
unknown_level), never scored as 0 silently; a domain where none has a value
scores 0 on that term and says so. The dominant level is the most common
mapped level; a tie goes to the higher level and is marked.

A read that fails is listed under `errors` and its domain reads "unreadable",
so no number is invented. Always exits 0.

Usage: domain-health.sh [--json]
  default: the Step 6c markdown section; --json: one JSON object.
"""

import argparse
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
CONFIG = PROJECT_ROOT / "core" / "config" / "tree.yaml"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

INSUFFICIENT = "Domain health: insufficient data across all domains."


def default_run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd("core/scripts/" + script, *args)


def load_config(path=CONFIG):
    """(config dict, error). The config is required: no built-in fallback, so a
    missing section is reported rather than replaced by numbers from elsewhere."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = (yaml.safe_load(f) or {}).get("domain_health") or {}
    except (OSError, yaml.YAMLError) as e:
        return None, "tree.yaml unreadable: %s" % e
    w = cfg.get("weights") or {}
    cm = cfg.get("competence_mapping") or {}
    missing = [k for k in ("capability", "coverage", "confidence") if k not in w]
    if missing or not cm or "min_data_threshold" not in cfg:
        return None, "tree.yaml domain_health is incomplete (weights %s, competence_mapping %s, min_data_threshold %s)" % (
            "missing " + ",".join(missing) if missing else "ok",
            "ok" if cm else "missing",
            "ok" if "min_data_threshold" in cfg else "missing")
    return {"weights": {k: float(w[k]) for k in ("capability", "coverage", "confidence")},
            "min_data": int(cfg["min_data_threshold"]),
            "competence": {str(k): float(v) for k, v in cm.items()}}, None


def _read_json(run, args, what):
    try:
        rc, so, se = run(_bash("tree-read.sh", *args))
    except Exception as e:  # noqa: BLE001 - fail-open by contract
        return None, "%s could not run: %s" % (what, e)
    if rc != 0:
        return None, "%s rc=%s: %s" % (what, rc, (se or so or "").strip()[:200])
    try:
        return json.loads(so or ""), None
    except ValueError:
        return None, "%s: output is not JSON (%d bytes)" % (what, len(so or ""))


def l1_keys(run):
    data, err = _read_json(run, ["--stats", "--by-l1"], "--stats --by-l1")
    if err:
        return None, err
    by = data.get("by_l1") if isinstance(data, dict) else None
    if not isinstance(by, dict):
        return None, "--stats --by-l1: no by_l1 object in the reply"
    return sorted(k for k in by if k != "_orphan"), None


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def score(key, leaves, cfg):
    comp = cfg["competence"]
    populated = [l for l in leaves if (_num(l.get("article_count")) or 0) > 0]
    row = {"domain": key, "leaves": len(leaves), "populated": len(populated)}
    if len(populated) < cfg["min_data"]:
        row["status"] = "no_data"
        return row
    confs = [_num(l.get("confidence")) for l in populated]
    confs = [c for c in confs if c is not None]
    levels = [l.get("capability_level") for l in populated]
    mapped = [lv for lv in levels if lv in comp]
    coverage = len(populated) / len(leaves)
    confidence = sum(confs) / len(confs) if confs else 0.0
    capability = sum(comp[lv] for lv in mapped) / len(mapped) if mapped else 0.0
    w = cfg["weights"]
    health = w["capability"] * capability + w["coverage"] * coverage + w["confidence"] * confidence
    dominant, tie = None, False
    if mapped:
        counts = Counter(mapped)
        top = max(counts.values())
        best = sorted((lv for lv, n in counts.items() if n == top), key=lambda lv: -comp[lv])
        dominant, tie = best[0], len(best) > 1
    row.update(status="ok", coverage=round(coverage, 4), confidence=round(confidence, 4),
               capability=round(capability, 4), health_pct=round(health * 100),
               dominant=dominant, dominant_tie=tie,
               missing_confidence=len(populated) - len(confs),
               unknown_level=len(populated) - len(mapped))
    return row


def build(run=None, cfg=None):
    run = run or default_run
    out = {"domains": [], "errors": []}
    if cfg is None:
        cfg, err = load_config()
        if err:
            out["errors"].append(err)
            return out
    keys, err = l1_keys(run)
    if err:
        out["errors"].append(err)
        return out
    for key in keys:
        leaves, err = _read_json(run, ["--leaves-under", key], "--leaves-under " + key)
        if err is None and not isinstance(leaves, list):
            err = "--leaves-under %s: expected a list" % key
        if err:
            out["errors"].append(err)
            out["domains"].append({"domain": key, "status": "unreadable"})
            continue
        leaves = [l for l in leaves if isinstance(l, dict)]
        if not leaves:
            out["domains"].append({"domain": key, "status": "no_data", "leaves": 0, "populated": 0})
            continue
        out["domains"].append(score(key, leaves, cfg))
    return out


def render(out):
    lines = ["### Domain Health"]
    rows = out["domains"]
    if not any(r["status"] == "ok" for r in rows):
        lines.append(INSUFFICIENT)
    else:
        lines += ["| Domain | Health | Capability | Coverage | Confidence |",
                  "|--------|--------|-----------|----------|------------|"]
        for r in rows:
            if r["status"] == "ok":
                dom = (r["dominant"] or "—") + (" (tie)" if r["dominant_tie"] else "")
                lines.append("| %s | %d%% | %s | %d/%d | %.2f |" % (
                    r["domain"], r["health_pct"], dom, r["populated"], r["leaves"], r["confidence"]))
            elif r["status"] == "no_data":
                lines.append("| %s | — | No data | %d/%d | — |" % (r["domain"], r["populated"], r["leaves"]))
            else:
                lines.append("| %s | — | unreadable | — | — |" % r["domain"])
        notes = ["%s: %d populated leaves without confidence, %d with an unmapped level" % (
                 r["domain"], r["missing_confidence"], r["unknown_level"])
                 for r in rows if r["status"] == "ok" and (r["missing_confidence"] or r["unknown_level"])]
        lines += ["", "Left out of the means: " + "; ".join(notes)] if notes else []
    if out["errors"]:
        lines += ["", "Errors: " + "; ".join(out["errors"])]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true", help="print one JSON object")
    args = ap.parse_args(argv)
    out = build()
    print(json.dumps(out, ensure_ascii=False) if args.json else render(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
