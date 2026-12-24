#!/usr/bin/env python3
"""strategic_scan_world -- compute the strategic scan's WORLD-SCOPED phases once per
fleet cadence window and let every agent read the result (g-115-10714).

WHY. The scan's cadence stamp (`last_strategic_scan`) is per-agent, but the inputs of
S2a, S2b, S3, S4a and S4b are per-world (the tree index, the node front matter, the
shared aspirations queue, the reasoning-bank utilization). N agents therefore
computed ONE answer N times: 16 ledger rows on 2026-10-25 and 14 on 2026-10-26 (header
grep), each agent hand-writing its own analyzer first. This script is that analyzer,
written once, with the controls the skill text asks for printed on every run, and a
snapshot so the second agent in a window reads the first agent's result instead of
recomputing it.
Design record, classification evidence and the hazards: the rationale file
core/config/rationale/strategic-scan-world-snapshot.md.

SCOPE TABLE (guard-2585: name the scope of the artifact a guard TESTS and the scope
of the effect it PRODUCES -- here both are the shared snapshot):

    phase  reads                                       scope   computed here
    S1     this agent's experience census              agent   no
    S2a    tree index + node front matter              world   yes
    S2b    tree index                                  world   yes
    S3     shared aspirations queue (world only)       world   yes (axes 1, 1b, 2, S3c)
    S3b    this agent's Self                           agent   no
    S4a    tree index                                  world   yes
    S4b    reasoning-bank utilization                  world   yes
    S4.5   silent-gap registry (own script, own dedup) world   no
    S4.6   box-local diary slices                      box     no
    S5     routing + the last_strategic_scan stamp     agent   no (guard-155)

Nothing here gates an agent's per-agent phases or its cadence stamp. An agent that
reads a REUSED snapshot still runs S1, S3b, S4.5, S4.6 and S5, and still writes its
own stamp.

TIME-BOUNDED, NOT A LEASE. A snapshot is an immutable observation with its own
`computed_at`; whether it may be reused is a pure function of its age against
strategic_scan.hours_cadence (read at run time) and of the thresholds it was
computed with. There is no holder, no goal id and no origin_signal anywhere in the
decision, so nothing can suppress a later scan after the window closes -- the
hazard the detector-dedup-lease-without-release tree node records. Staleness is read
from `computed_at` inside the file, never from mtime (guard-1871).

WRITES. The snapshot is a shared whole-file JSON written by at most one agent per
window. A race can still put two writes on one object, so the file has a merge
handler (coordination_merge.merge_strategic_scan_world_snapshot, newest computed_at
wins) and the writer uses _fileops.locked_modify_json, whose cycle refreshes the
store before it reads. Inside that cycle a snapshot a peer landed while we computed
is KEPT when it is not older than ours: the winner is the newest, on every box.

CONTROLS. A snapshot is published only when every control passed. A control failure
exits 2 with the failed names and publishes nothing: a confident wrong number in a
shared artifact is worse than N honest recomputations (the S2a detector has read a
confident zero by three independent mechanisms, per its own skill text).

POPULATION. S3 reads the WORLD queue only (`aspirations-read.sh --active-compact`).
The per-agent compact adds each agent's private queue to `n`, which made the figure
a function of who asked (skill S3 method rule 1; rb-12853). The world figure is the
one every box computes identically, so `n` here is not comparable with older rows
that include a private queue.

RECORDING (`ensure --record`). The model used to copy the printed LEDGER BLOCK or LEDGER
LINE into world/readings/strategic-scan-readings.md and type the S3c figures into the
portfolio_health_signal slot. `--record` does both after printing the report: it appends
the same text, under the same dated heading, to the ledger in the folder the snapshot
uses (refresh, read, append, atomic write, under the file's lock and the conflict retry,
then a read-back), and writes the slot through verified-wm-set.sh when S3c fires. An
entry whose heading line is already in the ledger is not appended again: the merge
handler refuses two entries with one opener, and a second run inside one ten-minute
bucket is the same pass. A missing ledger is never created. Nothing is recorded on exit
2 or 3, or for a --no-publish preview. Why: the rationale file, "Why --record".

EXIT CODES. 0 REUSED or COMPUTED (and, with --record, everything recorded), or HELD: in a
Mind with a body `ensure` reads and writes nothing (HELD_WITH_A_BODY). 1 `status`: no
valid snapshot. 2 a control failed or an input could not be read -- nothing was
published; run the phase bodies in the skill by hand and say so in the ledger row. 3
setup (world directory missing). 4 `--record` only: the report stands, but the ledger
entry or the slot write named on stderr did not land; do that one by hand.
"""
from __future__ import annotations

import argparse
import collections
import dataclasses
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import _paths  # noqa: E402
import body_manners  # noqa: E402  (body_present: is this a Mind with a body)

SCHEMA = 1
SNAPSHOT_RELPATH = ("readings", "strategic-scan-world-snapshot.json")
LEDGER_RELPATH = ("readings", "strategic-scan-readings.md")
S3C_SLOT = "portfolio_health_signal"
EXIT_NOT_RECORDED = 4
# A peer's clock may run ahead by seconds; a snapshot dated further ahead than this
# cannot be told from a corrupt stamp, so it is not reusable.
SKEW_TOLERANCE_HOURS = 5.0 / 60.0
# Thresholds that change what the snapshot MEANS. hours_cadence only changes when it
# expires, so it is deliberately absent: a window edit must not orphan a good result.
MEANING_KEYS = ("knowledge_staleness_days", "subtree_staleness_days", "concentration_threshold")
DEFAULTS = {"hours_cadence": 4.0, "knowledge_staleness_days": 30.0, "concentration_threshold": 0.70}
STRUCTURAL_TRIGGERS = frozenset({"decompose", "merge", "distill", "re-parent", "reparent",
                                 "backfill", "node_split", "node_fold"})
# `ensure`'s whole answer in a Mind with a body. Why: the rationale file, "A Mind with a body".
HELD_WITH_A_BODY = (
    "strategic-scan-world: HELD in a Mind with a body. S2a, S2b, S3 (its axes and S3c), S4a and S4b measure a world "
    "that several agents share, and this one is a single Mind's own: they are done for this pass, with no signal. "
    "LEDGER OWNER: no -- there is no ledger here. S1, S3b, S4.5, S4.6 and S5 stay yours.")
