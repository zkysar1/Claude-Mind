"""test_compaction_primer.py:  boundary primer and compaction placement log.

Pins the arm decision (a fresh tight reading arms, a fresh non-tight one clears, a stale or
unreadable one changes nothing), the flag lifecycle (expiry; spent by the reducer's own
compaction and by no one else's), guard-3479 (no stop signal, ever), the placement row
(mid_goal from the iteration checkpoint, role from where that checkpoint lives, an unreadable
checkpoint counted as unknown rather than as a boundary), the report arithmetic, that PreCompact
still writes its checkpoint when the recorder raises, and that both call sites exist in the order
the return protocol needs: a detector nobody calls is the g-306-227 shape.
"""
from __future__ import annotations

import ast
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "core" / "scripts"
MODULE = SCRIPTS / "compaction_primer.py"
WRAPPER = SCRIPTS / "compaction-primer.sh"
CLOSE = SCRIPTS / "iteration-close.sh"
# PRIMER_TEST_PRECOMPACT lets the mutation proof sabotage a COPY: the live hook runs on every compaction.
PRECOMPACT = Path(os.environ.get("PRIMER_TEST_PRECOMPACT") or SCRIPTS / "precompact-checkpoint.py")

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(SCRIPTS))
from _bash_helpers import BASH  # noqa: E402

NOW = datetime(2026, 11, 26, 0, 30, 0)
TS = "%Y-%m-%dT%H:%M:%S"
FLAG = "compaction-primer.json"
LOG = "compaction-placement.jsonl"


def _load():
    spec = importlib.util.spec_from_file_location("compaction_primer_under_test", MODULE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def _session(tmp_path) -> Path:
    sd = tmp_path / "session"
    sd.mkdir()
    return sd


def _budget(sd: Path, zone="tight", at=NOW - timedelta(seconds=60), headroom=42000, pct=91.2):
    (sd / "context-budget.json").write_text(json.dumps({
        "zone": zone, "pct_to_autocompact": pct, "headroom_tokens": headroom,
        "updated_at": at.strftime(TS)}), encoding="utf-8")


def _ckpt(path: Path, goal="g-353-144", phase="executed", done="state_update"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"goal_id": goal, "phase": phase, "phase_completed": done}), encoding="utf-8")


def _rows(sd: Path):
    return [json.loads(ln) for ln in (sd / LOG).read_text(encoding="utf-8").splitlines() if ln.strip()]


# ---- arm -------------------------------------------------------------------------------------


def test_a_fresh_tight_reading_arms_the_flag(tmp_path):
    m, sd = _load(), _session(tmp_path)
    _budget(sd)
    r = m.arm(sd, now=NOW, sid="sid-1")
    assert r["state"] == "armed"
    flag = json.loads((sd / FLAG).read_text(encoding="utf-8"))
    assert flag["zone"] == "tight" and flag["headroom_tokens"] == 42000 and flag["sid"] == "sid-1"
    assert flag["armed_at"] == NOW.strftime(TS)
    assert flag["expires_at"] == (NOW + timedelta(seconds=m.FLAG_TTL_S)).strftime(TS)
    assert not (sd / (FLAG + ".tmp")).exists(), "the atomic write must not leave its temp file"


def test_a_fresh_non_tight_reading_clears_the_flag(tmp_path):
    m, sd = _load(), _session(tmp_path)
    for zone in ("normal", "fresh"):
        _budget(sd, "tight")
        assert m.arm(sd, now=NOW)["state"] == "armed" and (sd / FLAG).exists()
        _budget(sd, zone, headroom=300000, pct=40.0)
        assert m.arm(sd, now=NOW)["state"] == "cleared"
        assert not (sd / FLAG).exists(), zone
        assert m.arm(sd, now=NOW)["state"] == "idle"


