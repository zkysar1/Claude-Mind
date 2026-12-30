"""Tests for execute-open.py: runners are injected, no probe, push or registry read runs."""
import importlib.util
import json
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "execute-open.py"
spec = importlib.util.spec_from_file_location("execute_open", SCRIPT)
eo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eo)


class Runner:
    def __init__(self, out=None, fail=()):
        self.calls, self.fail = [], set(fail)
        self.out = {"target-state-probe.sh": json.dumps({"probe": {"verdict": "absent"}, "summary": "s"}),
                    "load-conventions.sh": "", "iteration-push.sh": "",
                    "unblock-intake-probe.sh": json.dumps({"status": "skipped"}),
                    "forged-skill-surface.py": "FORGED SKILLS ALREADY EXIST\n/a — b\n"}
        self.out.update(out or {})

    def __call__(self, script, *args):
        self.calls.append((script, args))
        if script in self.fail:
            raise OSError("boom")
        return subprocess.CompletedProcess([], 0, self.out[script], "")


def test_runs_five_steps_in_order_with_fixed_flags(tmp_path):
    r = Runner()
    out, say = eo.open_goal("g-1-1", "agent", tmp_path, run=r)
    assert [c[0] for c in r.calls] == ["target-state-probe.sh", "load-conventions.sh",
                                       "iteration-push.sh", "unblock-intake-probe.sh",
                                       "forged-skill-surface.py"]
    assert r.calls[0][1] == ("--goal-id", "g-1-1", "--output", "json")
    assert r.calls[2][1] == ("--no-push",)
    assert r.calls[3][1] == ("--goal-id", "g-1-1", "--source", "agent")
    assert out["target_state"]["verdict"] == "absent" and out["errors"] == {}
    assert out["pre_execution"] == {"convention": "absent"}
    assert say == ["FORGED SKILLS ALREADY EXIST\n/a — b"]


def test_forged_menu_call_carries_no_goal_argument(tmp_path):
    """The seam test_forged_skill_surface pins: the whole registry, never per goal."""
    r = Runner()
    eo.open_goal("g-1-2", "world", tmp_path, run=r)
    forged = [a for s, a in r.calls if s == "forged-skill-surface.py"]
    assert forged == [()] and eo.FORGED_ARGS == ()


def test_present_convention_and_already_present_are_surfaced(tmp_path):
    (tmp_path / "conventions").mkdir()
    (tmp_path / "conventions" / "pre-execution.md").write_text("steps\n")
    r = Runner(out={"target-state-probe.sh": json.dumps(
        {"probe": {"verdict": "already_present"}, "summary": "foo() in x.py"})})
    out, say = eo.open_goal("g-1-3", "world", tmp_path, run=r)
    assert out["pre_execution"]["convention"] == "present"
    assert any("already_present: foo() in x.py" in s for s in say)
    assert any("pre-execution.md" in s for s in say)


def test_unblock_lines():
    assert "probable-fix-landed (verify-and-close; signals: ['a', 'b'])" in eo.unblock_line(
        {"status": "probable-fix-landed", "recommendation": "verify-and-close", "signals": ["a", "b", "c"]})
    assert "inconclusive (too fresh)" in eo.unblock_line({"status": "inconclusive", "skip_reason": "too fresh"})
    assert eo.unblock_line({"status": "skipped"}) is None


def test_every_step_fails_open(tmp_path):
    r = Runner(fail={"target-state-probe.sh", "iteration-push.sh", "unblock-intake-probe.sh"})
    out, _ = eo.open_goal("g-1-4", "world", tmp_path, run=r)
    assert out["target_state"]["verdict"] == "unknown"
    assert set(out["errors"]) == {"target_state", "integrate", "unblock_intake"}
    assert out["forged_skills"]["printed"]


def test_bad_args():
    assert eo.main(["--goal", "g"]) == 2


class TreeRunner(Runner):
    """Runner whose load-tree-summary.sh answer is (rc, stdout, stderr), or raises."""
    def __init__(self, tree):
        super().__init__()
        self.tree = tree

    def __call__(self, script, *args):
        if script != "load-tree-summary.sh":
            return super().__call__(script, *args)
        self.calls.append((script, args))
        if isinstance(self.tree, Exception):
            raise self.tree
        return subprocess.CompletedProcess([], *self.tree)