NODE_HEAD_BYTES = 20000
SIGNAL_NODE_CAP = 5

FM_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---", re.S)
# Fallback only (YAML is read first). `[ \t]*` and not `\s*` for the first gap: `\s*`
# eats the newline, the nested group then cannot match and the capture returns the
# literal token "type" (the skill's recorded regex trap).
TRIG_RE = re.compile(r"last_update_trigger:[ \t]*(?:\r?\n\s+type:[ \t]*)?[\"']?([A-Za-z_][A-Za-z0-9_-]*)")
CV_RE = re.compile(r"content_verified:[ \t]*[\"']?([0-9]{4}-[0-9]{2}-[0-9]{2})")
TOKEN_RE = re.compile(r"^\s*[\"']?([A-Za-z_][A-Za-z0-9_-]*)")


def _warn(msg: str) -> None:
    print(f"strategic-scan-world: {msg}", file=sys.stderr)


# --------------------------------------------------------------------------- time

def utcnow() -> dt.datetime:
    """Naive UTC, independent of the box's TZ so every box agrees on a stamp."""
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def iso(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S")


def parse_iso(s: Any) -> Optional[dt.datetime]:
    if not isinstance(s, str) or len(s) < 19:
        return None
    try:
        return dt.datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None


def days_since(s: Any, now: dt.datetime) -> Optional[int]:
    if not s:
        return None
    try:
        d = dt.datetime.strptime(str(s)[:10], "%Y-%m-%d")
    except ValueError:
        return None
    return (now - d).days


# ------------------------------------------------------------------------- config

def load_config() -> dict:
    """strategic_scan from aspirations.yaml through the config-override overlay.

    Raises on an unreadable config: a snapshot is a fleet artifact, and publishing
    one computed with silently defaulted thresholds would hand every other agent a
    number whose parameters nobody can see."""
    import _config_overlay

    merged = _config_overlay.merged_config("aspirations.yaml") or {}
    sec = merged.get("strategic_scan")
    if not isinstance(sec, dict):
        raise RuntimeError("aspirations.yaml has no strategic_scan section")
    cfg = {}
    for key, default in DEFAULTS.items():
        val = sec.get(key)
        cfg[key] = float(val) if val is not None else float(default)
    sub = sec.get("subtree_staleness_days")
    cfg["subtree_staleness_days"] = float(sub) if sub else cfg["knowledge_staleness_days"] * 3
    return cfg


def meaning(cfg: dict) -> dict:
    return {k: cfg[k] for k in MEANING_KEYS}


# ------------------------------------------------------------------- input access

def _run_json(argv: list, timeout: int = 180) -> Any:
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"{Path(argv[1]).name if len(argv) > 1 else argv[0]} rc={proc.returncode}: "
                           f"{(proc.stderr or '').strip()[:200]}")
    return json.loads(proc.stdout)


def fetch_tree_summary() -> dict:
    from _runtime_bash import bash_cmd

    return _run_json(bash_cmd(HERE / "tree-read.sh", "--summary"))


def fetch_world_compact() -> list:
    from _runtime_bash import bash_cmd

    return _run_json(bash_cmd(HERE / "aspirations-read.sh", "--active-compact"))


def run_cross_pollination(category: str) -> dict:
    return _run_json([sys.executable, str(HERE / "scan-cross-pollination.py"), "--category", category], timeout=120)


def read_authoritative(path: Path) -> Optional[bytes]:
    """The STORE's current bytes, with no write to the local mirror (the diagnostic
    read primitive). None when the object does not exist yet."""
    from storage_backend import get_backend

    try:
        return get_backend().read_authoritative_bytes(path)
    except FileNotFoundError:
        return None


def read_node_head(path: Path) -> Optional[str]:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read(NODE_HEAD_BYTES)
    except OSError:
        return None


def resolve_node_file(world_dir: Path, f: str) -> Path:
    """`tree-read.sh --summary` emits `file` as a virtual `world/...` path; world/ is
    an external path and nothing rewrites that prefix for an open() (guard-1102)."""
    if f.startswith("world/"):
        return Path(world_dir) / f[len("world/"):]
    return Path(f)


# ------------------------------------------------------------------------ detectors

def _first_token(s: Any) -> Optional[str]:
    m = TOKEN_RE.match(str(s)) if s is not None else None
    return m.group(1).lower() if m else None


def parse_front_matter(txt: str) -> tuple:
    """(last_update_trigger type, content_verified date) from a node's head.

    Both trigger shapes are handled by the YAML parse: nested (`type:` in a mapping,
    in ANY key order) and flat free text (its first token). The regex runs only when
    the YAML route yields nothing, and it cannot return "type" (see TRIG_RE)."""
    m = FM_RE.match(txt)
    fm = m.group(1) if m else txt[:3000]
    trig = cv = None
    try:
        import yaml

        doc = yaml.safe_load(fm)
    except Exception:  # noqa: BLE001 -- a node with odd front matter falls to the regexes
        doc = None
    if isinstance(doc, dict):
        t = doc.get("last_update_trigger")
        if isinstance(t, dict):
            trig = _first_token(t.get("type"))
        elif isinstance(t, str):
            trig = _first_token(t)
        c = doc.get("content_verified")
        if c is not None:
            cv = str(c)[:10]
    if trig is None:
        mt = TRIG_RE.search(fm)
        trig = mt.group(1).lower() if mt else None
    if cv is None:
        mc = CV_RE.search(fm)
        cv = mc.group(1) if mc else None
    return trig, cv


def _cap(keys: list) -> list:
    return list(keys[:SIGNAL_NODE_CAP])


