"""learning-gate-cadence: the learning gate's three cadence checks, by script (item 380).

Pins the counter it reads (loop_state's per-close int, never the distinct-goal
counter or a list), the three checks (every 5 closes, the full-cycle verdict,
the every-20 curation scan it runs itself), that an unreadable counter exits 1
and never prints not-due, and the wiring: iteration-close.sh learning-gate calls
it once, and the two digests point at its line instead of the hand-done modulo.
No daemon: the runner is injected.
"""

import importlib.util
import json
import os
import re
import stat
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("lgc", SCRIPTS / "learning-gate-cadence.py")
lgc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lgc)


class P:
    def __init__(self, out, rc=0):
        self.stdout, self.returncode = out, rc


def runner(verdict=None, scan=None, scan_rc=0, ob_rc=0):
    calls = []

    def run(script, *args, **kw):
        calls.append((script, args))
        if script == "reflection-obligation.sh":
            return P(json.dumps(verdict or {"verdict": "skip"}), ob_rc)
        if script == "memory-curation-scan.sh":
            return P(json.dumps(scan or {}), scan_rc)
        raise AssertionError("unexpected call %s" % script)

    return run, calls


def state(closes, productive=0, **extra):
    return dict({"goals_completed_this_session": closes,
                 "productive_goals_this_session": productive}, **extra)


SCAN_OK = {"written": True, "stores": {
    "reasoning-bank": {"n_total": 900, "zero_hit_high_exposure_count": 12, "never_retrieved_count": 340},
    "guardrails": {"n_total": 80, "zero_hit_high_exposure_count": 3, "never_retrieved_count": 41}}}


def test_twenty_closes_runs_the_scan_and_says_ran():
    run, calls = runner(scan=SCAN_OK)
    line, rc = lgc.render(state(20, 9), None, run)
    assert rc == 0, line
    assert [c[0] for c in calls] == ["reflection-obligation.sh", "memory-curation-scan.sh"]
    assert calls[0][1] == ("--productive", "9")
    assert "curation-scan=ran(reasoning-bank zero-hit=12 never=340; guardrails zero-hit=3 never=41)" in line
    assert "periodic-reflection=DUE" in line and "full-cycle=skip" in line
    assert line.startswith("[iteration-close] cadence: closes=20 productive=9 |")
    assert line.endswith("still to do: the 5 reflection questions")


def test_fifteen_productive_fires_the_full_cycle():
    run, calls = runner(verdict={"verdict": "fire", "cadence": 15})
    line, rc = lgc.render(state(15, 15), None, run)
    assert rc == 0
    assert [c[0] for c in calls] == ["reflection-obligation.sh"]
    assert "full-cycle=fire(15 productive)" in line and "curation-scan=not-due" in line
    assert "/review-hypotheses --learn then /reflect --full-cycle" in line
    run, _ = runner(verdict={"verdict": "fire", "cadence": 15, "board_unreadable": True})
    assert "fire(15 productive board unreadable)" in lgc.render(state(16, 15), None, run)[0]


def test_seven_closes_prints_not_due_twice_and_nothing_to_do():
    run, calls = runner()
    line, rc = lgc.render(state(7, 3), None, run)
    assert rc == 0 and [c[0] for c in calls] == ["reflection-obligation.sh"]
    assert line.count("not-due") == 2
    assert line.endswith("still to do: nothing")


def test_defer_names_the_authors_and_asks_nothing():
    run, _ = runner(verdict={"verdict": "defer", "authors": ["bravo", "charlie"], "cadence": 15})
    line, rc = lgc.render(state(8, 15), None, run)
    assert rc == 0 and "full-cycle=defer(bravo,charlie)" in line
    assert line.endswith("still to do: nothing")


def test_reads_the_per_close_int_not_the_distinct_counter():
    # goals_completed (distinct goals) says 20; the per-close int says 7.
    run, calls = runner()
    line, _ = lgc.render(state(7, 2, goals_completed=20, productive_goals=15), None, run)
    assert "closes=7 productive=2" in line and "curation-scan=not-due" in line
    assert calls[0][1] == ("--productive", "2")


def test_unreadable_counter_exits_1_and_never_says_not_due():
    cases = [
        (None, "wm-read exit 1"),
        ({}, "goals_completed_this_session missing"),
        ({"goals_completed_this_session": [1, 2, 3, 4, 5]}, "is a list, not the int counter"),
        ({"goals_completed_this_session": True}, "is a bool"),
        ({"goals_completed_this_session": "10"}, "is a str"),
        ({"goals_completed_this_session": -5}, "negative"),
        ({"goals_completed_this_session": 0}, "this close not counted"),
    ]
    for st, why in cases:
        run, calls = runner()
        line, rc = lgc.render(st, "wm-read exit 1" if st is None else None, run)
        assert rc == 1, (st, line)
        assert "UNREADABLE" in line and why in line, line
        assert "not-due" not in line and "nothing" not in line, line
        assert "check by hand" in line and calls == []


