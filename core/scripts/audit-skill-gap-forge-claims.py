#!/usr/bin/env python3
"""Cross-file audit of forge claims between skill-gaps.yaml and forged-skills.yaml ().

audit-forged-skill-tagging.sh checks forged-skills.yaml <-> SKILL.md only. It never reads
skill-gaps.yaml, so two lies went unseen: a gap marked forged whose artifact does not exist
(a PHANTOM FORGE: the false status silently suppresses every future re-forge), and a forged
skill whose gap_ref names no gap (a DANGLING REF: the evolve Step 9 grep for 'gap_ref: <id>'
then fails open and a duplicate forge goal can be filed).

  A. gap -> artifacts: for each gap with status == forged OR a forged_into value,
     (a) forged_into names a skill in forged-skills.yaml, and
     (b) .claude/skills/<forged_into>/SKILL.md exists.
  B. skill -> gap: every non-null gap_ref of a forged skill is an id in skill-gaps.yaml.

Read-only: it reports, it never repairs. Do NOT zero-pad a short ref to make it resolve: the
padded id may already belong to another skill (the g-115-3104 record's repair caution).

Exit 0 clean, 1 findings, 2 an input could not be read. The clean line carries the counts
scanned, so an empty scan cannot read as a pass.
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml


def audit(gaps_data, skills_data, skill_md_exists) -> tuple[list[str], dict]:
    """Return (findings, counts). `skill_md_exists(name) -> bool` is injected so the audit stays pure."""
    gaps = (gaps_data or {}).get("gaps") or []
    skills = (skills_data or {}).get("skills") or {}
    findings: list[str] = []
    gap_ids = {g.get("id") for g in gaps if isinstance(g, dict) and g.get("id")}
    claimed = 0
    for g in gaps:
        if not isinstance(g, dict):
            continue
        gid, into = g.get("id"), g.get("forged_into")
        if isinstance(into, str):
            # Live rows annotate the name: 'env-list-baseline (extension: world/scripts/x.sh)'.
            into = into.split(" (", 1)[0].strip()
        if g.get("status") != "forged" and not into:
            continue
        claimed += 1
        if not into:
            findings.append(f"PHANTOM FORGE: {gid} is status=forged but names no forged_into")
            continue
        if into not in skills:
            findings.append(f"PHANTOM FORGE: {gid} forged_into={into} is not an entry in forged-skills.yaml")
        if not skill_md_exists(into):
            findings.append(f"PHANTOM FORGE: {gid} forged_into={into} has no .claude/skills/{into}/SKILL.md")
    refs = 0
    for name, row in skills.items():
        ref = (row or {}).get("gap_ref") if isinstance(row, dict) else None
        if not ref:
            continue
        refs += 1
        if ref not in gap_ids:
            findings.append(f"DANGLING REF: forged skill {name} gap_ref={ref} is not an id in skill-gaps.yaml")
    return findings, {"gaps": len(gaps), "forged_claims": claimed, "skills": len(skills), "gap_refs": refs}


def _load(path: Path):
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as e:  # unreadable is exit 2, never an empty pass
        print(f"ERROR: cannot read {path}: {e}", file=sys.stderr)
        sys.exit(2)


def main(argv: list[str]) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _paths import META_DIR, WORLD_DIR, PROJECT_ROOT  # type: ignore
    gaps_p = Path(argv[1]) if len(argv) > 1 else (Path(META_DIR) / "skill-gaps.yaml" if META_DIR else None)
    skills_p = Path(argv[2]) if len(argv) > 2 else (Path(WORLD_DIR) / "forged-skills.yaml" if WORLD_DIR else None)
    skills_dir = Path(argv[3]) if len(argv) > 3 else Path(PROJECT_ROOT) / ".claude" / "skills"
    if gaps_p is None or skills_p is None:
        print("ERROR: META_DIR/WORLD_DIR unresolved; pass the two yaml paths", file=sys.stderr)
        return 2
    findings, counts = audit(_load(gaps_p), _load(skills_p), lambda n: (skills_dir / n / "SKILL.md").is_file())
    if findings:
        print(f"FAIL: {len(findings)} forge-claim finding(s) ({counts})", file=sys.stderr)
        for f in findings:
            print(f"  - {f}", file=sys.stderr)
        return 1
    if not counts["gaps"] or not counts["skills"]:
        print(f"ERROR: nothing scanned ({counts}); an empty scan is not a pass", file=sys.stderr)
        return 2
    print(f"PASS: forge claims consistent ({counts})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
