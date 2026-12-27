"""Tests for goal-claim-start.py: runners are injected, no probe, store or diary runs."""
import importlib.util
import json
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "goal-claim-start.py"
spec = importlib.util.spec_from_file_location("goal_claim_start", SCRIPT)
gcs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gcs)


def cp(out="", rc=0, err=""):
    return subprocess.CompletedProcess([], rc, out, err)


NOT_HELD = {"held": False, "holder": None, "surface": None}


def probe_runner(probe, calls, partner=NOT_HELD):
    """partner answers partner-held-goals.sh; probe answers every other script.
    calls records only the probe calls, so calls[0] is the pickup probe."""
    def run(script, *args):
        if script == "partner-held-goals.sh":
            partner_calls.append(args)
            return partner if isinstance(partner, subprocess.CompletedProcess) else cp(
                json.dumps(partner) if not isinstance(partner, str) else partner)
        calls.append((script, args))
        return cp(json.dumps(probe) if not isinstance(probe, str) else probe)
    partner_calls = []
    run.partner_calls = partner_calls
    return run


def test_pre_claim_when_no_race_and_passes_owner():
    calls = []
    res = gcs.pre("g-1-1", "world", "zeta", run=probe_runner(
        {"race_risk": False, "shipped_verdict": "GENUINELY-PENDING", "shipped_obliges": "claim"}, calls))
    assert res["verdict"] == "claim" and res["shipped_verdict"] == "GENUINELY-PENDING"
    assert calls[0][1][-2:] == ("--cross-agent-owner", "zeta")
    assert "overlapping_commits" not in res


def test_pre_yields_on_board_claim():
    res = gcs.pre("g-1-2", "world", None, run=probe_runner(
        {"race_risk": True, "board_partner_activity": [{"kind": "complete"}, {"kind": "claim", "author": "z"}]}, []))
    assert res["verdict"] == "yield_board_claim" and len(res["board_partner_activity"]) == 2


def test_pre_review_overlap_lists_commits():
    calls = []
    res = gcs.pre("g-1-3", "agent", None, run=probe_runner(
        {"race_risk": True, "overlapping_commits": [{"short": "ab12", "subject": "s", "hash": "x" * 40}],
         "board_partner_activity": [{"kind": "complete"}]}, calls))
    assert res["verdict"] == "review_overlap"
    assert res["overlapping_commits"] == [{"short": "ab12", "subject": "s"}]
    assert "--cross-agent-owner" not in calls[0][1]


def test_pre_unreadable_probe_is_fail_open():
    res = gcs.pre("g-1-4", "world", None, run=probe_runner("not json", []))
    assert res["verdict"] == "claim" and "probe_error" in res


def test_pre_partner_held_runs_no_probe():
    calls = []
    run = probe_runner({"race_risk": False}, calls,
                       partner={"held": True, "holder": "zeta", "surface": "in_flight_bodies.s1"})
    res = gcs.pre("g-1-7", "world", None, run=run)
    assert res == {"verdict": "partner_held", "goal_id": "g-1-7",
                   "holder": "zeta", "surface": "in_flight_bodies.s1"}
    assert calls == [] and run.partner_calls == [("check", "--goal-id", "g-1-7", "--source", "world")]


def test_pre_cross_agent_source_is_split_for_probe_and_kept_raw_for_partner():
    calls = []
    run = probe_runner({"race_risk": False}, calls)
    res = gcs.pre("g-1-8", "cross-agent:zeta", None, run=run)
    assert res["verdict"] == "claim"
    assert run.partner_calls[0][-2:] == ("--source", "cross-agent:zeta")
    probe_args = calls[0][1]
    assert probe_args[probe_args.index("--source") + 1] == "agent"
    assert probe_args[-2:] == ("--cross-agent-owner", "zeta")


def test_pre_old_agent_plus_owner_spelling_scopes_partner_check():
    calls = []
    run = probe_runner({"race_risk": False}, calls)
    assert gcs.pre("g-1-9", "agent", "zeta", run=run)["verdict"] == "claim"
    assert run.partner_calls[0][-2:] == ("--source", "cross-agent:zeta")
    assert calls[0][1][-2:] == ("--cross-agent-owner", "zeta")