def test_read_loop_state_reasons():
    assert lgc.read_loop_state(lambda *a, **k: P("", 1)) == (None, "wm-read exit 1")
    assert lgc.read_loop_state(lambda *a, **k: P("nope"))[1] == "wm-read output not JSON"
    assert lgc.read_loop_state(lambda *a, **k: P("null"))[1] == "loop_state is NoneType, not an object"
    seen = []
    st, why = lgc.read_loop_state(lambda *a, **k: seen.append(a) or P('{"goals_completed_this_session": 3}'))
    assert why is None and st == {"goals_completed_this_session": 3}
    assert seen == [("wm-read.sh", "loop_state", "--json")]


def test_unreadable_productive_marks_full_cycle_unknown():
    run, calls = runner()
    line, rc = lgc.render({"goals_completed_this_session": 10, "productive_goals_this_session": [1]}, None, run)
    assert rc == 1 and calls == []
    assert "productive=?" in line and "full-cycle=UNKNOWN" in line
    assert "periodic-reflection=DUE" in line


def test_failed_obligation_or_scan_exits_1_with_the_hand_check():
    run, _ = runner(ob_rc=1)
    line, rc = lgc.render(state(3, 15), None, run)
    assert rc == 1 and "full-cycle=UNKNOWN" in line
    assert "reflection-obligation.sh --productive 15 and act on its verdict" in line
    run, _ = runner(scan_rc=1)
    line, rc = lgc.render(state(40, 1), None, run)
    assert rc == 1 and "curation-scan=FAILED" in line and "memory-curation-scan.sh by hand" in line
    run, _ = runner(scan={"written": False, "reason": "both reports failed; slot left as it was",
                          "stores": {"reasoning-bank": {"error": "x"}, "guardrails": {"error": "y"}}})
    line, rc = lgc.render(state(20, 1), None, run)
    assert rc == 0
    assert "ran(reasoning-bank error; guardrails error; not written: both reports failed" in line


def test_main_prints_one_line_and_returns_its_code(monkeypatch, capsys):
    monkeypatch.setattr(lgc, "_run", lambda *a, **k: P("", 2))
    assert lgc.main([]) == 1
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1 and out[0].startswith("[iteration-close] cadence: UNREADABLE (wm-read exit 2)")

    def run(script, *a, **k):
        if script == "wm-read.sh":
            return P(json.dumps(state(4, 1)))
        return P(json.dumps({"verdict": "skip"}))
    monkeypatch.setattr(lgc, "_run", run)
    assert lgc.main([]) == 0
    assert "closes=4" in capsys.readouterr().out
    assert lgc.main(["--bogus"]) == 2
    assert lgc.main(["--selftest"]) == 0


def test_wrapper_follows_the_repo_pattern():
    sh = SCRIPTS / "learning-gate-cadence.sh"
    text = sh.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n#")
    for line in ('set -euo pipefail', 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                 'cd "$PROJECT_ROOT"', 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/learning-gate-cadence.py" "$@"'):
        assert line in text
    if os.name != "nt":
        assert stat.S_IMODE(sh.stat().st_mode) == 0o755
        assert stat.S_IMODE((SCRIPTS / "learning-gate-cadence.py").stat().st_mode) == 0o644


def test_learning_gate_calls_it_once_before_the_checkpoint_on_every_outcome():
    src = (SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8")
    body = src[src.index("do_learning_gate() {"):src.index("# --------------------------- phase: productivity-check")]
    assert body.count("learning-gate-cadence.sh") == 1
    call = body.index('bash "$SCRIPT_DIR/learning-gate-cadence.sh"')
    assert call < body.index('_checkpoint_refresh learning_gate "$GOAL_ID"')
    # not inside the deep-only tree-accuracy block
    assert body.rindex("    fi\n", 0, call) > body.rindex('if [[ "$OUTCOME" == "deep" ]]', 0, call)
    # a worker Body leaves reflection and curation to the reducer, so it is not told they are due
    guard = body.rindex("    if [[", 0, call)
    assert body[guard:call].split("\n")[0] == '    if [[ "${BODY_ROLE:-}" != "worker" ]]; then'
    # learning-gate never bumps the counter it reads (state-update owns it)
    assert "loop-state-bump-counters" not in body


def test_digests_point_at_the_cadence_line():
    digest = (REPO / "core/config/iteration-close-digest.md").read_text(encoding="utf-8")
    gate = digest[digest.index("## § LEARNING-GATE"):digest.index("## After learning-gate")]
    assert "`cadence:` line" in gate and "guard-707" in gate
    assert "% 5" not in gate and "% 20" not in gate and "memory-curation-scan.sh" not in gate
    assert "the 5 reflection questions" in gate and "/reflect --full-cycle" in gate
    assert [int(n) for n in re.findall(r"^(\d)\. \*\*", gate, re.M)] == [1, 2, 3, 4, 5]
    loop = (REPO / "core/config/aspirations-loop-digest.md").read_text(encoding="utf-8")
    p12 = loop[loop.index("Phase 12."):loop.index("Productivity check")]
    assert "+= 1" not in p12 and "cadence: line" in p12
