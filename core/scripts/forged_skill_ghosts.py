"""Grade forged-skill registrations that have no .claude/skills/<name>/ directory ().

The verify-learning ghost check (section FS2) hard-fails a registration with nothing to invoke and
only advises on one whose companion scripts may BE the skill. It used to grade on the truthiness of
the companion_scripts LIST, so a row naming scripts that were deleted, renamed or never built read
SOFT. grade() tests the files instead: a registration is SOFT only when a listed script exists, or
cannot be measured, and HARD when every listed script is absent or none is listed.

An existence test that always answers False would flip every soft ghost to a hard failure, so a
companion path that cannot be resolved is 'unresolvable', which grades SOFT, never 'absent'.
"""
from pathlib import Path

# A relative path under one of these belongs to the project checkout; any other relative path may
# belong to a sibling product repo and resolves against the product roots.
PROJECT_PREFIXES = ("core/", ".claude/", "mind_api/", "agents/")


def companion_state(path, project_root, world_dir, product_roots=()) -> str:
    """'present', 'absent' or 'unresolvable' for one companion_scripts entry.

    world/ resolves through world_dir; any other path against the project root and each product root
    (an absolute path wins); with no product roots a path outside PROJECT_PREFIXES cannot be measured.
    """
    p = str(path)
    if p.startswith("world/"):
        return "present" if (Path(world_dir) / p[len("world/"):]).exists() else "absent"
    roots = [Path(project_root)] + [Path(r) for r in product_roots if r]
    if any((r / p).exists() for r in roots):
        return "present"
    return "absent" if (p.startswith(PROJECT_PREFIXES) or product_roots) else "unresolvable"


def grade(skills, project_root, world_dir, product_roots=()) -> tuple[list[str], list[str]]:
    """(hard, soft) names of registered skills with no .claude/skills/<name>/ directory."""
    hard: list[str] = []
    soft: list[str] = []
    for name, entry in (skills or {}).items():
        if (Path(project_root) / ".claude" / "skills" / name).is_dir():
            continue
        comps = [c for c in ((entry or {}).get("companion_scripts") or []) if isinstance(c, str)]
        backed = any(companion_state(c, project_root, world_dir, product_roots) != "absent" for c in comps)
        (soft if backed else hard).append(name)
    return hard, soft
