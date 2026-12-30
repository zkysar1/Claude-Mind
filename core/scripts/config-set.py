#!/usr/bin/env python3
"""config-set: tune one core/config setting so that its readers see the new value.

Usage:
    config-set.sh <config-file> <setting> <value> --reason "..." --triggered-by "..."
                  [--session N]

<config-file> is a file in core/config/, with or without `.yaml`. <setting> is a
row's `name` or `path` as `config-get.sh --modifiable <config-file>` prints it.

Why it exists. A reader looks in meta/config-overrides.yaml for ONE flat key,
`<file-stem>.<path in the file>` (tree.config.K_max; _config_overlay.py).
meta-set.sh splits its path at every dot, so it stored nested maps that no reader
looks at and still answered "set": no tuning ever took effect. This command sends
the flat key as a literal (`key_path` of POST /v1/meta/yaml/set).

What it does, in this order:
  1. refuses, writing nothing, unless the value is of the setting's own type and
     inside the row's min/max (or one of its `values`), and the setting is in
     TAKES_EFFECT below;
  2. writes overrides["<stem>.<path>"] = {value, previous, changed_date} and leaves
     every other override alone;
  3. reads the setting back through the overlay;
  4. appends {param, config_file, old_value, new_value, reason, date, session,
     triggered_by} to `changes` in meta/config-changes.yaml.

Prints one JSON object. Exit 0: `set`, or `unchanged` when the setting already has
that value (nothing is written). Exit 2: `refused`, nothing written. Exit 1:
`failed`; `written` and `recorded` say how far it came. To take a tuning back, run
it again with the `previous` value.

TAKES_EFFECT. An override changes a setting only for code that reads the config
through the overlay. Many scripts open core/config/<file> directly, and an override
of a setting they read would change nothing, or change it for some readers and not
for others (a claim's timeout must be the same number for the picker and the claim
gate). So a setting is listed here only when every reader in core/scripts/ and
mind_api/ goes through the overlay (_config_overlay.merged_config or a twin of it)
or config-get.sh. To make another one tunable, move its last direct reader to the
overlay and add its line here, with a case in tests/test_config_set.py.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import _rt  # noqa: E402

_spec = importlib.util.spec_from_file_location("config_get", HERE / "config-get.py")
config_get = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(config_get)

OVERRIDES = "config-overrides.yaml"
CHANGES = "config-changes.yaml"

# {file stem: {path in the file: who reads it through the overlay}}
TAKES_EFFECT = {
    "tree": {
        "config.K_max": "tree.py, tree_write.py",
        "config.D_max": "tree.py, tree_write.py",
        "config.D_retrieval": "tree.py, tree_write.py",
        "config.decompose_threshold": "tree.py, tree_write.py",
        "config.min_articles_per_child": "tree.py maintain-plan",
    },
    "aspirations": {
        "default_scope": "/create-aspiration, by config-get.sh",
        "recurring.urgency_base": "goal-selector.py",
        "recurring.urgency_log_scale": "goal-selector.py",
        "recurring.urgency_max": "goal-selector.py",
        "recurring.saturation_window": "goal-selector.py",
        "recurring.saturation_max_penalty": "goal-selector.py",
        "recurring.debt_threshold": "goal-selector.py",
        "recurring.debt_bonus": "goal-selector.py",
        "strategic_scan.knowledge_staleness_days": "strategic_scan_world.py",
        "strategic_scan.concentration_threshold": "strategic_scan_world.py",
    },
}


class Refused(Exception):
    """The request is not one this command writes. Nothing was written."""


def _is_number(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    return isinstance(v, int) or math.isfinite(v)


def parse_value(raw):
    """A JSON scalar when it is one, else the text itself (`sprint`)."""
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def find_row(config_file, setting):
    """The --modifiable row whose name or path is `setting`."""
    rows, ok = config_get.modifiable(config_file)
    if not ok:
        raise Refused(rows[0]["error"])
    if not rows[0]["overrides_applied"]:
        raise Refused("no meta dir is configured, so there is nowhere to save an override")
    for row in rows[1:]:
        if setting in (row["name"], row["path"]):
            return row
    raise Refused(f"{setting} is not in the modifiable: block of {config_file}")


def checked_value(row, value):
    """`value` in the setting's own type; raises Refused when it is out of limits."""
    if row.get("values") is not None:
        if value not in row["values"]:
            raise Refused(f"{value!r} is not one of {row['values']}")
        return value
    lo, hi, current = row["min"], row["max"], row["current"]
    if not (_is_number(lo) and _is_number(hi) and _is_number(current)):
        raise Refused(f"{row['name']} has no numeric min and max to check the value against")
    if not _is_number(value):
        raise Refused(f"{value!r} is not a number")
    if not lo <= value <= hi:
        raise Refused(f"{value} is outside [{lo}, {hi}]")
    # An integer setting is one whose value and limits are all whole numbers.
    if all(isinstance(v, int) for v in (lo, hi, current)):
        if value != int(value):
            raise Refused(f"{value} is not a whole number, and {row['name']} is one")
        return int(value)
    return value


