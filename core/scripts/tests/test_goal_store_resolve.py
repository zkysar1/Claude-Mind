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
from datetime import datetime, timedelta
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


@pytest.mark.parametrize("given,why", [("", "--source omitted"), (None, "--source omitted"),
                                       ("external", "--source must be world or agent (got 'external')")])
def test_an_id_that_both_queues_hold_is_refused_until_one_is_named(given, why):
    """Each queue numbers its goals itself, so  is two goals (aspirations.md, Dual-Scope
    Bootstrap IDs). World used to win, and the close went on with a goal nobody had named."""
    store, note, err = decide(G, given, ["agent", "world"])
    assert (store, note) == (None, None)
    assert err.startswith(why) and "both queues hold a goal g-006-22" in err
    for named in ("world", "agent"):
        assert decide(G, named, ["agent", "world"]) == (named, None, None)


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


@pytest.mark.parametrize("holder", ["world", "agent"])
def test_probe_asks_neither_queue_for_an_aspiration_when_the_goal_query_answers(monkeypatch, holder):
    """One queue holds asp-006, so a read of it by id in the other queue is a 404. Every phase of
    every close made that read in a home whose two queues hold different aspirations."""
    reads = {"world": None, "agent": None, holder: [G]}
    calls = _install_fake(monkeypatch, reads, [_row(source=holder, asp_id="asp-006")])
    found, answered = _gsr.probe(G)
    assert answered is True and list(found) == [holder]
    assert [c[0] for c in calls] == ["aspirations-query.sh"]


def test_probe_returns_both_rows_when_both_queues_hold_the_id(monkeypatch):
    """The two aspiration reads showed an id that lives in both queues twice; so does the query."""
    rows = [_row(source="world", status="pending"), _row(source="agent", status="in-progress")]
    calls = _install_fake(monkeypatch, {"world": [G], "agent": [G]}, rows)
    found, answered = _gsr.probe(G)
    assert answered is True and {s: r["status"] for s, r in found.items()} == {
        "world": "pending", "agent": "in-progress"}
    assert [c[0] for c in calls] == ["aspirations-query.sh"]


@pytest.mark.parametrize("mark", [{"read_from": "peer-mirror-unverified"}, {"disposition": "archived"}],
                         ids=["peer-mirror", "archived"])
def test_probe_does_not_settle_on_a_mirror_or_archived_row(monkeypatch, mark):
    _install_fake(monkeypatch, {"world": [G], "agent": None}, [_row(status="superseded", **mark)])
    found, answered = _gsr.probe(G)
    assert answered is True and "status" not in found["world"]  # the aspiration read's row, not the query's
    _install_fake(monkeypatch, {"world": None, "agent": None}, [_row(**mark)])
    assert _gsr.probe(G) == ({}, False)


def test_probe_falls_back_to_the_prefix_read_when_the_goal_query_fails(monkeypatch):
    _install_fake(monkeypatch, {"world": None, "agent": [G]}, 1)
    found, answered = _gsr.probe(G)
    assert answered is True and list(found) == ["agent"]


def test_probe_stays_fail_open_when_no_store_answers(monkeypatch):
    _install_fake(monkeypatch, {"world": None, "agent": None}, 1)
    assert _gsr.probe(G) == ({}, False)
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


