"""test_seed_dest_registry_removal.py -- retire a deployment registry entry already at a destination ().

Background (2026-10-21, g-115-13016):
  g-373-124 stopped the seed from CARRYING deployment registry entries and made the orphan sweep
  PRESERVE the ones already at a destination. The second half meant a client engagement entry that
  reached a destination before the filter existed could never be taken out again by a plant. The
  operator now names the entries to remove in a deployment-local list (--remove-registry-entries):
  each goes through the same archive -> verify -> receipt -> delete sequence as any orphan, and
  nothing else about preservation changes.

The properties pinned here:
  * a listed entry is archived byte-for-byte, its checksum is in the RECEIPT, and only then removed;
  * every UNLISTED entry stays (the git-fed-downstream hazard: a deletion here is merged by a pull);
  * the list can name registry entries and nothing else -- a typo or hostile list deletes no other
    path, and the generic local.yaml is not removable;
  * a missing or invalid list stops the run at rc 2 BEFORE the plant mutates the destination;
  * --dry-run and the plan model the removal without performing it.

Hermetic: tmp source/dest roots, synthetic deployment ids, no network, no daemon.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import _peer_registry as reg  # noqa: E402
from _runtime_bash import BASH  # noqa: E402

ENGINE_PATH = CORE_SCRIPTS / "_seed_engine.py"
_spec = importlib.util.spec_from_file_location("_seed_engine", ENGINE_PATH)
_engine = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_engine)

REG = reg.ENV_REGISTRY_REL
GENERIC = f"{REG}/{reg.GENERIC_ENV_ENTRY}"
KEEP_A, KEEP_B, RETIRE = "dest-keep-a", "dest-keep-b", "dest-retire"

CORE_ENTRY = {"path": "core/", "type": "directory", "required": True, "exclude_children": []}
MANIFEST = {"version": 1, "min_skill_version": 1, "max_skill_version": 1, "include": [CORE_ENTRY]}


def _write(root: Path, rel: str, text: str = "x: 1\n") -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _entry(i: str) -> str:
    return f"{REG}/{i}.yaml"


@pytest.fixture
def world(tmp_path):
    """A source with only the generic entry and a destination holding three deployment entries."""
    src, dest = tmp_path / "src", tmp_path / "dest"
    _write(src, GENERIC, "environment_id: local\nbackend: local\n")
    _write(src, "core/config/other.yaml")
    _write(dest, GENERIC, "environment_id: local\nbackend: local\n")
    _write(dest, "core/config/other.yaml")
    for i in (KEEP_A, KEEP_B, RETIRE):
        _write(dest, _entry(i), f"environment_id: {i}\nbackend: local\nnote: payload-of-{i}\n")
    return src, dest


def _graveyards(dest: Path):
    return sorted(dest.glob(".seed-backup-orphans-*"))


# ── the mechanism ───────────────────────────────────────────────────────────
def test_without_a_list_every_dest_entry_is_still_preserved(world):
    """Control: the hazard the list exists to override is real, and the default is unchanged."""
    src, dest = world
    out = _engine.do_remove_orphans(dest, MANIFEST, src, dry_run=True)
    assert out["removed"] == []
    assert out["explicit_registry_removals"] == []


def test_listed_entry_is_archived_verified_then_removed_and_others_stay(world):
    src, dest = world
    original = (dest / _entry(RETIRE)).read_bytes()

    out = _engine.do_remove_orphans(dest, MANIFEST, src, registry_removals=[_entry(RETIRE)])

    assert out["removed"] == [_entry(RETIRE)]
    assert out["explicit_registry_removals"] == [_entry(RETIRE)]
    assert not (dest / _entry(RETIRE)).exists()
    for i in (KEEP_A, KEEP_B):
        assert (dest / _entry(i)).is_file(), "an UNLISTED entry must survive (a pull would merge its deletion)"
    assert (dest / GENERIC).is_file()

    assert out["archive"]["verified"] is True and out["archive"]["count"] == 1
    graveyard = Path(out["archive"]["path"])
    assert (graveyard / _entry(RETIRE)).read_bytes() == original
    receipt = json.loads((graveyard / "RECEIPT.json").read_text(encoding="utf-8"))
    assert receipt["explicit_registry_removals"] == [_entry(RETIRE)]
    rows = {e["path"]: e for e in receipt["entries"]}
    assert rows[_entry(RETIRE)]["sha256"] == hashlib.sha256(original).hexdigest()
    assert rows[_entry(RETIRE)]["bytes"] == len(original)


def test_dry_run_reports_the_removal_without_performing_it(world):
    src, dest = world
    out = _engine.do_remove_orphans(dest, MANIFEST, src, dry_run=True,
                                    registry_removals=[_entry(RETIRE)])
    assert out["removed"] == [_entry(RETIRE)]
    assert (dest / _entry(RETIRE)).is_file()
    assert _graveyards(dest) == []


def test_removal_fails_closed_when_the_archive_cannot_be_written(world, monkeypatch):
    """archive-before-delete: no verified archive, no deletion."""
    src, dest = world

    def broken_copy(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(_engine.shutil, "copy2", broken_copy)
    out = _engine.do_remove_orphans(dest, MANIFEST, src, registry_removals=[_entry(RETIRE)])
    assert out["removed"] == []
    assert (dest / _entry(RETIRE)).is_file()


def test_plan_models_the_removal(world):
    src, dest = world
    plan = _engine.do_plan(src, dest, MANIFEST, living_prod=True, registry_removals=[_entry(RETIRE)])
    assert _entry(RETIRE) in plan["sections"]["orphan_deletions"]["real_orphans"]
    plan = _engine.do_plan(src, dest, MANIFEST, living_prod=True)
    assert _entry(RETIRE) not in plan["sections"]["orphan_deletions"]["real_orphans"]


# ── what the list may name ──────────────────────────────────────────────────
@pytest.mark.parametrize("bad", [
    "CLAUDE.md",
    "core/scripts/_seed_engine.py",
    "core/config/other.yaml",
    GENERIC,                                  # the generic entry ships and keeps refreshing
    f"{REG}/nested/{RETIRE}.yaml",
    f"{REG}/README.md",
    "../outside.yaml",
])
def test_the_list_cannot_name_anything_but_a_deployment_registry_entry(world, bad):
    src, dest = world
    before = sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file())
    with pytest.raises(ValueError):
        _engine.do_remove_orphans(dest, MANIFEST, src, registry_removals=[_entry(RETIRE), bad])
    after = sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file())
    assert after == before, "a refused list must delete nothing, including its valid lines"


def test_reader_skips_comments_blanks_and_crlf_and_dedupes(tmp_path):
    listing = tmp_path / "removals.txt"
    listing.write_bytes(
        (f"# why: retired\r\n\r\n{_entry(RETIRE)}\r\n  {_entry(KEEP_A)}  \r\n{_entry(RETIRE)}\r\n").encode())
    assert _engine.read_registry_removals(listing) == [_entry(RETIRE), _entry(KEEP_A)]


def test_a_missing_list_raises_rather_than_reading_as_empty(tmp_path):
    with pytest.raises(OSError):
        _engine.read_registry_removals(tmp_path / "no-such-list.txt")


# ── the command line and the wrapper ────────────────────────────────────────
def _engine_cli(*args):
    return subprocess.run([sys.executable, str(ENGINE_PATH), *args],
                          capture_output=True, text=True, timeout=120)


def test_cli_check_accepts_a_good_list_and_refuses_a_bad_one_at_rc_2(tmp_path):
    good = _write(tmp_path, "good.txt", f"{_entry(RETIRE)}\n")
    bad = _write(tmp_path, "bad.txt", "CLAUDE.md\n")
    ok = _engine_cli("check-registry-removals", "--remove-registry-entries", str(good))
    assert ok.returncode == 0 and json.loads(ok.stdout)["entries"] == [_entry(RETIRE)]
    nope = _engine_cli("check-registry-removals", "--remove-registry-entries", str(bad))
    assert nope.returncode == 2
    assert "not a deployment registry entry" in nope.stderr
    gone = _engine_cli("check-registry-removals", "--remove-registry-entries", str(tmp_path / "missing.txt"))
    assert gone.returncode == 2


def test_cli_remove_orphans_applies_the_list(world, tmp_path):
    src, dest = world
    manifest = _write(tmp_path, "m.yaml", json.dumps(MANIFEST))
    listing = _write(tmp_path, "removals.txt", f"{_entry(RETIRE)}\n")
    r = _engine_cli("remove-orphans", "--manifest", str(manifest), "--source", str(src),
                    "--dest", str(dest), "--remove-registry-entries", str(listing))
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["removed"] == [_entry(RETIRE)]
    assert not (dest / _entry(RETIRE)).exists() and (dest / _entry(KEEP_A)).is_file()


def test_plant_wrapper_refuses_a_bad_list_before_it_touches_the_destination(world, tmp_path):
    """The wrapper validates up front: a bad list must not be discovered after the swap."""
    _src, dest = world
    bad = _write(tmp_path, "bad.txt", "CLAUDE.md\n")
    before = sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file())
    r = subprocess.run([BASH, str(CORE_SCRIPTS / "seed-transplant.sh"), str(dest),
                        "--remove-registry-entries", str(bad)],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert "not a deployment registry entry" in r.stderr
    assert sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file()) == before