def analyze_s2a(nodes: dict, *, now: dt.datetime, cfg: dict, world_dir: Path,
                read_head: Callable[[Path], Optional[str]] = read_node_head) -> tuple:
    """Stale EXPLORE nodes, split by the trigger that last stamped them."""
    stale_days = cfg["knowledge_staleness_days"]
    explore = [dict(v, key=k) for k, v in nodes.items() if v.get("capability_level") == "EXPLORE"]
    stale = []
    for n in explore:
        d = days_since(n.get("last_updated"), now)
        if d is not None and d > stale_days:
            stale.append((d, n))
    stale.sort(key=lambda t: (-t[0], t[1]["key"]))
    opened = 0
    rows, buckets, ages = [], collections.Counter(), collections.Counter()
    n_cv = reverify = 0
    for d, n in stale:
        txt = read_head(resolve_node_file(world_dir, n.get("file") or ""))
        trig = cv = None
        if txt is not None:
            opened += 1
            trig, cv = parse_front_matter(txt)
        rows.append([n["key"], d, trig])
        buckets[str(trig)] += 1
        ages[d] += 1
        n_cv += 1 if cv else 0
        reverify += 1 if trig == "re-verify" else 0
    understated = [r[0] for r in rows if str(r[2] or "") in STRUCTURAL_TRIGGERS]
    res = {
        "stale_days": stale_days, "explore_total": len(explore), "node_total": len(nodes),
        "stale": len(stale), "opened": opened, "structural": len(understated),
        "structural_members": sorted(understated), "reverify": reverify,
        "suspect": len(stale) - reverify, "content_verified_present": n_cv,
        "trigger_buckets": dict(sorted(buckets.items())),
        "age_histogram": {str(k): v for k, v in sorted(ages.items())},
        "stale_nodes": rows,
    }
    controls = {
        "explore_nonzero": len(explore) > 0,
        "s2a_opened_eq_stale": opened == len(stale),
        "s2a_trigger_not_type_literal": "type" not in buckets,
    }
    signals = []
    if len(stale) > 3:
        keys = [r[0] for r in rows]
        signals.append({
            "type": "stale_knowledge", "severity": "MEDIUM",
            "description": (f"{len(stale)} EXPLORE-stage tree nodes not updated in {stale_days:g}+ days "
                            f"({len(understated)} of them structurally-stamped, so older than they read): "
                            f"{_cap(keys)}"),
            "nodes": _cap(keys), "understated_nodes": sorted(understated),
        })
    return res, controls, signals


def analyze_s2b(nodes: dict) -> tuple:
    """Thin EXPLORE leaves: no children and depth >= 2."""
    explore = [dict(v, key=k) for k, v in nodes.items() if v.get("capability_level") == "EXPLORE"]
    thin = [n for n in explore if not n.get("children") and (n.get("depth") or 0) >= 2]
    thin.sort(key=lambda n: (str(n.get("last_updated") or "9999"), n["key"]))
    with_key = sum(1 for v in nodes.values() if "children" in v)
    res = {
        "explore": len(explore), "thin": len(thin),
        "thin_pct": round(100.0 * len(thin) / len(explore), 1) if explore else 0.0,
        "children_key_present": with_key, "node_total": len(nodes),
        "explore_with_children": sum(1 for n in explore if n.get("children")),
    }
    controls = {"s2b_children_key_present": bool(nodes) and with_key >= 0.99 * len(nodes)}
    signals = []
    if len(thin) > 3:
        keys = [n["key"] for n in thin]
        signals.append({
            "type": "thin_knowledge", "severity": "LOW",
            "description": f"{len(thin)} EXPLORE-stage leaf nodes structurally thin: {_cap(keys)}",
            "nodes": _cap(keys),
        })
    return res, controls, signals


def _subtree(nodes: dict, root: str) -> set:
    """Descendants via `children`. The summary carries no `parent`, so a parent-chain
    walk collapses every subtree to its root; iterative so depth cannot overflow."""
    seen, stack = set(), [root]
    while stack:
        k = stack.pop()
        if k in seen or k not in nodes:
            continue
        seen.add(k)
        stack.extend(nodes[k].get("children") or [])
    return seen


def analyze_s4a(nodes: dict, *, now: dt.datetime, cfg: dict) -> tuple:
    """L2 subtrees with nothing touched inside the subtree window."""
    sub_days = cfg["subtree_staleness_days"]
    l2 = sorted(k for k, v in nodes.items()
                if isinstance(v.get("depth"), (int, float)) and v["depth"] <= 2)
    reach, unexplored = set(), []
    for r in l2:
        sub = _subtree(nodes, r)
        reach |= sub
        ages = [d for d in (days_since(nodes[k].get("last_updated"), now) for k in sub) if d is not None]
        if ages and min(ages) > sub_days:
            unexplored.append((min(ages), r))
    unexplored.sort(key=lambda t: (-t[0], t[1]))
    keys = [r for _, r in unexplored]
    res = {"subtree_days": sub_days, "l2_roots": len(l2), "unexplored": len(unexplored),
           "unexplored_keys": keys, "reached": len(reach), "node_total": len(nodes)}
    controls = {"s4a_nodes_reached_eq_total": len(reach) == len(nodes)}
    signals = []
    if len(unexplored) > 3:
        signals.append({
            "type": "unexplored_territory", "severity": "LOW",
            "description": (f"{len(unexplored)}/{len(l2)} L2 subtrees untouched for {sub_days:g}+ days: "
                            f"{_cap(keys)}"),
            "nodes": _cap(keys),
        })
    return res, controls, signals


def _top(counter: collections.Counter) -> tuple:
    """Largest bucket, ties to the smallest key, so every box names the same one."""
    return sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0])))[0]