def test_tree_summary_flag_absent_runs_no_sixth_call(tmp_path):
    r = TreeRunner((0, "/x\n", ""))
    out, say = eo.open_goal("g-1-5", "agent", tmp_path, run=r)
    assert "load-tree-summary.sh" not in [c[0] for c in r.calls] and len(r.calls) == 5
    assert "tree_summary" not in out and not any("tree-summary" in s for s in say)


def test_tree_summary_path_is_handed_over(tmp_path):
    summary = tmp_path / "_summary.json"
    summary.write_text('{"nodes": []}')
    r = TreeRunner((0, f"{summary}\n", ""))
    out, say = eo.open_goal("g-1-6", "agent", tmp_path, run=r, tree_summary=True)
    assert r.calls[-1] == ("load-tree-summary.sh", ())
    assert out["tree_summary"] == {"status": "read", "rc": 0, "path": str(summary)}
    assert say[-1] == f"▸ tree-summary: Read {summary}; Step 1: skip load-tree-summary.sh"
    assert out["errors"] == {}


def test_tree_summary_empty_output_means_in_context(tmp_path):
    out, say = eo.open_goal("g-1-7", "agent", tmp_path, run=TreeRunner((0, "", "")), tree_summary=True)
    assert out["tree_summary"]["status"] == "in_context"
    assert say[-1] == "▸ tree-summary: in context; Step 1: skip load-tree-summary.sh"


def test_tree_summary_failure_says_not_loaded_and_keeps_the_fallback(tmp_path):
    empty = tmp_path / "empty.json"
    empty.write_text("")
    for tree, why in (((1, "", "tree-read failed\nboom"), "rc 1: boom"),
                      (OSError("no bash"), "rc None: no bash"),
                      ((0, f"{tmp_path / 'gone.json'}\n", ""), "missing or empty"),
                      ((0, f"{empty}\n", ""), "missing or empty"),
                      ((0, "/a\n/b\n", ""), "2 lines of output")):
        out, say = eo.open_goal("g-1-8", "agent", tmp_path, run=TreeRunner(tree), tree_summary=True)
        assert out["tree_summary"]["status"] == "not_loaded" and why in out["errors"]["tree_summary"]
        assert say[-1].startswith("▸ tree-summary: not loaded (") and why in say[-1]
        assert say[-1].endswith("Step 1 runs load-tree-summary.sh") and "Read" not in say[-1]
        assert out["forged_skills"]["printed"]   # the other steps are untouched


def test_main_passes_the_flag_and_exits_zero(tmp_path, monkeypatch, capsys):
    import sys
    import types
    seen = []
    monkeypatch.setitem(sys.modules, "_paths", types.SimpleNamespace(WORLD_DIR=str(tmp_path)))
    monkeypatch.setattr(eo, "open_goal", lambda *a, **k: (seen.append(k), ({"tree_summary": {}}, []))[1])
    assert eo.main(["--goal", "g", "--source", "agent", "--tree-summary"]) == 0
    assert eo.main(["--goal", "g", "--source", "agent"]) == 0
    assert seen == [{"tree_summary": True}, {"tree_summary": False}]


def test_digest_step1_skips_only_on_the_flag_and_keeps_the_fallback():
    digest = (SCRIPT.parents[1] / "config" / "execute-protocol-digest.md").read_text(encoding="utf-8")
    assert "--source {source} [--tree-summary if no ENV_PREFIX]" in digest
    assert "# Step 1: Tree index, unless 3.9 said skip\nBash: load-tree-summary.sh" in digest


# --- step 6, --inbound: Phase 3.97's inbound-signal-sweep.sh, same command and arguments ---

SWEEP = "inbound-signal-sweep.sh"


