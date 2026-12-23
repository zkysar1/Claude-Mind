"""skill-gap-deferral-recheck: the `deferred-to-goal` tracker re-check that
aspirations-spark Phase 6.5 and aspirations-evolve Step 9 used to walk by hand.
No test here reads or writes a live gap store: the probe and meta-set are fakes."""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
_SPEC = importlib.util.spec_from_file_location(
    "skill_gap_deferral_recheck", ROOT / "core/scripts/skill-gap-deferral-recheck.py")
rc = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(rc)


def _gap(**kw):
    g = {"id": "gap-9", "status": "deferred-to-goal", "resolution_tracked_by": "g-115-7",
         "registered_by": "alpha", "resolution_note": "ship the extension",
         "description": "a gap"}
    g.update(kw)
    return g


def _probe(rows, seen=None):
    def probe(tracker, registered_by):
        if seen is not None:
            seen.append((tracker, registered_by))
        return rows
    return probe


def _row(status, source="world", **kw):
    r = {"id": "g-115-7", "status": status, "source": source, "title": "Ship the extension"}
    r.update(kw)
    return r


def test_missing_tracker_is_malformed_and_fails_open():
    r = rc.check_gap(_gap(resolution_tracked_by="  "), probe=_probe(None))
    assert r["verdict"] == "malformed" and r["new_status"] == "registered"


def test_probe_error_and_empty_are_unreadable():
    assert rc.check_gap(_gap(), probe=_probe(None))["verdict"] == "unreadable"
    r = rc.check_gap(_gap(), probe=_probe([]))
    assert r["verdict"] == "unreadable" and r["new_status"] is None


def test_void_resolved_live():
    for st in ("skipped", "expired"):
        r = rc.check_gap(_gap(), probe=_probe([_row(st)]))
        assert (r["verdict"], r["new_status"]) == ("void", "registered")
    r = rc.check_gap(_gap(), probe=_probe([_row("completed")]))
    assert (r["verdict"], r["new_status"]) == ("resolved", "satisfied-by-extension")
    for st in ("pending", "in-progress", "blocked"):
        r = rc.check_gap(_gap(), probe=_probe([_row(st)]))
        assert (r["verdict"], r["new_status"]) == ("live", None)


def test_probe_runs_as_registrar():
    seen = []
    rc.check_gap(_gap(), probe=_probe([_row("pending")], seen))
    assert seen == [("g-115-7", "alpha")]
    seen.clear()
    rc.check_gap(_gap(registered_by=None), probe=_probe([_row("pending")], seen))
    assert seen == [("g-115-7", None)]


def test_agent_row_without_registrar_is_unattributable():
    r = rc.check_gap(_gap(registered_by=""), probe=_probe([_row("completed", source="agent")]))
    assert r["verdict"] == "unreadable" and r["new_status"] is None


def test_agent_row_with_registrar_needs_title_check():
    r = rc.check_gap(_gap(), probe=_probe([_row("completed", source="agent")]))
    assert r["needs_title_check"] and r["row_title"] == "Ship the extension"
    assert r["resolution_note"] == "ship the extension"
    live = rc.check_gap(_gap(), probe=_probe([_row("pending", source="agent")]))
    assert not live["needs_title_check"]  # nothing to apply, nothing to confirm


def test_live_copy_wins_over_superseded_stub():
    rows = [_row("superseded"), _row("completed")]
    assert rc.check_gap(_gap(), probe=_probe(rows))["verdict"] == "resolved"


def test_evicted_tombstone_reads_terminal_status():
    rows = [{"disposition": "evicted", "goal_id": "g-115-7", "terminal_status": "expired",
             "source": "world"}]
    assert rc.check_gap(_gap(), probe=_probe(rows))["verdict"] == "void"


def test_two_live_rows_and_foreign_rows_are_unreadable():
    assert rc.check_gap(_gap(), probe=_probe([_row("pending"), _row("completed")]))["verdict"] == "unreadable"
    assert rc.check_gap(_gap(), probe=_probe([_row("completed", id="g-115-8")]))["verdict"] == "unreadable"


def test_not_deferred_gap_is_left_alone():
    r = rc.check_gap(_gap(status="registered"), probe=_probe(None))
    assert r["verdict"] == "not-deferred" and r["new_status"] is None


