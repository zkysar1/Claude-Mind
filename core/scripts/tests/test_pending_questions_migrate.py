"""test_pending_questions_migrate.py — pending-questions-migrate retires the YAML ( u5).

Every open entry of a pending-questions.yaml becomes a goal through the one filing path
(pending-questions-add.sh), unless a goal already carries origin_signal pending_question:<id>;
the entry is then flipped in place to ``superseded`` with ``migrated_to_goal``. Pinned here:

  1. N pending entries -> N goals, in every container shape, and the file keeps its shape.
  2. Idempotent: a second run files and writes nothing; an interrupted run (goal filed, entry
     not yet flipped) is finished by the next one without a second goal.
  3. An entry a live goal already carries is not filed again; a TERMINAL carrier is a problem
     for a human, never a silent re-file.
  4. Order: file, READ BACK, then flip. Anything that failed or was not seen on read-back stays
     pending and is named in ``problems``; the next run converges.
  5. A goal store that cannot be read writes nothing (exit 4). That does not stop answered
     entries from being canonicalised, which never needs the store.
  6. The flip re-checks under the lock: a question answered in the meantime keeps its answer.
  7. Aspiration: the entry's own goal ids first (never a timestamp-style id), else
     --default-aspiration, else needs_aspiration.
  8. answered / agent_answered -> resolved (the transition the sweep's --apply-cleanup did).
  9. The child process files as the entry's OWNER with no goal in flight; source_goal rides.
 10. The REAL writer accepts exactly what the migration passes it.
 11. The flipped status is one the SSOT reads as settled and closed.
 12. A backend refresh that fails inside the If-Match retry is REPORTED, not swallowed silently
     (g-306-218), and the retry still runs.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (SCRIPT_DIR, CORE_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

# PQ_MIGRATE_UNDER_TEST points the suite at a scratch copy; mutation controls run that way.
_TARGET = os.environ.get("PQ_MIGRATE_UNDER_TEST") or str(CORE_SCRIPTS / "pending_questions_migrate.py")
_spec = importlib.util.spec_from_file_location("pending_questions_migrate_under_test", _TARGET)
pqm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pqm)


class World:
    """In-memory goal store plus the add script, replacing pqg.fetch_question_goals and pqm._run_add."""

    def __init__(self):
        self.goals = []
        self.calls = []          # (flag -> value, the env keys that matter)
        self.fail = {}           # qid -> (rc, stderr)
        self.read_error = None
        self.invisible = set()   # qids whose goal the read-back cannot see
        self.on_add = None       # callback(qid): a concurrent writer acting during the add
        self.seq = 700

    def fetch(self):
        if self.read_error:
            return [], self.read_error
        return [g for g in self.goals if pqm.pqg.question_id(g) not in self.invisible], None

    def add(self, argv, env):
        a = dict(zip(argv[::2], argv[1::2]))
        qid = a["--id"]
        self.calls.append((a, {k: env.get(k) for k in ("MIND_AGENT", "MIND_GOAL_ID")}))
        if qid in self.fail:
            rc, err = self.fail[qid]
            return rc, "", err
        if any(pqm.pqg.question_id(g) == qid for g in self.goals):
            return 2, "", "pending-questions-add: duplicate question id '%s'" % qid
        if self.on_add:
            self.on_add(qid)
        self.seq += 1
        gid = "g-999-%d" % self.seq
        self.goals.append({"goal_id": gid, "origin_signal": "pending_question:" + qid, "status": "pending"})
        return 0, "pending-questions-add: filed %s (%s) for %s\n" % (gid, a["--aspiration"], qid), ""

    def added(self):
        return [c[0]["--id"] for c in self.calls]

    def goal_for(self, qid):
        return next(g["goal_id"] for g in self.goals if pqm.pqg.question_id(g) == qid)


@pytest.fixture(autouse=True)
def local_backend(monkeypatch):
    from storage_backend import LocalBackend

    be = LocalBackend()
    monkeypatch.setattr(pqm, "get_backend", lambda: be)


@pytest.fixture
def world(monkeypatch):
    w = World()
    monkeypatch.setattr(pqm.pqg, "fetch_question_goals", w.fetch)
    monkeypatch.setattr(pqm, "_run_add", w.add)
    return w


def entry(qid, **kw):
    e = {"id": qid, "status": "pending", "question": "should we ship %s?" % qid,
         "default_action": "ship it", "context": "gates g-374-12", "created": "2026-10-20",
         "priority": "HIGH", "type": "decision-review"}
    e.update(kw)
    return e


def write_yaml(path, entries, shape="C"):
    doc = {"questions": entries} if shape == "A" else [{"questions": entries}] if shape == "B" else entries
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def load(path):
    return pqm.flatten(yaml.safe_load(path.read_text(encoding="utf-8")))


def by_id(path):
    return {e["id"]: e for e in load(path)}


def run(path, agent="bravo", **kw):
    return pqm.migrate_file(agent, path, **kw)


@pytest.fixture
def pq(tmp_path):
    return tmp_path / "pending-questions.yaml"


# ── 1. N pending entries become N goals ───────────────────────────────────────

@pytest.mark.parametrize("shape", ["A", "B", "C"])
def test_n_pending_entries_become_n_goals_and_are_flipped_in_place(pq, world, shape):
    keep = entry("pq-done", status="resolved", answer="yes", resolved_at="2026-10-01T00:00:00", resolution="done")
    write_yaml(pq, [entry("pq-a"), keep, entry("pq-b"), entry("pq-c")], shape)
    res, rc = run(pq)
    assert rc == 0 and res["problems"] == []
    c = res["counts"]
    assert (c["pending"], c["filed"], c["flipped"], c["closed"]) == (3, 3, 3, 1)
    assert sorted(pqm.pqg.question_id(g) for g in world.goals) == ["pq-a", "pq-b", "pq-c"]
    got = by_id(pq)
    for q in ("pq-a", "pq-b", "pq-c"):
        assert got[q]["status"] == "superseded"
        assert got[q]["migrated_to_goal"] == world.goal_for(q)
        assert world.goal_for(q) in got[q]["resolution"] and got[q]["resolved_at"]
        assert got[q]["question"] == "should we ship %s?" % q       # the old entry is flipped, not rewritten
    assert got["pq-done"] == keep
    doc = yaml.safe_load(pq.read_text(encoding="utf-8"))
    if shape == "A":
        assert set(doc) == {"questions"}
    elif shape == "B":
        assert len(doc) == 1 and set(doc[0]) == {"questions"}
    else:
        assert all("id" in x for x in doc)


# ── 2. idempotent ─────────────────────────────────────────────────────────────

def test_a_second_run_files_nothing_and_writes_nothing(pq, world):
    write_yaml(pq, [entry("pq-a"), entry("pq-b")])
    assert run(pq)[1] == 0
    before, goals, calls = pq.read_bytes(), len(world.goals), len(world.calls)
    res, rc = run(pq)
    assert rc == 0 and res["counts"]["pending"] == 0 and res["counts"]["closed"] == 2
    assert (pq.read_bytes(), len(world.goals), len(world.calls)) == (before, goals, calls)


def test_an_interrupted_run_is_finished_without_a_second_goal(pq, world):
    # The goals exist (a previous run filed them) but the entries were never flipped.
    world.goals += [{"goal_id": "g-555-1", "origin_signal": "pending_question:pq-a", "status": "pending"},
                    {"goal_id": "g-555-2", "origin_signal": "pending_question:pq-b", "status": "pending"}]
    write_yaml(pq, [entry("pq-a"), entry("pq-b")])
    res, rc = run(pq)
    assert rc == 0 and world.calls == []
    assert res["counts"]["already_carried"] == 2 and res["counts"]["filed"] == 0 and res["counts"]["flipped"] == 2
    assert {q: e["migrated_to_goal"] for q, e in by_id(pq).items()} == {"pq-a": "g-555-1", "pq-b": "g-555-2"}


# ── 3. a goal already carries it ──────────────────────────────────────────────

def test_an_entry_a_live_goal_already_carries_is_not_filed_again(pq, world):
    world.goals.append({"goal_id": "g-555-1", "origin_signal": "pending_question:pq-a", "status": "pending"})
    write_yaml(pq, [entry("pq-a"), entry("pq-b")])
    res, rc = run(pq)
    assert rc == 0 and world.added() == ["pq-b"]
    assert by_id(pq)["pq-a"]["status"] == "superseded" and by_id(pq)["pq-a"]["migrated_to_goal"] == "g-555-1"


@pytest.mark.parametrize("goal_status", ["completed", "skipped"])
def test_a_terminal_carrier_is_left_for_a_human_and_never_refiled(pq, world, goal_status):
    world.goals.append({"goal_id": "g-555-1", "origin_signal": "pending_question:pq-a", "status": goal_status})
    write_yaml(pq, [entry("pq-a")])
    before = pq.read_bytes()
    res, rc = run(pq)
    assert rc == 1 and world.calls == [] and pq.read_bytes() == before
    assert [p["problem"] for p in res["problems"]] == ["carrier_terminal"]


def test_an_open_carrier_beats_an_older_closed_copy(pq, world):
    world.goals += [{"goal_id": "g-555-1", "origin_signal": "pending_question:pq-a", "status": "completed"},
                    {"goal_id": "g-555-2", "origin_signal": "pending_question:pq-a", "status": "pending"}]
    write_yaml(pq, [entry("pq-a")])
    assert run(pq)[1] == 0 and by_id(pq)["pq-a"]["migrated_to_goal"] == "g-555-2"


# ── 4. file, read back, then flip ─────────────────────────────────────────────

def test_a_failed_filing_stays_pending_and_the_next_run_converges(pq, world):
    write_yaml(pq, [entry("pq-a"), entry("pq-b")])
    world.fail["pq-b"] = (3, "pending-questions-add: could not file the goal")
    res, rc = run(pq)
    assert rc == 1
    assert res["problems"] == [{"id": "pq-b", "problem": "file_failed",
                                "detail": "pending-questions-add: could not file the goal"}]
    got = by_id(pq)
    assert got["pq-a"]["status"] == "superseded" and got["pq-b"]["status"] == "pending"
    del world.fail["pq-b"]
    res, rc = run(pq)
    assert rc == 0 and world.added() == ["pq-a", "pq-b", "pq-b"] and by_id(pq)["pq-b"]["status"] == "superseded"


def test_a_duplicate_refusal_is_named_as_one(pq, world):
    write_yaml(pq, [entry("pq-a")])
    world.fail["pq-a"] = (2, "pending-questions-add: duplicate question id 'pq-a'")
    res, rc = run(pq)
    assert rc == 1 and res["problems"][0]["detail"].startswith("duplicate: ")


def test_a_goal_not_seen_on_read_back_is_not_trusted(pq, world):
    write_yaml(pq, [entry("pq-a")])
    world.invisible = {"pq-a"}
    res, rc = run(pq)
    assert rc == 1 and by_id(pq)["pq-a"]["status"] == "pending"
    assert [p["problem"] for p in res["problems"]] == ["verify_failed"] and res["counts"]["filed"] == 0
    world.invisible = set()
    res, rc = run(pq)   # the goal is there now: it is carried, not filed a second time
    assert rc == 0 and world.added() == ["pq-a"] and by_id(pq)["pq-a"]["status"] == "superseded"


# ── 5. an unreadable goal store ───────────────────────────────────────────────

def test_an_unreadable_goal_store_writes_nothing(pq, world):
    write_yaml(pq, [entry("pq-a")])
    before = pq.read_bytes()
    world.read_error = "question-goal read failed: boom"
    res, rc = run(pq)
    assert rc == 4 and res["error"] == "question-goal read failed: boom"
    assert world.calls == [] and pq.read_bytes() == before


def test_a_dead_goal_store_does_not_stop_answered_entries_being_canonicalised(pq, world):
    write_yaml(pq, [entry("pq-ans", status="answered", answer="use A")])
    world.read_error = "boom"
    res, rc = run(pq)
    assert rc == 0 and by_id(pq)["pq-ans"]["status"] == "resolved"


# ── 6. re-checked under the lock ──────────────────────────────────────────────

def test_a_question_answered_in_the_meantime_keeps_its_answer(pq, world):
    write_yaml(pq, [entry("pq-a"), entry("pq-b")])

    def concurrent(qid):
        if qid == "pq-a":
            write_yaml(pq, [dict(e, status="answered", answer="yes") if e["id"] == "pq-a" else e for e in load(pq)])

    world.on_add = concurrent
    res, rc = run(pq)
    got = by_id(pq)
    assert got["pq-a"]["status"] == "answered" and got["pq-a"]["answer"] == "yes"
    assert got["pq-b"]["status"] == "superseded"
    assert rc == 1 and [p["problem"] for p in res["problems"]] == ["changed_under_lock"]


def test_a_write_that_did_not_land_is_reported_not_trusted(pq, world, monkeypatch):
    write_yaml(pq, [entry("pq-a")])
    before = pq.read_bytes()
    be = pqm.get_backend()
    monkeypatch.setattr(be, "write_text", lambda path, text: None)   # the store acknowledged and kept nothing
    res, rc = run(pq)
    assert rc == 5 and "read-back" in res["error"] and pq.read_bytes() == before
    assert res["counts"]["flipped"] == 0


# ── 7. aspiration ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("fields, want", [
    ({"source_goal": "g-12-3", "context": "g-374-12"}, "asp-12"),                  # the entry's own goal wins
    ({"context": "gates g-374-12 and g-5-1"}, "asp-374"),                          # first in context
    ({"context": "none", "question": "is g-88-1 wanted?"}, "asp-88"),              # then the question text
    ({"context": "none", "id": "pq-g-380-08-efs-data-path"}, "asp-380"),           # then the id itself
    ({"context": "g-20261023-203339 g-20261023-195515"}, ""),                     # a timestamp is not a goal
    ({"context": "no goal here"}, ""),
])
def test_the_aspiration_comes_from_the_goals_an_entry_names(fields, want):
    assert pqm.derive_aspiration(entry("pq-x", **fields)) == want


def test_an_entry_naming_no_goal_needs_an_aspiration(pq, world):
    write_yaml(pq, [entry("pq-lonely", context="nothing to see")])
    before = pq.read_bytes()
    res, rc = run(pq)
    assert rc == 1 and world.calls == [] and pq.read_bytes() == before
    assert [p["problem"] for p in res["problems"]] == ["needs_aspiration"]
    res, rc = run(pq, default_aspiration="asp-115")
    assert rc == 0 and world.calls[0][0]["--aspiration"] == "asp-115"


def test_the_default_aspiration_never_overrides_one_the_entry_names(pq, world):
    write_yaml(pq, [entry("pq-a")])
    assert run(pq, default_aspiration="asp-115")[1] == 0
    assert world.calls[0][0]["--aspiration"] == "asp-374"


# ── 8. answered entries ───────────────────────────────────────────────────────

def test_answered_entries_become_resolved_with_their_answer_intact(pq, world):
    write_yaml(pq, [entry("pq-ans", status="answered", answer="use A", resolved_at="2026-10-02T00:00:00"),
                    entry("pq-agt", status="agent_answered", answer="agent says B")])
    res, rc = run(pq)
    got = by_id(pq)
    assert rc == 0 and res["counts"]["discharged"] == 2 and world.calls == []
    assert got["pq-ans"]["status"] == got["pq-agt"]["status"] == "resolved"
    assert (got["pq-ans"]["answer"], got["pq-agt"]["answer"]) == ("use A", "agent says B")
    assert got["pq-ans"]["resolved_at"] == "2026-10-02T00:00:00" and got["pq-agt"]["resolved_at"]
    assert got["pq-ans"]["resolution"] and got["pq-agt"]["resolution"]


def test_settled_and_unknown_statuses_are_left_alone(pq, world):
    write_yaml(pq, [entry("pq-ret", status="retired"), entry("pq-weird", status="deferred"),
                    {"id": "", "question": "no id at all", "status": "pending"}])
    before = pq.read_bytes()
    res, rc = run(pq)
    assert pq.read_bytes() == before and world.calls == [] and rc == 1
    assert sorted(p["problem"] for p in res["problems"]) == ["no_id", "unknown_status"]
    assert res["counts"]["closed"] == 1


def test_a_missing_status_reads_as_pending(pq, world):
    e = entry("pq-a")
    del e["status"]
    write_yaml(pq, [e])
    assert run(pq)[1] == 0 and world.added() == ["pq-a"]


# ── 9. who files it ───────────────────────────────────────────────────────────

def test_it_files_as_the_owner_with_no_goal_in_flight(pq, world, monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "echo")
    monkeypatch.setenv("MIND_GOAL_ID", "g-115-13149")
    write_yaml(pq, [entry("pq-a"), entry("pq-b", source_goal="g-374-9")])
    assert run(pq, agent="bravo")[1] == 0
    envs = {c[0]["--id"]: c[1] for c in world.calls}
    assert envs["pq-a"] == {"MIND_AGENT": "bravo", "MIND_GOAL_ID": None}
    assert envs["pq-b"] == {"MIND_AGENT": "bravo", "MIND_GOAL_ID": "g-374-9"}


def test_a_source_goal_that_is_not_a_goal_id_is_not_passed_on(pq, world):
    write_yaml(pq, [entry("pq-a", source_goal="the weekly review")])
    assert run(pq)[1] == 0 and world.calls[0][1]["MIND_GOAL_ID"] is None


# ── what is passed to the writer ──────────────────────────────────────────────

def test_the_entry_maps_onto_the_writers_flags(pq, world):
    write_yaml(pq, [entry("pq-a", priority="high", type=None, category="aws-exit")])
    assert run(pq)[1] == 0
    a = world.calls[0][0]
    assert a["--id"] == "pq-a" and a["--question"] == "should we ship pq-a?" and a["--default-action"] == "ship it"
    assert a["--priority"] == "HIGH" and a["--type"] == "aws-exit" and a["--aspiration"] == "asp-374"
    assert a["--context"].startswith("gates g-374-12\n\n")        # the original context, verbatim, comes first
    assert "Migrated from bravo's pending-questions.yaml (g-115-13149); first filed 2026-10-20." in a["--context"]


def test_missing_optional_fields_are_omitted_or_defaulted(pq, world):
    write_yaml(pq, [{"id": "pq-a", "text": "old-style text", "context": {"k": "g-5-5"}, "priority": "urgent"}])
    assert run(pq)[1] == 0
    a = world.calls[0][0]
    assert a["--question"] == "old-style text" and a["--default-action"] == pqm.NO_DEFAULT
    assert "--priority" not in a and "--type" not in a
    assert a["--context"].startswith('{"k": "g-5-5"}') and a["--aspiration"] == "asp-5"


def test_an_entry_without_a_question_is_a_problem_not_an_empty_goal(pq, world):
    write_yaml(pq, [entry("pq-a", question="  ")])
    res, rc = run(pq)
    assert rc == 1 and world.calls == [] and res["problems"][0]["problem"] == "no_question"


def test_an_id_the_writer_would_refuse_is_named_before_it_is_tried(pq, world):
    write_yaml(pq, [entry("bad id with spaces")])
    res, rc = run(pq)
    assert rc == 1 and world.calls == [] and res["problems"][0]["problem"] == "bad_id"


def test_the_id_check_is_the_writers_id_check():
    assert pqm.ID_OK.pattern in (CORE_SCRIPTS / "pending-questions-add.sh").read_text(encoding="utf-8")


# ── files ─────────────────────────────────────────────────────────────────────

def test_a_missing_file_is_the_normal_empty_state(tmp_path, world):
    res, rc = run(tmp_path / "absent.yaml")
    assert rc == 0 and res["file"] == "absent" and world.calls == []


def test_a_malformed_file_is_reported_not_guessed_at(pq, world):
    pq.write_text("- id: [unclosed\n", encoding="utf-8")
    res, rc = run(pq)
    assert rc == 5 and res["error"].startswith("yaml_error") and world.calls == []


def test_dry_run_plans_and_touches_nothing(pq, world):
    write_yaml(pq, [entry("pq-a"), entry("pq-ans", status="answered", answer="x")])
    before = pq.read_bytes()
    res, rc = run(pq, dry_run=True)
    assert rc == 0 and world.calls == [] and pq.read_bytes() == before and res["dry_run"] is True
    assert res["filed"] == [{"id": "pq-a", "goal": "", "aspiration": "asp-374", "dry_run": True}]
    assert res["counts"]["flipped"] == 0


# ── the CLI ───────────────────────────────────────────────────────────────────

def test_cli_refuses_bad_input(monkeypatch, capsys, pq):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    assert pqm.main(["--pq-path", str(pq)]) == 2                                  # no owner
    assert pqm.main(["--all-agents", "--agent", "bravo"]) == 2
    assert pqm.main(["--all-agents", "--pq-path", str(pq)]) == 2
    assert pqm.main(["--agent", "bravo", "--pq-path", str(pq), "--default-aspiration", "x"]) == 2


def test_cli_prints_one_json_object_with_totals(pq, world, capsys):
    write_yaml(pq, [entry("pq-a"), entry("pq-b")])
    before = pq.read_bytes()
    assert pqm.main(["--agent", "bravo", "--pq-path", str(pq)]) == 0     # no --apply: a plan, nothing written
    plan = json.loads(capsys.readouterr().out)
    assert plan["dry_run"] is True and plan["filed"] == 0 and world.calls == [] and pq.read_bytes() == before
    assert pqm.main(["--agent", "bravo", "--pq-path", str(pq), "--apply"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["totals"]["filed"] == 2 and out["filed"] == 2 and out["left_behind"] == 0 and out["problems"] == []
    assert out["results"][0]["agent"] == "bravo" and out["dry_run"] is False


def test_all_agents_migrates_each_file_and_reports_the_worst_exit(tmp_path, world, monkeypatch, capsys):
    pa, pb = tmp_path / "a.yaml", tmp_path / "b.yaml"
    write_yaml(pa, [entry("pq-a", context="no goal")])
    write_yaml(pb, [entry("pq-b")])
    monkeypatch.setattr(pqm, "_agent_files", lambda: [("alpha", pa), ("bravo", pb)])
    assert pqm.main(["--all-agents", "--apply"]) == 1       # alpha's problem is not hidden by bravo's clean run after it
    out = json.loads(capsys.readouterr().out)
    assert [r["agent"] for r in out["results"]] == ["alpha", "bravo"] and out["totals"]["filed"] == 1
    assert out["left_behind"] == 1 and out["problems"][0]["agent"] == "alpha"   # top level: the battery reads it there
    assert by_id(pa)["pq-a"]["status"] == "pending" and by_id(pb)["pq-b"]["status"] == "superseded"
    assert world.calls[0][1]["MIND_AGENT"] == "bravo"


def test_agent_files_lists_only_agents_that_have_the_file(tmp_path, monkeypatch):
    import _paths

    for name, has in (("alpha", True), ("beta", False), ("gamma", True)):
        (tmp_path / name / "session").mkdir(parents=True)
        if has:
            (tmp_path / name / "session" / "pending-questions.yaml").write_text("[]\n", encoding="utf-8")
    monkeypatch.setattr(_paths, "agents_root", lambda: tmp_path)
    assert [n for n, _ in pqm._agent_files()] == ["alpha", "gamma"]


# ── 10. the real writer ───────────────────────────────────────────────────────

def test_the_real_writer_accepts_what_the_migration_passes_it(tmp_path, pq, monkeypatch):
    from test_pending_questions_add import Sandbox

    root = tmp_path / "sb"
    root.mkdir()
    sb = Sandbox(root)

    def real_add(argv, env):
        keep = {k: env[k] for k in ("MIND_AGENT", "MIND_GOAL_ID") if k in env}
        r = sb.run(*argv, env=keep, drop=() if "MIND_GOAL_ID" in env else ("MIND_GOAL_ID",))
        return r.returncode, r.stdout, r.stderr

    rows = lambda: ([{"goal_id": "g-100-77", "origin_signal": "pending_question:pq-a", "status": "pending"}]  # noqa: E731
                    if sb.filed() else [], None)
    monkeypatch.setattr(pqm, "_run_add", real_add)
    monkeypatch.setattr(pqm.pqg, "fetch_question_goals", rows)
    write_yaml(pq, [entry("pq-a")])
    res, rc = run(pq)
    assert rc == 0, res
    g = sb.body()
    assert g["origin_signal"] == "pending_question:pq-a" and g["priority"] == "HIGH"
    assert g["category"] == "decision-review" and "user" in g["participants"]
    assert "gates g-374-12" in g["description"] and "first filed 2026-10-20" in g["description"]
    assert sb.add_argv() == ["--source", "world", "asp-374"]
    assert by_id(pq)["pq-a"]["migrated_to_goal"] == "g-100-77"


def test_a_legacy_decision_log_still_migrates_through_the_real_writer(tmp_path, pq, monkeypatch):
    """The writer refuses a decision already acted on (exit 4). The migration converts an entry and
    decides nothing, so it passes PENDING_QUESTIONS_ADD_MIGRATION and the entry still files."""
    from test_pending_questions_add import Sandbox

    root = tmp_path / "sb"
    root.mkdir()
    sb = Sandbox(root)
    seen = {}

    def real_add(argv, env):
        seen.update(env)
        keep = {k: env[k] for k in ("MIND_AGENT", "PENDING_QUESTIONS_ADD_MIGRATION") if k in env}
        r = sb.run(*argv, env=keep, drop=("MIND_GOAL_ID",))
        return r.returncode, r.stdout, r.stderr

    rows = lambda: ([{"goal_id": "g-100-77", "origin_signal": "pending_question:pq-a", "status": "pending"}]  # noqa: E731
                    if sb.filed() else [], None)
    monkeypatch.setattr(pqm, "_run_add", real_add)
    monkeypatch.setattr(pqm.pqg, "fetch_question_goals", rows)
    write_yaml(pq, [entry("pq-a", default_action="Already executed: shipped it")])
    res, rc = run(pq)
    assert seen.get("PENDING_QUESTIONS_ADD_MIGRATION") == "1"
    assert rc == 0, res
    assert "Already executed: shipped it" in sb.body()["description"]


# ── 11. the flip is a status everything reads as settled ──────────────────────

def test_the_flipped_entry_is_inert_to_the_ssot(pq, world):
    from _pending_question_status import CLOSED_STATUSES, SETTLED

    write_yaml(pq, [entry("pq-a"), entry("pq-ans", status="answered", answer="x")])
    assert run(pq)[1] == 0
    flipped = by_id(pq)
    assert set(flipped) == {"pq-a", "pq-ans"}  # positive control: the loop below is not vacuous
    for e in flipped.values():
        # a settled, closed status with a non-empty resolution: no pass owes it anything more
        assert e["status"] in SETTLED and e["status"] in CLOSED_STATUSES and e.get("resolution"), e


def _reader_ids(p):
    """Ids the real reader returns for the file at p (--no-goals: the YAML leg only)."""
    import subprocess

    from _bash_helpers import BASH

    env = {k: v for k, v in os.environ.items() if not k.startswith("MIND_")}
    env["MIND_AGENT"] = "foxtrot"
    r = subprocess.run([BASH, str(CORE_SCRIPTS / "pending-questions-read.sh"), "--pq-path", str(p), "--no-goals"],
                       env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return [e["id"] for e in json.loads(r.stdout.strip().splitlines()[-1])]


@pytest.mark.parametrize("name", ["A", "B", "C", "mixed", "empty", "junk"])
def test_flatten_is_the_readers_flatten(tmp_path, name):
    """The reader (pending-questions-read.sh) is the canonical flattener since the sweep was retired
    (g-115-13149 u7b); migrate's flatten is a lock-step copy, so both return the same ids in the same order."""
    e1, e2 = entry("pq-1"), entry("pq-2")
    docs = {"A": {"questions": [e1, e2]}, "B": [{"questions": [e1]}, {"questions": [e2]}], "C": [e1, e2],
            "mixed": [{"questions": [e1]}, e2], "empty": None, "junk": [1, "x", {"nope": 1}, e1]}
    p = tmp_path / "q.yaml"
    p.write_text(yaml.safe_dump(docs[name], sort_keys=False), encoding="utf-8")
    assert [e["id"] for e in pqm.flatten(yaml.safe_load(p.read_text(encoding="utf-8")))] == _reader_ids(p)


