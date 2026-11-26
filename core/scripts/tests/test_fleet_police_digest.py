"""test_fleet_police_digest.py --  (gap-312): the fleet police lane digest never reads a blind lane as clean.

Hermetic: builds a lane-output directory by hand and runs the digest as a subprocess on it; nothing touches
the live store, the daemon or the network.
"""
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (resolved bash; a bare "bash" argv is refused by the Windows guard)
DIGEST = SCRIPTS / "fleet_police_digest.py"
LANES = (
    "live-a\ta\t0\t0\t\t0\t90\tx\n"
    "stale\tb\t0\t0\t\t1\t150\tx\n"
    "blocked\tc\t0\t0\t\t0\t280\tx\n"
    "parity\tf\t1\t0\t1\t0\t280\tx\n"
    "quiesce\tg\t1\t1\t0\t1\t90\tx\n"
)


def blocked(rows):
    return json.dumps({"blocked_goals": rows})


def mk(d, rcs=None, blocked_rows=None, outs=None):
    d.mkdir(parents=True, exist_ok=True)
    (d / "lanes.tsv").write_text(LANES, encoding="utf-8")
    rcs = {"live-a": "0", "stale": "0", "blocked": "0", "parity": "0", "quiesce": "1", **(rcs or {})}
    outs = {"live-a": "{}", "stale": "", "blocked": blocked(blocked_rows or []), "parity": "PASS", "quiesce": "", **(outs or {})}
    for n, rc in rcs.items():
        (d / (n + ".rc")).write_text(rc + "\n")
        (d / (n + ".out")).write_text(outs[n], encoding="utf-8")
        (d / (n + ".err")).write_text("")
        (d / (n + ".t")).write_text("09:00:00\n")


def run(d, prev=None):
    cmd = [sys.executable, str(DIGEST), "--dir", str(d)] + (["--prev", str(prev)] if prev else [])
    p = subprocess.run(cmd, capture_output=True, text=True)
    return p.returncode, p.stdout


def row(i, reason="deferred", detail="", pri="HIGH"):
    return {"goal_id": i, "block_reason": reason, "priority": pri, "block_detail": detail}


def test_rc2_lane_prints_blind(tmp_path):
    mk(tmp_path / "r", rcs={"live-a": "2"})
    rc, out = run(tmp_path / "r")
    assert rc == 3
    assert "LANE a live-a" in out and "BLIND (rc 2 outside ok set 0)" in out
    assert "BLIND lanes: ['live-a']" in out


def test_clean_run_and_designed_empty_lanes_are_not_blind(tmp_path):
    mk(tmp_path / "r")
    rc, out = run(tmp_path / "r")
    assert rc == 0, out
    assert "BLIND lanes: none" in out
    assert "quiesce rc=1 stdout=0B stderr=0B read=09:00:00 [WRITES] OK" in out.replace("quiesce        ", "quiesce ")


def test_zero_stdout_where_output_is_owed_is_blind(tmp_path):
    mk(tmp_path / "r", outs={"live-a": ""})
    rc, out = run(tmp_path / "r")
    assert rc == 3 and "rc ok but zero stdout bytes" in out


def test_finding_rc_is_not_blind(tmp_path):
    mk(tmp_path / "r", rcs={"parity": "1"})
    rc, out = run(tmp_path / "r")
    assert rc == 0 and "FINDING" in out


def test_timeout_and_missing_rc_are_blind(tmp_path):
    mk(tmp_path / "r", rcs={"stale": "124"})
    (tmp_path / "r" / "parity.rc").unlink()
    rc, out = run(tmp_path / "r")
    assert rc == 3 and "rc 124 outside ok set" in out and "no rc or no stdout file" in out