def _two_queues(tmp_path, claimant=None):
    """A SCRIPT_DIR with the real resolver over a store in which both queues hold G: the world's is
    completed, the agent's own is in progress under `claimant`'s claim."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ("goal-store-resolve.py", "_runtime_bash.py", "_dependency_graph.py", "cadence_signals.py",
                 "goal_id_patterns.py"):
        shutil.copy(CORE_SCRIPTS / name, scripts / name)
    goals = {"world": _row(status="completed"),
             "agent": _row(source="agent", status="in-progress", claimed_by_sid=claimant)}
    for queue, row in goals.items():
        (tmp_path / queue).write_text(json.dumps({"id": "asp-006", "goals": [row]}), encoding="utf-8")
    (tmp_path / "both").write_text(json.dumps(list(goals.values())), encoding="utf-8")
    here = tmp_path.as_posix()
    (scripts / "aspirations-query.sh").write_bytes(f'#!/usr/bin/env bash\ncat "{here}/both"\n'.encode())
    (scripts / "aspirations-read.sh").write_bytes(f'#!/usr/bin/env bash\ncat "{here}/$2"\n'.encode())
    return scripts.as_posix()


def _close_entry(tmp_path, phase, *source, claimant=None, drain=""):
    """The real _resolve_source, resolver and EXIT-trap text over _two_queues, run by session ME.
    Prints the queue it goes on with."""
    from _bash_script import run_bash_text
    text = SCRIPT.read_text(encoding="utf-8")

    def cut(name):
        start = text.index(f"\n{name}() {{\n") + 1
        return text[start:text.index("\n}\n", start) + 2]

    return run_bash_text("\n".join([
        "set -uo pipefail", f'SCRIPT_DIR="{_two_queues(tmp_path, claimant)}"', f'GOAL_ID="{G}"; SOURCE="${{1:-}}"',
        f'GOAL_STATUS="completed"; OUTCOME="deep"; SUMMARY=""; _CURRENT_PHASE="{phase}"',
        'OVERRIDE_UNCOMMITTED=""; OVERRIDE_MISSING_ARTIFACT=""; OVERRIDE_DOMAIN_SUITE=""',
        'OVERRIDE_CLOSURE_EVIDENCE=""; OUTCOME_NOTE_FILE=""; _quality_flag_suffix() { :; }',
        f'MIND_SID="{ME}"; DRAIN="{drain}"',
        *map(cut, ("_winpath", "_probe_goal_record", "_probe_goal_status", "_resolve_source",
                   "_print_recovery_instructions")),
        "trap '_print_recovery_instructions $?' EXIT", "_resolve_source", 'echo "$SOURCE"']),
        *source, capture_output=True, text=True, timeout=120)


@pytest.mark.parametrize("phase", ["verify", "state-update", "learning-gate"])
def test_a_close_of_an_id_that_both_queues_hold_stops_until_the_queue_is_named(tmp_path, phase):
    proc = _close_entry(tmp_path, phase)
    assert (proc.returncode, proc.stdout) == (2, ""), proc.stdout + proc.stderr
    assert "both queues hold a goal g-006-22" in proc.stderr, proc.stderr
    # The trap describes neither goal: the world's reads completed, which the one meant need not be.
    assert "neither direction" in proc.stderr and "completed (verify" not in proc.stderr, proc.stderr
    assert "--source <world|agent>" in proc.stderr and "--source world" not in proc.stderr, proc.stderr


@pytest.mark.parametrize("queue", ["world", "agent"])
def test_a_named_queue_is_kept_when_both_hold_the_id(tmp_path, queue):
    proc = _close_entry(tmp_path, "verify", queue)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, f"{queue}\n", ""), proc.stdout + proc.stderr


@pytest.mark.parametrize("phase", ["verify", "state-update", "learning-gate"])
def test_a_close_with_the_other_queues_source_stops(tmp_path, phase):
    """The session claimed its own  and names the world's: that goal closed, with exit 0."""
    proc = _close_entry(tmp_path, phase, "world", claimant=ME_BARE)
    assert (proc.returncode, proc.stdout) == (2, ""), proc.stdout + proc.stderr
    assert "--source world names a goal this session never claimed" in proc.stderr, proc.stderr
    assert "Close that one with --source agent" in proc.stderr, proc.stderr
    retry = [line for line in proc.stderr.splitlines() if "iteration-close.sh --phase" in line]
    assert retry and not [line for line in retry if "--source world" in line], proc.stderr


@pytest.mark.parametrize("queue,claimant,drain", [("agent", "me", ""), ("world", "other", ""), ("world", "me", "true")],
                         ids=["the claimed goal", "another session's claim", "a drained close"])
def test_any_other_close_with_a_named_queue_goes_on(tmp_path, queue, claimant, drain):
    proc = _close_entry(tmp_path, "verify", queue, claimant={"me": ME, "other": OTHER}[claimant], drain=drain)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, f"{queue}\n", ""), proc.stdout + proc.stderr


@pytest.mark.parametrize("source,sid,stops", [("world", "me", True), ("agent", "me", False), ("world", "", False)])
def test_the_short_close_stops_before_anything_moves(tmp_path, source, sid, stops):
    """recurring-close.sh asks at entry: its streaks and counters move whether or not verify lands."""
    from _bash_script import run_bash_text
    text = (CORE_SCRIPTS / "recurring-close.sh").read_text(encoding="utf-8")
    start, end = text.index("# Both queues can hold this id"), text.index("# ─────────────────── deliverable-file")
    assert start < end < text.index("recurring-loop-state-mutate.sh")
    proc = run_bash_text("\n".join([
        "set -uo pipefail", f'SCRIPT_DIR="{_two_queues(tmp_path, ME)}"', f'GOAL_ID="{G}"; SOURCE="{source}"',
        f'MIND_SID="{ME if sid else ""}"', text[start:end], "echo WENT-ON"]),
        capture_output=True, text=True, timeout=120)
    if stops:
        assert (proc.returncode, proc.stdout) == (2, ""), proc.stdout + proc.stderr
        assert proc.stderr.startswith("recurring-close: --source world names a goal"), proc.stderr
    else:
        assert (proc.returncode, proc.stdout, proc.stderr) == (0, "WENT-ON\n", ""), proc.stdout + proc.stderr


def test_verify_source_help_text_names_the_blocked_remedy():
    src = SCRIPT.read_text(encoding="utf-8")
    assert "needs blocker evidence" in src
    assert 'defer_reason \\"human_blocked:' in src
    assert "aspirations-release.sh $GOAL_ID --source $SOURCE" in src
    assert "create-blocker.sh --help" in src


# ------------------------------------------------------------------ still-mine ()
#
# Five measured cases on four goals where a Body's claim was gone while it still held the unit
# (core/config/rationale/worker-claim-lost-mid-unit.md). A cleared claim (, )
# reads status pending with no claim stamp and the first Body's executed_by_sid; a late write over
# a live executor () reads another session's claim stamp over the executor's own
# execution stamp. The wake text's reverse lookup is `--goal-field claimed_by_sid <sid>`.

G1 = "g-374-2558"
ME = "7739bb1e-ba0e-48e6-811d-765d2a97d3b1"
ME_BARE = ME.replace("-", "")
OTHER = "d73dc1eb-1111-4222-8333-444455556666"
UNIT_START = "2026-11-23T14:16:10"  # the checkpoint's selected_at, a few seconds after the claim


