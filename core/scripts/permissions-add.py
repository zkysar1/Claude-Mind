#!/usr/bin/env python3
"""permissions-add.py — Merge external-path permissions into .claude/settings.local.json.

Called by core/scripts/permissions-add.sh from /start Phase B10. The shell
wrapper resolves WORLD_DIR / META_DIR / PROJECT_ROOT via _paths.sh; this
script handles the JSON manipulation.

Why this lives in core/scripts/ instead of being inlined into /start:
  The LLM cannot Edit/Write/MultiEdit .claude/settings.local.json directly —
  the file's own permissions.deny[] hard-blocks those tool calls (rb-931,
  CLAUDE.md "two-file settings rule" — the constitutional anchor). Bash-level
  filesystem writes via a sanctioned script ARE permitted: the deny patterns
  match Claude tool names (Edit/Write/MultiEdit), not the underlying syscall.

Behavior:
  - File does not exist: create with framework broad allows + constitutional
    deny baseline + the requested path-specific allows.
  - File exists: merge path-specific allows (idempotent), ensure baseline
    deny entries are present (idempotent), preserve everything else
    (env, statusLine, outputStyle, autoMemoryEnabled, user-added allows,
    user-added denies).
  - Either way, drop every Write(path)/MultiEdit(path) rule whose Edit(path)
    twin is in the same list — the ONE removal this script makes. Claude Code
    matches file permission checks on Edit(path) rules only ("Edit rules cover
    all file-editing tools"), so the twin is dead weight that prints a startup
    warning; Zak Code maps Edit/Write/MultiEdit onto the same protected-path
    regex, so neither harness loses coverage (guard-6856, rb-9355). A dead-verb
    rule with NO Edit twin is kept and reported: converting it would change
    what an allow grants, so a human decides.

Atomic write: tempfile + replace. The file is never left half-written.
Refuses to clobber a file that doesn't parse as JSON.

Origin: 2026-05-19 zeta /start audit ("review start up from scratch" session)
Finding #1 — B10 was hard-blocked by the self-referential deny for any
customer with a pre-existing settings.local.json, and silently produced an
unprotected file for customers without one.
"""

import json
import os
import re
import sys
from pathlib import Path


# Constitutional baseline — these MUST be in permissions.deny[] to make the
# constitutional anchor (rb-931) effective. If creating fresh, seed all.
# If file exists and entries are missing, ADD them. Never remove existing
# deny entries the user or framework added — except a dead-verb twin
# (drop_dead_verb_twins below). Edit(...) only: an Edit rule covers every
# file-editing tool.
BASELINE_DENY = [
    # Auto-memory blocks (the original anti-pattern this defends against —
    # see core/config/conventions/learning-routing.md)
    "Edit(*/.claude/projects/*/memory/*)",
    # Settings-structural-validator self-protection (rb-931 bootstrap paradox)
    "Edit(*core/scripts/settings-structural-validator.py)",
    "Edit(*core/scripts/settings-structural-validator.sh)",
    # Self-referential anchor — the keystone that makes everything else safe.
    # Mirrors core/config/conventions/constitutional-rings.md Ring 0.
    "Edit(*settings.local.json)",
    "Edit(**/.claude/settings.local.json)",
]

# Verbs whose (path) form Claude Code never matches — it warns at startup
# instead. The whole-tool forms (bare `Write`, `Write(*)`) are not flagged
# and are left alone.
DEAD_PATH_VERBS = ("Write", "MultiEdit")

# Framework broad allows seeded ONLY on fresh-create. These are what the
# agent needs to function at all — Bash for the scripts, Read/Glob/Grep for
# any file, WebSearch/WebFetch for Tier-3 retrieval. Existing files are NOT
# touched beyond the path-specific add (we don't second-guess the user's
# customizations).
FRESH_INSTALL_ALLOWS = [
    "Bash(gh *)",
    "Bash(*)",
    "Read(*)",
    "Glob(*)",
    "Grep(*)",
    "WebSearch(*)",
    "WebFetch(*)",
]


def normalize_path(path: str) -> str:
    """Forward-slashes only. Strip trailing slash."""
    return path.replace("\\", "/").rstrip("/")


def path_match_form(path: str) -> str:
    """Convert a filesystem path to the matcher form Claude Code expects.

    A Windows drive path becomes `//<drive>/...`, with a lowercase drive letter and
    no colon: Claude Code turns a Windows path into `/c/...` before matching
    (code.claude.com/docs/en/permissions). The `//C:/...` form written until now
    matches nothing. Measured on win32, Claude Code 2.1.330, Manual mode,
    2026-11-27 (g-115-11333): Read and Edit rules written `//C:/` were both
    refused, and the same rules written `//c/` were allowed. A `//C:/...` input
    is rewritten the same way. POSIX absolute paths take `//` too: Claude Code
    anchors a single-leading-slash rule at the settings source, not the filesystem
    root ("Use //Users/alice/file for absolute paths"), so `/home/x/world/**`
    would match <project>/home/x/world/**. Other `//` paths and relative paths
    pass through. audit-paths.sh builds its rules with this function too.
    """
    drive = re.match(r"^(?://)?([A-Za-z]):/", path)
    if drive:
        return "//" + drive.group(1).lower() + "/" + path[drive.end():]
    if path.startswith("/") and not path.startswith("//"):
        return "/" + path
    return path


def build_path_allows(path: str, existing_allow: "list[str]") -> "list[str]":
    """For a given external path, return the allow patterns the agent needs
    to read and edit the path's subtree: Read and Edit only, since an Edit
    rule covers every file-editing tool (Write, MultiEdit, NotebookEdit).

    Skips any pattern whose corresponding tool already has a wildcard allow
    in `existing_allow` — e.g. if `Read(*)` is present, `Read({path}/**)`
    would be redundant.

    Uses /** for recursive matching — the proven-working pattern, not /*.
    """
    match = path_match_form(path)
    wildcards = set(existing_allow)
    patterns = []
    for tool in ("Read", "Edit"):
        if f"{tool}(*)" in wildcards:
            continue
        patterns.append(f"{tool}({match}/**)")
    return patterns