def analyze_s3(compact: list, *, cfg: dict) -> tuple:
    """Portfolio concentration over the WORLD queue, plus the S3c portfolio numbers."""
    threshold = cfg["concentration_threshold"]
    active = [a for a in compact if a.get("status") == "active"]
    categories, asp_counts = collections.Counter(), collections.Counter()
    for a in active:
        for g in a.get("goals") or []:
            if g.get("status") in ("pending", "in-progress"):
                categories[g.get("category") or "uncategorized"] += 1
                asp_counts[a.get("id")] += 1
    total = sum(categories.values())
    omitted = sum(1 for a in compact if "goals_omitted" in a)
    controls = {
        "s3_corpus_full": omitted == 0,
        "s3_active_nonzero": len(active) > 0,
        "s3_pending_nonzero": total > 0,
        "s3_asp_ids_present": None not in asp_counts and "" not in asp_counts,
    }
    high = sum(1 for a in active if a.get("priority") == "HIGH")
    completed_unarchived = 0
    for a in active:
        nonrec = [g for g in (a.get("goals") or []) if not g.get("recurring")]
        if nonrec and all(g.get("status") in ("completed", "skipped", "expired") for g in nonrec):
            completed_unarchived += 1
    high_pct = high / len(active) if active else 0.0
    res = {
        "population": "world", "threshold": threshold, "aspirations": len(compact),
        "active_aspirations": len(active), "n": total, "labels": len(categories),
        "s3c": {"high": high, "high_pct": round(high_pct, 4),
                "completed_unarchived": completed_unarchived,
                "triggered": bool(high_pct > 0.70 or completed_unarchived >= 2)},
    }
    signals = []
    if total:
        cat, cat_n = _top(categories)
        prefixes = collections.Counter()
        labels_by_prefix = collections.Counter()
        for c, n in categories.items():
            prefixes[str(c).split("-")[0]] += n
            labels_by_prefix[str(c).split("-")[0]] += 1
        pre, pre_n = _top(prefixes)
        asp, asp_n = _top(asp_counts)
        res["axis1"] = {"category": cat, "count": cat_n, "pct": round(100.0 * cat_n / total, 1),
                        "fires": cat_n / total > threshold}
        res["axis1b"] = {"prefix": pre, "count": pre_n, "pct": round(100.0 * pre_n / total, 1),
                         "labels": labels_by_prefix[pre], "fires": pre_n / total > threshold}
        res["axis2"] = {"aspiration": asp, "count": asp_n, "pct": round(100.0 * asp_n / total, 1),
                        "fires": asp_n / total > threshold}
        res["categories_top"] = [[c, n] for c, n in sorted(categories.items(), key=lambda kv: (-kv[1], str(kv[0])))[:6]]
        res["max_category"] = cat
        if res["axis1"]["fires"]:
            signals.append({
                "type": "concentration", "severity": "LOW", "category": cat,
                "description": (f"Work concentrated: {cat_n / total:.0%} of pending goals in category "
                                f"'{cat}' -- other areas may be neglected"),
            })
        if res["axis1b"]["fires"]:
            signals.append({
                "type": "concentration_lane", "severity": "LOW", "category": pre,
                "description": (f"Lane concentrated: {pre_n / total:.0%} of pending goals under '{pre}-*' across "
                                f"{labels_by_prefix[pre]} distinct labels -- the single-category axis cannot see this"),
            })
        if res["axis2"]["fires"]:
            signals.append({
                "type": "concentration_aspiration", "severity": "MEDIUM", "aspiration": asp,
                "description": (f"Portfolio concentrated: {asp_n / total:.0%} of pending goals in a SINGLE "
                                f"aspiration '{asp}' -- category spread says nothing about this axis"),
            })
    res["_categories"] = dict(categories)
    return res, controls, signals


def analyze_s4b(categories: dict, max_cat: Optional[str], runner: Callable[[str], dict]) -> tuple:
    """Cross-pollination candidate from the largest category OTHER than the max one.
    Not a control: a failure here is recorded on the result and costs one LOW signal."""
    others = sorted(((c, n) for c, n in categories.items() if c != max_cat),
                    key=lambda kv: (-kv[1], str(kv[0])))
    if not others:
        return {"skipped": "no category other than the max"}, []
    cat = others[0][0]
    try:
        out = runner(cat)
    except Exception as e:  # noqa: BLE001 -- recorded, never fatal
        return {"category": cat, "error": str(e)[:200]}, []
    top = out.get("top")
    res = {"category": cat, "scanned": out.get("scanned"), "mature": out.get("mature"),
           "candidates": out.get("candidates"), "top": top}
    signals = []
    if top:
        signals.append({
            "type": "cross_pollination", "severity": "LOW", "insight_id": top.get("id"),
            "description": (f"Insight {top.get('id')} from {cat}: retrieved {top.get('retrieval_count')}x, scores "
                            f"{top.get('v2')} on utilization_score_v2 -- retrieved often, credited rarely, so its "
                            f"value may lie in another domain ({out.get('candidates')}/{out.get('mature')} mature qualify)"),
        })
    return res, signals


# ------------------------------------------------------------------------ snapshot

def build_snapshot(tree: dict, compact: list, *, now: dt.datetime, cfg: dict, world_dir: Path,
                   agent: str,
                   read_head: Callable[[Path], Optional[str]] = read_node_head,
                   run_s4b: Callable[[str], dict] = run_cross_pollination) -> dict:
    nodes = tree.get("nodes") if isinstance(tree, dict) else None
    if not isinstance(nodes, dict):
        raise ValueError(f"tree summary has no nodes mapping (type {type(tree).__name__})")
    if not isinstance(compact, list):
        raise ValueError(f"aspirations compact is not a list (type {type(compact).__name__})")
    controls = {"tree_total_matches": tree.get("total", len(nodes)) == len(nodes)}
    s2a, c, sig_a = analyze_s2a(nodes, now=now, cfg=cfg, world_dir=world_dir, read_head=read_head)
    controls.update(c)
    s2b, c, sig_b = analyze_s2b(nodes)
    controls.update(c)
    s3, c, sig_3 = analyze_s3(compact, cfg=cfg)
    controls.update(c)
    s4a, c, sig_4a = analyze_s4a(nodes, now=now, cfg=cfg)
    controls.update(c)
    categories = s3.pop("_categories")
    s4b, sig_4b = analyze_s4b(categories, s3.get("max_category"), run_s4b)
    started = iso(now)
    stamp = started.replace("-", "").replace(":", "")
    window = cfg["hours_cadence"]
    snap = {
        "schema": SCHEMA,
        "snapshot_id": f"ssw-{stamp}-{agent or 'unknown'}",
        "computed_at": started,
        "expires_at": iso(now + dt.timedelta(hours=window)),
        "computed_by": agent or "unknown",
        "machine_id": None,  # box identity stays out of the shared store ()
        "window_hours": window,
        "config": meaning(cfg),
        "inputs": {"tree_nodes": len(nodes), "aspirations": len(compact),
                   "goals": sum(len(a.get("goals") or []) for a in compact), "population": "world"},
        "s2a": s2a, "s2b": s2b, "s3": s3, "s4a": s4a, "s4b": s4b,
        "signals": sig_a + sig_b + sig_3 + sig_4a + sig_4b,
        "controls": controls,
        "controls_pass": all(controls.values()),
    }
    snap["ledger_block"] = ledger_block(snap)
    return snap


