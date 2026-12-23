"""Tests for loop-tail.py: runners are injected, no session state is read or written."""
import importlib.util
import json
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "loop-tail.py"
spec = importlib.util.spec_from_file_location("loop_tail", SCRIPT)
lt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lt)

FIRE = {"fire": True, "reasons": ["cadence"], "args": "--backlog", "tight_zone_skip": False}
NOT_DUE = {"fire": False, "reasons": [], "args": "", "tight_zone_skip": False}
BANNER = "CTX: raw 40% | of-autocompact 50% | zone normal | to-compact 1 tokens | env defaults | updated x (3 s ago)"


def cp(rc, out="", err=""):
    return subprocess.CompletedProcess([], rc, out, err)


def runner(stop=cp(1), tree=None, evolve=cp(1, "noop: evolution fresh 1.0h < cadence 12h\n"),
           banner=cp(0, BANNER + "\n"), state=cp(0, "RUNNING\n"), calls=None):
    calls = [] if calls is None else calls
    tree = cp(1, json.dumps(NOT_DUE) + "\n") if tree is None else tree
    table = {"session-signal-exists.sh": stop, "tree-maintain-cadence.sh": tree,
             "evolution-cadence-check.sh": evolve, "context-budget-banner.sh": banner,
             "session-state-get.sh": state}

    def run(script, *args):
        calls.append(script)
        if script == "session-signal-exists.sh":
            assert args == ("stop-requested",)
        else:
            assert args == ()
        got = table[script]
        if isinstance(got, Exception):
            raise got
        return got
    return run


def test_stop_runs_nothing_else_and_exits_10(capsys):
    calls = []
    assert lt.main([], run=runner(stop=cp(0), calls=calls)) == 10
    assert calls == ["session-signal-exists.sh"]
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("STOP: requested")
    assert json.loads(out[-1]) == {"stop": "requested"} and len(out) == 2


def test_all_clear_runs_in_order_without_banner(capsys):
    calls = []
    assert lt.main([], run=runner(calls=calls)) == 0
    assert calls == ["session-signal-exists.sh", "tree-maintain-cadence.sh",
                     "evolution-cadence-check.sh", "session-state-get.sh"]
    out = capsys.readouterr().out.splitlines()
    assert [l.split(":")[0] for l in out[:-1]] == ["STOP", "TREE", "EVOLVE", "STATE"]
    assert out[0] == "STOP: no [session-signal-exists.sh]"
    assert out[1] == "TREE: not-due [tree-maintain-cadence.sh]"
    assert out[2].startswith("EVOLVE: noop noop: evolution fresh")
    assert out[3] == "STATE: RUNNING [session-state-get.sh]"
    rec = json.loads(out[-1])
    assert rec["stop"] == "no" and rec["tree"]["verdict"] == "not-due" and rec["state"] == "RUNNING"
    assert "banner" not in rec


def test_tree_fire_prints_args_reasons_and_banner():
    rec, say, _ = lt.tail(runner(tree=cp(0, json.dumps(FIRE) + "\n")))
    assert say[1] == ("TREE: fire --backlog (reasons: cadence; tight_zone_skip=false) "
                      "[tree-maintain-cadence.sh]")
    assert BANNER in say and rec["banner"] == BANNER
    no_args = dict(FIRE, args="", reasons=["cadence", "debt_floor"])
    _, say, _ = lt.tail(runner(tree=cp(0, json.dumps(no_args))))
    assert say[1].startswith("TREE: fire (reasons: cadence,debt_floor;")


def test_tree_rc2_and_bad_output_are_errors_never_not_due():
    err = {"fire": None, "error": "tree-read.sh --debt rc=3: boom"}
    rec, say, _ = lt.tail(runner(tree=cp(2, json.dumps(err))))
    assert say[1] == "TREE: error tree-read.sh --debt rc=3: boom [tree-maintain-cadence.sh]"
    assert rec["tree"]["verdict"] == "error" and rec["tree"]["rc"] == 2
    for bad in (cp(1, "not json", "trace"), cp(0, ""), cp(0, json.dumps(NOT_DUE)),
                cp(127, "", "bash: no such file"), RuntimeError("spawn failed")):
        rec, say, _ = lt.tail(runner(tree=bad))
        assert say[1].startswith("TREE: error ") and "not-due" not in say[1], (bad, say)
        assert rec["tree"]["verdict"] == "error"
    _, say, _ = lt.tail(runner(tree=RuntimeError("spawn failed")))
    assert "spawn failed" in say[1]


