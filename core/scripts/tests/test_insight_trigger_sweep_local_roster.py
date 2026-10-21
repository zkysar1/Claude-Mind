""": insight-trigger-sweep local roster — union shape, source
visibility, degraded-shape WARN, and the queue-file gate.

The defect (filed from foxtrot's fresh-eyes-code finding, filed by zeta):
_local_roster() was shards-FIRST with a SILENT conf fallback. On a box
where TEAM_SHARDS_DIR was empty (measured live on zc-04: 0 shard rows,
conf={alpha}, 5 live agents), the roster quietly shrank to one name, the
collision set went empty, clause 3 of the addressing rule switched OFF,
and every ambiguous bare name resolved LOCAL silently.

What these pins hold:

  1. union shape        — _local_roster returns (names, source); names is
                          the UNION of shards, the live team-state
                          vocabulary (_agents.get_active_agents), and the
                          conf-bearing agent dirs. A wider roster errs
                          toward clause-3a REFUSALS (loud), never toward
                          a silent local default.
  2. source labels      — each contributing branch is named in `source`,
                          in fixed order; "empty" when none contribute;
                          a present-but-empty shards dir does NOT
                          contribute (the WARN keys off this).
  3. degraded stays loud — a roster degraded to conf-only (or live-vocab
                          only) still computes collisions and still
                          REFUSES ambiguous bare names; only the fully
                          empty union fails open, and it fails open
                          LOUDLY (stderr WARN in main()).
  4. main() surface     — summary carries roster_source; a degraded
                          shape prints the WARN, a shards-backed run
                          does not.
  5. queue-file gate    — probe_goal_record and load_converted_ids scan
                          dirs that hold aspirations.jsonl, NOT dirs that
                          hold local-paths.conf (bravo scope addendum,
                          cc-05: on a multi-resident box the conf exists
                          on one dir only, so the conf-gate made peer
                          queues invisible).

Run: py -3 -m pytest core/scripts/tests/test_insight_trigger_sweep_local_roster.py
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
SWEEP_PATH = CORE_SCRIPTS / "insight-trigger-sweep.py"
_spec = importlib.util.spec_from_file_location(
    "its_local_roster_under_test", SWEEP_PATH)
its = importlib.util.module_from_spec(_spec)
sys.modules["its_local_roster_under_test"] = its
_spec.loader.exec_module(its)


# ---------------------------------------------------------------------------
# Seams. rb-13019: patch the seam the code actually reads. _local_roster
# reaches three sources:
#   * its.TEAM_SHARDS_DIR           (module constant, .glob("*.yaml"))
#   * `from _agents import get_active_agents`  (lazy import — resolve the
#     module from sys.modules at call time; pin it there)
#   * its._agents_root()            (conf-bearing dir enumeration)
# ---------------------------------------------------------------------------


def _stub_agents(monkeypatch, active):
    """Pin the daemon's live-vocabulary seam to a fixture list.

    The production module is restored by monkeypatch after each test, so a
    fixture pin can never leak into another test's real-world read."""
    monkeypatch.setitem(
        sys.modules, "_agents",
        SimpleNamespace(get_active_agents=lambda: list(active)))


def _shards_dir(tmp_path, monkeypatch, names):
    """Point TEAM_SHARDS_DIR at tmp: names=None means ABSENT (fresh-clone
    shape), otherwise the named shard files are written. Returns the path."""
    p = tmp_path / "shards"
    if names is not None:
        p.mkdir(parents=True, exist_ok=True)
        for n in names:
            (p / f"{n}.yaml").write_text(
                f"agent: {n}\nlast_active: 2026-10-20T00:00:00\n",
                encoding="utf-8")
    monkeypatch.setattr(its, "TEAM_SHARDS_DIR", p)
    return p


def _agents_dir(tmp_path, monkeypatch, conf=(), queue=()):
    """Build an agents root. conf: dirs holding local-paths.conf; queue:
    dirs holding aspirations.jsonl (independent of conf — that orthogonality
    IS the queue-file-gate defect)."""
    agents = tmp_path / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    for n in conf:
        d = agents / n
        d.mkdir(parents=True, exist_ok=True)
        (d / "local-paths.conf").write_text('WORLD_PATH="/tmp/w"\n',
                                            encoding="utf-8")
    for n in queue:
        d = agents / n
        d.mkdir(parents=True, exist_ok=True)
        (d / "aspirations.jsonl").write_text("", encoding="utf-8")
    monkeypatch.setattr(its, "_agents_root", lambda: agents)
    return agents


