"""Tests for hypothesis-resolve-move.py (/review-hypotheses Step 4.1-4.2 merge builder).

Every wrapper call goes to an injected runner; nothing reads or writes a live store.
"""

import importlib.util
import json
import os
import subprocess
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
SCRIPT = SCRIPTS / "hypothesis-resolve-move.py"
_spec = importlib.util.spec_from_file_location("hypothesis_resolve_move", SCRIPT)
hrm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hrm)

RESOLVE_MD = SCRIPTS.parent / "config" / "review-hypotheses-modes" / "resolve.md"


class FakeRuntime:
    """Stands in for pipeline-read / reflect-bookkeeping / pipeline-move."""

    def __init__(self, record=None, read_rc=0, move_rc=0, move_err="", echo_move=True, drop=()):
        self.record = record if record is not None else {"id": "h1", "stage": "active",
                                                          "horizon": "short", "confidence": 0.55}
        self.read_rc, self.move_rc, self.move_err = read_rc, move_rc, move_err
        self.echo_move, self.drop = echo_move, drop
        self.calls = []

    def __call__(self, cmd, stdin=None):
        j = " ".join(cmd)
        self.calls.append((cmd, stdin))
        if "pipeline-read.sh" in j:
            return (self.read_rc, json.dumps(self.record), "daemon down" if self.read_rc else "")
        if "reflect-bookkeeping.py" in j or "reflect-bookkeeping.sh" in j:
            # The real helper, so the branch table is never restated here.
            proc = subprocess.run(["python3", str(SCRIPTS / "reflect-bookkeeping.py")] + cmd[cmd.index("dual-classification"):],
                                  capture_output=True, text=True)
            return proc.returncode, proc.stdout, proc.stderr
        if "pipeline-move.sh" in j:
            if self.move_rc:
                return self.move_rc, "", self.move_err
            if not self.echo_move:
                return 0, "", ""
            rec = dict(self.record)
            rec.update(json.loads(stdin))
            rec.update({"stage": "resolved", "outcome_date": rec.get("outcome_date") or "2026-12-20",
                        "surprise": 7})
            for k in self.drop:
                rec.pop(k, None)
            return 0, json.dumps(rec, indent=2), ""
        raise AssertionError(j)

    def moved(self):
        return [json.loads(s) for c, s in self.calls if "pipeline-move.sh" in " ".join(c)]

    def ran(self, name):
        return any(name in " ".join(c) for c, _ in self.calls)


def supply(**kw):
    d = {"outcome": "CORRECTED", "outcome_detail": "measured 0 of 12 in g-1-01", "source_validation": {"agreement": "unanimous"}}
    d.update(kw)
    return json.dumps(d)


def test_short_horizon_gets_both_blocks_and_flat_plus_nested_pair():
    rt = FakeRuntime()
    code, out = hrm.run_move("h1", supply(), run=rt)
    assert code == 0, out
    (m,) = rt.moved()
    assert m["replay_metadata"] == {"last_replayed": None, "replay_count": 0,
                                    "encoding_score": None, "reconsolidation_updates": []}
    assert m["context_quality"] == {"usefulness": "pending", "most_valuable_source": None,
                                    "least_valuable_source": None, "chain_note": None}
    # CORRECTED at confidence 0.55: deserved_corrected, 1.0 - 0.55.
    assert m["dual_classification"] == "deserved_corrected" and m["process_quality"] == 0.45
    assert m["process_score"] == {"dual_classification": "deserved_corrected", "process_quality": 0.45}
    assert m["reflected"] is False and m["reflected_date"] is None
    assert m["source_validation"] == {"agreement": "unanimous"}
    assert out["stage"] == "resolved" and out["surprise"] == 7 and out["dual_classification"] == "deserved_corrected"


