#!/usr/bin/env python3
"""Tree-maintain cadence: should the loop run /tree maintain this iteration?

The loop digest's Phase 8.8 tree-maintenance arm, as one call. It had the model
read two tree projections and a config block, parse a timestamp and compare:

    IF (last_maintain_at older than hours_cadence) OR (unowned_actionable >= debt_floor):
        /tree maintain (--backlog when debt >= debt_floor * 3)

and it named the floor's config path wrongly ("tree_debt_check.debt_floor from
aspirations.yaml": aspirations.yaml has no tree_debt_check; the floor is
maintenance_cadence.tree_maintain.debt_floor).

Inputs, each from its existing single source:
  tree-read.sh --maintenance  -> last_maintain_at (the sole writer's stamp; rb-254)
  tree-read.sh --debt         -> unowned_actionable (the floor arm, g-115-12249)
                                 and total (the backlog arm, g-115-5421)
  core/config/aspirations.yaml maintenance_cadence.tree_maintain
                              -> hours_cadence, debt_floor, tight_zone_skip

Rules (unchanged from the digest):
  cadence  last_maintain_at missing or older than hours_cadence. A missing or
           unreadable stamp counts as due: never-maintained is overdue.
  floor    unowned_actionable >= debt_floor.
  backlog  total >= debt_floor * 3 adds --backlog to the call.
The tight-zone decision stays the caller's (it needs the context banner);
tight_zone_skip is echoed so the caller doesn't read the config for it.

Output, one JSON line: {fire, reasons[], args, last_maintain_at, age_hours,
hours_cadence, unowned_actionable, total, debt_floor, backlog, tight_zone_skip}.
Exit 0 = fire, 1 = not due, 2 = an input could not be read (named in `error`;
nothing is decided, so the caller falls back to the digest's own reads).
"""

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))


class InputError(Exception):
    pass


def _tree_read(flag):
    from _runtime_bash import bash_cmd  # noqa: E402
    proc = subprocess.run(bash_cmd(HERE / "tree-read.sh", flag),
                          capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise InputError("tree-read.sh %s rc=%d: %s"
                         % (flag, proc.returncode, proc.stderr.strip()[-200:]))
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise InputError("tree-read.sh %s output is not JSON: %s" % (flag, e))
    if not isinstance(data, dict):
        raise InputError("tree-read.sh %s returned %s" % (flag, type(data).__name__))
    return data


def _config():
    from _yaml_load import safe_load as _safe_load  # noqa: E402
    import _paths  # noqa: E402
    cfg = _safe_load((_paths.CONFIG_DIR / "aspirations.yaml").read_text(encoding="utf-8"))
    try:
        block = cfg["maintenance_cadence"]["tree_maintain"]
        return {"hours_cadence": float(block["hours_cadence"]),
                "debt_floor": int(block["debt_floor"]),
                "tight_zone_skip": bool(block.get("tight_zone_skip", False))}
    except (KeyError, TypeError, ValueError) as e:
        raise InputError("aspirations.yaml maintenance_cadence.tree_maintain: %r" % e)


def _age_hours(stamp, now):
    if not isinstance(stamp, str) or not stamp.strip() or stamp.startswith("0000-"):
        return None
    try:
        then = datetime.strptime(stamp.strip()[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    return (now - then).total_seconds() / 3600


def decide(maintenance, debt, cfg, now):
    """Pure decision over the three inputs (unit-tested)."""
    for key in ("unowned_actionable", "total"):
        if not isinstance(debt.get(key), int):
            raise InputError("tree-read.sh --debt has no integer %r" % key)
    stamp = maintenance.get("last_maintain_at")
    age = _age_hours(stamp, now)
    reasons = []
    if age is None or age > cfg["hours_cadence"]:
        reasons.append("cadence")
    if debt["unowned_actionable"] >= cfg["debt_floor"]:
        reasons.append("debt_floor")
    backlog = debt["total"] >= cfg["debt_floor"] * 3
    return {"fire": bool(reasons), "reasons": reasons,
            "args": "--backlog" if (reasons and backlog) else "",
            "last_maintain_at": stamp,
            "age_hours": None if age is None else round(age, 2),
            "hours_cadence": cfg["hours_cadence"],
            "unowned_actionable": debt["unowned_actionable"], "total": debt["total"],
            "debt_floor": cfg["debt_floor"], "backlog": backlog,
            "tight_zone_skip": cfg["tight_zone_skip"]}


def main(read=_tree_read, config=_config, now=None):
    try:
        out = decide(read("--maintenance"), read("--debt"), config(), now or datetime.now())
    except (InputError, OSError, subprocess.SubprocessError, ImportError) as e:
        print(json.dumps({"fire": None, "error": str(e)}))
        return 2
    print(json.dumps(out))
    return 0 if out["fire"] else 1


if __name__ == "__main__":
    sys.exit(main())