def test_a_stale_or_unreadable_budget_changes_nothing(tmp_path):
    m, sd = _load(), _session(tmp_path)
    _budget(sd)
    m.arm(sd, now=NOW)
    before = (sd / FLAG).read_text(encoding="utf-8")
    # 15 minutes on: the budget file is 16 minutes old (limit 10), the flag is 15 minutes old (limit 45)
    assert m.arm(sd, now=NOW + timedelta(minutes=15)) == {"state": "unknown", "why": "stale"}
    assert (sd / FLAG).read_text(encoding="utf-8") == before
    for content, why in ((None, "missing-or-unreadable"), ("{not json", "missing-or-unreadable"),
                         ('{"headroom_tokens": 1}', "no-zone")):
        p = sd / "context-budget.json"
        if content is None:
            p.unlink()
        else:
            p.write_text(content, encoding="utf-8")
        assert m.arm(sd, now=NOW) == {"state": "unknown", "why": why}
        assert (sd / FLAG).read_text(encoding="utf-8") == before, why


def test_the_flag_expires_at_its_ttl_even_when_the_budget_is_unreadable(tmp_path):
    m, sd = _load(), _session(tmp_path)
    _budget(sd)
    m.arm(sd, now=NOW)
    just_before = NOW + timedelta(seconds=m.FLAG_TTL_S - 1)
    assert m.arm(sd, now=just_before)["state"] == "unknown" and (sd / FLAG).exists()
    assert m.arm(sd, now=NOW + timedelta(seconds=m.FLAG_TTL_S))["state"] == "unknown"
    assert not (sd / FLAG).exists(), "an expired flag must not linger for a consumer to read"


def test_arm_never_touches_a_stop_signal(tmp_path):
    """guard-3479: context pressure is never a close condition."""
    m, sd = _load(), _session(tmp_path)
    _budget(sd)
    m.arm(sd, now=NOW)
    assert sorted(p.name for p in sd.iterdir()) == ["compaction-primer.json", "context-budget.json"]
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    docstring = tree.body[0].value if isinstance(tree.body[0], ast.Expr) else None
    strings = [n.value for n in ast.walk(tree)
               if isinstance(n, ast.Constant) and isinstance(n.value, str) and n is not docstring]
    for token in ("stop-requested", "stop-loop", "agent-state", "session-signal-set",
                  "session-state-set", "compact-checkpoint"):
        assert not any(token in s for s in strings), token


def test_the_armed_line_never_tells_the_llm_to_deviate_from_the_scorer(tmp_path):
    """Scorer sovereignty (): the bias lives in the selector, so the line states a fact."""
    m = _load()
    line = m._armed_line({"zone": "tight", "headroom_tokens": 42000})
    assert "42,000" in line and "guard-3479" in line and "NOT a stop condition" in line
    assert not re.search(r"\b(prefer|pick|choose|select|skip)\b", line, re.I), line


def test_main_writes_one_diary_line_and_only_when_armed(tmp_path, monkeypatch, capsys):
    m, sd = _load(), _session(tmp_path)
    calls = []
    monkeypatch.setattr(m, "_diary", calls.append)
    _budget(sd, at=datetime.now())
    assert m.main(["arm", "--session-dir", str(sd)]) == 0
    assert len(calls) == 1 and "zone=tight" in calls[0] and "g-353-144" in calls[0], calls
    assert capsys.readouterr().out.count("[compaction-primer] armed") == 1
    assert m.main(["arm", "--session-dir", str(sd), "--no-diary"]) == 0 and len(calls) == 1
    capsys.readouterr()                      # the --no-diary call still prints its line
    _budget(sd, "normal", at=datetime.now())
    assert m.main(["arm", "--session-dir", str(sd)]) == 0 and len(calls) == 1
    assert "armed" not in capsys.readouterr().out


