#!/usr/bin/env python3
"""convention-gap-candidates — the mechanical half of /aspirations-evolve Step 3.5c.

3.5c turns the guardrails that fire most into convention-step proposals. The
skill had the model read the whole active guardrail store, rank it by
utilization.times_active, take the top convention_learning.promotion_top_n,
drop the ones already proposed, build each proposal's title, condition and
action by fixed field rules, refuse any with an empty field, and append the
JSON line by hand. This command does all of that. One judgment stays with the
model: whether a rule is universal (applies to most goals) and procedural (a
step to perform), and whether it belongs in pre-execution or post-execution.

  list   (default) Reads promotion_top_n from core/config/aspirations.yaml at
         run time (guard-2805), ranks the WHOLE active store by times_active
         DESC, takes the top N, and ONLY THEN drops guardrails already named
         in convention-changes.jsonl (rank first, or the slate refills from
         further down every pass -- g-115-3098). Prints each remaining
         candidate with its built fields, and the refused ones. Writes nothing.
  append --guard ID --target pre-execution|post-execution
         Rebuilds that guardrail's fields from the store (never from text the
         caller passes), refuses an empty field or a guardrail already
         proposed, and appends one promote_guardrail line in the shape 3.5d
         reads.

Field rules (measured over the live store, 2026-08-10, kept from the skill):
title = rule's first 80 characters (plus an ellipsis when cut); action =
action_hint, else rule; condition from when_to_use's three shapes -- a
non-empty string, else non-empty conditions joined, else a non-empty
category. An empty shell has no condition and is refused: a refusal is a
finding about the guardrail, not a bug.

Exit: 0 answered or appended; 1 refused (append); 3 a store or file was
unreadable (never read as "nothing to propose" -- guard-2298); 2 usage.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _runtime_bash import bash_cmd  # noqa: E402  # guard-580: never a bare "bash"

DEFAULT_TOP_N = 10
TARGETS = ("pre-execution", "post-execution")


class Unreadable(Exception):
    pass


TOP_N_KEY = "modifiable.convention_learning.promotion_top_n.default"


def top_n(get=None):
    """The promotion_top_n default, read at run time through config-get (meta
    overrides apply, as for every skill's config-get.sh read)."""
    try:
        if get is None:
            spec = importlib.util.spec_from_file_location("config_get", SCRIPT_DIR / "config-get.py")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            get = mod.get
        v = get("aspirations.yaml", [TOP_N_KEY])["values"].get(TOP_N_KEY)
        return int(v) if v else DEFAULT_TOP_N
    except Exception:  # noqa: BLE001
        return DEFAULT_TOP_N


def _read_guards():
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / "guardrails-read.sh", "--active"),
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise Unreadable("guardrails-read.sh --active exit %d, %d bytes: %s"
                         % (proc.returncode, len(proc.stdout), proc.stderr.strip()[:200]))
    data = json.loads(proc.stdout)
    return data if isinstance(data, list) else [data]


def changes_path():
    env = os.environ.get("MIND_WORLD") or os.environ.get("WORLD_PATH") or os.environ.get("WORLD_DIR")
    if not env:
        try:
            from _paths import WORLD_DIR
            env = str(WORLD_DIR) if WORLD_DIR else None
        except Exception:  # noqa: BLE001
            env = None
    if not env:
        raise Unreadable("the world directory is not configured")
    return Path(env) / "conventions" / "convention-changes.jsonl"


def proposed_ids(path):
    """Guardrail ids any convention-changes.jsonl entry already names."""
    if not path.exists():
        return set()
    ids = set()
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            ids.update(g for g in (row.get("source_guardrails") or []) if isinstance(g, str))
    except OSError as e:
        raise Unreadable("cannot read %s: %s" % (path, e))
    return ids


def times_active(g):
    try:
        return float((g.get("utilization") or {}).get("times_active") or 0)
    except (TypeError, ValueError):
        return 0.0


