"""test_skill_gap_record.py — the forge-gap write protocol as a script.

skill-gap-record.py replaces the prose protocol the forge lanes carried. Each
test drives it against a FakeStore that stands in for meta-read.sh and
meta-set.sh (monkeypatched over `_run`), so nothing touches meta/ or a daemon.
The store applies the daemon's two refusals: duplicate_id on an append and
id_mismatch on a positional set over another id.
"""
from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location("skill_gap_record", SCRIPTS / "skill-gap-record.py")
sgr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sgr)


class FakeStore:
    def __init__(self, gaps, *, fail_set=None, hide_reads_after_write=False,
                 peer_append=None):
        self.gaps = [dict(g) for g in gaps]
        self.sets = []
        self.fail_set = fail_set            # dotpath suffix -> stderr, rc 1
        self.hide = hide_reads_after_write
        self.peer_append = peer_append      # a record a peer appends before our first write
        self.wrote = False

    def __call__(self, name, *argv):
        if name == "meta-read.sh":
            assert argv == ("skill-gaps.yaml", "--json")
            if self.hide and self.wrote:
                return 0, json.dumps({"gaps": []}), ""
            return 0, json.dumps({"last_updated": None, "gaps": self.gaps}), ""
        assert name == "meta-set.sh"
        _file, dotpath, value, flag, reason = argv
        assert flag == "--reason" and reason
        self.sets.append((dotpath, value))
        if self.fail_set and dotpath.endswith(self.fail_set):
            return 1, "", "Error: write_conflict"
        if self.peer_append is not None:
            self.gaps.append(self.peer_append)
            self.peer_append = None
        idx, _, field = dotpath[len("gaps["):].partition("]")
        idx = int(idx)
        parsed = json.loads(value)
        if field:
            self.gaps[idx][field.lstrip(".")] = parsed
        elif idx == len(self.gaps):
            if any(g.get("id") == parsed["id"] for g in self.gaps):
                return 1, "", "Error: duplicate_id"
            self.gaps.append(parsed)
        elif self.gaps[idx].get("id") != parsed["id"]:
            return 1, "", "Error: id_mismatch"
        self.wrote = True
        return 0, '{"status":"set"}', ""


def _go(monkeypatch, capsys, store, req):
    monkeypatch.setattr(sgr, "_run", store)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(req)))
    rc = sgr.main()
    return rc, json.loads(capsys.readouterr().out)


NEW = {"procedure_name": "rotate logs", "type": "utility", "estimated_value": "medium",
       "description": "d", "encounter": {"date": "2026-12-18", "context": "g-1"}}


def test_new_gap_takes_max_id_plus_one_not_the_length(monkeypatch, capsys):
    store = FakeStore([{"id": "gap-007"}, {"id": "gap-063"}])
    rc, out = _go(monkeypatch, capsys, store, NEW)
    assert (rc, out["verdict"], out["gap_id"]) == (0, "registered", "gap-064")
    assert store.sets[0][0] == "gaps[2]"      # whole element at index == length
    rec = store.gaps[-1]
    assert rec["status"] == "registered" and rec["times_encountered"] == 1
    assert rec["encounter_log"] == [NEW["encounter"]] and "encounter" not in rec


def test_refusal_is_retried_once_from_a_fresh_parse(monkeypatch, capsys):
    store = FakeStore([{"id": "gap-001"}], peer_append={"id": "gap-005", "procedure_name": "p"})
    rc, out = _go(monkeypatch, capsys, store, NEW)
    assert (rc, out["verdict"], out["gap_id"], out["attempts"]) == (0, "registered", "gap-006", 2)
    assert [d for d, _ in store.sets] == ["gaps[1]", "gaps[2]"]


def test_a_refused_retry_is_a_failure_not_a_loop(monkeypatch, capsys):
    store = FakeStore([], fail_set="]")
    rc, out = _go(monkeypatch, capsys, store, NEW)
    assert (rc, out["verdict"], out["attempts"]) == (1, "failed", 1)
    assert out["present_after_failure"] is False and "write_conflict" in out["stderr"]


def test_rc_zero_read_miss_is_unconfirmed_and_never_rewritten(monkeypatch, capsys):
    store = FakeStore([], hide_reads_after_write=True)
    rc, out = _go(monkeypatch, capsys, store, NEW)
    assert (rc, out["verdict"]) == (0, "unconfirmed")
    assert len(store.sets) == 1


def test_read_back_checks_content_not_id_presence(monkeypatch, capsys):
    # A colliding record with the same id but another procedure is not our gap (guard-2159).
    assert not sgr._registered_by_content(
        [{"id": "gap-004", "procedure_name": "other", "type": "utility"}], "gap-004", "rotate logs")
    assert not sgr._registered_by_content(
        [{"id": "gap-004", "procedure_name": "rotate logs", "type": None}], "gap-004", "rotate logs")
    assert sgr._registered_by_content(
        [{"id": "gap-004", "procedure_name": "rotate logs", "type": "utility"}], "gap-004", "rotate logs")


