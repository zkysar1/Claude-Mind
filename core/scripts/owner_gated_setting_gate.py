#!/usr/bin/env python3
"""owner_gated_setting_gate.py -- the write-time gate for owner-gated settings (, guard-795).

WHY IT EXISTS. Some settings are not the fleet's to change: their VALUE is the owner's
decision, said in a standing directive (guard-795: a spend setting, changed in either
direction). The directive was honor-system at the file write. Nothing looked at the Write /
Edit / MultiEdit calls that author the files such a setting lives in, so the only defence
was a reader remembering the rule at the moment of the edit. This module is the check at
that moment.

THE PREDICATE IS DATA, THE MODULE IS GENERIC. The core names no setting. The world owns the
registry, world/config/owner-gated-settings.yaml (the paid-probe registry's pattern: core
ships generic, the world ships the domain):

    settings:
      - id: <stable id>
        guard: guard-NNN                 # optional, named in the refusal
        name: SETTING_NAME               # the token that is assigned
        value_regex: '\\d+'              # optional: what a value looks like (no capture groups)
        sites:
          - path: svc/deploy.py          # a path SUFFIX: a file the setting is written in
            authorized: [1]              # the values the owner has ratified for THIS site
            ratified_by: "<the owner's directive and its date>"

A write to a registered site is judged on the values bound to the name in the text it puts
down against the text it replaces (Edit / MultiEdit: that edit's old_string, judged per edit;
Write: the file as it stands on disk). A binding is `NAME=1`, `NAME = 1`, `NAME: 1`,
`"NAME": "1"` or a default argument `("NAME", "1")`. A line that starts with a comment marker
(#, //, /*, *) binds nothing, so the prose that documents a setting stays editable.

REFUSED: a write that (a) ADDS a binding whose value the owner has not ratified for that
site, or (b) REMOVES the last ratified binding the replaced text held and puts none back,
which would silently return the setting to the code's own default. Every other write passes,
deliberately: a line of the file that is not the setting, a comment, a binding of some other
name, a rewrite that leaves the bindings unchanged, and RETURNING a setting to a ratified
value. That last one matters: a directive that lapsed is carried out by the write that
restores the ratified value, and refusing it would strand the setting where the lapse left it.

THE REMEDY IS THE REGISTRY. When the owner ratifies a new value, record it on the site with
`ratified_by` naming the directive and its date, then write again. That edit is deliberate,
dated and visible in the world's change history: the one place the owner's decision becomes
data. The registry is agent-editable by design, so this gate stops the unreasoned change; it
does not stop a deliberate one made in two steps. A site entry without `ratified_by` is not
honored, so a bare value cannot be added without saying whose decision it is. The refusal text
does not name this route on purpose (guard-5502): a refusal that ends with its own exception
is read as a procedure, so the route is documented here and in the registry header.

FAIL-OPEN, LOUDLY (guard-142, guard-3737). A refusal blocks work, so the gate's OWN failure
never blocks. No registry file here is the designed inert state and costs one stat. An
unreadable registry, or an internal error, returns `unavailable` and leaves a fail_open
firing row, so an inert gate cannot pass for a clean one. A malformed entry is skipped and
NAMED; the entries around it stay enforced. The hot path leaves no row (a row per Write would
cost more than the check); a row is left when a registered site's text naming the setting was
judged and for every fail-open, labelled in extra.decision_path (guard-502). The hook runs on
every Write and Edit, so the registry is read only when the registry file exists on this box
AND names the file being written (a substring test on its raw text). The loader that other
callers use is NOT called here: it asks the storage backend to materialise a missing overlay,
which would put a remote round trip on every write in a world that never adopted the registry.
Cost: a registry that exists only in remote storage is inert on a box until something
materialises it locally.

KNOWN LIMITS, stated so a clean verdict is not over-read: a write made through Bash (heredoc,
redirect, sed -i, an inline script), a setting changed through a service API or a cloud CLI,
a merge or checkout that brings the change in (no Write / Edit call is made), NotebookEdit, a
file that is not a registered site, a site that was renamed or moved, and a value spelled
with a variable (it binds nothing, so replacing a ratified binding with one is refused as a
removal). Rows carry counts, names and values only, never the text written.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

GATE_ID = "owner-gated-setting-write-gate"
REGISTRY_NAME = "owner-gated-settings"
WRITE_TOOLS = ("Write", "Edit", "MultiEdit")
DEFAULT_VALUE_RE = r"[A-Za-z0-9_.\-]+"
_COMMENT_STARTS = ("#", "//", "/*", "*")
_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CALLER = "path-resolution-hook"
_DISK = object()        # a Write's baseline is the file on disk, not a string in the call


@dataclass
class Verdict:
    decision: str                       # allow | refuse | unavailable
    message: str = ""                   # deny text, ready for the hook (refuse only)
    notes: list = field(default_factory=list)   # why the gate was unavailable, or what the registry skipped


def _norm(path):
    return (path or "").replace("\\", "/").strip().casefold()


def _basename(path):
    return (path or "").replace("\\", "/").rsplit("/", 1)[-1]


def _binding_re(name, value_re):
    """name, an optional closing quote, one of = : ,, an optional opening quote, then the value.
    The name is bounded on both sides, so a longer identifier that contains it binds nothing.
    The value pattern is compiled ON ITS OWN first: spliced into the template, an unbalanced one
    (a lone '[') swallows the closing group and the boundary and still compiles, to another pattern."""
    if re.compile(value_re).groups:
        raise ValueError("value_regex must not contain capture groups")
    return re.compile(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"""["']?[ \t]*[=:,][ \t]*["']?(""" + value_re
                      + r")(?![A-Za-z0-9_])")