def _unit(**over):
    """A goal this session claimed with --start and has not closed."""
    row = {"id": G1, "goal_id": G1, "source": "world", "status": "in-progress", "claimed_by": "alpha",
           "claimed_by_sid": ME, "claimed_at": "2026-11-23T14:16:06", "executed_by": "alpha",
           "executed_by_sid": ME, "started": "2026-11-23T14:16:06", "outcome_note": "x" * 5000}
    row.update(over)
    return row


# ---------------------------------------------- recurring goals ()

def _recurring(**over):
    """A recurring goal as it reads after another session closed the occurrence: pending again."""
    row = _g369(status="pending", recurring=True, lastAchievedAt="2026-11-23T15:31:25",
                completed_by_sid=COMPLETER)
    row.pop("completed_at", None)
    row.update(over)
    return row


def _no_claim(**over):
    """The same goal after a sweep or a release popped the claim triple ( at 18:48)."""
    row = _unit(**{"status": "pending", **over})
    for k in ("claimed_by", "claimed_by_sid", "claimed_at"):
        row.pop(k, None)
    return row


@pytest.mark.parametrize("spelling", [ME, ME_BARE, ME.upper()], ids=["dashed", "bare", "upper"])
def test_a_claim_stamped_with_this_session_is_held(spelling):
    assert _gsr.claim_state(_unit(), spelling)[0] == "held"


def test_a_popped_claim_with_this_session_still_the_executor_is_cleared():
    verdict, evidence = _gsr.claim_state(_no_claim(), ME)
    assert verdict == "cleared"
    # Scalars only: the record carries a 5 KB outcome_note and this prints into the Body's context.
    assert set(evidence) == {"status", "claimed_by", "claimed_by_sid", "executed_by_sid", "claimed_at"}
    assert evidence["status"] == "pending" and evidence["claimed_by_sid"] is None


def test_another_sessions_claim_over_a_goal_it_started_is_taken():
    verdict, evidence = _gsr.claim_state(_unit(claimed_by_sid=OTHER, executed_by_sid=OTHER), ME)
    assert verdict == "taken"
    assert evidence["claimed_by_sid"] == "d73dc1eb", "another session's id is cut to the 8 a board post needs"


def test_another_sessions_claim_over_a_goal_this_session_still_executes_is_overwritten():
    """: claimed_by named the stale writer while executed_by and started were the live
    executor's. The executor must not be told to hand its work off."""
    assert _gsr.claim_state(_unit(claimed_by_sid=OTHER), ME)[0] == "overwritten"


@pytest.mark.parametrize("claimed_at,verdict", [
    ("2026-11-28T00:16:37", "taken"),        # older than this unit's claim: lost first-claim-wins
    ("2026-11-28T00:21:30", "overwritten"),  # inside the minute of slack before selected_at
    ("2026-11-28T00:40:00", "overwritten"),  # newer: a late write over a live executor
    (None, "overwritten"),                   # nothing to date the stamp by
], ids=["older", "within-slack", "newer", "undated"])
def test_a_stamp_older_than_this_units_claim_is_a_lost_claim_not_an_overwrite(claimed_at, verdict):
    """: a Body that lost first-claim-wins was told to contest and keep executing."""
    rec = _unit(claimed_by_sid=OTHER, claimed_at=claimed_at)
    assert _gsr.claim_state(rec, ME, "2026-11-28T00:22:00")[0] == verdict


def test_a_popped_claim_after_another_session_started_it_is_taken():
    assert _gsr.claim_state(_no_claim(executed_by_sid=OTHER), ME)[0] == "taken"


@pytest.mark.parametrize("status", ["skipped", "expired", "superseded", "decomposed", "Skipped"])
@pytest.mark.parametrize("make", [_unit, _no_claim], ids=["with-stamps", "popped"])
def test_a_goal_that_left_the_queue_is_closed_whatever_the_stamps(make, status):
    assert _gsr.claim_state(make(status=status), ME)[0] == "closed"


@pytest.mark.parametrize("record", [
    _unit(claimed_by_sid=None),                  # a name with no sid: an absent sid fails closed (guard-2889)
    _no_claim(executed_by_sid=None),             # nothing says who started it
    _unit(status="pending"),                     # this session's stamp on a goal that is not in progress
    _no_claim(status="blocked"),                 # someone blocked it: not a shape the cases measured
    _no_claim(status="completed"),               # completed_elsewhere() owns completed goals
    {**_no_claim(), "claimed_by": "alpha"},      # a name beside no sid key at all
], ids=["name-no-sid", "no-executor", "stamp-on-pending", "blocked", "completed", "name-only"])
def test_a_shape_nothing_measured_is_unknown(record):
    assert _gsr.claim_state(record, ME)[0] == "unknown"


@pytest.mark.parametrize("record,sid", [(None, ME), ([], ME), ("x", ME), (_unit(), ""), (_unit(), None)])
def test_no_record_or_no_session_is_unknown_here_too(record, sid):
    assert _gsr.claim_state(record, sid) == ("unknown", {})


def test_a_recurring_goal_needs_the_unit_start_before_it_reads_cleared():
    """A recurring goal's CLOSE also pops the claim and sets it pending again, so a popped claim is
    ambiguous without the start of the unit to date the last close against."""
    rec = _no_claim(recurring=True, lastAchievedAt="2026-11-23T02:00:00", completed_by_sid=OTHER.replace("-", ""))
    assert _gsr.claim_state(rec, ME)[0] == "unknown"
    assert _gsr.claim_state(rec, ME, UNIT_START)[0] == "cleared"


