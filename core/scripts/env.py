#!/usr/bin/env python3
"""Secrets & credentials engine for .env.example / .env.local management.

All shell scripts are thin wrappers around this. Subcommands managed via argparse.
"""

import argparse
import json
import re
import sys
from pathlib import Path

# Ensure stdout/stderr handle unicode on all platforms (Windows cp1252 fix)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from _paths import PROJECT_ROOT

EXAMPLE_PATH = PROJECT_ROOT / ".env.example"
LOCAL_PATH = PROJECT_ROOT / ".env.local"

# Category header pattern: # --- Category Name ---
CATEGORY_RE = re.compile(r"^#\s*---\s*(.+?)\s*---\s*$")
# Key entry pattern: # KEY=  or # KEY=  # description  or KEY=value
#
# The name class is [A-Za-z_][A-Za-z0-9_]* — the ACTUAL shell/dotenv rule, where
# a lowercase letter and a leading underscore are both legal. Do NOT "tighten"
# this back to [A-Z][A-Z0-9_]*: an uppercase-only class does not reject a
# lowercase key, it SILENTLY SKIPS it — parse_local()/parse_example() just omit
# the entry and return an empty value, with no error raised. Nine live
# credentials sat invisible that way in a downstream deployment's .env.local
# (found 2026-07-26, fixed there first and back-ported here as ).
# Widening is regression-free by measurement, not by argument: a before/after
# census over the real .env.example and .env.local gained the lowercase class
# and lost ZERO keys, and prose comments stay unmatched because the commented
# form still requires `=` followed only by optional whitespace or a `#` comment
# (`# TODO=fix` matches neither pattern).
COMMENTED_KEY_RE = re.compile(r"^#\s*([A-Za-z_][A-Za-z0-9_]*)=\s*(?:#\s*(.*))?$")
ACTIVE_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")