def _scalar(value):
    """A ratified value as the string it is compared as. Only an int or a string: a YAML bool
    (yes / no read as one) is a registry mistake, not a value."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    text = str(value).strip()
    return text or None


def parse_registry(raw):
    """(settings, problems) from the registry mapping. NEVER raises.

    A malformed setting or site is skipped and named in `problems`; the entries around it stay
    enforced. A registry with no `settings` key is empty, not broken."""
    settings, problems = [], []
    try:
        entries = raw.get("settings") if isinstance(raw, dict) else None
        if entries is None:
            return [], []
        if not isinstance(entries, list):
            return [], ["settings is a " + type(entries).__name__ + ", not a list"]
        for i, entry in enumerate(entries):
            label = "settings[" + str(i) + "]"
            if not isinstance(entry, dict):
                problems.append(label + " is not a mapping")
                continue
            sid, name = entry.get("id"), entry.get("name")
            if not isinstance(sid, str) or not sid.strip():
                problems.append(label + " has no id")
                continue
            label = "setting '" + sid.strip() + "'"
            if not isinstance(name, str) or not _NAME_RE.match(name):
                problems.append(label + " has no usable name (an identifier)")
                continue
            try:
                rx = _binding_re(name, entry.get("value_regex", DEFAULT_VALUE_RE))
            except (re.error, TypeError, ValueError) as exc:
                problems.append(label + " has an unusable value_regex (" + type(exc).__name__ + ")")
                continue
            good = []
            raw_sites = entry.get("sites")
            for j, site in enumerate(raw_sites if isinstance(raw_sites, list) else []):
                where = label + " site " + str(j + 1)
                path = site.get("path") if isinstance(site, dict) else None
                auth = site.get("authorized") if isinstance(site, dict) else None
                who = site.get("ratified_by") if isinstance(site, dict) else None
                values = [_scalar(v) for v in auth] if isinstance(auth, list) else []
                if not isinstance(path, str) or not _norm(path).strip("/"):
                    problems.append(where + " has no path")
                elif not values or None in values:
                    problems.append(where + " has no usable authorized list (ints or strings)")
                elif not isinstance(who, str) or not who.strip():
                    problems.append(where + " has no ratified_by: a value must say whose decision it is")
                else:
                    good.append({"path": _norm(path).strip("/"), "authorized": frozenset(values)})
            if not good:
                problems.append(label + " has no usable site, so it gates nothing")
                continue
            settings.append({"id": sid.strip(), "guard": str(entry.get("guard") or "").strip(),
                             "name": name, "rx": rx, "sites": good})
    except Exception as exc:        # a registry the parser cannot read must not read as a clean one
        return [], ["registry unreadable: " + type(exc).__name__]
    return settings, problems


def bindings(text, rx):
    """The values bound to the name in `text`, in order. A comment line binds nothing."""
    if not isinstance(text, str):
        return []
    out = []
    for line in text.split("\n"):
        if line.lstrip().startswith(_COMMENT_STARTS):
            continue
        out.extend(m.group(1) for m in rx.finditer(line))
    return out


def compare(old_values, new_values, authorized):
    """None when the change is allowed, else (kind, added, removed). Pure.

    kind "adds": a value the owner has not ratified is now bound. kind "removes": the text held
    a ratified binding and now holds none, so the setting would fall back to the code's own
    default; dropping one of several ratified bindings leaves it bound and passes."""
    added = Counter(new_values) - Counter(old_values)
    removed = Counter(old_values) - Counter(new_values)
    added_l, removed_l = sorted(added.elements()), sorted(removed.elements())
    if any(v not in authorized for v in added_l):
        return ("adds", added_l, removed_l)
    if any(v in authorized for v in old_values) and not any(v in authorized for v in new_values):
        return ("removes", added_l, removed_l)
    return None


def _site_for(setting, norm_path):
    for site in setting["sites"]:
        if norm_path == site["path"] or norm_path.endswith("/" + site["path"]):
            return site
    return None


def _existing_text(file_path):
    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""           # a file that is not there carries nothing


def _units(tool_name, tool_input):
    """(label, new_text, old_text) per write unit; old_text _DISK means the file on disk."""
    if tool_name == "Write":
        return [("", tool_input.get("content"), _DISK)]
    if tool_name == "Edit":
        return [("", tool_input.get("new_string"), tool_input.get("old_string"))]
    edits = tool_input.get("edits")
    if not isinstance(edits, list):
        return []
    return [("edit %d of %d" % (i, len(edits)), e.get("new_string"), e.get("old_string"))
            for i, e in enumerate(edits, 1) if isinstance(e, dict)]


def _values(vals):
    return "[" + ", ".join(vals) + "]" if vals else "none"


def _message(setting, site, tool_name, file_path, label, kind, added, removed):
    """Built by concatenation, never str.format: a template that meets text with a brace in
    it raises, and a raise here is a silent fail-open (guard-3803). The text names no remedy
    on purpose (guard-5502): the route is in the module doc and the registry header."""
    what = tool_name + (" (" + label + ")" if label else "")
    guard = setting["guard"]
    if kind == "adds":
        act = ("would bind the owner-gated setting " + setting["name"] + " to " + _values(added) + " in "
               + str(file_path) + " (it holds " + _values(removed) + " in the text this replaces)")
    else:
        act = ("would remove the ratified binding of the owner-gated setting " + setting["name"] + " "
               + _values(removed) + " from " + str(file_path) + " without putting one back, so the setting "
               "would silently fall back to the code's own default")
    return (GATE_ID + ": REFUSED by the owner-gated-setting write gate (" + (guard + ", " if guard else "")
            + "g-306-572) -- this " + what + " " + act + ". Nothing was written.\n"
            "The value of " + setting["name"] + " at this site is the owner's decision; the owner has ratified "
            + _values(sorted(site["authorized"])) + " for it. Returning it to a ratified value is never refused, "
            "and neither is a write that leaves its bindings unchanged or touches any other line or a comment. "
            "A change to this value is the owner's call: raise it with the owner, and do not write it by another route.")


def _telemetry(decision, tool_name, file_path, path, *, setting=None, added=(), removed=(), error=None,
               registry_error=None):
    """One gate-firings row per judgment that scanned a registered site's text, and one per
    fail-open. A gate wrapped in a fail-open handler is indistinguishable from an inert one unless
    the call itself leaves a trace (guard-3737). `path` is the branch label (guard-502). `error` is
    for a caught exception only; a registry validation message goes in `registry_error` (guard-1743).
    Names, counts and values only, never the text. Best-effort, never raises."""
    try:
        import _gate_log
        extra = {"decision_path": path, "tool": tool_name, "basename": _basename(file_path),
                 "setting": setting, "added": list(added), "removed": list(removed)}
        if registry_error is not None:
            extra["registry_error"] = registry_error
        _gate_log.log(
            GATE_ID, {"allow": "noop", "refuse": "block", "unavailable": "fail_open"}[decision],
            caller=_CALLER, trigger_matched=setting if decision == "refuse" else None, gate_error=error,
            extra=extra)
    except Exception:
        pass


def _registry_file():
    """Where this box keeps the registry. The loader's own resolver, so the two cannot disagree
    about which world; NOT load_world_config, which materialises a missing overlay (module doc)."""
    from _world_config import _resolve_world_dir
    world = _resolve_world_dir()
    return None if world is None else Path(world) / "config" / (REGISTRY_NAME + ".yaml")


def _load_registry(file_path):
    """(settings, problems), or None when no registered site can end with this file's name."""
    path = _registry_file()
    if path is None or not path.is_file():
        return None
    raw = path.read_text(encoding="utf-8", errors="replace")
    if _basename(file_path).casefold() not in raw.casefold():
        return None
    import yaml
    return parse_registry(yaml.safe_load(raw))