def test_a_recurring_goal_closed_by_this_session_since_the_unit_started_is_not_lost():
    rec = _no_claim(recurring=True, lastAchievedAt="2026-11-23T14:30:00", completed_by_sid=ME_BARE)
    assert _gsr.claim_state(rec, ME, UNIT_START)[0] == "completed-by-self"
    assert _gsr.claim_state({**rec, "completed_by_sid": OTHER.replace("-", "")}, ME, UNIT_START)[0] == "unknown"


def test_the_start_of_the_unit_is_compared_with_a_minute_of_slack():
    """selected_at lands after the claim, so a close stamped in the minute before it is this unit's."""
    near = _no_claim(recurring=True, lastAchievedAt="2026-11-23T14:15:30", completed_by_sid=ME_BARE)
    far = _no_claim(recurring=True, lastAchievedAt="2026-11-23T14:14:00", completed_by_sid=ME_BARE)
    assert _gsr.claim_state(near, ME, UNIT_START)[0] == "completed-by-self"
    assert _gsr.claim_state(far, ME, UNIT_START)[0] == "cleared"


@pytest.mark.parametrize("since", ["", "not a time", None])
def test_an_unreadable_unit_start_is_no_start(since):
    assert _gsr.claim_state(_no_claim(recurring=True), ME, since)[0] == "unknown"


def test_a_goal_another_session_completed_is_completed_elsewhere_before_any_claim_reading():
    assert _gsr.still_mine(_g369(), TAKER_ENV)[0] == "completed-elsewhere"
    assert _gsr.still_mine(_g369(), COMPLETER_ENV)[0] == "completed-by-self"
    assert _gsr.still_mine(_unit(), ME)[0] == "held"
    assert _gsr.still_mine(_no_claim(), ME)[0] == "cleared"


def test_every_verdict_names_a_branch_and_the_branches_are_the_ones_the_convention_has():
    seen = {"held", "completed-by-self", "unknown", "no-unit", "completed-elsewhere", "cleared",
            "overwritten", "taken", "closed"}
    assert set(_gsr.BRANCHES) == seen
    assert set(_gsr.BRANCHES.values()) == {"continue", "stop", "re-assert", "contest", "salvage"}
    conv = (CORE_SCRIPTS.parents[1] / "core" / "config" / "conventions" / "worker-loop-rare-branches.md").read_text(encoding="utf-8")
    for branch in set(_gsr.BRANCHES.values()) - {"continue"}:
        assert f"branch={branch}" in conv, f"the Claim lost mid-unit section lost its {branch} branch"


def _still(monkeypatch, capsys, rows, *, held=frozenset(), ckpt=None, args=("--goal", G1, "--still-mine")):
    """Run the helper against a fake per-goal query, reverse lookup and checkpoint."""
    calls = {"holds": 0}

    def holds(sid):
        calls["holds"] += 1
        return held

    monkeypatch.setattr(_gsr, "_query_holders", lambda goal_id: {r["source"]: r for r in rows if r["id"] == goal_id})
    monkeypatch.setattr(_gsr, "_holds_by_sid", holds)
    monkeypatch.setattr(_gsr, "_read_checkpoint", lambda: ckpt)
    rc = _gsr.main(["goal-store-resolve.py", *args, "--source", "world", "--sid", ME])
    out = capsys.readouterr().out
    return rc, json.loads(out), out, calls


def test_main_a_held_claim_continues_and_asks_no_second_question(monkeypatch, capsys):
    rc, line, out, calls = _still(monkeypatch, capsys, [_unit()])
    assert (rc, line["verdict"], line["branch"]) == (1, "held", "continue")
    assert "confirmed" not in line and calls["holds"] == 0
    assert len(out) < 1000, "the outcome_note must not ride the verdict into the caller's context"


@pytest.mark.parametrize("rows,verdict,branch", [
    ([_no_claim()], "cleared", "re-assert"),
    ([_unit(claimed_by_sid=OTHER)], "overwritten", "contest"),
    ([_unit(claimed_by_sid=OTHER, executed_by_sid=OTHER)], "taken", "salvage"),
], ids=["cleared", "overwritten", "taken"])
def test_main_a_loss_needs_the_reverse_lookup_to_agree(monkeypatch, capsys, rows, verdict, branch):
    rc, line, _, calls = _still(monkeypatch, capsys, rows)
    assert (rc, line["verdict"], line["branch"], line["confirmed"]) == (0, verdict, branch, True)
    assert calls["holds"] == 1


def test_main_a_reverse_lookup_that_finds_the_goal_overrules_the_loss(monkeypatch, capsys):
    """A loss is a negative conclusion about the Body's own state: two independent readings, or no
    conclusion. The lookup filters on the claim stamp, the first read on the goal id."""
    rc, line, _, _ = _still(monkeypatch, capsys, [_no_claim()], held={G1})
    assert (rc, line["verdict"], line["branch"], line["confirmed"]) == (2, "unknown", "continue", False)


def test_main_a_reverse_lookup_that_cannot_answer_leaves_the_loss_standing(monkeypatch, capsys):
    rc, line, _, _ = _still(monkeypatch, capsys, [_no_claim()], held=None)
    assert (rc, line["verdict"], line["confirmed"]) == (0, "cleared", None)