# ---------------------------------------------------------------------------
# 1 — union shape
# ---------------------------------------------------------------------------


def test_union_of_all_three_sources(tmp_path, monkeypatch):
    """All three branches present: names is the union, source names all
    three in the fixed order."""
    _shards_dir(tmp_path, monkeypatch, ["alpha", "zeta"])
    _stub_agents(monkeypatch, ["bravo", "echo"])
    _agents_dir(tmp_path, monkeypatch, conf=["alpha", "foxtrot"])

    names, source = its._local_roster()

    assert names == {"alpha", "zeta", "bravo", "echo", "foxtrot"}
    assert source == "shards+team-state+conf-fallback"


def test_dedup_across_sources_is_set_semantics(tmp_path, monkeypatch):
    """A name present in every source counts once (measured live on zc-04:
    the five real names appear in all three sources)."""
    _shards_dir(tmp_path, monkeypatch, ["alpha", "zeta"])
    _stub_agents(monkeypatch, ["alpha", "zeta"])
    _agents_dir(tmp_path, monkeypatch, conf=["alpha"])

    names, source = its._local_roster()

    assert names == {"alpha", "zeta"}
    assert source == "shards+team-state+conf-fallback"


def test_phantom_names_are_kept(tmp_path, monkeypatch):
    """No branch is trusted clean (guard-5760): a shard-basename or live
    vocabulary entry that is a phantom is KEPT. The wider roster can only
    add clause-3a refusals (loud); it cannot turn a correct route into a
    silent wrong one, so there is no filter to add here."""
    _shards_dir(tmp_path, monkeypatch, ["alpha", "test-race-0"])
    _stub_agents(monkeypatch, ["alpha", "zz-hbtest"])
    _agents_dir(tmp_path, monkeypatch, conf=())

    names, _ = its._local_roster()

    assert names == {"alpha", "test-race-0", "zz-hbtest"}


# ---------------------------------------------------------------------------
# 2 — source labels (the visibility half)
# ---------------------------------------------------------------------------


def test_shards_absent_falls_back_to_team_state_and_conf(tmp_path, monkeypatch):
    """The measured zc-04 shape: 0 shard rows, live vocab present, conf
    present. The pre-fix roster here was {alpha} and SILENT."""
    _shards_dir(tmp_path, monkeypatch, None)
    _stub_agents(monkeypatch, ["alpha", "bravo", "echo", "foxtrot", "zeta"])
    _agents_dir(tmp_path, monkeypatch, conf=["alpha"])

    names, source = its._local_roster()

    assert names == {"alpha", "bravo", "echo", "foxtrot", "zeta"}
    assert source == "team-state+conf-fallback"
    assert "shards" not in source


def test_conf_only_shape(tmp_path, monkeypatch):
    """No shards AND no live vocabulary (e.g. _agents import fails or
    returns nothing): the conf residue is still the roster — fail-open is
    about the EMPTY union, not about partial ones."""
    _shards_dir(tmp_path, monkeypatch, None)
    _stub_agents(monkeypatch, [])
    _agents_dir(tmp_path, monkeypatch, conf=["alpha"])

    names, source = its._local_roster()

    assert names == {"alpha"}
    assert source == "conf-fallback"


def test_present_but_empty_shards_dir_contributes_nothing(tmp_path, monkeypatch):
    """A shards dir that EXISTS but holds no rows is the degraded shape
    too: the WARN keys off 'shards' not being in the source, so the branch
    must not label itself when it contributed no names."""
    _shards_dir(tmp_path, monkeypatch, [])
    _stub_agents(monkeypatch, [])
    _agents_dir(tmp_path, monkeypatch, conf=["alpha"])

    names, source = its._local_roster()

    assert names == {"alpha"}
    assert source == "conf-fallback"


def test_fully_empty_union_is_labeled_empty(tmp_path, monkeypatch):
    _shards_dir(tmp_path, monkeypatch, None)
    _stub_agents(monkeypatch, [])
    _agents_dir(tmp_path, monkeypatch, conf=())

    names, source = its._local_roster()

    assert names == set()
    assert source == "empty"


