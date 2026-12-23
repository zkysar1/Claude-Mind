"""plateau-redirect-plan: the mechanical half of /aspirations-evolve Step 1.5.

Every test injects the command runner, so none reads the aspiration store or
runs a real trajectory, archive or goal-add.
"""
import importlib.util
import io
import json
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "plateau-redirect-plan.py"
CMD_SH = SCRIPTS / "plateau-redirect-plan.sh"
SKILL = REPO / ".claude" / "skills" / "aspirations-evolve" / "SKILL.md"

spec = importlib.util.spec_from_file_location("plateau_redirect_plan", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def asp(aid, done, total, recurring=False):
    return {"id": aid, "title": "T " + aid, "progress": {"completed_goals": done, "total_goals": total},
            "goals": [{"id": aid + "-g", "recurring": recurring}]}


def traj(**kw):
    d = {"plateau_detected": False, "diminishing_returns": False, "goals_since_inflection": 0,
         "current_velocity": 0.1, "summary": "S", "primary_category": "cat", "last_inflection_point": None}
    d.update(kw)
    return d


class Store:
    def __init__(self, world, agent, trajs, fail=None, flat=False):
        self.world, self.agent, self.trajs, self.fail, self.flat = world, agent, trajs, fail, flat
        self.calls = []

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script, args, stdin))
        if script == self.fail:
            return 1, "", "boom"
        if script == "aspirations-read.sh":
            return 0, json.dumps(self.world if args[1] == "world" else self.agent), ""
        if script == "aspiration-trajectory.sh":
            if len(args) == 1:
                return 0, json.dumps(self.trajs[args[0]]), ""
            return 0, json.dumps({a: self.trajs[a] for a in args}), ""
        return 0, "g-1-1\n", ""


def run_main(store, *argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = m.main(list(argv), run=store)
    return rc, json.loads(buf.getvalue())


def test_routes_each_case_and_skips_the_young_ones():
    world = [asp("asp-1", 20, 30), asp("asp-2", 20, 30, recurring=True), asp("asp-3", 9, 30),
             asp("asp-4", 9, 10), asp("asp-5", 2, 30)]
    trajs = {"asp-1": traj(plateau_detected=True, goals_since_inflection=10,
                           last_inflection_point={"goal_id": "g-1-3", "description": "d"}),
             "asp-2": traj(plateau_detected=True, goals_since_inflection=12),
             "asp-3": traj(plateau_detected=True, goals_since_inflection=4),
             "asp-4": traj(diminishing_returns=True)}
    s = Store(world, [], trajs)
    rc, r = run_main(s)
    assert rc == 0 and r["qualifying"] == ["asp-1", "asp-2", "asp-3", "asp-4"]
    by = {a["id"]: a for a in r["actions"]}
    assert by["asp-1"]["action"] == "redirect" and by["asp-1"]["archive"] is True
    assert "Last inflection at g-1-3: d" in by["asp-1"]["log"]
    assert "after 10 goals" in by["asp-1"]["plan_context"]
    assert by["asp-2"]["archive"] is False and "contains recurring goals" in by["asp-2"]["log"][-1]
    assert by["asp-3"]["action"] == "explore" and by["asp-3"]["goal"]["priority"] == "HIGH"
    assert by["asp-3"]["goal"]["origin_signal"] == "investigate:asp-3"
    assert by["asp-3"]["goal"]["category"] == "cat"
    assert [n["id"] for n in r["noted"]] == ["asp-4"]  # 9/10 is past 0.80: no goal
    # one batch trajectory call, and nothing written without --apply
    assert [c[0] for c in s.calls].count("aspiration-trajectory.sh") == 1
    assert not any(c[0] in ("aspirations-complete.sh", "aspirations-add-goal.sh") for c in s.calls)


def test_diminishing_below_080_adds_the_medium_goal():
    s = Store([], [asp("asp-7", 6, 20)], {"asp-7": traj(diminishing_returns=True)})
    rc, r = run_main(s)
    a = r["actions"][0]
    assert a["action"] == "diminishing" and a["goal"]["priority"] == "MEDIUM" and a["source"] == "agent"


def test_single_id_flat_answer_is_unwrapped():
    s = Store([asp("asp-1", 6, 20)], [], {"asp-1": traj(plateau_detected=True, goals_since_inflection=1)})
    rc, r = run_main(s)
    assert r["actions"][0]["action"] == "explore"


def test_apply_archives_and_adds_goals_with_the_source():
    world = [asp("asp-1", 20, 30), asp("asp-3", 9, 30)]
    trajs = {"asp-1": traj(plateau_detected=True, goals_since_inflection=10),
             "asp-3": traj(plateau_detected=True, goals_since_inflection=1)}
    s = Store(world, [], trajs)
    rc, r = run_main(s, "--apply")
    assert rc == 0
    writes = [c for c in s.calls if c[0] in ("aspirations-complete.sh", "aspirations-add-goal.sh")]
    assert writes[0][:2] == ("aspirations-complete.sh", ("--source", "world", "asp-1"))
    assert writes[1][:2] == ("aspirations-add-goal.sh", ("--source", "world", "asp-3"))
    assert json.loads(writes[1][2])["title"] == "Investigate: Root causes of plateau in T asp-3"


def test_failed_apply_call_exits_1():
    s = Store([asp("asp-3", 9, 30)], [], {"asp-3": traj(plateau_detected=True)}, fail="aspirations-add-goal.sh")
    rc, r = run_main(s, "--apply")
    assert rc == 1 and r["actions"][0]["applied"].startswith("FAILED")


def test_unreadable_store_exits_3():
    rc, r = run_main(Store([], [], {}, fail="aspirations-read.sh"))
    assert rc == 3 and "aspirations-read.sh" in r["error"]


def test_progress_falls_back_to_counting_goals():
    assert m.progress({"goals": [{"status": "completed"}, {"status": "pending"}]}) == (1, 2)


def test_windows_read_the_config():
    assert m.windows() == (5, 5)


def test_wrapper_runs_help():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--apply" in proc.stdout


def test_skill_step_1_5_calls_the_command():
    text = SKILL.read_text(encoding="utf-8")
    s = text[text.index("1.5. **Plateau Detection"):text.index("2. **Evolve-first**")]
    assert "bash core/scripts/plateau-redirect-plan.sh --apply" in s
    assert "aspiration-trajectory.sh" in s and "qualifying_asp_ids" in s
    assert "/create-aspiration from-self --plan" in s
    assert "echo '{\"title\":\"Investigate" not in s
