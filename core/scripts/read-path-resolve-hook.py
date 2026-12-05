#!/usr/bin/env python3
"""PreToolUse[Read] hook: resolve the `world/` and `meta/` virtual prefixes ().

WHY. The Read tool resolves a relative path against the project checkout, where neither `world/`
nor `meta/` exists: both are EXTERNAL roots named in <agent>/local-paths.conf. So `Read
world/conventions/x.md` answers "File does not exist", and a reader takes that for a missing
document. retrieve.sh and every convention hand out exactly these spellings (a vessel run lost a
whole parallel batch of four Reads to it, g-379-01 u4).

WHAT THE HOOK SEES. Claude Code expands a relative file_path to an absolute one BEFORE any
PreToolUse hook runs (measured 2026-12-04, claude 2.1.330, g-115-8127: a Read of `world/x.md`,
`./world/x.md` and `/<project>/world/x.md` all arrive as `/<project>/world/x.md`). So the virtual
spelling reaches this hook as a path directly under the project checkout's own `world/` or
`meta/`. The relative spelling is accepted as well, for a harness that does not expand.

WHAT IT DOES. A Read of `<project>/world/<rest>` or `<project>/meta/<rest>` whose literal target
does NOT exist is answered with an updatedInput whose file_path is the configured root joined to
<rest>. One pin shape, shared with the vessel resolver (Zak-Code virtual_paths.py, g-379-11) and
_paths.resolve_file_path: both prefixes resolve, every other path passes through untouched (no
output), and the hook stays fail-open. Two narrowings of that contract: a literal file that
exists is read as before, so the rewrite only ever replaces a Read that would have failed; and a
path with a `..` segment is left alone, so a rewrite can never leave the configured root.

FAIL-OPEN (g-115-8127). Any error, no PROJECT_ROOT, no bound agent, an unset root: exit 0 with empty
stdout (approve, no mutation). The Read then fails exactly as it did before this hook existed (g-115-8127,
test_fail_open_on_garbage_stdin_and_a_missing_payload).

NOT Write, Edit or MultiEdit. (1) Claude Code checks that an Edit target exists BEFORE any
PreToolUse hook runs: measured 2026-12-04 (g-115-8127), path-resolution-hook.py denies
`Edit world/x` when run alone, yet the harness answered "File does not exist", so a rewrite could
not reach it. (2) A Write to a literal `world/...` path is denied by path-resolution-hook.py on
purpose (cruft prevention, g-115-636): a rewrite here would be the way round that deny.

ORDER. Claude Code starts every matching hook together on the ORIGINAL input (guard-7426), so the
Read gates registered beside this one see the virtual spelling; the registry lists this hook LAST
so a sequential harness shows them the original too (rb-12604). Registration:
core/config/hook-registry.json, PreToolUse "Read", with path_needles (a necessary condition: the
path has a `world/` or `meta/` segment), so a Read of any other path never starts this process
(core/config/conventions/hook-dispatcher.md).
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hook_helpers import approve_no_mutation, extract_file_path, stdin_json_or_approve  # noqa: E402
from _path_roots import norm_path, read_paths_conf  # noqa: E402

# (virtual prefix, local-paths.conf key). Sync invariant with _paths.resolve_file_path.
PREFIXES = (("world", "WORLD_PATH"), ("meta", "META_PATH"))


def virtual_parts(file_path, project_root):
    """(local-paths.conf key, rest, literal) when file_path is the project's own literal `world/` or
    `meta/` spelling, as the harness expands it or relative; None for any other path. literal is that
    spelling made absolute."""
    p = norm_path(file_path)
    pr = norm_path(project_root)
    for prefix, key in PREFIXES:
        for lead in (pr + "/", ""):
            head = lead + prefix + "/"
            if p.startswith(head):
                rest = p[len(head):]
                if rest and ".." not in rest.split("/"):
                    return key, rest, pr + "/" + prefix + "/" + rest
    return None


def main():
    data = stdin_json_or_approve()
    if not isinstance(data, dict) or data.get("tool_name") != "Read":
        approve_no_mutation()
    tool_input = data.get("tool_input")
    file_path = extract_file_path(tool_input)
    project_root = os.environ.get("PROJECT_ROOT", "")
    if not file_path or not project_root:
        approve_no_mutation()
    hit = virtual_parts(file_path, project_root)
    if hit is None:
        approve_no_mutation()
    key, rest, literal = hit
    if os.path.exists(literal):
        approve_no_mutation()  # read as before: only a Read that would have failed is rewritten
    from _resolve_agent_from_sid import _agent_dir, resolve
    sid = data.get("session_id") or ""
    agent = os.environ.get("MIND_AGENT", "") or (resolve(sid, Path(project_root)) if sid else "")
    if not agent:
        approve_no_mutation()
    root = read_paths_conf(str(_agent_dir(Path(project_root), agent) / "local-paths.conf")).get(key)
    if not root:
        approve_no_mutation()
    resolved = root.rstrip("/\\") + "/" + rest
    if norm_path(resolved) == norm_path(literal):
        approve_no_mutation()  # the configured root IS the project's own directory: nothing to resolve
    # updatedInput replaces the whole tool_input, so offset, limit and pages travel with it. The
    # decision is allow, as the Bash rewriter's is: the call is the agent's own configured root.
    updated = dict(tool_input)
    updated["file_path"] = resolved
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "allow", "updatedInput": updated}}))
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