def _judge(tool_name, tool_input, file_path, registry, record):
    if tool_name not in WRITE_TOOLS or not isinstance(tool_input, dict) \
            or not isinstance(file_path, str) or not file_path.strip():
        return Verdict("allow")
    loaded = _load_registry(file_path) if registry is None else parse_registry(registry)
    if loaded is None:
        return Verdict("allow")         # inert by design: no registry here, or no site ends with this name
    settings, problems = loaded
    norm = _norm(file_path)
    hits = [(st, site) for st in settings for site in [_site_for(st, norm)] if site is not None]
    notes = ["registry entry skipped: " + p for p in problems]
    if not hits:
        if problems:
            if record:
                _telemetry("unavailable", tool_name, file_path, "registry_entry_skipped",
                           registry_error=problems[0])
            return Verdict("unavailable", notes=notes)
        return Verdict("allow")
    scanned, disk = False, None
    for label, new, old in _units(tool_name, tool_input):
        if not isinstance(new, str):
            continue
        if old is _DISK:
            disk = _existing_text(file_path) if disk is None else disk
            old = disk
        elif not isinstance(old, str):
            old = ""                    # an absent old_string is an empty baseline, not the file on disk
        for setting, site in hits:
            if setting["name"] not in new and setting["name"] not in old:
                continue
            scanned = True
            found = compare(bindings(old, setting["rx"]), bindings(new, setting["rx"]), site["authorized"])
            if found is not None:
                kind, added, removed = found
                if record:
                    _telemetry("refuse", tool_name, file_path, "refuse_" + kind, setting=setting["id"],
                               added=added, removed=removed)
                return Verdict("refuse", _message(setting, site, tool_name, file_path, label, kind, added, removed),
                               notes)
    if scanned and record:
        _telemetry("allow", tool_name, file_path, "allow_scanned", setting=hits[0][0]["id"])
    return Verdict("allow", notes=notes)


def check(tool_name, tool_input, file_path, *, registry=None, record=True):
    """Judge one Write / Edit / MultiEdit call. NEVER raises.

    `refuse` means the hook must deny with verdict.message; `allow` and `unavailable` mean
    proceed. registry=None reads the world's registry; a mapping is used as given (tests);
    {} means deliberately none. record=False leaves no firing row."""
    try:
        return _judge(tool_name, tool_input, file_path, registry, record)
    except Exception as exc:        # the gate's own failure fails OPEN, and says so (guard-142, guard-3737)
        if record:
            _telemetry("unavailable", tool_name, file_path, "gate_exception", error=type(exc).__name__)
        return Verdict("unavailable", notes=[GATE_ID + ": unavailable (" + type(exc).__name__ + ")"])