def test_unevaluable_count_beside_raw_control(tmp_path):
    rows = [row("g-1", detail="Preconditions NOT EVALUABLE (PERMANENT): x"), row("g-2"), row("g-3", "routed_to_agent")]
    mk(tmp_path / "r", blocked_rows=rows)
    rc, out = run(tmp_path / "r")
    assert "precondition_unevaluable 1 ['g-1'] | raw control (detail contains 'NOT EVALUABLE') 1" in out
    assert "genuine 2" in out and "rows 3" in out


def test_non_selector_blocked_output_is_blind(tmp_path):
    mk(tmp_path / "r", outs={"blocked": "usage: refused"})
    rc, out = run(tmp_path / "r")
    assert rc == 3 and "CENSUS BLIND" in out


def test_delta_against_previous_run_uses_ids(tmp_path):
    mk(tmp_path / "old", blocked_rows=[row("g-1"), row("g-2"), row("g-4", "deferred")])
    run(tmp_path / "old")
    mk(tmp_path / "new", blocked_rows=[row("g-1"), row("g-3"), row("g-4", "dependency")])
    rc, out = run(tmp_path / "new", prev=tmp_path / "old")
    assert "genuine +0" in out and "NEW 1" in out and "GONE 1" in out and "bucket moves 1" in out
    assert "NEW ids ['g-3']" in out and "GONE ids ['g-2']" in out


def test_first_run_has_no_delta(tmp_path):
    mk(tmp_path / "new")
    rc, out = run(tmp_path / "new", prev=tmp_path / "nothing")
    assert "first run, no delta" in out


def test_unevaluable_count_disagreeing_with_raw_control_is_flagged(tmp_path):
    # the census keys on the detail head; a differently-worded row is still caught by the raw control
    mk(tmp_path / "r", blocked_rows=[row("g-1", detail="note: NOT EVALUABLE here")])
    rc, out = run(tmp_path / "r")
    assert "precondition_unevaluable 0 [] | raw control (detail contains 'NOT EVALUABLE') 1 MISMATCH-WITH-RAW-CONTROL" in out


RUNNER = SCRIPTS / "fleet-police-lanes.sh"
FIX_LANES = (
    "# fixture\n"
    "eater\ta\t0\t0\t-\t0\t20\tcat\n"          # reads stdin: must not swallow the lanes below it
    "good\tb\t0\t0\t-\t0\t20\techo hello\n"
    "refused\tb\t0\t0\t-\t0\t20\techo nope >&2; exit 2\n"
    "hold\tg\t0\t1\t0\t1\t20\texit 1\n"
)


def run_runner(tmp_path):
    lanes = tmp_path / "fixture-lanes.tsv"
    lanes.write_text(FIX_LANES, encoding="utf-8")
    out = tmp_path / "out"
    p = subprocess.run([BASH, str(RUNNER), "--lanes-file", str(lanes), "--out", str(out)],
                       capture_output=True, text=True, input="swallow me\n")
    return p, out


def test_runner_runs_every_lane_and_prints_blind_for_the_rc2_lane(tmp_path):
    p, out = run_runner(tmp_path)
    assert p.returncode == 3, p.stdout + p.stderr
    assert "LANE b refused" in p.stdout and "BLIND (rc 2 outside ok set 0)" in p.stdout
    assert "LANE b good" in p.stdout and "rc=0 stdout=6B stderr=0B" in p.stdout
    assert (out / "refused.err").read_text().strip() == "nope"


def test_runner_lane_reading_stdin_does_not_eat_the_lane_table(tmp_path):
    p, out = run_runner(tmp_path)
    # all four lanes must have run: the lane after a stdin-reading lane still has an rc file
    for n in ("eater", "good", "refused", "hold"):
        assert (out / (n + ".rc")).exists(), n
    assert "LANE g hold" in p.stdout and "OK" in p.stdout.split("LANE g hold")[1].splitlines()[0]


def test_runner_rejects_unknown_flag():
    p = subprocess.run([BASH, str(RUNNER), "--no-such-flag"], capture_output=True, text=True)
    assert p.returncode == 2 and "unknown flag" in p.stderr
