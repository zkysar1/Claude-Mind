"""Tests for experience-ref-resolve.py. Every wrapper call is faked; no store or daemon is touched."""
import importlib.util
import json
import os
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "experience-ref-resolve.py"
_spec = importlib.util.spec_from_file_location("experience_ref_resolve", SCRIPT)
err = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(err)

REF = "exp-hyp-1"


class Fake:
    def __init__(self, stores, record=None, roster=None, pipe=None):
        self.stores, self.record, self.roster = stores, record or {}, roster or {}
        self.pipe = pipe            # (rc, stdout, stderr) pipeline-read.sh gives, when set
        self.reads, self.pipeline_reads = [], 0

    def __call__(self, script, *args, env=None):
        if script == "pipeline-read.sh":
            assert args == ("--id", "h1")
            self.pipeline_reads += 1
            return self.pipe or (0, json.dumps(self.record), "")
        if script == "team-state-read.sh":
            return 0, json.dumps(self.roster), ""
        assert script == "experience-read.sh" and args == ("--id", REF)
        agent = env["MIND_AGENT"]
        assert env["MIND_AGENT"] == agent
        self.reads.append(agent)
        if agent in self.stores:
            return 0, json.dumps({"id": REF, "content_path": "agents/%s/experience/x.md" % agent}), ""
        return 1, json.dumps({"error": "not_found"}), ""


def test_former_hit_on_the_first_try():
    f = Fake({"bravo"}, record={"experience_ref": REF, "agent": "bravo", "resolved_by": "alpha"})
    rc, out = err.resolve(hypothesis="h1", run=f, me="echo")
    assert rc == 0 and out["owner"] == "bravo" and f.reads == ["bravo"] and not out["provenance_missing"]
    assert out["content_path"] == "agents/bravo/experience/x.md"


def test_resolved_by_misses_then_the_bound_agent_hits():
    f = Fake({"echo"}, record={"experience_ref": REF, "resolved_by": "alpha"})
    rc, out = err.resolve(hypothesis="h1", run=f, me="echo")
    assert out["owner"] == "echo" and f.reads == ["alpha", "echo"]


def test_roster_sweep_hit_marks_provenance_missing_and_skips_tried():
    f = Fake({"bravo"}, record={"experience_ref": REF, "resolved_by": "alpha"},
             roster={"alpha": {}, "bravo": {}, "echo": {}})
    rc, out = err.resolve(hypothesis="h1", run=f, me="echo")
    assert out["owner"] == "bravo" and out["provenance_missing"] and f.reads == ["alpha", "echo", "bravo"]


def test_not_found_anywhere_lists_every_store():
    f = Fake(set(), roster={"alpha": {}, "bravo": {}})
    rc, out = err.resolve(ref=REF, run=f, me="echo")
    assert rc == 0 and not out["found"] and out["tried"] == ["echo", "alpha", "bravo"]
    assert err.summary(out) == "NOT FOUND in 3 stores (echo, alpha, bravo)"


def test_no_ref_on_the_record_and_unreadable_record():
    rc, out = err.resolve(hypothesis="h1", run=Fake(set(), record={"id": "h1"}), me="echo")
    assert rc == 0 and not out["found"] and "no experience_ref" in out["note"]
    rc, out = err.resolve(hypothesis="h1", run=Fake(set(), record={"error": "not_found"}), me="echo")
    assert rc == 2 and "not_found" in out["error"]


def test_the_parent_environment_is_never_changed(monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "echo")
    f = Fake({"bravo"}, roster={"bravo": {}})
    err.resolve(ref=REF, run=f)
    assert os.environ["MIND_AGENT"] == "echo" and f.reads == ["echo", "bravo"]


# --with-record: the pipeline record Step 1 used to read with a separate pipeline-read.sh call.

def _main(capsys, argv, fake):
    rc = err.main(argv, run=fake)
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


RECORDS = {
    "found": ({"bravo"}, {"experience_ref": REF, "agent": "bravo"}),
    "not found": (set(), {"experience_ref": REF, "agent": "bravo"}),
    "no ref": ({"bravo"}, {"id": "h1", "agent": "bravo"}),
}


