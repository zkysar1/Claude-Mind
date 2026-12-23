"""Pins gate-refusal notes on the goal ().

THE PROMISE. A refusing gate that holds a goal id also leaves ONE line on that goal, once per
cause, and never changes its own verdict. Three gates are wired: closure-evidence-gate (its
do_verify calls pass --notify-goal; a preflight does not), precondition-net-backoff, and the
goal-duplication refusal as aspirations-add-goal.sh receives it.

Each wiring test fails when its wiring is removed. No test reaches a goal store: the appender
is a stub named in GATE_NOTIFY_APPEND_SCRIPT, and the wrapper runs in a throwaway tree with a
stub _runtime.sh.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
PROJECT_ROOT = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))

from _runtime_bash import bash_cmd  # noqa: E402  (guard-580/581: never bare "bash")
from gates import notify_goal as NG  # noqa: E402

APPENDER = ("import json, os, sys\n"
            "open(os.environ['NOTIFY_LOG'], 'a', encoding='utf-8').write(json.dumps(sys.argv[1:]) + '\\n')\n")


@pytest.fixture
def appender(tmp_path, monkeypatch):
    """A stub goal-field-append: each call is one JSON argv line in the returned reader."""
    stub, log = tmp_path / "appender.py", tmp_path / "notify.log"
    stub.write_text(APPENDER, encoding="utf-8")
    monkeypatch.setenv(NG.APPEND_SCRIPT_ENV, str(stub))
    monkeypatch.setenv("NOTIFY_LOG", str(log))
    monkeypatch.delenv(NG.LIVENESS_PROBE_ENV, raising=False)

    def calls():
        return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    return calls


# ── the helper ──────────────────────────────────────────────────────────────

def test_one_call_one_line_and_no_outcome_row_shape(appender):
    rc = NG.notify_refusal("g-1-01", "some-gate", "cause", "OUTCOME 1: MET is\nnot evidenced")
    assert rc == "told"
    [argv] = appender()
    assert argv[:4] == ["--source", "world", "g-1-01", "progress_note"]
    assert argv[4] == NG.marker_for("some-gate", "cause")
    line = argv[5]
    assert "\n" not in line and "OUTCOME 1:" not in line and "row 1:" in line
    assert line.startswith("GATE REFUSAL (some-gate, ")


def test_the_marker_follows_the_cause():
    assert NG.marker_for("g", "a") == NG.marker_for("g", "a")
    assert NG.marker_for("g", "a") != NG.marker_for("g", "b")
    assert NG.marker_for("g", "a") != NG.marker_for("h", "a")


def test_the_line_is_capped():
    assert len(NG.one_line("x" * 5000)) == NG.MAX_LINE


def test_nothing_is_written_under_pytest_without_a_stub_or_under_a_liveness_probe(monkeypatch, appender):
    monkeypatch.delenv(NG.APPEND_SCRIPT_ENV)
    ran = []
    assert NG.notify_refusal("g-1-01", "g", "c", "t", run=lambda *a, **k: ran.append(a)) == "skipped: under pytest"
    monkeypatch.setenv(NG.LIVENESS_PROBE_ENV, "1")
    assert NG.notify_refusal("g-1-01", "g", "c", "t", run=lambda *a, **k: ran.append(a)) == "skipped: liveness probe"
    assert NG.notify_refusal("not-a-goal", "g", "c", "t") == "skipped: no goal id"
    assert ran == [] and appender() == []


def test_a_failing_or_raising_appender_never_raises(monkeypatch, appender, capsys):
    class _Bad:
        returncode, stderr = 6, "write failed"

    assert NG.notify_refusal("g-1-01", "g", "c", "t", run=lambda *a, **k: _Bad()) == "failed"

    def boom(*a, **k):
        raise OSError("no interpreter")

    assert NG.notify_refusal("g-1-01", "g", "c", "t", run=boom) == "failed"
    assert "was not told" in capsys.readouterr().err


# ── which goal a duplicate refusal names ────────────────────────────────────

def _refusal(*matches, extra_checks=()):
    return {"error": "goal_duplication_blocked",
            "gate_output": {"checks": [{"name": "pending_queue", "passed": False, "matches": list(matches)},
                                       *extra_checks]}}


def _m(goal_id, strategy="title_exact", source="world", **kw):
    return {"goal_id": goal_id, "match_strategy": strategy, "source": source, **kw}


def test_the_first_open_world_match_is_the_target():
    r = _refusal(_m("g-1-01", "origin_signal_completed"), _m("g-1-02", "post_id_twin", status="completed"),
                 _m("g-1-03", source="agent:other"), _m("g-1-04"), _m("g-1-05"))
    assert NG.duplicate_target(r, "me")[:2] == ("g-1-04", "world")


def test_the_filers_own_queue_is_writable_and_another_agents_is_not():
    assert NG.duplicate_target(_refusal(_m("g-1-06", source="agent:me")), "me")[:2] == ("g-1-06", "agent")
    assert NG.duplicate_target(_refusal(_m("g-1-06", source="agent:other")), "me") is None


def test_a_detector_repeat_is_left_to_its_filers_own_fold():
    r = _refusal(_m("g-1-07"), extra_checks=[{"name": "detector_repeat", "passed": False}])
    assert NG.duplicate_target(r, "me") is None


def test_the_refusal_is_found_behind_a_text_prefix():
    body = _refusal(_m("g-1-08"))
    assert NG.duplicate_refusal("[runtime] retrying {not json}\n" + json.dumps(body)) == body
    assert NG.duplicate_refusal(json.dumps({"error": "origin_signal_missing"})) is None


def test_the_cli_tells_the_matched_goal_once(tmp_path, appender):
    f = tmp_path / "refusal.txt"
    f.write_text(json.dumps(_refusal(_m("g-1-09", "structural_overlap"))), encoding="utf-8")
    env = dict(os.environ)
    proc = subprocess.run([sys.executable, str(SCRIPTS / "gates" / "notify_goal.py"), "duplicate",
                           "--refusal-file", str(f)],
                          input=json.dumps({"title": "Idea: a thing", "origin_signal": "idea:x"}),
                          capture_output=True, text=True, env=env, cwd=str(PROJECT_ROOT), timeout=120)
    assert proc.returncode == 0, proc.stderr
    [argv] = appender()
    assert argv[2] == "g-1-09" and "Idea: a thing" in argv[5] and "structural match can be wrong" in argv[5]


def test_a_retried_title_with_a_new_count_is_the_same_cause(appender):
    text = json.dumps(_refusal(_m("g-1-13")))
    for title in ("Investigate: 12 stale claims", "Investigate: 13 stale claims", "Investigate: stale locks"):
        NG.notify_duplicate(text, json.dumps({"title": title}))
    markers = [argv[4] for argv in appender()]
    assert markers[0] == markers[1] != markers[2], markers


# ── wiring 1: closure-evidence-gate ─────────────────────────────────────────

GOAL = {"id": "g-1-10", "status": "in-progress", "title": "t",
        "verification": {"outcomes": ["A note file is written"]}}
NOTE = "OUTCOME 1: MET — wrote world/knowledge/n.md (2 KB)."


def _close_gate(tmp_path, *args, make_file=False):
    world, meta = tmp_path / "world", tmp_path / "meta"
    (world / "knowledge").mkdir(parents=True, exist_ok=True)
    meta.mkdir(exist_ok=True)
    if make_file:
        (world / "knowledge" / "n.md").write_text("x" * 2048, encoding="utf-8")
    gj = tmp_path / "goal.json"
    gj.write_text(json.dumps({**GOAL, "outcome_note": NOTE}), encoding="utf-8")
    env = dict(os.environ)
    env.update({"MIND_WORLD": str(world), "MIND_META": str(meta), "MIND_AGENT": "testagent",
                "STORAGE_BACKEND": "local", "CLOSURE_EVIDENCE_LEDGER_DIR": str(tmp_path)})
    return subprocess.run([sys.executable, str(SCRIPTS / "closure-evidence-gate.py"), "--goal", GOAL["id"],
                           "--source", "world", "--goal-json", str(gj), *args], cwd=str(PROJECT_ROOT),
                          env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)


def test_a_refused_close_tells_the_goal_once(tmp_path, appender):
    proc = _close_gate(tmp_path, "--notify-goal")
    assert proc.returncode == 3, proc.stderr
    [argv] = appender()
    assert argv[2] == "g-1-10" and "closure-evidence-gate" in argv[5] and "a close was refused" in argv[5]
    assert json.loads(proc.stdout.strip().splitlines()[-1])["decision"] == "block"


def test_a_preflight_shaped_refusal_and_a_passing_close_tell_nobody(tmp_path, appender):
    assert _close_gate(tmp_path).returncode == 3                              # no --notify-goal
    assert _close_gate(tmp_path, "--notify-goal", make_file=True).returncode == 0  # passes
    assert appender() == []


def test_both_do_verify_calls_of_the_gate_pass_notify_goal():
    text = (SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8")
    calls = re.findall(r'^\s*(?:args|_ceg_args)=\(--goal "\$GOAL_ID" --source "\$SOURCE" --summary-stdin[^\n]*\)$',
                       text, re.M)
    assert len(calls) == 2, calls
    assert all("--notify-goal" in c for c in calls), calls


# ── wiring 2: precondition-net-backoff ──────────────────────────────────────

def _load_pcs():
    spec = importlib.util.spec_from_file_location("goal_precondition_set_notify",
                                                  SCRIPTS / "goal-precondition-set.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Res:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


def _run_pcs(monkeypatch, *flags):
    pcs = _load_pcs()
    now = dt.datetime.now().replace(microsecond=0)
    goal = {"id": "g-1-11", "status": "pending", "title": "t", "priority": "MEDIUM", "description": "d",
            "verification": {"outcomes": ["o"], "checks": [], "preconditions": []},
            "release_negatives": [{"kind": "not-due", "at": now.isoformat()}]}

    def store(argv, input=None, **kw):
        assert "aspirations-query.sh" in " ".join(str(a) for a in argv), argv  # a refusal writes nothing
        return _Res(json.dumps([goal]))

    entry = {"type": "command_succeeds", "id": "pc-wait", "description": "a wait",
             "command": "bash probe.sh --safety-after " + (now + dt.timedelta(hours=1)).isoformat()}
    monkeypatch.setattr(pcs._gfa, "_run", store)
    monkeypatch.setattr(pcs, "_evaluate", lambda e: {"passed": False, "evaluable": True, "reason": "stub"})
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(entry)))
    with pytest.raises(SystemExit) as exc:
        pcs.main(["--source", "world", goal["id"], "--entry-stdin", *flags])
    return pcs, exc.value.code


def test_a_backoff_refusal_tells_the_goal_and_a_dry_run_does_not(monkeypatch, appender, capsys):
    pcs, code = _run_pcs(monkeypatch, "--dry-run")
    assert code == pcs.RC_NET_BACKOFF and appender() == []
    pcs, code = _run_pcs(monkeypatch)
    assert code == pcs.RC_NET_BACKOFF
    [argv] = appender()
    assert argv[2] == "g-1-11" and "precondition-net-backoff" in argv[5] and "pc-wait" in argv[5]


# ── wiring 3: a duplicate refusal as aspirations-add-goal.sh receives it ────

STUB_RUNTIME = r'''#!/usr/bin/env bash
# Stub of core/scripts/_runtime.sh: answers one canned 4xx on stderr, as rt_curl does.
rt_python_launcher() { printf '%s' "$STUB_PYTHON"; }
rt_call() { printf '%s' "$STUB_RESPONSE" >&2; return 2; }
rt_try_autospawn() { return 1; }
rt_no_daemon_error() { echo "stub: no daemon" >&2; exit 1; }
'''

STUB_HELPER = ("import json, os, sys\n"
               "json.dump({'argv': sys.argv[1:], 'refusal': open(sys.argv[3], encoding='utf-8').read(),\n"
               "           'body': sys.stdin.read()}, open(os.environ['NOTIFY_LOG'], 'w', encoding='utf-8'))\n")


def _add_goal(tmp_path, response, body):
    scripts = tmp_path / "core" / "scripts"
    (scripts / "gates").mkdir(parents=True, exist_ok=True)
    for name in ("aspirations-add-goal.sh", "_argv_strict.sh"):
        shutil.copy(SCRIPTS / name, scripts / name)
    (scripts / "_runtime.sh").write_text(STUB_RUNTIME, encoding="utf-8")
    (scripts / "gates" / "notify_goal.py").write_text(STUB_HELPER, encoding="utf-8")
    log = tmp_path / "helper.json"
    log.unlink(missing_ok=True)
    env = {k: v for k, v in os.environ.items() if k != "BODY_ROLE"}
    env.update(STUB_PYTHON=sys.executable, STUB_RESPONSE=response, NOTIFY_LOG=str(log), STORAGE_BACKEND="local")
    r = subprocess.run(bash_cmd(scripts / "aspirations-add-goal.sh", "asp-1"), input=body,
                       capture_output=True, text=True, env=env, timeout=60)
    return r, (json.loads(log.read_text(encoding="utf-8")) if log.exists() else None)


def test_the_wrapper_hands_a_duplicate_refusal_to_the_helper_and_keeps_its_own_output(tmp_path):
    response = json.dumps(_refusal(_m("g-1-12")))
    body = json.dumps({"title": "Idea: again"})
    r, seen = _add_goal(tmp_path, response, body)
    assert r.returncode == 1 and response in r.stderr and r.stdout == ""
    assert seen["argv"][:2] == ["duplicate", "--refusal-file"]
    assert seen["refusal"] == response and seen["body"] == body


def test_the_wrapper_calls_nothing_for_another_refusal(tmp_path):
    response = json.dumps({"error": "origin_signal_missing"})
    r, seen = _add_goal(tmp_path, response, "{}")
    assert r.returncode == 1 and response in r.stderr and seen is None
