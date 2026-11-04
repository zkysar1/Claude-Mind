#!/usr/bin/env python3
"""The hook registry: which hooks the one dispatcher slot runs, how a tool call selects them,
and the builder that derives a dispatcher-shaped settings.json from a per-slot one.

The registry has the shape of settings.json's own ``hooks`` object, so a hook definition moves
between the two files unchanged:

    {"schema": 1, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command",
      "command": "bash $CLAUDE_PROJECT_DIR/core/scripts/x.sh", "timeout": 15}]}], "PostToolUse": [...]}}

Matching is the harnesses' own contract (rb-12503, read from the installed CLI): ``""`` and ``"*"``
fire on every tool; a matcher made only of name characters, spaces and ``|`` / ``,`` is a list of
exact names; anything else is an unanchored regular expression searched in each spelling of the
tool name. The sequential harness answers to more than one spelling of one tool, so its alias
table is carried here and pinned against its source by test_hook_dispatcher.py.

Anything that asks which hooks are registered reads ``effective_settings(settings)``, never the
``hooks`` key of settings.json directly: once the pair is installed that key names two dispatcher
slots and the rest of the list lives in the registry.

CLI (read-only unless --out-dir is given):
    py -3 core/scripts/hook_registry.py check [--settings PATH]
    py -3 core/scripts/hook_registry.py candidate --out-dir DIR [--settings PATH]
Design and contract: core/config/conventions/hook-dispatcher.md
"""

import argparse
import importlib.util
import json
import math
import os
import re
import sys

TOOL_EVENTS = ("PreToolUse", "PostToolUse")
DISPATCHER_SCRIPT = "hook-dispatcher.sh"
SCHEMA = 1

# What a hook with no timeout of its own gets from each harness: the installed Claude Code CLI
# (2.1.287) gives a tool hook 600 s, the Zak-Code harness 10 s.
DEFAULT_TIMEOUT = {"parallel": 600.0, "sequential": 10.0}

_EVERY_TOOL = ("", "*")
_NAME_LIST = re.compile(r"[A-Za-z0-9_|, -]+")
_NAME_SEPARATOR = re.compile(r"[|,]")

# The wire name the sequential harness sends -> the other spellings it matches a hook matcher
# against (its canonical name, Claude Code's second spelling, the pre-rename names).
SEQUENTIAL_TOOL_ALIASES = {
    "Skill": ("use_skill",),
    "Read": ("read_file",),
    "Write": ("write_file",),
    "Edit": ("MultiEdit", "edit_file"),
    "Bash": ("bash",),
    "Glob": ("glob",),
    "Grep": ("grep",),
    "LS": ("list_dir",),
    "WebSearch": ("web_search",),
    "WebFetch": ("web_fetch",),
    "Task": ("task", "Agent"),
    "TodoWrite": ("update_plan",),
    "TodoRead": ("plan_recall",),
    "ScheduleWakeup": ("schedule_wakeup",),
}

# A child command is `bash $CLAUDE_PROJECT_DIR/<path> [simple args]`: the one shape both harnesses
# run the same way (one through a shell, one as an argv array). Anything richer is refused.
_SIMPLE_COMMAND = re.compile(r"^bash \$CLAUDE_PROJECT_DIR/[\w./-]+( [\w./=:@+-]+)*$")


def load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def tool_names(tool_name, aliases=False):
    """Every spelling of ``tool_name`` a matcher is tested against."""
    if not aliases:
        return (tool_name,)
    return (tool_name, *SEQUENTIAL_TOOL_ALIASES.get(tool_name, ()))


def matcher_matches(matcher, names):
    """Whether ``matcher`` fires for a tool known by ``names``."""
    if matcher is None or matcher in _EVERY_TOOL:
        return True
    if _NAME_LIST.fullmatch(matcher):
        wanted = {part.strip() for part in _NAME_SEPARATOR.split(matcher)} - {""}
        return any(name in wanted for name in names)
    try:
        pattern = re.compile(matcher)
    except re.error:
        return False  # a matcher that is no valid expression fires on nothing, as in both harnesses
    return any(pattern.search(name) for name in names)


