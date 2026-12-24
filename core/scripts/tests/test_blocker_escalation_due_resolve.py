"""Tests for blocker-escalation-due.py --resolve (aspirations-precheck Phase 0.5b, item 367).

Every runner is injected: the probe, the slot read/write, the goal store and the
diary markers are monkeypatched, so nothing touches working memory, a daemon or
infra-health.yaml.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "blocker-escalation-due.py"
SKILL = (SCRIPT.parent.parent.parent / ".claude" / "skills" / "aspirations-precheck"
         / "SKILL.md")
spec = importlib.util.spec_from_file_location("blocker_escalation_due_resolve", SCRIPT)
bed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bed)

NOW = dt.datetime(2026, 12, 18, 12, 0, 0)
NOW_S = "2026-12-18T12:00:00"


def ago(hours):
    return (NOW - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S")


def create_blocker_record(bid="infra-x-2026-12-18", ug="g-9-01", hours=1):
    """The shape create-blocker.py writes: no `component`, no `detected_session`."""
    return {"blocker_id": bid, "id": bid, "detected_at": ago(hours), "created_at": ago(hours),
            "type": "infrastructure", "affected_skills": ["/some-skill"],
            "affected_goals": ["g-1-01"], "unblocking_goal": ug,
            "failure_reason": "service down", "resolution": None}


def streak_record(component="svc", hours=1):
    return {"blocker_id": f"streak-{component}", "reason": "Streak alert: 3 failures",
            "affected_categories": [], "affected_skills": [], "detected_session": 7,
            "detected_at": ago(hours), "resolution": None, "source": "infra-health.streak-alert"}


def resolve(blockers, statuses=None, probe=None, expiry=24):
    return bed.resolve_blockers(blockers, statuses or {}, probe, expiry, NOW)


# ---- resolve_blockers -------------------------------------------------------

def test_completed_unblocking_goal_resolves_without_probing():
    calls = []
    rs = resolve([create_blocker_record(ug="g-9-01")], {"g-9-01": "completed"},
                 probe=lambda c: calls.append(c) or {"status": "failed"})
    assert [r["blocker_id"] for r in rs["resolved"]] == ["infra-x-2026-12-18"]
    assert rs["resolved"][0]["resolution"].startswith("unblocking_goal_completed: g-9-01")
    assert calls == []


def test_non_completed_terminal_goal_does_not_resolve():
    # "completed" only: a skipped or superseded unblock goal fixed nothing
    rs = resolve([create_blocker_record(ug="g-9-01")], {"g-9-01": "skipped"})
    assert rs["resolved"] == [] and rs["no_component"][0]["unblocking_goal_status"] == "skipped"


def test_create_blocker_record_lands_in_no_component_and_is_never_probed():
    calls = []
    rs = resolve([create_blocker_record()], probe=lambda c: calls.append(c) or {"status": "ok"})
    assert rs["resolved"] == [] and calls == []
    row = rs["no_component"][0]
    assert row["blocker_id"] == "infra-x-2026-12-18"
    assert row["reason"] == "service down" and row["unblocking_goal"] == "g-9-01"


def test_streak_id_yields_its_component_and_ok_resolves():
    calls = []
    rs = resolve([streak_record("svc")], probe=lambda c: calls.append(c) or {"status": "ok"})
    assert calls == ["svc"]
    assert rs["resolved"][0]["resolution"].startswith("probe_ok: infra-health.sh check svc")


def test_explicit_component_field_wins():
    calls = []
    b = dict(create_blocker_record(), component="db")
    resolve([b], probe=lambda c: calls.append(c) or {"status": "failed"})
    assert calls == ["db"]


@pytest.mark.parametrize("status", ["failed", "provisionable", "no_credentials", "no_target",
                                    "probe_error"])
def test_any_other_probe_status_stays_open_with_the_data_the_model_needs(status):
    rs = resolve([dict(streak_record("svc"), unblocking_goal="g-2-02")], {"g-2-02": "pending"},
                 probe=lambda c: {"status": status, "error": "boom"})
    assert rs["resolved"] == []
    row = rs["needs_probe"][0]
    assert row["blocker_id"] == "streak-svc" and row["component"] == "svc"
    assert row["status"] == status and row["probe"] == {"error": "boom"}
    assert row["unblocking_goal"] == "g-2-02" and row["unblocking_goal_status"] == "pending"
    assert row["reason"] == "Streak alert: 3 failures"


def test_no_probe_expires_on_hours_not_sessions():
    young = streak_record("a", hours=5)
    old = streak_record("b", hours=30)
    rs = resolve([young, old], probe=lambda c: {"status": "no_probe"}, expiry=24)
    assert [r["blocker_id"] for r in rs["resolved"]] == ["streak-b"]
    assert "cleared after 24h expiry (fail-open)" in rs["resolved"][0]["resolution"]
    assert rs["no_probe_waiting"][0]["blocker_id"] == "streak-a"
    assert rs["no_probe_waiting"][0]["hours_to_expiry"] == 19.0


def test_no_probe_without_a_stamp_never_expires():
    b = dict(streak_record("a"), detected_at=None)
    rs = resolve([b], probe=lambda c: {"status": "no_probe"})
    assert rs["resolved"] == [] and rs["no_probe_waiting"][0]["hours_to_expiry"] is None


def test_a_blocker_with_nothing_to_probe_expires_too():
    """create-blocker.py writes no component, so its blockers can only wait for their unblocking
    goal. If that goal never completes, the expiry is what lets the blocked goals try again."""
    rs = resolve([create_blocker_record("young", hours=5), create_blocker_record("old", hours=30)],
                 {"g-9-01": "pending"}, probe=lambda c: pytest.fail("a guessed name was probed"))
    assert [r["blocker_id"] for r in rs["resolved"]] == ["old"]
    assert rs["resolved"][0]["resolution"].startswith("no_component: cleared after 24h expiry")
    assert [(r["blocker_id"], r["hours_to_expiry"]) for r in rs["no_component"]] == [("young", 19.0)]


def test_a_blocker_without_an_id_is_listed_and_never_resolved():
    """A resolution is written back by id: two id-less blockers would share one."""
    blockers = [dict(create_blocker_record(ug="g-1"), blocker_id=None, id=None),
                dict(streak_record("svc", hours=99), blocker_id=None)]
    rs = resolve(blockers, {"g-1": "completed"}, probe=lambda c: {"status": "ok"})
    assert rs["resolved"] == [] and len(rs["no_id"]) == 2
    assert "NO ID" in bed.render_resolve(dict(rs, applied=True, written=None))


def test_dry_run_probes_nothing():
    rs = resolve([streak_record("svc")], probe=None)
    assert rs["needs_probe"][0]["status"] == "not_probed" and rs["resolved"] == []


def test_resolved_and_legacy_shapes():
    legacy = {"id": "legacy-1", "created_at": ago(2), "unblocking_goal": "g-3-01",
              "resolution": None}
    done = dict(streak_record("z"), resolution="fixed earlier")
    rs = resolve([legacy, done], {"g-3-01": "completed"},
                 probe=lambda c: pytest.fail("a resolved blocker was probed"))
    assert [r["blocker_id"] for r in rs["resolved"]] == ["legacy-1"]


def test_blocker_component_never_guesses():
    assert bed.blocker_component({"blocker_id": "streak-"}) is None
    assert bed.blocker_component({"blocker_id": "infra-svc-2026"}) is None
    assert bed.blocker_component({"id": "streak-legacy"}) == "legacy"


# ---- run_probe ---------------------------------------------------------------

def test_run_probe_parses_the_wrapper_json(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, 'noise\n{"status": "ok", "component": "svc"}\n',
                                           "")

    monkeypatch.setattr(bed.subprocess, "run", fake_run)
    assert bed.run_probe("svc")["status"] == "ok"
    assert seen["cmd"][-3].endswith("infra-health.sh") and seen["cmd"][-2:] == ["check", "svc"]


def test_run_probe_failure_to_answer_is_probe_error(monkeypatch):
    monkeypatch.setattr(bed.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "daemon down"))
    res = bed.run_probe("svc")
    assert res["status"] == "probe_error" and "daemon down" in res["error"]

    def timeout(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(bed.subprocess, "run", timeout)
    assert bed.run_probe("svc")["status"] == "probe_error"


# ---- read_goal_statuses ------------------------------------------------------

class FakeRt:
    def __init__(self, live, archive=None, fail=()):
        self.live, self.archive, self.fail = live, archive or {}, set(fail)

    def aspirations_read(self, source="world", active=False, archive=False):
        # the store answers 400 missing_flag to a read that names no list
        if active == archive or (source, archive) in self.fail:
            raise RuntimeError("down")
        return json.dumps((self.archive if archive else self.live).get(source, []))


def test_goal_statuses_live_census_and_archive(monkeypatch):
    live = {"world": {"aspirations": [
        {"id": "asp-1", "goals": [{"id": "g-1", "status": "pending"}],
         "archived_census": {"evicted_ids": {"completed": ["g-2"]}}}]},
        "agent": [{"id": "asp-2", "goals": [{"id": "g-4", "status": "completed"}]}]}
    archive = {"world": [{"id": "asp-0", "goals": [{"id": "g-3", "status": "completed"},
                                                  {"id": "g-1", "status": "completed"}]}]}
    monkeypatch.setitem(sys.modules, "_rt", FakeRt(live, archive))
    got = bed.read_goal_statuses(["g-1", "g-2", "g-3", "g-4", "g-5"])
    # live wins over a stale archive copy; census and archive fill the rest
    assert got == {"g-1": "pending", "g-2": "completed", "g-3": "completed", "g-4": "completed"}


def test_goal_store_live_read_failure_raises(monkeypatch):
    monkeypatch.setitem(sys.modules, "_rt", FakeRt({}, fail={("agent", False)}))
    with pytest.raises(bed.StoreError):
        bed.read_goal_statuses(["g-1"])


def test_archive_read_failure_is_fail_open(monkeypatch):
    live = {"world": [{"id": "a", "goals": [{"id": "g-1", "status": "pending"}]}]}
    monkeypatch.setitem(sys.modules, "_rt", FakeRt(live, fail={("world", True)}))
    assert bed.read_goal_statuses(["g-1"]) == {"g-1": "pending"}


# ---- apply_resolutions -------------------------------------------------------

def test_apply_is_a_read_merge_write_on_resolution_only(monkeypatch):
    fresh = [create_blocker_record("b1"), create_blocker_record("b2"),
             dict(create_blocker_record("b3"), resolution="already")]
    written = []
    monkeypatch.setattr(bed, "read_slot", lambda slot: json.loads(json.dumps(fresh)))
    monkeypatch.setattr(bed, "write_slot", lambda b: written.append(b) or (True, ""))
    ok, n, err = bed.apply_resolutions([{"blocker_id": "b1", "resolution": "r1"},
                                        {"blocker_id": "b3", "resolution": "r3"}])
    assert ok and n == 1 and err is None
    got = {b["blocker_id"]: b for b in written[0]}
    assert got["b1"]["resolution"] == "r1"
    assert got["b2"]["resolution"] is None and got["b3"]["resolution"] == "already"
    assert {k: v for k, v in got["b2"].items()} == fresh[1]


def test_write_slot_uses_the_wm_set_wrapper(monkeypatch):
    seen = {}

    def fake_run(cmd, input=None, **kw):
        seen["cmd"], seen["input"] = cmd, input
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(bed.subprocess, "run", fake_run)
    assert bed.write_slot([{"blocker_id": "b1"}]) == (True, "")
    assert seen["cmd"][-2].endswith("wm-set.sh") and seen["cmd"][-1] == "known_blockers"
    assert json.loads(seen["input"]) == [{"blocker_id": "b1"}]


# ---- main --resolve ----------------------------------------------------------

@pytest.fixture
def harness(monkeypatch):
    h = {"slot": [], "log": [], "statuses": {}, "probe": {}, "markers": [], "writes": [],
         "write_ok": True, "slot_error": False, "store_error": False}

    def read_slot(slot):
        if h["slot_error"]:
            raise bed.SlotError(f"{slot} could not be read: daemon down")
        return json.loads(json.dumps(h["slot"] if slot == "known_blockers" else h["log"]))

    def read_goal_statuses(ids):
        if h["store_error"]:
            raise bed.StoreError("aspirations read (world) failed: down")
        return {i: h["statuses"][i] for i in ids if i in h["statuses"]}

    monkeypatch.setattr(bed, "read_slot", read_slot)
    monkeypatch.setattr(bed, "read_goal_statuses", read_goal_statuses)
    monkeypatch.setattr(bed, "run_probe", lambda c: h["probe"].get(c, {"status": "failed"}))
    monkeypatch.setattr(bed, "write_slot",
                        lambda b: h["writes"].append(b) or (h["write_ok"], "" if h["write_ok"]
                                                            else "wm-set failed"))
    monkeypatch.setattr(bed, "phase_marker",
                        lambda kind, note=None: h["markers"].append((kind, note)) or True)
    return h


def main_json(capsys, *extra):
    rc = bed.main(["--json", "--resolve", "--age-hours", "2", "--re-hours", "24",
                   "--expiry-hours", "24", "--now", NOW_S, *extra])
    out = capsys.readouterr()
    return rc, (json.loads(out.out) if out.out.strip() else None), out.err


def test_empty_slot_pays_one_call_and_writes_the_marker_pair(harness, capsys):
    rc, out, _ = main_json(capsys, "--apply")
    assert rc == 0 and out["due"] == [] and out["resolve"]["resolved"] == []
    assert [k for k, _ in harness["markers"]] == ["phase-start", "phase-end"]
    assert out["phase_end"] == "written" and harness["writes"] == []


def test_apply_resolves_writes_once_and_escalates_only_what_is_left(harness, capsys):
    harness["slot"] = [create_blocker_record("b-done", ug="g-1", hours=9),
                       create_blocker_record("b-open", ug="g-2", hours=9),
                       streak_record("svc", hours=9)]
    harness["statuses"] = {"g-1": "completed", "g-2": "pending"}
    harness["probe"] = {"svc": {"status": "ok"}}
    rc, out, _ = main_json(capsys, "--apply")
    assert rc == 0
    assert sorted(r["blocker_id"] for r in out["resolve"]["resolved"]) == ["b-done", "streak-svc"]
    assert len(harness["writes"]) == 1 and out["resolve"]["written"] == 2
    assert [d["blocker_id"] for d in out["due"]] == ["b-open"]
    # a due row is the caller's work: the end marker is left to it
    assert out["phase_end"] == "pending"
    assert [k for k, _ in harness["markers"]] == ["phase-start"]


def test_provisionable_row_leaves_the_end_marker_pending(harness, capsys):
    harness["slot"] = [streak_record("svc", hours=1)]
    harness["probe"] = {"svc": {"status": "provisionable"}}
    rc, out, _ = main_json(capsys, "--apply")
    assert rc == 0 and out["phase_end"] == "pending"
    assert out["resolve"]["needs_probe"][0]["status"] == "provisionable"


def test_unreadable_slot_exits_1_writes_nothing_and_pairs_the_markers(harness, capsys):
    harness["slot_error"] = True
    rc, out, err = main_json(capsys, "--apply")
    assert rc == 1 and out is None and "could not be read" in err
    assert harness["writes"] == []
    assert [k for k, _ in harness["markers"]] == ["phase-start", "phase-end"]
    assert harness["markers"][1][1].startswith("0.5b FAILED")


def test_unreadable_goal_store_exits_1_and_resolves_nothing(harness, capsys):
    harness["slot"] = [create_blocker_record(ug="g-1", hours=99)]   # past the expiry as well
    harness["store_error"] = True
    rc, out, err = main_json(capsys, "--apply")
    assert rc == 1 and "nothing resolved" in err
    assert out["resolve"]["resolved"] == [] and "failed" in out["resolve"]["error"]
    assert harness["writes"] == []


def test_unreadable_goal_store_still_escalates_the_aged_blockers(harness, capsys):
    harness["slot"] = [create_blocker_record("b-old", ug="g-1", hours=9)]
    harness["store_error"] = True
    rc, out, _ = main_json(capsys, "--apply")
    assert rc == 1 and [d["blocker_id"] for d in out["due"]] == ["b-old"]
    assert out["phase_end"] == "pending"   # the due row is the caller's work
    harness["slot"] = [create_blocker_record("b-new", ug="g-1", hours=1)]
    harness["markers"].clear()
    rc, out, _ = main_json(capsys, "--apply")
    assert rc == 1 and out["due"] == [] and out["phase_end"] == "written"
    assert harness["markers"][-1][1].startswith("0.5b FAILED")


def test_failed_write_exits_1_and_reports_what_did_not_land(harness, capsys):
    harness["slot"] = [create_blocker_record("b1", ug="g-1")]
    harness["statuses"] = {"g-1": "completed"}
    harness["write_ok"] = False
    rc, out, err = main_json(capsys, "--apply")
    assert rc == 1 and "did not land" in err
    assert out["resolve"]["written"] is False
    assert [r["blocker_id"] for r in out["resolve"]["resolved"]] == ["b1"]


def test_without_apply_nothing_is_probed_written_or_marked(harness, capsys):
    harness["slot"] = [streak_record("svc"), create_blocker_record(ug="g-1")]
    harness["statuses"] = {"g-1": "completed"}
    harness["probe"] = {"svc": {"status": "ok"}}
    rc, out, _ = main_json(capsys)
    assert rc == 0 and out["resolve"]["applied"] is False
    assert harness["writes"] == [] and harness["markers"] == []
    assert out["resolve"]["needs_probe"][0]["status"] == "not_probed"
    assert out["phase_end"] is None


def test_no_goal_store_read_when_no_blocker_names_an_unblocking_goal(harness, capsys):
    harness["store_error"] = True   # would fail if it were read
    harness["slot"] = [streak_record("svc")]
    rc, _, _ = main_json(capsys, "--apply")
    assert rc == 0


def test_usage_errors():
    with pytest.raises(SystemExit) as e:
        bed.main(["--apply"])
    assert e.value.code == 2
    with pytest.raises(SystemExit) as e:
        bed.main(["--resolve", "--record", "b1"])
    assert e.value.code == 2


def test_text_mode_renders_both_halves(harness, capsys):
    harness["slot"] = [streak_record("svc", hours=9)]
    rc = bed.main(["--resolve", "--apply", "--age-hours", "2", "--now", NOW_S])
    text = capsys.readouterr().out
    assert rc == 0
    assert "▸ blocker resolution:" in text and "NEEDS PROBE streak-svc" in text
    assert "▸ blocker escalation:" in text and "phase_end: pending" in text


def test_cli_from_files_without_apply(tmp_path):
    bf, lf, gf = tmp_path / "b.json", tmp_path / "l.json", tmp_path / "g.json"
    bf.write_text(json.dumps([create_blocker_record("b1", ug="g-1", hours=9)]))
    lf.write_text("[]")
    gf.write_text(json.dumps({"g-1": "completed"}))
    p = subprocess.run([sys.executable, str(SCRIPT), "--json", "--resolve", "--blockers-json",
                        str(bf), "--log-json", str(lf), "--goals-json", str(gf),
                        "--age-hours", "2", "--now", NOW_S], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["resolve"]["resolved"][0]["blocker_id"] == "b1" and out["due"] == []


# ---- the SKILL wiring ----------------------------------------------------------

def test_skill_runs_the_resolve_call_and_keeps_recheck_as_fallback():
    text = SKILL.read_text(encoding="utf-8")
    body = text[text.index("## Phase 0.5b: Blocker Resolution Check"):
                text.index("## Phase 0.5b.1b:")]
    assert "Bash: bash core/scripts/blocker-escalation-due.sh --json --resolve --apply" in body
    assert "FALLBACK ONLY" in body
    # the hand-run loop and its two never-written fields are gone
    assert "detected_session" not in body and "wm-set.sh known_blockers" not in body
    assert "wm-read.sh known_blockers" not in body
    assert body.index("blocker-recheck.sh") < body.index("--resolve --apply")
