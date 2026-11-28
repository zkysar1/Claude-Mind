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
     A forged gap with no forged_into is NOT a phantom when a forged skill with a SKILL.md names it
     through gap_ref: that back link is the one evolve Step 9 greps, and 24 of the 25 gaps a
     forward-only reading flagged on 2026-11-24 were of this kind (g-115-3104 census).
  B. skill -> gap: every non-null gap_ref of a forged skill is an id in skill-gaps.yaml.
  C. skill -> git: a registered skill whose SKILL.md exists here is tracked by git. The registry
     syncs fleet-wide and advertises the triggers on every box, but .claude/ reaches another box only
     through git, so an untracked body resolves on its birth box alone (g-115-2373). Skipped, not
     failed, when the project root is not a git work tree.
  D. A body this tree lacks that sits at the tip of a refs/workers/* ref is PENDING DELIVERY: a note, not a
     finding, naming the ref and its tip time. It holds only while the registry's forged_date is at most
     PENDING_DAYS old, so an abandoned ref cannot excuse a phantom for ever; on no worker ref, or past that
     age, the body is a PHANTOM FORGE. Only worker refs are read: a deleted skill's body is still at the tip
     of mirror and backup refs, and a wider set would hide it. A forge younger than one fetch interval,
     whose ref this box has not fetched yet, reads as a phantom until the ref arrives.

Every finding carries a scope. STORE: skill-gaps.yaml and forged-skills.yaml alone decide it, so every box
reads it alike and a shared floor may compare it. BOX: this box's tree, index or fetched refs decide it, so
it is reported and never compared (audit-baselines.md, DIFFERENT PER BOX). The two stores land in seconds
through own-cloud while a SKILL.md lands through git, on a push throttle and then on the reducer's
consumption of the worker ref; joining a fast store to a slow one reads the gap between them as a defect
(the 2026-08-01 false positive, g-115-3104).

Read-only: it reports, it never repairs. Do NOT zero-pad a short ref to make it resolve: the
padded id may already belong to another skill (the g-115-3104 record's repair caution).

Exit 0 clean (PENDING DELIVERY notes do not fail it), 1 findings, 2 an input could not be read. The clean
line carries the counts scanned, so an empty scan cannot read as a pass.
"""
from __future__ import annotations

import re
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import yaml


# How long after the registry's forged_date a missing body may still read as PENDING DELIVERY. Past it the
# body is a phantom again, so an abandoned worker ref cannot excuse one for ever.
PENDING_DAYS = 2
WORKER_REFS = "refs/workers"
PENDING = "PENDING DELIVERY"
STORE, BOX = "store", "box"
_SKILL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class Finding(str):
    """A finding line that also says what it depends on. It stays a str, so every reader of the text keeps
    working. scope STORE: the two registry files alone decide it, so every box reads it alike and a shared
    floor may compare it. scope BOX: this box's tree, index or fetched refs decide it, so it is reported
    and never compared."""

    scope: str

    def __new__(cls, text: str, scope: str):
        self = super().__new__(cls, text)
        self.scope = scope
        return self


def _forged_date(row):
    """The registry row's forged_date as a date, or None when it is absent or unreadable."""
    value = row.get("forged_date") if isinstance(row, dict) else None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _in_flight(name, skills, where, today):
    """(ref, tip) when name's missing body is at the tip of a worker ref and the forge is young enough that its
    delivery is still expected; None when there is no ref, no readable forged_date, or the forge is too old."""
    hit = (where or {}).get(name)
    forged = _forged_date(skills.get(name))
    if hit is None or forged is None or (today - forged).days > PENDING_DAYS:
        return None
    return hit


def _pending(subject, name, hit, skills):
    ref, tip = hit
    when = datetime.fromtimestamp(tip, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return Finding(f"{PENDING}: {subject}: skill {name} has no SKILL.md in this tree but {ref} (tip {when}) "
                   f"carries it; forged {_forged_date(skills.get(name))}, a phantom again once more than "
                   f"{PENDING_DAYS} days old", BOX)


def audit(gaps_data, skills_data, skill_md_exists, where=None, today=None) -> tuple[list[Finding], dict]:
    """Return (findings, counts). skill_md_exists(name) -> bool is injected so the audit stays pure; so is
    where, {name: (ref, tip unix time)} from worker_ref_bodies() for bodies this tree lacks (None = no lookup)."""
    gaps = (gaps_data or {}).get("gaps") or []
    skills = (skills_data or {}).get("skills") or {}
    today = today or datetime.now().date()
    findings: list[Finding] = []
    gap_ids = {g.get("id") for g in gaps if isinstance(g, dict) and g.get("id")}
    # Back links: the registry rows that name a gap through gap_ref. Whether such a row has a body is judged
    # separately, because the rows are the stores' claim and the body is this box's view of git.
    namers: dict = {}
    for name, row in skills.items():
        if isinstance(row, dict) and row.get("gap_ref"):
            namers.setdefault(row["gap_ref"], []).append(name)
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
            names = namers.get(gid, [])
            if not names:
                findings.append(Finding(f"PHANTOM FORGE: {gid} is status=forged but names no forged_into "
                                        f"and no forged skill names it through gap_ref", STORE))
            elif not any(skill_md_exists(n) for n in names):
                held = [(n, _in_flight(n, skills, where, today)) for n in names]
                held = [(n, hit) for n, hit in held if hit]
                if held:
                    findings.append(_pending(f"{gid} is status=forged and named through gap_ref",
                                             held[0][0], held[0][1], skills))
                else:
                    findings.append(Finding(f"PHANTOM FORGE: {gid} is status=forged but names no forged_into "
                                            f"and no forged skill with a SKILL.md names it through gap_ref", BOX))
            continue
        if into not in skills:
            findings.append(Finding(f"PHANTOM FORGE: {gid} forged_into={into} is not an entry in "
                                    f"forged-skills.yaml", STORE))
        if not skill_md_exists(into):
            hit = _in_flight(into, skills, where, today)
            findings.append(_pending(f"{gid} forged_into={into}", into, hit, skills) if hit else
                            Finding(f"PHANTOM FORGE: {gid} forged_into={into} has no "
                                    f".claude/skills/{into}/SKILL.md", BOX))
    refs = 0
    for name, row in skills.items():
        ref = (row or {}).get("gap_ref") if isinstance(row, dict) else None
        if not ref:
            continue
        refs += 1
        if ref not in gap_ids:
            findings.append(Finding(f"DANGLING REF: forged skill {name} gap_ref={ref} is not an id in "
                                    f"skill-gaps.yaml", STORE))
    return findings, {"gaps": len(gaps), "forged_claims": claimed, "skills": len(skills), "gap_refs": refs}


def tracked_skill_bodies(project_root) -> set[str] | None:
    """Names of skills whose .claude/skills/<name>/SKILL.md git tracks, or None when project_root is
    not a git work tree (a seed export, a test fixture). A listing that FAILS inside a work tree
    raises: an unreadable input is never a vacuous pass."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=str(project_root), capture_output=True, text=True, timeout=60)
    try:
        if git("rev-parse", "--is-inside-work-tree").stdout.strip() != "true":
            return None
        listing = git("ls-files", "--", ".claude/skills")
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(f"git could not list .claude/skills: {e}")
    if listing.returncode != 0:
        raise RuntimeError(f"git ls-files .claude/skills failed (rc={listing.returncode}): {listing.stderr.strip()[:200]}")
    return {p.split("/")[2] for p in listing.stdout.splitlines() if p.count("/") == 3 and p.endswith("/SKILL.md")}


def audit_tracked(skills_data, skill_md_exists, tracked) -> list[Finding]:
    """Axis C. `tracked` is tracked_skill_bodies()'s set; None skips the axis. A skill with no body is
    the ghost axis, not this one."""
    if tracked is None:
        return []
    return [Finding(f"UNTRACKED BODY: forged skill {name} has .claude/skills/{name}/SKILL.md but git does not track it "
                    f"(git add .claude/skills/{name}/; g-115-2373)", BOX)
            for name in ((skills_data or {}).get("skills") or {}) if skill_md_exists(name) and name not in tracked]


def worker_ref_bodies(project_root, names):
    """{name: (ref, tip unix time)} for each of names whose .claude/skills/<name>/SKILL.md is at the TIP of a
    refs/workers/* ref (the newest such ref), or None when project_root is not a git work tree. Tips only, and
    worker refs only: a deleted skill's body is still reachable from mirror and backup refs, so a wider set
    would hide it. A listing that FAILS inside a work tree raises: an unreadable input is never a vacuous pass."""
    names = sorted({n for n in names if isinstance(n, str) and _SKILL_NAME.match(n)})

    def git(*args, stdin=None):
        return subprocess.run(["git", *args], cwd=str(project_root), capture_output=True, text=True,
                              input=stdin, timeout=60)
    try:
        if git("rev-parse", "--is-inside-work-tree").stdout.strip() != "true":
            return None
        if not names:
            return {}
        listing = git("for-each-ref", "--format=%(objectname) %(committerdate:unix) %(refname)", WORKER_REFS)
        if listing.returncode != 0:
            raise RuntimeError(f"git for-each-ref {WORKER_REFS} failed (rc={listing.returncode}): "
                               f"{listing.stderr.strip()[:200]}")
        tips = []
        for line in listing.stdout.splitlines():
            oid, _, rest = line.partition(" ")
            stamp, _, ref = rest.partition(" ")
            if stamp.isdigit() and ref:
                tips.append((oid, int(stamp), ref))
        if not tips:
            return {}
        asks = [(n, stamp, ref, f"{oid}:.claude/skills/{n}/SKILL.md") for oid, stamp, ref in tips for n in names]
        checked = git("cat-file", "--batch-check", stdin="".join(f"{a[3]}\n" for a in asks))
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(f"git could not read {WORKER_REFS}: {e}")
    answers = checked.stdout.splitlines()
    if checked.returncode != 0 or len(answers) != len(asks):
        raise RuntimeError(f"git cat-file --batch-check over {WORKER_REFS} failed (rc={checked.returncode}, "
                           f"{len(answers)} answers for {len(asks)} questions)")
    found: dict = {}
    for (name, stamp, ref, _), answer in zip(asks, answers):
        if answer.split()[1:2] == ["blob"] and (name not in found or stamp > found[name][1]):
            found[name] = (ref, stamp)
    return found


def audit_live(gaps_data, skills_data, skill_md_exists, project_root, today=None):
    """audit() on the live stores with both git lookups (): worker refs for a body this tree lacks, and
    the index for a body git does not track. Raises RuntimeError when git cannot be read inside a work tree."""
    skills = (skills_data or {}).get("skills") or {}
    where = worker_ref_bodies(project_root, [n for n in skills if not skill_md_exists(n)]) or {}
    findings, counts = audit(gaps_data, skills_data, skill_md_exists, where=where, today=today)
    findings += audit_tracked(skills_data, skill_md_exists, tracked_skill_bodies(project_root))
    return findings, counts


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
    exists = lambda n: (skills_dir / n / "SKILL.md").is_file()  # noqa: E731
    skills_data = _load(skills_p)
    gaps_data = _load(gaps_p)
    try:
        if len(argv) <= 3:  # the git axes only mean something for the live skills dir
            findings, counts = audit_live(gaps_data, skills_data, exists, PROJECT_ROOT)
        else:
            findings, counts = audit(gaps_data, skills_data, exists)
    except RuntimeError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    notes = [f for f in findings if f.startswith(PENDING)]
    defects = [f for f in findings if not f.startswith(PENDING)]
    if defects:
        print(f"FAIL: {len(defects)} forge-claim finding(s) ({counts})", file=sys.stderr)
        for f in defects:
            print(f"  - {f}", file=sys.stderr)
        rc = 1
    elif not counts["gaps"] or not counts["skills"]:
        print(f"ERROR: nothing scanned ({counts}); an empty scan is not a pass", file=sys.stderr)
        rc = 2
    else:
        print(f"PASS: forge claims consistent ({counts})")
        rc = 0
    for f in notes:
        print(f"NOTE: {f}")
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv))