def test_main_a_closed_goal_needs_no_second_reading(monkeypatch, capsys):
    """A goal that left the queue is read off its own status: no claim stamp is in question."""
    rc, line, _, calls = _still(monkeypatch, capsys, [_no_claim(status="skipped")])
    assert (rc, line["verdict"], line["branch"]) == (0, "closed", "salvage")
    assert "confirmed" not in line and calls["holds"] == 0


def test_main_a_goal_another_session_completed_stops(monkeypatch, capsys):
    monkeypatch.setattr(_gsr, "_query_holders", lambda goal_id: {"world": _g369()})
    monkeypatch.setattr(_gsr, "_holds_by_sid", lambda sid: pytest.fail("a completed goal needs no reverse lookup"))
    monkeypatch.setattr(_gsr, "_read_checkpoint", lambda: None)
    rc = _gsr.main(["goal-store-resolve.py", "--goal", G369, "--source", "world", "--sid", TAKER_ENV, "--still-mine"])
    line = json.loads(capsys.readouterr().out)
    assert (rc, line["verdict"], line["branch"]) == (0, "completed-elsewhere", "stop")


@pytest.mark.parametrize("rows", [[], [_unit(read_from="peer-mirror-unverified")], [_unit(id="g-374-1415")]],
                         ids=["no-rows", "peer-mirror-row", "other-goal"])
def test_main_no_clean_read_of_this_goal_is_unknown_and_carries_on(monkeypatch, capsys, rows):
    rc, line, _, _ = _still(monkeypatch, capsys, rows)
    assert (rc, line["verdict"], line["branch"]) == (2, "unknown", "continue")


def test_main_the_checkpoint_dates_the_unit_for_a_recurring_goal(monkeypatch, capsys):
    rec = _no_claim(recurring=True, lastAchievedAt="2026-11-23T02:00:00", completed_by_sid=OTHER.replace("-", ""))
    rc, line, _, _ = _still(monkeypatch, capsys, [rec], ckpt={"goal_id": G1, "selected_at": UNIT_START})
    assert (rc, line["verdict"]) == (0, "cleared")
    # a checkpoint naming ANOTHER goal dates nothing: a close the Body cannot rule out reads unknown
    rc, line, _, _ = _still(monkeypatch, capsys, [rec], ckpt={"goal_id": "g-374-1415", "selected_at": UNIT_START})
    assert (rc, line["verdict"]) == (2, "unknown")
    rc, line, _, _ = _still(monkeypatch, capsys, [rec], ckpt=None)
    assert (rc, line["verdict"]) == (2, "unknown")


def test_stranded_unit_without_a_checkpoint_or_after_the_close_is_no_unit(monkeypatch, capsys):
    for ckpt in (None, {}, {"goal_id": ""}, {"goal_id": G1, "phase_completed": "verify"}):
        monkeypatch.setattr(_gsr, "_query_holders", lambda goal_id: pytest.fail("no unit, no store read"))
        monkeypatch.setattr(_gsr, "_read_checkpoint", lambda ckpt=ckpt: ckpt)
        rc = _gsr.main(["goal-store-resolve.py", "--sid", ME, "--stranded-unit"])
        line = json.loads(capsys.readouterr().out)
        assert (rc, line["verdict"], line["branch"]) == (1, "no-unit", "continue"), ckpt


def test_stranded_unit_reads_the_unit_the_checkpoint_names_and_needs_no_goal_flag(monkeypatch, capsys):
    ckpt = {"goal_id": G1, "source": "world", "phase": "selected", "selected_at": UNIT_START}
    rc, line, _, _ = _still(monkeypatch, capsys, [_no_claim()], ckpt=ckpt, args=("--stranded-unit",))
    assert (rc, line["goal"], line["verdict"], line["branch"]) == (0, G1, "cleared", "re-assert")
    rc, line, _, _ = _still(monkeypatch, capsys, [_unit()], ckpt=ckpt, args=("--stranded-unit",))
    assert (rc, line["verdict"]) == (1, "held")
    # a unit mid-close (a phase other than verify) is still a unit
    rc, line, _, _ = _still(monkeypatch, capsys, [_unit(claimed_by_sid=OTHER, executed_by_sid=OTHER)],
                            ckpt={**ckpt, "phase_completed": "tree-update"}, args=("--stranded-unit",))
    assert (rc, line["verdict"]) == (0, "taken")


def test_the_checkpoint_reader_parses_the_wrapper_output_and_fails_open(monkeypatch):
    def fake(stdout, rc=0):
        monkeypatch.setattr(_gsr, "subprocess", types.SimpleNamespace(
            run=lambda cmd, **kw: subprocess.CompletedProcess(cmd, rc, stdout, "")))
    fake('{"goal_id": "g-1-1", "selected_at": "2026-11-23T14:16:10"}')
    assert _gsr._read_checkpoint() == {"goal_id": "g-1-1", "selected_at": "2026-11-23T14:16:10"}
    for out, rc in (("null", 0), ("garbage", 0), ("[]", 0), ("{}", 1)):
        fake(out, rc)
        assert _gsr._read_checkpoint() is None, (out, rc)


