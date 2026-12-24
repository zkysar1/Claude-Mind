"""Plan check: a project is filed with a plan that agrees with the program risk list, and the
children of a decomposed goal carry what the parent promised (g-306-718)."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from gates import aspiration_plan as ap  # noqa: E402
import test_risk_lines as trl  # noqa: E402  (its list, its readings and its clock)
from _bash_helpers import BASH  # noqa: E402
from _yaml_load import safe_load  # noqa: E402

GOALS = [
    {"title": "Build the pile counter", "verification": {"outcomes": ["A script prints the pile size"]}},
    {"title": "Switch the counter on for every shop",
     "verification": {"outcomes": ["Every shop reads its pile size from the counter each morning"]}},
]
PLAN = {"done_when": "Every shop reads its pile size from the counter each morning",
        "seen_by": "the shop lead opens the morning sheet", "leans_on": ["rl-pile"]}
KNOWN = ["rl-pile", "rl-door"]
STANDS = {"rl-pile": "crossed: it reads 14, the limit is at most 10"}
DOOR = """holds: The door stays shut
protects: A buyer gets a widget the same day.
reads: {type: metric_threshold, command: "bash world/scripts/door.sh", max: 3}
limit_because: three is one a shift
then: Shut it. Then find who left it open"""


def project(plan=PLAN, **over):
    rec = {"title": "Count the pile", "scope": "project", "goals": GOALS, "origin_signal": "board_post:f-1"}
    if plan is not None:
        rec["plan"] = dict(plan)
    rec.update(over)
    return rec


def planned(**change):
    return project(plan=dict(PLAN, **change))


def checks(result):
    return [f["check"] for f in result["failures"]]


def judge(rec, lines=KNOWN, bad=None, **kw):
    return ap.evaluate(rec, active_lines=lines, in_trouble=bad, **kw)


# ----------------------------------------------------------------- a project


@pytest.mark.parametrize("scope", ["sprint", "", None])
def test_a_sprint_and_a_single_goal_are_not_checked(scope):
    got = judge(project(plan=None, scope=scope))
    assert (got["gated"], got["would_block"], got["failures"]) == (False, False, [])


@pytest.mark.parametrize("scope", ["project", "initiative", "Project"])
def test_a_complete_plan_passes(scope):
    got = judge(project(scope=scope))
    assert (got["gated"], got["would_block"], got["notes"]) == (True, False, [])
    assert got["leans_on"] == ["rl-pile"] and got["adds_to"] == []


@pytest.mark.parametrize("plan", [None, "see the description", ["done"]])
def test_a_project_without_a_plan_is_refused(plan):
    rec = project(plan=None)
    if plan is not None:
        rec["plan"] = plan
    got = judge(rec)
    assert checks(got) == ["plan_missing"] and got["would_block"] and "done_when" in got["failures"][0]["remedy"]


@pytest.mark.parametrize("change, check", [
    ({"done_when": ""}, "done_when_missing"), ({"done_when": "all closed"}, "done_when_missing"),
    ({"seen_by": None}, "seen_by_missing"), ({"seen_by": "someone"}, "seen_by_missing"),
    ({"leans_on": []}, "leans_on_missing"), ({"leans_on": None}, "leans_on_missing"),
])
def test_each_part_of_the_plan_is_asked_for(change, check):
    assert checks(judge(planned(**change))) == [check]


def test_done_when_must_be_the_outcome_of_some_goal():
    elsewhere = "The owner signs the lease for the new shop"
    assert checks(judge(planned(done_when=elsewhere))) == ["done_when_uncarried"]
    assert checks(judge(planned(done_when=elsewhere, done_goal="switch the counter"))) == []
    assert checks(judge(planned(done_when=elsewhere, done_goal=2))) == []
    assert checks(judge(planned(done_when=elsewhere, done_goal="No such goal"))) == ["done_goal_unknown"]
    assert checks(judge(planned(done_when=elsewhere, done_goal=3))) == ["done_goal_unknown"]
    bare = project(plan=dict(PLAN, done_when=elsewhere, done_goal="Sign"), goals=GOALS + [{"title": "Sign the lease"}])
    assert checks(judge(bare)) == ["done_goal_without_outcome"]


def test_one_shared_word_is_not_a_carrier():
    assert checks(judge(planned(done_when="The counter is painted green and hangs by the door"))) == ["done_when_uncarried"]


def test_a_record_with_no_goals_yet_is_not_refused_for_that():
    got = judge(project(goals=[]))
    assert checks(got) == [] and "no goals yet" in got["notes"][0]


def test_nothing_needs_a_reason_and_a_new_dependency_needs_a_sentence():
    assert checks(judge(planned(leans_on=["nothing: it changes one text file no program reads"]))) == []
    assert checks(judge(planned(leans_on="none: it changes one text file no program reads"))) == []
    assert checks(judge(planned(leans_on=["nothing: n/a"]))) == ["leans_on_unclear"]
    assert checks(judge(planned(leans_on=["nothing: not needed here"]))) == ["leans_on_unclear"]
    assert checks(judge(planned(leans_on=["the paper supplier"]))) == ["leans_on_unclear"]
    got = judge(planned(leans_on=["rl-pile", "the paper supplier delivers every Monday"]))
    assert checks(got) == [] and got["leans_on"] == ["rl-pile"]
    assert got["notes"] == ["leans on something the risk list does not hold yet: the paper supplier delivers every Monday"]


def test_a_line_the_list_does_not_have_is_refused():
    got = judge(planned(leans_on=["rl-roof"]))
    assert checks(got) == ["unknown_line"] and got["failures"][0]["remedy"] == "the active lines are: rl-door, rl-pile"
    assert checks(judge(planned(adds_to=["roof"]))) == ["unknown_line"]


def test_leaning_on_a_line_in_trouble_needs_a_meanwhile():
    got = judge(project(), bad=STANDS)
    assert checks(got) == ["leans_on_line_in_trouble"] and STANDS["rl-pile"] in got["failures"][0]["message"]
    assert checks(judge(planned(meanwhile="too short"), bad=STANDS)) == ["leans_on_line_in_trouble"]
    assert checks(judge(planned(meanwhile="We count by hand each morning until the pile is small"), bad=STANDS)) == []
    assert checks(judge(planned(leans_on=["rl-door"]), bad=STANDS)) == []


def test_a_project_that_adds_to_a_line_in_trouble_waits_unless_a_person_directed_it():
    adds = dict(PLAN, leans_on=["rl-door"], adds_to=["rl-pile"])
    got = judge(project(plan=adds), bad=STANDS)
    assert checks(got) == ["adds_to_line_in_trouble"] and "it waits" in got["failures"][0]["message"]
    assert got["adds_to"] == ["rl-pile"]
    directed = judge(project(plan=adds, origin_signal="user_directive"), bad=STANDS)
    assert checks(directed) == [] and "a person directed it" in directed["notes"][0]
    assert checks(judge(project(plan=adds))) == []


@pytest.mark.parametrize("origin", ["user_directive", "user_directed:2026-12-15-plan", "user-directed:plan",
                                    "chat-goal:plan", "pending_question:pq-7"])
def test_every_spelling_of_a_person_directed_origin_is_read_the_same(origin):
    adds = dict(PLAN, leans_on=["rl-door"], adds_to=["rl-pile"])
    got = judge(project(plan=adds, origin_signal=origin), bad=STANDS)
    assert checks(got) == [] and "a person directed it" in got["notes"][0]


@pytest.mark.parametrize("origin", ["idle_fallback", "successor:asp-1", "user_directive_of_mine",
                                    "detector:risk-line:rl-pile:2026-12-16:1", "", None, 7])
def test_an_origin_no_person_stands_behind_still_waits(origin):
    adds = dict(PLAN, leans_on=["rl-door"], adds_to=["rl-pile"])
    assert checks(judge(project(plan=adds, origin_signal=origin), bad=STANDS)) == ["adds_to_line_in_trouble"]


def test_the_directed_test_is_the_one_reader_the_goal_stores_use():
    import _goal_source
    assert ap.origin_source is _goal_source.infer and ap.DIRECTED in _goal_source.VALID_GOAL_SOURCES


def test_a_world_without_a_readable_list_checks_no_line_id():
    got = judge(planned(leans_on=["rl-anything"], adds_to=["rl-other"]), lines=None, bad=STANDS)
    assert checks(got) == [] and "could not be read" in got["notes"][0]
    assert judge(planned(leans_on=["nothing: it changes one text file no program reads"]), lines=None)["notes"] == []


def test_the_switch_and_the_scopes_come_from_config():
    assert judge(project(plan=None), config={"enabled": False})["gated"] is False
    assert judge(project(plan=None), config={"scopes": ["initiative"]})["gated"] is False
    assert checks(judge(project(plan=None), config={"scopes": ["initiative"], "enabled": None})) == []
    assert checks(judge(planned(done_when="The counter is painted green and hangs by the door"),
                        config={"min_shared_words": 1, "min_share": 0.1})) == []


# ----------------------------------------------------------- a decomposition

PARENT = {"title": "Count the pile in every shop",
          "verification": {"outcomes": ["A script prints the pile size",
                                        "Every shop reads its pile size from the counter each morning"]}}


def split(children=GOALS, **kw):
    return ap.evaluate_children(PARENT, children, **kw)


def test_children_that_carry_every_outcome_of_the_parent_pass():
    got = split()
    assert checks(got) == [] and got["line"] == "PLAN-CHECK: 2 parent outcome(s): 2 carried, 0 withdrawn"
    assert got["map"] == [{"outcome": 1, "child": "Build the pile counter"},
                          {"outcome": 2, "child": "Switch the counter on for every shop"}]
    assert ap.carriers(PARENT["verification"]["outcomes"][0], list(reversed(GOALS)), ap.DEFAULT_CONFIG) == [1, 0]


def test_a_dropped_outcome_of_the_parent_is_named():
    got = split(GOALS[:1])
    assert checks(got) == ["parent_outcome_uncarried"]
    assert "outcome 2 of the parent: Every shop reads" in got["failures"][0]["message"]
    assert got["line"] == "PLAN-CHECK: 2 parent outcome(s): 1 carried, 0 withdrawn"


def test_a_pointer_or_a_reason_settles_a_missing_match():
    assert checks(split(GOALS[:1], carried_by={"2": "build the pile"})) == []
    assert checks(split(GOALS[:1], carried_by={"2": 1})) == []
    assert checks(split(GOALS[:1], carried_by={"2": "No such child"})) == ["carrier_unknown"]
    assert checks(split(GOALS[:1], carried_by={"2": 2})) == ["carrier_unknown"]
    dropped = split(GOALS[:1], withdrawn={"2": "the shops closed, so nobody reads it"})
    assert checks(dropped) == [] and dropped["line"].endswith("1 carried, 1 withdrawn")
    assert checks(split(GOALS[:1], withdrawn={"2": "n/a"})) == ["withdrawn_without_reason"]
    assert checks(split(GOALS[:1], carried_by="2", withdrawn=["2"])) == ["parent_outcome_uncarried"]


def test_every_child_needs_an_outcome_and_there_must_be_children():
    got = split(GOALS + [{"title": "Tell the shops"}])
    assert checks(got) == ["child_without_outcome"] and "child 3 (Tell the shops)" in got["failures"][0]["message"]
    assert checks(split([])) == ["children_missing", "parent_outcome_uncarried", "parent_outcome_uncarried"]


def test_a_parent_with_no_outcome_has_nothing_to_carry():
    got = ap.evaluate_children({"title": "Tidy up"}, GOALS)
    assert checks(got) == [] and got["notes"] == ["the parent has no written outcome: nothing to carry"]
    assert got["line"] == "PLAN-CHECK: 0 parent outcome(s): 0 carried, 0 withdrawn"


def test_an_outcome_written_as_a_record_is_read():
    assert ap.outcomes({"verification": {"outcomes": [{"text": "A script prints the pile size"}, "", 7]}}) == [
        "A script prints the pile size"]
    assert ap.entries("rl-pile") == ["rl-pile"] and ap.entries({"rl-pile": 1}) == [] and ap.entries([" a ", 3, ""]) == ["a"]
    assert ap._named(True, GOALS) == [] and ap._named("2", GOALS) == [1] and ap._named("", GOALS) == []


# ------------------------------------------------------- the command and the world


@pytest.fixture
def cli():
    spec = importlib.util.spec_from_file_location("aspiration_plan_check_cli", SCRIPTS / "aspiration-plan-check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def world(tmp_path):
    w = tmp_path / "world"
    (w / "knowledge/tree/system").mkdir(parents=True)
    (w / "telemetry").mkdir()
    (w / "program.md").write_text(trl.PROGRAM, encoding="utf-8")
    (w / "aspirations.jsonl").write_text("", encoding="utf-8")
    trl.rl.node_path(w).write_text(trl.node(("rl-pile: The pile", trl.PILE), ("rl-door: The door", DOOR)), encoding="utf-8")
    return w


def crossed(world):
    trl.past(world, *trl.readings((50, 12), (49, 12), (2, 12), (1, 14)))


def test_the_list_is_read_as_it_stands(cli, world):
    assert cli.risk_list(world, trl.NOW) == (KNOWN, {})
    crossed(world)
    assert cli.risk_list(world, trl.NOW) == (KNOWN, STANDS)


def test_a_world_with_no_list_reads_as_no_list(cli, tmp_path):
    assert cli.risk_list(tmp_path, trl.NOW) == (None, {})


def test_a_list_with_no_active_line_is_read_and_checks_every_line_id(cli, world, monkeypatch, capsys):
    """A list that was read and holds no active line is an empty list, not an unreadable one: a plan that cites a
    line id is refused with unknown_line, as against a list with lines, and is not passed with "this world's risk
    list could not be read" (finding of 2026-12-16, the plan check skips an empty risk list)."""
    trl.rl.node_path(world).write_text(trl.node(), encoding="utf-8")
    assert cli.risk_list(world, trl.NOW) == ([], {})
    rc, io_ = said(cli, monkeypatch, capsys, json.dumps(project()), "--world-dir", str(world))
    assert rc == 3 and "unknown_line" in [f["check"] for f in json.loads(io_.out)["failures"]]