# ── 12. the lane: the battery reads the keys this script emits ────────────────

def test_the_always_run_battery_reads_findings_from_keys_the_script_emits(pq, world, capsys):
    spec = importlib.util.spec_from_file_location("pq_battery_for_migrate_test", CORE_SCRIPTS / "precheck-always-run-battery.py")
    bat = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bat)
    lane = next(entry_ for entry_ in bat.LANES if entry_["name"] == "pending-questions-migrate")
    assert lane["script"] == "pending-questions-migrate.sh" and lane["apply_flag"] is True
    write_yaml(pq, [entry("pq-a"), entry("pq-b", context="no goal")])
    assert pqm.main(["--agent", "bravo", "--pq-path", str(pq), "--apply"]) == 1
    payload = json.loads(capsys.readouterr().out)
    # _findings_for reads TOP-LEVEL keys only (guard-3531): a renamed key would turn a finding into a clean lane
    assert bat._findings_for(lane, payload) == ["filed=1", "left_behind=1"]
    assert pqm.main(["--agent", "bravo", "--pq-path", str(pq), "--apply"]) == 1      # pq-b still has no aspiration
    again = json.loads(capsys.readouterr().out)
    assert bat._findings_for(lane, again) == ["left_behind=1"]                        # nothing new to file, one still stuck