def test_evolve_rc_map_and_stderr_passthrough(capsys):
    rec, say, err = lt.tail(runner(evolve=cp(0, "fire: evolution stale 13.0h >= cadence 12h\n")))
    assert say[2] == "EVOLVE: fire fire: evolution stale 13.0h >= cadence 12h [evolution-cadence-check.sh]"
    assert rec["evolve"]["verdict"] == "fire" and BANNER in say
    warn = "evolution-cadence-check: unparseable last_evolution_at_time='x' — fail-open noop"
    rec, say, err = lt.tail(runner(evolve=cp(1, "", warn + "\n")))
    assert say[2] == "EVOLVE: noop [evolution-cadence-check.sh]" and err == [warn]
    assert not any(l.startswith(("CTX:", "BANNER:")) for l in say)
    rec, say, _ = lt.tail(runner(evolve=cp(127, "", "")))
    assert say[2].startswith("EVOLVE: noop rc=127") and rec["evolve"]["verdict"] == "noop"
    lt.main([], run=runner(evolve=cp(1, "", warn + "\n")))
    assert warn in capsys.readouterr().err


def test_banner_runs_only_on_a_fire_and_a_failed_banner_is_no_banner():
    calls = []
    lt.tail(runner(calls=calls))
    assert "context-budget-banner.sh" not in calls
    rec, say, _ = lt.tail(runner(tree=cp(0, json.dumps(FIRE)), banner=cp(1, "", "KeyError: zone")))
    assert any(l.startswith("BANNER: error rc=1: KeyError: zone") for l in say)
    assert not any(l.startswith("CTX:") for l in say) and rec["banner"] is None
    assert say[-1].startswith("STATE: RUNNING")


def test_failed_stop_probe_does_not_short_circuit():
    for bad in (cp(2, "", "ERROR: Invalid signal name"), OSError("no bash")):
        calls = []
        rec, say, _ = lt.tail(runner(stop=bad, calls=calls))
        assert say[0].startswith("STOP: unknown (rc=") and rec["stop"] == "unknown"
        assert calls[-1] == "session-state-get.sh" and len(calls) == 4
    assert lt.main([], run=runner(stop=cp(2))) == 0


def test_missing_agent_reads_as_no_stop_and_state_prints_what_it_printed():
    rec, say, _ = lt.tail(runner(stop=cp(1, "", "Error: no agent active"), state=cp(0, "NO_AGENT\n")))
    assert rec["stop"] == "no" and say[-1] == "STATE: NO_AGENT [session-state-get.sh]"
    rec, say, _ = lt.tail(runner(state=cp(1, "", "tr: read error")))
    assert say[-1] == ("STATE: ? (rc=1: tr: read error; not a state, read it again before any BREAK)"
                       " [session-state-get.sh]")
    rec, say, _ = lt.tail(runner(state=cp(0, "\n")))  # an empty state file: rc 0, nothing said
    assert say[-1].startswith("STATE: ? (rc=0: no output; not a state") and rec["state_error"]


def test_one_failure_never_hides_another():
    err = {"fire": None, "error": "aspirations.yaml maintenance_cadence.tree_maintain: KeyError"}
    rec, say, _ = lt.tail(runner(tree=cp(2, json.dumps(err)), evolve=cp(0, "fire: unset\n"),
                                 state=RuntimeError("gone")))
    heads = [l.split(" ")[0] for l in say]
    assert heads == ["STOP:", "TREE:", "EVOLVE:", "CTX:", "STATE:"]
    assert say[1].startswith("TREE: error") and say[2].startswith("EVOLVE: fire")
    assert say[4].startswith("STATE: ? (rc=None: session-state-get.sh could not run: gone; not a state")


def test_a_line_is_out_before_the_next_probe_runs(capsys):
    # The tree scan can outlast the caller's timeout: what is known by then must be out.
    inner, seen = runner(), {}

    def run(script, *args):
        seen[script] = capsys.readouterr().out
        return inner(script, *args)

    assert lt.main([], run=run) == 0
    assert seen["tree-maintain-cadence.sh"].startswith("STOP: no")
    assert seen["evolution-cadence-check.sh"].startswith("TREE: not-due")
    last = capsys.readouterr().out.splitlines()
    assert last[0].startswith("STATE: RUNNING") and json.loads(last[1])["stop"] == "no" and len(last) == 2


def test_an_error_of_several_lines_stays_on_its_probes_line():
    err = {"fire": None, "error": "while scanning\n  in line 3\nTREE: fire"}
    _, say, _ = lt.tail(runner(tree=cp(2, json.dumps(err))))
    assert say[1] == "TREE: error while scanning in line 3 TREE: fire [tree-maintain-cadence.sh]"


def test_takes_no_arguments():
    assert lt.main(["--x"]) == 2


def test_wrapper_follows_the_repo_pattern():
    sh = SCRIPT.with_suffix(".sh").read_text(encoding="utf-8").splitlines()
    assert sh[0] == "#!/usr/bin/env bash"
    assert 'exec python3 "$CORE_ROOT/scripts/loop-tail.py" "$@"' == sh[-1]
    assert "set -euo pipefail" in sh and 'cd "$PROJECT_ROOT"' in sh
