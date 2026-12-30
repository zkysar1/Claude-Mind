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

A hook entry may also carry ``"needles"``: the extended regular expressions its wrapper hands to
``hook_bash_cannot_fire`` (_hook_bash_cheap.sh), every one a necessary condition of the gate acting.
A payload that matches none of them cannot make the gate act, so ``can_fire`` says the dispatcher
need not start it (see "needles" below). It may carry ``"path_needles"`` too: expressions of which the
call's ``tool_input.file_path`` must match one for the gate to act (see "path needles" below).
A hook whose answer is always silent may carry ``"min_interval_s"``: the dispatcher then starts it at
most once per that many seconds for one session and tool event (``hook_dispatch.throttled``).
A hook that counts steps may carry ``"per_step": true``: in a session that runs its tools from scripts the dispatcher
then starts it for a script and not for the commands the script runs, and never for a wait (``hook_dispatch.off_step``).
A hook whose launcher has a cheap exit may carry ``"silent_when"``: the name of the check in hook_silent.py
that reads that exit in the dispatcher's own process, so the child is not started for a call it would pass in
silence (``hook_dispatch.passes_in_silence``).
A hook may carry ``"in_process"``: the name of the answerer in hook_inprocess.py that works its whole answer out in the dispatcher's
own process, and ``"answers_on"``: the kinds of box (``hook_inprocess.BOX_KINDS``) where that answer is used. On the others the child
runs and the two answers are compared (``hook_dispatch.child_result``).

Anything that asks which hooks are registered reads ``effective_settings(settings)``, never the
``hooks`` key of settings.json directly: once the pair is installed that key names two dispatcher
slots and the rest of the list lives in the registry.

CLI (read-only unless --out-dir is given):
    py -3 core/scripts/hook_registry.py check [--settings PATH]
    py -3 core/scripts/hook_registry.py candidate --out-dir DIR [--settings PATH]