@pytest.mark.parametrize("case", sorted(RECORDS))
def test_with_record_prints_the_record_then_the_unchanged_lookup(capsys, monkeypatch, case):
    monkeypatch.setenv("MIND_AGENT", "echo")
    stores, record = RECORDS[case]
    raw = json.dumps(record, indent=2) + "\n"           # pipeline-read.sh's own stdout, verbatim
    f = Fake(stores, record=record, pipe=(0, raw, "[runtime] WARNING: stale daemon\n"))
    rc, out, stderr = _main(capsys, ["--hypothesis", "h1", "--with-record"], f)
    plain_rc, plain_out, _ = _main(capsys, ["--hypothesis", "h1"], Fake(stores, record=record))
    assert rc == plain_rc == 0 and f.pipeline_reads == 1
    assert out == "=== pipeline record h1 ===\n" + raw + plain_out
    assert stderr == "[runtime] WARNING: stale daemon\n"     # what pipeline-read.sh said, passed on


@pytest.mark.parametrize("pipe, reason", [
    ((1, "", "Record h1 not found"), "Record h1 not found"),
    ((0, json.dumps({"error": "not_found"}), ""), "not_found"),
    ((0, "", ""), "pipeline-read.sh printed nothing"),
    ((0, "[1, 2]", ""), "[1, 2]"),
])
def test_with_record_an_unreadable_record_prints_not_read_never_a_record(capsys, pipe, reason):
    f = Fake({"bravo"}, pipe=pipe)
    rc, out, stderr = _main(capsys, ["--hypothesis", "h1", "--with-record"], f)
    lines = out.splitlines()
    assert rc == 2 and f.reads == [] and stderr == ""
    assert lines[0] == "=== pipeline record h1 NOT READ: %s ===" % reason
    assert lines[1].startswith("experience-ref-resolve: hypothesis h1 unreadable:")
    assert len(lines) == 3 and json.loads(lines[2])["error"] == lines[1][len("experience-ref-resolve: "):]


def test_without_the_flag_the_output_is_summary_then_json(capsys, monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "echo")
    record = {"experience_ref": REF, "agent": "bravo"}
    rc, out, _ = _main(capsys, ["--hypothesis", "h1"], Fake({"bravo"}, record=record))
    _, res = err.resolve(hypothesis="h1", run=Fake({"bravo"}, record=record), me="echo")
    assert rc == 0 and out == err.summary(res) + "\n" + json.dumps(res, ensure_ascii=False) + "\n"
    rc, out, _ = _main(capsys, ["--hypothesis", "h1", "--json"], Fake({"bravo"}, record=record))
    assert rc == 0 and out == json.dumps(res, ensure_ascii=False) + "\n"
    rc, out, _ = _main(capsys, ["--hypothesis", "h1"], Fake(set(), pipe=(1, "", "boom")))
    assert rc == 2 and out.splitlines()[0] == "experience-ref-resolve: hypothesis h1 unreadable: boom"


@pytest.mark.parametrize("argv", [["--ref", REF, "--with-record"],
                                  ["--hypothesis", "h1", "--with-record", "--json"]])
def test_with_record_needs_hypothesis_and_is_not_json(capsys, argv):
    with pytest.raises(SystemExit) as e:
        err.main(argv, run=Fake(set()))
    assert e.value.code == 2


def test_hypothesis_step_1_reads_the_record_through_the_flag_and_keeps_the_fallback():
    mode = SCRIPT.parents[1] / "config" / "reflect-modes" / "outcome-hypothesis-1.md"
    text = mode.read_text(encoding="utf-8")
    step = text[text.index("## Step 1: Load Hypothesis"):text.index("## Step 1.5")]
    assert step.count("experience-ref-resolve.sh") == 1
    assert "experience-ref-resolve.sh --hypothesis {hypothesis-id} --with-record" in step
    assert "NOT READ: pipeline-read.sh --id {hypothesis-id}" in step