def said(cli, monkeypatch, capsys, text, *args):
    monkeypatch.setattr(cli, "_now", lambda: trl.NOW)
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))
    rc = cli.main(list(args))
    return rc, capsys.readouterr()


def test_the_command_refuses_a_plan_that_leans_on_a_line_in_trouble(cli, world, monkeypatch, capsys):
    crossed(world)
    w = ["--world-dir", str(world)]
    rc, io_ = said(cli, monkeypatch, capsys, json.dumps(project()), *w, "--output", "human")
    assert rc == 3 and "PLAN CHECK: WOULD BLOCK" in io_.out
    assert "leans_on_line_in_trouble: it leans on rl-pile, which is in trouble now (%s)" % STANDS["rl-pile"] in io_.out
    ok = planned(meanwhile="We count by hand each morning until the pile is small")
    rc, io_ = said(cli, monkeypatch, capsys, json.dumps(ok), *w, "--output", "human")
    assert rc == 0 and io_.out.strip() == "PLAN CHECK: PASS"
    rc, io_ = said(cli, monkeypatch, capsys, json.dumps(project()), *w)
    assert rc == 3 and [f["check"] for f in json.loads(io_.out)["failures"]] == ["leans_on_line_in_trouble"]


def test_the_command_checks_a_decomposition(cli, world, monkeypatch, capsys):
    doc = {"parent": PARENT, "children": GOALS[:1]}
    rc, io_ = said(cli, monkeypatch, capsys, json.dumps(doc), "--children", "--output", "human", "--world-dir", str(world))
    assert rc == 3 and "parent_outcome_uncarried" in io_.out and "1 carried, 0 withdrawn" in io_.out
    doc["withdrawn"] = {"2": "the shops closed, so nobody reads it"}
    rc, io_ = said(cli, monkeypatch, capsys, json.dumps(doc), "--children", "--output", "human", "--world-dir", str(world))
    assert rc == 0 and io_.out.splitlines() == ["PLAN CHECK: PASS", "PLAN-CHECK: 2 parent outcome(s): 1 carried, 1 withdrawn"]