Design and contract: core/config/conventions/hook-dispatcher.md
"""

import json
import math
import os
import re
import sys

# The ONE canonical scope spelling of a path (), shared with tree_write_fence.py and the
# launcher's bash hint so the dispatcher port, the python fence and the bash front-end cannot drift
# apart. test_hook_dispatch_path_needles.py asserts they give the same verdict for every path.
from path_scope import canonical_path  # noqa: E402

# argparse (the CLI) and importlib.util (the builder) are imported where they are used: the dispatcher imports this
# module on every tool call and needs neither.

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

# A child command is `bash $CLAUDE_PROJECT_DIR/<path> [simple args]`, the variable with or without double
# quotes: the one shape both harnesses run the same way (one through a shell, one as an argv array).
# Anything richer is refused. A command in settings.json needs the quotes, because a shell runs it.
_SIMPLE_COMMAND = re.compile(r'^bash (?:"\$CLAUDE_PROJECT_DIR"|\$CLAUDE_PROJECT_DIR)/[\w./-]+( [\w./=:@+-]+)*$')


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
            row = {"command": command, "timeout": hook.get("timeout")}
            for key in ("needles", "path_needles", "min_interval_s", "per_step", "silent_when", "in_process", "answers_on"):
                if key in hook:
                    row[key] = hook[key]
            out.append(row)
    return out


def command_words(command):
    """The words of a simple command, as a shell reads them: quotes group and are dropped, wherever they stand in a word. On
    Windows a backslash is a path separator and never an escape. The sequential harness splits by the same rule."""
    import shlex

    if os.name != "nt":
        return shlex.split(command)
    lexer = shlex.shlex(command, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    lexer.escape = ""
    return list(lexer)


def command_key(command):
    """What ``command`` runs, however it is quoted: two spellings of one command have the same key. A command that cannot be
    split is its own key."""
    try:
        return tuple(command_words(command or ""))
    except ValueError:
        return (command,)


def command_argv(command, project_dir):
    """The argv a child command runs as: split like a shell would split a simple command, then
    ``$CLAUDE_PROJECT_DIR`` filled in. In this order a project folder with a space in its path stays
    one word, quoted or not. The same two steps the sequential harness takes, plus the one its shell
    takes unasked: a bare ``bash`` becomes the bash a shell would find."""
    argv = [word.replace("${CLAUDE_PROJECT_DIR}", project_dir).replace("$CLAUDE_PROJECT_DIR", project_dir)
            for word in command_words(command)]
    if os.name == "nt" and argv and argv[0] == "bash":
        # Popen(["bash", ...]) lets CreateProcess search System32 before PATH and start the WSL
        # launcher, which can block forever (guard-580). Every registry command starts this way.
        from _runtime_bash import BASH

        argv[0] = BASH
    return argv


# --------------------------------------------------------------------------- needles

# `hook_bash_cannot_fire` (_hook_bash_cheap.sh) lets a gate's wrapper approve in silence when the raw payload text matches none of its
# needles, is not empty and holds no backslash-u. can_fire is that reading made once, in the dispatcher, so the process the wrapper would
# have been is never created. It is the helper's own rule ported: bash matches in the C locale, so the payload is read as bytes (latin-1)
# and a bracket class means its C-locale set. A needle outside the subset ere_to_python accepts is refused, and a refused list leaves the
# hook in: the gate is the safety, the skip only a saving. test_hook_dispatch_needles.py reads every wrapper's real arguments, compares
# them with the registry, and runs this port against the real helper.

NEEDLE_PAYLOAD_LIMIT = 65536  # past this many bytes no needle is read and every child runs: a payload that long is a heredoc, not a probe

# Path needles. An Edit or Write gate can leave at once, silent and with no effect, for a file_path outside its scope (`_in_scope_hint` in
# tree-write-fence.sh and its python twin `in_scope`). `path_needles` is that scope as expressions a path must match one of. It is read on
# the JSON-decoded `tool_input.file_path` with every backslash taken as a slash, which is what the hint does to the path it is given. A
# Windows path arrives as `C:\\...`, which the wrapper's bash front-end does not serve: the call then pays a python line, a session-binding
# read and a second python, so there the skip saves the most. Same engine as the raw needles, same rule: what is not decided runs the child.
PATH_LIMIT = 4096  # past this many characters a path is not read and the child runs: it bounds the backtracking of a `.*` in a needle

_ESCAPABLE = ".[]()*+?{}|^$\\"
_POSIX_CLASS_RANGES = {
    "alnum": ((0x30, 0x39), (0x41, 0x5A), (0x61, 0x7A)),
    "alpha": ((0x41, 0x5A), (0x61, 0x7A)),
    "blank": ((0x09, 0x09), (0x20, 0x20)),
    "cntrl": ((0x00, 0x1F), (0x7F, 0x7F)),
    "digit": ((0x30, 0x39),),
    "graph": ((0x21, 0x7E),),
    "lower": ((0x61, 0x7A),),
    "print": ((0x20, 0x7E),),
    "punct": ((0x21, 0x2F), (0x3A, 0x40), (0x5B, 0x60), (0x7B, 0x7E)),
    "space": ((0x09, 0x0D), (0x20, 0x20)),
    "upper": ((0x41, 0x5A),),
    "xdigit": ((0x30, 0x39), (0x41, 0x46), (0x61, 0x66)),
}
_NEEDLE_CACHE = {}


def _bracket(ere, i):
    """(Python character class, index after the closing ``]``) of the bracket expression that opens at ``ere[i]``."""
    n = len(ere)
    i += 1
    negate = i < n and ere[i] == "^"
    if negate:
        i += 1
    ranges = []
    first = True
    while True:
        if i >= n:
            raise ValueError("unterminated bracket expression")
        c = ere[i]
        if c == "]" and not first:
            i += 1
            break
        first = False
        if c == "[" and i + 1 < n and ere[i + 1] in ":.=":
            end = ere.find(":]", i + 2) if ere[i + 1] == ":" else -1
            if end < 0:
                raise ValueError("collating symbols, equivalence classes and unterminated classes are not supported")
            name = ere[i + 2:end]
            if name not in _POSIX_CLASS_RANGES:
                raise ValueError("unknown character class [:%s:]" % name)
            ranges.extend(_POSIX_CLASS_RANGES[name])
            i = end + 2
            continue
        lo = ord(c)
        if lo > 0x7F:
            raise ValueError("non-ASCII needle")
        if i + 2 < n and ere[i + 1] == "-" and ere[i + 2] != "]":  # a backslash is an ordinary member here, as in POSIX
            hi = ord(ere[i + 2])
            if ere[i + 2] == "[" or hi > 0x7F or hi < lo:
                raise ValueError("invalid range")
            ranges.append((lo, hi))
            i += 3
        else:
            ranges.append((lo, lo))
            i += 1
    parts = ["\\x%02x" % lo if lo == hi else "\\x%02x-\\x%02x" % (lo, hi) for lo, hi in sorted(set(ranges))]
    return "[" + ("^" if negate else "") + "".join(parts) + "]", i


def ere_to_python(ere):
    """Python pattern text (compile it with ``re.DOTALL``) that matches wherever the bash ERE ``ere`` matches in the C locale, or
    ValueError for anything outside the subset the needles use: literals, ``.``, ``\\`` before a metacharacter, bracket
    expressions with POSIX classes, groups, ``|``, ``* + ?`` and the ``^`` / ``$`` anchors. Whether a match EXISTS is all the
    dispatcher asks, and that does not depend on the leftmost-longest rule, so a backtracking engine answers it alike."""
    out = []
    i, n, depth = 0, len(ere), 0
    last = "start"  # start | open | alt | atom | quant | anchor
    while i < n:
        c = ere[i]
        if c == "\\":
            if i + 1 >= n or ere[i + 1] not in _ESCAPABLE:
                raise ValueError("unsupported escape at %d" % i)
            out.append(re.escape(ere[i + 1]))
            i += 2
            last = "atom"
        elif c == "[":
            cls, i = _bracket(ere, i)
            out.append(cls)
            last = "atom"
        elif c == "(":
            depth += 1
            out.append("(?:")
            i += 1
            last = "open"
        elif c == ")":
            if depth == 0 or last in ("open", "alt"):
                raise ValueError("unbalanced or empty group at %d" % i)
            depth -= 1
            out.append(")")
            i += 1
            last = "atom"
        elif c == "|":
            if last in ("start", "open", "alt"):
                raise ValueError("empty alternative at %d" % i)
            out.append("|")
            i += 1
            last = "alt"
        elif c in "*+?":
            if last != "atom":
                raise ValueError("a repetition must follow an atom (at %d)" % i)
            out.append(c)
            i += 1
            last = "quant"
        elif c == "{":
            raise ValueError("intervals are not supported")
        elif c == ".":
            out.append(".")
            i += 1
            last = "atom"
        elif c == "^":
            out.append("^")
            i += 1
            last = "anchor"
        elif c == "$":
            out.append("\\Z")  # POSIX `$` is the end of the string; Python's own also matches before a final newline
            i += 1
            last = "anchor"
        else:
            if ord(c) > 0x7F:
                raise ValueError("non-ASCII needle")
            out.append(re.escape(c))
            i += 1
            last = "atom"
    if depth or last in ("open", "alt"):
        raise ValueError("unbalanced group or empty alternative")
    return "".join(out)


def compile_needles(needles):
    """The compiled patterns of a needle list, or None when it is not one this module can read: not a non-empty list of strings, or
    a string outside the subset ``ere_to_python`` accepts. An empty list is refused on purpose, since it would match nothing and
    so license leaving the hook out for every payload."""
    if not isinstance(needles, (list, tuple)) or not needles or not all(isinstance(n, str) for n in needles):
        return None
    key = tuple(needles)
    if key not in _NEEDLE_CACHE:
        try:
            _NEEDLE_CACHE[key] = [re.compile(ere_to_python(n), re.DOTALL) for n in key]
        except (ValueError, re.error):
            _NEEDLE_CACHE[key] = None
    return _NEEDLE_CACHE[key]


def _lacks_needle(needles, payload):
    """True only when ``payload`` is one the raw needles can judge and it matches none of them."""
    if not payload or len(payload) > NEEDLE_PAYLOAD_LIMIT or b"\\u" in payload:
        return False
    patterns = compile_needles(needles)
    if patterns is None:
        return False
    text = payload.decode("latin-1")
    return not any(pattern.search(text) for pattern in patterns)


def _lacks_path_needle(path_needles, payload, tool_name=None):
    """True only when ``payload`` is a JSON document whose ``tool_input`` path field is a non-empty string of at most PATH_LIMIT
    characters that, with every backslash read as a slash, matches none of ``path_needles``. The path field is ``file_path`` for
    most tools and ``path`` for Grep, Glob and LS (measured 2026-12-09, g-378-17410; LS: g-391-424). The path is decoded as the
    hooks' own python line decodes it and matched as the bytes bash would hold (UTF-8, read as latin-1), as the raw needles are."""
    patterns = compile_needles(path_needles)
    if patterns is None or not isinstance(payload, (bytes, bytearray)) or not payload:
        return False
    document = json.loads(payload)
    tool_input = document.get("tool_input") if isinstance(document, dict) else None
    field = "path" if tool_name in ("Grep", "Glob", "LS") else "file_path"
    path = tool_input.get(field) if isinstance(tool_input, dict) else None
    if not isinstance(path, str) or not path or len(path) > PATH_LIMIT:
        return False
    # Canonicalise first (): the same literal folding tree_write_fence.in_scope and the
    # launcher's bash hint apply, so a node spelled in a form the file system folds (upper case,
    # trailing dot, stream suffix) matches the lowercase needle here exactly as it does in the fence.
    text = canonical_path(path).encode("utf-8").decode("latin-1")
    return not any(pattern.search(text) for pattern in patterns)


