"""Tests for worker-park.py: runners are injected, no manifest, board or store is touched."""
import importlib.util
import json
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "worker-park.py"
spec = importlib.util.spec_from_file_location("worker_park", SCRIPT)
wp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wp)

SID, AGENT = "sid-1", "alpha"


class Runner:
    def __init__(self, park_out="parked\n", park_rc=0, expired_rc=1, yank=(2, {"verdict": "none"})):
        self.calls = []
        self.park_out, self.park_rc, self.expired_rc, self.yank = park_out, park_rc, expired_rc, yank

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script, args, stdin))
        if script == "body-manifest.py" and args[0] == "park-expired":
            return subprocess.CompletedProcess([], self.expired_rc, "", "")
        if script == "body-manifest.py":
            return subprocess.CompletedProcess([], self.park_rc, self.park_out, "open row g-1" if self.park_rc == 5 else "")
        if script == "recovery_yank.py":
            return subprocess.CompletedProcess([], self.yank[0], json.dumps(self.yank[1]), "")
        return subprocess.CompletedProcess([], 0, "ok\n", "")

    def scripts(self):
        return [c[0] for c in self.calls]


def test_reducer_gone_first_park_runs_full_sequence_in_order(tmp_path):
    r = Runner(park_out="parked\npark-waiter: py -3 core/scripts/body-manifest.py rejoin-wait --sid sid-1 --agent alpha\n")
    out, say, rc = wp.park("reducer-gone", "poll: reducer stale 40m", SID, AGENT, run=r, session_dir=tmp_path)
    assert rc == 0 and out["verdict"] == "parked" and out["first_park"]
    assert r.scripts() == ["body-manifest.py", "board-post.sh", "body-claims-release.py",
                           "stop-reason-record.py", "recovery_yank.py"]
    assert r.calls[0][1][-2:] == ("--cause", "reducer-gone")
    assert "PARKED awaiting reducer" in r.calls[1][2]
    assert r.calls[2][1] == ("--agent", AGENT, "--sid", SID, "--standing-only")
    assert ("--path", "worker-body-parked") == r.calls[3][1][:2]
    assert out["waiter_cmd"].endswith("rejoin-wait --sid sid-1 --agent alpha")
    assert out["escalate"] is False and out["wakeup"]["delaySeconds"] == 3600


def test_re_park_skips_post_release_and_waiter(tmp_path):
    r = Runner(park_out="already-parked\n")
    out, _, rc = wp.park("reducer-gone", "why", SID, AGENT, run=r, session_dir=tmp_path)
    assert rc == 0 and not out["first_park"] and "waiter_cmd" not in out
    assert r.scripts() == ["body-manifest.py", "stop-reason-record.py", "recovery_yank.py"]


def test_reducer_live_and_refused_stop_at_the_park(tmp_path):
    r = Runner(park_out="reducer-live\n  zeta: run worker-cycle-preamble.sh\n", park_rc=6)
    out, say, rc = wp.park("reducer-gone", "why", SID, AGENT, run=r, session_dir=tmp_path)
    assert rc == 6 and out["verdict"] == "reducer-live" and r.scripts() == ["body-manifest.py"]
    assert "worker-cycle-preamble.sh" in say[0]
    r = Runner(park_out="refused\n", park_rc=5)
    out, say, rc = wp.park("supply-gap", "census", SID, AGENT, ["g-2=dup"], run=r, session_dir=tmp_path)
    assert rc == 5 and out["verdict"] == "refused" and "open row g-1" in say


def test_supply_gap_park_posts_itself_and_passes_declines(tmp_path):
    r = Runner(park_out="parked\ncensus: 12 rows\npark-post: msg-9\n")
    out, say, rc = wp.park("supply-gap", "census", SID, AGENT, ["g-1=held", "g-2=lane"], run=r,
                           session_dir=tmp_path)
    park_args = r.calls[1][1]
    assert park_args.count("--decline") == 2 and "--supply-gap" in park_args
    assert "board-post.sh" not in r.scripts() and out["post"] == "msg-9"
    assert "body-claims-release.py" in r.scripts() and "waiter_cmd" not in out
    assert "park-post: msg-9" in say


def test_supply_gap_past_cap_closes(tmp_path):
    r = Runner(expired_rc=0)
    out, _, rc = wp.park("supply-gap", "census", SID, AGENT, run=r, session_dir=tmp_path)
    assert rc == 3 and out["verdict"] == "closing"
    assert ("--path", "worker-park-expired") == r.calls[1][1][:2]
    assert (tmp_path / "body-closing").exists()
    assert r.scripts() == ["body-manifest.py", "stop-reason-record.py"]


def test_recovery_yank_escalates_once(tmp_path):
    out, _, _ = wp.park("reducer-gone", "why", SID, AGENT, session_dir=tmp_path,
                        run=Runner(yank=(0, {"verdict": "recovery-yank", "escalated_before": False})))
    assert out["escalate"] is True
    out, _, _ = wp.park("reducer-gone", "why", SID, AGENT, session_dir=tmp_path,
                        run=Runner(yank=(0, {"verdict": "recovery-yank", "escalated_before": True})))
    assert out["escalate"] is False


def test_bad_args():
    assert wp.main(["reducer-gone"]) == 2
    assert wp.main(["reducer-gone", "--reason", "r", "--sid", "s", "--agent", "a",
                    "--decline", "g=x"]) == 2