def dead_verb_glob(rule: object) -> "str | None":
    """The path glob of a Write(path)/MultiEdit(path) rule, else None."""
    if not isinstance(rule, str):
        return None
    for verb in DEAD_PATH_VERBS:
        if rule.startswith(verb + "(") and rule.endswith(")"):
            glob = rule[len(verb) + 1 : -1]
            if glob.strip() not in ("", "*", "**"):
                return glob
    return None


def drop_dead_verb_twins(rules: list) -> "tuple[list, list]":
    """Remove, in place, each dead-verb path rule whose Edit(path) twin is in
    the same list. Returns (dropped, untwinned); untwinned rules are kept."""
    present = {r for r in rules if isinstance(r, str)}
    kept, dropped, untwinned = [], [], []
    for rule in rules:
        glob = dead_verb_glob(rule)
        if glob is not None and f"Edit({glob})" in present:
            dropped.append(rule)
            continue
        if glob is not None:
            untwinned.append(rule)
        kept.append(rule)
    rules[:] = kept
    return dropped, untwinned


def merge_unique(existing: list, additions: list) -> "tuple[list, list]":
    """Append items from additions that aren't already in existing.
    Returns (existing_list_modified, items_actually_added).
    """
    seen = set(existing)
    added = []
    for item in additions:
        if item not in seen:
            existing.append(item)
            seen.add(item)
            added.append(item)
    return existing, added


def main() -> int:
    if len(sys.argv) < 3:
        print(
            "Usage: permissions-add.py <world_path> <meta_path> [<project_root>]",
            file=sys.stderr,
        )
        return 2

    world_path = normalize_path(sys.argv[1])
    meta_path = normalize_path(sys.argv[2])
    project_root = normalize_path(sys.argv[3]) if len(sys.argv) >= 4 else normalize_path(os.getcwd())

    if not world_path or not meta_path:
        print("ERROR: world_path and meta_path are required.", file=sys.stderr)
        return 2

    settings_path = Path(project_root) / ".claude" / "settings.local.json"

    file_existed = settings_path.exists()
    if file_existed:
        try:
            raw = settings_path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except Exception as exc:
            print(
                f"ERROR: {settings_path} exists but is not valid JSON: {exc}",
                file=sys.stderr,
            )
            print(
                "       Refusing to clobber. Inspect the file manually and fix the JSON.",
                file=sys.stderr,
            )
            return 3
        if not isinstance(data, dict):
            print(
                f"ERROR: {settings_path} root is not a JSON object — refusing to clobber.",
                file=sys.stderr,
            )
            return 3
    else:
        data = {
            "permissions": {
                "allow": list(FRESH_INSTALL_ALLOWS),
                "deny": [],
            },
            "autoMemoryEnabled": False,
        }

    perms = data.setdefault("permissions", {})
    if not isinstance(perms, dict):
        print(
            f"ERROR: {settings_path} permissions is not a dict — refusing to clobber.",
            file=sys.stderr,
        )
        return 3
    allow = perms.setdefault("allow", [])
    deny = perms.setdefault("deny", [])
    if not isinstance(allow, list) or not isinstance(deny, list):
        print(
            f"ERROR: {settings_path} permissions.allow/deny are not lists — refusing to clobber.",
            file=sys.stderr,
        )
        return 3

    # Compute path allows AFTER loading the file so we can skip patterns
    # whose tool already has a wildcard allow (e.g. Read(*) makes
    # Read(path/**) redundant). On fresh-create, `allow` was seeded with
    # FRESH_INSTALL_ALLOWS which includes Read(*) — so the per-path Read
    # entries get skipped on fresh installs too.
    new_path_allows = (
        build_path_allows(world_path, allow)
        + build_path_allows(meta_path, allow)
        + build_path_allows(project_root, allow)
    )

    _, allows_added = merge_unique(allow, new_path_allows)
    _, denies_added = merge_unique(deny, BASELINE_DENY)
    # AFTER the baseline merge, so a legacy Write-only baseline deny first gains
    # its Edit twin and is then dropped as dead weight.
    dropped, untwinned = [], []
    for rules in (allow, deny, perms.get("ask")):
        if isinstance(rules, list):
            d, u = drop_dead_verb_twins(rules)
            dropped += d
            untwinned += u

    tmp = settings_path.with_suffix(".local.json.tmp")
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(settings_path)

    if not file_existed:
        print(f"[permissions-add] Created {settings_path} with framework defaults.")
    else:
        print(f"[permissions-add] Merged into existing {settings_path}.")
    if allows_added:
        print(f"  Added {len(allows_added)} allow rule(s):")
        for a in allows_added:
            print(f"    + {a}")
    if denies_added:
        print(f"  Seeded {len(denies_added)} constitutional deny rule(s):")
        for d in denies_added:
            print(f"    + {d}")
    if dropped:
        print(f"  Dropped {len(dropped)} dead-verb rule(s); each Edit(...) twin is kept:")
        for d in dropped:
            print(f"    - {d}")
    if untwinned:
        print(
            f"  KEPT {len(untwinned)} dead-verb rule(s) with no Edit(...) twin. Claude Code"
            " ignores them; rewrite each as Edit(...) by hand if it should take effect:"
        )
        for u in untwinned:
            print(f"    ! {u}")
    if not allows_added and not denies_added and not dropped:
        print("  (no changes needed — all rules already present)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