@pytest.mark.parametrize("text, args", [("not json", []), ("[]", []), ("", []), ('{"scope": "project"}', []),
                                        ('{"parent": {}}', ["--children"]), ('{"title": "x"}', ["--children"])])
def test_what_the_command_cannot_read_is_a_usage_error(cli, world, monkeypatch, capsys, text, args):
    rc, io_ = said(cli, monkeypatch, capsys, text, "--world-dir", str(world), *args)
    assert rc == 2 and io_.out == "" and "[aspiration-plan-check]" in io_.err


def test_what_the_open_projects_lean_on_is_listed(cli, world, monkeypatch, capsys):
    crossed(world)
    rows = [{"id": "asp-1", "status": "active", "plan": {"leans_on": ["rl-pile", "the paper supplier delivers every Monday"],
                                                           "adds_to": ["rl-door"]}},
            {"id": "asp-2", "status": "completed", "plan": {"leans_on": ["rl-pile"]}},
            {"id": "asp-3", "status": "active"},
            {"id": "asp-4", "status": "active", "plan": {"leans_on": ["nothing: it changes one text file no program reads"]}}]
    (world / "aspirations.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    assert cli.leans(world, trl.NOW) == {
        "projects_with_a_plan": 2, "lines": {"rl-pile": ["asp-1"]}, "adds": {"rl-door": ["asp-1"]},
        "unlisted": [{"aspiration": "asp-1", "says": "the paper supplier delivers every Monday"}], "in_trouble": STANDS}
    rc, io_ = said(cli, monkeypatch, capsys, "", "--leans", "--output", "human", "--world-dir", str(world))
    assert rc == 0 and "rl-pile is leaned on by asp-1 (in trouble: %s)" % STANDS["rl-pile"] in io_.out
    assert "not on the list: the paper supplier delivers every Monday (asp-1)" in io_.out


