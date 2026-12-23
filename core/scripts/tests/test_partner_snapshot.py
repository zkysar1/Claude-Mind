"""Controls for core/scripts/partner-snapshot.sh (aspirations-precheck Phase 0-pre.0).

The phase used to load the whole team-state document into the model and have it
pick a partner and compute ages by hand, reading only `in_flight` -- the surface
coordination.md "in_flight Field" says is null on the ordinary worker-executed
goal. The script reads both claim surfaces and prints only the header lines.
Input is JSON on stdin; no Mind store is read or written.
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (needs the path insert above)

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "core" / "scripts" / "partner-snapshot.sh"
SKILL = REPO_ROOT / ".claude" / "skills" / "aspirations-precheck" / "SKILL.md"


def _ago(minutes):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return (now - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")


def _run(stdin, agent="echo"):
    env = dict(os.environ)
    env.pop("MIND_AGENT", None)
    env.pop("MIND_AGENT", None)
    if agent:
        env["MIND_AGENT"] = agent
    r = subprocess.run([BASH, str(SCRIPT)], input=stdin, capture_output=True,
                       text=True, timeout=30, cwd=REPO_ROOT, env=env)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip().splitlines(), r.stderr


def test_reducer_claim_line_and_title_cut():
    state = {"agent_status": {"alpha": {"in_flight": {
        "goal_id": "g-1-01", "title": "t" * 60, "phase": 4, "claimed_at": _ago(30)}}}}
    lines, _ = _run(json.dumps(state))
    assert lines == ["▸ Partner (alpha): in_flight g-1-01 '" + "t" * 40 + "' phase=4 (30m ago)"]


def test_body_claims_are_seen_when_in_flight_is_null():
    # the ordinary state since workers execute most units (coordination.md, measured 2026-08-16)
    state = {"agent_status": {"bravo": {"in_flight": None, "last_active": _ago(1),
             "in_flight_bodies": {
                 "s1": {"goal_id": "g-2-01", "title": "a", "phase": 4, "claimed_at": _ago(10)},
                 "s2": {"goal_id": "g-2-02", "title": "b", "phase": 5, "claimed_at": _ago(3)}}}}}
    lines, _ = _run(json.dumps(state))
    assert lines == ["▸ Partner (bravo): body in_flight g-2-01 'a' phase=4 (10m ago)",
                     "▸ Partner (bravo): body in_flight g-2-02 'b' phase=5 (3m ago)"]


def test_last_active_when_no_claim_and_self_is_skipped():
    state = {"agent_status": {"charlie": {"last_active": _ago(120)},
                              "echo": {"last_active": _ago(0)},
                              "delta": {}}}
    lines, _ = _run(json.dumps(state))
    assert lines == ["▸ Partner (charlie): no in_flight | last_active 120m ago"]


def test_mind_agent_names_self_when_ayoai_agent_is_unset():
    state = {"agent_status": {"echo": {"last_active": _ago(5)}}}
    env = dict(os.environ, MIND_AGENT="echo")
    env.pop("MIND_AGENT", None)
    r = subprocess.run([BASH, str(SCRIPT)], input=json.dumps(state), capture_output=True,
                       text=True, timeout=30, cwd=REPO_ROOT, env=env)
    assert r.returncode == 0 and r.stdout.strip() == ""


def test_backlog_line_only_when_count_is_positive():
    base = {"agent_status": {}}
    assert _run(json.dumps(dict(base, inbox_alert_backlog=None)))[0] == []
    assert _run(json.dumps(dict(base, inbox_alert_backlog={"count": 0})))[0] == []
    lines, _ = _run(json.dumps(dict(base, inbox_alert_backlog={
        "count": 2, "oldest_age_hours": 5, "oldest_goal_id": "g-7-01"})))
    assert lines == ["▸ inbox-alert-backlog=2 oldest=5h goal=g-7-01"]


def test_unparseable_or_non_object_input_is_named_on_stderr():
    for stdin in ("not json", "null", "[]", ""):
        lines, err = _run(stdin)
        assert lines == [], stdin
        assert "not a JSON object" in err, stdin


def test_skill_calls_the_script_instead_of_reading_the_document():
    text = SKILL.read_text(encoding="utf-8")
    body = text[text.index("## Phase 0-pre.0: Live Partner Snapshot"):
                text.index("## Phase 0-pre.0a:")]
    assert "team-state-read.sh --json | bash core/scripts/partner-snapshot.sh" in body
    assert "age_min" not in body and "bravo if MIND_AGENT=alpha" not in body


# --- --detail (fresh-eyes-review 2.6, fresh-eyes-program 2.3/2.5) ---------

REVIEW = REPO_ROOT / ".claude" / "skills" / "fresh-eyes-review" / "SKILL.md"
PROGRAM = REPO_ROOT / ".claude" / "skills" / "fresh-eyes-program" / "SKILL.md"


def _detail(stdin, *args, agent="echo"):
    env = dict(os.environ)
    env.pop("MIND_AGENT", None)
    env.pop("MIND_AGENT", None)
    if agent:
        env["MIND_AGENT"] = agent
    return subprocess.run([BASH, str(SCRIPT), "--detail", *args], input=stdin,
                          capture_output=True, text=True, timeout=30, cwd=REPO_ROOT,
                          env=env)


def test_detail_prints_focus_phase_counter_and_raw_last_active():
    la = _ago(120)
    state = {"agent_status": {
        "alpha": {"last_active": la, "current_focus": "asp-9: lane", "live_phase":
                  "phase-4-execute g-9-01", "session_goals_completed": 4},
        "echo": {"last_active": _ago(0), "current_focus": "mine"}}}
    r = _detail(json.dumps(state), "--completions", "0")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [
        "▸ Partner (alpha)", "  no in_flight", f"  last_active {la} (120m ago)",
        "  current_focus: asp-9: lane", "  live_phase: phase-4-execute g-9-01",
        "  session_goals_completed: 4"]


def test_detail_prints_a_zero_counter_as_zero():
    state = {"agent_status": {"alpha": {"last_active": _ago(1), "session_goals_completed": 0}}}
    r = _detail(json.dumps(state), "--completions", "0")
    assert r.returncode == 0, r.stderr
    assert "  session_goals_completed: 0" in r.stdout.splitlines()


def test_detail_missing_last_active_is_printed_not_judged():
    # check-team-state-before-silent.md: liveness-check.sh decides, not this script
    r = _detail(json.dumps({"agent_status": {"bravo": {"live_phase": "no-diary"}}}),
                "--completions", "0")
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert "  last_active (none)" in out and "  current_focus: (none)" in out
    for word in ("silent", "dormant", "dead", "inactive"):
        assert word not in out.lower()


def test_detail_shows_body_claims_when_in_flight_is_null():
    state = {"agent_status": {"bravo": {"in_flight": None, "last_active": _ago(1),
             "in_flight_bodies": {"s1": {"goal_id": "g-2-01", "title": "a",
                                         "phase": 4, "claimed_at": _ago(10)}}}}}
    r = _detail(json.dumps(state), "--completions", "0")
    assert r.stdout.splitlines()[:2] == ["▸ Partner (bravo)",
                                         "  body in_flight g-2-01 'a' phase=4 (10m ago)"]


def test_detail_completions_newest_n_of_m_whole_findings_any_order():
    long = "f" * 300
    recent = [{"goal_id": f"g-1-0{i}", "completed_by": "alpha" if i % 2 else "echo",
               "completed_at": f"2026-12-1{i}T10:00:00", "key_finding": f"k{i}"}
              for i in range(1, 6)]
    recent[4]["key_finding"] = long + "\nsecond line"
    state = {"agent_status": {}, "recent_completions": recent[::-1][:2] + recent[:3]}
    r = _detail(json.dumps(state), "--completions", "3")
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert lines[0] == "▸ Partners: none in agent_status other than echo"
    assert lines[1:] == [
        "recent completions (newest 3 of 5):",
        f"  g-1-05 | alpha | 2026-12-15T10:00:00 | {long} second line",
        "  g-1-04 | echo | 2026-12-14T10:00:00 | k4",
        "  g-1-03 | alpha | 2026-12-13T10:00:00 | k3"]


def test_detail_default_is_five_completions_and_absent_field_is_named():
    recent = [{"goal_id": f"g-{i}", "completed_at": f"2026-12-{10 + i}T00:00:00"}
              for i in range(7)]
    r = _detail(json.dumps({"agent_status": {}, "recent_completions": recent}))
    assert "recent completions (newest 5 of 7):" in r.stdout
    assert len([ln for ln in r.stdout.splitlines() if ln.startswith("  g-")]) == 5
    r = _detail(json.dumps({"agent_status": {}}))
    assert "recent completions: field absent" in r.stdout


def test_detail_unreadable_team_state_exits_3_never_an_empty_list():
    for stdin, why in (("", "empty input"), ("not json", "not a JSON object"),
                       ("[]", "not a JSON object"), ("{}", "no agent_status object"),
                       ('{"agent_status": null}', "no agent_status object")):
        r = _detail(stdin)
        assert r.returncode == 3, stdin
        assert r.stdout == "", stdin
        assert f"team-state UNREADABLE ({why})" in r.stderr, stdin


def test_argv_refusals():
    for args in (["--completions", "3"], ["--detail", "--completions"],
                 ["--detail", "--completions", "-1"], ["--detail", "x"], ["--bogus"]):
        r = subprocess.run([BASH, str(SCRIPT), *args], input="{}", capture_output=True,
                           text=True, timeout=30, cwd=REPO_ROOT)
        assert r.returncode == 2, args
        assert "usage:" in r.stderr, args


def test_selftest_passes():
    r = subprocess.run([BASH, str(SCRIPT), "--selftest"], capture_output=True,
                       text=True, timeout=30, cwd=REPO_ROOT)
    assert r.returncode == 0 and "selftest: ok" in r.stdout, r.stderr


def test_fresh_eyes_skills_call_detail_instead_of_reading_the_document():
    review = REVIEW.read_text(encoding="utf-8")
    body = review[review.index("# 2.6 Partner activity"):review.index("# 2.6b CONSUMER")]
    assert "team-state-read.sh --json | bash core/scripts/partner-snapshot.sh --detail" in body
    assert "recent_completions (last 5)" not in body
    program = PROGRAM.read_text(encoding="utf-8")
    p23 = program[program.index("# 2.3 Self of partner"):program.index("# 2.4 ")]
    assert "partner-snapshot.sh --detail --completions 20" in p23
    p25 = program[program.index("# 2.5 Recent cross-agent"):program.index("# 2.6 Drift")]
    assert "team-state-read.sh" not in p25 and "group by completed_by" in p25
