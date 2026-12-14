""" -- the staged-WM drain finalizes in batches and honors a time budget.

THE DEFECT. `body-merge._consume_staged` held EVERY merged unit until its whole loop
had ended, then persisted the reducer WM once and only then tombstoned and deleted
the units. A drain of ~200 units takes far longer than the tool call that runs it, so
each run was killed partway and kept only the no-op / dedup / skipped units it had
already passed: on 2026-11-23 the store still held 185 untombstoned staged WMs, the
oldest from 2026-11-02. (The YAML reads were a second cause: 5.8-6.9 s per ~10 MB WM
through the pure-Python loader, 0.62-0.72 s through libyaml.)

WHAT IS PINNED, each with a control that must NOT flip (guard-2903 / guard-4166: a
test whose pass condition is "something stopped happening" is green for a broken
drain too):
  1. a drain killed after its first batch keeps that batch merged into the reducer
     WM, tombstoned and deleted, and leaves the later units staged with no tombstone;
  2. a persist that fails in a LATER batch leaves that batch un-ACKed while the
     earlier batches stay finalized (the g-115-9876 order, per batch);
  3. a drain past its budget stops taking units, finalizes the batch in hand, leaves
     the rest staged with no tombstone, and reports `staged_remaining` (a tombstoned
     unit is never "remaining") -- through the function AND through the CLI flag;
  4. no YAML read in body-merge.py goes through `yaml.safe_load`.

A kill is simulated with a BaseException raised from the staged read, so no
`except Exception` in the drain can absorb it.

Daemon-safe: pure path + file arithmetic against a local stand-in for the store.

Run:
  STORAGE_BACKEND=local python -m pytest \
      core/scripts/tests/test_body_merge_staged_batches.py -q
"""
from __future__ import annotations

import ast
import contextlib
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest
import yaml

CORE_SCRIPTS = Path(__file__).resolve().parent.parent


