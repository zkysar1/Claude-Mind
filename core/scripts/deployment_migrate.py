#!/usr/bin/env python3
"""Bring a deployment's own files up to what the release it just installed asks of them ().

An install keeps a few files whole because each holds content only that deployment owns
(core/config/conventions/pull-promotion.md): .claude/settings.json, the Gate D corpus's home, the
root .gitattributes. When a release changes what such a file must carry, the deployment used to
make that change by hand at every install. This is that change, made once by the release. Every
step is idempotent, edits only what the release owns inside the file and leaves the deployment's
own content alone, and reports one row: current, changed, pending, skipped or refused.

  attributes  the release's merge routes in .git/info/attributes (git_attributes_block.py)
  gate-d      the Gate D corpus out of core/config into <world>/config, checked by sha256, then the
              GATE_D_CORPUS_PATH that named it dropped: the wrapper's default finds it in the world
  settings    .claude/settings.json. The tool events take the dispatcher layout (a hook the release
              registry runs leaves the file, a deployment's own stay beside the dispatcher slot), and
              each hook core/config/settings-hooks-required.json lists for the other events is added
              when missing and has a lower timeout raised, never lowered. The result must pass the
              structural validator and lose no hook, or the file is left as it was.

Install flows call migrate(apply=True) (framework_pull.record_installed). By hand:
    py -3 core/scripts/deployment_migrate.py [--apply] [--root DIR] [--world DIR] [--json]
Without --apply nothing is written; the exit code says whether anything would be (0 no, 3 yes).
A refused step leaves its files as they were and exits 1. Design: core/config/conventions/hook-dispatcher.md.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import git_attributes_block  # noqa: E402
import hook_registry as hr  # noqa: E402

SETTINGS = Path(".claude") / "settings.json"
REGISTRY = Path("core") / "config" / "hook-registry.json"
REQUIRED = Path("core") / "config" / "settings-hooks-required.json"
CORPUS_DIR = Path("core") / "config"
GATE_D_WRAPPER = Path("core") / "scripts" / "gate-d-inject.sh"
GATE_D_ENV = "GATE_D_CORPUS_PATH"
# The one name the wrapper looks for in the world dir when the variable is unset.
_DEFAULT_CORPUS = re.compile(r"\$WORLD_PATH/config/(gate-d-corpus[\w.-]*\.jsonl)")


def _row(step, status, detail, files=()):
    return {"step": step, "status": status, "detail": detail, "files": list(files)}


# --------------------------------------------------------------------------- settings.json


def _event_commands(settings, registry):
    """{(event, command)}: every hook the settings run, the registry's read through."""
    effective = hr.effective_settings(settings, registry)
    return {(event, command) for event, _, command, _ in hr.flat_hooks(effective, events=tuple(effective.get("hooks") or {}))}


def migrate_settings(settings, registry, required):
    """(new settings, notes): `settings` brought to what this release's registry and required list ask.

    Returns the settings unchanged, with no notes, when they already conform. Raises ValueError when the
    result would run fewer hooks than the input: the migration only ever moves a hook into the registry.
    """
    new = json.loads(json.dumps(settings))
    hooks = new.setdefault("hooks", {})
    protected = hr.protected_hooks()
    notes = []
    for event in hr.TOOL_EVENTS:
        owned = {h.get("command") for b in registry["hooks"].get(event) or [] for h in b.get("hooks") or []}
        slot = hr.dispatcher_slot(registry, event)
        floor = slot["hooks"][0]["timeout"]
        present, kept, moved, own = None, [], 0, 0
        for block in hooks.get(event) or []:
            keep = []
            for hook in block.get("hooks") or []:
                command = hook.get("command") or ""
                if hr.DISPATCHER_SCRIPT in command:
                    present = hook
                elif any(ev == event and m == block.get("matcher") and sub in command for ev, m, sub in protected):
                    pass  # an anchor hook stays a slot of its own
                elif command in owned:
                    moved += 1
                    continue  # the registry runs it now
                else:
                    own += 1
                keep.append(hook)
            if keep:
                kept.append(dict(block, hooks=keep))
        if present is None:
            kept.insert(0, slot)
            notes.append("%s: dispatcher slot added (timeout %d)" % (event, floor))
        elif (present.get("timeout") or 0) < floor:
            notes.append("%s: dispatcher slot timeout %s -> %d" % (event, present.get("timeout"), floor))
            present["timeout"] = floor
        if moved:
            notes.append("%s: %d hook(s) now run from the release registry, %d of the deployment's own stay" % (event, moved, own))
        hooks[event] = kept
    for event, wanted in (required.get("events") or {}).items():
        blocks = hooks.setdefault(event, [])
        for item in wanted:
            found = next((h for b in blocks for h in b.get("hooks") or [] if h.get("command") == item["command"]), None)
            name = item["command"].rsplit("/", 1)[-1]
            if found is None:
                hook = {"type": "command", "command": item["command"], "timeout": item["timeout"]}
                if item.get("statusMessage"):
                    hook["statusMessage"] = item["statusMessage"]
                home = next((b for b in blocks if b.get("matcher") == item.get("matcher")), None)
                if home is None:
                    blocks.append(dict({"matcher": item["matcher"]} if "matcher" in item else {}, hooks=[hook]))
                else:
                    home.setdefault("hooks", []).append(hook)
                notes.append("%s: added %s (timeout %d)" % (event, name, item["timeout"]))
            elif (found.get("timeout") or 0) < item["timeout"]:
                notes.append("%s: %s timeout %s -> %d" % (event, name, found.get("timeout"), item["timeout"]))
                found["timeout"] = item["timeout"]
    lost = sorted(_event_commands(settings, registry) - _event_commands(new, registry))
    if lost:
        raise ValueError("the migration would stop running %d hook(s): %s" % (len(lost), lost[:3]))
    return new, notes


