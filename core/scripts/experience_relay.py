#!/usr/bin/env python3
"""Relay a refused experience record to the box that holds the agent's runner claim.

Agent files travel through the own-cloud store, not git (g-399-08), and a store
write of an agent file is refused on a box without that agent's runner claim. A
new experience record written there cannot be added, and its .md reaches nobody.
So the add endpoint copies the record and its .md under world/, which every box
can write, and the claim holder's daemon registers each one.

    world/experience-relay/<agent>/<record-id>.<sha8>.json
    {"schema": "experience-relay/1", "agent": "...", "record": {...}, "md": "..."}

Nothing here deletes an item: the holder skips an id that is already in the live
or the archive index, so reading an item again does nothing.

Daemon-import-safe: no module-level _paths import.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

SCHEMA = "experience-relay/1"
DIR_NAME = "experience-relay"
_NAME_RE = re.compile(r"^(exp-[a-z0-9._-]+)\.[0-9a-f]{8}\.json$")
_AGENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_REQUIRED = ("id", "type", "category", "summary", "content_path")
_done: set = set()      # (agent, record id) this process has seen in an index
_reported: set = set()  # item paths already reported as failing


def relay_dir(world_dir, agent: str) -> Path:
    return Path(world_dir) / DIR_NAME / agent


def push(agent: str, record: dict, md_text: str, world_dir) -> tuple:
    """Write one relay item and push it to the store. Returns (path, delivered);
    delivered False means only the local file was written so far, and the sync
    sweep carries it."""
    rec_id = str(record.get("id") or "")
    data = (json.dumps({"schema": SCHEMA, "agent": agent, "record": record, "md": md_text},
                       ensure_ascii=True, sort_keys=True) + "\n").encode("utf-8")
    name = f"{rec_id}.{hashlib.sha256(data).hexdigest()[:8]}.json"
    if not (_AGENT_RE.match(agent or "") and _NAME_RE.match(name)):
        raise ValueError(f"unusable agent {agent!r} or record id {rec_id!r}")
    path = relay_dir(world_dir, agent) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / (name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    import body_capture_carrier
    return path, body_capture_carrier.push(path)


def _item_names(directory: Path, backend) -> list:
    """Item names in the local dir and in the store: a remote writer's item is
    only in the store."""
    names: set = set()
    try:
        names.update(p.name for p in directory.iterdir())
    except OSError:
        pass
    lister = getattr(backend, "list_dir", None)
    if lister is not None:
        try:
            names.update(lister(directory))
        except FileNotFoundError:
            pass
        except Exception as exc:  # noqa: BLE001 - the local listing still serves
            print(f"experience-relay: store listing failed: {exc}", file=sys.stderr)
    return sorted(n for n in names if _NAME_RE.match(str(n)))


def _index_ids(path: Path, backend) -> set:
    """Ids in one index file. A missing file has none; an unreadable one raises,
    because a short id set would register a second row."""
    refresh = getattr(backend, "refresh", None)
    if refresh is not None:
        refresh(path)
    if not path.is_file():
        return set()
    ids, unreadable = set(), 0
    # Only LF ends a row: a JSON string may carry U+2028 raw (guard-7881).
    for line in path.read_text(encoding="utf-8", errors="replace").split("\n"):
        if not line.strip():
            continue
        try:
            ids.add(json.loads(line).get("id"))
        except (ValueError, AttributeError):
            unreadable += 1
    if unreadable:
        print(f"[experience-relay] {path.name}: {unreadable} unreadable line(s) skipped",
              file=sys.stderr)
    return ids


def _row_from_item(item_path: Path, agent: str, rec_id: str, agent_dir: Path,
                   backend, project_root: Path) -> dict:
    """The index row for one item, with its .md written to the agent's dir."""
    from skill_ledger_carrier import _read_authoritative_first
    item = json.loads(_read_authoritative_first(backend, item_path))
    rec, md = dict(item["record"]), item["md"]
    if item.get("schema") != SCHEMA or item.get("agent") != agent or rec.get("id") != rec_id:
        raise ValueError("item does not match its own name")
    missing = [k for k in _REQUIRED if k not in rec]
    if missing:
        raise ValueError(f"record lacks {missing}")
    md_path = agent_dir / "experience" / f"{rec_id}.md"
    if md_path.is_file():
        if md_path.read_text(encoding="utf-8") != md:
            raise ValueError(f"{md_path.name} already holds other text")
    else:
        md_path.parent.mkdir(parents=True, exist_ok=True)
        with open(md_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(md)
    try:
        rec["content_path"] = md_path.relative_to(project_root).as_posix()
    except ValueError:
        rec["content_path"] = md_path.as_posix()
    rec["reconciled_by"] = "experience-relay"
    return rec


def intake(agent: str, agent_dir, world_dir, backend=None, project_root=None) -> dict:
    """Register the records relayed for `agent`. Call only where the agent's
    runner claim is held. Returns {"added": [ids], "errors": [str]}. One bad item
    does not stop the rest, and each is reported once per process."""
    out: dict = {"added": [], "errors": []}
    directory = relay_dir(world_dir, agent)
    todo = [n for n in _item_names(directory, backend)
            if (agent, _NAME_RE.match(n).group(1)) not in _done]
    if not todo:
        return out
    agent_dir = Path(agent_dir)
    live = agent_dir / "experience.jsonl"
    archive = agent_dir / "experience-archive.jsonl"
    known = _index_ids(live, backend) | _index_ids(archive, backend)
    if project_root is None:
        import _paths
        project_root = _paths.PROJECT_ROOT
    rows: dict = {}
    for name in todo:
        rec_id = _NAME_RE.match(name).group(1)
        if rec_id in known:
            _done.add((agent, rec_id))
            continue
        if rec_id in rows:
            continue
        try:
            rows[rec_id] = _row_from_item(directory / name, agent, rec_id, agent_dir,
                                          backend, Path(project_root))
        except Exception as exc:  # noqa: BLE001 - the other items still register
            key = str(directory / name)
            if key not in _reported:
                _reported.add(key)
                out["errors"].append(f"{name}: {type(exc).__name__}: {str(exc)[:160]}")
    if rows:
        from _fileops import locked_modify_jsonl

        def _add(items):
            have = {r.get("id") for r in items} | _index_ids(archive, backend)
            out["added"][:] = [i for i in rows if i not in have]
            items.extend(rows[i] for i in out["added"])
            return items

        locked_modify_jsonl(live, _add)
        _done.update((agent, i) for i in rows)
    return out