def snapshot_state(doc: Any, now: dt.datetime, cfg: dict) -> tuple:
    """(state, reason, age_hours) with state VALID | EXPIRED | INVALID."""
    if not isinstance(doc, dict):
        return "INVALID", "not a JSON object", None
    if doc.get("schema") != SCHEMA:
        return "INVALID", f"schema {doc.get('schema')!r} != {SCHEMA}", None
    t = parse_iso(doc.get("computed_at"))
    if t is None:
        return "INVALID", "computed_at missing or unparseable", None
    if doc.get("controls_pass") is not True:
        return "INVALID", "its controls did not all pass", None
    if doc.get("config") != meaning(cfg):
        return "INVALID", "computed with different thresholds than the current config", None
    age = (now - t).total_seconds() / 3600.0
    if age < -SKEW_TOLERANCE_HOURS:
        return "INVALID", f"dated {-age:.2f}h in the future", age
    if age >= cfg["hours_cadence"]:
        return "EXPIRED", f"age {age:.1f}h >= window {cfg['hours_cadence']:g}h", age
    return "VALID", f"age {age:.1f}h < window {cfg['hours_cadence']:g}h", age


# ------------------------------------------------------------------------ rendering

def _n(x: Any) -> str:
    return f"{x:,}" if isinstance(x, int) else str(x)


def ledger_heading(stamp: str, agent: str, what: str) -> str:
    """The dated heading a ledger block opens under: '### <date>T<hh>:<m>x (<agent>, <what>)', the
    ten-minute bucket the ledger merge orders by. `stamp` is iso() text. merge_readings_ledger unions
    two concurrent appends only when both tails open at an entry (a heading carrying an ISO date); a
    bare '- ' bullet reads as an edit inside the previous entry and the pair is refused (g-115-14076)."""
    return f"### {stamp[:13]}:{stamp[14]}x ({agent or 'unknown'}, {what})"


def ledger_block(snap: dict) -> str:
    a, b, c3, c4, c5 = snap["s2a"], snap["s2b"], snap["s3"], snap["s4a"], snap["s4b"]
    ctl = snap["controls"]
    parts = [
        f"S2a stale EXPLORE {a['stale']} of {a['explore_total']} (>{a['stale_days']:g}d), STRUCTURAL "
        f"{a['structural']}/{a['stale']}" + (f" [{', '.join(a['structural_members'])}]" if a["structural_members"] else ""),
        f"S2b thin {b['thin']}/{b['explore']}",
    ]
    if "axis2" in c3:
        parts.append(f"S3 n={_n(c3['n'])} world pending/in-progress, axis2 {c3['axis2']['aspiration']} "
                     f"{c3['axis2']['pct']}%{' FIRES' if c3['axis2']['fires'] else ''}, axis1b {c3['axis1b']['prefix']}-* "
                     f"{c3['axis1b']['pct']}%, axis1 {c3['axis1']['category']} {c3['axis1']['pct']}%")
    parts.append(f"S4a unexplored {c4['unexplored']}/{c4['l2_roots']} (reached {_n(c4['reached'])}/{_n(c4['node_total'])})")
    if c5.get("top"):
        parts.append(f"S4b {c5['category']} top {c5['top'].get('id')}")
    elif c5.get("error"):
        parts.append(f"S4b {c5.get('category')} unavailable")
    return (ledger_heading(snap["computed_at"], snap["computed_by"], "world-scoped phases computed") + "\n"
            + f"- World-scoped phases (S2a/S2b/S3/S4a/S4b), snapshot {snap['snapshot_id']} computed {snap['computed_at']} "
            f"by {snap['computed_by']}"
            + f" (window {snap['window_hours']:g}h, controls {sum(ctl.values())}/{len(ctl)} PASS): " + "; ".join(parts) + ".")