def test_live_vocab_absent_via_import_error_degrades(tmp_path, monkeypatch):
    """`from _agents import get_active_agents` raising (daemon env absent
    in a bare subprocess) is one branch down, not the whole roster — the
    other two sources still contribute."""
    _shards_dir(tmp_path, monkeypatch, ["alpha"])
    monkeypatch.setitem(sys.modules, "_agents", None)  # import -> ImportError
    _agents_dir(tmp_path, monkeypatch, conf=["foxtrot"])

    names, source = its._local_roster()

    assert names == {"alpha", "foxtrot"}
    assert source == "shards+conf-fallback"


# ---------------------------------------------------------------------------
# 3 — degraded roster stays LOUD (clause 3 must not silently switch off)
# ---------------------------------------------------------------------------


def _trigger(msg_id, author, target):
    return {"msg_id": msg_id, "author": author, "target": target}


def test_conf_only_roster_still_refuses_collision(tmp_path, monkeypatch):
    """The foxtrot incident's exact shape, corrected: shards absent, the
    roster degrades to the conf dir — and a bare name that collides with
    a peer is STILL refused, not resolved local. The pre-fix code made
    exactly this run go silent (empty collision set)."""
    _shards_dir(tmp_path, monkeypatch, None)
    _stub_agents(monkeypatch, [])
    _agents_dir(tmp_path, monkeypatch, conf=["alpha"])
    monkeypatch.setattr(
        its, "_load_env_registry",
        lambda: {"test-env": {"known_agents": ["alpha"]},
                 "peer-env": {"known_agents": ["alpha"]}})
    monkeypatch.setattr(its, "_self_env", lambda: "test-env")

    resolved, refused, collision = its.resolve_addressing([
        _trigger("msg-5040-1", "localbot", "alpha"),   # collides
        _trigger("msg-5040-2", "localbot", "bravo"),   # control: no collision
    ])

    assert collision == ["alpha"]
    assert [t["msg_id"] for t in refused] == ["msg-5040-1"]
    assert refused[0]["verdict"] == "ambiguous_collision"
    assert [t["msg_id"] for t in resolved] == ["msg-5040-2"]


def test_empty_roster_fails_open_to_local(tmp_path, monkeypatch):
    """The Part 2 ruling (), preserved: the EMPTY union fails
    open — bare names keep routing local. (Loudness for this shape comes
    from main()'s WARN, pinned in section 4.)"""
    _shards_dir(tmp_path, monkeypatch, None)
    _stub_agents(monkeypatch, [])
    _agents_dir(tmp_path, monkeypatch, conf=())
    monkeypatch.setattr(
        its, "_load_env_registry",
        lambda: {"test-env": {"known_agents": ["alpha"]},
                 "peer-env": {"known_agents": ["alpha"]}})
    monkeypatch.setattr(its, "_self_env", lambda: "test-env")

    resolved, refused, collision = its.resolve_addressing([
        _trigger("msg-5040-3", "localbot", "alpha"),
    ])

    assert collision == []
    assert refused == []
    assert [t["msg_id"] for t in resolved] == ["msg-5040-3"]


def test_team_state_source_feeds_the_collision_set(tmp_path, monkeypatch):
    """Shard-less but team-state-present (the 'team-state.yaml pulled,
    rows dir not yet' shape): the live vocabulary is what keeps clause 3
    alive on such a box."""
    _shards_dir(tmp_path, monkeypatch, None)
    _stub_agents(monkeypatch, ["alpha"])
    _agents_dir(tmp_path, monkeypatch, conf=())
    monkeypatch.setattr(
        its, "_load_env_registry",
        lambda: {"test-env": {"known_agents": ["alpha"]},
                 "peer-env": {"known_agents": ["alpha"]}})
    monkeypatch.setattr(its, "_self_env", lambda: "test-env")

    _, refused, collision = its.resolve_addressing([
        _trigger("msg-5040-4", "localbot", "alpha"),
    ])

    assert collision == ["alpha"]
    assert [r["msg_id"] for r in refused] == ["msg-5040-4"]


# ---------------------------------------------------------------------------
# 4 — main() surface: roster_source in the summary + degraded WARN
# ---------------------------------------------------------------------------


