"""test_detector_repeat_gate.py -- .

A detector that files one goal per fire had put 550 of the world's 1,093 candidates in one aspiration. Counted
by title its five families read as about 80 repeats; read by SUBJECT the real repeats are narrow. The gate in
gates/detector_repeat.py folds a repeat into the open goal that already carries it. One block per layer:

  1. families and subject keys   what "the same finding" means for each detector
  2. find_repeat / check         a repeat only when EVERY key is carried by an OPEN goal of the family
  3. occurrence / fold           the note appended to the survivor, idempotent per marker
  4. extract_repeat              reading the check back out of a daemon refusal body
  5. evaluate()                  the gate blocks, and an override that names no survivor does NOT clear it
  6. the three filers            a repeat is folded, not failed; every other refusal keeps its old shape

Run: py -3 -m pytest core/scripts/tests/test_detector_repeat_gate.py
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

from gates import detector_repeat as dr  # noqa: E402
import gates.goal_duplication as gd  # noqa: E402

NOW = dt.datetime(2026, 12, 12, 19, 0, 0)
POST = "msg-20261201-100000-agent-1"
ROW = ("2026-12-11T19:02:52", "g-9-5")


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# --- one builder per family, shaped like the goals each detector files ----------------------------------

def defer_goal(gid, members, *, status="candidate", created="2026-12-05T15:05:09"):
    listing = "\n".join(
        f"  - {m} [asp-9] (world): deferred_until=2026-12-05T14:55:34 0.2h past | precondition_unmet: | pc=x"
        for m in members)
    return {"id": gid, "status": status, "created_at": created,
            "title": f"Investigate: re-gate {len(members)} drifted defer(s) {' '.join(members)}",
            "description": ("Goals have a PAST deferred_until while a structured-defer marker persists.\n\n"
                            f"Drifted goals (most-overdue first):\n{listing}\n\nRE-GATE each by judgment."),
            "origin_signal": "investigate:defer-drift-audit"}


def clock_goal(gid, rows, *, box="box-a", status="candidate", created="2026-12-12T14:27:06"):
    lines = "\n".join(f'- diary row {ts} ({g}): 20:30 in "...ETA 20:30Z..."' for ts, g in rows)
    return {"id": gid, "status": status, "created_at": created,
            "title": f"Investigate: a clock time typed shortly after its own row's timestamp ({len(rows)} row(s))",
            "description": ("The lane found rows whose text carries a clock time shortly after the row's own "
                            f"timestamp. The rows, as the lane saw them:\n{lines}\n\nA flag is a hypothesis."),
            "origin_signal": f"investigate:housekeeping-tick-future-clock@{box}"}


def skip_goal(gid, reasons, *, box="box-a", status="candidate", created="2026-12-12T16:01:39"):
    detail = json.dumps([{"lane": lane, "field": field, "reason": reason, "ticks": 20}
                         for lane, field, reason in reasons])
    return {"id": gid, "status": status, "created_at": created,
            "title": "Investigate: housekeeping tick lane skipped for the same reason on every recent tick",
            "description": f"A lane's skip reason was identical on consecutive ledger records. Detail: {detail}",
            "origin_signal": f"investigate:housekeeping-tick-skip-streak@{box}"}


def scratch_goal(gid, dirs, *, box="box-a", status="candidate", created="2026-12-11T19:52:19"):
    detail = json.dumps([{"dir": d, "files": 3, "sample": d + "/x.txt", "newest": "2026-12-11T17:58:27"}
                         for d in dirs])
    return {"id": gid, "status": status, "created_at": created,
            "title": "Investigate: session scratch written outside its one home (3 new file(s))",
            "description": f"The lane found files written where session scratch must no longer land. Detail: {detail}",
            "origin_signal": f"investigate:housekeeping-tick-scratch-leak@{box}"}


def aged_goal(gid, holder, post, triggers, *, status="candidate", created="2026-12-12T04:25:20"):
    lines = "\n".join(f"  {t}  from agent-b on #coordination  action=acknowledge  severity=informs  age=34.5h"
                      for t in triggers)
    return {"id": gid, "status": status, "created_at": created,
            "title": (f"Apply: triage-aged-triggers - {len(triggers)} insight_trigger(s) addressed to {holder} "
                      f"aged out of the 24.0h conversion window with (from agent-a insight_trigger {post})"),
            "description": (f"{len(triggers)} insight_trigger(s) addressed to {holder} aged out of the 24.0h "
                            f"conversion window with no converting goal in any queue.\n\n{lines}\n\nNo reminder."),
            "origin_signal": f"insight_trigger:{post}"}


SESSION_SCRATCH = "/p/agents/a/sessions/s1/scratch"
# (family, same-subject builder, builder that adds one new subject key, the subject keys of the same-subject goal)
FAMILY_CASES = [
    ("defer-drift-audit",
     lambda gid, **kw: defer_goal(gid, ["g-9-1", "g-9-2"], **kw),
     lambda gid, **kw: defer_goal(gid, ["g-9-1", "g-9-3"], **kw),
     {"g-9-1", "g-9-2"}),
    ("future-clock",
     lambda gid, **kw: clock_goal(gid, [ROW], **kw),
     lambda gid, **kw: clock_goal(gid, [ROW, ("2026-12-11T20:00:00", "g-9-6")], **kw),
     {"2026-12-11T19:02:52|g-9-5"}),
    ("skip-streak",
     lambda gid, **kw: skip_goal(gid, [("lane_b", "skipped", "no-scratch-root")], **kw),
     lambda gid, **kw: skip_goal(gid, [("lane_b", "skipped", "no-scratch-root"), ("lane_m", "skipped", "error")], **kw),
     {"lane_b.skipped=no-scratch-root"}),
    ("scratch-leak",
     lambda gid, **kw: scratch_goal(gid, [SESSION_SCRATCH], **kw),
     lambda gid, **kw: scratch_goal(gid, [SESSION_SCRATCH, "/tmp/claude-0/proj/s2/scratchpad"], **kw),
     {"sessions-scratch"}),
    ("triage-aged-triggers",
     lambda gid, **kw: aged_goal(gid, "seat-a", POST, ["msg-20261210-034716-agent-b-371"], **kw),
     lambda gid, **kw: aged_goal(gid, "seat-b", POST, ["msg-20261210-034716-agent-b-371"], **kw),
     {"seat-a"}),
]
CASE_IDS = [c[0] for c in FAMILY_CASES]


def _open(*goals, label="world"):
    return [(label, g) for g in goals]


def _unfiled(goal):
    """A proposal as the gate sees it: no id yet."""
    return {k: v for k, v in goal.items() if k != "id"}


# --- 1. families and subject keys -----------------------------------------------------------------------

@pytest.mark.parametrize("fam,same,new,keys", FAMILY_CASES, ids=CASE_IDS)
def test_each_family_is_recognised_with_its_subject_keys(fam, same, new, keys):
    goal = same("g-1-1")
    family = dr.family_of(goal)
    assert family is not None and family.name == fam
    assert family.keys(goal) == frozenset(keys)


def test_a_goal_outside_every_family_has_no_family():
    assert dr.family_of({"id": "g-1-1", "title": "Fix: something", "origin_signal": "idea:x"}) is None
    # The family is the ORIGIN, not the title: a look-alike title under another origin is not a repeat.
    twin = defer_goal("g-1-1", ["g-9-1"])
    twin["origin_signal"] = "investigate:something-else"
    assert dr.family_of(twin) is None


def test_scratch_session_ids_are_one_class_and_paths_of_another_class_are_not():
    one = scratch_goal("g-1-1", ["/p/agents/a/sessions/aaaa/scratch"])
    two = scratch_goal(None, ["/p/agents/a/sessions/bbbb/scratch", "/q/agents/z/sessions/cccc/scratch"])
    assert dr.find_repeat(two, _open(one))["survivor"] == "g-1-1"
    other = scratch_goal(None, ["/tmp/claude-0/proj/s/scratchpad"])
    assert dr.find_repeat(other, _open(one)) is None


# --- 2. find_repeat / check -----------------------------------------------------------------------------

@pytest.mark.parametrize("fam,same,new,keys", FAMILY_CASES, ids=CASE_IDS)
def test_a_proposal_that_adds_no_subject_is_a_repeat(fam, same, new, keys):
    rep = dr.find_repeat(_unfiled(same("g-1-2")), _open(same("g-1-1")))
    assert rep is not None and rep["family"] == fam and rep["survivor"] == "g-1-1"
    assert set(rep["subject_keys"]) == keys


@pytest.mark.parametrize("fam,same,new,keys", FAMILY_CASES, ids=CASE_IDS)
def test_a_proposal_that_adds_one_new_subject_is_filed(fam, same, new, keys):
    assert dr.find_repeat(_unfiled(new("g-1-2")), _open(same("g-1-1"))) is None


@pytest.mark.parametrize("fam,same,new,keys", FAMILY_CASES, ids=CASE_IDS)
def test_a_goal_never_repeats_itself(fam, same, new, keys):
    assert dr.find_repeat(same("g-1-1"), _open(same("g-1-1"))) is None


@pytest.mark.parametrize("status", ["completed", "superseded", "skipped", "expired", "decomposed"])
def test_a_terminal_goal_does_not_hold_the_finding(status):
    """guard-3819: only an OPEN goal owns a finding; a completed one must never suppress a new filing."""
    survivor = defer_goal("g-1-1", ["g-9-1"], status=status)
    assert dr.find_repeat(defer_goal(None, ["g-9-1"]), _open(survivor)) is None


@pytest.mark.parametrize("status", list(dr.OPEN_STATUSES))
def test_every_open_status_holds_the_finding(status):
    survivor = defer_goal("g-1-1", ["g-9-1"], status=status)
    assert dr.find_repeat(defer_goal(None, ["g-9-1"]), _open(survivor))["survivor"] == "g-1-1"


def test_subjects_split_across_two_open_goals_are_still_covered_and_the_newest_is_named():
    older = defer_goal("g-1-1", ["g-9-1"], created="2026-12-01T00:00:00")
    newer = defer_goal("g-1-2", ["g-9-2"], created="2026-12-03T00:00:00")
    rep = dr.find_repeat(defer_goal(None, ["g-9-1", "g-9-2"]), _open(older, newer))
    assert rep["survivor"] == "g-1-2"
    # One uncovered member is a new finding.
    assert dr.find_repeat(defer_goal(None, ["g-9-1", "g-9-4"]), _open(older, newer)) is None


def test_a_box_qualified_origin_does_not_split_one_subject():
    """The measured case: one diary row flagged by three boxes, each filing under its own box key."""
    a = clock_goal("g-1-1", [ROW], box="box-a")
    b = clock_goal(None, [ROW], box="box-b")
    assert dr.find_repeat(b, _open(a))["survivor"] == "g-1-1"


def test_a_goal_of_another_family_is_not_a_survivor():
    clock = clock_goal("g-1-1", [ROW])
    assert dr.find_repeat(_unfiled(defer_goal("g-1-2", ["g-9-5"])), _open(clock)) is None


def test_a_goal_whose_subject_cannot_be_read_is_never_a_repeat():
    assert dr.find_repeat(defer_goal(None, []), _open(defer_goal("g-1-1", ["g-9-1"]))) is None


def test_check_names_the_survivor_and_carries_the_note():
    survivor = aged_goal("g-1-1", "seat-a", "msg-20261130-090000-agent-1", ["msg-20261129-100000-agent-b-1"])
    proposal = aged_goal(None, "seat-a", POST, ["msg-20261210-034716-agent-b-371"])
    chk = dr.check(proposal, _open(survivor), now=NOW)
    assert chk["name"] == "detector_repeat" and chk["passed"] is False
    assert chk["survivor"] == "g-1-1" and chk["family"] == "triage-aged-triggers"
    assert chk["matches"][0]["goal_id"] == "g-1-1"
    assert chk["matches"][0]["match_strategy"] == "detector_repeat"
    assert chk["occurrence"]["marker"] == "digest-fold-" + POST
    assert chk["already_folded"] is False
    assert "g-1-1" in chk["reason"]


def test_check_reads_the_survivors_marker_to_say_the_note_already_landed():
    survivor = aged_goal("g-1-1", "seat-a", "msg-20261130-090000-agent-1", ["msg-20261129-100000-agent-b-1"])
    survivor["progress_note"] = f"earlier\nAuto-signed: x\n[appended:digest-fold-{POST}]"
    proposal = aged_goal(None, "seat-a", POST, ["msg-20261210-034716-agent-b-371"])
    assert dr.check(proposal, _open(survivor), now=NOW)["already_folded"] is True


def test_check_passes_when_nothing_repeats_and_fails_open_on_error():
    assert dr.check(defer_goal(None, ["g-9-1"]), [], now=NOW)["passed"] is True

    def boom():
        raise RuntimeError("queue unreadable")
        yield  # pragma: no cover

    chk = dr.check(defer_goal(None, ["g-9-1"]), boom(), now=NOW)
    assert chk["passed"] is True and "skipped (error" in chk["reason"]


# --- 3. occurrence / fold -------------------------------------------------------------------------------

def test_occurrence_marker_keys_the_note_to_origin_and_subject_not_to_time():
    survivor = clock_goal("g-1-1", [ROW])
    proposal = clock_goal(None, [ROW])
    rep = dr.find_repeat(proposal, _open(survivor))
    first = dr.occurrence(proposal, rep, NOW)
    later = dr.occurrence(proposal, rep, NOW + dt.timedelta(hours=5))
    assert first["marker"] == later["marker"]
    assert first["marker"].startswith("occ-") and len(first["marker"]) == len("occ-") + 10
    assert first["text"] != later["text"]
    other = dict(rep, subject_keys=["2026-12-11T20:00:00|g-9-6"])
    assert dr.occurrence(proposal, other, NOW)["marker"] != first["marker"]


def test_an_aged_digest_note_quotes_its_post_and_trigger_lines():
    survivor = aged_goal("g-1-1", "seat-a", "msg-20261130-090000-agent-1", ["msg-20261129-100000-agent-b-1"])
    proposal = aged_goal(None, "seat-a", POST, ["msg-20261210-034716-agent-b-371"])
    occ = dr.occurrence(proposal, dr.find_repeat(proposal, _open(survivor)), NOW)
    assert occ["marker"] == "digest-fold-" + POST
    assert POST in occ["text"] and "msg-20261210-034716-agent-b-371" in occ["text"]


class _Proc:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def _repeat_for_fold(source_label="world", already=False):
    survivor = defer_goal("g-1-1", ["g-9-1"])
    chk = dr.check(defer_goal(None, ["g-9-1"]), _open(survivor, label=source_label), now=NOW)
    chk["already_folded"] = already
    return chk


def test_fold_appends_one_note_to_a_world_survivor():
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        return _Proc(0, "ok")

    chk = _repeat_for_fold()
    ok, _detail = dr.fold(chk, runner=runner)
    assert ok is True and len(calls) == 1
    cmd = calls[0]
    assert cmd[1].endswith("goal-field-append.py")
    assert cmd[2:6] == ["--source", "world", "g-1-1", "progress_note"]
    assert cmd[6] == chk["occurrence"]["marker"] and cmd[7] == chk["occurrence"]["text"]


def test_fold_writes_nothing_when_the_note_already_landed():
    def runner(cmd, **kw):
        raise AssertionError("must not write twice")

    assert dr.fold(_repeat_for_fold(already=True), runner=runner) == (True, "already folded")


def test_fold_reports_a_failed_append():
    ok, detail = dr.fold(_repeat_for_fold(), runner=lambda cmd, **kw: _Proc(1, "", "boom"))
    assert ok is False and detail == "boom"


def test_fold_does_not_write_into_another_agents_queue(monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "agent-a")

    def runner(cmd, **kw):
        raise AssertionError("another agent's private queue is not ours to write")

    ok, detail = dr.fold(_repeat_for_fold(source_label="agent:agent-b"), runner=runner)
    assert ok is False and "not appended" in detail


def test_fold_writes_the_bound_agents_own_queue_with_source_agent(monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "agent-a")
    calls = []
    ok, _ = dr.fold(_repeat_for_fold(source_label="agent:agent-a"),
                    runner=lambda cmd, **kw: (calls.append(cmd), _Proc(0))[1])
    assert ok is True and calls[0][2:4] == ["--source", "agent"]


# --- 4. extract_repeat ----------------------------------------------------------------------------------

def _refusal_body(chk):
    return json.dumps({"error": "goal_duplication_blocked", "gate": "goal-duplication-gate",
                       "gate_output": {"would_block": True, "checks": [
                           {"name": "pending_queue", "passed": True, "matches": []}, chk]}})


def test_extract_repeat_reads_the_check_out_of_a_refusal_body():
    chk = _repeat_for_fold()
    body = _refusal_body(chk)
    assert dr.extract_repeat(body)["survivor"] == "g-1-1"
    assert dr.extract_repeat("HTTP 400: " + body + "\n")["survivor"] == "g-1-1"   # text in front of the JSON
    assert dr.extract_repeat({"gate_output": {"checks": [chk]}})["survivor"] == "g-1-1"


def test_extract_repeat_ignores_every_other_refusal():
    plain = json.dumps({"error": "goal_duplication_blocked", "gate_output": {"checks": [
        {"name": "pending_queue", "passed": False, "matches": [{"goal_id": "g-1-1"}]}]}})
    assert dr.extract_repeat(plain) is None
    assert dr.extract_repeat("") is None and dr.extract_repeat("internal error") is None
    passing = {"name": "detector_repeat", "passed": True, "reason": "no detector repeat", "matches": []}
    assert dr.extract_repeat(json.dumps({"checks": [passing]})) is None
    assert dr.extract_repeat("detector_repeat but { not json") is None


# --- 5. evaluate(): the gate, with the other checks held still ------------------------------------------

@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    world = tmp_path / "world"
    agents = tmp_path / "agents"
    repo = tmp_path / "repo"
    for d in (world, agents, repo):
        d.mkdir()
    (world / "aspirations.jsonl").write_text("", encoding="utf-8")
    monkeypatch.setenv("MIND_AGENTS_ROOT", str(agents))
    return types.SimpleNamespace(world=world, agents=agents, repo=repo)


def _write_queue(path, goals):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"id": "asp-9", "status": "active", "goals": goals}) + "\n", encoding="utf-8")


@pytest.fixture
def only_repeat(monkeypatch):
    """Every other check passes, so a result differs only through detector_repeat and the override logic."""
    for name in ("_check_recent_completions", "_check_partner_in_flight", "_check_git_log",
                 "_check_insight_triggers", "_check_target_state", "_check_pending_queue",
                 "_check_saturated_frontier"):
        monkeypatch.setattr(gd, name, lambda *a, _n=name, **k: {
            "name": _n[len("_check_"):], "passed": True, "reason": "stubbed", "matches": []})


@pytest.fixture
def decisions(monkeypatch):
    seen = []
    monkeypatch.setattr(gd, "_gate_log", lambda gate, decision, **kw: seen.append(decision))
    return seen


def _evaluate(sb, goal, override=None):
    return gd.evaluate(goal, override_duplication=override, agent_name="agent-a",
                       world_dir=sb.world, project_root=sb.repo)


def _failing(result):
    return [c for c in result["checks"] if not c["passed"]]


@pytest.mark.parametrize("fam,same,new,keys", FAMILY_CASES, ids=CASE_IDS)
def test_the_gate_refuses_a_repeat_of_each_family(sandbox, only_repeat, decisions, fam, same, new, keys):
    _write_queue(sandbox.world / "aspirations.jsonl", [same("g-1-1", created="2026-12-01T00:00:00")])
    res = _evaluate(sandbox, _unfiled(same("g-1-2")))
    assert res["would_block"] is True
    failing = _failing(res)
    assert [c["name"] for c in failing] == ["detector_repeat"]
    assert failing[0]["survivor"] == "g-1-1" and failing[0]["family"] == fam
    assert res["remedy"]["shape"] == "identifier-overlap"   # a trim cannot clear a repeat; reading the survivor can
    assert decisions == ["block"]


@pytest.mark.parametrize("fam,same,new,keys", FAMILY_CASES, ids=CASE_IDS)
def test_the_gate_files_a_proposal_that_adds_a_subject(sandbox, only_repeat, decisions, fam, same, new, keys):
    _write_queue(sandbox.world / "aspirations.jsonl", [same("g-1-1")])
    res = _evaluate(sandbox, _unfiled(new("g-1-2")))
    assert res["would_block"] is False and _failing(res) == []


def test_the_gate_finds_a_survivor_in_the_filers_own_queue(sandbox, only_repeat):
    _write_queue(sandbox.agents / "agent-a" / "aspirations.jsonl", [defer_goal("g-1-1", ["g-9-1"])])
    chk = _failing(_evaluate(sandbox, defer_goal(None, ["g-9-1"])))[0]
    assert chk["survivor_source"] == "agent:agent-a"


def test_the_gate_files_a_repeat_whose_only_survivor_sits_in_another_agents_queue(sandbox, only_repeat):
    """ note 6: fold cannot append to another agent's private queue, so refusing the filing would
    leave the finding in no goal and in no note. It is filed instead."""
    _write_queue(sandbox.agents / "agent-b" / "aspirations.jsonl", [defer_goal("g-1-1", ["g-9-1"])])
    res = _evaluate(sandbox, defer_goal(None, ["g-9-1"]))
    assert res["would_block"] is False and _failing(res) == []


def test_the_gate_ignores_a_goal_outside_every_family(sandbox, only_repeat):
    _write_queue(sandbox.world / "aspirations.jsonl", [defer_goal("g-1-1", ["g-9-1"])])
    res = _evaluate(sandbox, {"title": "Fix: unrelated", "description": "d", "origin_signal": "idea:x"})
    assert res["would_block"] is False
    assert [c["reason"] for c in res["checks"] if c["name"] == "detector_repeat"] == ["not a detector family"]


def test_a_completed_survivor_does_not_block_the_gate(sandbox, only_repeat):
    _write_queue(sandbox.world / "aspirations.jsonl", [defer_goal("g-1-1", ["g-9-1"], status="completed")])
    assert _evaluate(sandbox, defer_goal(None, ["g-9-1"]))["would_block"] is False


def test_a_generic_override_does_not_clear_a_repeat(sandbox, only_repeat, decisions):
    """The sweep files with --override-all and defer-drift retries with an override that names no match: both
    clear every other check in legacy mode, so this check must hold on its own."""
    _write_queue(sandbox.world / "aspirations.jsonl", [defer_goal("g-1-1", ["g-9-1"])])
    res = _evaluate(sandbox, defer_goal(None, ["g-9-1"]), override="insight-trigger conversion (sweep): msg-1")
    assert res["would_block"] is True and decisions == ["block"]


def test_an_override_that_names_another_goal_does_not_clear_a_repeat(sandbox, only_repeat, decisions):
    _write_queue(sandbox.world / "aspirations.jsonl", [defer_goal("g-1-1", ["g-9-1"])])
    res = _evaluate(sandbox, defer_goal(None, ["g-9-1"]), override="g-9-9 is the real owner of this")
    assert res["would_block"] is True and decisions == ["block"]


def test_an_override_that_names_the_survivor_clears_it(sandbox, only_repeat, decisions):
    _write_queue(sandbox.world / "aspirations.jsonl", [defer_goal("g-1-1", ["g-9-1"])])
    res = _evaluate(sandbox, defer_goal(None, ["g-9-1"]),
                    override="g-1-1 was read: its drift is a different cause, so file anyway")
    assert res["would_block"] is False and decisions == ["override"]


def test_the_gate_blocks_a_repeat_with_every_real_check_running(sandbox):
    _write_queue(sandbox.world / "aspirations.jsonl", [defer_goal("g-1-1", ["g-9-1"])])
    res = _evaluate(sandbox, defer_goal(None, ["g-9-1"]))
    assert res["would_block"] is True
    assert "detector_repeat" in [c["name"] for c in _failing(res)]


# --- 6. the three filers --------------------------------------------------------------------------------

def _boxed_refusal():
    """The refusal body a repeat draws: an open goal g-1-1 already names the subject."""
    return _refusal_body(_repeat_for_fold())


@pytest.fixture
def fold_calls(monkeypatch):
    calls = []

    def fake_fold(rep, runner=None):
        calls.append(rep["survivor"])
        return fake_fold.result

    fake_fold.result = (True, "ok")
    monkeypatch.setattr(dr, "fold", fake_fold)
    fake_fold.calls = calls
    return fake_fold


@pytest.fixture(scope="module")
def hk():
    return _load("hk_detector_repeat_under_test", "housekeeping-tick.py")


def test_housekeeping_filer_folds_a_repeat_instead_of_failing(hk, monkeypatch, fold_calls):
    monkeypatch.setattr(hk.subprocess, "run", lambda *a, **k: _Proc(1, "", "HTTP 400: " + _boxed_refusal()))
    assert hk._add_goal({"title": "t"}) == {
        "filed": False, "suppressed": "detector-repeat", "survivor": "g-1-1", "folded": True}
    assert fold_calls.calls == ["g-1-1"]


def test_housekeeping_filer_says_so_when_the_note_could_not_be_appended(hk, monkeypatch, fold_calls):
    fold_calls.result = (False, "boom")
    monkeypatch.setattr(hk.subprocess, "run", lambda *a, **k: _Proc(1, "", _boxed_refusal()))
    res = hk._add_goal({"title": "t"})
    assert res["suppressed"] == "detector-repeat" and res["folded"] is False and res["fold_error"] == "boom"


def test_housekeeping_filer_keeps_the_failure_shape_for_any_other_refusal(hk, monkeypatch, fold_calls):
    monkeypatch.setattr(hk.subprocess, "run", lambda *a, **k: _Proc(1, "", "daemon unreachable"))
    assert hk._add_goal({"title": "t"}) == {"filed": False, "rc": 1, "stderr": "daemon unreachable"}
    assert fold_calls.calls == []
    monkeypatch.setattr(hk.subprocess, "run", lambda *a, **k: _Proc(0, "{}", ""))
    assert hk._add_goal({"title": "t"}) == {"filed": True}


@pytest.fixture(scope="module")
def dd():
    return _load("dd_detector_repeat_under_test", "defer-drift-check.py")


def test_defer_drift_filer_folds_a_repeat_and_skips_the_override_retry(dd, monkeypatch, fold_calls):
    calls = []

    def fake_add(asp_id, record, source="world", overrides=None):
        calls.append(overrides)
        raise dd._rt.RtError("blocked", status=400, body=_boxed_refusal())

    monkeypatch.setattr(dd._rt, "aspirations_add_goal", fake_add)
    monkeypatch.setattr(dd, "_build_investigate", lambda entries: {"title": "t"})
    assert dd._file_investigate("asp-9", []) == "<already-covered:g-1-1>"
    assert calls == [None] and fold_calls.calls == ["g-1-1"]


def test_defer_drift_filer_still_retries_a_refusal_that_is_not_a_repeat(dd, monkeypatch, fold_calls):
    calls = []

    def fake_add(asp_id, record, source="world", overrides=None):
        calls.append(overrides)
        if overrides is None:
            raise dd._rt.RtError("blocked", status=400, body='{"error": "goal_duplication_blocked"}')
        return {"goal_id": "g-new-1"}

    monkeypatch.setattr(dd._rt, "aspirations_add_goal", fake_add)
    monkeypatch.setattr(dd, "_build_investigate", lambda entries: {"title": "t"})
    assert dd._file_investigate("asp-9", []) == "g-new-1"
    assert len(calls) == 2 and "Duplication" in calls[1] and fold_calls.calls == []


def test_defer_drift_main_reports_the_audit_that_covers_it(dd, monkeypatch, capsys, fold_calls):
    drifted = {"id": "g-304-11", "status": "pending", "title": "A drifted goal",
               "defer_reason": "precondition_unmet: window completes",
               "deferred_until": "2026-05-26T00:00:00", "_source": "world", "_aspiration_id": "asp-304",
               "verification": {"preconditions": None}}
    monkeypatch.setattr(dd, "_read_goals", lambda source: [drifted] if source == "world" else [])

    def fake_add(asp_id, record, source="world", overrides=None):
        raise dd._rt.RtError("blocked", status=400, body=_boxed_refusal())

    monkeypatch.setattr(dd._rt, "aspirations_add_goal", fake_add)
    monkeypatch.setattr(sys, "argv", ["defer-drift-check.py", "--apply", "--metrics-log", ""])
    assert dd.main() == 0
    res = json.loads(capsys.readouterr().out)
    assert res["investigate_filed"] is None and res["investigate_covered_by"] == "g-1-1"
    assert "investigate_error" not in res


@pytest.fixture(scope="module")
def its():
    return _load("its_detector_repeat_under_test", "insight-trigger-sweep.py")


def _trigger():
    return {"msg_id": POST, "author": "agent-a"}


def test_sweep_files_a_folded_digest_as_a_converted_trigger(its, monkeypatch, fold_calls):
    monkeypatch.setattr(its, "_build_goal_payload", lambda trigger: {"title": "t", "tags": []})

    def fake_add(asp, payload, source="world", overrides=None):
        raise its._rt.RtError("blocked", status=400, body=_boxed_refusal())

    monkeypatch.setattr(its._rt, "aspirations_add_goal", fake_add)
    res = its.file_goal(_trigger())
    assert res["rc"] == 0 and res["folded_into"] == "g-1-1" and fold_calls.calls == ["g-1-1"]


def test_sweep_retries_a_digest_whose_note_could_not_be_appended(its, monkeypatch, fold_calls):
    fold_calls.result = (False, "boom")
    monkeypatch.setattr(its, "_build_goal_payload", lambda trigger: {"title": "t", "tags": []})

    def fake_add(asp, payload, source="world", overrides=None):
        raise its._rt.RtError("blocked", status=400, body=_boxed_refusal())

    monkeypatch.setattr(its._rt, "aspirations_add_goal", fake_add)
    res = its.file_goal(_trigger())
    assert res["rc"] == 1 and "folded_into" not in res and "note not appended" in res["stderr"]


def test_sweep_keeps_the_failure_shape_for_any_other_refusal(its, monkeypatch, fold_calls):
    monkeypatch.setattr(its, "_build_goal_payload", lambda trigger: {"title": "t", "tags": []})

    def fake_add(asp, payload, source="world", overrides=None):
        raise its._rt.RtError("bad", status=400, body='{"error": "scaffolded_exploration_blocked"}')

    monkeypatch.setattr(its._rt, "aspirations_add_goal", fake_add)
    res = its.file_goal(_trigger())
    assert res["rc"] == 400 and "folded_into" not in res and fold_calls.calls == []


def test_sweep_counts_a_folded_digest_as_converted(its, monkeypatch, tmp_path):
    """load_converted_ids reads the marker goal-field-append writes beside the note, so a post folded into an
    open goal is not offered again; a note of another kind (occ-...) converts nothing."""
    agents = tmp_path / "agents"
    agents.mkdir()
    world = tmp_path / "aspirations.jsonl"
    note = f"OCCURRENCE: folded.\nAuto-signed: x\n[appended:digest-fold-{POST}]"
    other = "OCCURRENCE: folded.\nAuto-signed: x\n[appended:occ-0123456789]"
    world.write_text(json.dumps({"id": "asp-9", "goals": [
        {"id": "g-1-1", "status": "candidate", "progress_note": note},
        {"id": "g-1-2", "status": "candidate", "progress_note": other,
         "origin_signal": "insight_trigger:msg-20261201-100000-agent-2"}]}) + "\n", encoding="utf-8")
    monkeypatch.setattr(its, "WORLD_ASPS", world)
    monkeypatch.setattr(its, "_agents_root", lambda: agents)
    ids = its.load_converted_ids()
    assert POST in ids and "msg-20261201-100000-agent-2" in ids and "occ-0123456789" not in ids


# --- 7. foxtrot's eight notes on ddef8c804a () ------------------------------------------------

def _trigger_ids(n):
    return [f"msg-20261210-{i:06d}-agent-b-{i + 1}" for i in range(n)]


def _digest_note(post, triggers):
    """The occurrence the gate folds for one digest post, and the block goal-field-append would write for it."""
    survivor = aged_goal("g-1-1", "seat-a", "msg-20261130-090000-agent-1", ["msg-20261129-100000-agent-b-1"])
    proposal = aged_goal(None, "seat-a", post, triggers)
    occ = dr.occurrence(proposal, dr.find_repeat(proposal, _open(survivor), NOW), NOW)
    return occ, occ["text"] + "\nAuto-signed: test\n[appended:" + occ["marker"] + "]"


def _ago(hours, now=NOW):
    return (now - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S")


# note 2: no trigger a digest carries goes unnamed

def test_a_digest_note_names_every_trigger_it_carries():
    ids = _trigger_ids(25)
    occ, _ = _digest_note(POST, ids)
    assert all(t in occ["text"] for t in ids)
    assert occ["text"].count("from agent-b on #coordination") == dr.MAX_QUOTED_TRIGGERS
    assert f"+{25 - dr.MAX_QUOTED_TRIGGERS} more: " + ", ".join(ids[dr.MAX_QUOTED_TRIGGERS:]) in occ["text"]


def test_a_digest_note_that_quotes_every_line_adds_no_more_list():
    occ, _ = _digest_note(POST, _trigger_ids(dr.MAX_QUOTED_TRIGGERS))
    assert " more: " not in occ["text"]


# note 1: what a survivor carries can be read back from the notes that put it there

GROOM_NOTE = (
    "MERGED IN by grooming (2026-12-12T19:16:03): candidate g-9-2 (Apply: triage-aged-triggers - 2 "
    "insight_trigger(s) addressed to seat-a aged out of the 24.0h conversion window with no co) folds into this "
    "goal. Evidence: Same holder seat-a (id overlap measured across the holder's digests: 0): "
    "msg-20261207-212202-agent-b-1582 action=order severity=informs age=25.6h; "
    "msg-20261207-211510-agent-c-1572 action=ruling severity=informs age=25.7h. Folding keeps them on the "
    "survivor. Not closed as moot.\nAuto-signed: test\n[appended:groom-merge-g-9-2]")


def test_carried_trigger_ids_reads_a_groom_merge_note():
    assert dr.carried_trigger_ids(GROOM_NOTE) == ["msg-20261207-212202-agent-b-1582",
                                                  "msg-20261207-211510-agent-c-1572"]


def test_carried_trigger_ids_reads_back_every_id_a_fold_note_wrote():
    ids = _trigger_ids(25)
    _, block = _digest_note(POST, ids)
    assert dr.carried_trigger_ids(block) == ids


def test_carried_trigger_ids_counts_each_id_once_across_blocks():
    _, block = _digest_note(POST, _trigger_ids(3))
    assert dr.carried_trigger_ids(GROOM_NOTE + "\n\n" + block + "\n\n" + block) == (
        ["msg-20261207-212202-agent-b-1582", "msg-20261207-211510-agent-c-1572"] + _trigger_ids(3))


def test_carried_trigger_ids_ignores_notes_that_carry_no_trigger():
    note = ("Pointer: see msg-20261203-111111-agent-b-5 action=review for the verdict.\n[appended:bravo-pointer]\n\n"
            "OCCURRENCE (2026-12-12T19:00:00): the defer-drift-audit detector filed this finding again. "
            "Subject: g-9-1, g-9-2.\n[appended:occ-0123456789]")
    assert dr.carried_trigger_ids(note) == []
    assert dr.carried_trigger_ids("") == [] and dr.carried_trigger_ids(None) == []


# note 6: a survivor nobody is working stops holding the finding

def _survivor(status, **fields):
    g = defer_goal("g-1-1", ["g-9-1"], status=status)
    g.update(fields)
    return g


@pytest.mark.parametrize("status,field,age,holds", [
    ("candidate", None, 0, True),
    ("pending", "created_at", 5000, True),         # the queue entry itself holds however old it is
    ("blocked", "blocked_since", 71, True),
    ("blocked", "blocked_since", 73, False),
    ("in-progress", "claimed_at", 71, True),
    ("in-progress", "claimed_at", 73, False),
])
def test_a_blocked_or_claimed_survivor_holds_only_while_the_decision_that_put_it_there_is_recent(
        status, field, age, holds):
    """last_modified is an hour old in every case: each fold's own append bumps it, so it cannot show idleness."""
    g = _survivor(status, last_modified=_ago(1))
    if field:
        g[field] = _ago(age)
    assert (dr.find_repeat(defer_goal(None, ["g-9-1"]), _open(g), NOW) is not None) is holds