def _layout_like(raw, doc):
    """doc as JSON text laid out the way raw is (indent, escaping, line ends): the diff is then the change alone."""
    crlf = "\r\n" in raw
    plain = raw.replace("\r\n", "\n")
    current = json.loads(plain)
    for indent, ascii_only in ((2, False), (2, True), (4, False), (4, True)):
        if json.dumps(current, indent=indent, ensure_ascii=ascii_only) + "\n" == plain:
            break
    else:
        indent, ascii_only = 2, False
    text = json.dumps(doc, indent=indent, ensure_ascii=ascii_only) + "\n"
    return text.replace("\n", "\r\n") if crlf else text


def _write_atomically(path, data):
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".migrate-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------- the Gate D corpus


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _default_corpus_name(root):
    try:
        found = _DEFAULT_CORPUS.search((Path(root) / GATE_D_WRAPPER).read_text(encoding="utf-8"))
    except OSError:
        return None
    return found.group(1) if found else None


def _git_holds(root, rel):
    """True when git holds this file's exact bytes: tracked, and unchanged in the index and the tree."""
    git = ["git", "-C", str(root)]
    tracked = subprocess.run(git + ["ls-files", "--error-unmatch", "--", rel], capture_output=True)
    status = subprocess.run(git + ["status", "--porcelain", "--", rel], capture_output=True, text=True)
    return tracked.returncode == 0 and status.returncode == 0 and not status.stdout.strip()