def test_the_reverse_lookup_filters_on_the_claim_stamp_and_fails_open(monkeypatch):
    seen = []

    def run(cmd, **kw):
        seen.append(tuple(cmd[2:]))
        return subprocess.CompletedProcess(cmd, 0, json.dumps([_unit(), _unit(id="g-9-9", claimed_by_sid=OTHER)]), "")
    monkeypatch.setattr(_gsr, "subprocess", types.SimpleNamespace(run=run))
    assert _gsr._holds_by_sid(ME) == {G1}, "a row under another session's stamp is not this session's"
    assert seen == [("--goal-field", "claimed_by_sid", ME, "--full")]
    for out, rc in (("", 0), ("garbage", 0), ('{"error": "x"}', 0), ("[]", 1)):
        monkeypatch.setattr(_gsr, "subprocess", types.SimpleNamespace(
            run=lambda cmd, out=out, rc=rc, **kw: subprocess.CompletedProcess(cmd, rc, out, "")))
        assert _gsr._holds_by_sid(ME) is None, (out, rc)
    monkeypatch.setattr(_gsr, "subprocess", types.SimpleNamespace(
        run=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "[]", "")))
    assert _gsr._holds_by_sid(ME) == set(), "an empty list is an answer: this session holds nothing"


def test_recurring_goal_closed_by_another_session_after_the_claim_is_completed_elsewhere():
    verdict, ev = _gsr.completed_elsewhere(_recurring(), TAKER_ENV, "2026-11-23T15:30:20")
    assert verdict == "completed-elsewhere"
    assert ev["last_achieved_at"] == "2026-11-23T15:31:25"


def test_recurring_goal_closed_by_this_session_after_the_claim_is_completed_by_self():
    row = _recurring(completed_by_sid=TAKER_ENV)
    assert _gsr.completed_elsewhere(row, TAKER_ENV, "2026-11-23T15:30:20")[0] == "completed-by-self"


def test_recurring_goal_last_achieved_before_the_claim_is_not_completed():
    assert _gsr.completed_elsewhere(_recurring(), TAKER_ENV, "2026-11-23T16:00:00")[0] == "not-completed"


def test_recurring_goal_without_a_claim_time_keeps_the_status_only_verdict():
    assert _gsr.completed_elsewhere(_recurring(), TAKER_ENV)[0] == "not-completed"


def test_non_recurring_pending_goal_is_never_completed_elsewhere_by_timestamp():
    row = _recurring(recurring=False)
    assert _gsr.completed_elsewhere(row, TAKER_ENV, "2026-11-23T15:30:20")[0] == "not-completed"


# ---------------------------------------------- repeat close of a recurring goal ()
#
# A close this session already landed leaves a recurring goal pending and unclaimed, so with no claim
# time the status-only verdict read it as open: a second `iteration-close.sh --phase verify` reached
# complete-by and advanced achievedCount, currentStreak and lastAchievedAt again. Measured offline at
# origin/main (2 -> 3 on recurring-close.sh, 3 -> 4 on the verify after it) and in the field on four
# recurring goals. `repeat_now` opts a caller into the record-only answer; still_mine() does not pass it.

REPEAT_NOW = datetime(2026, 11, 24, 5, 35, 5)  # 43 s after the close below: the gap of the measured second verify


def _landed(**over):
    """A recurring goal as it reads right after THIS session's close landed (the shape the daemon wrote in
    the offline reproduction): pending, claim triple popped, completed_by_sid and outcome_class stamped."""
    row = {"id": G1, "goal_id": G1, "source": "world", "status": "pending", "recurring": True,
           "interval_hours": 6, "lastAchievedAt": "2026-11-24T05:34:22", "achievedCount": 3, "currentStreak": 3,
           "completed_by_sid": ME_BARE, "outcome_class": "routine", "executed_by": "alpha",
           "executed_by_sid": ME, "started": "2026-11-24T05:32:27"}
    row.update(over)
    return row


def _hours_before_now(hours):
    return (REPEAT_NOW - timedelta(hours=hours)).isoformat(timespec="seconds")


def test_a_repeat_close_is_completed_by_self_when_no_claim_time_is_known():
    """guard-3072: the old arm has NO evidence here (no claim time), the record has decisive evidence."""
    verdict, ev = _gsr.completed_elsewhere(_landed(), ME, repeat_now=REPEAT_NOW)
    assert verdict == "completed-by-self"
    assert ev["repeat_close"] is True and ev["outcome_class"] == "routine"
    assert ev["last_achieved_at"] == "2026-11-24T05:34:22" and ev["interval_hours"] == 6.0
    assert 0 < ev["hours_since_close"] < 0.02, ev


@pytest.mark.parametrize("spelling", [ME, ME_BARE, ME.upper()], ids=["dashed", "bare", "upper"])
def test_a_repeat_close_reads_the_session_in_either_spelling(spelling):
    assert _gsr.completed_elsewhere(_landed(), spelling, repeat_now=REPEAT_NOW)[0] == "completed-by-self"


def test_without_repeat_now_the_status_only_verdict_stands():
    """Opt-in: every other caller of completed_elsewhere() keeps what it had."""
    verdict, ev = _gsr.completed_elsewhere(_landed(), ME)
    assert verdict == "not-completed" and "repeat_close" not in ev


def test_still_mine_never_asks_the_repeat_question():
    verdict, ev = _gsr.still_mine(_landed(), ME)
    assert verdict == "unknown" and "repeat_close" not in ev