class SweepRunner(TreeRunner):
    """Runner whose inbound-signal-sweep.sh answer is (rc, stdout, stderr), or raises."""
    def __init__(self, sweep, tree=(0, "", "")):
        super().__init__(tree)
        self.sweep = sweep

    def __call__(self, script, *args):
        if script != SWEEP:
            return super().__call__(script, *args)
        self.calls.append((script, args))
        if isinstance(self.sweep, Exception):
            raise self.sweep
        return subprocess.CompletedProcess([], *self.sweep)


def _sweep_json(signals=(), errors=()):
    return json.dumps({"goal": "g-2-1", "signals": list(signals), "count": len(signals),
                       "errors": list(errors)}, indent=1)


def test_inbound_flag_absent_runs_no_sweep(tmp_path):
    r = SweepRunner((0, _sweep_json(), ""))
    out, say = eo.open_goal("g-2-1", "agent", tmp_path, run=r, tree_summary=True)
    assert SWEEP not in [c[0] for c in r.calls] and len(r.calls) == 6
    assert "inbound" not in out and not any("INBOUND" in s for s in say)


def test_inbound_runs_the_sweep_with_the_skills_arguments_before_tree_summary(tmp_path):
    body = _sweep_json()
    r = SweepRunner((0, body, ""))
    out, say = eo.open_goal("g-2-1", "agent", tmp_path, run=r, tree_summary=True,
                            inbound=("infra ops", "g-9-3,g-2-2"))
    assert [c[0] for c in r.calls][-3:] == ["forged-skill-surface.py", SWEEP, "load-tree-summary.sh"]
    assert (SWEEP, ("--goal", "g-2-1", "--category", "infra ops", "--blocked-by", "g-9-3,g-2-2")) in r.calls
    assert out["inbound"] == {"status": "read", "rc": 0, "count": 0}
    assert "inbound" not in out["errors"]
    part = next(s for s in say if s.startswith("▸ INBOUND"))
    assert part == "▸ INBOUND (rc 0): count 0\n" + body   # the JSON whole, under its exit code


def test_inbound_empty_arguments_are_passed_through(tmp_path):
    r = SweepRunner((0, _sweep_json(), ""))
    eo.open_goal("g-2-1", "world", tmp_path, run=r, inbound=("", ""))
    assert r.calls[-1] == (SWEEP, ("--goal", "g-2-1", "--category", "", "--blocked-by", ""))


def test_inbound_signals_are_counted_and_printed_whole(tmp_path):
    sig = [{"type": "board_post", "id": "p1", "author": "bravo", "text": "x"},
           {"type": "partner_overlap", "agent": "bravo", "goal_id": "g-2-9", "text": "y"}]
    body = json.dumps({"goal": "g-2-1", "signals": sig, "count": 2, "errors": [],
                       "query": "q", "retrieved": {"guardrails": []}}, indent=1)
    out, say = eo.open_goal("g-2-1", "agent", tmp_path, run=SweepRunner((0, body, "")),
                            inbound=("c", ""))
    assert out["inbound"]["count"] == 2 and say[-1] == "▸ INBOUND (rc 0): count 2\n" + body


def test_inbound_probe_errors_are_not_a_clean_result(tmp_path):
    body = _sweep_json(errors=["board-read.sh: exit 1: store unreadable"])
    out, say = eo.open_goal("g-2-1", "agent", tmp_path, run=SweepRunner((0, body, "")),
                            inbound=("c", ""))
    assert out["inbound"] == {"status": "unknown", "rc": 0, "count": 0}
    assert "board-read.sh: exit 1" in out["errors"]["inbound"]
    head, _, rest = say[-1].partition("\n")
    assert head.startswith("▸ INBOUND (rc 0): not run/unknown (1 error(s) under errors")
    assert "count 0" not in head and "by hand" not in head and rest == body


