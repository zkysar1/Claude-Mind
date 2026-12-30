#!/usr/bin/env python3
"""PreToolUse[Read|Grep|Glob|LS] hook: resolve the `world/` and `meta/` virtual prefixes (, , ).

WHY. The Read tool resolves a relative path against the project checkout, where neither `world/`
nor `meta/` exists: both are EXTERNAL roots named in <agent>/local-paths.conf. So `Read
world/conventions/x.md` answers "File does not exist", and a reader takes that for a missing
document. Grep and Glob fail the same way on their `path` field (measured 2026-12-09, g-378-17410:
`Grep path=world/conventions` answers "Path not found: world" and `Glob path=world/conventions`
answers "(no matches)"). retrieve.sh and every convention hand out exactly these spellings (a
vessel run lost a whole parallel batch of four Reads to it, g-379-01 u4).

WHAT THE HOOK SEES. For Read, Claude Code expands a relative file_path to an absolute one BEFORE
any PreToolUse hook runs (measured 2026-12-04, claude 2.1.330, g-115-8127: a Read of `world/x.md`,
`./world/x.md` and `/<project>/world/x.md` all arrive as `/<project>/world/x.md`). Grep and Glob
do NOT expand (measured 2026-12-09, g-378-17410: `Grep path=world/conventions` arrives with
`tool_input.path` still RELATIVE and no `file_path` key at all), so this hook reads the directory
from `tool_input.path` for those two tools and from `tool_input.file_path` for Read. The relative
spelling is accepted for Read as well, for a harness that does not expand. The directory is checked
AFTER the hook runs, not before (measured 2026-12-09, g-378-17410: a pure-logging child left the
"Path not found" answer standing, while the same child returning an updatedInput rewrite had the
tool search the rewritten directory — for both Grep and Glob), so the rewrite can reach them. LS, the
listing tool that only the sequential harness has, hands its directory over as Grep and Glob do: in
`path`, as typed, and its rewrite comes back the same way (read in that harness, g-391-424).

WHAT IT DOES. A Read of `<project>/world/<rest>` or `<project>/meta/<rest>` whose literal target
does NOT exist is answered with an updatedInput whose file_path is the configured root joined to
<rest>; a Grep, Glob or LS whose `path` names the project's own literal `world/` or `meta/` is answered
the same way with `path` (the field those three tools carry), the bare root itself included: they take
a DIRECTORY where Read takes a file (g-378-17922). One pin shape, shared with
_paths.resolve_file_path: both prefixes resolve, every other path passes through untouched (no
output), and the hook stays fail-open. Two narrowings of that contract: a literal file that exists is
read as before, so the rewrite only ever replaces a Read that would have failed; and a path with a
`..` segment is left alone, so a rewrite can never leave the configured root.

FAIL-OPEN (g-115-8127). Any error, no PROJECT_ROOT, no bound agent, an unset root: exit 0 with empty
stdout (approve, no mutation). The Read then fails exactly as it did before this hook existed (g-115-8127,
test_fail_open_on_garbage_stdin_and_a_missing_payload).

NOT Write, Edit or MultiEdit. (1) Claude Code checks that an Edit target exists BEFORE any
PreToolUse hook runs: measured 2026-12-04 (g-115-8127), path-resolution-hook.py denies
`Edit world/x` when run alone, yet the harness answered "File does not exist", so a rewrite could
not reach it. (2) A Write to a literal `world/...` path is denied by path-resolution-hook.py on
purpose (cruft prevention, g-115-636): a rewrite here would be the way round that deny.

ORDER. Claude Code starts every matching hook together on the ORIGINAL input (guard-7426), so the
gates registered beside this one see the virtual spelling; the registry lists this hook LAST on each
of its four matchers so a sequential harness shows them the original too (rb-12604). Registration:
core/config/hook-registry.json, PreToolUse "Read" (file_path) and "Grep"/"Glob"/"LS" (path), each with
path_needles (a necessary condition: the path has a `world` or `meta` segment, then a / or, for the
three that take a directory, the end), so a call of any other path never starts this process
(core/config/conventions/hook-dispatcher.md).
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hook_helpers import approve_no_mutation, stdin_json_or_approve  # noqa: E402
from _path_roots import norm_path, read_paths_conf  # noqa: E402

# The directory field each tool carries. Read is registered under "Read"; Grep, Glob and LS carry the
# directory in `path` and send no `file_path` at all (measured 2026-12-09, ; LS: ).
PATH_FIELD_OF = {"Read": "file_path", "Grep": "path", "Glob": "path", "LS": "path"}

# (virtual prefix, local-paths.conf key). Sync invariant with _paths.resolve_file_path.
PREFIXES = (("world", "WORLD_PATH"), ("meta", "META_PATH"))


def virtual_parts(file_path, project_root, directory=False):
    """(local-paths.conf key, rest, literal) when file_path is the project's own literal `world/` or
    `meta/` spelling, as the harness expands it or relative; None for any other path. literal is that
    spelling made absolute. directory is True for a tool whose field names a directory (Grep, Glob, LS): the
    bare root itself then resolves too, with rest == "" (g-378-17922)."""
    p = norm_path(file_path)
    pr = norm_path(project_root)
    for prefix, key in PREFIXES:
        for lead in (pr + "/", ""):
            head = lead + prefix
            if directory and p == head:
                return key, "", pr + "/" + prefix
            if p.startswith(head + "/"):
                rest = p[len(head) + 1:]
                if rest and ".." not in rest.split("/"):
                    return key, rest, pr + "/" + prefix + "/" + rest
    return None


def main():
    data = stdin_json_or_approve()
    if not isinstance(data, dict) or data.get("tool_name") not in PATH_FIELD_OF:
        approve_no_mutation()
    tool_name = data["tool_name"]
    field = PATH_FIELD_OF[tool_name]
    tool_input = data.get("tool_input")
    dir_path = tool_input.get(field) if isinstance(tool_input, dict) else None
    if not isinstance(dir_path, str) or not dir_path:
        approve_no_mutation()
    project_root = os.environ.get("PROJECT_ROOT", "")
    if not project_root:
        approve_no_mutation()
    # Grep, Glob and LS take a directory, so the bare root is a path they carry
    hit = virtual_parts(dir_path, project_root, directory=field == "path")
    if hit is None:
        approve_no_mutation()
    key, rest, literal = hit
    if os.path.exists(literal):
        approve_no_mutation()  # search as before: only a lookup that would have failed is rewritten
    from _resolve_agent_from_sid import _agent_dir, resolve
    sid = data.get("session_id") or ""
    agent = os.environ.get("MIND_AGENT", "") or (resolve(sid, Path(project_root)) if sid else "")
    if not agent:
        approve_no_mutation()
    root = read_paths_conf(str(_agent_dir(Path(project_root), agent) / "local-paths.conf")).get(key)
    if not root:
        approve_no_mutation()
    resolved = root.rstrip("/\\") + ("/" + rest if rest else "")
    if norm_path(resolved) == norm_path(literal):
        approve_no_mutation()  # the configured root IS the project's own directory: nothing to resolve
    # updatedInput replaces the whole tool_input, so offset, limit, pages, pattern and glob travel
    # with it. The decision is allow, as the Bash rewriter's is: the call is the agent's own
    # configured root.
    updated = dict(tool_input)
    updated[field] = resolved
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
