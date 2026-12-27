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

    config-get.sh --modifiable <config-file> [<config-file> ...]

Read-only list of every tunable setting, for evolve step 0.5 (which used to
page through about 329 KB of YAML by hand). Prints JSON lines: per file a
header {file, modifiable: N, overrides_applied}, then one row per entry of its
top-level `modifiable:` block: {file, name, min, max, default, resolution,
path, current, override_key}, plus `step` or `values` when the entry has one
and `raw` when it is not a map. A file with no block says `modifiable: 0`.

A modifiable name is often not a key in the file, so each row says how it was
matched against the base file's key paths outside `modifiable`, `initial_state`
and `structural_modifiable`:
  direct     the name's dotted segments are a path (`recurring.urgency_max`);
  suffix     they end exactly one path (`K_max` -> `config.K_max`);
  ambiguous  they end two or more paths, listed in `candidates`;
  none       no path ends in them (skill-gaps `max_skills`: its live value is
             config.max_skills in .claude/skills/_tree.yaml).
`path` and `current` are set only for direct and suffix; `current` is read from
the meta-overlaid config, so it is the value in effect. No value is guessed for
ambiguous or none: read that file by hand. `override_key` is the key
config-overrides.yaml holds for the row (`<stem>.<path>`, a candidate's, or
`<stem>.<name>`), else null; on a none or ambiguous row a `<stem>.<name>` key
changes nothing, since _config_overlay._apply_override only replaces a key that
exists. With no meta dir, overrides_applied is false and override_key is null.

A file that can't be read or parsed is one row {file, error: "<file>: not read
(<reason>)", resolution: "unknown"}. If config-overrides.yaml can't be read, the
header carries that error and every row of the file is `unknown` with current
null. Either way the exit is 2, never an empty list.

Example of reading a row: skill-gaps `max_skills` is {min: 10, max: 100,
default: 100}. Its modifiable max equals its default, so the cap is
ratchet-down only and a raise is out of bounds (g-115-5533). That is
deliberate: every skill's name and description loads into the system prompt,
forging adds and nothing subtracts, and a ceiling that can only tighten is the
counter-pressure (learning-philosophy.md rule 5). Evolve's tuning line used to
say "increase if quality is high"; measured 2026-08-23, 127 skill dirs against
the cap of 100.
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


_NOT_SETTINGS = ("modifiable", "initial_state", "structural_modifiable")


def _key_paths(node, prefix=()):
    """Every key path in `node`, skipping the top-level _NOT_SETTINGS sections."""
    out = []
    if isinstance(node, dict):
        for k, v in node.items():
            if not prefix and k in _NOT_SETTINGS:
                continue
            path = prefix + (str(k),)
            out.append(path)
            out.extend(_key_paths(v, path))
    return out


def _at(node, path):
    for p in path:
        if not isinstance(node, dict) or p not in node:
            return _MISSING
        node = node[p]
    return node


def resolve(name, paths):
    """(resolution, path tuple or None, candidates) for one modifiable name."""
    parts = tuple(str(name).split("."))
    if parts in paths:
        return "direct", parts, []
    hits = [p for p in paths if len(p) > len(parts) and p[-len(parts):] == parts]
    if len(hits) == 1:
        return "suffix", hits[0], []
    return ("ambiguous" if hits else "none"), None, hits


def _read_overlay(config_file, base):
    """(merged config, override map or None, overrides_applied); raises when
    config-overrides.yaml can't be read or parsed."""
    import _config_overlay
    if _config_overlay.META_DIR is None:
        return base, None, False
    from _yaml_load import safe_load
    path = _config_overlay.META_DIR / "config-overrides.yaml"
    overrides = {}
    if path.exists():
        with open(path, encoding="utf-8") as f:
            doc = safe_load(f) or {}
        overrides = doc.get("overrides", {}) or {}
        if not isinstance(overrides, dict):
            raise ValueError("overrides: is not a map")
    return _config_overlay.merged_config(config_file), overrides, True


def modifiable(config_file):
    """(rows, ok) for one file's `modifiable:` block. ok is False when the
    file or config-overrides.yaml could not be read."""
    import _config_overlay
    from _yaml_load import safe_load
    try:
        with open(_config_overlay.CONFIG_DIR / config_file, encoding="utf-8") as f:
            base = safe_load(f) or {}
        if not isinstance(base, dict):
            raise ValueError("not a map")
        block = base.get("modifiable") or {}
        if not isinstance(block, dict):
            raise ValueError("modifiable: is not a map")
    except Exception as exc:  # a YAML parse error is not a ValueError
        return [{"file": config_file, "resolution": "unknown",
                 "error": f"{config_file}: not read ({type(exc).__name__}: {exc})"}], False
    head = {"file": config_file, "modifiable": len(block)}
    try:
        merged, overrides, applied = _read_overlay(config_file, base)
        head["overrides_applied"] = applied
        error = None
    except Exception as exc:
        merged, overrides = None, None
        error = f"config-overrides.yaml: not read ({type(exc).__name__}: {exc})"
        head["error"] = error
    stem = config_file.rsplit(".", 1)[0]
    paths = _key_paths(base)
    rows = [head]
    for name, entry in block.items():
        row = {"file": config_file, "name": name}
        bounds = entry if isinstance(entry, dict) else {}
        for k in ("min", "max", "default"):
            row[k] = bounds.get(k)
        for k in ("step", "values"):
            if k in bounds:
                row[k] = bounds[k]
        if not isinstance(entry, dict):
            row["raw"] = entry
        resolution, path, candidates = resolve(name, paths)
        row["resolution"] = "unknown" if error else resolution
        row["path"] = ".".join(path) if path else None
        current = _at(merged, path) if (path and merged is not None) else _MISSING
        row["current"] = None if current is _MISSING else current
        if candidates:
            row["candidates"] = [".".join(c) for c in candidates]
        keys = [".".join(path)] if path else [".".join(c) for c in candidates] + [str(name)]
        found = [f"{stem}.{k}" for k in keys if overrides and f"{stem}.{k}" in overrides]
        row["override_key"] = found[0] if found else None
        rows.append(row)
    return rows, error is None


def main_modifiable(files):
    ok = True
    for name in files:
        if "." not in name:
            name += ".yaml"
        if _bad_name(name):
            rows, good = [{"file": name, "resolution": "unknown",
                           "error": f"{name}: not read (not a core/config file name)"}], False
        else:
            rows, good = modifiable(name)
        ok = ok and good
        for row in rows:
            print(json.dumps(row, ensure_ascii=False, default=str))
    return 0 if ok else 2


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["--modifiable"] and len(args) > 1:
        return main_modifiable(args[1:])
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
