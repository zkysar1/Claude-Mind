#!/usr/bin/env python3
"""sentinel-dispatch-close.py: close a consumption-aware sentinel after its dispatch, in one call.

Four precheck sentinels (force_tree_maintain, force_evolution_finalize,
fresh_eyes_dispatch_pending, force_metric_encoding_pending) end the same way
after their consumer runs, and the model did each by hand:

  1. stamp the paired dispatch slot with the time, FIRST, so an interrupt leaves
     the safe direction (stale-sentinel-canary keys on that stamp ADVANCING to
     tell "consumer kept up" from "consumer bypassed", g-115-1553);
  2. for fresh-eyes, emit the durable dispatch-observation gate-log row built
     from the sentinel's payload (g-115-5323), BEFORE the clear;
  3. clear the sentinel through verified-wm-set.sh (write, read back, retry
     once, loud on failure; g-115-3698).

The dispatch slot comes from _sentinel_registry.consumption_aware_map(), the
same map the canary reads, so the pairing cannot drift from it.

Usage:
  sentinel-dispatch-close.sh --slot SLOT
      [--observe GATE_ID --caller TEXT [--extra-keys k1,k2,...]]

--observe reads the sentinel's payload BEFORE clearing it and logs
`gate-log.sh GATE_ID pass --caller TEXT --trigger <payload.reason>
--extra-json {k: payload.get(k) for k in extra keys}`; a key the payload lacks
is passed as null (absence is a reading too, e.g. merged_payloads unmerged).

Prints {"slot", "dispatch_slot", "stamped", "observed", "cleared", "errors"}
and exits 0; exit 2 for a slot that has no dispatch pairing.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


# The clear is `verified-wm-set.sh <slot>` with null on stdin. The slots this
# closes are the consumption-aware ones the precheck and iteration-close digests
# hand it, so their clears are named here for the signal-lifecycle gate:
#   verified-wm-set.sh force_tree_maintain
#   verified-wm-set.sh force_evolution_finalize
#   verified-wm-set.sh fresh_eyes_dispatch_pending
#   verified-wm-set.sh force_metric_encoding_pending
def dispatch_slot_for(slot):
    from _sentinel_registry import consumption_aware_map
    return consumption_aware_map().get(slot)


def _payload(run, slot):
    rc, out, _ = run("wm-read.sh", slot)
    if rc != 0:
        return None
    try:
        p = json.loads((out or "").strip() or "null")
    except ValueError:
        return None
    return p if isinstance(p, dict) else None


def close(slot, dispatch_slot, run=_run, observe=None, caller="", extra_keys=(), now=None):
    res = {"slot": slot, "dispatch_slot": dispatch_slot, "stamped": False,
           "observed": False, "cleared": False, "errors": []}
    stamp = (now or datetime.now()).strftime("%Y-%m-%dT%H:%M:%S")
    # 1. Stamp first: wm-set.sh <dispatch_slot>.
    rc, out, err = run("wm-set.sh", dispatch_slot, stdin=json.dumps(stamp))
    if rc == 0:
        res["stamped"] = True
    else:
        res["errors"].append("wm-set.sh %s exit %s: %s" % (dispatch_slot, rc, (err or out or "").strip()[:120]))
    # 2. Observation row, from the payload, before the clear.
    if observe:
        p = _payload(run, slot) or {}
        extra = {k: p.get(k) for k in extra_keys}
        args = [observe, "pass", "--caller", caller, "--trigger", str(p.get("reason") or ""),
                "--extra-json", json.dumps(extra)]
        rc, out, err = run("gate-log.sh", *args)
        if rc == 0:
            res["observed"] = True
        else:
            res["errors"].append("gate-log.sh exit %s: %s" % (rc, (err or out or "").strip()[:120]))
    # 3. Verified clear: echo null | verified-wm-set.sh <slot>.
    rc, out, err = run("verified-wm-set.sh", slot, stdin="null")
    if rc == 0:
        res["cleared"] = True
    else:
        res["errors"].append("verified-wm-set.sh %s exit %s: %s" % (slot, rc, (err or out or "").strip()[:120]))
    return res


def main(argv=None, run=_run):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--slot", required=True)
    ap.add_argument("--observe", default=None, help="gate id for the dispatch-observation row")
    ap.add_argument("--caller", default="")
    ap.add_argument("--extra-keys", default="", help="comma-separated payload keys for --extra-json")
    a = ap.parse_args(argv)
    ds = dispatch_slot_for(a.slot)
    if not ds:
        print(json.dumps({"slot": a.slot, "errors": ["no consumption-aware dispatch slot for %s "
                          "(_sentinel_registry.consumption_aware_map)" % a.slot]}))
        return 2
    keys = [k for k in a.extra_keys.split(",") if k]
    print(json.dumps(close(a.slot, ds, run, a.observe, a.caller, keys)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