def test_a_run_with_nothing_to_do_is_clean_to_the_battery(pq, world, capsys):
    spec = importlib.util.spec_from_file_location("pq_battery_for_migrate_test2", CORE_SCRIPTS / "precheck-always-run-battery.py")
    bat = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bat)
    lane = next(entry_ for entry_ in bat.LANES if entry_["name"] == "pending-questions-migrate")
    write_yaml(pq, [entry("pq-done", status="resolved", resolution="x", answer="y")])
    assert pqm.main(["--agent", "bravo", "--pq-path", str(pq), "--apply"]) == 0
    assert bat._findings_for(lane, json.loads(capsys.readouterr().out)) == []


def test_a_failed_refresh_in_the_conflict_retry_is_reported_and_the_retry_still_lands(monkeypatch, tmp_path):
    """The retry drops a stale ETag with be.refresh before it re-reads. That call is fail-open by
    design, so a failure must be REPORTED (note_swallowed_backend_error, g-306-218) and must not stop
    the second attempt. The success path of the reporter is exercised here, not only the structural
    scan in test_swallowed_backend_error.py (guard-6986: a refusal-only suite passes identically
    whether the reporter works or raises on its first line)."""

    class Conflict(Exception):
        pass

    class Backend:
        conflict_error = Conflict

        def acquire_lock(self, lock, timeout=0):
            pass

        def release_lock(self, lock):
            pass

        def refresh(self, path):
            raise OSError("backend down")

    cycles = []

    def cycle(be, path, flips):
        cycles.append(path)
        if len(cycles) == 1:
            raise Conflict()
        return ["pq-1"], "", 0

    reported = []
    pq_path = tmp_path / "pending-questions.yaml"
    monkeypatch.setattr(pqm, "_flip_cycle", cycle)
    monkeypatch.setattr(pqm, "note_swallowed_backend_error",
                        lambda op, path, exc: reported.append((op, path, type(exc).__name__)))
    assert pqm.flip(Backend(), pq_path, {}) == (["pq-1"], "", 0)      # the second attempt ran and landed
    assert len(cycles) == 2
    assert reported == [("refresh", pq_path, "OSError")]               # the failed refresh was named, once