def test_existing_gap_writes_counter_then_full_log(monkeypatch, capsys):
    store = FakeStore([{"id": "gap-001"}, {"id": "gap-002", "times_encountered": 2,
                                             "encounter_log": [{"c": 1}, {"c": 2}]}])
    enc = {"date": "2026-12-18", "context": "g-9"}
    rc, out = _go(monkeypatch, capsys, store, {"gap_id": "gap-002", "encounter": enc})
    assert (rc, out["verdict"], out["times_encountered"]) == (0, "incremented", 3)
    assert [d for d, _ in store.sets] == ["gaps[1].times_encountered", "gaps[1].encounter_log"]
    assert store.gaps[1]["encounter_log"] == [{"c": 1}, {"c": 2}, enc]


def test_existing_gap_failure_names_the_field(monkeypatch, capsys):
    store = FakeStore([{"id": "gap-001", "times_encountered": 1}], fail_set="encounter_log")
    rc, out = _go(monkeypatch, capsys, store, {"gap_id": "gap-001", "encounter": {"c": 1}})
    assert (rc, out["verdict"], out["failed_field"]) == (1, "failed", "encounter_log")


@pytest.mark.parametrize("req, needle", [
    ({**NEW, "type": None}, "type must be one of"),
    ({**NEW, "id": "gap-001"}, "omit them"),
    ({**NEW, "encounter_log": []}, "omit them"),
    ({k: v for k, v in NEW.items() if k != "encounter"}, "encounter is required"),
    ({k: v for k, v in NEW.items() if k != "procedure_name"}, "procedure_name is required"),
    ({"gap_id": "gap-001", "encounter": {"c": 1}, "type": "utility"}, "only gap_id"),
    ({"gap_id": "gap-009", "encounter": {"c": 1}}, "0 gaps carry id gap-009"),
])
def test_bad_input_is_refused_before_any_write(monkeypatch, capsys, req, needle):
    store = FakeStore([{"id": "gap-001"}])
    rc, out = _go(monkeypatch, capsys, store, req)
    assert (rc, out["verdict"]) == (2, "refused") and needle in out["error"]
    assert store.sets == []


def test_forge_request_keeps_its_own_count_and_requester(monkeypatch, capsys):
    store = FakeStore([])
    req = {**NEW, "times_encountered": 2, "requested_by": "user"}
    rc, out = _go(monkeypatch, capsys, store, req)
    assert out["verdict"] == "registered"
    assert store.gaps[0]["times_encountered"] == 2 and store.gaps[0]["requested_by"] == "user"


def test_the_lanes_call_the_script():
    # encode-session's forge-gap lane (4.4) lives in its on-demand full-pass file,
    # which the skill tells the reader to Read; pin the call there and the load beside it.
    root = SCRIPTS.parent.parent
    for rel in (".claude/skills/aspirations-spark/SKILL.md", "core/config/encode-session-lanes/full-pass.md",
                ".claude/skills/forge-skill/SKILL.md"):
        assert "skill-gap-record.sh" in (root / rel).read_text(encoding="utf-8"), rel
    encode = (root / ".claude/skills/encode-session/SKILL.md").read_text(encoding="utf-8")
    assert "core/config/encode-session-lanes/full-pass.md" in encode, "encode-session no longer loads full-pass.md"


def test_by_counts_a_cluster_as_one_log_record(monkeypatch, capsys):
    # Experience mining strengthens an existing gap by cluster_size - 1 with one
    # encounter record standing for the whole cluster (consolidate Step 7.5).
    store = FakeStore([{"id": "gap-004", "times_encountered": 2, "encounter_log": [{"c": 1}]}])
    enc = {"date": "2026-12-20", "context": "experience mining: 4 executions in infra"}
    rc, out = _go(monkeypatch, capsys, store, {"gap_id": "gap-004", "by": 3, "encounter": enc})
    assert (rc, out["verdict"], out["times_encountered"]) == (0, "incremented", 5)
    assert store.gaps[0]["encounter_log"] == [{"c": 1}, enc]


@pytest.mark.parametrize("by", [0, -1, True, "2", 1.5])
def test_by_must_be_a_positive_integer(monkeypatch, capsys, by):
    store = FakeStore([{"id": "gap-001", "times_encountered": 1}])
    rc, out = _go(monkeypatch, capsys, store, {"gap_id": "gap-001", "by": by, "encounter": {"c": 1}})
    assert (rc, out["verdict"]) == (2, "refused") and "by must be a positive integer" in out["error"]
    assert store.sets == []


