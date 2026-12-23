#!/usr/bin/env python3
"""config-get: read named keys from one core/config/*.yaml, with meta overrides.

Skills used to "Read core/config/aspirations.yaml -> max_active", which loads a
whole config file (aspirations.yaml is about 240 KB) to pull out one or two
values, and skips meta/config-overrides.yaml, so an override set with
meta-set.sh never reached the skill. This script prints just the keys asked for,
read through _config_overlay.merged_config, as one JSON object.

Usage:
    config-get.sh <config-file> <dotted.key> [<dotted.key> ...]

<config-file> is a file name in core/config/, with or without `.yaml`.
A dotted key walks nested maps. A map key that itself holds dots, like the
`convention_learning.promotion_top_n` entries under `modifiable:`, matches too:
at each level the longest run of segments that names a key wins, so
`modifiable.convention_learning.promotion_top_n.default` reads that bound's
default. A key that is not there comes back null and is listed in "missing";
the caller applies its own default. Exit 0 when the file was read, 2 when the
file name is bad or the file can't be read.
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_MISSING = object()


def lookup(node, parts):
    """Value at the dotted path `parts` under `node`, or _MISSING."""
    if not parts:
        return node
    if not isinstance(node, dict):
        return _MISSING
    for i in range(len(parts), 0, -1):
        key = ".".join(parts[:i])
        if key in node:
            found = lookup(node[key], parts[i:])
            if found is not _MISSING:
                return found
    return _MISSING


def _load(config_file):
    """(config, overrides_applied). With no meta dir configured there are no
    overrides to apply, so the base file is the whole answer."""
    import _config_overlay
    if _config_overlay.META_DIR is None:
        from _yaml_load import safe_load
        with open(_config_overlay.CONFIG_DIR / config_file, encoding="utf-8") as f:
            return safe_load(f) or {}, False
    return _config_overlay.merged_config(config_file), True


def get(config_file, keys, load=None):
    """Return {"file", "overrides_applied", "values", "missing"} for `keys`."""
    cfg, applied = (load or _load)(config_file)
    cfg = cfg or {}
    values, missing = {}, []
    for key in keys:
        found = lookup(cfg, [p for p in key.split(".") if p != ""])
        if found is _MISSING:
            values[key] = None
            missing.append(key)
        else:
            values[key] = found
    return {"file": config_file, "overrides_applied": applied,
            "values": values, "missing": missing}


def _bad_name(name):
    return (not name.endswith((".yaml", ".yml")) or "/" in name or "\\" in name
            or name.startswith("."))


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 2 or args[0] in ("-h", "--help"):
        print("usage: config-get.sh <config-file> <dotted.key> [<dotted.key> ...]",
              file=sys.stderr)
        return 2
    config_file, keys = args[0], args[1:]
    if "." not in config_file:
        config_file += ".yaml"  # a bare stem names core/config/<stem>.yaml
    if _bad_name(config_file):
        print(json.dumps({"error": f"not a core/config file name: {config_file}"}))
        return 2
    try:
        out = get(config_file, keys)
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}))
        return 2
    except Exception as exc:  # a YAML parse error is not a ValueError
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}))
        return 2
    print(json.dumps(out, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