def render_report(outcome: str, snap: dict, *, age: Optional[float], ledger_owner: bool, published: bool,
                  agent: str = "", now: Optional[dt.datetime] = None) -> str:
    a, b, c3, c4, c5 = snap["s2a"], snap["s2b"], snap["s3"], snap["s4a"], snap["s4b"]
    ctl = snap["controls"]
    lines = []
    head = (f"strategic-scan-world: {outcome} snapshot {snap['snapshot_id']} (computed {snap['computed_at']} by "
            f"{snap['computed_by']}"
            + (f"; age {age:.1f}h of {snap['window_hours']:g}h window" if age is not None else "")
            + f"; expires {snap['expires_at']})")
    lines.append(head)
    if outcome in ("COMPUTED", "COMPUTED-UNPUBLISHED"):
        lines.append("LEDGER OWNER: yes -- you computed it; append the LEDGER BLOCK below once."
                     if ledger_owner else "LEDGER OWNER: no -- preview only (--no-publish); nothing was written.")
    elif outcome == "REUSED-PEER":
        lines.append("LEDGER OWNER: no -- a peer published a result during your compute; it was kept. "
                     "Add one reuse line citing its snapshot id.")
    else:
        lines.append("LEDGER OWNER: no -- add one reuse line citing the snapshot id; do not repeat the world-scoped row.")
    if not published and outcome.startswith("COMPUTED") and ledger_owner:
        lines.append("PUBLISHED: no -- the result is yours alone; the next agent will recompute.")
    lines.append(f"controls {sum(ctl.values())}/{len(ctl)} PASS")
    lines.append(f"S2a  stale EXPLORE {a['stale']} of {a['explore_total']} (>{a['stale_days']:g}d) | STRUCTURAL "
                 f"{a['structural']}/{a['stale']} {a['structural_members']} | re-verify {a['reverify']}, suspect "
                 f"{a['suspect']} | opened {a['opened']}/{a['stale']} | triggers {a['trigger_buckets']}")
    lines.append(f"S2b  thin EXPLORE leaves {b['thin']} of {b['explore']} ({b['thin_pct']}%)")
    if "axis2" in c3:
        s3c = c3["s3c"]
        lines.append(f"S3   n={_n(c3['n'])} world pending/in-progress, {c3['active_aspirations']} active aspirations, "
                     f"{c3['labels']} labels | axis1 {c3['axis1']['category']} {c3['axis1']['pct']}%"
                     f"{' FIRES' if c3['axis1']['fires'] else ''} | axis1b {c3['axis1b']['prefix']}-* "
                     f"{c3['axis1b']['pct']}% over {c3['axis1b']['labels']} labels{' FIRES' if c3['axis1b']['fires'] else ''}"
                     f" | axis2 {c3['axis2']['aspiration']} {c3['axis2']['count']}/{c3['n']} = {c3['axis2']['pct']}%"
                     f"{' FIRES' if c3['axis2']['fires'] else ''} (threshold {c3['threshold']:.0%})")
        lines.append(f"S3c  HIGH {s3c['high']}/{c3['active_aspirations']} ({s3c['high_pct']:.1%}), completed_unarchived "
                     f"{s3c['completed_unarchived']}, portfolio_health_signal "
                     f"{'WRITE' if s3c['triggered'] else 'not triggered'}")
    lines.append(f"S4a  unexplored L2 subtrees {c4['unexplored']} of {c4['l2_roots']} (>{c4['subtree_days']:g}d) | "
                 f"nodes reached {_n(c4['reached'])} of {_n(c4['node_total'])}")
    if c5.get("top"):
        t = c5["top"]
        lines.append(f"S4b  category {c5['category']}: scanned {c5['scanned']}, mature {c5['mature']}, candidates "
                     f"{c5['candidates']}, top {t.get('id')} v2 {t.get('v2')} retrieved {t.get('retrieval_count')}x")
    elif c5.get("error"):
        lines.append(f"S4b  category {c5.get('category')}: unavailable ({c5['error']})")
    else:
        lines.append(f"S4b  {c5.get('skipped') or ('category ' + str(c5.get('category')) + ': no candidate')}")
    lines.append(f"signals ({len(snap['signals'])}) -- feed these to S5 with your own S1/S3b/S4.6 signals:")
    for s in snap["signals"]:
        lines.append(f"  [{s['severity']}] {s['type']}: {s['description'][:170]}")
    if outcome in ("COMPUTED", "COMPUTED-UNPUBLISHED"):
        lines.append("LEDGER BLOCK:" if ledger_owner else "LEDGER BLOCK (preview, not for the ledger):")
        lines.append(snap["ledger_block"])
    else:
        lines.append("LEDGER LINE:")
        lines.append(reuse_line(snap, agent, now or utcnow()))
    return "\n".join(lines)


def reuse_line(snap: dict, agent: str, now: dt.datetime) -> str:
    """The reusing agent's ledger entry: its own dated heading, then the one bullet."""
    return (ledger_heading(iso(now), agent, "world-scoped phases reused") + "\n"
            + f"- World-scoped phases: reused snapshot {snap['snapshot_id']} (computed {snap['computed_at']} by "
            f"{snap['computed_by']}); no recompute.")


# ------------------------------------------------------------------------ recording

def ledger_entry(res: Result, agent: str, now: dt.datetime) -> Optional[str]:
    """The entry the report tells this pass to append, or None when it names none (a
    --no-publish preview). The ledger owner's block, else the reuse line."""
    if res.outcome in ("COMPUTED", "COMPUTED-UNPUBLISHED"):
        return res.doc["ledger_block"] if res.ledger_owner else None
    return reuse_line(res.doc, agent, now)


def s3c_slot_value(snap: dict, now: dt.datetime) -> Optional[dict]:
    """The portfolio_health_signal value when S3c fires (the S3c line says WRITE), else None.
    priority_inflation is read from the counts, not the rounded share, so it cannot disagree
    with the trigger at the 0.70 edge."""
    s3 = snap["s3"]
    s3c = s3["s3c"]
    if not s3c.get("triggered"):
        return None
    active = s3.get("active_aspirations") or 0
    return {"priority_inflation": bool(active and s3c["high"] / active > 0.70), "high_pct": s3c["high_pct"],
            "completed_unarchived": s3c["completed_unarchived"], "detected_at": iso(now)}


def append_ledger_entry(path: Path, entry: str) -> str:
    """Append `entry` to the readings ledger as one whole dated entry: 'appended', or 'present'
    when its heading line is already there. Raises on any failure, with nothing claimed.

    The lock, the in-cycle refresh and the conflict retry are locked_modify_json's, for a text
    file: under the remote backend the write goes through its fenced put, so a peer's concurrent
    append meets merge_readings_ledger, which unions two tails that each open at a dated heading.
    The existing bytes are kept as they are (read as bytes, written with no newline translation);
    the entry follows one blank line, in the file's own line ending."""
    import _fileops
    from storage_backend import get_backend

    heading = entry.split("\n", 1)[0]
    base_dir = _fileops.resolve_base_dir(path)
    lock_path = path.with_suffix(".lock")
    verdict: dict = {}
    _fileops.acquire_lock(lock_path)
    try:
        agent = _fileops._agent_name()

        def cycle():
            get_backend().refresh(path)
            if not path.is_file():
                raise FileNotFoundError(f"ledger {path} does not exist (not created)")
            current = path.read_bytes().decode("utf-8")
            if heading in current.replace("\r\n", "\n").split("\n"):
                verdict["state"] = "present"
                return
            nl = "\r\n" if "\r\n" in current else "\n"
            sep = "" if not current or current.endswith(nl + nl) else (nl if current.endswith(nl) else nl + nl)
            new = current + sep + entry.replace("\n", nl) + nl
            _fileops._validate_no_surrogates(new, path)
            if base_dir:
                _fileops.save_history(path, base_dir, agent)
            _fileops._atomic_write_with_fallback(path, lambda fh: fh.write(new),
                                                 fallback_counter_key="strategic_scan_ledger")
            verdict["state"] = "appended"

        _fileops._rmw_with_conflict_retry(path, cycle)
        if verdict["state"] == "appended" and base_dir:
            _fileops.append_changelog(base_dir, agent, path, "edit", lines_changed=entry.count("\n") + 1)
    finally:
        _fileops.release_lock(lock_path)
    if verdict["state"] == "appended":
        back = path.read_bytes().decode("utf-8").replace("\r\n", "\n").split("\n")
        if heading not in back:
            raise RuntimeError(f"read-back of {path} does not hold the heading just written")
    return verdict["state"]