def _main_fixture(monkeypatch, tmp_path):
    """Full main() sandbox: tmp world + board + agents root + hermetic
    addressing inputs + stubbed filing (dry-run never locks, so no
    SWEEP_LOCK pin is needed)."""
    world = tmp_path / "world"
    (world / "board").mkdir(parents=True)
    asp = world / "aspirations.jsonl"
    asp.write_text("", encoding="utf-8")
    agents = tmp_path / "agents"
    agents.mkdir()

    monkeypatch.setattr(its, "BOARD_DIR", world / "board")
    monkeypatch.setattr(its, "WORLD_ASPS", asp)
    monkeypatch.setattr(its, "_agents_root", lambda: agents)
    monkeypatch.setattr(its, "_self_env", lambda: "test-env")

    filed = []

    def fake_file_goal(trigger, *, dry_run=False):
        filed.append(trigger)
        return {"would_file": dry_run, "rc": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(its, "file_goal", fake_file_goal)
    return agents


def _msg_row(msg_id, target):
    ts = (datetime.now() - timedelta(hours=3.0)).strftime("%Y-%m-%dT%H:%M:%S")
    return json.dumps({
        "id": msg_id, "author": "localbot", "type": "handoff",
        "text": f"test trigger {msg_id}",
        "tags": [f"requires_action_by:{target}",
                 "action_type:revisit", "severity:constrains"],
        "timestamp": ts,
    }) + "\n"


def _run_dry_json(monkeypatch, capsys):
    """Run main() dry-run and return (summary, stderr).

    One readouterr() call, split: readouterr() DRAINS both buffers, so a
    helper that consumed .out would leave the caller's .err read empty —
    exactly the failure the degraded-WARN asserts need."""
    monkeypatch.setattr(sys, "argv",
                        ["insight-trigger-sweep.py", "--dry-run", "--json"])
    assert its.main() == 0
    captured = capsys.readouterr()
    return json.loads(captured.out), captured.err


def test_degraded_run_warns_and_labels_source(tmp_path, monkeypatch, capsys):
    """zc-04 live shape through main(): no shards, no live vocab, one conf
    dir, peer knows the same name. The collision is computed (refusal
    lands), the summary SAYS where the roster came from, and stderr carries
    the degraded WARN — the silence this goal was filed to end."""
    _main_fixture(monkeypatch, tmp_path)
    _shards_dir(tmp_path, monkeypatch, None)
    _stub_agents(monkeypatch, [])
    (tmp_path / "agents" / "alpha").mkdir()
    (tmp_path / "agents" / "alpha" / "local-paths.conf").write_text(
        'WORLD_PATH="/tmp/w"\n', encoding="utf-8")
    monkeypatch.setattr(
        its, "_load_env_registry",
        lambda: {"test-env": {"known_agents": ["alpha"]},
                 "peer-env": {"known_agents": ["alpha"]}})
    (tmp_path / "world" / "board" / "findings.jsonl").write_text(
        _msg_row("msg-5040-main-1", "alpha"), encoding="utf-8")

    summary, err = _run_dry_json(monkeypatch, capsys)

    assert summary["roster_source"] == "conf-fallback"
    assert summary["collision_set"] == ["alpha"]
    assert summary["addressing_refused"] == 1
    assert "roster degraded" in err
    assert "conf-fallback" in err


def test_shards_backed_run_does_not_warn(tmp_path, monkeypatch, capsys):
    """The control: a run backed by real shard rows reports a shards
    source and prints NO degraded WARN (the WARN names the degraded shape,
    not every run)."""
    _main_fixture(monkeypatch, tmp_path)
    _shards_dir(tmp_path, monkeypatch, ["alpha"])
    _stub_agents(monkeypatch, ["alpha"])
    (tmp_path / "agents" / "alpha").mkdir()
    (tmp_path / "agents" / "alpha" / "local-paths.conf").write_text(
        'WORLD_PATH="/tmp/w"\n', encoding="utf-8")
    monkeypatch.setattr(
        its, "_load_env_registry",
        lambda: {"test-env": {"known_agents": ["alpha"]}})
    (tmp_path / "world" / "board" / "findings.jsonl").write_text(
        _msg_row("msg-5040-main-2", "alpha"), encoding="utf-8")

    summary, err = _run_dry_json(monkeypatch, capsys)

    assert "shards" in summary["roster_source"]
    assert summary["collision_set"] == []   # no peer env -> no collision
    assert "roster degraded" not in err


def test_empty_roster_run_warns_and_fails_open(tmp_path, monkeypatch, capsys):
    """Empty union through main(): the fail-open ruling holds (bare name
    files, no refusal) but the run is still LABELED as blind."""
    _main_fixture(monkeypatch, tmp_path)
    _shards_dir(tmp_path, monkeypatch, None)
    _stub_agents(monkeypatch, [])
    monkeypatch.setattr(its, "_load_env_registry", lambda: {})
    (tmp_path / "world" / "board" / "findings.jsonl").write_text(
        _msg_row("msg-5040-main-3", "alpha"), encoding="utf-8")

    summary, err = _run_dry_json(monkeypatch, capsys)

    assert summary["roster_source"] == "empty"
    assert summary["addressing_refused"] == 0
    assert summary["filed"] == 1
    assert "roster degraded" in err


# ---------------------------------------------------------------------------
# 5 — queue-file gate (bravo scope addendum, cc-05)
# ---------------------------------------------------------------------------


def _goal_line(goal_id, status):
    return json.dumps({"id": "asp-test", "status": "active",
                       "goals": [{"id": goal_id, "status": status}]}) + "\n"


def test_probe_finds_goal_in_peer_queue_without_conf(tmp_path, monkeypatch):
    """The cc-05 defect: a peer dir holds aspirations.jsonl but no
    local-paths.conf (only the resident agent's dir holds the conf). The
    pre-fix conf-gate made that queue invisible — a target completed there
    read as None (false 'affects target not found', re-opening rb-1150)."""
    _main_fixture(monkeypatch, tmp_path)
    _agents_dir(tmp_path, monkeypatch,
                conf=["alpha"], queue=["alpha", "foxtrot"])
    (tmp_path / "agents" / "foxtrot" / "aspirations.jsonl").write_text(
        _goal_line("g-5040-001", "completed"), encoding="utf-8")

    rec = its.probe_goal_record("g-5040-001")

    assert rec is not None
    assert rec["status"] == "completed"


def test_probe_finds_goal_in_resident_queue(tmp_path, monkeypatch):
    """Control: the conf-bearing dir's queue is scanned as before."""
    _main_fixture(monkeypatch, tmp_path)
    _agents_dir(tmp_path, monkeypatch, conf=["alpha"], queue=["alpha"])
    (tmp_path / "agents" / "alpha" / "aspirations.jsonl").write_text(
        _goal_line("g-5040-002", "pending"), encoding="utf-8")

    rec = its.probe_goal_record("g-5040-002")

    assert rec is not None
    assert rec["status"] == "pending"


def test_conf_only_dir_without_queue_contributes_nothing(tmp_path, monkeypatch):
    """Orthogonality in the other direction: a conf without a queue file
    holds no queue to scan (and must not crash the scan)."""
    _main_fixture(monkeypatch, tmp_path)
    _agents_dir(tmp_path, monkeypatch, conf=["alpha"], queue=["foxtrot"])

    assert its.probe_goal_record("g-5040-003") is None


def test_converted_ids_seen_in_peer_queue_without_conf(tmp_path, monkeypatch):
    """The dedup half of the same defect: an origin_signal recorded in a
    conf-less peer queue was invisible to load_converted_ids, so the
    sweep re-filed an already-converted trigger."""
    _main_fixture(monkeypatch, tmp_path)
    _agents_dir(tmp_path, monkeypatch,
                conf=["alpha"], queue=["alpha", "zeta"])
    # origin_signal as a QUOTED JSON field — the shape _CONVERTED_ID_RE
    # actually matches ("insight_trigger:<id>" with the string delimiter as
    # the leading quote).
    (tmp_path / "agents" / "zeta" / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-z", "status": "active", "goals": [
            {"id": "g-5040-004", "status": "pending",
             "origin_signal": "insight_trigger:msg-5040-dedup-1"}]}),
        encoding="utf-8")

    ids = its.load_converted_ids()

    assert "msg-5040-dedup-1" in ids