def test_pre_matching_owner_is_accepted_and_conflicting_owner_refused():
    assert gcs.pre("g-1-10", "cross-agent:zeta", "zeta",
                   run=probe_runner({"race_risk": False}, []))["verdict"] == "claim"
    run = probe_runner({"race_risk": False}, [])
    try:
        gcs.pre("g-1-10", "cross-agent:zeta", "alpha", run=run)
    except ValueError:
        pass
    else:
        raise AssertionError("conflicting owner was accepted")
    assert run.partner_calls == []


def test_pre_unreadable_partner_check_does_not_claim():
    cases = [
        {"held": False, "holder": None, "surface": None, "error": "team-state-read.sh exit 1: down"},
        "not json",
        cp(rc=1, err="boom"),
        ["held"],
        {"holder": None},
    ]
    for partner in cases:
        calls = []
        res = gcs.pre("g-1-11", "world", None,
                      run=probe_runner({"race_risk": False}, calls, partner=partner))
        assert res["verdict"] == "partner_unread", partner
        assert res["partner_check_error"] and "holder" not in res
        assert calls == [], "no claim follows, so the probe does not run"


def test_pre_partner_runner_raising_does_not_claim():
    def run(script, *args):
        if script == "partner-held-goals.sh":
            raise OSError("bash missing")
        return cp(json.dumps({"race_risk": False}))
    res = gcs.pre("g-1-12", "agent", None, run=run)
    assert res["verdict"] == "partner_unread" and "bash missing" in res["partner_check_error"]


def test_main_pre_exit_codes_and_unread_message(monkeypatch, capsys):
    def fake(verdict, err=None):
        def pre(g, s, o, run=None):
            res = {"verdict": verdict, "goal_id": g}
            if err:
                res["partner_check_error"] = err
            return res
        return pre
    monkeypatch.setattr(gcs, "pre", fake("partner_unread", "down"))
    assert gcs.main(["pre", "--goal-id", "g", "--source", "world"]) == 3
    out = capsys.readouterr()
    assert "partner check: UNREAD (down): do not claim" in out.err
    assert json.loads(out.out)["partner_check_error"] == "down"
    monkeypatch.setattr(gcs, "pre", fake("review_overlap"))
    assert gcs.main(["pre", "--goal-id", "g", "--source", "world"]) == 3
    capsys.readouterr()
    monkeypatch.setattr(gcs, "pre", fake("partner_held"))
    assert gcs.main(["pre", "--goal-id", "g", "--source", "cross-agent:zeta"]) == 3
    assert "UNREAD" not in capsys.readouterr().err
    monkeypatch.setattr(gcs, "pre", fake("claim"))
    assert gcs.main(["pre", "--goal-id", "g", "--source", "agent"]) == 0


def test_main_bad_source_exits_2(capsys):
    assert gcs.main(["pre", "--goal-id", "g", "--source", "cross-agent:zeta",
                     "--cross-agent-owner", "alpha"]) == 2
    assert gcs.main(["pre", "--goal-id", "g", "--source", "cross-agent:"]) == 2
    assert gcs.main(["pre", "--goal-id", "g", "--source", "routed"]) == 2
    assert "disagrees" in capsys.readouterr().err


def test_digest_phase4_passes_source_as_written_and_drops_the_separate_check():
    digest = (Path(__file__).resolve().parents[2] / "config" / "aspirations-loop-digest.md").read_text()
    block = digest[digest.index("Claim-conflict gate"):digest.index("Phase 4.1.")]
    assert "Bash: goal-claim-start.sh pre --goal-id {goal.id} --source {source}\n" in block
    assert "partner-held-goals.sh check" not in block
    assert "holds nothing back" not in block
    stop = block[block.index("verdict partner_held"):block.index("verdict review_overlap")]
    for verdict in ("partner_held", "partner_unread", "no JSON", "yield_board_claim"):
        assert verdict in stop, verdict
    assert "do NOT claim" in stop and "LOOP_CONTINUE" in stop


def test_post_writes_phase_start_before_in_flight():
    calls = []

    def run(script, *args):
        calls.append(script)
        return cp()
    res = gcs.post("g-1-5", "Title", "alpha", False, run=run)
    assert calls == ["execution-diary.sh", "team-state-in-flight.sh"]
    assert res["phase_start"] == "written" and res["in_flight"] == "written" and res["errors"] == []