class _MetaSet:
    def __init__(self, rcs=(0, 0)):
        self.calls, self.rcs = [], list(rcs)

    def __call__(self, dotpath, value, reason):
        self.calls.append((dotpath, value, reason))
        return subprocess.CompletedProcess([], self.rcs.pop(0), "", "boom")


def test_apply_writes_status_then_description_note():
    gaps = [{"id": "gap-1", "status": "registered"}, _gap()]
    ms = _MetaSet()
    res = rc.apply_gap("gap-9", False, gaps=gaps, probe=_probe([_row("skipped")]), meta_set=ms)
    assert res["applied"] and res["description_noted"]
    assert ms.calls[0][:2] == ("gaps[1].status", "registered")
    assert ms.calls[1][0] == "gaps[1].description"
    assert ms.calls[1][1].startswith("a gap [") and "the deferral is void" in ms.calls[1][1]


def test_apply_refuses_unconfirmed_agent_row_and_nothing_to_do():
    ms = _MetaSet()
    res = rc.apply_gap("gap-9", False, gaps=[_gap()],
                       probe=_probe([_row("completed", source="agent")]), meta_set=ms)
    assert not res["applied"] and not ms.calls
    res = rc.apply_gap("gap-9", True, gaps=[_gap()],
                       probe=_probe([_row("completed", source="agent")]), meta_set=ms)
    assert res["applied"] and ms.calls[0][1] == "satisfied-by-extension"
    ms2 = _MetaSet()
    res = rc.apply_gap("gap-9", True, gaps=[_gap()], probe=_probe([_row("pending")]), meta_set=ms2)
    assert not res["applied"] and not ms2.calls


def test_apply_reports_a_failed_status_write_and_unknown_gap():
    ms = _MetaSet(rcs=(1,))
    res = rc.apply_gap("gap-9", False, gaps=[_gap()], probe=_probe([_row("expired")]), meta_set=ms)
    assert not res["applied"] and "status write failed" in res["reason"] and len(ms.calls) == 1
    res = rc.apply_gap("gap-404", False, gaps=[_gap()], probe=_probe(None), meta_set=_MetaSet())
    assert not res["applied"] and "0 times" in res["reason"]


def test_probe_tracker_parses_query_output(monkeypatch):
    seen = {}

    def fake_run(script, *args, env=None):
        seen["args"], seen["env"] = (script,) + args, env
        return subprocess.CompletedProcess([], 0, json.dumps([_row("pending")]), "")
    monkeypatch.setattr(rc, "_run", fake_run)
    rows = rc.probe_tracker("g-115-7", "alpha")
    assert rows[0]["status"] == "pending"
    assert seen["args"] == ("aspirations-query.sh", "--goal-field", "id", "g-115-7", "--full")
    assert seen["env"]["MIND_AGENT"] == "alpha"
    monkeypatch.setattr(rc, "_run", lambda *a, **k: subprocess.CompletedProcess([], 0, "{}", ""))
    assert rc.probe_tracker("g-115-7", None) is None
    monkeypatch.setattr(rc, "_run", lambda *a, **k: subprocess.CompletedProcess([], 3, "", "x"))
    assert rc.probe_tracker("g-115-7", None) is None