def _copy_verified(src, dest, digest):
    """Copy src to dest through a temp file in dest's dir; dest appears only when its sha256 and size match."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(dest.parent), prefix=".migrate-", suffix=".tmp")
    os.close(fd)
    try:
        with open(src, "rb") as fin, open(tmp, "wb") as fout:
            for chunk in iter(lambda: fin.read(1 << 20), b""):
                fout.write(chunk)
        if _sha256(tmp) != digest or os.path.getsize(tmp) != os.path.getsize(src):
            raise OSError("the copy of %s does not match its source" % src.name)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _names_corpus(value, name, root, digest):
    """True when GATE_D_CORPUS_PATH names this corpus: the same file name, and Gate D reads the same bytes there
    (or nothing: a path that is not a file on this box, such as another OS's literal). A same-named file holding
    other bytes is the deployment's own choice, and dropping the variable would swap it for this one."""
    if not isinstance(value, str) or re.split(r"[\\/]", value)[-1] != name:
        return False
    path = Path(value)
    if not path.is_absolute():
        path = Path(root) / path  # the hooks run from the deployment's root
    return not path.is_file() or _sha256(path) == digest


def _gate_d(root, world, settings, apply):
    """(row, drop_env, leftover): the corpus into the world's config dir. leftover is the core/config file to remove
    once the settings no longer name it, or None."""
    name = _default_corpus_name(root)
    if name is None:
        return _row("gate-d", "skipped", "cannot read the default corpus name from %s" % GATE_D_WRAPPER.as_posix()), False, None
    if world is None:
        return _row("gate-d", "skipped", "no world dir resolved"), False, None
    src, dest = Path(root) / CORPUS_DIR / name, Path(world) / "config" / name
    value = ((settings or {}).get("env") or {}).get(GATE_D_ENV)
    if not src.is_file():
        if dest.is_file() and _names_corpus(value, name, root, _sha256(dest)):
            return _row("gate-d", "changed" if apply else "pending",
                        "%s is already in %s; %s dropped, the world default finds it" % (name, dest.parent, GATE_D_ENV)), True, None
        return _row("gate-d", "current", "no corpus in core/config"), False, None
    digest = _sha256(src)
    names_it = _names_corpus(value, name, root, digest)
    if dest.is_file() and _sha256(dest) != digest:
        return _row("gate-d", "refused", "%s already holds a DIFFERENT %s: keep one of the two, then run this again" % (dest.parent, name)), False, None
    if apply and not dest.is_file():
        try:
            _copy_verified(src, dest, digest)
        except OSError as exc:
            return _row("gate-d", "refused", "could not copy %s to %s (%s)" % (name, dest.parent, exc)), False, None
    rel = (CORPUS_DIR / name).as_posix()
    keeps = _git_holds(root, rel)
    verb = "is already in" if dest.is_file() and not apply else ("copied to" if apply else "would be copied to")
    parts = ["%s %s %s (sha256 %s)" % (name, verb, dest.parent, digest[:12])]
    if names_it:
        parts.append("%s dropped: the world default finds it" % GATE_D_ENV)
    parts.append("%s removed (git keeps it)" % rel if keeps else "%s left in place: git does not hold those bytes" % rel)
    return _row("gate-d", "changed" if apply else "pending", "; ".join(parts)), names_it, (src if keeps else None)


# --------------------------------------------------------------------------- the steps together


def migrate(root, world=None, apply=False):
    """Run every step. Rows, in step order; `files` of a changed row are the repo files it changed or removed."""
    root = Path(root)
    rows = [_attributes(root, world, apply)]
    path = root / SETTINGS
    try:
        raw = path.read_bytes().decode("utf-8") if path.is_file() else None
        settings = json.loads(raw) if raw is not None else None
    except (OSError, ValueError) as exc:
        rows.append(_row("settings", "refused", "cannot read %s (%s)" % (SETTINGS.as_posix(), type(exc).__name__)))
        return rows
    gate_row, drop_env, leftover = _gate_d(root, world, settings, apply)
    rows.append(gate_row)
    if settings is None:
        rows.append(_row("settings", "skipped", "%s is not in this checkout" % SETTINGS.as_posix()))
        return rows
    settings_row = _settings(root, path, raw, settings, drop_env, apply)
    rows.append(settings_row)
    if drop_env and settings_row["status"] not in ("changed", "pending"):
        # The variable stays, so the file it names stays too: Gate D reads that path before the world's.
        head = gate_row["detail"].split("; ")[0]
        gate_row["detail"] = "%s; %s kept, and any copy in core/config left in place: the settings step was %s" % (
            head, GATE_D_ENV, settings_row["status"])
        if " is already in " in head:  # nothing was copied either
            gate_row["status"] = "skipped"
        return rows
    if apply and leftover is not None and settings_row["status"] != "refused":
        leftover.unlink()
        gate_row["files"].append((CORPUS_DIR / leftover.name).as_posix())
    return rows


def _attributes(root, world, apply):
    status = git_attributes_block.install(root, world, dry_run=not apply)
    kind = "current" if status.startswith("unchanged") else "skipped" if status.startswith("skipped") else ("changed" if apply else "pending")
    return _row("attributes", kind, status)


def _settings(root, path, raw, settings, drop_env, apply):
    try:
        registry = json.loads((root / REGISTRY).read_text(encoding="utf-8"))
        required = json.loads((root / REQUIRED).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return _row("settings", "skipped", "cannot read the release's hook files (%s)" % type(exc).__name__)
    try:
        new, notes = migrate_settings(settings, registry, required)
    except ValueError as exc:
        return _row("settings", "refused", str(exc))
    if drop_env:
        (new.get("env") or {}).pop(GATE_D_ENV, None)
        notes.append("env: %s dropped" % GATE_D_ENV)
    if new == settings:
        return _row("settings", "current", "the hooks already match this release")
    ok, reason = hr.validate_settings(new)
    if not ok:
        return _row("settings", "refused", "the structural validator refuses the migrated file (%s); it is left as it was" % reason)
    if apply:
        _write_atomically(path, _layout_like(raw, new).encode("utf-8"))
    hooks_changed = any(not n.startswith("env:") for n in notes)
    tail = "; a changed hook list is read at the next tool call (non-tool events at the next session start)" if hooks_changed else ""
    return _row("settings", "changed" if apply else "pending", "; ".join(notes) + tail, [SETTINGS.as_posix()] if apply else [])


def exit_code(rows, apply):
    if any(r["status"] == "refused" for r in rows):
        return 1
    return 3 if not apply and any(r["status"] == "pending" for r in rows) else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Bring a deployment's own files up to what the installed release asks of them.")
    ap.add_argument("--apply", action="store_true", help="write the changes (default: report only)")
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    ap.add_argument("--world", default=None, help="the world dir (default: the one _paths resolves)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    world = Path(args.world) if args.world else git_attributes_block.default_world()
    rows = migrate(args.root, world, apply=args.apply)
    if args.json:
        print(json.dumps({"apply": args.apply, "steps": rows}, indent=2))
    else:
        for row in rows:
            print("deployment-migrate: %s: %s: %s" % (row["step"], row["status"], row["detail"]))
    return exit_code(rows, args.apply)


if __name__ == "__main__":
    sys.exit(main())
