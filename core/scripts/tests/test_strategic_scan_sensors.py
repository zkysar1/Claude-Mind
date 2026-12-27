"""Tests for strategic-scan-sensors.py (strategic-scan Phase S1 sensor selection)."""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from _bash_helpers import BASH

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core" / "scripts" / "strategic-scan-sensors.py"
WRAPPER = ROOT / "core" / "scripts" / "strategic-scan-sensors.sh"
SKILL = ROOT / ".claude" / "skills" / "aspirations-strategic-scan" / "SKILL.md"

spec = importlib.util.spec_from_file_location("strategic_scan_sensors", SCRIPT)
sss = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sss)


def goal(gid, count=3, last="2026-12-01T00:00:00", recurring=True, shelved=None, title=None):
    out = {"id": gid, "title": title or f"sensor {gid}", "recurring": recurring}
    if count is not None:
        out["achievedCount"] = count
    if last is not None:
        out["lastAchievedAt"] = last
    if shelved is not None:
        out["last_shelved_at"] = shelved
    return out


def compact(*goals_by_asp):
    return [{"id": f"asp-{i}", "goals": list(goals)} for i, goals in enumerate(goals_by_asp, 1)]


def ids(result):
    return [g["id"] for g in result["selected"]]


def test_keeps_only_recurring_goals_achieved_twice():
    data = compact([goal("a", count=2), goal("b", count=1), goal("c", count=None),
                    goal("d", recurring=False), goal("e", count=5)])
    result = sss.select(data)
    assert sorted(ids(result)) == ["a", "e"]
    assert result["recurring_total"] == 4
    assert result["eligible"] == 2
    assert result["warn"] is None


def test_ranks_newest_genuine_achievement_first_and_caps():
    goals = [goal(f"g{i}", last=f"2026-12-{i:02d}T00:00:00") for i in range(1, 13)]
    result = sss.select(compact(goals), cap=10)
    assert ids(result) == [f"g{i}" for i in range(12, 2, -1)]
    assert result["not_selected"] == 2


def test_shelve_stamp_ranks_after_every_genuine_stamp():
    data = compact([goal("shelved", last="2026-12-10T00:00:00", shelved="2026-12-10T00:00:00"),
                    goal("old", last="2026-11-01T00:00:00"),
                    goal("new", last="2026-12-05T00:00:00")])
    result = sss.select(data)
    assert ids(result) == ["new", "old", "shelved"]
    assert result["selected"][-1]["shelve_stamp"] is True
    assert result["ranked_last"] == 1


def test_an_older_shelve_that_differs_from_last_achieved_is_a_genuine_stamp():
    data = compact([goal("x", last="2026-12-10T00:00:00", shelved="2026-12-01T00:00:00"),
                    goal("y", last="2026-12-05T00:00:00")])
    assert ids(sss.select(data)) == ["x", "y"]


def test_missing_or_unreadable_stamp_ranks_last_in_compact_order():
    data = compact([goal("none", last=None), goal("bad", last="not a date"),
                    goal("dated", last="2026-01-01T00:00:00")])
    assert ids(sss.select(data)) == ["dated", "none", "bad"]


def test_mixed_stamp_forms_compare_as_utc():
    data = compact([goal("naive", last="2026-12-01T10:00:00"),
                    goal("zulu", last="2026-12-01T11:00:00Z"),
                    goal("offset", last="2026-12-01T12:30:00+02:00")])
    assert ids(sss.select(data)) == ["zulu", "offset", "naive"]


def test_ties_keep_compact_order_across_aspirations():
    same = "2026-12-01T00:00:00"
    data = compact([goal("first", last=same)], [goal("second", last=same)])
    result = sss.select(data)
    assert ids(result) == ["first", "second"]
    assert [g["aspiration"] for g in result["selected"]] == ["asp-1", "asp-2"]


def test_zero_kept_prints_the_guard_with_the_recurring_total():
    data = compact([goal("a", count=None), goal("b", count=None)])
    result = sss.select(data)
    assert result["selected"] == []
    assert result["warn"].startswith(">> WARN strategic-scan S1: 0 sensors from 2 recurring goals")
    assert "g-115-3246" in result["warn"]


def test_bad_achieved_count_values_are_not_counted():
    data = compact([goal("bool", count=True), goal("text", count="many"), goal("str3", count="3")])
    assert ids(sss.select(data)) == ["str3"]