def test_session_horizon_gets_neither_block_and_no_classification_call():
    rt = FakeRuntime(record={"id": "h1", "horizon": "session", "confidence": 0.7})
    code, _ = hrm.run_move("h1", supply(outcome="CONFIRMED"), run=rt)
    assert code == 0
    (m,) = rt.moved()
    for k in ("replay_metadata", "context_quality", "process_score", "dual_classification", "process_quality"):
        assert k not in m
    assert m["reflected"] is False and not rt.ran("reflect-bookkeeping")


def test_horizon_is_sent_only_when_the_record_lacks_it():
    rt = FakeRuntime()
    hrm.run_move("h1", supply(), run=rt)
    assert "horizon" not in rt.moved()[0]
    rt = FakeRuntime(record={"id": "h1", "confidence": 0.8})
    hrm.run_move("h1", supply(), run=rt)
    m = rt.moved()[0]
    assert m["horizon"] == "short" and m["dual_classification"] == "unlucky_corrected"


def test_surprise_is_dropped_not_sent():
    rt = FakeRuntime()
    code, out = hrm.run_move("h1", supply(surprise=3), run=rt)
    assert code == 0 and "surprise" not in rt.moved()[0]
    assert any("surprise dropped" in n for n in out["notes"])


def test_context_consulted_and_reconciliation_pass_through():
    cc = {"tree_nodes_read": ["a"], "articles_read": []}
    rt = FakeRuntime()
    code, _ = hrm.run_move("h1", supply(context_consulted=cc, reconciliation_candidates={"beliefs": []},
                                        evidence_override="proof"), run=rt)
    m = rt.moved()[0]
    assert code == 0 and m["context_consulted"] == cc and m["evidence_override"] == "proof"


def test_tests_node_corrected_without_node_verdict_refused_before_move():
    rt = FakeRuntime(record={"id": "h1", "horizon": "short", "confidence": 0.7,
                             "tests_node": {"key": "infra-health", "stance": "supports"}})
    code, out = hrm.run_move("h1", supply(), run=rt)
    assert code == 2 and "guard-2728" in out["error"] and not rt.ran("pipeline-move.sh")
    code, _ = hrm.run_move("h1", supply(node_verdict="revised"), run=rt)
    assert code == 0 and rt.moved()[0]["node_verdict"] == "revised"


def test_tests_node_confirmed_may_omit_node_verdict_but_not_give_a_bad_one():
    rec = {"id": "h1", "horizon": "short", "confidence": 0.7, "tests_node": {"key": "k", "stance": "supports"}}
    assert hrm.run_move("h1", supply(outcome="CONFIRMED"), run=FakeRuntime(record=rec))[0] == 0
    rt = FakeRuntime(record=rec)
    code, out = hrm.run_move("h1", supply(outcome="CONFIRMED", node_verdict="held"), run=rt)
    assert code == 2 and not rt.ran("pipeline-move.sh")


def test_node_verdict_without_tests_node_refused():
    rt = FakeRuntime()
    code, out = hrm.run_move("h1", supply(node_verdict="survived"), run=rt)
    assert code == 2 and "tests_node" in out["error"] and not rt.ran("pipeline-move.sh")


def test_bad_input_refused_before_any_read():
    for text in (supply(outcome="EXPIRED"), supply(outcome_detail="  "), supply(process_score={}),
                 supply(horizon="long"), supply(reflected=True), "[1]", "not json"):
        rt = FakeRuntime()
        code, out = hrm.run_move("h1", text, run=rt)
        assert code == 2 and "error" in out, text
        assert rt.calls == [], text


def test_unreadable_record_or_confidence_refused():
    rt = FakeRuntime(read_rc=1)
    code, out = hrm.run_move("h1", supply(), run=rt)
    assert code == 2 and "daemon down" in out["error"] and not rt.ran("pipeline-move.sh")
    rt = FakeRuntime(record={"id": "h1", "horizon": "long", "confidence": "high"})
    code, _ = hrm.run_move("h1", supply(), run=rt)
    assert code == 2 and not rt.ran("pipeline-move.sh")
    rt = FakeRuntime(record={"id": "h1", "horizon": "long", "confidence": "0.7"})
    assert hrm.run_move("h1", supply(), run=rt)[0] == 0
    assert rt.moved()[0]["dual_classification"] == "unlucky_corrected"