def _load(mod_name: str, filename: str):
    """Load a hyphen-named CLI module by path (the house idiom)."""
    spec = importlib.util.spec_from_file_location(mod_name, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


bm = _load("body_manifest", "body-manifest.py")
bmerge = _load("body_merge_batches", "body-merge.py")

UNITS = [f"unit-0{i}" for i in range(1, 6)]  # sorts in this order


class _Killed(BaseException):
    """A process kill. BaseException so no `except Exception` can absorb it."""


class _Backend:
    """Local-filesystem stand-in for the store, recording every delete."""

    def __init__(self):
        self.deletes: list[str] = []

    def read_authoritative_bytes(self, path):
        return Path(path).read_bytes()

    def write_bytes(self, path, data):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(data)

    def list_dir(self, path):
        p = Path(path)
        return [c.name for c in p.iterdir()] if p.is_dir() else []

    def delete_object(self, path):
        self.deletes.append(Path(path).name)
        Path(path).unlink(missing_ok=True)


@pytest.fixture(autouse=True)
def world(tmp_path, monkeypatch):
    """A TMP world for EVERY test in this file, so the staged dir never resolves into the
    live one (guard-955).

    AUTOUSE, and the line below is why: a first draft of this file opted in per test, one
    test left the fixture out, and that test drained the REAL world's 335 locally mirrored
    staged WMs for five minutes before it was killed (2026-11-23, g-115-15707; nothing was
    written, the store listing was identical before and after). `world_staged_dir` reads
    `_paths.WORLD_DIR` inside the function body, so patching the module attribute is what
    redirects it; the assertion makes a moved patch point fail HERE, before any drain runs.
    """
    import _paths
    w = tmp_path / "world"
    w.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(_paths, "WORLD_DIR", w, raising=False)
    staged = bm.world_staged_dir(tmp_path / "agents" / "alpha")
    assert tmp_path in staged.parents, f"staged dir {staged} is outside the tmp tree"
    return w


@pytest.fixture
def agent(tmp_path):
    """agents/alpha/session, the reducer's state dir."""
    state = tmp_path / "agents" / "alpha" / "session"
    state.mkdir(parents=True, exist_ok=True)
    return state


@pytest.fixture
def ws(world, agent):
    """The world-rooted staged dir for this agent, derived the way production derives it."""
    d = bm.world_staged_dir(agent.parent)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _stage_unit(ws: Path, unit_key: str, i: int) -> None:
    """A staged triple on the MERGED branch: its hash sidecar does not match, and it
    carries one slot only this unit has, so the reducer WM shows which units landed."""
    body = {"slots": {f"{unit_key}_slot": {"from": i}}}
    (ws / f"{unit_key}-wm.yaml").write_text(yaml.dump(body), encoding="utf-8")
    (ws / f"{unit_key}-wm.hash").write_text("notthehash", encoding="utf-8")
    (ws / f"{unit_key}-wm-baseline.yaml").write_text(
        yaml.dump({"slots": {}}), encoding="utf-8")


def _tombstone(ws: Path, unit_key: str) -> Path:
    marker = ws / f"{unit_key}-wm.consumed"
    marker.write_text("{}", encoding="utf-8")
    return marker


def _landed(reducer_wm: Path) -> list[str]:
    """Unit keys whose slot is in the reducer WM on disk."""
    slots = (yaml.safe_load(reducer_wm.read_text(encoding="utf-8")) or {}).get("slots") or {}
    return sorted(k[: -len("_slot")] for k in slots if k.startswith("unit-"))


def _staged(ws: Path, unit_key: str) -> bool:
    """True iff the whole triple is still there and no tombstone was written."""
    return (all((ws / f"{unit_key}{s}").is_file()
                for s in ("-wm.yaml", "-wm.hash", "-wm-baseline.yaml"))
            and not (ws / f"{unit_key}-wm.consumed").exists())


def _finalized(ws: Path, unit_key: str) -> bool:
    """True iff the unit is tombstoned and its whole triple is gone."""
    return ((ws / f"{unit_key}-wm.consumed").is_file()
            and not any((ws / f"{unit_key}{s}").exists()
                        for s in ("-wm.yaml", "-wm.hash", "-wm-baseline.yaml")))


@pytest.fixture
def rig(tmp_path, agent, ws, monkeypatch):
    """Five staged merged-branch units, a reducer WM fixture and the seams the drain reads.

    The reducer WM is NOT given its production basename: the drain takes the path as a
    parameter, and that basename trips the direct-store-write gate even in a tmp tree.
    `persists` records, for every reducer persist, which unit slots it wrote.
    """
    be = _Backend()
    monkeypatch.setattr(bmerge, "_get_backend", lambda: be)
    monkeypatch.setattr(bmerge.wm, "wm_lock_for",
                        lambda p: contextlib.nullcontext(), raising=False)
    reducer_wm = tmp_path / "reducer-wm-fixture.yaml"
    reducer_wm.write_text(
        yaml.dump({"slots": {"active_context": {"a": 1}}}), encoding="utf-8")
    for i, u in enumerate(UNITS, 1):
        _stage_unit(ws, u, i)
    persists: list[list[str]] = []
    real_write = bmerge._write_yaml_atomic

    def _recording_write(path, data):
        real_write(path, data)
        persists.append(_landed(Path(path)))

    monkeypatch.setattr(bmerge, "_write_yaml_atomic", _recording_write)
    return types.SimpleNamespace(be=be, reducer_wm=reducer_wm, persists=persists,
                                 state=agent, ws=ws, root=tmp_path)


def _summary() -> dict:
    return {"scanned": 0, "staged_merged": [], "staged_dedup": [],
            "staged_deferred": [], "noop": [], "skipped": []}


def _kill_when_reading(monkeypatch, unit_key: str) -> None:
    """Raise _Killed when the drain reads this unit's staged WM."""
    real_read = bmerge._read_staged_bytes

    def _killing_read(backend, path):
        if Path(path).name == f"{unit_key}-wm.yaml":
            raise _Killed()
        return real_read(backend, path)

    monkeypatch.setattr(bmerge, "_read_staged_bytes", _killing_read)


# ---------------------------------------------------------- 1. batches survive a kill

def test_a_killed_drain_keeps_the_batch_it_finished(rig, monkeypatch):
    """THE LOAD-BEARING TEST. Batch size 2, killed on the third unit: units 1 and 2
    were a finished batch and must be merged, tombstoned and deleted. Before the fix the
    kill came before any persist, so all three assertion groups failed."""
    monkeypatch.setattr(bmerge, "_STAGED_FLUSH_EVERY", 2, raising=False)
    _kill_when_reading(monkeypatch, UNITS[2])

    summary = _summary()
    with pytest.raises(_Killed):
        bmerge._consume_staged(rig.state, rig.reducer_wm, summary, set())

    assert _landed(rig.reducer_wm) == UNITS[:2], (
        "the finished batch must be in the reducer WM on disk")
    assert all(_finalized(rig.ws, u) for u in UNITS[:2]), (
        "and its units tombstoned and deleted")
    assert all(_staged(rig.ws, u) for u in UNITS[2:]), (
        "the units the kill interrupted must stay staged with NO tombstone, so the "
        "next drain delivers them")


def test_an_uninterrupted_drain_finalizes_everything_in_batches(rig, monkeypatch):
    """THE CONTROL. Without the kill the same rig merges all five units, in three
    persists (2 + 2 + the remainder 1); one persist is the old whole-loop shape."""
    monkeypatch.setattr(bmerge, "_STAGED_FLUSH_EVERY", 2, raising=False)

    summary = _summary()
    bmerge._consume_staged(rig.state, rig.reducer_wm, summary, set())

    assert summary["staged_merged"] == UNITS
    assert _landed(rig.reducer_wm) == UNITS
    assert all(_finalized(rig.ws, u) for u in UNITS)
    assert rig.persists == [UNITS[:2], UNITS[:4], UNITS], (
        "one persist per batch, each carrying everything merged so far")
    assert sorted(rig.be.deletes) == sorted(
        f"{u}{s}" for u in UNITS for s in ("-wm.yaml", "-wm.hash", "-wm-baseline.yaml")), (
        "every staged file is deleted from the store exactly once: a batch list that a "
        "flush does not empty would repeat each earlier batch's ACKs and deletes at every "
        "later flush")


def test_a_failed_persist_in_a_later_batch_acks_only_that_batch(rig, monkeypatch):
    """'s order, per batch: batch 1 persists and finalizes; batch 2's persist
    raises, so batch 2 is neither tombstoned nor deleted and batch 1 stays finalized."""
    monkeypatch.setattr(bmerge, "_STAGED_FLUSH_EVERY", 2, raising=False)
    real_write = bmerge._write_yaml_atomic
    calls = []

    def _second_persist_raises(path, data):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("simulated non-persisting reducer")
        real_write(path, data)

    monkeypatch.setattr(bmerge, "_write_yaml_atomic", _second_persist_raises)

    with pytest.raises(RuntimeError, match="simulated non-persisting reducer"):
        bmerge._consume_staged(rig.state, rig.reducer_wm, _summary(), set())

    assert len(calls) == 2, "precondition: the run reached the second persist"
    assert all(_finalized(rig.ws, u) for u in UNITS[:2])
    assert all(_staged(rig.ws, u) for u in UNITS[2:4]), (
        "the batch whose persist raised must leave no ACK and keep its triples")
    assert _landed(rig.reducer_wm) == UNITS[:2]


# ---------------------------------------------------------- 2. the budget

def _fake_clock(monkeypatch):
    """A clock that reads 0, 1, 2, ... one tick per call.

    g-378-18149: per-unit timing added 6 _monotonic() reads per drain iteration
    (deadline check + t_unit_start + t_read_start/t_read + t_parse_start/t_parse
    + t_unit_elapsed), so budget tests pick a deadline that lands between the
    second and third iteration's deadline-check reads (values 7 and 14).
    """
    ticks = iter(range(1000))
    monkeypatch.setattr(bmerge, "_monotonic", lambda: next(ticks))


def test_a_drain_past_its_budget_stops_finalizes_and_reports_what_it_left(
        rig, monkeypatch):
    """Units 1 and 2 are taken; unit 3 and everything after it stay staged. The batch
    in hand (2 units, under the flush size) is still persisted, tombstoned and deleted.

    g-378-18149: each iteration now makes 7 _monotonic() calls (deadline check,
    t_unit_start, t_read_start, t_read, t_parse_start, t_parse, t_unit_elapsed).
    The deadline check for unit 1 reads tick 0; for unit 2 reads tick 7; for unit 3
    reads tick 14. A deadline of 10 stops at unit 3 (14 >= 10)."""
    monkeypatch.setattr(bmerge, "_STAGED_FLUSH_EVERY", 100, raising=False)
    _fake_clock(monkeypatch)

    summary = _summary()
    bmerge._consume_staged(rig.state, rig.reducer_wm, summary, set(), deadline=10)

    assert summary["staged_merged"] == UNITS[:2]
    assert summary["scanned"] == 2, "units the budget never reached are not scanned"
    assert summary["staged_remaining"] == 3
    assert _landed(rig.reducer_wm) == UNITS[:2]
    assert all(_finalized(rig.ws, u) for u in UNITS[:2])
    assert all(_staged(rig.ws, u) for u in UNITS[2:]), (
        "the later units stay staged with no tombstone")


def test_a_tombstoned_unit_is_never_counted_as_remaining(rig, monkeypatch):
    """Same run, but unit 4 was consumed by an earlier drain and kept: it costs nothing
    and is not left for anyone, so only units 3 and 5 are remaining."""
    monkeypatch.setattr(bmerge, "_STAGED_FLUSH_EVERY", 100, raising=False)
    _tombstone(rig.ws, UNITS[3])
    _fake_clock(monkeypatch)

    summary = _summary()
    bmerge._consume_staged(rig.state, rig.reducer_wm, summary, set(), deadline=10)

    assert summary["staged_merged"] == UNITS[:2]
    assert summary["staged_remaining"] == 2


def test_no_deadline_means_no_budget_and_zero_remaining(rig, monkeypatch):
    """THE CONTROL: with no deadline every unit is taken and nothing is remaining."""
    summary = _summary()
    bmerge._consume_staged(rig.state, rig.reducer_wm, summary, set())

    assert summary["staged_merged"] == UNITS
    assert summary["staged_remaining"] == 0


def test_generalize_down_starts_the_budget_clock_and_hands_it_to_the_drain(
        rig, monkeypatch):
    """The plumbing: the deadline is `_monotonic()` at entry plus the budget.

    g-378-18149: each drain iteration makes 7 _monotonic() calls. The deadline is
    set at tick 0 + 10 = 10; the first two iterations read ticks 0 and 7 (both < 10,
    pass), and the third reads tick 14 (>= 10, stop). Two units merged, three remaining."""
    monkeypatch.setattr(bmerge, "_STAGED_FLUSH_EVERY", 100, raising=False)
    monkeypatch.setattr(bm, "_WM_FILENAME", rig.reducer_wm.name, raising=False)
    (rig.state / rig.reducer_wm.name).write_text(
        rig.reducer_wm.read_text(encoding="utf-8"), encoding="utf-8")
    _fake_clock(monkeypatch)

    summary = bmerge.generalize_down("alpha", project_root=rig.root, budget_seconds=10)

    assert summary["staged_merged"] == UNITS[:2]
    assert summary["staged_remaining"] == 3


def _cli_rig(rig, monkeypatch):
    """Point main() at the tmp tree: it resolves the project root and the reducer WM itself."""
    monkeypatch.setattr(bmerge, "_project_root", lambda: rig.root)
    monkeypatch.setattr(bm, "_WM_FILENAME", rig.reducer_wm.name, raising=False)
    (rig.state / rig.reducer_wm.name).write_text(
        rig.reducer_wm.read_text(encoding="utf-8"), encoding="utf-8")


def test_CLI_budget_flag_reaches_the_drain(rig, monkeypatch, capsys):
    """WIRING (guard-1943 / guard-6374): a zero budget is spent before the first unit,
    so the real CLI must take nothing, ACK nothing and report all five as remaining."""
    _cli_rig(rig, monkeypatch)

    rc = bmerge.main(["generalize-down", "--agent", "alpha", "--budget-seconds", "0"])

    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["staged_merged"] == []
    assert summary["staged_remaining"] == 5
    assert all(_staged(rig.ws, u) for u in UNITS)


def test_CLI_without_the_flag_drains_everything(rig, monkeypatch, capsys):
    """THE CONTROL through the same entry point: no flag, no budget, nothing remaining
    -- so the zero-budget run above cannot be passing against a drain that never runs."""
    _cli_rig(rig, monkeypatch)

    rc = bmerge.main(["generalize-down", "--agent", "alpha"])

    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["staged_merged"] == UNITS
    assert summary["staged_remaining"] == 0
    assert all(_finalized(rig.ws, u) for u in UNITS)


def test_the_summary_always_carries_staged_remaining(tmp_path, agent, monkeypatch):
    """A consolidation with nothing staged still reports the key (0), so a reader never
    has to tell 'none remaining' from 'this build does not report it'."""
    be = _Backend()
    monkeypatch.setattr(bmerge, "_get_backend", lambda: be)

    summary = bmerge.generalize_down("alpha", project_root=tmp_path)

    assert summary["staged_remaining"] == 0


# ---------------------------------------------------------- 3. the loader

def test_no_yaml_read_in_body_merge_uses_the_pure_python_loader():
    """STRUCTURAL: every site, including the sessions-pass the drain tests do not reach.
    A pure-Python `yaml.safe_load` of one ~10 MB staged WM costs 5.8-6.9 s; libyaml's
    0.62-0.72 s (g-115-15707, 2026-11-23). Writes (yaml.dump) and yaml.YAMLError stay."""
    tree = ast.parse((CORE_SCRIPTS / "body-merge.py").read_text(encoding="utf-8"))
    offenders = [
        node.lineno for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name) and node.func.value.id == "yaml"
        and node.func.attr in ("safe_load", "load", "full_load", "unsafe_load")]
    assert offenders == [], f"yaml loader calls at body-merge.py lines {offenders}"