def select_children(hooks_obj, event, tool_name, aliases=False):
    """The command hooks of ``event`` that fire for ``tool_name``, in list order, one per distinct
    command (both harnesses run one tool call's identical command once, first registration wins).

    ``hooks_obj`` is a registry or a settings.json document: both keep their blocks under ``hooks``.
    """
    names = tool_names(tool_name, aliases)
    seen = set()
    out = []
    for block in (hooks_obj.get("hooks") or {}).get(event) or []:
        if not isinstance(block, dict) or not matcher_matches(block.get("matcher"), names):
            continue
        for hook in block.get("hooks") or []:
            if not isinstance(hook, dict) or hook.get("type") != "command":
                continue
            command = hook.get("command")
            if not isinstance(command, str) or not command.strip() or command in seen:
                continue
            seen.add(command)
            out.append({"command": command, "timeout": hook.get("timeout")})
    return out


def command_argv(command, project_dir):
    """The argv a child command runs as: ``$CLAUDE_PROJECT_DIR`` filled in, then split like a shell
    would split a simple command. The same two steps the sequential harness takes, plus the one its
    shell takes unasked: a bare ``bash`` becomes the bash a shell would find."""
    import shlex

    text = command.replace("${CLAUDE_PROJECT_DIR}", project_dir).replace("$CLAUDE_PROJECT_DIR", project_dir)
    argv = shlex.split(text, posix=os.name != "nt")
    if os.name == "nt" and argv and argv[0] == "bash":
        # Popen(["bash", ...]) lets CreateProcess search System32 before PATH and start the WSL
        # launcher, which can block forever (guard-580). Every registry command starts this way.
        from _runtime_bash import BASH

        argv[0] = BASH
    return argv


# --------------------------------------------------------------------------- builder