@pytest.mark.parametrize("over", [
    {"claimed_by": "alpha"}, {"claimed_by_sid": ME}, {"claimed_at": "2026-11-24T05:34:30"},
    {"status": "in-progress"}, {"status": "completed"},
    {"outcome_class": None}, {"outcome_class": ""},
    {"completed_by_sid": OTHER}, {"completed_by_sid": None},
    {"recurring": False}, {"recurring": None},
    {"lastAchievedAt": _hours_before_now(6.5)}, {"lastAchievedAt": _hours_before_now(-1)},
    {"lastAchievedAt": None}, {"lastAchievedAt": "not a time"},
    {"interval_hours": "soon"}, {"interval_hours": 0}, {"interval_hours": -2},
], ids=["claimed-by", "claimed-by-sid", "claimed-at", "started-again", "status-completed",
        "no-outcome-class", "blank-outcome-class", "another-session", "no-closer-stamp",
        "one-off", "recurring-unset", "interval-elapsed", "stamp-in-the-future",
        "no-last-achieved", "unreadable-last-achieved", "unreadable-interval", "zero-interval",
        "negative-interval"])
def test_the_repeat_arm_stays_off_unless_every_mark_of_a_repeat_is_there(over):
    """Each row removes ONE mark. A new occurrence is claimed first; a half-run close has no
    outcome_class and stays retryable; another session's close is not this session's repeat;
    an elapsed interval means a new occurrence was due; an unreadable stamp fails open."""
    verdict, ev = _gsr.completed_elsewhere(_landed(**over), ME, repeat_now=REPEAT_NOW)
    assert "repeat_close" not in ev, (over, verdict, ev)
    assert verdict in ("not-completed", "completed-by-self") and (verdict == "not-completed" or over == {"status": "completed"}), (over, verdict)


@pytest.mark.parametrize("over,hours,repeat", [
    ({"interval_hours": None}, 23, True), ({"interval_hours": None}, 25, False),               # 24 h default
    ({"interval_hours": None, "remind_days": 2}, 47, True), ({"interval_hours": None, "remind_days": 2}, 49, False),
    ({"interval_hours": 0.5}, 0.4, True), ({"interval_hours": 0.5}, 0.6, False),
], ids=["default-inside", "default-outside", "remind-days-inside", "remind-days-outside", "half-hour-inside", "half-hour-outside"])
def test_the_window_is_the_interval_the_selector_reads(over, hours, repeat):
    """interval_hours, else remind_days x 24, else 24: the selector's own reading, so a close the
    selector would not have offered again is the repeat, and one it would is not."""
    row = _landed(lastAchievedAt=_hours_before_now(hours), **over)
    assert ("repeat_close" in _gsr.completed_elsewhere(row, ME, repeat_now=REPEAT_NOW)[1]) is repeat


def test_a_claim_time_older_than_the_close_is_the_old_arms_answer_not_the_repeat_arms():
    verdict, ev = _gsr.completed_elsewhere(_landed(), ME, "2026-11-24T05:32:20", repeat_now=REPEAT_NOW)
    assert verdict == "completed-by-self" and "repeat_close" not in ev


def test_a_claim_time_newer_than_the_close_is_a_new_occurrence_even_with_repeat_now():
    """The checkpoint names a unit selected AFTER the last close: nothing to refuse."""
    verdict, ev = _gsr.completed_elsewhere(_landed(), ME, "2026-11-24T05:34:40", repeat_now=REPEAT_NOW)
    assert verdict == "not-completed" and "repeat_close" not in ev


def _ask_repeat(monkeypatch, capsys, row, claim_time=None):
    _install_fake(monkeypatch, {"world": None, "agent": None}, [row])
    monkeypatch.setattr(_gsr, "_checkpoint_claim_time", lambda goal, sid: claim_time)
    rc = _gsr.main(["goal-store-resolve.py", "--goal", G1, "--source", "world", "--sid", ME, "--completed-elsewhere"])
    return rc, json.loads(capsys.readouterr().out)


def test_main_answers_a_repeat_close_with_rc_1_and_the_evidence_the_close_guard_reads(monkeypatch, capsys):
    row = _landed(lastAchievedAt=(datetime.now() - timedelta(minutes=10)).isoformat(timespec="seconds"))
    rc, line = _ask_repeat(monkeypatch, capsys, row)
    assert rc == 1, "rc 1 is not-refused for _refuse_completed_elsewhere: only the own-landed guard acts on this verdict"
    assert line["verdict"] == "completed-by-self" and line["repeat_close"] is True
    assert line["outcome_class"] == "routine" and line["interval_hours"] == 6.0


def test_main_gives_a_repeat_close_after_the_interval_the_open_verdict(monkeypatch, capsys):
    row = _landed(lastAchievedAt=(datetime.now() - timedelta(hours=7)).isoformat(timespec="seconds"))
    rc, line = _ask_repeat(monkeypatch, capsys, row)
    assert rc == 1 and line["verdict"] == "not-completed" and "repeat_close" not in line


def test_main_the_checkpoint_claim_time_still_decides_before_the_record_does(monkeypatch, capsys):
    """The unit the checkpoint names was selected after the close: a new occurrence, not a repeat."""
    row = _landed(lastAchievedAt=(datetime.now() - timedelta(minutes=10)).isoformat(timespec="seconds"))
    newer = (datetime.now() - timedelta(minutes=2)).isoformat(timespec="seconds")
    rc, line = _ask_repeat(monkeypatch, capsys, row, claim_time=newer)
    assert rc == 1 and line["verdict"] == "not-completed" and "repeat_close" not in line