def write_wm_slot(slot: str, value: dict) -> None:
    """Write a working-memory slot through verified-wm-set.sh (write, read back, retry once)."""
    from _runtime_bash import bash_cmd

    proc = subprocess.run(bash_cmd(HERE / "verified-wm-set.sh", slot), input=json.dumps(value, sort_keys=True),
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
                          check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"verified-wm-set.sh rc={proc.returncode}: "
                           f"{(proc.stderr or proc.stdout or '').strip()[-200:]}")


def record(res: Result, deps: Deps, now: dt.datetime) -> tuple:
    """Append this pass's ledger entry and write the S3c slot when it fires. Returns (done, failed):
    one phrase per part, each attempted whatever the other did."""
    done, failed = [], []
    entry = ledger_entry(res, deps.agent, now)
    path = deps.world_dir.joinpath(*LEDGER_RELPATH)
    if entry is None:
        done.append("ledger nothing (this outcome names no entry)")
    else:
        heading = entry.split("\n", 1)[0]
        try:
            state = deps.append_ledger(path, entry)
            done.append(f"ledger {'appended' if state == 'appended' else 'already held, not appended again'}: {heading}")
        except Exception as e:  # noqa: BLE001 -- reported, exit 4, the printed text is the fallback
            failed.append(f"ledger entry NOT appended to {path} ({type(e).__name__}: {str(e)[:160]}); "
                          f"append the printed LEDGER {'BLOCK' if res.ledger_owner else 'LINE'} by hand")
    value = s3c_slot_value(res.doc, now)
    if value is None:
        done.append(f"{S3C_SLOT} not triggered")
    else:
        try:
            deps.write_slot(S3C_SLOT, value)
            done.append(f"{S3C_SLOT} written")
        except Exception as e:  # noqa: BLE001 -- reported, exit 4
            failed.append(f"{S3C_SLOT} NOT written ({type(e).__name__}: {str(e)[:160]}); "
                          f"write {json.dumps(value, sort_keys=True)} by hand")
    return done, failed


# -------------------------------------------------------------------------- driver

@dataclasses.dataclass
class Deps:
    path: Path
    world_dir: Path
    agent: str = ""
    now: Callable[[], dt.datetime] = utcnow
    read_raw: Callable[[Path], Optional[bytes]] = read_authoritative
    fetch_tree: Callable[[], dict] = fetch_tree_summary
    fetch_compact: Callable[[], list] = fetch_world_compact
    read_head: Callable[[Path], Optional[str]] = read_node_head
    run_s4b: Callable[[str], dict] = run_cross_pollination
    publish: Optional[Callable[..., tuple]] = None  # set by default_deps
    append_ledger: Callable[[Path, str], str] = append_ledger_entry
    write_slot: Callable[[str, dict], None] = write_wm_slot


@dataclasses.dataclass
class Result:
    outcome: str            # REUSED | COMPUTED | REUSED-PEER | COMPUTED-UNPUBLISHED | NOT-PUBLISHED | ERROR
    doc: Optional[dict] = None
    age: Optional[float] = None
    published: bool = False
    ledger_owner: bool = False
    reason: str = ""
    failed_controls: tuple = ()

    @property
    def exit_code(self) -> int:
        return 2 if self.outcome in ("NOT-PUBLISHED", "ERROR") else 0


def read_snapshot(deps: Deps) -> Optional[dict]:
    try:
        raw = deps.read_raw(deps.path)
    except Exception as e:  # noqa: BLE001 -- an unreadable store means "compute", loudly
        _warn(f"snapshot unreadable ({type(e).__name__}: {str(e)[:120]}) -- treating as absent")
        return None
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as e:
        _warn(f"snapshot is not valid JSON ({str(e)[:80]}) -- treating as absent")
        return None


def publish_snapshot(deps: Deps, snap: dict, cfg: dict) -> tuple:
    """Install `snap` unless a peer landed a result that is not older than ours while
    we computed. The comparison is the merge handler's: newest computed_at wins."""
    import _fileops

    verdict: dict = {}

    def modifier(current):
        state = snapshot_state(current, deps.now(), cfg)[0] if isinstance(current, dict) else "INVALID"
        if state == "VALID" and str(current.get("computed_at")) >= str(snap["computed_at"]):
            verdict["outcome"], verdict["doc"] = "REUSED-PEER", current
            return current
        verdict["outcome"], verdict["doc"] = "COMPUTED", snap
        return snap

    try:
        _fileops.locked_modify_json(deps.path, modifier, initial={})
    except ValueError:
        # The existing file is not JSON (a torn or hand-edited copy). locked_modify_json
        # cannot read past it, so every publish would fail and the file would never
        # heal. A snapshot is regenerable, so the valid one replaces it.
        verdict["outcome"], verdict["doc"] = "COMPUTED", snap
        _fileops.locked_write_json(deps.path, snap)
    return verdict["outcome"], verdict["doc"]