def test_refused_move_exits_1_with_daemon_text():
    rt = FakeRuntime(move_rc=1, move_err="ERROR 400 resolution_evidence_required: no pointer")
    code, out = hrm.run_move("h1", supply(), run=rt)
    assert code == 1 and "resolution_evidence_required" in out["error"]


def test_a_move_with_no_answer_exits_3_and_a_read_with_none_exits_2():
    """The daemon can finish a move after the wrapper gave up on it, so a timeout there
    must never read as a refusal; a timed-out read has written nothing."""
    class Slow(FakeRuntime):
        def __init__(self, at):
            super().__init__()
            self.at = at

        def __call__(self, cmd, stdin=None):
            if self.at in " ".join(cmd):
                raise subprocess.TimeoutExpired(cmd, hrm.RUN_TIMEOUT_S)
            return super().__call__(cmd, stdin)

    code, out = hrm.run_move("h1", supply(), run=Slow("pipeline-move.sh"))
    assert code == 3 and "may have landed" in out["error"], out
    for read in ("pipeline-read.sh", "reflect-bookkeeping"):
        rt = Slow(read)
        code, out = hrm.run_move("h1", supply(), run=rt)
        assert code == 2 and "nothing written" in out["error"], (read, out)
        assert not rt.ran("pipeline-move.sh")


def test_read_back_gap_exits_3():
    rt = FakeRuntime(drop=("context_quality",))
    code, out = hrm.run_move("h1", supply(), run=rt)
    assert code == 3 and out["read_back_missing"] == ["context_quality"]
    rt = FakeRuntime(echo_move=False)
    assert hrm.run_move("h1", supply(), run=rt)[0] == 3


def test_dry_run_writes_nothing():
    rt = FakeRuntime()
    code, out = hrm.run_move("h1", supply(), dry_run=True, run=rt)
    assert code == 0 and out["merge"]["process_quality"] == 0.45
    assert not rt.ran("pipeline-move.sh")


def test_main_passes_id_and_stage_to_the_wrappers(capsys):
    rt = FakeRuntime()
    assert hrm.main(["h1"], run=rt, stdin=supply()) == 0
    cmds = [c for c, _ in rt.calls]
    assert cmds[0][-3:] == ["core/scripts/pipeline-read.sh", "--id", "h1"]
    assert cmds[-1][-3:] == ["core/scripts/pipeline-move.sh", "h1", "resolved"]
    assert json.loads(capsys.readouterr().out)["id"] == "h1"