def tune(config_file, setting, raw, reason, triggered_by, session=None):
    """Returns (result dict, exit code)."""
    row = find_row(config_file, setting)
    stem, path = config_file.rsplit(".", 1)[0], row["path"]
    if path is None:
        raise Refused(f"{row['name']} matches {len(row.get('candidates', []))} keys in "
                      f"{config_file} ({row['resolution']}), so an override has no key to change")
    if path not in TAKES_EFFECT.get(stem, {}):
        raise Refused(f"{stem}.{path} is not known to be read through the overlay everywhere, "
                      f"so an override might change nothing, or only some readers of "
                      f"core/config/{config_file} (config-set.py, TAKES_EFFECT)")
    value, previous, key = checked_value(row, parse_value(raw)), row["current"], f"{stem}.{path}"
    out = {"key": key, "value": value, "previous": previous}
    if value == previous:
        return {"status": "unchanged", **out}, 0

    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    done = {"written": False, "recorded": False}
    try:
        ack = json.loads(_rt.rt_call("POST", "/v1/meta/yaml/set", body=json.dumps({
            "file": OVERRIDES, "key_path": ["overrides", key],
            "value": {"value": value, "previous": previous, "changed_date": now[:10]},
            "reason": reason}, ensure_ascii=False)))
        done["written"] = True
        out["meta_change_id"] = ack.get("meta_change_id")
        in_effect = find_row(config_file, setting)["current"]
        if in_effect != value:
            raise RuntimeError(f"read back {in_effect!r}, not {value!r}: the service may be "
                               "writing to another meta dir than this command reads")
        _rt.rt_call("POST", "/v1/meta/yaml/append", body=json.dumps({
            "file": CHANGES, "dotpath": "changes", "item": {
                "param": key, "config_file": config_file, "old_value": previous,
                "new_value": value, "reason": reason, "date": now, "session": session,
                "triggered_by": triggered_by}}, ensure_ascii=False))
        done["recorded"] = True
    except (_rt.RtError, Refused, RuntimeError, ValueError) as exc:
        detail = getattr(exc, "body", None) or str(exc)
        return {"status": "failed", **out, **done, "error": detail.strip()}, 1
    return {"status": "set", **out}, 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="config-set.sh", description=__doc__.split("\n\n")[0])
    ap.add_argument("config_file")
    ap.add_argument("setting")
    ap.add_argument("value")
    ap.add_argument("--reason", required=True)
    ap.add_argument("--triggered-by", required=True)
    ap.add_argument("--session", type=int)
    args = ap.parse_args(argv)
    config_file = args.config_file
    if "." not in config_file:
        config_file += ".yaml"
    try:
        if config_get._bad_name(config_file):
            raise Refused(f"not a core/config file name: {config_file}")
        if not args.reason.strip() or not args.triggered_by.strip():
            raise Refused("--reason and --triggered-by must say something")
        out, rc = tune(config_file, args.setting, args.value, args.reason,
                       args.triggered_by, args.session)
    except Refused as exc:
        out, rc = {"status": "refused", "error": str(exc)}, 2
    print(json.dumps(out, ensure_ascii=False, default=str))
    return rc


if __name__ == "__main__":
    sys.exit(main())
