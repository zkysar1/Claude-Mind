"""goal-store-resolve.py + iteration-close.sh `--source` derivation (2026-08-30, coach@zc-03).

A small-model Body tried verify --status blocked four times with `--source external`,
then `agent`, then `world`; every recovery hint parroted the invalid value back. Now
`--source` is derived from the goal id (decide() below, branch-tested), a value that
is not a store is refused at entry with SOURCE cleared so no hint can echo it, and a
`--status blocked` without blocker evidence is refused with the shell-level remedy.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))
from _runtime_bash import BASH  # noqa: E402

_spec = importlib.util.spec_from_file_location("goal_store_resolve", CORE_SCRIPTS / "goal-store-resolve.py")
_gsr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_gsr)  # type: ignore[union-attr]
decide, has_blocker_evidence = _gsr.decide, _gsr.has_blocker_evidence

SCRIPT = CORE_SCRIPTS / "iteration-close.sh"
FAKE_AGENT_DIR = CORE_SCRIPTS.parents[1] / "agents" / "ic-recovery-test-agent"


@pytest.fixture(autouse=True, scope="module")
def _cleanup_fake_agent_dir():
    """Same fake agent + same residue discipline as test_iteration_close_recovery_probe."""
    try:
        from conftest import _retire_phantom_shard as _retire
        from _paths import WORLD_DIR
        shard = Path(WORLD_DIR) / "team-state" / "agents" / "ic-recovery-test-agent.yaml"
    except Exception:  # noqa: BLE001
        _retire, shard = None, None

    def _clean():
        shutil.rmtree(FAKE_AGENT_DIR, ignore_errors=True)
        if _retire is not None and shard is not None and shard.exists():
            _retire(shard)

    _clean()
    yield
    _clean()


# ------------------------------------------------------------------ decide()

G = "g-006-22"


def test_valid_source_that_holds_the_goal_is_kept():
    assert decide(G, "world", ["world"]) == ("world", None, None)


def test_valid_source_that_does_not_hold_the_goal_is_corrected_with_a_note():
    store, note, err = decide(G, "agent", ["world"])
    assert (store, err) == ("world", None)
    assert "--source agent does not hold g-006-22" in note and "using --source world" in note


def test_valid_source_with_probe_unavailable_is_kept_fail_open():
    assert decide(G, "agent", None) == ("agent", None, None)


def test_valid_source_goal_in_neither_queue_is_refused():
    store, note, err = decide(G, "world", [])
    assert store is None and "found in neither queue" in err


def test_invalid_source_is_resolved_from_the_goal_id():
    store, note, err = decide(G, "external", ["world"])
    assert (store, err) == ("world", None)
    assert "'external' is not a store" in note


def test_omitted_source_is_resolved_from_the_goal_id():
    store, note, err = decide(G, "", ["agent"])
    assert (store, err) == ("agent", None)
    assert "--source omitted" in note


def test_invalid_source_that_cannot_be_resolved_is_refused_and_names_the_value():
    store, note, err = decide(G, "external", None)
    assert store is None and "got 'external'" in err and "could not resolve" in err
    store, note, err = decide(G, "external", [])
    assert store is None and "got 'external'" in err and "neither queue" in err


def test_omitted_source_that_cannot_be_resolved_is_refused():
    assert decide(G, "", None)[0] is None
    assert decide(G, None, [])[0] is None


def test_world_wins_when_both_queues_hold_the_id():
    assert decide(G, "", ["agent", "world"])[0] == "world"


# ------------------------------------------------------------------ probe(): a goal rehomed out of its id-prefix aspiration
#
# A groom rehome () moves a goal to another aspiration under the SAME id, so the
# `g-<n>-` prefix names an aspiration that no longer holds it.  hit this on
# 2026-10-14: its close died with "found in neither queue" because asp-115 had no row left.

def _row(**fields):
    """One row of `aspirations-query.sh --goal-field id <id> --full` (carries `id` AND `goal_id`)."""
    return {"id": G, "goal_id": G, "source": "world", "asp_id": "asp-378", "status": "pending", **fields}


def _install_fake(monkeypatch, reads, rows):
    """Swap the module's `subprocess` for a recorder and return its call log.

    reads: {store: ids the id-prefix aspiration holds, or None when that store does not answer}
    rows:  the per-goal query payload (a list), a raw string, or an int rc for a failing query
    """
    calls = []

    def run(cmd, **kwargs):
        script, args = Path(cmd[1]).name, cmd[2:]
        calls.append((script, tuple(args)))
        if script == "aspirations-read.sh":
            ids = reads.get(args[args.index("--source") + 1])
            if ids is None:
                return subprocess.CompletedProcess(cmd, 1, "", "")
            body = {"id": args[args.index("--id") + 1], "goals": [{"id": i} for i in ids]}
            return subprocess.CompletedProcess(cmd, 0, json.dumps(body), "")
        assert script == "aspirations-query.sh", script
        if isinstance(rows, int):
            return subprocess.CompletedProcess(cmd, rows, "", "")
        return subprocess.CompletedProcess(cmd, 0, rows if isinstance(rows, str) else json.dumps(rows), "")

    monkeypatch.setattr(_gsr, "subprocess", types.SimpleNamespace(run=run))
    return calls


def test_probe_finds_a_rehomed_goal_by_id_when_its_prefix_aspiration_does_not_hold_it(monkeypatch):
    calls = _install_fake(monkeypatch, {"world": ["g-006-1"], "agent": None}, [_row()])
    found, answered = _gsr.probe(G)
    assert answered is True and list(found) == ["world"] and found["world"]["asp_id"] == "asp-378"
    assert decide(G, "world", list(found)) == ("world", None, None)  # the close is no longer refused
    # the production call shape: the per-goal query with --full, whose rows carry `id` (guard-1424)
    assert ("aspirations-query.sh", ("--goal-field", "id", G, "--full")) in calls


@pytest.mark.parametrize("pointer_first", [True, False], ids=["pointer-first", "live-first"])
def test_probe_prefers_the_live_copy_over_the_superseded_pointer(monkeypatch, pointer_first):
    pointer, live = _row(status="superseded", asp_id="asp-006"), _row(blocker_ref="blk-7")
    _install_fake(monkeypatch, {"world": [], "agent": None}, [pointer, live] if pointer_first else [live, pointer])
    found, _ = _gsr.probe(G)
    assert found["world"]["status"] == "pending" and has_blocker_evidence(found["world"])


def test_probe_keeps_a_lone_superseded_pointer(monkeypatch):
    _install_fake(monkeypatch, {"world": [], "agent": None}, [_row(status="superseded")])
    found, answered = _gsr.probe(G)
    assert answered is True and found["world"]["status"] == "superseded"


@pytest.mark.parametrize("payload", [[], 1, "not json", {"error": "unverified"}],
                         ids=["no-rows", "failing-query", "garbage", "non-list"])
def test_probe_goal_held_by_neither_queue_is_still_refused(monkeypatch, payload):
    _install_fake(monkeypatch, {"world": [], "agent": None}, payload)
    found, answered = _gsr.probe(G)
    assert (found, answered) == ({}, True)
    store, _, err = decide(G, "world", list(found))
    assert store is None and "found in neither queue" in err


def test_probe_ignores_rows_for_another_id_or_a_source_that_is_not_a_store(monkeypatch):
    rows = [_row(id="g-006-23", goal_id="g-006-23"), _row(source="external"), _row(source=None), "junk", 7]
    _install_fake(monkeypatch, {"world": [], "agent": None}, rows)
    assert _gsr.probe(G) == ({}, True)


def test_probe_leaves_the_prefix_read_alone_when_it_holds_the_goal(monkeypatch):
    calls = _install_fake(monkeypatch, {"world": [G], "agent": None}, [_row(status="superseded")])
    found, answered = _gsr.probe(G)
    assert answered is True and list(found) == ["world"] and "status" not in found["world"]
    assert not [c for c in calls if c[0] == "aspirations-query.sh"]


def test_probe_stays_fail_open_when_no_store_answers(monkeypatch):
    calls = _install_fake(monkeypatch, {"world": None, "agent": None}, [_row()])
    assert _gsr.probe(G) == ({}, False)
    assert not [c for c in calls if c[0] == "aspirations-query.sh"]
    assert decide(G, "world", None) == ("world", None, None)  # unknown, not absent: the caller's value stands


def test_main_resolves_a_rehomed_goal_end_to_end(monkeypatch, capsys):
    _install_fake(monkeypatch, {"world": [], "agent": None}, [_row()])
    assert _gsr.main(["goal-store-resolve.py", "--goal", G, "--source", "world"]) == 0
    assert capsys.readouterr().out.strip() == "world"


def test_main_blocker_evidence_reads_the_live_copy_of_a_rehomed_goal(monkeypatch):
    _install_fake(monkeypatch, {"world": [], "agent": None}, [_row(status="superseded"), _row(blocker_ref="blk-7")])
    assert _gsr.main(["goal-store-resolve.py", "--goal", G, "--source", "world", "--blocker-evidence"]) == 0


# ------------------------------------------------------------------ completed-elsewhere ()
#
# , 2026-10-16: one Body took the goal over, the original holder COMPLETED it at
# 10:24:50, and the taker went on working the finished goal until its close was refused at
# 14:32:31 and then closed it at 16:28:06, on top of the first record. The record below is
# that goal's, field for field where it matters, read from the store on 2026-10-17: the
# daemon stamps completed_by_sid BARE (32 hex) while a session's $MIND_SID is DASHED; the
# claim triple is gone (popped at the terminal transition); and executed_by_sid is the
# TAKER's, because the takeover claim was written with --start.

G369 = "g-369-369"
COMPLETER = "46cfb3662583401b9555e323e14ee7ae"          # as the daemon stamps it
COMPLETER_ENV = "46cfb366-2583-401b-9555-e323e14ee7ae"  # as $MIND_SID spells it
TAKER_ENV = "76538359-39d6-401e-8f7d-bf6ad6b333e4"
TAKER = TAKER_ENV.replace("-", "")


def _g369(**over):
    """The completed record as `aspirations-query.sh --goal-field id  --full` returns it."""
    row = {"id": G369, "goal_id": G369, "source": "world", "asp_id": "asp-369", "status": "completed",
           "completed_at": "2026-10-16T10:24:50", "completed_by": "alpha", "completed_by_sid": COMPLETER,
           "completed_by_role": "worker", "executed_by": "alpha", "executed_by_sid": TAKER,
           "outcome_note": "x" * 19232}
    row.update(over)
    return row


def test_the_taker_is_told_the_goal_was_completed_elsewhere():
    verdict, evidence = _gsr.completed_elsewhere(_g369(), TAKER_ENV)
    assert verdict == "completed-elsewhere"
    # The evidence is three scalars. The record carries a 19 KB outcome_note, and the shell
    # guard prints this evidence into the Body's context.
    assert evidence == {"status": "completed", "completed_by_sid": COMPLETER,
                        "completed_at": "2026-10-16T10:24:50", "outcome_class": None}


def test_the_verdict_is_not_read_from_the_record_s_executed_by_sid():
    """The taker's own sid is on the record as executed_by_sid. A comparison against that
    field calls the taker the completer and lets it close; the stamp that counts is
    completed_by_sid."""
    assert _g369()["executed_by_sid"] == TAKER
    assert _gsr.completed_elsewhere(_g369(), TAKER_ENV)[0] == "completed-elsewhere"


@pytest.mark.parametrize("spelling", [COMPLETER, COMPLETER_ENV, COMPLETER_ENV.upper(), COMPLETER.upper()],
                         ids=["bare", "dashed", "dashed-upper", "bare-upper"])
def test_the_completer_is_never_told_it_lost_its_own_goal(spelling):
    """POSITIVE CONTROL for the test above, and the dash/case axis: the stamp is bare and the
    env sid is dashed, so a plain string compare calls the completer a stranger."""
    assert _gsr.completed_elsewhere(_g369(), spelling)[0] == "completed-by-self"


@pytest.mark.parametrize("status", ["pending", "in-progress", "blocked", "candidate", "skipped", "expired", ""])
def test_only_a_completed_goal_is_completed_elsewhere(status):
    """A reopened goal keeps its first completion's stamps (test_completed_by_sid_stamp.py::
    test_recompletion_keeps_the_first_completion_triple), so completed_by_sid on its own
    proves nothing. The status decides."""
    verdict, evidence = _gsr.completed_elsewhere(_g369(status=status), TAKER_ENV)
    assert verdict == "not-completed" and evidence["status"] == (status or None)


def test_the_status_compares_without_case():
    assert _gsr.completed_elsewhere(_g369(status="Completed"), TAKER_ENV)[0] == "completed-elsewhere"


def test_a_completion_with_no_completer_stamp_is_unknown_and_never_elsewhere():
    """A record older than the stamp: nothing to compare, so no verdict either way."""
    row = _g369()
    del row["completed_by_sid"]
    assert _gsr.completed_elsewhere(row, TAKER_ENV)[0] == "unknown"
    assert _gsr.completed_elsewhere(_g369(completed_by_sid="  "), TAKER_ENV)[0] == "unknown"


@pytest.mark.parametrize("record,sid", [(None, TAKER_ENV), ([], TAKER_ENV), ("completed", TAKER_ENV),
                                        (_g369(), ""), (_g369(), None), (_g369(), "   ")],
                         ids=["no-record", "list", "string", "empty-sid", "none-sid", "blank-sid"])
def test_no_record_or_no_session_is_unknown(record, sid):
    assert _gsr.completed_elsewhere(record, sid) == ("unknown", {})


def _ask(monkeypatch, capsys, rows, *args):
    """Run `goal-store-resolve.py --goal  --completed-elsewhere <args>` against a fake query."""
    calls = _install_fake(monkeypatch, {"world": None, "agent": None}, rows)
    rc = _gsr.main(["goal-store-resolve.py", "--goal", G369, "--completed-elsewhere", *args])
    return rc, capsys.readouterr().out, calls


def test_main_stops_the_taker_with_one_json_line_from_the_single_goal_query(monkeypatch, capsys):
    rc, out, calls = _ask(monkeypatch, capsys, [_g369()], "--source", "world", "--sid", TAKER_ENV)
    assert rc == 0
    line = json.loads(out)
    assert line == {"goal": G369, "sid": TAKER_ENV, "verdict": "completed-elsewhere", "status": "completed",
                    "completed_by_sid": COMPLETER, "completed_at": "2026-10-16T10:24:50",
                    "outcome_class": None}
    assert len(out) < 1000, "the outcome_note must not ride the verdict into the caller's context"
    # The per-goal query only: this runs on every worker close, and probe() reads the whole
    # aspiration (2.09 s for asp-115 against 0.04-0.31 s for this).
    assert calls == [("aspirations-query.sh", ("--goal-field", "id", G369, "--full"))], calls


def test_main_lets_the_completer_and_an_open_goal_through(monkeypatch, capsys):
    rc, out, _ = _ask(monkeypatch, capsys, [_g369()], "--source", "world", "--sid", COMPLETER_ENV)
    assert rc == 1 and json.loads(out)["verdict"] == "completed-by-self"
    rc, out, _ = _ask(monkeypatch, capsys, [_g369(status="in-progress")], "--source", "world", "--sid", TAKER_ENV)
    assert rc == 1 and json.loads(out)["verdict"] == "not-completed"


@pytest.mark.parametrize("rows", [[], 1, "not json", {"error": "unverified"}, [_g369(read_from="peer-mirror-unverified")],
                                  [_g369(id="g-369-37", goal_id="g-369-37")], [_g369(source="external")]],
                         ids=["no-rows", "failing-query", "garbage", "non-list", "peer-mirror-row", "other-goal", "not-a-store"])
def test_main_answers_unknown_when_there_is_no_clean_read_of_this_goal(monkeypatch, capsys, rows):
    """rc 2 is the fail-open answer: the close guard refuses on rc 0 and on nothing else. A
    peer-mirror row (`read_from`) can lag the store of record, so it is never evidence."""
    rc, out, _ = _ask(monkeypatch, capsys, rows, "--source", "world", "--sid", TAKER_ENV)
    assert rc == 2 and json.loads(out)["verdict"] == "unknown"


def test_main_answers_unknown_without_a_session(monkeypatch, capsys):
    rc, out, _ = _ask(monkeypatch, capsys, [_g369()], "--source", "world")
    assert rc == 2 and json.loads(out)["verdict"] == "unknown"


def test_main_picks_the_store_by_source_and_refuses_to_guess_between_two(monkeypatch, capsys):
    both = [_g369(), _g369(source="agent", status="pending")]
    rc, out, _ = _ask(monkeypatch, capsys, both, "--source", "world", "--sid", TAKER_ENV)
    assert rc == 0 and json.loads(out)["verdict"] == "completed-elsewhere"
    rc, out, _ = _ask(monkeypatch, capsys, both, "--source", "agent", "--sid", TAKER_ENV)
    assert rc == 1 and json.loads(out)["verdict"] == "not-completed"
    # Two clean rows and no --source: a goal id is not unique across queues (), so a
    # verdict about "the" record would be a guess.
    rc, out, _ = _ask(monkeypatch, capsys, both, "--sid", TAKER_ENV)
    assert rc == 2 and json.loads(out)["verdict"] == "unknown"
    # One clean row and no --source: it is the only candidate.
    rc, out, _ = _ask(monkeypatch, capsys, [_g369()], "--sid", TAKER_ENV)
    assert rc == 0


# ------------------------------------------------------------------ blocker evidence

@pytest.mark.parametrize("rec,expected", [
    ({"blocker_ref": "blk-001"}, True),
    ({"blocked_by": ["g-115-1"]}, True),
    # blocked_by is polymorphic in the live store (160 list / 2 bare str,
    # measured 2026-09-01) -- the string shape was absent from this matrix
    # while both live instances sat in the store. guard-5479.
    ({"blocked_by": "g-369-08"}, True),
    ({"blocked_by": "   "}, False),
    ({"blocker_ref": "", "blocked_by": []}, False),
    ({"blocked_by": None}, False),
    # The reading is the shared normalizer's (): a blank (empty or whitespace-only) or
    # non-str list member is no dependency, and one real id among them is enough. The old
    # list-length test read each of these lists as evidence; no live row carries that shape.
    ({"blocked_by": [""]}, False),
    ({"blocked_by": ["   "]}, False),
    ({"blocked_by": [None, 7]}, False),
    ({"blocked_by": ["", "g-115-1"]}, True),
    ({"defer_reason": "human_blocked: re-authorize the app"}, False),
    ({}, False),
])
def test_has_blocker_evidence(rec, expected):
    assert has_blocker_evidence(rec) is expected


def test_has_blocker_evidence_reads_blocked_by_through_the_shared_normalizer(monkeypatch):
    """: the predicate keeps no private reading of `blocked_by`. A stand-in
    normalizer decides the answer in BOTH directions, so a private isinstance branch
    (what the 2026-09-01 fix added) fails whichever way the stub points."""
    monkeypatch.setattr(_gsr, "norm_blocked_by", lambda v: ["stub-id"])
    assert has_blocker_evidence({"blocked_by": None}) is True
    monkeypatch.setattr(_gsr, "norm_blocked_by", lambda v: [])
    assert has_blocker_evidence({"blocked_by": "g-326-225"}) is False


@pytest.mark.parametrize("blocked_by,rc", [("g-326-225", 0), ("   ", 1), ([], 1)])
def test_main_blocker_evidence_exit_code_follows_either_shape_of_blocked_by(monkeypatch, blocked_by, rc):
    """The production call (iteration-close.sh --blocker-evidence) on the live shape: 's
    blocked_by was the bare string 'g-326-225', and rc 1 is what refused its blocked close."""
    _install_fake(monkeypatch, {"world": [], "agent": None}, [_row(blocked_by=blocked_by)])
    assert _gsr.main(["goal-store-resolve.py", "--goal", G, "--source", "world", "--blocker-evidence"]) == rc


# ------------------------------------------------------------------ iteration-close entry (production arg shape)

def _run(*args: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["STORAGE_BACKEND"] = "local"  # guard-955
    env["MIND_AGENT"] = "ic-recovery-test-agent"
    return subprocess.run([BASH, SCRIPT.as_posix(), *args], capture_output=True, text=True,
                          timeout=180, env=env)


def test_verify_refuses_a_source_that_is_not_a_store_and_never_echoes_it():
    proc = _run("--phase", "verify", "--goal", "g-999999-99", "--status", "blocked",
                "--source", "external", "--outcome", "routine")
    assert proc.returncode == 2, proc.stderr
    assert "--source must be world or agent (got 'external')" in proc.stderr
    for line in proc.stderr.splitlines():
        if line.strip().startswith(("Retry:", "Probe first:", "Revert")):
            assert "--source external" not in line, line


def test_state_update_and_learning_gate_refuse_a_non_store_source_too():
    for phase in ("state-update", "learning-gate"):
        proc = _run("--phase", phase, "--goal", "g-999999-99", "--source", "external",
                    "--outcome", "routine")
        assert proc.returncode == 2, proc.stderr
        assert "--source must be world or agent (got 'external')" in proc.stderr


def test_verify_source_help_text_names_the_blocked_remedy():
    src = SCRIPT.read_text(encoding="utf-8")
    assert "needs blocker evidence" in src
    assert 'defer_reason \\"human_blocked:' in src
    assert "aspirations-release.sh $GOAL_ID --source $SOURCE" in src
    assert "create-blocker.sh --help" in src
