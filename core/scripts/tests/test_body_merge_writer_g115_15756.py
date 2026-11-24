""" -- body-merge writes the reducer WM through wm.write_yaml.

THE DEFECT. `body-merge._write_yaml_atomic` was a stale copy of `wm.write_yaml`: it named its
temp file from the TARGET (two writers of one reducer WM shared it, the g-115-9983 D3 splice)
and renamed with no fsync (g-001-44). Pinned here, each with a control that must not flip:
  1. two writes of one target use two different temp names, and neither is the target-derived
     name the old copy used;
  2. the temp file is fsynced BEFORE the rename publishes it;
  3. a failed write leaves the target untouched and no temp behind.

Run:
  STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_body_merge_writer_g115_15756.py -q
"""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest
import yaml

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))


def _load(mod_name: str, filename: str):
    spec = importlib.util.spec_from_file_location(mod_name, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


bmerge = _load("body_merge_writer_15756", "body-merge.py")


@pytest.fixture
def target(tmp_path):
    return tmp_path / "reducer-wm-fixture.yaml"


def _record_publishes(monkeypatch):
    """Record (src name, fsync count at that moment) for every publish wm.write_yaml makes."""
    events = {"fsyncs": 0, "publishes": []}
    real_fsync = os.fsync

    def _fsync(fd):
        events["fsyncs"] += 1
        return real_fsync(fd)

    real_replace = bmerge.wm.replace_with_retry

    def _replace(src, dst, **kw):
        events["publishes"].append((Path(src).name, events["fsyncs"]))
        return real_replace(src, dst, **kw)

    monkeypatch.setattr(bmerge.wm.os, "fsync", _fsync)
    monkeypatch.setattr(bmerge.wm, "replace_with_retry", _replace)
    return events


def test_two_writes_use_two_temp_names_and_not_the_target_derived_one(target, monkeypatch):
    ev = _record_publishes(monkeypatch)
    bmerge._write_yaml_atomic(target, {"slots": {"a": 1}})
    bmerge._write_yaml_atomic(target, {"slots": {"b": 2}})
    names = [n for n, _ in ev["publishes"]]
    assert len(names) == 2, names
    assert names[0] != names[1], f"two writers shared one temp name: {names}"
    old_shared = target.with_suffix(target.suffix + ".tmp").name
    assert old_shared not in names, f"the target-derived shared temp name came back: {names}"
    assert yaml.safe_load(target.read_text(encoding="utf-8")) == {"slots": {"b": 2}}


def test_the_temp_file_is_fsynced_before_it_is_published(target, monkeypatch):
    ev = _record_publishes(monkeypatch)
    bmerge._write_yaml_atomic(target, {"slots": {"a": 1}})
    assert ev["publishes"], "nothing was published"
    assert ev["publishes"][0][1] >= 1, "the rename ran with no fsync before it (g-001-44)"


def test_a_failed_write_leaves_the_target_and_no_temp(target, monkeypatch):
    bmerge._write_yaml_atomic(target, {"slots": {"keep": 1}})

    def _boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(bmerge.wm.yaml, "dump", _boom)
    with pytest.raises(RuntimeError):
        bmerge._write_yaml_atomic(target, {"slots": {"lost": 2}})
    assert yaml.safe_load(target.read_text(encoding="utf-8")) == {"slots": {"keep": 1}}
    assert [p.name for p in target.parent.iterdir()] == [target.name], "a temp file was leaked"
