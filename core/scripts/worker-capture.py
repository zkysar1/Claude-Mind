#!/usr/bin/env python3
"""Append a worker Body's capture-lane entry with its fixed keys filled, by script.

worker-loop Phases 3.5, 3.6 and 3.66 had the model hand-type an inline
`echo '{"goal_id":...,"category":...,...}' | wm-append.sh <lane>`: goal_id and
category copied from the goal record, the prose inside shell quotes, and the
key names typed fresh each time. Improvised key names are measured: 16 of 162
live spark_capture entries (9.9%, 2026-08-16, wm.py g-115-7795) carried their
content under invented keys every reader skips. This script takes only the
content fields, fills goal_id and category, checks the lane's documented
shape, and appends.

Lane shapes (from worker-loop SKILL.md; goal_id and category are filled here):
  spark     spark_capture     observation (text), sq_trigger (sq-NNN or null)
  exp       exp_capture       execution_summary (text), outcome_class (deep|routine),
                              key_decisions [text], surprise_level (0-10),
                              verbatim_anchors [text]
  encoding  encoding_capture  fact (text), evidence (text),
                              suggested_node (text or null), supersedes (text or null)
Every lane also takes load_bearing: true (g-306-293). Any other key is refused,
naming the allowed set, so content never lands under a name no reader keys on.

category comes from --category, else from the goal record
(aspirations-query.sh --goal-field id G --full).

Usage: worker-capture.py --lane spark|exp|encoding --goal G [--category C]
                         --fields-file F|- [--dry-run]
rc: 0 appended (or would be, with --dry-run), 1 the append failed, 2 a bad
entry or no category. Prints {"lane", "slot", "entry"} or {"error"}.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

# guard-4061 (): the owner's personal address may enter a durable
# store only in SHAPE form. The alerts lane masks mechanically at its writer
# (alert_dedup.redact_user_email); the encoding/exp/spark capture lanes had no
# writer-side mask, so a hand-composed entry could carry the full address. The
# capture writer now runs every content string through odc.redact() at build
# time: the owner address is shaped, credential shapes are replaced, and the
# work/role addresses (guard-4061 permits them) pass through untouched.
try:
    import outbound_data_class as odc
except ImportError:  # fail-open on a framework import, like the gate itself
    odc = None

TIMEOUT = 60
SQ_RE = re.compile(r"^sq-(c?\d+)$")
TEXT, TEXT_OR_NULL, TEXT_LIST = "text", "text or null", "list of text"

LANES = {
    "spark": ("spark_capture", {"observation": TEXT, "sq_trigger": "sq",
                                "premise_carry": "goal-id"}),
    "exp": ("exp_capture", {"execution_summary": TEXT, "outcome_class": "outcome",
                            "key_decisions": TEXT_LIST, "surprise_level": "surprise",
                            "verbatim_anchors": TEXT_LIST}),
    "encoding": ("encoding_capture", {"fact": TEXT, "evidence": TEXT,
                                      "suggested_node": TEXT_OR_NULL, "supersedes": TEXT_OR_NULL}),
}
OPTIONAL_NULL = {"sq_trigger", "premise_carry", "suggested_node", "supersedes"}


def _text(v):
    return isinstance(v, str) and bool(v.strip())


def check_field(name, kind, v):
    """None when v fits kind, else the reason."""
    if kind == TEXT:
        return None if _text(v) else "must be non-empty text"
    if kind == TEXT_OR_NULL:
        return None if v is None or _text(v) else "must be text or null"
    if kind == TEXT_LIST:
        return None if isinstance(v, list) and all(_text(x) for x in v) else "must be a list of text"
    if kind == "sq":
        return None if v is None or (isinstance(v, str) and SQ_RE.match(v.strip())) else "must be sq-NNN or null"
    if kind == "goal-id":
        return None if v is None or (isinstance(v, str) and re.match(r"^g-\d+-\d+$", v.strip())) else "must be a goal-id (g-NNN-NNNNN) or null"
    if kind == "outcome":
        return None if v in ("deep", "routine") else "must be deep or routine"
    if kind == "surprise":
        ok = isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 10
        return None if ok else "must be a whole number from 0 to 10"
    return f"unknown kind {kind}"


def _redact_content(text, owner_email):
    """Every content string a capture entry carries goes through here before it
    lands (guard-4061, g-115-16345): the owner's personal address is shaped and
    credential shapes replaced. Fail-open: with no odc, no owner email, or a
    non-string, the text passes unchanged — the PII gate still stands behind."""
    if odc is None or not isinstance(text, str) or not text:
        return text
    return odc.redact(text, user_email=owner_email or "")


def build_entry(lane, goal_id, category, fields, owner_email=""):
    """The entry to append; ValueError naming every problem. Every content
    string passes through odc.redact() (guard-4061 / g-115-16345): the owner's
    personal address is shaped, credential shapes are replaced, and a string
    that redacts to empty is refused, so a PII-only entry never lands."""
    if not isinstance(fields, dict):
        raise ValueError("fields must be a JSON object")
    _slot, shape = LANES[lane]
    allowed = set(shape) | {"load_bearing"}
    problems = []
    extra = sorted(set(fields) - allowed - {"goal_id", "category"})
    if extra:
        problems.append(f"unknown key(s) {extra}; {lane} takes {sorted(allowed)}")
    entry = {"goal_id": goal_id, "category": category}
    for name, kind in shape.items():
        if name not in fields and name in OPTIONAL_NULL:
            entry[name] = None
            continue
        if name not in fields:
            problems.append(f"{name} is missing ({kind})")
            continue
        why = check_field(name, kind, fields[name])
        if why:
            problems.append(f"{name} {why}")
        else:
            v = fields[name]
            if isinstance(v, str):
                v = _redact_content(v, owner_email)
                if not v:
                    problems.append(f"{name} redacts to empty (guard-4061); give it content")
                    continue
            elif isinstance(v, list):
                v = [_redact_content(x, owner_email) for x in v]
            entry[name] = v.strip() if isinstance(v, str) else v
    if "load_bearing" in fields:
        if fields["load_bearing"] is True:
            entry["load_bearing"] = True
        elif fields["load_bearing"] is not False:
            problems.append("load_bearing must be true (or left out)")
    if problems:
        raise ValueError("; ".join(problems))
    return entry


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, timeout=TIMEOUT)


def goal_category(goal_id):
    """The goal record's category, or None when it cannot be read."""
    try:
        p = _run("aspirations-query.sh", "--goal-field", "id", goal_id, "--full")
        rows = json.loads(p.stdout) if p.returncode == 0 else None
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None
    if not isinstance(rows, list):
        return None
    live = [r for r in rows if isinstance(r, dict) and r.get("status") != "superseded"]
    cat = live[0].get("category") if live else None
    return cat.strip() if _text(cat) else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--lane", required=True, choices=sorted(LANES))
    ap.add_argument("--goal", required=True)
    ap.add_argument("--category")
    ap.add_argument("--fields-file", required=True, help='JSON object of content fields, or "-" for stdin')
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    def fail(msg, rc=2):
        print(json.dumps({"error": msg}))
        return rc

    try:
        raw = sys.stdin.read() if a.fields_file == "-" else Path(a.fields_file).read_text(encoding="utf-8")
        fields = json.loads(raw)
    except (OSError, ValueError) as e:
        return fail(f"fields unreadable: {e}")
    category = a.category.strip() if _text(a.category) else goal_category(a.goal)
    if not category:
        return fail(f"no category: the record of {a.goal} could not be read; pass --category")
    try:
        owner = odc.owner_email() if odc is not None else ""
    except Exception:  # fail-open: an unreadable owner email shapes nothing
        owner = ""
    try:
        entry = build_entry(a.lane, a.goal, category, fields, owner_email=owner or "")
    except ValueError as e:
        return fail(str(e))
    slot = LANES[a.lane][0]
    if not a.dry_run:
        try:
            p = _run("wm-append.sh", slot, stdin=json.dumps(entry, ensure_ascii=False))
        except (OSError, subprocess.TimeoutExpired) as e:
            return fail(f"append failed: {e}", 1)
        if p.returncode != 0:
            return fail(f"append failed: {((p.stderr or p.stdout).strip()[:200] or p.returncode)}", 1)
    print(json.dumps({"lane": a.lane, "slot": slot, "entry": entry, "dry_run": a.dry_run}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