def test_the_diary_call_resolves_bash_through_the_helper_and_sends_the_entry_on_stdin(monkeypatch):
    """_diary swallows its own errors, so a broken import of the bash resolver would end the diary
    line without a trace. Pin the argv it builds: the repo's resolved bash (never a bare 'bash',
    guard-580), the diary wrapper, 'append', and the observation entry as JSON on stdin."""
    from _runtime_bash import BASH
    m = _load()
    seen = {}

    def fake_run(argv, **kw):
        seen["argv"], seen["kw"] = argv, kw

    monkeypatch.setattr(m.subprocess, "run", fake_run)
    m._diary("armed: zone=tight")
    assert seen, "the diary call never reached subprocess.run (a swallowed ImportError?)"
    argv = seen["argv"]
    assert argv[0] == BASH and Path(argv[1]).name == "execution-diary.sh" and argv[2:] == ["append"], argv
    assert json.loads(seen["kw"]["input"]) == {"entry_type": "observation", "content": "armed: zone=tight"}


def test_the_wrapper_prints_one_line_and_always_exits_zero(tmp_path):
    sd = _session(tmp_path)
    env = dict(os.environ)
    env.pop("MIND_AGENT_DIR", None)

    def run(*args):
        return subprocess.run([BASH, str(WRAPPER), *args], capture_output=True, text=True,
                              timeout=120, cwd=str(ROOT), env=env)

    _budget(sd, at=datetime.now())
    p = run("arm", "--session-dir", str(sd), "--no-diary")
    assert p.returncode == 0, p.stderr[-500:]
    lines = [ln for ln in p.stdout.splitlines() if ln.strip()]
    assert len(lines) == 1 and lines[0].startswith("[compaction-primer] armed"), p.stdout
    assert "42,000" in lines[0] and (sd / FLAG).exists()
    _budget(sd, "normal", at=datetime.now())
    p = run("arm", "--session-dir", str(sd), "--no-diary")
    assert p.returncode == 0 and p.stdout.strip() == "" and not (sd / FLAG).exists()
    assert run("arm", "--session-dir", str(tmp_path / "does-not-exist"), "--no-diary").returncode == 0
    assert run("no-such-subcommand").returncode == 0, "argparse exits 2; the wrapper must still fail open"


# ---- record_compaction / report ---------------------------------------------------------------


def test_a_checkpoint_naming_a_goal_makes_the_compaction_mid_goal(tmp_path):
    m, sd = _load(), _session(tmp_path)
    ck = sd / "iteration-checkpoint.json"
    _ckpt(ck)
    row = m.record_compaction(sd, ck, sid="s1", box="box-1", now=NOW)
    assert row["mid_goal"] is True and row["goal_id"] == "g-353-144" and row["checkpoint"] == "goal"
    assert row["role"] == "reducer" and row["phase_completed"] == "state_update" and row["box"] == "box-1"
    assert _rows(sd) == [row]


def test_no_checkpoint_makes_it_a_boundary_and_an_unreadable_one_makes_it_unknown(tmp_path):
    m, sd = _load(), _session(tmp_path)
    ck = sd / "iteration-checkpoint.json"
    absent = m.record_compaction(sd, ck, now=NOW)
    assert absent["mid_goal"] is False and absent["checkpoint"] == "absent" and absent["goal_id"] is None
    ck.write_text("{not json", encoding="utf-8")
    broken = m.record_compaction(sd, ck, now=NOW)
    assert broken["mid_goal"] is None and broken["checkpoint"] == "unreadable", (
        "an unreadable checkpoint is UNKNOWN: counting it a boundary biases the share down in silence")
    ck.write_text("{}", encoding="utf-8")
    empty = m.record_compaction(sd, ck, now=NOW)
    assert empty["mid_goal"] is False and empty["checkpoint"] == "no-goal"


def test_a_bodys_compaction_is_a_worker_row_and_leaves_the_reducers_flag(tmp_path):
    m, sd = _load(), _session(tmp_path)
    _budget(sd)
    m.arm(sd, now=NOW)
    body_ck = tmp_path / "sessions" / "sid-w" / "iteration-checkpoint.json"
    _ckpt(body_ck)
    worker = m.record_compaction(sd, body_ck, sid="sid-w", now=NOW + timedelta(seconds=10))
    assert worker["role"] == "worker" and worker["primer_armed"] is False
    assert (sd / FLAG).exists(), "a co-resident Body's compaction must not spend the reducer's flag"
    reducer = m.record_compaction(sd, sd / "iteration-checkpoint.json", sid="sid-r", now=NOW + timedelta(seconds=30))
    assert reducer["role"] == "reducer" and reducer["primer_armed"] is True and reducer["primer_age_s"] == 30
    assert reducer["budget_zone"] == "tight" and reducer["budget_headroom_tokens"] == 42000
    assert not (sd / FLAG).exists(), "the reducer's own compaction spends its flag"