def test_the_settings_are_read_from_the_shipped_file_and_can_be_changed(cli, monkeypatch):
    with open(SCRIPTS.parent / "config" / "aspirations.yaml", encoding="utf-8") as fh:
        shipped = safe_load(fh)["plan_check"]
    assert shipped == {"enabled": True, "enforce": False, "scopes": ["project", "initiative"], "min_shared_words": 2, "min_share": 0.34}
    import _config_overlay
    monkeypatch.setattr(_config_overlay, "merged_config", lambda name: {"plan_check": {"scopes": ["initiative"], "min_share": None}})
    got = cli._config()
    assert got["scopes"] == ["initiative"] and got["min_share"] == 0.34 and got["min_reason_chars"] == 20


def run(world, text, *args):
    env = dict(os.environ, MIND_WORLD=str(world), STORAGE_BACKEND="local", MIND_AGENT="tester")
    return subprocess.run([BASH, (SCRIPTS / "aspiration-plan-check.sh").as_posix(), *args], input=text, capture_output=True,
                          text=True, encoding="utf-8", env=env, timeout=120)


def test_the_wrapper_runs_end_to_end(world):
    got = run(world, json.dumps(project(plan=None)), "--output", "human")
    assert got.returncode == 3 and "plan_missing" in got.stdout, got.stderr
    got = run(world, json.dumps(planned(leans_on=["rl-roof"])), "--output", "human")
    assert got.returncode == 3 and "the active lines are: rl-door, rl-pile" in got.stdout, got.stderr
    got = run(world, json.dumps(project(scope="sprint", plan=None)), "--output", "human")
    assert got.returncode == 0 and got.stdout.strip() == "PLAN CHECK: not checked (not a project-sized aspiration)", got.stderr
    assert run(world, "", "--help").stdout.startswith("# aspiration-plan-check.sh")


