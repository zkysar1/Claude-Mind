#!/usr/bin/env python3
"""Run every `/forge-skill check` audit in one call and print one JSON verdict.

`/forge-skill check` used to list its checks as prose and leave the model to
read world/forged-skills.yaml, meta/skill-gaps.yaml and the tree by hand,
compare them. Most of those checks already exist as scripts; this runs them
and does the two the scripts do not:

  sub-audits (run as they stand, rc 0 pass / 1 fail / other error):
    tagging       audit-forged-skill-tagging.sh: registry <-> `forged: true`
                  SKILL.md tags, both ways (orphan dirs, registered-but-absent)
    forge_claims  audit-skill-gap-forge-claims.py: forged gaps have an artifact,
                  every gap_ref names a gap, present bodies are git-tracked
    gaps_schema   skill-gaps-validate.sh: skill-gaps.yaml structure and statuses
  own checks:
    forged_by     every registry entry names who forged it
    tree          each entry's `parent` tree node is at EXPLOIT or MASTER

Prints {verdict, checks, findings}; verdict is ok, warn (tree notes only) or
fail. Exit 0 for ok/warn, 1 for fail, 2 when a store cannot be read.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import yaml

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from _runtime_bash import BASH  # noqa: E402

PROJECT_ROOT = SCRIPTS.parent.parent
MATURE = ("EXPLOIT", "MASTER")
SUB_AUDITS = (
    ("tagging", [BASH, "core/scripts/audit-forged-skill-tagging.sh"]),
    ("forge_claims", [sys.executable, "core/scripts/audit-skill-gap-forge-claims.py"]),
    ("gaps_schema", [BASH, "core/scripts/skill-gaps-validate.sh"]),
)


def _run(cmd):
    p = subprocess.run(cmd, cwd=str(PROJECT_ROOT), capture_output=True, text=True)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def _tail(text, n=12):
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    return lines[-n:]


def sub_audits(run):
    checks = []
    for name, cmd in SUB_AUDITS:
        rc, out = run(cmd)
        status = "pass" if rc == 0 else "fail" if rc == 1 else "error"
        checks.append({"name": name, "status": status, "rc": rc, "output": _tail(out)})
    return checks


def check_forged_by(skills):
    return [f"{name}: missing forged_by" for name, e in sorted(skills.items())
            if not (isinstance(e, dict) and e.get("forged_by"))]


def check_tree(skills, run):
    notes = []
    levels = {}
    for name, e in sorted(skills.items()):
        parent = e.get("parent") if isinstance(e, dict) else None
        if not parent:
            notes.append(f"{name}: no parent node to check")
            continue
        if parent not in levels:
            rc, out = run([BASH, "core/scripts/tree-read.sh", "--node", str(parent)])
            try:
                levels[parent] = json.loads(out).get("capability_level") if rc == 0 else None
            except (ValueError, AttributeError):
                levels[parent] = None
        level = levels[parent]
        if level is None:
            notes.append(f"{name}: parent node {parent} not readable in the tree")
        elif str(level).upper() not in MATURE:
            notes.append(f"{name}: parent node {parent} is at {level}, below EXPLOIT")
    return notes


def load_stores(run):
    rc, out = run([BASH, "core/scripts/world-cat.sh", "forged-skills.yaml"])
    if rc != 0:
        raise RuntimeError(f"world-cat.sh forged-skills.yaml failed, rc={rc}")
    skills = ((yaml.safe_load(out) or {}).get("skills")) or {}
    rc, out = run([BASH, "core/scripts/meta-read.sh", "skill-gaps.yaml", "--json"])
    if rc != 0:
        raise RuntimeError(f"meta-read.sh skill-gaps.yaml failed, rc={rc}")
    return (skills if isinstance(skills, dict) else {}), (json.loads(out) or {})


def audit(run=_run):
    skills, gaps_doc = load_stores(run)
    checks = sub_audits(run)
    forged_by = check_forged_by(skills)
    tree = check_tree(skills, run)
    checks += [
        {"name": "forged_by", "status": "fail" if forged_by else "pass", "findings": forged_by},
        {"name": "tree", "status": "warn" if tree else "pass", "findings": tree},
    ]
    findings = [f"{c['name']}: {c['status']}" for c in checks if c["status"] in ("fail", "error")]
    findings += [f"forged_by: {f}" for f in forged_by]
    verdict = "fail" if any(c["status"] in ("fail", "error") for c in checks) else (
        "warn" if tree else "ok")
    return {"verdict": verdict, "skills": len(skills),
            "gaps": len((gaps_doc or {}).get("gaps") or []), "checks": checks,
            "findings": findings, "tree_notes": tree}


def main(argv=None):
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(argv)
    try:
        result = audit()
    except (RuntimeError, ValueError, yaml.YAMLError) as e:
        print(json.dumps({"verdict": "error", "error": str(e)}))
        return 2
    print(json.dumps(result, indent=2))
    return 1 if result["verdict"] == "fail" else 0


if __name__ == "__main__":
    sys.exit(main())