def _validator_module():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings-structural-validator.py")
    spec = importlib.util.spec_from_file_location("settings_structural_validator", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def protected_hooks():
    """The (event, matcher, command substring) tuples the structural anchor requires to stay
    registered as their own slots. Read from the anchor, so the builder follows it."""
    return list(_validator_module().PROTECTED_HOOKS)


def _is_protected(event, matcher, command, protected):
    return any(ev == event and m == matcher and sub in (command or "") for ev, m, sub in protected)


def worst_case_seconds(hooks_obj, event):
    """The longest one call can hold the dispatcher slot under either harness: the children's
    timeouts added up when they run one after another, the longest single timeout when they run
    together. A child with no timeout of its own counts at each harness's own default. The slot's
    timeout must outlast this: if the harness killed the dispatcher while a child was still inside
    its own timeout, every other child's answer, a deny included, would be lost with it."""
    universe = {"Bash", "Edit", "Write", "MultiEdit", "Read", "Skill", "Agent", "Task", "task", "Glob",
                "Grep", "LS", "ScheduleWakeup", "WebFetch", "WebSearch", "ExitPlanMode", "TodoWrite",
                "mcp__server__tool"}
    for block in (hooks_obj.get("hooks") or {}).get(event) or []:
        matcher = block.get("matcher")
        if isinstance(matcher, str) and _NAME_LIST.fullmatch(matcher):
            universe.update(part.strip() for part in _NAME_SEPARATOR.split(matcher) if part.strip())
    worst = 0
    for name in universe:
        one_after_another = sum((c["timeout"] or DEFAULT_TIMEOUT["sequential"])
                                for c in select_children(hooks_obj, event, name, True))
        together = max(((c["timeout"] or DEFAULT_TIMEOUT["parallel"])
                        for c in select_children(hooks_obj, event, name)), default=0)
        worst = max(worst, one_after_another, together)
    return int(math.ceil(worst))


def _already_dispatching(settings):
    return any(DISPATCHER_SCRIPT in (h.get("command") or "")
               for event in TOOL_EVENTS
               for block in (settings.get("hooks") or {}).get(event) or []
               for h in block.get("hooks") or [])


def split_for_dispatcher(settings):
    """(candidate settings, registry) for a per-slot settings.json.

    The candidate keeps every non-tool event untouched, keeps the protected hooks as their own
    slots, and puts one dispatcher slot (matcher ``*``) first in each tool event. The registry
    holds every other tool-event hook, blocks and order unchanged.
    """
    if _already_dispatching(settings):
        raise ValueError("these settings already carry the dispatcher slot: derive the pair from the per-slot "
                         "settings, never from an installed pair")
    protected = protected_hooks()
    candidate = json.loads(json.dumps(settings))
    registry = {"schema": SCHEMA, "hooks": {}}
    for event in TOOL_EVENTS:
        kept_blocks, moved_blocks = [], []
        for block in (settings.get("hooks") or {}).get(event) or []:
            matcher = block.get("matcher")
            hooks = block.get("hooks") or []
            kept = [h for h in hooks if _is_protected(event, matcher, h.get("command"), protected)]
            moved = [h for h in hooks if h not in kept]
            if moved:
                moved_blocks.append({"matcher": matcher, "hooks": moved})
            if kept:
                kept_blocks.append({"matcher": matcher, "hooks": kept})
        registry["hooks"][event] = moved_blocks
    for event in TOOL_EVENTS:
        slot = {
            "matcher": "*",
            "hooks": [{
                "type": "command",
                "command": "bash $CLAUDE_PROJECT_DIR/core/scripts/%s %s" % (
                    DISPATCHER_SCRIPT, "pre" if event == "PreToolUse" else "post"),
                "timeout": worst_case_seconds(registry, event) + 10,
            }],
        }
        candidate["hooks"][event] = [slot] + [
            {"matcher": b.get("matcher"), "hooks": [h for h in b.get("hooks") or []
                                                    if _is_protected(event, b.get("matcher"), h.get("command"), protected)]}
            for b in (settings.get("hooks") or {}).get(event) or []
            if any(_is_protected(event, b.get("matcher"), h.get("command"), protected) for h in b.get("hooks") or [])
        ]
    return candidate, registry


def flat_hooks(hooks_obj, events=TOOL_EVENTS, skip_dispatcher=False):
    """(event, matcher, command, timeout) for every command hook, in list order."""
    rows = []
    for event in events:
        for block in (hooks_obj.get("hooks") or {}).get(event) or []:
            for hook in block.get("hooks") or []:
                command = hook.get("command") or ""
                if skip_dispatcher and DISPATCHER_SCRIPT in command:
                    continue
                rows.append((event, block.get("matcher"), command, hook.get("timeout")))
    return rows


# --------------------------------------------------------------------------- reading the installed pair


class RegistryUnreadable(Exception):
    """The settings carry the dispatcher slot but the registry that holds the real hooks cannot be read."""


def registry_path(environ=None):
    """Where the registry lives: HOOK_DISPATCHER_REGISTRY, else core/config/hook-registry.json under
    CLAUDE_PROJECT_DIR, else under the checkout this file is in."""
    environ = os.environ if environ is None else environ
    explicit = environ.get("HOOK_DISPATCHER_REGISTRY")
    if explicit:
        return explicit
    project_dir = environ.get("CLAUDE_PROJECT_DIR") or os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(project_dir, "core", "config", "hook-registry.json")


def effective_settings(settings, registry=None):
    """``settings`` with its tool-event hooks listed as separate slots would list them.

    Once the pair is installed, ``settings["hooks"]`` names ONE dispatcher slot per tool event and the
    real hooks live in the registry. A reader that asks "is hook X registered for tool Y?" or "which
    scripts do the hooks run?" must read through here. Each tool event comes back as the registry's
    blocks in the registry's order, and every slot that stayed (the protected ones) is joined into the
    registry block with its matcher, so a matcher has the one block it had in the per-slot file; a kept
    slot whose matcher the registry lacks follows them. Every other event is untouched. Settings
    without the slot come back as they are, so a reader answers the same before and after the install.
    The hooks and blocks are the per-slot file's; the order of a kept hook against a moved one inside
    a block is not (``check`` compares the same way).

    ``registry`` is a parsed registry, or None for the file at ``registry_path()``. When the slot is
    there and the registry is not readable this raises RegistryUnreadable, because two slots read as
    the whole list is the answer this function exists to prevent. The dispatcher does not use it: it
    reads the registry alone.
    """
    if not _already_dispatching(settings):
        return settings
    if registry is None:
        path = registry_path()
        try:
            registry = load_json(path)
        except (OSError, ValueError) as exc:
            raise RegistryUnreadable("cannot read the hook registry %s (%s)" % (path, exc)) from exc
    if not isinstance(registry, dict) or not isinstance(registry.get("hooks"), dict):
        raise RegistryUnreadable("the hook registry is not an object with a hooks object")
    effective = json.loads(json.dumps(settings))
    for event in TOOL_EVENTS:
        kept, has_slot = [], False
        for block in (effective.get("hooks") or {}).get(event) or []:
            hooks = block.get("hooks") or []
            own = [h for h in hooks if DISPATCHER_SCRIPT not in (h.get("command") or "")]
            has_slot = has_slot or len(own) != len(hooks)
            if own:
                kept.append(dict(block, hooks=own))
        if not has_slot:
            continue
        blocks = json.loads(json.dumps(registry["hooks"].get(event) or []))
        home = {}
        for block in blocks:
            home.setdefault(block.get("matcher"), block)
        rest = []
        for block in kept:
            if block.get("matcher") in home:
                target = home[block.get("matcher")]
                target["hooks"] = list(target.get("hooks") or []) + block["hooks"]
            else:
                rest.append(block)
        effective["hooks"][event] = blocks + rest
    return effective


def check(settings):
    """Findings (empty when the candidate built from ``settings`` loses nothing and passes the anchor)."""
    findings = []
    try:
        candidate, registry = split_for_dispatcher(settings)
    except ValueError as exc:
        return [str(exc)]
    original = sorted(map(repr, flat_hooks(settings)))
    rebuilt = sorted(map(repr, flat_hooks(registry) + flat_hooks(candidate, skip_dispatcher=True)))
    if original != rebuilt:
        lost = sorted(set(original) - set(rebuilt))
        extra = sorted(set(rebuilt) - set(original))
        findings.append("registry plus kept slots differ from the per-slot hooks: lost=%s extra=%s" % (lost[:3], extra[:3]))
    ok, reason = _validator_module()._validate(json.dumps(candidate))
    if not ok:
        findings.append("structural validator refuses the candidate: %s" % reason)
    for event in TOOL_EVENTS:
        slots = [h for _, _, c, _ in flat_hooks(candidate, (event,)) for h in [c] if DISPATCHER_SCRIPT in c]
        if len(slots) != 1:
            findings.append("%s carries %d dispatcher slots, expected 1" % (event, len(slots)))
        for _, matcher, command, _ in flat_hooks(registry, (event,)):
            if not _SIMPLE_COMMAND.match(command):
                findings.append("%s %s: command outside the simple shape both harnesses run alike: %r" % (event, matcher, command))
    return findings


def main(argv=None):
    parser = argparse.ArgumentParser(description="Hook registry builder and checker.")
    parser.add_argument("action", choices=("check", "candidate"))
    parser.add_argument("--settings", default=None)
    parser.add_argument("--out-dir", default=None)
    args = parser.parse_args(argv)
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    settings = load_json(args.settings or os.path.join(root, ".claude", "settings.json"))
    try:
        candidate, registry = split_for_dispatcher(settings)
    except ValueError as exc:
        print("FINDING:", exc)
        return 1
    if args.action == "check":
        findings = check(settings)
        for finding in findings:
            print("FINDING:", finding)
        print("per-slot tool hooks: %d | registry: %d | kept slots + dispatchers: %d | findings: %d" % (
            len(flat_hooks(settings)), len(flat_hooks(registry)), len(flat_hooks(candidate)), len(findings)))
        return 1 if findings else 0
    if not args.out_dir:
        parser.error("candidate needs --out-dir")
    out = os.path.abspath(args.out_dir)
    if os.path.commonpath([out, root]) == root and os.path.relpath(out, root).split(os.sep)[0] in ("core", ".claude"):
        parser.error("--out-dir must not be inside core/ or .claude/: the candidate is for inspection, not for the live tree")
    os.makedirs(out, exist_ok=True)
    for name, doc in (("settings.candidate.json", candidate), ("hook-registry.json", registry)):
        with open(os.path.join(out, name), "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2)
            fh.write("\n")
        print("wrote", os.path.join(out, name))
    return 0


if __name__ == "__main__":
    sys.exit(main())