def test_wrapper_follows_the_repo_pattern():
    sh = SCRIPT.with_suffix(".sh")
    text = sh.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    for line in ('set -euo pipefail', 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                 'cd "$PROJECT_ROOT"', 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/hypothesis-resolve-move.py" "$@"'):
        assert line in text
    if os.name != "nt":   # NTFS keeps no POSIX mode bits, so there is no exec bit to read
        assert sh.stat().st_mode & 0o111 and not SCRIPT.stat().st_mode & 0o111


def test_step_4_2_makes_the_call_and_sends_no_script_owned_field():
    text = RESOLVE_MD.read_text(encoding="utf-8")
    step = text[text.index("4.1  WHAT YOU SUPPLY"):text.index("4.3  E10 RECALIBRATION")]
    assert "bash core/scripts/hypothesis-resolve-move.sh <id>" in step
    assert "replay_count: 0" not in step and "VERBATIM" not in step


def test_cli_with_no_stdin_refuses_before_any_wrapper_call():
    proc = subprocess.run(["python3", str(SCRIPT), "h1"], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 2 and "stdin is not JSON" in json.loads(proc.stdout)["error"]


# ── --expire (Mode 1 Steps 2.6a and 4.0, LLM-reduction item 438) ─────────────────

from datetime import date  # noqa: E402

_DUE_SPEC = importlib.util.spec_from_file_location("hypothesis_due_list_t", SCRIPTS / "hypothesis-due-list.py")
due = importlib.util.module_from_spec(_DUE_SPEC)
_DUE_SPEC.loader.exec_module(due)

DAY = date(2026, 8, 12)

# resolve.md at e81fe22b45, Step 2.6a, the merge the model was told to type (lines 355-359,
# copied verbatim), and Step 4.0's (line 500). The script's merge must equal these filled in.
TEXT_2_6A = '''
            "outcome": "EXPIRED",
            "outcome_date": "<today ISO>",
            "outcome_detail": "Measurement-pending expired: past resolves_by ({resolves_by}); channel never produced data (gap_subtype: {record.measurement_gap_subtype}). Auto-expired by Mode 1 Step 2.6a.",
'''
TEXT_4_0 = '{"outcome":"EXPIRED"}'


def from_text_2_6a(rec, today):
    filled = (TEXT_2_6A.replace("<today ISO>", today.isoformat())
              .replace("{resolves_by}", rec["resolves_by"])
              .replace("{record.measurement_gap_subtype}", rec["measurement_gap_subtype"]))
    return json.loads("{" + filled.strip().rstrip(",") + "}")


class ExpireRuntime(FakeRuntime):
    def __init__(self, **kw):
        kw.setdefault("record", pending())
        super().__init__(**kw)

    def __call__(self, cmd, stdin=None):
        j = " ".join(cmd)
        if "pipeline-move.sh" in j and not self.move_rc and self.echo_move:
            self.calls.append((cmd, stdin))
            rec = dict(self.record)
            rec.update(json.loads(stdin))
            rec.update({"stage": "archived", "archived_date": "2026-08-12"})
            for k in self.drop:
                rec.pop(k, None)
            return 0, json.dumps(rec, indent=2), ""
        return super().__call__(cmd, stdin)


def pending(**kw):
    rec = {"id": "h1", "stage": "measurement-pending", "horizon": "short", "confidence": 0.6,
           "resolves_by": "2026-08-11", "measurement_gap_subtype": "session-empty"}
    rec.update(kw)
    return rec


def expire(rec, step="2.6a", today=DAY, **kw):
    rt = ExpireRuntime(record=rec, **kw)
    code, out = hrm.run_expire("h1", step, run=rt, today=today)
    return code, out, rt


def test_expire_merge_is_field_for_field_what_resolve_md_said():
    for gap, rb in (("session-empty", "2026-08-11"), ("infra-missing", "2026-07-31T09:00:00")):
        rec = pending(resolves_by=rb, measurement_gap_subtype=gap)
        assert hrm.build_expiry_merge("2.6a", rec, DAY) == from_text_2_6a(rec, DAY)
        code, out, rt = expire(rec)
        assert code == 0 and out["expired"] is True and out["stage"] == "archived", out
        assert rt.moved() == [from_text_2_6a(rec, DAY)]
    code, out, rt = expire(pending(stage="active"), step="4.0")
    assert code == 0 and out["expired"] is True
    assert rt.moved() == [json.loads(TEXT_4_0)] == [hrm.build_expiry_merge("4.0", pending(), DAY)]
    # Step 4.0 sends its one field whatever the stage, as resolve.md did.
    assert expire(pending(), step="4.0")[2].moved() == [{"outcome": "EXPIRED"}]


def test_expire_moves_to_archived_through_pipeline_move():
    code, _, rt = expire(pending())
    moves = [c for c, _ in rt.calls if "pipeline-move.sh" in " ".join(c)]
    assert code == 0 and moves[0][-3:] == ["core/scripts/pipeline-move.sh", "h1", "archived"]


def test_a_date_only_deadline_of_today_is_not_expired_and_yesterdays_is():
    code, out, rt = expire(pending(resolves_by="2026-08-12"))
    assert code == 0 and out["expired"] is False and not rt.ran("pipeline-move.sh")
    code, out, rt = expire(pending(resolves_by="2026-08-11"))
    assert code == 0 and out["expired"] is True and rt.ran("pipeline-move.sh")


def test_a_datetime_deadline_today_is_not_expired_at_midnight_or_later():
    # The measured midnight trap: 2026-08-12T00:00:00 is a date with a midnight
    # component, the END of the 12th, never passed during the 12th.
    for rb in ("2026-08-12T00:00:00", "2026-08-12T00:00:01", "2026-08-12T23:59:59", "2026-08-12T15:00:00Z"):
        for step, stage in (("2.6a", "measurement-pending"), ("4.0", "active")):
            code, out, rt = expire(pending(resolves_by=rb, stage=stage), step=step)
            assert code == 0 and out["expired"] is False and not rt.ran("pipeline-move.sh"), (rb, step)
    code, out, rt = expire(pending(resolves_by="2026-08-11T23:59:59"))
    assert out["expired"] is True and rt.ran("pipeline-move.sh")


def test_a_missing_or_unparseable_deadline_is_refused_and_never_expired():
    for rb in (None, "", "session_end", "soon", "2026-13-01", "12/08/2026", ["2026-08-01"], {"d": 1}):
        for step, stage in (("2.6a", "measurement-pending"), ("4.0", "active")):
            rec = pending(resolves_by=rb, stage=stage)
            code, out, rt = expire(rec, step=step)
            assert code == 2 and "nothing written" in out["error"], (rb, out)
            assert not rt.ran("pipeline-move.sh"), rb
    rec = pending()
    del rec["resolves_by"]
    code, out, rt = expire(rec)
    assert code == 2 and "no resolves_by" in out["error"] and not rt.ran("pipeline-move.sh")


def test_a_record_not_due_is_not_expired():
    # resolves_by still ahead, and a record parked by a later resolves_no_earlier_than.
    for rec in (pending(resolves_by="2026-08-13"),
                pending(stage="active", resolves_by="2026-09-30", resolves_no_earlier_than="2026-09-01")):
        step = "2.6a" if rec["stage"] == "measurement-pending" else "4.0"
        code, out, rt = expire(rec, step=step)
        assert code == 0 and out["expired"] is False and not rt.ran("pipeline-move.sh"), rec


def test_the_decision_is_hypothesis_due_lists_predicate_for_every_form():
    # One rule: the function the script calls is due-list's own, and on every form
    # the script expires exactly when the due list prints PAST_RESOLVES_BY.
    assert hrm.past_resolves_by.__code__.co_filename.endswith("hypothesis-due-list.py")
    assert hrm.resolves_by_date.__code__.co_filename.endswith("hypothesis-due-list.py")
    assert "fromisoformat" not in SCRIPT.read_text(encoding="utf-8")
    for rb in ("2026-08-10", "2026-08-11", "2026-08-12", "2026-08-13", "2026-08-11T23:59:59",
               "2026-08-12T00:00:00", "2026-08-12T23:59:59", "2026-08-13T00:00:00", "2026-08-11T09:00:00Z"):
        rec = pending(resolves_by=rb)
        flagged = due.due_list([rec], DAY, hypothesis="h1")["due"][0]["past_resolves_by"]
        assert expire(rec)[1]["expired"] is flagged, rb


def test_expire_refuses_a_stage_the_step_does_not_expire():
    for step, stage in (("2.6a", "active"), ("2.6a", "resolved"), ("4.0", "resolved"),
                        ("4.0", "archived"), ("4.0", "discovered"), ("4.0", None)):
        code, out, rt = expire(pending(stage=stage), step=step)
        assert code == 2 and "nothing written" in out["error"], (step, stage)
        assert not rt.ran("pipeline-move.sh")


def test_a_missing_gap_subtype_renders_as_json_null():
    rec = pending()
    del rec["measurement_gap_subtype"]
    assert "(gap_subtype: null)" in hrm.build_expiry_merge("2.6a", rec, DAY)["outcome_detail"]


def test_expire_unreadable_record_refused_move_and_read_back():
    code, out, rt = expire(pending(), read_rc=1)
    assert code == 2 and "daemon down" in out["error"] and not rt.ran("pipeline-move.sh")
    code, out, _ = expire(pending(), move_rc=1, move_err="ERROR 400 invalid_stage_transition")
    assert code == 1 and "invalid_stage_transition" in out["error"]
    code, out, _ = expire(pending(), drop=("outcome_detail",))
    assert code == 3 and out["read_back_missing"] == ["outcome_detail"]
    assert expire(pending(), echo_move=False)[0] == 3

    class StaysActive(ExpireRuntime):
        def __call__(self, cmd, stdin=None):
            if "pipeline-move.sh" in " ".join(cmd):
                self.calls.append((cmd, stdin))
                return 0, json.dumps(dict(self.record, **json.loads(stdin))), ""
            return super().__call__(cmd, stdin)

    code, out = hrm.run_expire("h1", "4.0", run=StaysActive(record=pending(stage="active")), today=DAY)
    assert code == 3 and out["read_back_missing"] == ["stage"]


def test_expire_move_with_no_answer_exits_3_and_a_slow_read_exits_2():
    class Slow(ExpireRuntime):
        def __init__(self, at):
            super().__init__()
            self.at = at

        def __call__(self, cmd, stdin=None):
            if self.at in " ".join(cmd):
                raise subprocess.TimeoutExpired(cmd, hrm.RUN_TIMEOUT_S)
            return super().__call__(cmd, stdin)

    code, out = hrm.run_expire("h1", "2.6a", run=Slow("pipeline-move.sh"), today=DAY)
    assert code == 3 and "may have landed" in out["error"]
    rt = Slow("pipeline-read.sh")
    code, out = hrm.run_expire("h1", "2.6a", run=rt, today=DAY)
    assert code == 2 and "nothing written" in out["error"] and not rt.ran("pipeline-move.sh")


def test_expire_dry_run_writes_nothing():
    rt = ExpireRuntime()
    code, out = hrm.run_expire("h1", "2.6a", dry_run=True, run=rt, today=DAY)
    assert code == 0 and out["expired"] is True and out["merge"]["outcome"] == "EXPIRED"
    assert not rt.ran("pipeline-move.sh")


def test_main_expire_reads_no_stdin_and_moves_to_archived(capsys):
    rt = ExpireRuntime(record=pending(resolves_by="2020-01-01"))
    assert hrm.main(["h1", "--expire", "2.6a"], run=rt, stdin="not json") == 0
    cmds = [c for c, _ in rt.calls]
    assert cmds[0][-3:] == ["core/scripts/pipeline-read.sh", "--id", "h1"]
    assert cmds[-1][-3:] == ["core/scripts/pipeline-move.sh", "h1", "archived"]
    assert json.loads(capsys.readouterr().out)["expired"] is True


def test_resolve_md_steps_2_6a_and_4_0_make_the_call_and_type_no_merge():
    text = RESOLVE_MD.read_text(encoding="utf-8")
    s26a = text[text.index("Step 2.6a: HARD-DEADLINE"):text.index("end Step 2.6a")]
    s40 = text[text.index("4.0  CHECK EXPIRATION"):text.index("4.1  WHAT YOU SUPPLY")]
    assert "bash core/scripts/hypothesis-resolve-move.sh <id> --expire 2.6a" in s26a
    assert "bash core/scripts/hypothesis-resolve-move.sh <id> --expire 4.0" in s40
    for step in (s26a, s40):
        assert "pipeline-move.sh <id> archived" not in step and "fromisoformat" not in step
    assert "Auto-expired by Mode 1 Step 2.6a." not in text
    assert "past_resolves_by" in s26a and "END" in s26a