def test_post_reports_failures_and_record():
    recs = [{"id": "g-1-6", "status": "superseded"},
            {"id": "g-1-6", "status": "in-progress", "verification": {"outcomes": ["x"]}, "description": "d"}]

    def run(script, *args):
        if script == "execution-diary.sh":
            return cp(rc=1, err="diary down")
        if script == "aspirations-query.sh":
            return cp(json.dumps(recs))
        return cp()
    res = gcs.post("g-1-6", "T", "alpha", True, run=run)
    assert res["phase_start"] == "failed" and res["in_flight"] == "written"
    assert res["description"] == "d" and len(res["errors"]) == 1


def test_main_bad_args():
    assert gcs.main(["pre", "--goal-id", "g"]) == 2
    assert gcs.main([]) == 2


def _protocol_runner(calls, loader):
    """Every write answers rc 0; load-execute-protocol.sh answers loader (a cp or an exception)."""
    def run(script, *args):
        calls.append(script)
        if script == "load-execute-protocol.sh":
            if isinstance(loader, Exception):
                raise loader
            return loader
        return cp()
    return run


def test_post_execute_protocol_runs_the_loader_after_both_writes():
    calls = []
    res = gcs.post("g-1-7", "T", "alpha", False, run=_protocol_runner(
        calls, cp("/x/core/config/execute-protocol-digest.md\n")), execute_protocol=True)
    assert calls == ["execution-diary.sh", "team-state-in-flight.sh", "load-execute-protocol.sh"]
    assert res["execute_protocol"] == "/x/core/config/execute-protocol-digest.md"
    assert res["errors"] == []


def test_post_execute_protocol_in_context_is_empty_and_absent_without_the_flag():
    calls = []
    res = gcs.post("g-1-8", "T", "alpha", False, run=_protocol_runner(calls, cp("")),
                   execute_protocol=True)
    assert res["execute_protocol"] == ""
    calls.clear()
    res = gcs.post("g-1-8", "T", "alpha", False, run=_protocol_runner(calls, cp("/p\n")))
    assert "execute_protocol" not in res and "load-execute-protocol.sh" not in calls


def test_post_execute_protocol_failure_is_named_and_never_an_error():
    for loader, want in ((cp("/p\n", rc=1, err="tracker down"), "failed: rc 1: tracker down"),
                         (subprocess.TimeoutExpired("bash", 600), "failed: rc None: TimeoutExpired")):
        res = gcs.post("g-1-9", "T", "alpha", False, run=_protocol_runner([], loader),
                       execute_protocol=True)
        assert res["execute_protocol"].startswith(want), res
        assert res["execute_protocol"] != "" and res["errors"] == []


def test_main_post_execute_protocol_keeps_the_exit_code(monkeypatch, capsys):
    seen = {}

    def fake_post(goal_id, title, agent, need_record, run=None, execute_protocol=False):
        seen["flag"] = execute_protocol
        return {"goal_id": goal_id, "errors": [], "execute_protocol": "failed: rc 1: x"}
    monkeypatch.setattr(gcs, "post", fake_post)
    assert gcs.main(["post", "--goal-id", "g", "--title", "T", "--agent", "a",
                     "--execute-protocol"]) == 0
    assert seen["flag"] is True
    assert json.loads(capsys.readouterr().out)["execute_protocol"] == "failed: rc 1: x"


def test_digest_phase4_reads_post_execute_protocol_with_the_loader_as_fallback():
    digest = (Path(__file__).resolve().parents[2] / "config" / "aspirations-loop-digest.md").read_text()
    block = digest[digest.index("Claim-conflict gate"):digest.index("Phase 4.1.")]
    post_line = next(ln for ln in block.splitlines() if "Bash: goal-claim-start.sh post" in ln)
    assert "--execute-protocol" in post_line
    fallback = block[block.index("execute_protocol path"):block.index("IF infrastructure_failure")]
    assert '"failed"' in fallback and "Bash: load-execute-protocol.sh" in fallback
    assert block.index("Bash: goal-claim-start.sh post") < block.index("Bash: load-execute-protocol.sh")