def parse_example():
    """Parse .env.example into a list of {key, description, category}."""
    if not EXAMPLE_PATH.exists():
        return []

    entries = []
    current_category = "Uncategorized"

    with open(EXAMPLE_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\r\n")

            # Category header
            m = CATEGORY_RE.match(line)
            if m:
                current_category = m.group(1).strip()
                continue

            # Commented key entry: # KEY=  or # KEY=  # description
            m = COMMENTED_KEY_RE.match(line)
            if m:
                key = m.group(1)
                desc = (m.group(2) or "").strip()
                entries.append({
                    "key": key,
                    "description": desc,
                    "category": current_category,
                })
                continue

            # Active key entry (uncommented in example — rare but possible)
            m = ACTIVE_KEY_RE.match(line)
            if m:
                key = m.group(1)
                entries.append({
                    "key": key,
                    "description": "",
                    "category": current_category,
                })
                continue

    return entries


def parse_local():
    """Parse .env.local into a dict of {KEY: value}."""
    if not LOCAL_PATH.exists():
        return {}

    values = {}
    with open(LOCAL_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\r\n")

            # Skip comments and blank lines
            if not line or line.startswith("#"):
                continue

            m = ACTIVE_KEY_RE.match(line)
            if m:
                key = m.group(1)
                val = m.group(2).strip()
                # Strip surrounding quotes
                if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                    val = val[1:-1]
                values[key] = val

    return values


# --- Registry fallback () ----------------------------------------
# The environment registry (core/config/environments/<ENVIRONMENT_ID>.yaml) is
# the source of truth for the five storage keys.  The daemon derives them in
# mind_api/src/__main__.py::_apply_environment_registry and the bare-Python lane
# in core/scripts/storage_backend.py::_apply_registry_defaults.  This module's
# `value` and `has` subcommands historically read ONLY .env.local, so a box
# configured the registry-native way — ENVIRONMENT_ID only — left them unable to
# resolve any of the five storage keys.  Fill the gaps from the registry using
# the SAME canonical map (storage_backend.REGISTRY_KEY_TO_ENV) so the two lanes
# cannot drift; held in lockstep by
# core/scripts/tests/test_env_registry_fallback_lockstep.py.
#
# setdefault semantics: an explicit env var — a test pin (guard-955), a launch-
# env override, or a .env.local value — WINS; only the unset ones take the
# registry's.  FAIL-OPEN: a missing, path-shaped, or unparseable registry simply
# returns no value and changes no exit code, because this module is reached from
# thin wrappers that must never become the thing that breaks them.

def _registry_env_value(env_var: str) -> str:
    """Resolve one storage env var from the environment registry, or "" if absent.

    Returns the value only when ALL of these hold:
      - ENVIRONMENT_ID is set and is a bare id (not path-shaped)
      - core/config/environments/<ENVIRONMENT_ID>.yaml exists and parses
      - the registry maps a key that corresponds to *env_var*
    Otherwise returns "" (fail-open, silent — this is a read-only lookup).
    """
    return _registry_lookup(env_var)[0]


def _registry_lookup(env_var: str) -> tuple:
    """Return (value, reason) for *env_var* from the environment registry.

    *reason* is None when the registry answered (with a value, or cleanly
    without one: ENVIRONMENT_ID unset, a key the registry never maps, or a key
    the registry omits).  It names the failure when the registry COULD supply
    this key but could not be read, so `has` with several keys reports that
    key as unknown rather than false.  *value* is "" whenever reason is set,
    exactly what _registry_env_value has always returned on those paths.
    """
    from pathlib import Path as _P
    import os as _os

    env_id = _os.environ.get("ENVIRONMENT_ID", "").strip()
    if not env_id:
        return "", None

    # Import the canonical map — the SAME dict the daemon and storage_backend
    # use.  Re-declaring it here would be a third divergent copy.
    try:
        from storage_backend import REGISTRY_KEY_TO_ENV
    except Exception as exc:
        return "", f"registry key map not importable: {type(exc).__name__}"

    reg_keys = [k for k, mapped in REGISTRY_KEY_TO_ENV.items() if mapped == env_var]
    if not reg_keys:
        return "", None  # the registry never supplies this key

    # Path-shaped guard: "../environments/real" would load another environment's
    # registry.  Same check as storage_backend._apply_registry_defaults.
    if env_id != _P(env_id).name or env_id in (".", ".."):
        return "", "ENVIRONMENT_ID is path-shaped"

    # The registry lives in the CODE root (where core/ lives).  Use
    # PROJECT_ROOT from _paths (already imported at module top).
    reg_file = PROJECT_ROOT / "core" / "config" / "environments" / f"{env_id}.yaml"
    if not reg_file.is_file():
        return "", f"registry {env_id}.yaml not found"

    try:
        from _yaml_load import safe_load as _safe_load
        data = _safe_load(reg_file.read_text(encoding="utf-8")) or {}
    except Exception as exc:
        return "", f"registry {env_id}.yaml unreadable: {type(exc).__name__}"

    if not isinstance(data, dict):
        return "", f"registry {env_id}.yaml is not a mapping"

    for reg_key in reg_keys:
        val = data.get(reg_key)
        if val is None or str(val).strip() == "":
            continue  # registry omits this key (a local backend has no bucket)
        return str(val).strip(), None

    return "", None


# --- Subcommands ---

def cmd_status(_args):
    """All keys from .env.example with present/missing status."""
    entries = parse_example()
    local = parse_local()

    result = []
    for entry in entries:
        key = entry["key"]
        val = local.get(key, "")
        result.append({
            "key": key,
            "description": entry["description"],
            "category": entry["category"],
            "present": bool(val),
        })

    print(json.dumps(result, indent=2))


def cmd_missing(_args):
    """Keys in example but missing/empty in local."""
    entries = parse_example()
    local = parse_local()

    missing = [e["key"] for e in entries if not local.get(e["key"], "")]
    print(json.dumps(missing))


def cmd_has(args):
    """Check if key exists and is non-empty.

    Resolution order (setdefault semantics, g-115-16295):
      1. .env.local value (parse_local)
      2. environment registry (via REGISTRY_KEY_TO_ENV)
    An explicit env var is NOT consulted here — this subcommand answers
    "is this key configured for this box?", not "what is the process env?".

    With several keys (`has A B`), see _cmd_has_many.  Presence only: no
    value is ever printed.
    """
    more = getattr(args, "more", None) or []
    if more:
        _cmd_has_many([args.key] + list(more))
    local = parse_local()
    val = local.get(args.key, "")
    if not val:
        val = _registry_env_value(args.key)
    if val:
        print("true")
        sys.exit(0)
    else:
        print("false")
        sys.exit(1)


def _cmd_has_many(keys):
    """`has A B ...`: one line per key, `<KEY>: true`, `<KEY>: false` or
    `<KEY>: unknown (<reason>)`, in the order given.

    A key is unknown, never false, when the source that could hold it could not
    be read: .env.local exists but cannot be parsed, or the registry could
    supply this key and its read failed (_registry_lookup's reason).

    Exit 0 when every key is true; 1 when any key is false (one is certainly
    missing); else 2 when any key is unknown.  So any non-zero exit means "not
    every key is known to be present".  The rc contract matches
    box_capability_probe's reading of `has`: 0 present, 1 absent, other unknown.
    """
    local_reason = None
    try:
        local = parse_local()
    except Exception as exc:
        local, local_reason = {}, f".env.local unreadable: {type(exc).__name__}"

    states = []
    for key in keys:
        if local.get(key, ""):
            state = "true"
        else:
            val, reg_reason = _registry_lookup(key)
            reason = local_reason or reg_reason
            if val:
                state = "true"
            elif reason:
                state = f"unknown ({reason})"
            else:
                state = "false"
        states.append(state)
        print(f"{key}: {state}")

    if "false" in states:
        sys.exit(1)
    if any(st.startswith("unknown") for st in states):
        sys.exit(2)
    sys.exit(0)


def cmd_value(args):
    """Return raw value for a key.

    Resolution order (setdefault semantics, g-115-16295):
      1. .env.local value (parse_local)
      2. environment registry (via REGISTRY_KEY_TO_ENV)
    An explicit env var is NOT consulted here — this subcommand answers
    "what is configured for this box?", not "what is the process env?".
    """
    local = parse_local()
    val = local.get(args.key, "")
    if not val:
        val = _registry_env_value(args.key)
    if val:
        print(val)
        sys.exit(0)
    else:
        print(f"ERROR: Key {args.key} not found or empty in .env.local or registry", file=sys.stderr)
        sys.exit(1)


def cmd_register(args):
    """Add key entry to .env.example (idempotent)."""
    # Check if key already exists
    entries = parse_example()
    for entry in entries:
        if entry["key"] == args.key:
            print(f"Key {args.key} already registered in .env.example")
            sys.exit(0)

    # Append to .env.example under # --- Custom --- section or at end
    desc_comment = f"  # {args.description}" if args.description else ""
    new_line = f"# {args.key}={desc_comment}\n"

    if not EXAMPLE_PATH.exists():
        print("ERROR: .env.example does not exist", file=sys.stderr)
        sys.exit(1)

    content = EXAMPLE_PATH.read_text(encoding="utf-8")

    # Try to insert before the last blank line or at end
    # Look for "# --- Custom ---" section
    custom_marker = "# --- Custom ---"
    if custom_marker in content:
        # Insert after the custom section header and any existing entries there
        lines = content.split("\n")
        insert_idx = None
        for i, line in enumerate(lines):
            if custom_marker in line:
                insert_idx = i + 1
                # Skip any comment lines immediately after the header
                while insert_idx < len(lines) and (
                    lines[insert_idx].startswith("#") and not CATEGORY_RE.match(lines[insert_idx])
                ):
                    insert_idx += 1
                break

        if insert_idx is not None:
            lines.insert(insert_idx, new_line.rstrip("\n"))
            content = "\n".join(lines)
            if not content.endswith("\n"):
                content += "\n"
            EXAMPLE_PATH.write_text(content, encoding="utf-8")
            print(f"Registered {args.key} in .env.example under Custom section")
            sys.exit(0)

    # Fallback: append at end
    with open(EXAMPLE_PATH, "a", encoding="utf-8") as f:
        f.write(new_line)

    print(f"Registered {args.key} in .env.example")


# --- Main ---

def main():
    parser = argparse.ArgumentParser(description="Secrets & credentials engine")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("status", help="All keys with present/missing status")
    sub.add_parser("missing", help="Keys missing from .env.local")

    has_p = sub.add_parser("has", help="Check if key exists and is non-empty")
    has_p.add_argument("key", help="Key name (UPPER_SNAKE_CASE)")
    has_p.add_argument("more", nargs="*", help="More keys: one '<KEY>: true|false|unknown (<reason>)' line each")

    val_p = sub.add_parser("value", help="Return raw value for a key")
    val_p.add_argument("key", help="Key name (UPPER_SNAKE_CASE)")

    reg_p = sub.add_parser("register", help="Add key to .env.example")
    reg_p.add_argument("key", help="Key name (UPPER_SNAKE_CASE)")
    reg_p.add_argument("description", nargs="?", default="", help="Description")

    args = parser.parse_args()

    if args.command == "status":
        cmd_status(args)
    elif args.command == "missing":
        cmd_missing(args)
    elif args.command == "has":
        cmd_has(args)
    elif args.command == "value":
        cmd_value(args)
    elif args.command == "register":
        cmd_register(args)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