def test_the_drain_reads_its_staged_wm_baseline_and_reducer_through_libyaml(
        rig, monkeypatch):
    """RUNTIME: poison the module's own `yaml.safe_load` and spy on `_safe_load`.
    One merged unit reads three documents: the staged WM, its baseline sidecar and the
    reducer WM (read once for the merge)."""
    seen = []
    real = bmerge._safe_load
    monkeypatch.setattr(bmerge, "_safe_load",
                        lambda stream, *a, **k: (seen.append(1), real(stream, *a, **k))[1])

    poisoned_calls = []

    def _poisoned(*a, **k):
        poisoned_calls.append(1)
        raise AssertionError("a pure-Python yaml.safe_load crept back into body-merge")

    monkeypatch.setattr(bmerge, "yaml", types.SimpleNamespace(
        safe_load=_poisoned, dump=yaml.dump, YAMLError=yaml.YAMLError))
    for u in UNITS[1:]:
        for s in ("-wm.yaml", "-wm.hash", "-wm-baseline.yaml"):
            (rig.ws / f"{u}{s}").unlink()

    summary = _summary()
    bmerge._consume_staged(rig.state, rig.reducer_wm, summary, set())

    assert summary["staged_merged"] == UNITS[:1]
    # The poison RECORDS its calls: the baseline reader catches every Exception and falls
    # back to a local read through `_safe_load`, so a raise alone leaves `seen` at 3.
    assert poisoned_calls == [], "a pure-Python yaml.safe_load ran and an except absorbed it"
    assert len(seen) == 3, "staged WM + baseline + the reducer WM read at the merge"