def ensure(deps: Deps, cfg: dict, *, force: bool = False, publish: bool = True) -> Result:
    now = deps.now()
    existing = read_snapshot(deps)
    state, reason, age = snapshot_state(existing, now, cfg) if existing is not None else ("ABSENT", "no snapshot", None)
    if state == "VALID" and not force:
        return Result("REUSED", existing, age=age, published=True, reason=reason)
    try:
        tree = deps.fetch_tree()
        compact = deps.fetch_compact()
        snap = build_snapshot(tree, compact, now=now, cfg=cfg, world_dir=deps.world_dir, agent=deps.agent,
                              read_head=deps.read_head, run_s4b=deps.run_s4b)
    except Exception as e:  # noqa: BLE001 -- a crash is not a zero: nothing is published
        return Result("ERROR", reason=f"{type(e).__name__}: {str(e)[:200]}")
    if not snap["controls_pass"]:
        failed = tuple(sorted(k for k, v in snap["controls"].items() if not v))
        return Result("NOT-PUBLISHED", snap, reason="controls failed: " + ", ".join(failed), failed_controls=failed)
    if not publish:
        return Result("COMPUTED-UNPUBLISHED", snap, age=0.0, published=False, ledger_owner=False,
                      reason="--no-publish")
    try:
        outcome, winner = (deps.publish or publish_snapshot)(deps, snap, cfg)
    except Exception as e:  # noqa: BLE001 -- the compute still stands for this agent
        _warn(f"publish failed ({type(e).__name__}: {str(e)[:160]}) -- result is not shared")
        return Result("COMPUTED-UNPUBLISHED", snap, age=0.0, published=False, ledger_owner=True,
                      reason="publish failed")
    if outcome == "REUSED-PEER":
        return Result("REUSED-PEER", winner, age=snapshot_state(winner, deps.now(), cfg)[2], published=True,
                      reason="a peer published first")
    return Result("COMPUTED", winner, age=0.0, published=True, ledger_owner=True, reason="computed and published")


def default_deps() -> Deps:
    world_dir = Path(_paths.WORLD_DIR)
    return Deps(path=world_dir.joinpath(*SNAPSHOT_RELPATH), world_dir=world_dir,
                agent=os.environ.get("MIND_AGENT") or str(getattr(_paths, "AGENT_NAME", "") or ""),
                publish=publish_snapshot)


def cmd_ensure(args, deps: Deps) -> int:
    try:
        cfg = load_config()
    except Exception as e:  # noqa: BLE001
        _warn(f"cannot read strategic_scan config ({type(e).__name__}: {str(e)[:160]}) -- nothing published")
        return 2
    res = ensure(deps, cfg, force=args.force, publish=not args.no_publish)
    if res.exit_code:
        if res.outcome == "NOT-PUBLISHED":
            _warn(f"NOT PUBLISHED -- {res.reason}. Run the S2a/S2b/S3/S4a phase bodies by hand and say so in the ledger row.")
            if args.json and res.doc:
                print(json.dumps(res.doc, indent=1, sort_keys=True))
        else:
            _warn(f"ERROR -- {res.reason}. Run the phase bodies by hand and say so in the ledger row.")
        return res.exit_code
    now = deps.now()
    if args.json:
        print(json.dumps(dict(res.doc, _outcome=res.outcome, _ledger_owner=res.ledger_owner), indent=1, sort_keys=True))
    else:
        print(render_report(res.outcome, res.doc, age=res.age, ledger_owner=res.ledger_owner, published=res.published,
                            agent=deps.agent, now=now))
    if not args.record:
        return 0
    out = sys.stderr if args.json else sys.stdout
    if args.no_publish:
        print("recorded: nothing -- a --no-publish preview writes nothing", file=out)
        return 0
    done, failed = record(res, deps, now)
    print("recorded: " + "; ".join(done or ["nothing"]), file=out)
    for f in failed:
        _warn(f"NOT RECORDED -- {f}")
    return EXIT_NOT_RECORDED if failed else 0


def cmd_status(args, deps: Deps) -> int:
    try:
        cfg = load_config()
    except Exception as e:  # noqa: BLE001
        _warn(f"cannot read strategic_scan config ({type(e).__name__}: {str(e)[:160]})")
        return 2
    doc = read_snapshot(deps)
    if doc is None:
        state, reason, age = "ABSENT", "no snapshot", None
    else:
        state, reason, age = snapshot_state(doc, deps.now(), cfg)
    info = {"state": state, "reason": reason, "age_hours": None if age is None else round(age, 2),
            "snapshot_id": (doc or {}).get("snapshot_id") if isinstance(doc, dict) else None,
            "computed_at": (doc or {}).get("computed_at") if isinstance(doc, dict) else None,
            "computed_by": (doc or {}).get("computed_by") if isinstance(doc, dict) else None,
            "window_hours": cfg["hours_cadence"]}
    if args.json:
        print(json.dumps(info, sort_keys=True))
    else:
        print(f"strategic-scan-world: {state} ({reason}) id={info['snapshot_id']} computed_at={info['computed_at']} "
              f"by={info['computed_by']} window={cfg['hours_cadence']:g}h")
    return 0 if state == "VALID" else 1


def main(argv: Optional[list] = None, deps: Optional[Deps] = None) -> int:
    ap = argparse.ArgumentParser(prog="strategic-scan-world", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("ensure", help="reuse a fresh fleet snapshot, or compute and publish one")
    e.add_argument("--force", action="store_true", help="recompute even if a valid snapshot exists")
    e.add_argument("--no-publish", action="store_true", help="compute and print, write nothing")
    e.add_argument("--json", action="store_true", help="print the whole snapshot as JSON")
    e.add_argument("--record", action="store_true",
                   help="also append the ledger entry and write the S3c slot when it fires (exit 4 if either fails)")
    s = sub.add_parser("status", help="state of the shared snapshot (exit 0 only when VALID)")
    s.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "ensure" and body_manners.body_present():
        print(HELD_WITH_A_BODY)
        return 0
    if deps is None:
        if not _paths.WORLD_DIR or not Path(_paths.WORLD_DIR).is_dir():
            _warn("world directory not resolvable -- cannot read or publish a snapshot")
            return 3
        deps = default_deps()
    return cmd_ensure(args, deps) if args.cmd == "ensure" else cmd_status(args, deps)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 -- loud, and the skill's fallback path takes over
        _warn(f"unexpected error: {type(exc).__name__}: {exc}")
        sys.exit(2)