def can_fire(spec, payload, tool_name=None):
    """False only when ``spec`` (a ``select_children`` row) declares needles or path_needles and ``payload`` (the bytes its child
    would read on stdin) cannot make the hook act. Needles: the payload is not empty, is no longer than NEEDLE_PAYLOAD_LIMIT, holds
    no backslash-u (a ``\\uXXXX`` escape can spell any character, so the text is not the command) and matches none of them.
    Path needles: the payload's ``tool_input`` path field is a plain path (see ``_lacks_path_needle``) that matches none of them.
    A hook that declares both is left out when either says it cannot act. Anything this cannot decide, including an error, says
    True: the child runs."""
    needles = spec.get("needles") if isinstance(spec, dict) else None
    path_needles = spec.get("path_needles") if isinstance(spec, dict) else None
    if needles is None and path_needles is None:
        return True
    try:
        if needles is not None and _lacks_needle(needles, payload):
            return False
        if path_needles is not None and _lacks_path_needle(path_needles, payload, tool_name=tool_name):
            return False
        return True
    except Exception:  # noqa: BLE001 -- a failure to decide runs the child
        return True


# --------------------------------------------------------------------------- builder


def _validator_module():
    import importlib.util

    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings-structural-validator.py")
    spec = importlib.util.spec_from_file_location("settings_structural_validator", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def protected_hooks():
    """The (event, matcher, command substring) tuples the structural anchor requires to stay
    registered as their own slots. Read from the anchor, so the builder follows it."""
    return list(_validator_module().PROTECTED_HOOKS)


def validate_settings(settings):
    """(ok, reason): the structural anchor's own verdict on a settings document."""
    return _validator_module()._validate(json.dumps(settings))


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


def dispatcher_slot(registry, event):
    """The one dispatcher block (matcher ``*``) a tool event carries, its timeout sized to ``registry``."""
    return {
        "matcher": "*",
        "hooks": [{
            "type": "command",
            "command": 'bash "$CLAUDE_PROJECT_DIR"/core/scripts/%s %s' % (
                DISPATCHER_SCRIPT, "pre" if event == "PreToolUse" else "post"),
            "timeout": worst_case_seconds(registry, event) + 10,
        }],
    }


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
        candidate["hooks"][event] = [dispatcher_slot(registry, event)] + [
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
    ok, reason = validate_settings(candidate)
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
    import argparse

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
