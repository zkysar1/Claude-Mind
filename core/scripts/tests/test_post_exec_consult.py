"""Tests for post-exec-consult.py: runners are injected, no live store or script runs."""
import importlib.util
import json
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "post-exec-consult.py"
spec = importlib.util.spec_from_file_location("post_exec_consult", SCRIPT)
pec = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pec)

MAPPINGS = {"skill_mapping": {"access-disk-data": ["disk-ssh"]},
            "category_mapping": {"platform": ["aws-api", "email-send"]}}


def cp(stdout="", rc=0, stderr=""):
    return subprocess.CompletedProcess([], rc, stdout, stderr)


class Runner:
    def __init__(self, gc_out=None, gc_rc=0, ec_rc=0):
        self.calls = []
        self.gc_out = gc_out if gc_out is not None else {"matched_count": 3, "returned_count": 3,
                                                          "matched": [{"id": "guard-1"}]}
        self.gc_rc, self.ec_rc = gc_rc, ec_rc

    def __call__(self, script, *args):
        self.calls.append((script, args))
        if script == "guardrail-check.sh":
            return cp(json.dumps(self.gc_out), self.gc_rc, "boom" if self.gc_rc else "")
        if script == "infra-health.sh":
            return cp("error check: x exited 0", self.ec_rc)
        raise AssertionError(script)


def test_classify_skill_with_slash_and_category():
    c = pec.classify({"skill": "/access-disk-data", "category": "platform", "title": "Deploy"}, MAPPINGS)
    assert c == {"involved_infrastructure": True, "components": ["aws-api", "disk-ssh", "email-send"],
                 "involved_testing": False}


def test_testing_word_not_substring():
    assert pec.classify({"title": "Run the testing suite"}, MAPPINGS)["involved_testing"]
    assert not pec.classify({"title": "Contest attestation"}, MAPPINGS)["involved_testing"]
    assert pec.classify({"category": "unit-tests"}, MAPPINGS)["involved_testing"]


def test_runs_both_contexts_with_type_both():
    r = Runner()
    res = pec.build({"id": "g-1-1", "skill": "access-disk-data", "title": "testing deploy"},
                    MAPPINGS, None, "succeeded", False, False, run=r)
    ctxs = [a[1] for s, a in r.calls if s == "guardrail-check.sh"]
    assert ctxs == ["infrastructure", "testing"]
    for s, a in r.calls:
        assert a[a.index("--type") + 1] == "both" and a[a.index("--limit") + 1] == "25"
        assert a[a.index("--phase") + 1] == "post-execution"
    assert res["guardrails"]["infrastructure"]["matched_count"] == 3
    assert res["error_check"] == {"ran": False} and res["errors"] == []


def test_local_goal_runs_no_consult():
    r = Runner()
    res = pec.build({"id": "g-1-2", "skill": "tree", "title": "Edit a node"},
                    MAPPINGS, None, "succeeded", False, False, run=r)
    assert r.calls == [] and res["guardrails"] == {}


def test_unreadable_mapping_still_consults_infrastructure():
    r = Runner()
    res = pec.build({"id": "g-1-3", "title": "x"}, None, "ih: missing", "failed", False, False, run=r)
    assert res["involved_infrastructure"] is None and res["infra_health_error"] == "ih: missing"
    assert [a[1] for s, a in r.calls] == ["infrastructure"]


def test_error_check_waits_on_failure_only():
    slept = []
    r = Runner()
    res = pec.build({"id": "g-1-4", "skill": "access-disk-data"}, MAPPINGS, None, "failed",
                    True, False, run=r, sleep=slept.append)
    assert slept == [45] and res["error_check"]["ran"] and res["error_check"]["waited_s"] == 45
    slept.clear()
    pec.build({"id": "g-1-4", "skill": "access-disk-data"}, MAPPINGS, None, "failed",
              True, True, run=Runner(), sleep=slept.append)
    pec.build({"id": "g-1-4", "skill": "access-disk-data"}, MAPPINGS, None, "succeeded",
              True, False, run=Runner(), sleep=slept.append)
    assert slept == []


def test_failed_checks_reported_as_errors():
    res = pec.build({"id": "g-1-5", "skill": "access-disk-data"}, MAPPINGS, None, "any",
                    True, True, run=Runner(gc_rc=1, ec_rc=2))
    assert len(res["errors"]) == 2 and res["guardrails"] == {}


def test_load_goal_drops_superseded_and_refuses_ambiguous():
    recs = [{"id": "g-1-6", "status": "superseded"}, {"id": "g-1-6", "status": "pending"}]
    goal, err = pec.load_goal("g-1-6", run=lambda *a: cp(json.dumps(recs)))
    assert goal["status"] == "pending" and err is None
    goal, err = pec.load_goal("g-1-6", run=lambda *a: cp(json.dumps(recs[1:] * 2)))
    assert goal is None and "2 live records" in err
    goal, err = pec.load_goal("g-1-6", run=lambda *a: cp("", 1))
    assert goal is None