def test_a_survivor_deferred_far_out_holds_only_while_the_defer_is_recent():
    far = (NOW + dt.timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%S")
    soon = (NOW + dt.timedelta(hours=10)).strftime("%Y-%m-%dT%H:%M:%S")
    prop = defer_goal(None, ["g-9-1"])
    assert dr.find_repeat(prop, _open(_survivor("pending", deferred_until=far, defer_reason_set_at=_ago(100))),
                          NOW) is None
    assert dr.find_repeat(prop, _open(_survivor("pending", deferred_until=far, defer_reason_set_at=_ago(2))),
                          NOW) is not None
    # a short defer is not a far one: the goal is back in the queue within the horizon
    assert dr.find_repeat(prop, _open(_survivor("pending", deferred_until=soon, defer_reason_set_at=_ago(500))),
                          NOW) is not None


def test_a_survivor_whose_timestamp_cannot_be_read_keeps_holding():
    g = _survivor("blocked", blocked_since="not a time", last_modified=None)
    assert dr.find_repeat(defer_goal(None, ["g-9-1"]), _open(g), NOW) is not None


def test_a_stale_survivor_does_not_hide_a_fresh_one_from_the_survivor_choice():
    stale = _survivor("blocked", blocked_since=_ago(500))
    fresh = dict(_survivor("candidate"), id="g-1-2", created_at="2026-12-01T00:00:00")
    rep = dr.find_repeat(defer_goal(None, ["g-9-1"]), _open(stale, fresh), NOW)
    assert rep["survivor"] == "g-1-2"


def test_a_survivor_in_another_agents_queue_holds_nothing_for_this_filer():
    survivor, prop = _survivor("candidate"), defer_goal(None, ["g-9-1"])
    assert dr.find_repeat(prop, _open(survivor, label="agent:agent-b"), NOW, filer_agent="agent-a") is None
    assert dr.find_repeat(prop, _open(survivor, label="agent:agent-a"), NOW, filer_agent="agent-a") is not None
    assert dr.find_repeat(prop, _open(survivor, label="world"), NOW, filer_agent="agent-a") is not None
    assert dr.find_repeat(prop, _open(survivor, label="agent:agent-b"), NOW) is not None   # caller without an agent
    assert dr.find_repeat(prop, _open(survivor, label="agent:agent-b"), NOW, filer_agent="") is None


def test_fold_and_the_gate_agree_on_which_queues_a_note_can_reach(monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "agent-a")
    for label in ("world", "agent:agent-a", "agent:agent-b", "agent:"):
        reachable = dr.can_fold_into(label, "agent-a")
        wrote = []
        ok, _ = dr.fold(_repeat_for_fold(source_label=label),
                        runner=lambda cmd, **kw: (wrote.append(cmd), _Proc(0))[1])
        assert ok is reachable and bool(wrote) is reachable, label


def test_the_gate_files_a_repeat_whose_only_survivor_is_a_stale_blocked_goal(sandbox, only_repeat):
    now = dt.datetime.now()
    stale = _survivor("blocked", blocked_since=_ago(200, now), last_modified=_ago(1, now))
    _write_queue(sandbox.world / "aspirations.jsonl", [stale])
    assert _evaluate(sandbox, defer_goal(None, ["g-9-1"]))["would_block"] is False
    fresh = _survivor("blocked", blocked_since=_ago(5, now), last_modified=_ago(1, now))
    _write_queue(sandbox.world / "aspirations.jsonl", [fresh])
    assert _evaluate(sandbox, defer_goal(None, ["g-9-1"]))["would_block"] is True


# note 5: an import-time defect in detector_repeat must not take goal filing with it

def test_a_broken_detector_repeat_import_costs_the_five_families_their_fold_and_nothing_else(
        monkeypatch, sandbox, capsys):
    monkeypatch.delattr(sys.modules["gates"], "detector_repeat")
    monkeypatch.setitem(sys.modules, "gates.detector_repeat", None)      # the import now raises
    name = "gd_without_detector_repeat"
    try:
        fresh = _load(name, "gates/goal_duplication.py")
        assert fresh._detector_repeat is None and "detector_repeat" in fresh._DETECTOR_REPEAT_IMPORT_ERROR
        assert "detector_repeat unavailable" in capsys.readouterr().err
        # another check fails, so the override path walks the failing list: it must not reach for the missing module
        monkeypatch.setattr(fresh, "_check_recent_completions", lambda *a, **k: {
            "name": "recent_completions", "passed": False, "reason": "forced failure", "matches": []})
        for override, blocks in ((None, True), ("any justification", False)):
            res = fresh.evaluate(defer_goal(None, ["g-9-1"]), override_duplication=override,
                                 agent_name="agent-a", world_dir=sandbox.world, project_root=sandbox.repo)
            chk = [c for c in res["checks"] if c["name"] == "detector_repeat"]
            assert len(chk) == 1 and chk[0]["passed"] is True and "unavailable" in chk[0]["reason"]
            assert res["would_block"] is blocks, override
    finally:
        sys.modules.pop(name, None)


# note 4: a fold marker that rotated out of the live note is still a converted digest

@pytest.fixture(scope="module")
def gfa():
    return _load("gfa_detector_repeat_under_test", "goal-field-append.py")


class _Ok:
    returncode, stdout, stderr = 0, "", ""


def test_a_fold_marker_that_rotation_moved_to_the_archive_still_counts_as_converted(
        gfa, its, monkeypatch, tmp_path):
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    sink = tmp_path / "audit-reports" / "goal-note-archive" / "g-1-1.progress_note.md"
    sink.parent.mkdir(parents=True)
    store = {"value": None}
    monkeypatch.setattr(gfa, "_sink_path", lambda g, f: sink)
    monkeypatch.setattr(gfa, "read_goal", lambda g, s: {"progress_note": store["value"]})

    def fake_run(argv, **kw):
        store["value"] = kw.get("input")
        return _Ok()

    monkeypatch.setattr(gfa, "_run", fake_run)

    posts, blocks = [], []
    while sum(len(b.encode()) for b in blocks) <= gfa.ROTATE_AT_BYTES:      # a survivor fed digests until it rotates
        post = f"msg-20261201-{len(posts):06d}-agent-9-{len(posts) + 1}"
        posts.append(post)
        blocks.append(_digest_note(post, _trigger_ids(25))[1])
    pre = "\n\n".join(blocks)
    store["value"] = pre
    live = gfa.rotate_oversize("g-1-1", "progress_note", "world", pre)

    assert live.startswith(gfa.ROTATE_NOTICE_HEAD)
    in_live = {p for p in posts if f"[appended:digest-fold-{p}]" in live}
    in_sink = {p for p in posts if f"[appended:digest-fold-{p}]" in sink.read_text(encoding="utf-8")}
    assert in_sink and not (in_sink & in_live), "rotation moved the oldest markers out of the live note"
    assert in_live | in_sink == set(posts), "and nothing was lost"

    world = tmp_path / "aspirations.jsonl"
    world.write_text(json.dumps({"id": "asp-9", "goals": [
        {"id": "g-1-1", "status": "candidate", "progress_note": live}]}) + "\n", encoding="utf-8")
    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr(its, "WORLD_ASPS", world)
    monkeypatch.setattr(its, "_agents_root", lambda: agents)
    assert set(posts) <= its.load_converted_ids()
    # the control: without the archive the evicted digests would be offered to the sweep again
    sink.unlink()
    assert set(posts) - its.load_converted_ids() == in_sink