def test_dict_shaped_compact_and_junk_rows_are_tolerated():
    data = {"aspirations": [{"id": "asp-9", "goals": [goal("ok"), "junk", None]}, "junk"]}
    assert ids(sss.select(data)) == ["ok"]
    assert sss.select("nonsense")["recurring_total"] == 0


def test_cli_json_and_text(tmp_path):
    path = tmp_path / "compact.json"
    path.write_text(json.dumps(compact([goal("a", last="2026-12-02T00:00:00"),
                                        goal("b", last="2026-12-03T00:00:00",
                                             shelved="2026-12-03T00:00:00")])))
    out = subprocess.run([sys.executable, str(SCRIPT), "--compact", str(path), "--json"],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    payload = json.loads(out.stdout)
    assert [g["id"] for g in payload["selected"]] == ["a", "b"]
    assert payload["compact"] == str(path)
    text = subprocess.run([sys.executable, str(SCRIPT), "--compact", str(path)],
                          capture_output=True, text=True, timeout=60)
    assert text.returncode == 0
    assert "shelve stamp, ranked last" in text.stdout
    assert "S1 sensors: 2 selected of 2" in text.stdout


def test_cli_unreadable_compact_exits_2(tmp_path):
    missing = tmp_path / "nope.json"
    out = subprocess.run([sys.executable, str(SCRIPT), "--compact", str(missing)],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 2
    assert "compact not found" in out.stderr
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    out = subprocess.run([sys.executable, str(SCRIPT), "--compact", str(bad)],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 2
    assert "compact unreadable" in out.stderr


def test_wrapper_execs_the_script():
    assert os.access(WRAPPER, os.X_OK)
    body = WRAPPER.read_text(encoding="utf-8")
    assert 'strategic-scan-sensors.py" "$@"' in body
    assert subprocess.run([BASH, "-n", WRAPPER.as_posix()], capture_output=True, timeout=30).returncode == 0


def test_skill_s1_calls_the_script_and_keeps_the_trend_reading():
    s1 = SKILL.read_text(encoding="utf-8").split("## Phase S1")[1].split("## Phase S2")[0]
    assert "strategic-scan-sensors.sh --json" in s1
    assert "result.warn" in s1
    assert "rg.parent_asp_id" not in s1
    for kept in ("experience-read.sh --goal", "S1a", "S1b", "S1c", "g-115-3215"):
        assert kept in s1, kept


# --- --fleet census () ---------------------------------------------

def rec(gid, n, day, agent="x"):
    return {"id": f"exp-{gid}-{agent}-{n}", "goal_id": gid, "created": f"2026-08-{day:02d}T00:00:00",
            "summary": f"{agent} run {n}", "content_path": f"agents/{agent}/experience/{n}.md"}


def fake_run(stores, calls=None):
    """stores: {agent: {goal: [records]} | Exception-text str (rc 1) | 'junk' (non-JSON)}."""
    def run(cmd, env):
        agent, goal_id = env["MIND_AGENT"], cmd[-1]
        assert cmd[-2] == "--goal" and "experience-read.sh" in " ".join(cmd)
        if calls is not None:
            calls.append((agent, goal_id))
        store = stores.get(agent, {})
        if store == "junk":
            return 0, "not json", ""
        if isinstance(store, str):
            return 1, "", store
        return 0, json.dumps(store.get(goal_id, [])), ""
    return run


def census_of(stores, *sensor_ids, agent="alpha", entries=3):
    result = sss.select(compact([goal(s) for s in sensor_ids]))
    ok = sss.add_fleet(result, agent, sorted(stores), fake_run(stores), entries)
    return ok, result, {s["id"]: s for s in result["selected"]}


def test_fleet_counts_mine_against_every_store_and_reports_newest_stamps():
    stores = {"alpha": {"s": [rec("s", i, 1 + i, "alpha") for i in range(1, 8)]},
              "bravo": {"s": [rec("s", i, 1 + i, "bravo") for i in range(1, 16)]},
              "zeta": {"s": [rec("s", i, 1 + i, "zeta") for i in range(1, 9)]}}
    ok, result, rows = census_of(stores, "s")
    row = rows["s"]
    assert ok and (row["mine"], row["fleet"]) == (7, 30)
    assert row["holders"] == {"alpha": 7, "bravo": 15, "zeta": 8}
    assert row["newest_local"] == "2026-08-08T00:00:00"
    assert row["newest_fleet"] == "2026-08-16T00:00:00"
    assert row["lag_days"] == 8.0
    assert row["dropped"] is None and result["dropped"] == [] and result["degraded"] is False


def test_zero_local_with_records_elsewhere_is_kept_and_named():
    stores = {"alpha": {}, "bravo": {"s": [rec("s", i, i, "bravo") for i in range(1, 13)]}}
    _, result, rows = census_of(stores, "s")
    assert (rows["s"]["mine"], rows["s"]["fleet"]) == (0, 12)
    assert rows["s"]["dropped"] is None
    assert rows["s"]["newest_local"] is None and rows["s"]["lag_days"] is None
    assert result["mine_lt_2"] == ["s"]


def test_one_record_fleet_wide_is_dropped():
    stores = {"alpha": {"thin": [rec("thin", 1, 3, "alpha")]}, "bravo": {}}
    _, result, rows = census_of(stores, "thin")
    assert rows["thin"]["fleet"] == 1 and rows["thin"]["dropped"] == "fleet<2"
    assert result["dropped"] == ["thin"]


def test_entries_are_the_newest_across_stores():
    stores = {"alpha": {"s": [rec("s", 1, 2, "alpha"), rec("s", 2, 9, "alpha")]},
              "bravo": {"s": [rec("s", 1, 12, "bravo"), rec("s", 2, 5, "bravo"),
                              {"id": "exp-s-undated", "summary": "no stamp"}]},
              "echo": {"s": [{"id": "exp-s-old", "created_at": "2026-08-11T00:00:00", "summary": "old key"}]}}
    _, _, rows = census_of(stores, "s", entries=3)
    got = [(e["agent"], e["id"], e["created"]) for e in rows["s"]["entries"]]
    assert got == [("bravo", "exp-s-bravo-1", "2026-08-12T00:00:00"),
                   ("echo", "exp-s-old", "2026-08-11T00:00:00"),
                   ("alpha", "exp-s-alpha-2", "2026-08-09T00:00:00")]
    assert set(rows["s"]["entries"][0]) == {"id", "agent", "created", "summary", "content_path",
                                            "verbatim_anchors"}


def test_a_record_held_by_two_stores_counts_once():
    shared = rec("s", 1, 4, "alpha")
    stores = {"alpha": {"s": [shared, rec("s", 2, 5, "alpha")]}, "bravo": {"s": [shared]}}
    _, _, rows = census_of(stores, "s")
    assert (rows["s"]["mine"], rows["s"]["fleet"]) == (2, 2)
    assert rows["s"]["holders"] == {"alpha": 2, "bravo": 1}


def test_one_unreadable_store_degrades_and_keeps_the_rest():
    stores = {"alpha": {"s": [rec("s", 1, 1, "alpha")]},
              "bravo": "daemon down",
              "charlie": "junk",
              "delta": {"s": [rec("s", 1, 2, "delta")]}}
    ok, result, rows = census_of(stores, "s")
    assert ok and result["degraded"] is True
    assert (rows["s"]["mine"], rows["s"]["fleet"]) == (1, 2)
    assert "bravo" not in rows["s"]["holders"]
    errs = {e["agent"]: e["error"] for e in result["read_errors"]}
    assert errs["bravo"].startswith("experience-read.sh rc=1") and "daemon down" in errs["bravo"]
    assert errs["charlie"] == "experience-read.sh output is not JSON"


def test_unreadable_own_store_is_null_mine_not_zero():
    stores = {"alpha": "down", "bravo": {"s": [rec("s", 1, 1, "bravo"), rec("s", 2, 2, "bravo")]}}
    _, result, rows = census_of(stores, "s")
    assert rows["s"]["mine"] is None and rows["s"]["fleet"] == 2
    assert result["mine_lt_2"] == []


def test_every_store_unreadable_is_not_a_census():
    stores = {"alpha": "down", "bravo": "down"}
    ok, result, _ = census_of(stores, "s", "t")
    assert ok is False and len(result["read_errors"]) == 4


def test_cli_fleet_reads_each_store_as_its_agent_and_exits_2_when_none_reads(tmp_path, capsys):
    path = tmp_path / "compact.json"
    path.write_text(json.dumps(compact([goal("s"), goal("t", last="2026-11-01T00:00:00")])))
    calls = []
    stores = {"alpha": {"s": [rec("s", 1, 1, "alpha")]},
              "bravo": {"s": [rec("s", 1, 2, "bravo")], "t": [rec("t", 1, 3, "bravo")]}}
    rc = sss.main(["--compact", str(path), "--json", "--fleet", "--entries", "1", "--agent", "alpha"],
                  run=fake_run(stores, calls), roster=["alpha", "bravo"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert sorted(calls) == [("alpha", "s"), ("alpha", "t"), ("bravo", "s"), ("bravo", "t")]
    assert [len(s["entries"]) for s in payload["selected"]] == [1, 1]
    assert payload["dropped"] == ["t"] and payload["agent"] == "alpha"
    rc = sss.main(["--compact", str(path), "--fleet", "--agent", "alpha"],
                  run=fake_run({"alpha": "down", "bravo": "down"}), roster=["alpha", "bravo"])
    out = capsys.readouterr()
    assert rc == 2 and out.out == "" and "read no experience store" in out.err
    rc = sss.main(["--compact", str(path), "--fleet", "--agent", "alpha"],
                  run=fake_run(stores), roster=["alpha", "bravo"])
    text = capsys.readouterr().out
    assert rc == 0 and "mine/fleet 1/2" in text and "DROPPED fleet<2" in text


def test_cli_fleet_needs_an_agent_and_entries_needs_fleet(tmp_path):
    path = tmp_path / "compact.json"
    path.write_text(json.dumps(compact([goal("s")])))
    env = {k: v for k, v in os.environ.items() if k != "MIND_AGENT"}
    out = subprocess.run([sys.executable, str(SCRIPT), "--compact", str(path), "--fleet"],
                         capture_output=True, text=True, timeout=60, env=env)
    assert out.returncode == 2 and "--fleet needs --agent" in out.stderr
    out = subprocess.run([sys.executable, str(SCRIPT), "--compact", str(path), "--entries", "3"],
                         capture_output=True, text=True, timeout=60, env=env)
    assert out.returncode == 2 and "--entries needs --fleet" in out.stderr


def test_skill_s1_reads_the_fleet_census_not_one_local_store():
    s1 = SKILL.read_text(encoding="utf-8").split("## Phase S1")[1].split("## Phase S2")[0]
    assert "strategic-scan-sensors.sh --json --fleet --entries 3" in s1
    assert "Bash: experience-read.sh --goal {rg.id}" not in s1
    assert "len(entries) < 2" not in s1
    for field in ("rg.entries", "result.mine_lt_2", "result.dropped", "result.read_errors"):
        assert field in s1, field


def test_skill_s1_keeps_the_owned_line_and_its_history_loads_on_demand():
    """Item 442: S1's owned-finding history moved word for word to an on-demand file.
    The skill keeps the decision (owned, file nothing, re-measure) and names the file;
    the file keeps the release that stops the marker suppressing forever."""
    s1 = SKILL.read_text(encoding="utf-8").split("## Phase S1")[1].split("## Phase S2")[0]
    assert "ALREADY OWNED (open owner g-115-3215" in s1
    assert "file nothing about the gate or the selection" in s1
    assert "core/config/strategic-scan-owned-signals.md § S1" in s1
    assert "OPEN OWNERS" not in s1 and "KNOWN-INERT" not in s1
    owned = (ROOT / "core" / "config" / "strategic-scan-owned-signals.md").read_text(encoding="utf-8")
    hist = owned[owned.index("## § S1"):owned.index("## § S2a")]
    for kept in ("OPEN OWNERS (re-verify before acting): **g-115-3215**",
                 "RE-MEASURE, do not inherit", "Do NOT file a goal\n# about the gate itself."):
        assert kept in hist, kept


# --- --coverage: S3b's coverage read rides S1's call (LLM-reduction item 490) -------

COVERAGE = {"self_priorities": ["Ship the thing", "Learn"], "covered_by": {"Learn": "world:asp-1"},
            "uncovered_priorities": ["Ship the thing"], "uncovered_count": 1,
            "active_aspiration_count": 1, "active_titles": {"world:asp-1": "Learn more"}}


def coverage_run(reply, calls=None, stores=None):
    """reply: (rc, stdout, stderr) for work-alignment.sh coverage, or an exception to raise.
    stores: experience-read replies, as fake_run takes them (for --fleet)."""
    fleet = fake_run(stores or {})

    def run(cmd, env):
        if "work-alignment.sh" not in " ".join(cmd):
            return fleet(cmd, env)
        assert cmd[-1] == "coverage"
        if calls is not None:
            calls.append(env.get("MIND_AGENT"))
        if isinstance(reply, Exception):
            raise reply
        return reply
    return run


def scan_json(tmp_path, capsys, run, *extra):
    path = tmp_path / "compact.json"
    path.write_text(json.dumps(compact([goal("s")])))
    rc = sss.main(["--compact", str(path), "--json", *extra], run=run, roster=["alpha"])
    out = capsys.readouterr()
    return rc, (json.loads(out.out) if out.out else None), out


def test_coverage_carries_the_read_whole_and_leaves_every_other_key(tmp_path, capsys):
    calls = []
    rc, plain, _ = scan_json(tmp_path, capsys, coverage_run((0, "", ""), calls))
    assert rc == 0 and calls == [] and "s3b_coverage" not in plain  # no flag: no read, no key
    rc, payload, _ = scan_json(tmp_path, capsys, coverage_run((0, json.dumps(COVERAGE), ""), calls),
                               "--coverage", "--agent", "alpha")
    assert rc == 0 and calls == ["alpha"]
    assert payload.pop("s3b_coverage") == COVERAGE and payload.pop("s3b_coverage_rc") == 0
    assert payload == plain


@pytest.mark.parametrize("reply,why", [
    ((2, json.dumps({"error": "self.md unreadable at x: gone"}), ""), "rc=2: self.md unreadable at x: gone"),
    ((1, "", "Traceback\nKeyError: boom"), "rc=1: KeyError: boom"),
    ((0, "not json", ""), "output is not the coverage object"),
    ((0, json.dumps({"error": "half"}), ""), "output is not the coverage object"),
    ((0, "[]", ""), "output is not the coverage object"),
    (subprocess.TimeoutExpired("work-alignment.sh", 120), "could not run: TimeoutExpired"),
    (OSError("no bash"), "could not run: OSError: no bash"),
])
def test_an_unread_coverage_is_an_error_never_an_empty_list_and_the_exit_code_holds(
        tmp_path, capsys, reply, why):
    rc, plain, _ = scan_json(tmp_path, capsys, coverage_run((0, "", "")))
    rc, payload, _ = scan_json(tmp_path, capsys, coverage_run(reply), "--coverage")
    assert rc == 0
    cov = payload.pop("s3b_coverage")
    assert set(cov) == {"error"} and cov["error"].startswith("coverage: not read (" + why), cov
    assert payload.pop("s3b_coverage_rc") == (reply[0] if isinstance(reply, tuple) else None)
    assert payload == plain


def test_coverage_rides_the_fleet_call_and_is_not_read_on_its_exit_2_paths(tmp_path, capsys):
    calls = []
    stores = {"alpha": {"s": [rec("s", 1, 1, "alpha"), rec("s", 2, 2, "alpha")]}}
    run = coverage_run((0, json.dumps(COVERAGE), ""), calls, stores)
    rc, payload, _ = scan_json(tmp_path, capsys, run, "--fleet", "--agent", "alpha", "--coverage")
    assert rc == 0 and payload["selected"][0]["fleet"] == 2 and payload["s3b_coverage"] == COVERAGE
    rc, payload, out = scan_json(tmp_path, capsys, coverage_run((0, json.dumps(COVERAGE), ""), calls,
                                                                {"alpha": "down"}),
                                 "--fleet", "--agent", "alpha", "--coverage")
    assert rc == 2 and payload is None and "read no experience store" in out.err
    rc = sss.main(["--compact", str(tmp_path / "nope.json"), "--json", "--coverage"],
                  run=coverage_run((0, json.dumps(COVERAGE), ""), calls))
    out = capsys.readouterr()
    assert rc == 2 and out.out == "" and "compact not found" in out.err
    assert calls == ["alpha"]


def test_coverage_needs_json(tmp_path):
    path = tmp_path / "compact.json"
    path.write_text(json.dumps(compact([goal("s")])))
    out = subprocess.run([sys.executable, str(SCRIPT), "--compact", str(path), "--coverage"],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 2 and out.stdout == "" and "--coverage needs --json" in out.stderr


def test_skill_s3b_reads_s1s_coverage_and_keeps_its_own_call_as_the_fallback():
    skill = SKILL.read_text(encoding="utf-8")
    s1 = skill.split("## Phase S1")[1].split("## Phase S2")[0]
    assert "Bash: bash core/scripts/strategic-scan-sensors.sh --json --fleet --entries 3 --coverage" in s1
    s3b = skill[skill.index("# S3b: Self priority coverage"):skill.index("## Phase S4")]
    assert "result.s3b_coverage" in s3b and "its error, or no such key" in s3b
    assert "\nBash: work-alignment.sh coverage   # rc 2: read self.md, match by hand" in s3b