def test_main_goal_json_and_bad_args(tmp_path, capsys):
    g = tmp_path / "g.json"
    g.write_text(json.dumps({"id": "g-1-7", "title": "plain"}))
    ih = tmp_path / "ih.yaml"
    ih.write_text("skill_mapping: {}\ncategory_mapping: {}\n")
    assert pec.main(["--goal", "g-1-7", "--outcome", "succeeded", "--goal-json", str(g),
                     "--infra-health", str(ih)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["involved_infrastructure"] is False and out["guardrails"] == {}
    assert pec.main(["--goal", "g-1-7"]) == 2


# ── --anticipation: Phase 3.96's entry, read through anticipated-failures.py's read_entry ──

def _store(tmp_path, *lines, name="anticipated-failures.jsonl"):
    p = tmp_path / name
    p.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return p


ENTRY = {"goal_id": "g-1-8", "anticipated": [{"id": "af-1", "mode": "m", "why": "w", "signal": "s"},
                                             {"id": "af-2", "mode": "m2", "why": "w2", "signal": "s2"}],
         "outcome": None}


def test_anticipation_none_open_scored(tmp_path):
    assert pec.read_anticipation("g-1-8", str(tmp_path / "absent.jsonl")) == {"state": "none"}
    other = _store(tmp_path, json.dumps({**ENTRY, "goal_id": "g-9-9"}))
    assert pec.read_anticipation("g-1-8", str(other)) == {"state": "none"}
    opened = pec.read_anticipation("g-1-8", str(_store(tmp_path, json.dumps(ENTRY))))
    assert opened == {"state": "open", "modes": 2, "entry": ENTRY}
    scored = {**ENTRY, "outcome": {"hits": ["af-1"]}}
    res = pec.read_anticipation("g-1-8", str(_store(tmp_path, json.dumps(scored))))
    assert res["state"] == "scored" and res["entry"] == scored


def test_anticipation_unreadable_store_is_never_none(tmp_path, capsys):
    # a line that is not an object makes read_entry raise
    res = pec.read_anticipation("g-1-8", str(_store(tmp_path, "[1]")))
    assert res["state"] == "unread" and "AttributeError" in res["error"]
    d = tmp_path / "dir.jsonl"
    d.mkdir()
    assert pec.read_anticipation("g-1-8", str(d))["state"] == "unread"
    # a skipped corrupt line may have held the entry: the reader warns, so not "none"
    res = pec.read_anticipation("g-1-8", str(_store(tmp_path, "{bad", json.dumps({**ENTRY, "goal_id": "g-9-9"}))))
    assert res["state"] == "unread" and "corrupt line" in res["error"]
    assert "corrupt line" in capsys.readouterr().err  # the warning still reaches stderr
    # the entry itself was read: found, despite the warning
    res = pec.read_anticipation("g-1-8", str(_store(tmp_path, "{bad", json.dumps(ENTRY))))
    assert res["state"] == "open"


def test_anticipation_default_is_the_bound_store():
    seen = []
    res = pec.read_anticipation("g-1-8", reader=lambda gid, store: seen.append((gid, store)))
    assert seen == [("g-1-8", None)] and res == {"state": "none"}


def _goal_and_ih(tmp_path):
    g = tmp_path / "g.json"
    g.write_text(json.dumps({"id": "g-1-8", "title": "plain"}))
    ih = tmp_path / "ih.yaml"
    ih.write_text("skill_mapping: {}\ncategory_mapping: {}\n")
    return ["--goal", "g-1-8", "--outcome", "succeeded", "--goal-json", str(g), "--infra-health", str(ih)]


def test_main_without_the_flag_is_unchanged(tmp_path, capsys, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("read without --anticipation")
    monkeypatch.setattr(pec, "read_anticipation", boom)
    argv = _goal_and_ih(tmp_path)
    assert pec.main(argv) == 0
    out = capsys.readouterr().out
    expect = pec.build({"id": "g-1-8", "title": "plain"}, {"skill_mapping": {}, "category_mapping": {}},
                       None, "succeeded", False, False)
    assert out == json.dumps(expect, indent=2, ensure_ascii=True) + "\n"
    assert pec.main(["--goal", "g-1-8", "--outcome", "any", "--goal-json", str(tmp_path / "nope")]) == 1
    assert set(json.loads(capsys.readouterr().out)) == {"goal_id", "error"}


def test_main_with_the_flag_adds_the_key_never_an_error(tmp_path, capsys):
    argv = _goal_and_ih(tmp_path)
    store = _store(tmp_path, json.dumps(ENTRY))
    assert pec.main(argv + ["--anticipation-store", str(store)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["anticipation"]["state"] == "open" and out["errors"] == []
    bad = _store(tmp_path, "[1]", name="bad.jsonl")
    assert pec.main(argv + ["--anticipation", "--anticipation-store", str(bad)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["anticipation"]["state"] == "unread" and out["errors"] == []
    # the rc 1 "goal unreadable" output carries it too
    assert pec.main(["--goal", "g-1-8", "--outcome", "any", "--goal-json", str(tmp_path / "nope"),
                     "--anticipation-store", str(store)]) == 1
    assert json.loads(capsys.readouterr().out)["anticipation"]["state"] == "open"


def test_execute_phase_4_1_reads_the_consult_not_the_store():
    skill = (Path(__file__).resolve().parents[3] / ".claude/skills/aspirations-execute/SKILL.md").read_text(
        encoding="utf-8")
    body = skill[skill.index("## Phase 4.1"):skill.index("## Phase 4.2")]
    assert "post-exec-consult.sh --goal <id> --outcome <succeeded|failed> --anticipation" in body
    assert "af_entry=$(" not in body
    assert "anticipation.state == \"open\"" in body and "\"unread\"" in body