def test_an_expired_flag_does_not_count_as_armed(tmp_path):
    m, sd = _load(), _session(tmp_path)
    _budget(sd)
    m.arm(sd, now=NOW)
    row = m.record_compaction(sd, sd / "iteration-checkpoint.json",
                              now=NOW + timedelta(seconds=m.FLAG_TTL_S + 1))
    assert row["primer_armed"] is False and row["primer_age_s"] is None
    assert not (sd / FLAG).exists()


def test_report_filters_role_and_window_and_keeps_unknown_out_of_the_share(tmp_path):
    m, sd = _load(), _session(tmp_path)
    ck = sd / "iteration-checkpoint.json"
    t0 = NOW
    _ckpt(ck)
    m.record_compaction(sd, ck, now=t0)                                  # reducer, mid-goal
    ck.unlink()
    m.record_compaction(sd, ck, now=t0 + timedelta(hours=1))             # reducer, boundary
    _ckpt(ck)
    m.record_compaction(sd, ck, now=t0 + timedelta(hours=2))             # reducer, mid-goal
    ck.write_text("{not json", encoding="utf-8")
    m.record_compaction(sd, ck, now=t0 + timedelta(hours=3))             # reducer, unknown
    _ckpt(tmp_path / "sessions" / "w" / "iteration-checkpoint.json")
    m.record_compaction(sd, tmp_path / "sessions" / "w" / "iteration-checkpoint.json",
                        now=t0 + timedelta(hours=1))                     # worker, mid-goal
    with open(sd / LOG, "a", encoding="utf-8") as fh:
        fh.write("this line is not json\n")
    r = m.report(sd)
    assert (r["n"], r["mid_goal"], r["boundary"], r["unknown"]) == (4, 2, 1, 1), r
    assert r["share_mid_goal"] == round(2 / 3, 4), "unknown rows stay out of the denominator"
    assert r["bad_lines"] == 1 and r["bytes"] == (sd / LOG).stat().st_size and r["lines"] == 6
    win = m.report(sd, since=(t0 + timedelta(minutes=30)).strftime(TS), until=(t0 + timedelta(hours=2, minutes=30)).strftime(TS))
    assert (win["n"], win["mid_goal"], win["boundary"]) == (2, 1, 1) and win["share_mid_goal"] == 0.5
    until_edge = m.report(sd, until=(t0 + timedelta(hours=2)).strftime(TS))
    assert until_edge["n"] == 2, "the window is [since, until): a row at exactly until is outside"
    assert m.report(sd, role="worker")["n"] == 1 and m.report(sd, role="all")["n"] == 5
    empty = m.report(tmp_path / "nowhere")
    assert empty["n"] == 0 and empty["share_mid_goal"] is None and empty["bytes"] == 0