def test_mining_registers_with_its_own_count_and_evidence(monkeypatch, capsys):
    store = FakeStore([{"id": "gap-002"}])
    req = {"procedure_name": "rebuild index", "estimated_value": "medium", "type": "utility",
           "source": "experience-mining", "times_encountered": 4,
           "evidence_experiences": ["exp-a", "exp-b", "exp-c", "exp-d"],
           "encounter": {"date": "2026-12-20", "context": "experience mining: 4 executions"}}
    rc, out = _go(monkeypatch, capsys, store, req)
    assert (rc, out["verdict"], out["gap_id"]) == (0, "registered", "gap-003")
    g = store.gaps[1]
    assert g["times_encountered"] == 4 and g["source"] == "experience-mining"
    assert g["evidence_experiences"] == ["exp-a", "exp-b", "exp-c", "exp-d"]


def _lookup_store():
    return FakeStore([
        {"id": "gap-001", "status": "registered", "procedure_name": "rotate service logs",
         "description": "compress, ship and prune old archives"},
        {"id": "gap-002", "status": "dismissed", "procedure_name": "walk a failing session chain",
         "description": "count the log events, then read the step count of the session"},
        {"id": "gap-003", "status": "registered", "procedure_name": "bake a variable into a deploy bundle",
         "description": "edit the build spec", "times_encountered": 4, "source": "experience-mining"},
    ])


def test_lookup_ranks_the_matching_gap_first_whatever_its_status_and_writes_nothing(monkeypatch, capsys):
    store = _lookup_store()
    rc, out = _go(monkeypatch, capsys, store, {"find": "read the step count of a failing session chain"})
    assert (rc, out["verdict"], out["scanned"]) == (0, "found", 3)
    top = out["matches"][0]
    assert (top["gap_id"], top["field"], top["status"]) == ("gap-002", "gaps[1]", "dismissed")
    assert out["full_record"] == "meta-read.sh skill-gaps.yaml --field <field>"
    rc, out = _go(monkeypatch, capsys, store, {"find": "bake the variable into the deploy bundle"})
    top = out["matches"][0]
    assert (top["gap_id"], top["times_encountered"], top["source"]) == ("gap-003", 4, "experience-mining")
    assert store.sets == []


def test_lookup_output_fits_one_command_result(monkeypatch, capsys):
    store = FakeStore([{"id": f"gap-{n:03d}", "procedure_name": "copy files " * 60,
                        "description": "copy files to the shared store " * 400} for n in range(1, 41)])
    monkeypatch.setattr(sgr, "_run", store)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"find": "copy files"})))
    assert sgr.main() == 0
    printed = capsys.readouterr().out
    assert len(json.loads(printed)["matches"]) == 10 and len(printed) < 30_000


@pytest.mark.parametrize("req", [{"find": " "}, {"find": 3}, {"find": "x", "gap_id": "gap-001"}])
def test_lookup_takes_only_a_non_empty_find(monkeypatch, capsys, req):
    store = _lookup_store()
    rc, out = _go(monkeypatch, capsys, store, req)
    assert (rc, out["verdict"]) == (2, "refused") and '"find"' in out["error"]
    assert store.sets == []


def test_dedup_lanes_look_up_instead_of_dumping_the_registry():
    root = SCRIPTS.parent.parent
    for rel in (".claude/skills/aspirations-spark/SKILL.md", ".claude/skills/aspirations-consolidate/SKILL.md",
                ".claude/skills/respond/SKILL.md", "core/config/encode-session-lanes/full-pass.md",
                "core/config/reflect-modes/outcome-hypothesis-2.md"):
        text = (root / rel).read_text(encoding="utf-8")
        assert '{"find":' in text, rel
        assert "meta-read.sh skill-gaps.yaml" not in text, rel


def test_hypothesis_q6_and_experience_mining_call_the_script():
    # The two sites that still wrote gaps by hand after the lanes moved over:
    # hypothesis reflection Q6 and consolidate Step 7.5. Neither resolves a list
    # index or sets a gap field itself any more, and both keep the type rule.
    root = SCRIPTS.parent.parent
    for rel in ("core/config/reflect-modes/outcome-hypothesis-2.md",
                ".claude/skills/aspirations-consolidate/SKILL.md"):
        text = (root / rel).read_text(encoding="utf-8")
        assert "| bash core/scripts/skill-gap-record.sh" in text, rel
        assert 'meta-set.sh skill-gaps.yaml "gaps[' not in text, rel
        assert "Increment gap.times_encountered" not in text, rel
        assert "g-115-3131" in text, rel
    consolidate = (root / ".claude/skills/aspirations-consolidate/SKILL.md").read_text(encoding="utf-8")
    assert '"by":<cluster_size - 1>' in consolidate