# ---------------------------------------------- a re-claim of the same recurring goal ()
#
# A worker's checkpoint outlives its close, and a re-claim of the SAME goal keeps the anchor, so
# selected_at can predate this session's own last close. The record's claim stamp dates the claim held now.

def _reclaimed(claimed_at, **over):
    """The recurring goal re-claimed by THIS session after its own close at 05:34:22 landed."""
    row = _landed(status="in-progress", claimed_by="alpha", claimed_by_sid=ME, claimed_at=claimed_at)
    row.update(over)
    return row


def test_main_a_re_claim_after_this_sessions_close_is_a_new_occurrence_whatever_the_anchor_says(monkeypatch, capsys):
    """The checkpoint still holds the FIRST claim (05:30, before the close); the record's claim (05:50) is after it."""
    rc, line = _ask_repeat(monkeypatch, capsys, _reclaimed("2026-11-24T05:50:00"), claim_time="2026-11-24T05:30:00")
    assert rc == 1 and line["verdict"] == "not-completed" and "repeat_close" not in line, line


def test_main_a_close_after_the_claim_this_session_holds_is_still_completed_by_self(monkeypatch, capsys):
    rc, line = _ask_repeat(monkeypatch, capsys, _reclaimed("2026-11-24T05:30:00"), claim_time="2026-11-24T05:30:00")
    assert rc == 1 and line["verdict"] == "completed-by-self", line


def test_main_a_claim_another_session_holds_leaves_the_checkpoint_to_date_this_sessions_claim(monkeypatch, capsys):
    """Taken over: the record's claim is the taker's and says nothing of when THIS session claimed."""
    row = _reclaimed("2026-11-24T05:50:00", claimed_by_sid=OTHER, completed_by_sid=OTHER.replace("-", ""))
    rc, line = _ask_repeat(monkeypatch, capsys, row, claim_time="2026-11-24T05:30:00")
    assert rc == 0 and line["verdict"] == "completed-elsewhere", line


@pytest.mark.parametrize("holder,expected", [
    (ME, "2026-11-24T05:50:00"), (ME_BARE, "2026-11-24T05:50:00"), (OTHER, None), (None, None),
], ids=["dashed", "bare", "another-session", "no-claim"])
def test_the_record_dates_only_a_claim_this_session_holds(holder, expected):
    assert _gsr._store_claim_time(_reclaimed("2026-11-24T05:50:00", claimed_by_sid=holder), ME) == expected


# ------------------------------------------------------------------ the one of two same-id goals this session never claimed

def _wrong_queue(given="world", sid=ME, named=None, other=None, **drop):
    """claimed_in_other_queue over two goals G: `given` names one, `sid` has claimed the other."""
    rest = {"world": "agent", "agent": "world"}[given]
    found = {given: _row(source=given, **(named or {})),
             rest: _row(source=rest, **{"status": "in-progress", "claimed_by_sid": ME_BARE, **(other or {})})}
    for queue in drop.get("without", ()):
        found.pop({"named": given, "other": rest}[queue])
    return _gsr.claimed_in_other_queue(G, given, found, sid)


@pytest.mark.parametrize("given,other", [("world", "agent"), ("agent", "world")])
def test_the_refusal_names_the_queue_this_sessions_claim_is_in(given, other):
    why = _wrong_queue(given)
    assert why.startswith(f"--source {given} names a goal this session never claimed")
    assert f"on the {other} queue's" in why and f"with --source {other}" in why


@pytest.mark.parametrize("case", [
    {"named": {"claimed_by_sid": ME}}, {"named": {"executed_by_sid": ME}}, {"named": {"completed_by_sid": ME_BARE}},
    {"other": {"claimed_by_sid": OTHER}}, {"other": {"claimed_by_sid": None}}, {"other": {"status": "pending"}},
    {"other": {"status": "completed"}}, {"sid": ""}, {"without": ("other",)}, {"without": ("named",)},
], ids=["claimed both", "executed the named one", "completed the named one", "another session's claim", "no claim",
        "stale stamp on a pending goal", "the other is closed", "no session", "only here", "only there"])
def test_only_a_live_claim_on_the_other_goal_alone_refuses(case):
    assert _wrong_queue(**case) is None


@pytest.mark.parametrize("given", [None, "", "external"])
def test_a_close_that_names_no_queue_is_not_this_checks(given):
    found = {"world": _row(), "agent": _row(source="agent", status="in-progress", claimed_by_sid=ME)}
    assert _gsr.claimed_in_other_queue(G, given, found, ME) is None


def test_main_answers_3_only_when_it_is_told_the_session(monkeypatch, capsys):
    rows = [_row(), _row(source="agent", status="in-progress", claimed_by_sid=ME_BARE)]
    _install_fake(monkeypatch, {}, rows)
    assert _gsr.main(["goal-store-resolve.py", "--goal", G, "--source", "world", "--sid", ME]) == 3
    out = capsys.readouterr()
    assert out.out == "" and "this session's claim is on the agent queue's" in out.err
    for args, store in ((("--source", "world"), "world"), (("--source", "agent", "--sid", ME), "agent")):
        assert _gsr.main(["goal-store-resolve.py", "--goal", G, *args]) == 0
        assert capsys.readouterr().out == f"{store}\n"