def test_main_lists_only_deferred_gaps(monkeypatch, capsys):
    monkeypatch.setattr(rc, "load_gaps", lambda: [_gap(), _gap(id="gap-2", status="registered")])
    monkeypatch.setattr(rc, "probe_tracker", lambda t, r: [_row("pending")])
    monkeypatch.setattr(rc.check_gap, "__defaults__", (rc.probe_tracker,))
    assert rc.main([]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["checked"] == 1 and out["results"][0]["gap_id"] == "gap-9"


SPARK_FORGE_TEXT = (".claude/skills/aspirations-spark/SKILL.md", "core/config/spark-forge-digest.md")


def test_both_skills_call_the_script():
    # spark re-checks the one gap it met; evolve re-checks every deferral in one call
    # and never reads the whole gap store itself.
    # spark's re-check loads on demand from its forge digest (LLM-reduction item 407).
    spark = "".join((ROOT / rel).read_text(encoding="utf-8") for rel in SPARK_FORGE_TEXT)
    assert "skill-gap-deferral-recheck.sh --gap {gap.id}" in spark
    assert "skill-gap-deferral-recheck.sh --apply {gap.id}" in spark
    evolve = (ROOT / ".claude/skills/aspirations-evolve/SKILL.md").read_text(encoding="utf-8")
    assert "skill-gap-deferral-recheck.sh --apply-all" in evolve
    assert "skill-gap-deferral-recheck.sh --apply {gap.id} --title-confirmed" in evolve
    assert "Read `meta/skill-gaps.yaml`" not in evolve


def test_neither_skill_greps_the_registry_itself():
    # forge-gate-check.py does the gap_ref cross-check now (reason `registry`).
    for rel in SPARK_FORGE_TEXT + (".claude/skills/aspirations-evolve/SKILL.md",):
        body = (ROOT / rel).read_text(encoding="utf-8")
        assert 'grep -q "gap_ref' not in body, rel


def _store():
    return [_gap(id="gap-void", resolution_tracked_by="g-1"),
            _gap(id="gap-done", resolution_tracked_by="g-2"),
            _gap(id="gap-live", resolution_tracked_by="g-3"),
            _gap(id="gap-title", resolution_tracked_by="g-4"),
            _gap(id="gap-blind", resolution_tracked_by="g-5"),
            _gap(id="gap-bare", resolution_tracked_by=""),
            {"id": "gap-open", "status": "registered"}]


def _by_tracker(tracker, registered_by):
    return {"g-1": [_row("expired", id="g-1")], "g-2": [_row("completed", id="g-2")],
            "g-3": [_row("pending", id="g-3")],
            "g-4": [_row("completed", source="agent", id="g-4", title="Some agent goal")],
            "g-5": None}[tracker]


def test_apply_all_writes_only_the_verdicts_needing_no_judgment():
    gaps, ms = _store(), _MetaSet(rcs=(0,) * 6)
    lines, failed = rc.apply_all(gaps, probe=_by_tracker, meta_set=ms)
    assert not failed
    assert lines[0].startswith("skill-gap-deferral-recheck --apply-all: 6 deferred gap(s) checked, "
                               "3 applied, 1 live, 1 unreadable, 1 title-check, 0 failed")
    kinds = {ln.split()[1]: ln.split()[0] for ln in lines[1:]}
    assert kinds == {"gap-void": "APPLIED", "gap-done": "APPLIED", "gap-live": "LIVE",
                     "gap-title": "TITLE-CHECK", "gap-blind": "UNREADABLE", "gap-bare": "APPLIED"}
    # Status then description for each applied gap, at its own index; nothing else written.
    assert [c[:2] for c in ms.calls[0::2]] == [("gaps[0].status", "registered"),
                                               ("gaps[1].status", "satisfied-by-extension"),
                                               ("gaps[5].status", "registered")]
    assert [c[0] for c in ms.calls[1::2]] == ["gaps[0].description", "gaps[1].description",
                                              "gaps[5].description"]
    title = [ln for ln in lines if ln.startswith("TITLE-CHECK")][0]
    assert 'row_title="Some agent goal"' in title and 'resolution_note="ship the extension"' in title


def test_apply_all_reports_a_failed_write_and_a_duplicate_id():
    gaps = [_gap(id="gap-x", resolution_tracked_by="g-1"),
            _gap(id="gap-dup", resolution_tracked_by="g-1"), _gap(id="gap-dup", resolution_tracked_by="g-1")]
    ms = _MetaSet(rcs=(1,))
    lines, failed = rc.apply_all(gaps, probe=_by_tracker, meta_set=ms)
    assert failed
    assert lines[1].startswith("FAILED gap-x void -> registered") and "status write failed" in lines[1]
    assert lines[2].startswith("UNREADABLE gap-dup") and "appears 2 times" in lines[2]
    assert len(ms.calls) == 1  # no description note after a failed status write


def test_apply_all_writes_against_the_store_as_it_is_at_the_write():
    """The probes take time. A gap that moved is written at its new index with its new description;
    one that changed status or tracker, or is gone, is not written; an unreadable store writes nothing."""
    first = [_gap(id="gap-a", resolution_tracked_by="g-1"), _gap(id="gap-b", resolution_tracked_by="g-2")]
    moved = [{"id": "gap-new", "status": "registered"}, first[0], dict(first[1], description="edited since")]
    ms = _MetaSet(rcs=(0,) * 4)
    lines, failed = rc.apply_all(first, probe=_by_tracker, meta_set=ms, reload=lambda: moved)
    assert not failed and "2 applied" in lines[0]
    assert [c[0] for c in ms.calls] == ["gaps[1].status", "gaps[1].description",
                                        "gaps[2].status", "gaps[2].description"]
    assert ms.calls[3][1].startswith("edited since [")
    for changed in ([dict(first[0], status="registered")], [dict(first[0], resolution_tracked_by="g-9")], []):
        ms = _MetaSet(rcs=())
        lines, failed = rc.apply_all(first[:1], probe=_by_tracker, meta_set=ms, reload=lambda: changed)
        assert failed and ms.calls == [], changed
        assert lines[1].startswith("FAILED gap-a") and "changed while this ran" in lines[1]

    def boom():
        raise OSError("sync in progress")
    lines, failed = rc.apply_all(first[:1], probe=_by_tracker, meta_set=ms, reload=boom)
    assert failed and ms.calls == [] and "unreadable before the write: sync in progress" in lines[1]


def test_apply_writes_against_the_store_as_it_is_after_its_probe(monkeypatch, capsys):
    """One gap, one probe, the same window as --apply-all's: a gap inserted above it moves its index."""
    first = [_gap(id="gap-a", resolution_tracked_by="g-1")]
    moved = [{"id": "gap-new", "status": "registered"}, dict(first[0], description="edited since")]
    stores = [first, moved]
    writes = []
    monkeypatch.setattr(rc, "load_gaps", lambda: stores.pop(0))
    monkeypatch.setattr(rc, "_run", _fake_run(writes))
    assert rc.main(["--apply", "gap-a"]) == 0
    assert [w[0] for w in writes] == ["gaps[1].status", "gaps[1].description"]
    assert writes[1][1].startswith("edited since [")
    capsys.readouterr()


def test_main_apply_all_reads_the_store_again_before_each_write(monkeypatch, capsys):
    reads = []

    def load():
        reads.append(1)
        return _store()
    monkeypatch.setattr(rc, "load_gaps", load)
    monkeypatch.setattr(rc, "_run", _fake_run([]))
    assert rc.main(["--apply-all"]) == 0
    assert len(reads) == 1 + 3, "one read to check, one before each of the three writes"
    capsys.readouterr()


def _fake_run(writes, meta_rc=0):
    def run(script, *args, env=None):
        if script == "aspirations-query.sh":
            rows = _by_tracker(args[2], env and env.get("MIND_AGENT"))
            return subprocess.CompletedProcess([], 0 if rows is not None else 3,
                                               json.dumps(rows), "")
        assert script == "meta-set.sh", script
        writes.append(args[1:3])
        return subprocess.CompletedProcess([], meta_rc, "", "boom")
    return run


def test_main_apply_all_runs_through_the_wrappers(monkeypatch, capsys):
    writes = []
    monkeypatch.setattr(rc, "load_gaps", _store)
    monkeypatch.setattr(rc, "_run", _fake_run(writes))
    assert rc.main(["--apply-all"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert "3 applied" in out[0] and len(out) == 7
    assert ("gaps[0].status", "registered") in writes and len(writes) == 6
    monkeypatch.setattr(rc, "_run", _fake_run([], meta_rc=1))
    assert rc.main(["--apply-all"]) == 1


def test_main_apply_all_exits_2_on_an_unreadable_store(monkeypatch, capsys):
    def boom():
        raise OSError("no such file")
    monkeypatch.setattr(rc, "load_gaps", boom)
    monkeypatch.setattr(rc, "_run", lambda *a, **k: pytest.fail("nothing may run"))
    assert rc.main(["--apply-all"]) == 2
    assert "gap store unreadable" in capsys.readouterr().out


def test_apply_all_takes_no_single_gap_flags():
    for extra in (["--gap", "gap-9"], ["--apply", "gap-9"], ["--title-confirmed"]):
        with pytest.raises(SystemExit) as e:
            rc.main(["--apply-all", *extra])
        assert e.value.code == 2