def fields(g):
    rule = str(g.get("rule") or "").strip()
    title = rule[:80] + ("…" if len(rule) > 80 else "")
    action = str(g.get("action_hint") or "").strip() or rule
    w = g.get("when_to_use")
    condition = None
    if isinstance(w, str) and w.strip():
        condition = "IF " + w.strip() + ":"
    elif isinstance(w, dict):
        conds = [str(c) for c in (w.get("conditions") or []) if str(c).strip()]
        if conds:
            condition = "IF " + ", ".join(conds) + ":"
        elif str(w.get("category") or "").strip():
            condition = "IF category=" + str(w["category"]).strip() + ":"
    return {"title": title, "condition": condition, "action": action}


def slate(guards, n, already):
    """(line, candidates, refused, already_proposed) -- rank first, then drop."""
    ranked = sorted((g for g in guards if isinstance(g, dict)), key=times_active, reverse=True)
    top = ranked[:n]
    line = "CONVENTION GAP SCAN: top %d of %d active by times_active" % (n, len(ranked))
    if top:
        line += " (range %gx..%gx)" % (times_active(top[0]), times_active(top[-1]))
    cands, refused, skipped = [], [], []
    for g in top:
        if g.get("id") in already:
            skipped.append(g.get("id"))
            continue
        f = fields(g)
        row = {"id": g.get("id"), "times_active": times_active(g), "rule": g.get("rule"), "fields": f}
        if not all(f.values()):
            row["refused"] = ("unusable field (title=%r condition=%r action=%r): this guardrail carries no "
                              "usable when_to_use trigger and cannot become a convention step until it does"
                              % (f["title"], f["condition"], f["action"]))
            refused.append(row)
        else:
            cands.append(row)
    return line, cands, refused, skipped


def cmd_list(read=None, path=None, n=None):
    try:
        guards = (read or _read_guards)()
        already = proposed_ids(path or changes_path())
    except (Unreadable, ValueError) as e:
        return 3, {"error": str(e)}
    line, cands, refused, skipped = slate(guards, n or top_n(), already)
    return 0, {"line": line, "candidates": cands, "refused": refused, "already_proposed": skipped}


def cmd_append(guard_id, target, read=None, path=None, today=None):
    if target not in TARGETS:
        return 2, {"error": "--target must be one of %s" % ", ".join(TARGETS)}
    try:
        guards = (read or _read_guards)()
        path = path or changes_path()
        already = proposed_ids(path)
    except (Unreadable, ValueError) as e:
        return 3, {"error": str(e)}
    g = next((x for x in guards if isinstance(x, dict) and x.get("id") == guard_id), None)
    if g is None:
        return 1, {"appended": False, "why": "%s is not an active guardrail" % guard_id}
    if guard_id in already:
        return 1, {"appended": False, "why": "%s is already proposed" % guard_id}
    f = fields(g)
    if not all(f.values()):
        return 1, {"appended": False, "why": "unusable field: %r" % f}
    row = {"date": (today or date.today()).isoformat(), "type": "promote_guardrail", "target": target,
           "proposed_step": f, "source": "evolve-health-audit", "source_hypothesis": None,
           "source_guardrails": [guard_id], "reinforcement_count": 1, "confidence": 0.7,
           "status": "pending"}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError as e:
        return 3, {"error": "cannot append to %s: %s" % (path, e)}
    return 0, {"appended": True, "entry": row}


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="convention-gap-candidates.sh",
        description="Rank active guardrails by times_active, take the top promotion_top_n, drop the "
                    "already proposed and build each convention-step proposal (list, the default); or "
                    "append one proposal (append --guard ID --target pre-execution|post-execution).")
    ap.add_argument("action", nargs="?", default="list", choices=["list", "append"])
    ap.add_argument("--guard")
    ap.add_argument("--target")
    args = ap.parse_args(argv)
    if args.action == "append":
        if not args.guard or not args.target:
            print("convention-gap-candidates: append needs --guard and --target", file=sys.stderr)
            return 2
        rc, result = cmd_append(args.guard, args.target)
    else:
        rc, result = cmd_list()
    print(json.dumps(result, indent=1, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