def test_inbound_failures_say_not_run_and_hand_back_to_phase_3_97(tmp_path):
    for sweep, why in ((OSError("no bash"), "rc None: no bash"),
                       ((2, "", "usage: inbound-signal-sweep.sh\nerror: --goal required"),
                        "rc 2: error: --goal required"),
                       ((1, "", ""), "rc 1: no stderr"),
                       ((0, "", ""), "no JSON object"),
                       ((0, "Traceback (most recent call last)\n", ""), "no JSON object"),
                       ((0, "[]", ""), "no JSON object"),
                       ((0, json.dumps({"signals": []}), ""), "no count matching"),
                       ((0, json.dumps({"signals": [{}], "count": 0, "errors": []}), ""),
                        "no count matching")):
        out, say = eo.open_goal("g-2-1", "agent", tmp_path, run=SweepRunner(sweep),
                                inbound=("c", ""))
        assert out["inbound"]["status"] == "not_run" and "count" not in out["inbound"]
        assert why in out["errors"]["inbound"]
        head = say[-1].splitlines()[0]
        assert head.startswith("▸ INBOUND (rc ") and "not run/unknown (" in head and why in head
        assert head.endswith("; Phase 3.97 runs inbound-signal-sweep.sh by hand")
        assert out["forged_skills"]["printed"]   # the other steps are untouched
    _, say = eo.open_goal("g-2-1", "agent", tmp_path, run=SweepRunner((0, "oops\n", "")),
                          inbound=("c", ""))
    assert say[-1].endswith("by hand\noops")   # what it printed is still shown whole


def test_main_passes_inbound_only_with_the_flag(tmp_path, monkeypatch):
    import sys
    import types
    seen = []
    monkeypatch.setitem(sys.modules, "_paths", types.SimpleNamespace(WORLD_DIR=str(tmp_path)))
    monkeypatch.setattr(eo, "open_goal", lambda *a, **k: (seen.append(k), ({}, []))[1])
    assert eo.main(["--goal", "g", "--source", "agent", "--inbound", "--category", "c",
                    "--blocked-by", "g-1-1,g-1-2"]) == 0
    assert eo.main(["--goal", "g", "--source", "agent", "--inbound"]) == 0
    assert eo.main(["--goal", "g", "--source", "agent", "--category", "c"]) == 2
    assert eo.main(["--goal", "g", "--source", "agent", "--blocked-by", ""]) == 2
    assert seen == [{"tree_summary": False, "inbound": ("c", "g-1-1,g-1-2")},
                    {"tree_summary": False, "inbound": ("", "")}]


def test_skill_passes_inbound_with_phase_3_97s_arguments_and_keeps_the_fallback():
    root = SCRIPT.parents[2]
    skill = (root / ".claude" / "skills" / "aspirations-execute" / "SKILL.md").read_text(encoding="utf-8")
    args = '--category "{goal.category}" --blocked-by "{goal.blocked_by joined by ,}"'
    opener = [ln for ln in skill.splitlines() if ln.startswith("Bash:") and "execute-open.sh" in ln]
    want = ("Bash: ${ENV_PREFIX} bash core/scripts/execute-open.sh --goal {goal.id} "
            f"--source {{source}} [--inbound {args} if no ENV_PREFIX]")
    assert opener == [want]
    phase = skill[skill.index("## Phase 3.97"):skill.index("## Phase 4:")]
    assert f"Bash: bash core/scripts/inbound-signal-sweep.sh --goal {{goal.id}} {args}\n" in phase
    assert "▸ INBOUND" in phase and '"by hand"' in phase
    digest = (root / "core" / "config" / "execute-protocol-digest.md").read_text(encoding="utf-8")
    assert "--inbound" not in digest   # the digest path, where 3.97 never ran, gains no sweep


def test_child_wrappers_do_not_inherit_msys_no_pathconv(tmp_path, monkeypatch):
    """A child wrapper that inherits it hands its /c/... script path to Windows python
    unconverted (rb-103455). Only a real child shows it: the Runner above is a fake."""
    (tmp_path / "show.sh").write_text('printf "%s" "${MSYS_NO_PATHCONV-unset}"\n')
    for name in list(os.environ):  # guard-100063: the child gets an env built from nothing
        if name != "PATH":
            monkeypatch.delenv(name)
    monkeypatch.setenv("MSYS_NO_PATHCONV", "1")
    monkeypatch.setattr(eo, "SCRIPT_DIR", tmp_path)
    assert eo._run("show.sh").stdout == "unset"
