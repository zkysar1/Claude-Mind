#!/usr/bin/env python3
"""Step 8's encode-or-skip decision for one goal, and its E13 chunks.

aspirations-state-update Step 8 opens with four mechanical checks before any
encoding work: (1) the investigation obligation (an Investigate/Research/...
goal, or an analysis/diagnosis/research category, with more than 500 chars of
output must encode), (2) the anti-drift override (consume the
force_tree_encoding sentinel the drift gate sets), (3) the structural skip
(under 100 chars of output, or a blocked/skipped goal), and (4) the E13 chunk
lookup (sensory_buffer entries for this goal that carry chunk_idx). The model
did these by hand, reading the whole sensory_buffer to filter it. This script
does them. Extracting precision, composing the narrative and writing the tree
stay with the model.

  --goal ID --title T --category C --status S --result-chars N [--dry-run]

Prints one JSON object:
  investigation, sentinel     the two obligations that force encoding
  force_encoding              either one held
  skip_encoding, skip_reason  the structural skip ("insufficient_output" or
                              "goal_<status>"), as before
  encode                      not skip_encoding, or force_encoding
  chunks                      this goal's E13 chunks (read only when encode
                              is true); empty means the single-bundle path
A true sentinel is cleared (wm-set "false") whatever the decision, as the
skill did; --dry-run reports it and clears nothing. An unreadable slot is
reported under "errors" and treated as absent; it never forces or skips.
Always exits 0.
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

INVESTIGATION_PREFIXES = ("Investigate", "Research", "Audit", "Analyze", "Diagnose", "Trace", "Review")
INVESTIGATION_CATEGORIES = ("analysis", "diagnosis", "research")
INVESTIGATION_MIN_CHARS = 500
SKIP_BELOW_CHARS = 100
SKIP_STATUSES = ("blocked", "skipped")


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd(script, *args)


def default_run(cmd, stdin=None):
    proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def is_investigation(title, category, result_chars):
    kind = str(title or "").startswith(INVESTIGATION_PREFIXES) or category in INVESTIGATION_CATEGORIES
    return bool(kind and result_chars > INVESTIGATION_MIN_CHARS)


def read_slot(run, slot, errors):
    rc, so, se = run(_bash("core/scripts/wm-read.sh", slot, "--json"))
    if rc != 0:
        errors.append("%s: %s" % (slot, (se or so).strip()[-200:] or "rc %d" % rc))
        return None
    try:
        return json.loads(so.strip() or "null")
    except ValueError as exc:
        errors.append("%s: not JSON (%s)" % (slot, exc))
        return None


def decide(goal, title, category, status, result_chars, dry_run=False, run=default_run):
    errors = []
    out = {"goal": goal, "investigation": is_investigation(title, category, result_chars)}

    sentinel = read_slot(run, "force_tree_encoding", errors)
    out["sentinel"] = sentinel is True or sentinel == "true"
    if out["sentinel"] and not dry_run:
        rc, so, se = run(_bash("core/scripts/wm-set.sh", "force_tree_encoding"), stdin='"false"')
        out["sentinel_cleared"] = rc == 0
        if rc != 0:
            errors.append("force_tree_encoding clear: %s" % ((se or so).strip()[-200:] or "rc %d" % rc))
    out["force_encoding"] = out["investigation"] or out["sentinel"]

    if result_chars < SKIP_BELOW_CHARS:
        out["skip_encoding"], out["skip_reason"] = True, "insufficient_output"
    elif status in SKIP_STATUSES:
        out["skip_encoding"], out["skip_reason"] = True, "goal_%s" % status
    else:
        out["skip_encoding"], out["skip_reason"] = False, None
    out["encode"] = (not out["skip_encoding"]) or out["force_encoding"]

    chunks = []
    if out["encode"]:
        buf = read_slot(run, "sensory_buffer", errors)
        if isinstance(buf, list):
            chunks = [e for e in buf
                      if isinstance(e, dict) and e.get("source_goal") == goal and "chunk_idx" in e]
        elif buf is not None:
            errors.append("sensory_buffer holds a %s, not a list" % type(buf).__name__)
    out["chunks"] = chunks
    if errors:
        out["errors"] = errors
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--title", default="")
    ap.add_argument("--category", default="")
    ap.add_argument("--status", default="")
    ap.add_argument("--result-chars", type=int, required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    print(json.dumps(decide(a.goal, a.title, a.category, a.status, a.result_chars, a.dry_run)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