def test_the_report_command_prints_the_share_as_json(tmp_path, capsys):
    m, sd = _load(), _session(tmp_path)
    ck, body_ck = sd / "iteration-checkpoint.json", tmp_path / "sessions" / "w" / "iteration-checkpoint.json"
    _ckpt(ck)
    m.record_compaction(sd, ck, now=NOW)
    ck.unlink()
    m.record_compaction(sd, ck, now=NOW + timedelta(hours=1))
    _ckpt(body_ck)
    m.record_compaction(sd, body_ck, now=NOW)
    assert m.main(["report", "--session-dir", str(sd)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["role"], out["n"], out["mid_goal"], out["share_mid_goal"]) == ("reducer", 2, 1, 0.5)
    window = ["--since", NOW.strftime(TS), "--until", (NOW + timedelta(minutes=1)).strftime(TS)]
    assert m.main(["report", "--session-dir", str(sd), "--role", "all", *window]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["n"], out["mid_goal"]) == (2, 2)


# ---- PreCompact seam ----------------------------------------------------------------------------


def _precompact(monkeypatch, tmp_path):
    monkeypatch.setenv("MIND_AGENT", os.environ.get("MIND_AGENT") or "echo")
    spec = importlib.util.spec_from_file_location("pcc_primer_under_test", PRECOMPACT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    agent = tmp_path / "agents" / "tester"
    session = agent / "session"
    session.mkdir(parents=True)
    wm = session / "working-memory.yaml"
    wm.write_text("session_id: s1\n", encoding="utf-8")
    monkeypatch.setattr(mod, "AGENT_DIR", agent)
    monkeypatch.setattr(mod, "WM_PATH", wm)
    monkeypatch.setattr(mod, "CHECKPOINT_PATH", session / "compact-checkpoint.yaml")
    monkeypatch.setattr(mod, "read_wm", lambda: {"session_id": "s1", "slots": {}, "encoding_queue": []})
    monkeypatch.setattr(mod, "body_state_path", lambda name, filename, sid=None: session / filename)
    monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
    return mod, session


def test_precompact_records_the_placement_and_spends_the_flag(monkeypatch, tmp_path):
    mod, session = _precompact(monkeypatch, tmp_path)
    _budget(session, at=datetime.now())                  # the real clock: record_compaction reads it too
    assert _load().arm(session)["state"] == "armed"
    _ckpt(session / "iteration-checkpoint.json")
    mod.main()
    assert (session / "compact-checkpoint.yaml").exists()
    (row,) = _rows(session)
    assert row["mid_goal"] is True and row["goal_id"] == "g-353-144" and row["trigger"] == "auto"
    assert row["primer_armed"] is True and row["box"] not in ("", "unknown")
    assert not (session / FLAG).exists()


def test_precompact_still_writes_its_checkpoint_when_the_recorder_raises(monkeypatch, tmp_path, capsys):
    import compaction_primer
    mod, session = _precompact(monkeypatch, tmp_path)

    def boom(*a, **k):
        raise RuntimeError("recorder exploded")

    monkeypatch.setattr(compaction_primer, "record_compaction", boom)
    mod.main()
    assert (session / "compact-checkpoint.yaml").exists(), "a placement failure must never cost the slot restore"
    assert "placement record skipped" in capsys.readouterr().err
    assert not (session / LOG).exists()


def test_precompact_counts_a_compaction_even_when_there_is_no_working_memory(monkeypatch, tmp_path):
    mod, session = _precompact(monkeypatch, tmp_path)
    (session / "working-memory.yaml").unlink()
    mod.main()
    assert not (session / "compact-checkpoint.yaml").exists()
    (row,) = _rows(session)
    assert row["mid_goal"] is False and row["checkpoint"] == "absent"


# ---- call sites ----------------------------------------------------------------------------------


IMPERATIVE = 'echo "[iteration-close] ═══ ITERATION COMPLETE ═══"\n'
RM_CKPT = 'rm -f "$AGENT_DIR/session/iteration-checkpoint.json"\n'


def _close_wiring_problems(text: str) -> list:
    """The primer reads a boundary only after the checkpoint is gone, must print above the imperative
    (which stays the terminal line, return-protocol.md), and must fail open."""
    try:
        body = text[text.index("do_productivity_check() {"):]
        i_rm = body.index(RM_CKPT.strip())
        i_arm = body.index('compaction-primer.sh" arm')
        i_imp = body.index("═══ ITERATION COMPLETE ═══", i_arm)
    except ValueError as exc:
        return [f"missing anchor: {exc}"]
    problems = [] if i_rm < i_arm < i_imp else ["order"]
    line = next(ln for ln in body.splitlines() if 'compaction-primer.sh" arm' in ln)
    if not line.rstrip().endswith("|| true"):
        problems.append("not fail-open")
    return problems


def _precompact_order_ok(src: str) -> bool:
    try:
        return src.index("os.replace(str(tmp), str(CHECKPOINT_PATH))") < src.index('_record_placement(checkpoint["trigger"]')
    except ValueError:
        return False


def test_close_arms_the_primer_after_the_checkpoint_is_deleted_and_above_the_imperative():
    assert _close_wiring_problems(CLOSE.read_text(encoding="utf-8")) == []


def test_the_close_wiring_check_has_teeth():
    """Positive and negative controls on the checker itself, over the real text and never over the
    live file: the loop's own close script is not something to sabotage in place."""
    real = CLOSE.read_text(encoding="utf-8")
    call = next(ln for ln in real.splitlines() if 'compaction-primer.sh" arm' in ln)
    assert real.count(call + "\n") == 1 and real.count(IMPERATIVE) == 1 and real.count(RM_CKPT) == 1
    gone = real.replace(call + "\n", "")
    assert _close_wiring_problems(gone), "a close that never arms the primer must be refused"
    assert "not fail-open" in _close_wiring_problems(real.replace(call, call.replace(" || true", "")))
    after = gone.replace(IMPERATIVE, IMPERATIVE + call + "\n", 1)
    assert _close_wiring_problems(after), "the imperative must stay the terminal line"
    before = gone.replace(RM_CKPT, call + "\n" + RM_CKPT, 1)
    assert "order" in _close_wiring_problems(before), "armed before the checkpoint is deleted reads no boundary"


def test_precompact_records_after_its_own_checkpoint_write():
    src = PRECOMPACT.read_text(encoding="utf-8")
    assert _precompact_order_ok(src)
    call = next(ln for ln in src.splitlines() if '_record_placement(checkpoint["trigger"]' in ln)
    assert not _precompact_order_ok(src.replace(call + "\n", ""))
    atomic = "    # Atomic write (tmp + rename)\n"
    assert src.count(atomic) == 1
    assert not _precompact_order_ok(src.replace(call + "\n", "").replace(atomic, call + "\n" + atomic, 1)), (
        "a recorder that runs before the checkpoint write can cost the slot restore")


# ---- live_flag: the consumer's one reader ( unit 2) ------------------------------------


def test_live_flag_returns_an_unexpired_flag_and_none_from_its_expiry_on(tmp_path):
    m, sd = _load(), _session(tmp_path)
    _budget(sd)
    m.arm(sd, now=NOW, sid="sid-1")
    assert m.live_flag(sd, now=NOW + timedelta(minutes=44))["armed_at"] == NOW.strftime(TS)
    assert m.live_flag(sd, now=NOW + timedelta(minutes=45)) is None, "now >= expires_at is expired"


def test_live_flag_reads_a_missing_unreadable_or_expiry_less_file_as_not_armed(tmp_path):
    m, sd = _load(), _session(tmp_path)
    assert m.live_flag(sd, now=NOW) is None, "absent"
    (sd / FLAG).write_text("{not json", encoding="utf-8")
    assert m.live_flag(sd, now=NOW) is None, "unreadable"
    (sd / FLAG).write_text(json.dumps({"armed_at": NOW.strftime(TS)}), encoding="utf-8")
    assert m.live_flag(sd, now=NOW) is None, "no expires_at is expired by definition"
    (sd / FLAG).write_text(json.dumps(["not", "a", "dict"]), encoding="utf-8")
    assert m.live_flag(sd, now=NOW) is None, "wrong shape"


def test_live_flag_and_the_placement_row_mean_the_same_thing_by_armed(tmp_path):
    """One meaning of armed for the consumer and for the measurement it is judged by."""
    m, sd = _load(), _session(tmp_path)
    ckpt = sd / "iteration-checkpoint.json"
    for minutes in (10, 44, 45, 60):
        _budget(sd)
        m.arm(sd, now=NOW, sid="s")
        when = NOW + timedelta(minutes=minutes)
        want = m.live_flag(sd, now=when) is not None
        assert m.record_compaction(sd, ckpt, sid="s", now=when)["primer_armed"] is want, minutes


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))