def test_the_two_skills_call_the_check():
    skills = SCRIPTS.parents[1] / ".claude" / "skills"
    create = (skills / "create-aspiration" / "SKILL.md").read_text(encoding="utf-8")
    decompose = (skills / "decompose" / "SKILL.md").read_text(encoding="utf-8")
    assert "bash core/scripts/aspiration-plan-check.sh --output human" in create and '"plan"' in create
    assert "bash core/scripts/aspiration-plan-check.sh --children --output human" in decompose


# -- review fixes, 2026-12-16 (): the exit codes, the call shape, short outcomes ---------------------------

def test_a_one_word_outcome_is_carried_by_its_copy_and_by_nothing_else():
    cfg = ap.DEFAULT_CONFIG
    assert len(ap.tokens("Deployed")) == 1                       # the case: one distinctive word
    same = [{"title": "Ship it", "verification": {"outcomes": ["Deployed"]}}]
    other = [{"title": "Ship it", "verification": {"outcomes": ["Reviewed"]}}]
    assert ap.carriers("Deployed", same, cfg) == [0]
    assert ap.carriers("Deployed", other, cfg) == []
    parent = {"title": "Ship the counter", "verification": {"outcomes": ["Deployed"]}}
    got = ap.evaluate_children(parent, same, config=cfg)
    assert "parent_outcome_uncarried" not in [f["check"] for f in got["failures"]]
    # the floor still holds above one word: one shared word of several carries nothing
    long = "Counter installed in every shop"
    assert len(ap.tokens(long)) >= 2 and len(ap.tokens(long) & ap.tokens("Counter ordered")) == 1
    assert ap.carriers(long, [{"title": "Order", "verification": {"outcomes": ["Counter ordered"]}}], cfg) == []


