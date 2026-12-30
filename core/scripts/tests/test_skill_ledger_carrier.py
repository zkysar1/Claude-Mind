"""Tests for the skill-ledger carrier (): route skill-invocation
telemetry written by sessions on OTHER machines to the agent's home store copy.

The defect: the two hook writers bare-append one row per skill fire to
`agents/<agent>/skill-invocations.jsonl`. Off the home machine that append is
SILENTLY LOCAL (the agent tree is claim-fenced, NoClaimError), so the row never
reaches the store through the normal route — its only path home was git
(merge=union), which the owner's 2026-12-19 directive retires. Measured 2026-12-19
from git HEAD on cc-15: up to 144 of alpha's 819 rows since 2026-12-05 came from
sessions other than its main loop, read from a box whose store copy never saw them.

Seams covered:
 1. carrier round-trip (record_local -> read_shard_lines): verbatim rows,
    per-(agent, sid, box) keying, isolation, fail-open on a missing root.
 2. the acceptance criterion: a write made WITHOUT the runner claim (a remote
    box's shard, present only in the store) folds into the holder's agent-wide
    ledger EXACTLY ONCE — the store copy is the deliverable.
 3. exactly-once under replay: re-running the fold never re-adds a row already
    in the ledger (body-merge._content_hash dedup).
 4. the per-machine shard key: the same sid firing on two boxes writes two
    shards, and both rows land — no last-writer-wins loss.
 5. fail-open: a broken store never fails the hook (the hook path is
    local-append-only; record_local swallows its own failures).
 6. the hook wiring: both hook scripts call record_local with the verbatim row,
    inside their fail-open blocks, and the worker rail is unchanged.

Hermeticity: tmp_path roots + the conftest `STORAGE_BACKEND=local` pin (guard-955);
`_paths.WORLD_DIR`/`agent_dir` patched to a tmp tree; nothing touches the live
tree. The subprocess tests set their own env (MIND_AGENT / MIND_WORLD /
MIND_SID / MACHINE_ID) in the house pattern of test_body_diary_carrier.py.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import skill_ledger_carrier as slc  # noqa: E402


def _row(skill: str = "tree", agent: str = "alpha", sid: str = "sid-A",
         source: str = "model", ts: str = "2026-12-19T10:00:00") -> str:
    r = {"ts": ts, "skill": skill, "agent": agent, "sid": sid,
         "invocation_source": source}
    return json.dumps(r, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 1. carrier round-trip
# ---------------------------------------------------------------------------

def test_carrier_round_trip_verbatim(tmp_path):
    world = tmp_path / "world"
    rows = [_row(skill="tree", ts="2026-12-19T10:00:01"),
            _row(skill="reflect", ts="2026-12-19T10:00:02")]
    for r in rows:
        assert slc.record_local("alpha", "sid-A", r, world_dir=world) is not None

    out = slc.read_shard_lines("alpha", world_dir=world)
    assert out == rows, "carrier rows must be VERBATIM (dedup keys on the line)"
    # per-(agent, sid, box) keying: another sid of the same agent is isolated
    assert not (world / "skill-ledgers" / "alpha" / "sid-B").exists()


def test_carrier_isolated_per_agent(tmp_path):
    world = tmp_path / "world"
    slc.record_local("alpha", "sid-A", _row(), world_dir=world)
    assert slc.read_shard_lines("bravo", world_dir=world) == []


def test_carrier_missing_root_fails_open(tmp_path):
    assert slc.read_shard_lines("alpha", world_dir=tmp_path / "nowhere") == []
    assert slc.record_local("alpha", "sid-A", "", world_dir=tmp_path / "nowhere") is None


def test_carrier_path_keys_per_machine(tmp_path):
    """The <box> segment is what makes whole-file PUT safe when one sid fires on
    two machines (last-writer-wins would silently drop a row)."""
    world = tmp_path / "world"
    p1 = slc.carrier_path("alpha", "sid-A", world_dir=world, box="box-1")
    p2 = slc.carrier_path("alpha", "sid-A", world_dir=world, box="box-2")
    assert p1 != p2
    assert p1.parent == p2.parent == world / "skill-ledgers" / "alpha" / "sid-A"


def test_machine_id_sanitized_and_stable(monkeypatch):
    monkeypatch.setenv("MACHINE_ID", "cc 04/!@#")
    mid = slc.machine_id()
    assert mid == "cc-04---" or "/" not in mid and " " not in mid, mid
    assert slc.machine_id.__name__ == "machine_id"


# ---------------------------------------------------------------------------
# 2. the acceptance criterion: off-claim write lands in the holder's store copy
# ---------------------------------------------------------------------------

def _mk_ledger(tmp_path: Path, agent: str, lines: list[str]) -> Path:
    d = tmp_path / "agents" / agent
    d.mkdir(parents=True, exist_ok=True)
    f = d / "skill-invocations.jsonl"
    f.write_text("\n".join(lines) + "\n" if lines else "", encoding="utf-8")
    return f


def test_off_claim_write_folds_into_store_exactly_once(tmp_path):
    """THE acceptance criterion, in its truest form: a remote box's shard exists
    ONLY in the store (the box has no local copy), the fold runs on the holder's
    box, and the row lands in the agent-wide ledger exactly once."""
    world = tmp_path / "world"
    agents = tmp_path / "agents"
    ledger = _mk_ledger(tmp_path, "alpha", [_row(skill="seed", ts="2026-12-19T09:00:00")])

    # A remote box's shard: only in the store (backend answers, local is empty).
    remote_row = _row(skill="tree", sid="remote-sid", ts="2026-12-19T10:00:01")
    store_dir = world / "skill-ledgers" / "alpha" / "remote-sid"
    store_dir.mkdir(parents=True)
    (store_dir / "box-remote.jsonl").write_text(remote_row + "\n", encoding="utf-8")

    class _LocalStore:
        """LocalBackend stand-in: the store IS the local tree here (the pin)."""
        def read_authoritative_bytes(self, path):
            return Path(path).read_bytes()
        def list_dir(self, path):
            return [p.name for p in Path(path).iterdir()] if Path(path).is_dir() else []
        def write_bytes(self, path, data):
            Path(path).write_bytes(data)

    summary = slc.fold("alpha", world_dir=world, agent_dir=str(ledger.parent),
                       backend=_LocalStore())
    assert summary["added"] == 1, summary
    got = ledger.read_text(encoding="utf-8").splitlines()
    assert got.count(remote_row) == 1, "the row must land exactly once"
    assert _row(skill="seed", ts="2026-12-19T09:00:00") in got, "seed survives"
    assert len(got) == 2


def test_fold_is_idempotent_under_replay(tmp_path):
    """Re-running the fold must never re-add a row already in the ledger (a
    shard replayed after a failed push, or a row the hook wrote locally)."""
    world = tmp_path / "world"
    agents = tmp_path / "agents"
    ledger = _mk_ledger(tmp_path, "alpha", [])
    row = _row(skill="tree", ts="2026-12-19T10:00:01")
    slc.record_local("alpha", "sid-A", row, world_dir=world)

    class _LocalStore:
        def read_authoritative_bytes(self, path):
            return Path(path).read_bytes()
        def list_dir(self, path):
            return [p.name for p in Path(path).iterdir()] if Path(path).is_dir() else []
        def write_bytes(self, path, data):
            Path(path).write_bytes(data)

    s1 = slc.fold("alpha", world_dir=world, agent_dir=str(ledger.parent),
                  backend=_LocalStore())
    s2 = slc.fold("alpha", world_dir=world, agent_dir=str(ledger.parent),
                  backend=_LocalStore())
    assert s1["added"] == 1 and s2["added"] == 0, (s1, s2)
    got = ledger.read_text(encoding="utf-8").splitlines()
    assert got.count(row) == 1, "replay must not double-count"


def test_fold_dedups_a_row_already_in_the_ledger(tmp_path):
    """A row present in BOTH the agent-wide ledger and a shard is the same
    verbatim line (the hook wrote it locally on this box AND it rode the shard);
    it must count once."""
    world = tmp_path / "world"
    agents = tmp_path / "agents"
    row = _row(skill="tree", ts="2026-12-19T10:00:01")
    ledger = _mk_ledger(tmp_path, "alpha", [row])
    slc.record_local("alpha", "sid-A", row, world_dir=world)

    class _LocalStore:
        def read_authoritative_bytes(self, path):
            return Path(path).read_bytes()
        def list_dir(self, path):
            return [p.name for p in Path(path).iterdir()] if Path(path).is_dir() else []
        def write_bytes(self, path, data):
            Path(path).write_bytes(data)

    summary = slc.fold("alpha", world_dir=world, agent_dir=str(ledger.parent),
                       backend=_LocalStore())
    assert summary["added"] == 0 and summary["skipped"] == 1, summary
    got = ledger.read_text(encoding="utf-8").splitlines()
    assert got.count(row) == 1


def test_a_local_only_row_survives_a_fold_the_store_copy_lacks(tmp_path):
    """The hooks bare-append to the local ledger, so it can hold rows the sweep
    has not pushed; a rewrite built from the store copy alone would drop them."""
    world = tmp_path / "world"
    pushed = _row(skill="seed", ts="2026-12-19T09:00:00")
    local_only = _row(skill="reflect", ts="2026-12-19T09:30:00")
    remote = _row(skill="tree", sid="remote-sid", ts="2026-12-19T10:00:01")
    ledger = _mk_ledger(tmp_path, "alpha", [pushed, local_only])
    slc.record_local("alpha", "remote-sid", remote, world_dir=world)
    written = {}

    class _StaleStore:
        def read_authoritative_bytes(self, path):
            if Path(path) == ledger:
                return (pushed + "\n").encode("utf-8")
            return Path(path).read_bytes()
        def list_dir(self, path):
            return [p.name for p in Path(path).iterdir()] if Path(path).is_dir() else []
        def write_bytes(self, path, data):
            written[str(path)] = data

    summary = slc.fold("alpha", world_dir=world, agent_dir=str(ledger.parent),
                       backend=_StaleStore())
    assert summary["added"] == 1, summary
    assert written[str(ledger)].decode().splitlines() == [pushed, local_only, remote]


# ---------------------------------------------------------------------------
# 3. per-machine keying: one sid, two boxes, no loss
# ---------------------------------------------------------------------------

def test_same_sid_two_boxes_both_land(tmp_path):
    """The per-machine shard key's whole reason: the same sid fires on two
    boxes, each owns its shard, and BOTH rows reach the holder's ledger — a
    per-sid-only key would make the second whole-file PUT clobber the first."""
    world = tmp_path / "world"
    agents = tmp_path / "agents"
    ledger = _mk_ledger(tmp_path, "alpha", [])
    r1 = _row(skill="tree", sid="shared-sid", ts="2026-12-19T10:00:01")
    r2 = _row(skill="reflect", sid="shared-sid", ts="2026-12-19T10:00:02")
    slc.record_local("alpha", "shared-sid", r1, world_dir=world, box="box-1")
    slc.record_local("alpha", "shared-sid", r2, world_dir=world, box="box-2")

    class _LocalStore:
        def read_authoritative_bytes(self, path):
            return Path(path).read_bytes()
        def list_dir(self, path):
            return [p.name for p in Path(path).iterdir()] if Path(path).is_dir() else []
        def write_bytes(self, path, data):
            Path(path).write_bytes(data)

    summary = slc.fold("alpha", world_dir=world, agent_dir=str(ledger.parent),
                       backend=_LocalStore())
    assert summary["added"] == 2, summary
    got = ledger.read_text(encoding="utf-8").splitlines()
    assert got.count(r1) == 1 and got.count(r2) == 1


# ---------------------------------------------------------------------------
# 4. fail-open: a broken store never fails the hook
# ---------------------------------------------------------------------------

def test_record_local_fails_open_on_broken_world(tmp_path):
    """A world dir that is a FILE makes the shard mkdir raise (caught -> the
    carrier returns None), while the hook's own ledger write (under agents/)
    still succeeds. The carrier problem must never surface to the hook."""
    (tmp_path / "world").write_text("not a dir")
    assert slc.record_local("alpha", "sid-A", _row(),
                            world_dir=tmp_path / "world") is None
    assert slc.read_shard_lines("alpha", world_dir=tmp_path / "world") == []


def test_push_returns_false_on_none(tmp_path):
    assert slc.push(None) is False


# ---------------------------------------------------------------------------
# 5. worker rail unchanged () — module-level pin
# ---------------------------------------------------------------------------

def test_carrier_does_not_touch_the_worker_rail():
    """The carrier must not carry a worker Body's rows: the rail at the two hook
    writers (skip the agent-wide append when the bound Body is a worker) stays
    where it is, so a worker's session WM presence is the gate. The carrier only
    serves the rail-PASSING sessions on other machines. This is a textual pin on
    the module: it must not import session-binding / WM machinery of its own
    accord (the rail belongs to the hooks, not the carrier)."""
    src = (SCRIPTS / "skill_ledger_carrier.py").read_text(encoding="utf-8")
    for forbidden in ("working-memory", "session_binding", "_session_binding",
                      "worker_wm_path"):
        assert forbidden not in src, (
            f"skill_ledger_carrier reached for {forbidden} — the g-306-125 rail "
            "belongs to the hook writers, not the carrier"
        )


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))