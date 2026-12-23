#!/usr/bin/env python3
"""Gate registry parity check — recurring audit ().

Exits non-zero when a gate id fires in the telemetry window but appears
in neither `gates:` nor `pending_audit:` of core/config/gates.yaml.

Complements gate-retirement-eval.py (which prescribes actions for registered
gates) with a structural invariant: the registry must cover every id that
telemetry knows about.

Usage:
  py -3 core/scripts/gate-parity-check.py [--days N] [--output json|human]

  --days N       Look-back window in days (default 30).
  --output       json (default) or human-readable.

Exit codes:
  0  parity — every fired id is registered.
  1  drift — unregistered ids found (printed to stdout).
  2  fatal — gates.yaml missing or unparseable.

Contract: never raises on malformed firing records (skipped with stderr WARN,
same as gate-stats.py and gate-retirement-eval.py).
"""

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from _paths import META_DIR
from _gate_log import firings_paths

GATES_YAML = Path(__file__).resolve().parent.parent / "config" / "gates.yaml"


def _load_registry():
    """Load gates.yaml. Return (gate_ids, pending_audit_ids) or exit 2."""
    try:
        import yaml
    except ImportError:
        print("[gate-parity-check] FATAL: PyYAML not installed.", file=sys.stderr)
        sys.exit(2)
    if not GATES_YAML.is_file():
        print(f"[gate-parity-check] FATAL: {GATES_YAML} not found.",
              file=sys.stderr)
        sys.exit(2)
    try:
        data = yaml.safe_load(GATES_YAML.read_text(encoding="utf-8")) or {}
    except Exception as e:
        print(f"[gate-parity-check] FATAL: parse error: {e}", file=sys.stderr)
        sys.exit(2)
    gate_ids = {g["id"] for g in (data.get("gates") or []) if isinstance(g, dict) and g.get("id")}
    # pending_audit entries are script basenames; strip extension for matching.
    pa_ids = set()
    for entry in (data.get("pending_audit") or []):
        if isinstance(entry, str):
            pa_ids.add(entry.rsplit(".", 1)[0])
    return gate_ids, pa_ids


def _load_fired_ids(since):
    """Collect distinct gate ids from firing records with ts >= since."""
    fired = set()
    skipped = 0
    paths = firings_paths(META_DIR)
    for p in paths:
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    skipped += 1
                    continue
                if not isinstance(rec, dict):
                    skipped += 1
                    continue
                ts_raw = rec.get("ts")
                if not isinstance(ts_raw, str):
                    continue
                try:
                    ts = datetime.strptime(ts_raw, "%Y-%m-%dT%H:%M:%S")
                except ValueError:
                    continue
                if ts < since:
                    continue
                gid = rec.get("gate_id") or rec.get("id")
                if isinstance(gid, str) and gid:
                    fired.add(gid)
        except Exception:
            skipped += 1
            continue
    if skipped:
        print(f"[gate-parity-check] WARN: skipped {skipped} malformed "
              f"record(s)", file=sys.stderr)
    return fired


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Check that every gate id firing in telemetry is "
                    "registered in gates.yaml (gates: or pending_audit:).")
    ap.add_argument("--days", type=int, default=30,
                    help="Look-back window in days (default 30).")
    ap.add_argument("--output", default="json", choices=["json", "human"],
                    help="Output format (default json).")
    args = ap.parse_args(argv)

    since = datetime.now() - timedelta(days=args.days)
    gate_ids, pa_ids = _load_registry()
    fired = _load_fired_ids(since)
    unregistered = fired - gate_ids - pa_ids

    result = {
        "window_days": args.days,
        "evaluated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "fired_count": len(fired),
        "registered_count": len(gate_ids),
        "pending_audit_count": len(pa_ids),
        "unregistered": sorted(unregistered),
        "parity": not unregistered,
    }

    if args.output == "human":
        print(f"Gate parity check — window {args.days} days")
        print(f"  Fired ids:        {len(fired)}")
        print(f"  Registered (gates:): {len(gate_ids)}")
        print(f"  Pending audit:    {len(pa_ids)}")
        if unregistered:
            print(f"  UNREGISTERED:     {len(unregistered)}")
            for u in sorted(unregistered):
                print(f"    - {u}")
        else:
            print("  PARITY: PASS — all fired ids are registered.")
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))

    return 1 if unregistered else 0


if __name__ == "__main__":
    sys.exit(main())