def test_a_digit_that_is_no_number_is_not_a_position():
    kids = [{"title": "First"}, {"title": "Second"}]
    assert ap._named("2", kids) == [1] and ap._named(" 2 ", kids) == [1] and ap._named(2, kids) == [1]
    sup2 = chr(0xB2)
    assert sup2.isdigit() and not sup2.isdecimal()               # why isdigit was the wrong test
    assert ap._named(sup2, kids) == []


def test_a_superscript_pointer_gets_a_verdict_not_a_crash(cli, world, monkeypatch, capsys):
    doc = {"parent": PARENT, "children": GOALS, "carried_by": {"1": chr(0xB2)}}
    rc, io_ = said(cli, monkeypatch, capsys, json.dumps(doc), "--children", "--world-dir", str(world))
    assert rc in (0, 3) and "did NOT run" not in io_.err, io_.err


def test_a_crash_is_never_a_verdict(cli, world, monkeypatch, capsys):
    def boom(*args, **kwargs):
        raise RuntimeError("boom")
    monkeypatch.setattr(cli, "evaluate", boom)
    rc, io_ = said(cli, monkeypatch, capsys, json.dumps(project()), "--world-dir", str(world))
    assert rc == 2 and io_.out == "" and "RuntimeError: boom" in io_.err and "did NOT run" in io_.err


def test_a_usage_error_says_the_check_did_not_run(cli, world, monkeypatch, capsys):
    rc, io_ = said(cli, monkeypatch, capsys, "not json", "--world-dir", str(world))
    assert rc == 2 and "did NOT run" in io_.err and "not a pass and not a block" in io_.err


def test_a_check_that_cannot_be_imported_exits_1_and_1_is_no_verdict(cli, tmp_path):
    lone = tmp_path / "aspiration-plan-check.py"
    lone.write_bytes((SCRIPTS / "aspiration-plan-check.py").read_bytes())
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    got = subprocess.run([sys.executable, str(lone)], input="{}", capture_output=True, text=True, encoding="utf-8",
                         env=env, cwd=str(tmp_path), timeout=120)
    assert got.returncode == 1 and "ModuleNotFoundError" in got.stderr
    assert cli.WOULD_BLOCK == 3 and got.returncode != cli.WOULD_BLOCK


def test_the_documented_call_survives_an_apostrophe_and_the_old_one_never_started(world, tmp_path):
    wrapper = (SCRIPTS / "aspiration-plan-check.sh").as_posix()
    doc = json.dumps(project(title="Don't lose the pile count"))
    env = dict(os.environ, MIND_WORLD=str(world), STORAGE_BACKEND="local", MIND_AGENT="tester")

    def sh(name, text):
        path = tmp_path / name
        path.write_bytes(text.encode("utf-8"))
        return subprocess.run([BASH, path.as_posix()], capture_output=True, text=True, encoding="utf-8", env=env,
                              timeout=120)

    got = sh("new.sh", "bash %s --output human <<'JSON'\n%s\nJSON\n" % (wrapper, doc))
    assert got.returncode in (0, 3) and "PLAN CHECK" in got.stdout, got.stdout + got.stderr
    bad = sh("old.sh", "echo '%s' | bash %s --output human\n" % (doc, wrapper))
    assert bad.returncode not in (0, 3) and "PLAN CHECK" not in bad.stdout, bad.stdout + bad.stderr


def test_the_skills_hand_the_json_in_a_quoted_here_document_and_act_on_3_only():
    skills = SCRIPTS.parents[1] / ".claude" / "skills"
    create = (skills / "create-aspiration" / "SKILL.md").read_text(encoding="utf-8")
    decompose = (skills / "decompose" / "SKILL.md").read_text(encoding="utf-8")
    for text in (create, decompose):
        call = [ln for ln in text.splitlines() if "aspiration-plan-check.sh" in ln and "Bash:" in ln]
        assert len(call) == 1 and call[0].rstrip().endswith("<<'JSON'") and "echo" not in call[0], call
    step = create.split("## Step 5.8")[1].split("## Step 6")[0]
    assert "# rc 3 (would block):" in step and "rc 1" not in step and "exit codes: aspirations.md" in step
    sec = decompose.split("### Step 5.7")[1].split("\n### ")[0]
    assert "IF rc == 3:" in sec and "IF rc == 1:" not in sec and "any other rc = the check did not run" in sec