# ---------------------------------------------------------- 4. the call sites and the production default


def test_the_budget_also_reaches_the_drain_when_a_sessions_dir_exists(rig, monkeypatch):
    """The SECOND call site: with a sessions/ dir generalize_down runs its pass loop first
    and reaches the drain through a different line than the no-sessions early branch. An
    empty sessions/ is enough to route there; the budget must still arrive."""
    monkeypatch.setattr(bmerge, "_STAGED_FLUSH_EVERY", 100, raising=False)
    monkeypatch.setattr(bm, "_WM_FILENAME", rig.reducer_wm.name, raising=False)
    (rig.state / rig.reducer_wm.name).write_text(
        rig.reducer_wm.read_text(encoding="utf-8"), encoding="utf-8")
    (rig.state.parent / "sessions").mkdir()
    _fake_clock(monkeypatch)

    summary = bmerge.generalize_down("alpha", project_root=rig.root, budget_seconds=10)

    assert summary["passes"] == 0, "precondition: the pass loop found nothing to merge"
    assert summary["staged_merged"] == UNITS[:2]
    assert summary["staged_remaining"] == 3


def test_the_production_batch_size_is_five_units(rig):
    """NO monkeypatch of the batch size: twelve units persist as 5, 5, then the 2 left (5 since
    g-115-15756, which cut it from 10 to shorten the WM lock hold).
    Every test above sets its own size, so without this one a production constant raised
    to 'never' (the old whole-loop shape) or cut to 1 would pass them all."""
    for i in range(6, 13):
        _stage_unit(rig.ws, f"unit-{i:02d}", i)

    summary = _summary()
    bmerge._consume_staged(rig.state, rig.reducer_wm, summary, set())

    assert len(summary["staged_merged"]) == 12
    assert [len(p) for p in rig.persists] == [5, 10, 12]
