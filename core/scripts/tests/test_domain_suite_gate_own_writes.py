"""Pins the own-writes narrowing of core/scripts/domain-suite-gate.py ().

The gate used to run the whole domain suite on a close whenever ANY code file under
$WORLD_PATH/scripts was newer than the goal's claim. On a fleet-synced tree that is mostly
another session's file, and the run costs the full 900 s bound for no verdict. The gate now
keeps only the files this unit's sessions wrote, read from the per-agent edit log the
PostToolUse hook fills (uncommitted-edits.jsonl).

Four things are pinned, each against its control (guard-1082):
  1. own_writes() — which rows count: this unit's sids, inside the claim window, under the scripts tree.
  2. evaluate() — a peer-only change skips the suite, an own change runs it, and every blind spot
     the log can see (no sid, no log, a world outside the project root) keeps the wide trigger.
     "Skipped" is observed through a runner hook that leaves a marker, not inferred from rc.
  3. The coverage pin rb-12529 asks for: the REAL recorder, fed a world-script Write payload,
     produces a row the gate attributes. A recorder "fixed" to match its own header (which says
     world is skipped) would drop that row and silently fail the gate OPEN for every own write.
  4. Goal attribution (g-115-14319), the last section: one worker session runs many units, so a
     window opened before the current claim holds that session's rows for OTHER units. The log's
     own goal stamp cannot say which (until g-378-18813 a worker's rows carried the reducer's
     in-flight goal, or nothing, and rows written before a box ran that fix keep it),
     so the gate reads the session's claim breadcrumbs from the execution diary and drops a row
     made before this claim only when that timeline puts it on another goal; every other row stays.

The gate runs in-process here with its telemetry stubbed, so no test writes a live gate-firings
row or a live log.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
GATE = CORE_SCRIPTS / "domain-suite-gate.py"

sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(CORE_SCRIPTS))
from _bash_helpers import BASH  # noqa: E402

SID = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"   # the closing session
SID_CLAIM = "cccccccc-3333-4333-8333-cccccccccccc"  # the session the claim recorded (a restart handed the unit on)
SID_PEER = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"   # a sibling session of the same agent on the same box
PREFIX = ".mind-data/world/scripts/"

# Every framework-env name a leaked session could carry (same prefixes as the recorder tests).
_FRAMEWORK_ENV_PREFIXES = (
    "MIND_", "WORLD_", "META_", "STORAGE_", "FILEOPS_", "RT_",
    "RUNTIME_", "AGENTS_", "MACHINE_", "OWNERSHIP_", "ENVIRONMENT_", "MIND_", "BODY_",
)


def _gate(monkeypatch, tmp_path):
    """A fresh import of the gate with its telemetry stubbed and its retained-log dir in tmp."""
    monkeypatch.setenv("DOMAIN_SUITE_LOG_DIR", str(tmp_path / "retained"))
    monkeypatch.setenv("DOMAIN_SUITE_SCOPED", "0")  # these tests read a whole run; scoped is the default ()
    spec = importlib.util.spec_from_file_location("domain_suite_gate_under_test", GATE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    calls: list[dict] = []
    mod._gate_log = lambda *a, **k: calls.append({"args": a, "kwargs": k})
    mod._telemetry = calls
    return mod


def _tree(tmp_path: Path, marker: Path | None = None) -> tuple[Path, Path, Path]:
    """(project root, world dir, scripts dir) with the world INSIDE the root, like a fleet box."""
    root = tmp_path / "root"
    world = root / ".mind-data" / "world"
    scripts = world / "scripts"
    (scripts / "pkg").mkdir(parents=True)
    (scripts / "tests").mkdir()
    (scripts / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (scripts / "pkg" / "config.py").write_text("VALUE = 1\n", encoding="utf-8")
    (scripts / "tests" / "test_peer.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    if marker is not None:
        # The runner hook: leaves a marker when the gate runs the suite, so a SKIP is observed, not inferred.
        (scripts / "run-domain-tests.sh").write_text(f'#!/usr/bin/env bash\necho ran > "{marker}"\nexit 0\n', encoding="utf-8")
    return root, world, scripts


def _row(rel: str, sid: str | None, mtime: float, tree: str = PREFIX) -> dict:
    return {"file": tree + rel, "mtime": int(mtime), "edit_ts": "2026-10-02T12:00:00", "goal_id": "", "sid": sid}


def _ledger(path: Path, rows: list, raw_lines: list[str] | None = None) -> Path:
    lines = [json.dumps(r) for r in rows] + (raw_lines or [])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


SINCE = datetime(2026, 10, 2, 12, 0, 0)
SINCE_EPOCH = SINCE.timestamp()


# ─── 1. own_writes: which rows count ──────────────────────────────────────

def test_own_writes_keeps_this_units_rows_inside_the_window(monkeypatch, tmp_path):
    g = _gate(monkeypatch, tmp_path)
    root, _world, scripts = _tree(tmp_path)
    ledger = _ledger(tmp_path / "ledger.jsonl", [
        _row("pkg/config.py", SID, SINCE_EPOCH + 30),                  # mine, in the window
        _row("tests/test_peer.py", SID_PEER, SINCE_EPOCH + 40),        # a sibling session's file
        _row("pkg/old.py", SID, SINCE_EPOCH - 3600),                   # mine, but long before the claim
        _row("x.py", SID, SINCE_EPOCH + 50, tree="core/scripts/"),     # mine, but another tree
        _row("y.py", SID, SINCE_EPOCH + 55,                            # a pyc whose path merely CONTAINS the prefix
             tree="core/.pycache/opt/ayoai-mind/.mind-data/world/scripts/"),
    ])
    mine, why = g.own_writes(scripts, SINCE, {SID}, ledger, root)
    assert why == ""
    assert mine == {"pkg/config.py"}


def test_own_writes_counts_a_write_just_before_the_claim_but_not_long_before(monkeypatch, tmp_path):
    # SLACK_SECONDS is 60: a Body that edits in the same minute it claims must not slip under the window.
    g = _gate(monkeypatch, tmp_path)
    root, _world, scripts = _tree(tmp_path)
    ledger = _ledger(tmp_path / "ledger.jsonl", [
        _row("inside_slack.py", SID, SINCE_EPOCH - 30),
        _row("outside_slack.py", SID, SINCE_EPOCH - 90),
    ])
    mine, _why = g.own_writes(scripts, SINCE, {SID}, ledger, root)
    assert mine == {"inside_slack.py"}


def test_own_writes_matches_any_of_the_units_sessions(monkeypatch, tmp_path):
    g = _gate(monkeypatch, tmp_path)
    root, _world, scripts = _tree(tmp_path)
    ledger = _ledger(tmp_path / "ledger.jsonl", [
        _row("a.py", SID, SINCE_EPOCH + 5), _row("b.py", SID_CLAIM, SINCE_EPOCH + 6), _row("c.py", SID_PEER, SINCE_EPOCH + 7),
    ])
    mine, _why = g.own_writes(scripts, SINCE, {SID, SID_CLAIM}, ledger, root)
    assert mine == {"a.py", "b.py"}


@pytest.mark.parametrize("case", ["no-sids", "no-log", "log-is-none", "world-outside-root-unproven"])
def test_own_writes_answers_none_with_a_reason_when_the_log_cannot_speak(monkeypatch, tmp_path, case):
    # Skipping the suite needs POSITIVE evidence. Each blind spot the function can see must keep the wide trigger.
    g = _gate(monkeypatch, tmp_path)
    root, _world, scripts = _tree(tmp_path)
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("pkg/config.py", SID, SINCE_EPOCH + 30)])
    args = {"sids": {SID}, "ledger": ledger, "project_root": root}
    expect = {
        "no-sids": ("sids", set(), "no session id"),
        "no-log": ("ledger", tmp_path / "missing.jsonl", "no edit log"),
        "log-is-none": ("ledger", None, "no edit log"),
        # : the outside-root case is no longer a permanent blind spot — the recorders log a
        # world-script row with an absolute `file` and "world_script":true, so the gate CAN attribute. But the
        # narrowed answer needs a capability proof (a rec:2 row); with none, the wide trigger stands.
        "world-outside-root-unproven": ("project_root", tmp_path / "elsewhere", "no rec:2 row"),
    }[case]
    args[expect[0]] = expect[1]
    (tmp_path / "elsewhere").mkdir(exist_ok=True)
    mine, why = g.own_writes(scripts, SINCE, args["sids"], args["ledger"], args["project_root"])
    assert mine is None
    assert expect[2] in why


def test_own_writes_answers_none_when_the_log_exists_but_cannot_be_read(monkeypatch, tmp_path):
    # A present-but-unreadable log is a blind spot too: an empty answer there would read as "wrote nothing".
    g = _gate(monkeypatch, tmp_path)
    root, _world, scripts = _tree(tmp_path)
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("pkg/config.py", SID, SINCE_EPOCH + 30)])

    def refuse(*_a, **_k):
        raise PermissionError("denied")

    monkeypatch.setattr(g, "open", refuse, raising=False)   # shadows the builtin inside the gate module only
    mine, why = g.own_writes(scripts, SINCE, {SID}, ledger, root)
    assert mine is None and "unreadable" in why and "PermissionError" in why


def test_own_writes_control_the_same_inputs_attribute_when_nothing_is_blind(monkeypatch, tmp_path):
    # The positive control for the table above: same ledger, same tree, nothing blind -> an answer, not None.
    g = _gate(monkeypatch, tmp_path)
    root, _world, scripts = _tree(tmp_path)
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("pkg/config.py", SID, SINCE_EPOCH + 30)])
    mine, why = g.own_writes(scripts, SINCE, {SID}, ledger, root)
    assert mine == {"pkg/config.py"} and why == ""


# ─── 1b. the outside-root branch: attribution + capability proof () ──

def _outside_scripts(tmp_path: Path) -> tuple[Path, Path]:
    """(project root, scripts dir) with the world OUTSIDE the root — the shape own_writes' outside branch handles.

    The root must NOT contain the scripts dir: own_writes computes in-root prefixes with
    scripts_dir.relative_to(root), and only a root that does not contain scripts takes the outside branch.
    """
    root = tmp_path / "project-root"
    root.mkdir()
    scripts = tmp_path / "outside-world" / "scripts"
    (scripts / "tests").mkdir(parents=True)
    return root, scripts


def test_outside_root_attributes_a_world_script_row_once_the_recorder_is_proven(monkeypatch, tmp_path):
    # A world outside the project root, one world-script row for this unit (absolute `file`), and a neutral
    # rec:2 row that proves the session ran under a recorder that logs world scripts -> the branch answers
    # the narrowed set, not None.
    g = _gate(monkeypatch, tmp_path)
    root, scripts = _outside_scripts(tmp_path)
    ledger = _ledger(tmp_path / "ledger.jsonl", [
        {**_row("tests/written.py", SID, SINCE_EPOCH + 40), "file": str(scripts / "tests" / "written.py"), "world_script": True, "rec": 2},
        {**_row("pkg/neutral.py", SID, SINCE_EPOCH + 30), "rec": 2},   # a neutral rec:2 row proves the recorder is new
    ])
    mine, why = g.own_writes(scripts, SINCE, {SID}, ledger, root)
    assert why == "" and mine == {"tests/written.py"}


def test_outside_root_neutral_row_proves_the_recorder_without_being_a_world_script(monkeypatch, tmp_path):
    # The capability proof is a NEUTRAL row, not a world-script one: a session that edited a framework file
    # under the new recorder proved it would have logged any world-script write too.
    g = _gate(monkeypatch, tmp_path)
    root, scripts = _outside_scripts(tmp_path)
    neutral = {**_row("pkg/neutral.py", SID, SINCE_EPOCH + 30), "rec": 2}   # the proof, no world_script
    ledger = _ledger(tmp_path / "ledger.jsonl", [neutral])
    mine, why = g.own_writes(scripts, SINCE, {SID}, ledger, root)
    assert why == "" and mine == set()


def test_outside_root_without_a_proof_keeps_the_wide_trigger(monkeypatch, tmp_path):
    # The control: same world-script row but NO rec:2 row anywhere -> a pre-change recorder's log reads as
    # "wrote nothing" unless the proof says otherwise, so the wide trigger stands (None).
    g = _gate(monkeypatch, tmp_path)
    root, scripts = _outside_scripts(tmp_path)
    ledger = _ledger(tmp_path / "ledger.jsonl", [
        {**_row("tests/written.py", SID, SINCE_EPOCH + 40), "file": str(scripts / "tests" / "written.py"), "world_script": True},
    ])
    mine, why = g.own_writes(scripts, SINCE, {SID}, ledger, root)
    assert mine is None and "no rec:2 row" in why


def test_outside_root_proof_must_be_the_units_own_session(monkeypatch, tmp_path):
    # A rec:2 row from a session OUTSIDE this unit's sids proves nothing about this unit's recorder.
    g = _gate(monkeypatch, tmp_path)
    root, scripts = _outside_scripts(tmp_path)
    ledger = _ledger(tmp_path / "ledger.jsonl", [
        {**_row("tests/written.py", SID, SINCE_EPOCH + 40), "file": str(scripts / "tests" / "written.py"), "world_script": True},
        {**_row("pkg/neutral.py", SID_PEER, SINCE_EPOCH + 30), "rec": 2},   # peer's proof does not speak for this unit
    ])
    mine, why = g.own_writes(scripts, SINCE, {SID}, ledger, root)
    assert mine is None and "no rec:2 row" in why


def test_own_writes_tolerates_garbage_rows_and_still_counts_the_good_one(monkeypatch, tmp_path):
    g = _gate(monkeypatch, tmp_path)
    root, _world, scripts = _tree(tmp_path)
    junk = [
        "{not json " + PREFIX + "bad.py",                                   # unparsable, names the tree
        json.dumps([PREFIX + "list.py"]) + "  " + PREFIX,                   # parses to a list
        json.dumps({"file": PREFIX + "listsid.py", "mtime": SINCE_EPOCH + 9, "sid": [SID]}),   # unhashable sid
        json.dumps({"file": PREFIX + "boolmt.py", "mtime": True, "sid": SID}),
        json.dumps({"file": PREFIX + "nomtime.py", "sid": SID}),
        json.dumps({"file": 7, "mtime": SINCE_EPOCH + 9, "sid": SID, "x": PREFIX}),
    ]
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("good.py", SID, SINCE_EPOCH + 20)], raw_lines=junk)
    mine, why = g.own_writes(scripts, SINCE, {SID}, ledger, root)
    assert why == "" and mine == {"good.py"}


def test_own_writes_relates_a_resolved_scripts_dir_to_a_root_given_through_a_symlink(monkeypatch, tmp_path):
    # The scripts dir arrives resolved while the root was handed in through a symlink: only the resolved
    # pair relates them. Without it the gate would answer "outside the project root" and run the suite.
    g = _gate(monkeypatch, tmp_path)
    root, _world, scripts = _tree(tmp_path)
    link = tmp_path / "root-link"
    try:
        link.symlink_to(root, target_is_directory=True)
    except OSError as exc:  # WinError 1314: Windows without Developer Mode, not elevated
        pytest.skip(f"this box cannot create a symlink: {exc}")
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("pkg/config.py", SID, SINCE_EPOCH + 30)])
    mine, why = g.own_writes(scripts, SINCE, {SID}, ledger, link)
    assert why == "" and mine == {"pkg/config.py"}


def test_unit_sessions_unions_the_closing_process_and_the_claim(monkeypatch, tmp_path):
    g = _gate(monkeypatch, tmp_path)
    monkeypatch.setenv("MIND_SID", SID)
    assert g.unit_sessions(None) == {SID}
    assert g.unit_sessions({"claimed_by_sid": SID_CLAIM, "executed_by_sid": SID_PEER}) == {SID, SID_CLAIM, SID_PEER}
    assert g.unit_sessions({"claimed_by_sid": None, "executed_by_sid": "  "}) == {SID}   # blanks never become an id
    monkeypatch.delenv("MIND_SID")
    assert g.unit_sessions({"claimed_by_sid": SID_CLAIM}) == {SID_CLAIM}
    assert g.unit_sessions(None) == set()


def test_edits_ledger_is_the_agents_session_log(monkeypatch, tmp_path):
    g = _gate(monkeypatch, tmp_path)
    p = g.edits_ledger("alpha")
    assert p is not None and p.parts[-3:] == ("alpha", "session", "uncommitted-edits.jsonl")
    assert g.edits_ledger(None) is None and g.edits_ledger("") is None


# ─── 2. evaluate: skip on positive evidence, run otherwise ────────────────

def _evaluate(g, scripts_world: Path, root: Path, ledger: Path | None, capsys, since=SINCE - timedelta(days=3650)):
    rc = g.evaluate("g-999-01", "world", since, None, 60, scripts_world, ledger=ledger, project_root=root)
    out = capsys.readouterr()
    lines = [ln for ln in out.out.splitlines() if ln.strip()]
    assert len(lines) == 1, f"exactly one JSON line expected on stdout, got: {out.out!r}"
    return rc, json.loads(lines[0]), out.err


def test_a_peer_only_change_skips_the_suite_and_says_so(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("MIND_SID", SID)
    marker = tmp_path / "ran.marker"
    g = _gate(monkeypatch, tmp_path)
    root, world, _scripts = _tree(tmp_path, marker)
    now = time.time()
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("tests/test_peer.py", SID_PEER, now), _row("pkg/config.py", SID_PEER, now)])
    rc, doc, err = _evaluate(g, world, root, ledger, capsys)
    assert rc == 0 and doc["decision"] == "noop"
    assert not marker.exists(), "the runner hook ran: the suite was NOT skipped"
    assert "none written by this unit's sessions" in doc["reason"]
    assert "pkg/config.py" in doc["peer_touched"] and "tests/test_peer.py" in doc["peer_touched"]
    assert "[domain-suite-gate] not running the domain suite for g-999-01" in err
    assert not [ln for ln in err.splitlines() if ln.startswith("[domain-suite-gate] running")]
    assert "Bash" in err   # the blind spot is named at the moment of the skip
    (call,) = g._telemetry
    assert call["kwargs"]["trigger_matched"] is False and call["kwargs"]["payload"]["peer_touched"] == len(doc["peer_touched"])


def test_an_own_change_runs_the_suite_and_names_only_the_own_files(monkeypatch, tmp_path, capsys):
    # The control for the skip above: same tree, same peers, plus ONE row of this session's own.
    monkeypatch.setenv("MIND_SID", SID)
    marker = tmp_path / "ran.marker"
    g = _gate(monkeypatch, tmp_path)
    root, world, _scripts = _tree(tmp_path, marker)
    now = time.time()
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("pkg/config.py", SID, now), _row("tests/test_peer.py", SID_PEER, now)])
    rc, doc, err = _evaluate(g, world, root, ledger, capsys)
    assert rc == 0 and doc["decision"] == "pass"
    assert marker.exists(), "the runner hook did not run: an own change must run the suite"
    assert [t[0] for t in doc["touched"]] == ["pkg/config.py"]
    (line,) = [ln for ln in err.splitlines() if ln.startswith("[domain-suite-gate] running")]
    assert "1 domain script(s) changed since the claim (pkg/config.py), all written by this unit's sessions" in line
    assert "test_peer" not in line
    assert doc.get("peer_touched") is None


def test_a_write_by_the_session_the_claim_recorded_counts_as_own(monkeypatch, tmp_path, capsys):
    # The closing process is SID; the claim says SID_CLAIM started the unit (a restart handed it on).
    monkeypatch.setenv("MIND_SID", SID)
    marker = tmp_path / "ran.marker"
    g = _gate(monkeypatch, tmp_path)
    root, world, _scripts = _tree(tmp_path, marker)
    claimed = (datetime.now() - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%S")
    g.claim_record = lambda goal, source: {"id": goal, "claimed_at": claimed, "claimed_by_sid": SID_CLAIM, "executed_by_sid": SID_CLAIM}
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("pkg/config.py", SID_CLAIM, time.time() - 600)])
    rc, doc, _err = _evaluate(g, world, root, ledger, capsys, since=None)
    assert rc == 0 and doc["decision"] == "pass" and marker.exists()


def test_a_write_from_before_the_claim_is_not_this_units_even_when_the_file_is_newer(monkeypatch, tmp_path, capsys):
    # An earlier goal's edit that a later push or sync re-stamped: file mtime is new, the row's mtime is old.
    monkeypatch.setenv("MIND_SID", SID)
    marker = tmp_path / "ran.marker"
    g = _gate(monkeypatch, tmp_path)
    root, world, _scripts = _tree(tmp_path, marker)
    claimed = (datetime.now() - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%S")
    g.claim_record = lambda goal, source: {"id": goal, "claimed_at": claimed, "claimed_by_sid": SID}
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("pkg/config.py", SID, time.time() - 6 * 3600)])
    rc, doc, _err = _evaluate(g, world, root, ledger, capsys, since=None)
    assert rc == 0 and doc["decision"] == "noop" and not marker.exists()


# --- take-over window () -----------------------------------------

def test_a_takeover_opens_the_window_at_the_takeover_moment(monkeypatch, tmp_path, capsys):
    """A take-over record (displaced_claims) narrows the window to the take-over
    moment: the displaced session's writes (older than the take-over) are not
    charged to this unit, so the suite does NOT run for them."""
    monkeypatch.setenv("MIND_SID", SID)
    marker = tmp_path / "ran.marker"
    g = _gate(monkeypatch, tmp_path)
    root, world, _scripts = _tree(tmp_path, marker)
    now = datetime.now().replace(microsecond=0)
    # started = the FIRST claim (40 days ago); claimed_at = the take-over (20 min ago).
    # A row by the taker 30 min ago predates the take-over, so it is not this unit's.
    taken_over_at = (now - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%S")
    g.claim_record = lambda goal, source: {
        "id": goal, "started": (now - timedelta(days=40)).strftime("%Y-%m-%dT%H:%M:%S"),
        "claimed_at": taken_over_at, "claimed_by_sid": SID, "executed_by_sid": SID,
        "displaced_claims": [{"sid": "99999999-9999-4999-8999-999999999999",
                              "claimed_at": (now - timedelta(days=40)).strftime("%Y-%m-%dT%H:%M:%S")}],
    }
    ledger = _ledger(tmp_path / "ledger.jsonl",
                     [_row("pkg/config.py", SID, time.time() - 30 * 60)])
    rc, doc, err = _evaluate(g, world, root, ledger, capsys, since=None)
    assert rc == 0 and doc["decision"] == "noop", doc
    assert "take-over" in doc["reason"], doc["reason"]
    assert not marker.exists(), "the suite ran for a write made before the take-over"


def test_an_ended_claim_is_no_takeover_and_keeps_the_window(monkeypatch, tmp_path, capsys):
    """: the same session released the goal and claimed it again. Its write
    from before the release belongs to this unit, so the suite runs for it."""
    monkeypatch.setenv("MIND_SID", SID)
    marker = tmp_path / "ran.marker"
    g = _gate(monkeypatch, tmp_path)
    root, world, _scripts = _tree(tmp_path, marker)
    now = datetime.now().replace(microsecond=0)
    def ago(minutes):
        return (now - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")
    g.claim_record = lambda goal, source: {
        "id": goal, "started": ago(60), "claimed_at": ago(20),
        "claimed_by_sid": SID, "executed_by_sid": SID,
        "displaced_claims": [{"sid": SID, "claimed_at": ago(60), "ended": "release"}],
    }
    ledger = _ledger(tmp_path / "ledger.jsonl",
                     [_row("pkg/config.py", SID, time.time() - 30 * 60)])
    _evaluate(g, world, root, ledger, capsys, since=None)
    assert marker.exists(), "a write made before the release was left out of the window"


def test_a_takeover_counts_writes_the_taker_made_after_taking_over(monkeypatch, tmp_path, capsys):
    """The window opens at the take-over moment and INCLUDES the taker's own
    later writes: a row stamped after the take-over is this unit's, and the
    suite runs for it."""
    monkeypatch.setenv("MIND_SID", SID)
    marker = tmp_path / "ran.marker"
    g = _gate(monkeypatch, tmp_path)
    root, world, _scripts = _tree(tmp_path, marker)
    now = datetime.now().replace(microsecond=0)
    taken_over_at = (now - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%S")
    g.claim_record = lambda goal, source: {
        "id": goal, "started": (now - timedelta(days=40)).strftime("%Y-%m-%dT%H:%M:%S"),
        "claimed_at": taken_over_at, "claimed_by_sid": SID, "executed_by_sid": SID,
        "displaced_claims": [{"sid": "99999999-9999-4999-8999-999999999999",
                              "claimed_at": (now - timedelta(days=40)).strftime("%Y-%m-%dT%H:%M:%S")}],
    }
    ledger = _ledger(tmp_path / "ledger.jsonl",
                     [_row("pkg/config.py", SID, time.time() - 10 * 60)])
    rc, doc, err = _evaluate(g, world, root, ledger, capsys, since=None)
    assert rc == 0 and doc["decision"] == "pass", doc
    assert marker.exists(), "the suite did not run for the taker's post-take-over write"


@pytest.mark.parametrize("blind", ["no-session-id", "no-log", "world-outside-root-unproven"])
def test_every_blind_spot_the_gate_can_see_keeps_the_wide_trigger_and_says_why(monkeypatch, tmp_path, capsys, blind):
    marker = tmp_path / "ran.marker"
    if blind == "no-session-id":
        monkeypatch.delenv("MIND_SID", raising=False)
    else:
        monkeypatch.setenv("MIND_SID", SID)
    g = _gate(monkeypatch, tmp_path)
    root, world, _scripts = _tree(tmp_path, marker)
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("tests/test_peer.py", SID_PEER, time.time())])  # peers only
    if blind == "no-log":
        ledger = tmp_path / "missing.jsonl"
    if blind == "world-outside-root-unproven":
        root = tmp_path / "elsewhere"
        root.mkdir()
    rc, doc, err = _evaluate(g, world, root, ledger, capsys)
    assert rc == 0 and doc["decision"] == "pass"
    assert marker.exists(), "a blind spot must run the suite, never skip it"
    (line,) = [ln for ln in err.splitlines() if ln.startswith("[domain-suite-gate] running")]
    assert "[not narrowed to this unit's own writes:" in line


def test_the_six_hour_fallback_is_intersected_with_own_writes_too(monkeypatch, tmp_path, capsys):
    # The agent queue never claims, so there the fallback window IS the normal path (rb-10907).
    monkeypatch.setenv("MIND_SID", SID)
    marker = tmp_path / "ran.marker"
    g = _gate(monkeypatch, tmp_path)
    root, world, _scripts = _tree(tmp_path, marker)
    g.claim_record = lambda goal, source: None
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("tests/test_peer.py", SID_PEER, time.time())])
    rc, doc, err = _evaluate(g, world, root, ledger, capsys, since=None)
    assert rc == 0 and doc["decision"] == "noop" and not marker.exists()
    assert "claimed_at unreadable; used the last 6 hours" in doc["reason"]
    assert "claimed_at unreadable" in err


def test_nothing_changed_is_still_the_plain_noop_with_no_skip_line(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("MIND_SID", SID)
    g = _gate(monkeypatch, tmp_path)
    root, world, _scripts = _tree(tmp_path, tmp_path / "ran.marker")
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("pkg/config.py", SID, time.time())])
    rc, doc, err = _evaluate(g, world, root, ledger, capsys, since=datetime(2999, 1, 1))
    assert rc == 0 and doc["decision"] == "noop" and doc["reason"].startswith("no domain script modified since 2999")
    assert "not running" not in err and doc.get("peer_touched") is None


# ─── 3. the coverage pin: the real recorder -> the gate ───────────────────

def _recorder_repo(tmp_path: Path) -> Path:
    """A repo whose core/scripts holds the REAL recorder + _paths.sh, so _paths.sh anchors PROJECT_ROOT to it."""
    repo = tmp_path / "recorder-repo"
    agent = repo / "agents" / "alpha"
    (agent / "session").mkdir(parents=True)
    (agent / "self.md").write_text("# alpha\n", encoding="utf-8")
    (agent / "local-paths.conf").write_text("WORLD_PATH=\nMETA_PATH=\n", encoding="utf-8")
    core = repo / "core" / "scripts"
    core.mkdir(parents=True)
    (repo / ".claude").mkdir()
    for name in ("uncommitted-edits-record.sh", "_paths.sh", "_python_launcher.sh", "_hook_stdin.sh"):
        dst = core / name
        dst.write_bytes((CORE_SCRIPTS / name).read_bytes())
        dst.chmod(0o755)
    stub = core / "team-state-read.sh"
    stub.write_text("#!/usr/bin/env bash\necho null\nexit 0\n", encoding="utf-8")
    stub.chmod(0o755)
    shim = core / ".python-shim"
    shim.mkdir()
    for name in ("python3", "python"):
        s = shim / name
        s.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
        s.chmod(0o755)
    return repo


def _record_write(repo: Path, target: Path, sid: str, **extra_env: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith(_FRAMEWORK_ENV_PREFIXES) and k != "PROJECT_ROOT"}
    env["MIND_AGENT"] = "alpha"
    env.update(extra_env)
    # The path as bash spells it: Git Bash mounts the Windows temp dir at /tmp, so the C:/ form of a
    # sandbox under it never matches the /tmp/... root the recorder resolves.
    seen = subprocess.run([BASH, "-c", 'cd "$1" && pwd', "_", target.parent.as_posix()],
                          capture_output=True, text=True, timeout=60, check=True).stdout.strip()
    payload = json.dumps({"session_id": sid, "tool_input": {"file_path": f"{seen}/{target.name}"}})
    return subprocess.run([BASH, str(repo / "core" / "scripts" / "uncommitted-edits-record.sh")], input=payload,
                          capture_output=True, text=True, timeout=60, env=env, check=False)


def test_the_real_recorder_records_a_world_script_write_and_the_gate_attributes_it(monkeypatch, tmp_path):
    # THE COVERAGE PIN (rb-12528 precondition b, rb-12529). The recorder's own header says world paths are
    # skipped; the code skips only the VIRTUAL `world/` prefix, so an absolute path under the project root is
    # recorded. If someone "fixes" the code to match the header, every own world row disappears and this gate
    # would skip its suite for every own write. This test fails first.
    g = _gate(monkeypatch, tmp_path)
    repo = _recorder_repo(tmp_path)
    scripts = repo / ".mind-data" / "world" / "scripts"
    (scripts / "tests").mkdir(parents=True)
    target = scripts / "tests" / "test_written_by_the_unit.py"
    target.write_text("def test_x():\n    assert True\n", encoding="utf-8")

    r = _record_write(repo, target, SID)
    assert r.returncode == 0, r.stderr
    ledger = repo / "agents" / "alpha" / "session" / "uncommitted-edits.jsonl"
    rows = [json.loads(ln) for ln in ledger.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert [x["file"] for x in rows] == [".mind-data/world/scripts/tests/test_written_by_the_unit.py"], rows
    assert rows[0]["sid"] == SID

    mine, why = g.own_writes(scripts, datetime.now() - timedelta(hours=1), {SID}, ledger, repo)
    assert why == "" and mine == {"tests/test_written_by_the_unit.py"}
    # Control: another session's id does not claim it.
    other, _why = g.own_writes(scripts, datetime.now() - timedelta(hours=1), {SID_PEER}, ledger, repo)
    assert other == set()


def test_the_real_recorder_records_a_world_script_write_when_the_world_sits_outside_the_root(monkeypatch, tmp_path):
    # : a world outside the project root used to be dropped by the recorder, so the gate could not
    # attribute it. The recorder now logs a world-script write as a row with an ABSOLUTE `file` and
    # "world_script":true + "rec":2, and the gate matches it. The control pair (one unit wrote a script, one
    # wrote none) is the fixture tests further down.
    g = _gate(monkeypatch, tmp_path)
    repo = _recorder_repo(tmp_path)
    outside = tmp_path / "outside-world" / "scripts"
    (outside / "tests").mkdir(parents=True)
    target = outside / "tests" / "written_by_the_unit.py"
    target.write_text("def test_x():\n    assert True\n", encoding="utf-8")

    # The fixture repo's local-paths.conf is empty, so _paths.sh would resolve WORLD_DIR to the LIVE conf and
    # the write would fall into the recorder's in-root world branch (dropped). Point MIND_WORLD (the env
    # _paths.sh reads — NOT bare WORLD_DIR, which it re-derives) at the fixture world, so the out-of-root path
    # is what gets tested.
    r = _record_write(repo, target, SID, MIND_WORLD=str(tmp_path / "outside-world"))
    assert r.returncode == 0, r.stderr
    ledger = repo / "agents" / "alpha" / "session" / "uncommitted-edits.jsonl"
    rows = [json.loads(ln) for ln in ledger.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(rows) == 1, rows
    assert rows[0]["file"] == str(target), rows          # the ABSOLUTE path, not a project-root-relative one
    assert rows[0]["world_script"] is True, rows
    assert rows[0]["rec"] == 2, rows
    assert rows[0]["sid"] == SID, rows

    mine, why = g.own_writes(outside, datetime.now() - timedelta(hours=1), {SID}, ledger, repo)
    assert why == "" and mine == {"tests/written_by_the_unit.py"}
    # Control: a foreign session has no proof of its own (the rec:2 row belongs to SID), so its query keeps the
    # wide trigger — it cannot read this log as "wrote nothing" for a world it never wrote.
    other, _why = g.own_writes(outside, datetime.now() - timedelta(hours=1), {SID_PEER}, ledger, repo)
    assert other is None and "no rec:2 row" in _why


# ─── 4. goal attribution: one session, many units () ────────────
# The edit log's own goal_id cannot attribute a worker's writes: until  (2026-12-15) the recorder stamped the
# reducer's in-flight goal, or nothing (measured: the stamp agreed with the session's claim record for 0 of 372 stamped
# rows), and rows written before a box ran that fix keep that stamp. So the gate reads the
# session's CLAIM record, the breadcrumb aspirations-claim.sh leaves in the execution diary at every claim, and drops
# a row only on that positive evidence. The rows below are unstamped, like nearly all of a worker's.

GOAL = "g-999-01"         # the goal being closed (what _evaluate passes)
OTHER_GOAL = "g-306-284"  # a unit the same session ran in between
H, DAY = 3600, 86400
DIARY = "execution-diary.jsonl"
CLAIM = SINCE + timedelta(hours=6)
CLAIM_EPOCH = CLAIM.timestamp()


def _ago(seconds: float) -> datetime:
    return (datetime.now() - timedelta(seconds=seconds)).replace(microsecond=0)


def _crumb(goal: str, sid: str, when: datetime) -> dict:
    # What aspirations-claim.sh writes at every claim and stranded-claim-sweep.py reads back.
    return {"entry_type": "observation", "goal_id": goal, "timestamp": when.strftime("%Y-%m-%dT%H:%M:%S"), "body_sid": sid,
            "content": f"claim-time liveness breadcrumb for {goal} (source=world) - g-115-6677"}


def _timeline(tmp_path: Path, sid: str = SID) -> Path:
    """The session claimed the goal at +1 h, ran another unit from +3 h, and claimed the goal again at +6 h (CLAIM)."""
    return _ledger(tmp_path / DIARY, [_crumb(GOAL, sid, SINCE + timedelta(hours=1)),
                                      _crumb(OTHER_GOAL, sid, SINCE + timedelta(hours=3)), _crumb(GOAL, sid, CLAIM)])


def _rows_around_the_other_unit() -> list[dict]:
    return [
        _row("before_any_claim.py", SID, SINCE_EPOCH + 1800),     # older than the session's first breadcrumb: no evidence
        _row("earlier_claim.py", SID, SINCE_EPOCH + 2 * H),       # inside the goal's own first claim
        _row("other_unit.py", SID, SINCE_EPOCH + 4 * H),          # inside the unit the session ran in between
        _row("slack_edge.py", SID, CLAIM_EPOCH - 30),             # the minute before the claim: the claim's own
        _row("since_claim.py", SID, CLAIM_EPOCH + 120),
    ]


def test_a_row_made_while_the_session_was_on_another_goal_is_not_this_units(monkeypatch, tmp_path):
    g = _gate(monkeypatch, tmp_path)
    root, _world, scripts = _tree(tmp_path)
    ledger = _ledger(tmp_path / "ledger.jsonl", _rows_around_the_other_unit())
    kept = {"before_any_claim.py", "earlier_claim.py", "slack_edge.py", "since_claim.py"}
    mine, why = g.own_writes(scripts, SINCE, {SID}, ledger, root, goal_id=GOAL, claim_start=CLAIM, diary=_timeline(tmp_path))
    assert why == "" and mine == kept
    # The control: without the claim record every row in the window counts, so only the timeline removed that one.
    wide, _why = g.own_writes(scripts, SINCE, {SID}, ledger, root)
    assert wide == kept | {"other_unit.py"}


def test_an_earlier_claim_of_the_same_goal_by_the_same_session_still_counts(monkeypatch, tmp_path):
    # : edits made under a first claim, then released and re-claimed, are this unit's. The rows are
    # unstamped (a Bash-mediated write), which is why the stamp could not be what carries them.
    g = _gate(monkeypatch, tmp_path)
    root, _world, scripts = _tree(tmp_path)
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("earlier_claim.py", SID, SINCE_EPOCH + 2 * H)])
    mine, _why = g.own_writes(scripts, SINCE, {SID}, ledger, root, goal_id=GOAL, claim_start=CLAIM, diary=_timeline(tmp_path))
    assert mine == {"earlier_claim.py"}


def test_a_write_in_the_seconds_before_a_claims_breadcrumb_belongs_to_that_claim(monkeypatch, tmp_path):
    # The breadcrumb lags the claim by a few seconds (8 s measured), so a row made in the lag is the NEW claim's.
    g = _gate(monkeypatch, tmp_path)
    root, _world, scripts = _tree(tmp_path)
    other_claim = SINCE_EPOCH + 3 * H
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("in_the_lag.py", SID, other_claim - 30),
                                                 _row("before_the_lag.py", SID, other_claim - 90)])
    mine, _why = g.own_writes(scripts, SINCE, {SID}, ledger, root, goal_id=GOAL, claim_start=CLAIM, diary=_timeline(tmp_path))
    assert mine == {"before_the_lag.py"}   # the first is the other unit's, the second is the goal's first claim


def test_a_row_since_the_claim_counts_even_when_the_claims_own_breadcrumb_is_missing(monkeypatch, tmp_path):
    # The breadcrumb is a best-effort write after the claim. Without it the timeline still ends on the previous unit,
    # and only the claim's own stamp (claimed_at) says this row is the closing unit's.
    g = _gate(monkeypatch, tmp_path)
    root, _world, scripts = _tree(tmp_path)
    diary = _ledger(tmp_path / DIARY, [_crumb(GOAL, SID, SINCE + timedelta(hours=1)), _crumb(OTHER_GOAL, SID, SINCE + timedelta(hours=3))])
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("since_claim.py", SID, CLAIM_EPOCH + 120), _row("other_unit.py", SID, SINCE_EPOCH + 4 * H)])
    mine, _why = g.own_writes(scripts, SINCE, {SID}, ledger, root, goal_id=GOAL, claim_start=CLAIM, diary=diary)
    assert mine == {"since_claim.py"}


def test_another_sessions_claims_do_not_speak_for_this_one(monkeypatch, tmp_path):
    g = _gate(monkeypatch, tmp_path)
    root, _world, scripts = _tree(tmp_path)
    ledger = _ledger(tmp_path / "ledger.jsonl", _rows_around_the_other_unit())
    mine, _why = g.own_writes(scripts, SINCE, {SID}, ledger, root, goal_id=GOAL, claim_start=CLAIM,
                              diary=_timeline(tmp_path, sid=SID_PEER))
    assert "other_unit.py" in mine and len(mine) == 5


def test_each_session_of_the_unit_is_judged_by_its_own_claims_only(monkeypatch, tmp_path):
    g = _gate(monkeypatch, tmp_path)
    root, _world, scripts = _tree(tmp_path)
    inside_other = SINCE_EPOCH + 4 * H
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("claimant.py", SID_CLAIM, inside_other), _row("closer.py", SID, inside_other)])
    mine, _why = g.own_writes(scripts, SINCE, {SID, SID_CLAIM}, ledger, root, goal_id=GOAL, claim_start=CLAIM,
                              diary=_timeline(tmp_path))
    # SID's claims put closer.py on another unit; SID_CLAIM has no claim record, so nothing may drop its row.
    assert mine == {"claimant.py"}


def test_the_goal_stamp_on_a_row_rescues_it_only_when_it_names_the_closing_goal(monkeypatch, tmp_path):
    g = _gate(monkeypatch, tmp_path)
    root, _world, scripts = _tree(tmp_path)
    inside_other = SINCE_EPOCH + 4 * H
    ledger = _ledger(tmp_path / "ledger.jsonl", [
        {**_row("stamped_closing.py", SID, inside_other), "goal_id": GOAL},         # the recorder saw THIS goal in flight
        {**_row("stamped_other.py", SID, inside_other), "goal_id": OTHER_GOAL},     # a stamp that agrees with the timeline
        _row("unstamped.py", SID, inside_other),
    ])
    mine, _why = g.own_writes(scripts, SINCE, {SID}, ledger, root, goal_id=GOAL, claim_start=CLAIM, diary=_timeline(tmp_path))
    assert mine == {"stamped_closing.py"}


def test_a_stamp_naming_another_goal_drops_nothing_by_itself(monkeypatch, tmp_path):
    # Worker stamps named the reducer's in-flight goal until  (0 of 372 agreed with the claim record on a
    # fleet box), and those rows remain, so a stamp may not exclude a row. Only the claim record may, and where it says
    # the row was the goal's own, it wins.
    g = _gate(monkeypatch, tmp_path)
    root, _world, scripts = _tree(tmp_path)
    ledger = _ledger(tmp_path / "ledger.jsonl", [
        {**_row("inside_other_unit.py", SID, SINCE_EPOCH + 4 * H), "goal_id": OTHER_GOAL},
        {**_row("inside_goals_own_claim.py", SID, SINCE_EPOCH + 2 * H), "goal_id": OTHER_GOAL},
    ])
    both = {"inside_other_unit.py", "inside_goals_own_claim.py"}
    no_record, _why = g.own_writes(scripts, SINCE, {SID}, ledger, root, goal_id=GOAL, claim_start=CLAIM, diary=None)
    assert no_record == both
    with_record, _why = g.own_writes(scripts, SINCE, {SID}, ledger, root, goal_id=GOAL, claim_start=CLAIM, diary=_timeline(tmp_path))
    assert with_record == {"inside_goals_own_claim.py"}


@pytest.mark.parametrize("case", ["no-diary", "garbage-only", "a-claim-without-a-readable-time",
                                  "a-claim-whose-sid-is-not-a-string", "a-claim-with-no-goal"])
def test_a_diary_that_cannot_speak_leaves_every_row_in_place(monkeypatch, tmp_path, case):
    g = _gate(monkeypatch, tmp_path)
    root, _world, scripts = _tree(tmp_path)
    ledger = _ledger(tmp_path / "ledger.jsonl", _rows_around_the_other_unit())
    diary = tmp_path / DIARY
    other = _crumb(OTHER_GOAL, SID, SINCE + timedelta(hours=3))
    if case == "garbage-only":
        diary.write_text("not json\n[1, 2]\n" + "claim-time liveness breadcrumb not json " + SID + "\n", encoding="utf-8")
    if case == "a-claim-without-a-readable-time":
        _ledger(diary, [{**other, "timestamp": "never"}])
    if case == "a-claim-whose-sid-is-not-a-string":
        _ledger(diary, [{**other, "body_sid": [SID]}])
    if case == "a-claim-with-no-goal":
        _ledger(diary, [{**other, "goal_id": None}])
    mine, _why = g.own_writes(scripts, SINCE, {SID}, ledger, root, goal_id=GOAL, claim_start=CLAIM, diary=diary)
    assert len(mine) == 5


@pytest.mark.parametrize("kwargs", [{}, {"goal_id": GOAL}, {"claim_start": CLAIM}])
def test_without_both_the_goal_and_its_claim_the_diary_is_not_consulted(monkeypatch, tmp_path, kwargs):
    g = _gate(monkeypatch, tmp_path)
    root, _world, scripts = _tree(tmp_path)
    ledger = _ledger(tmp_path / "ledger.jsonl", _rows_around_the_other_unit())
    mine, _why = g.own_writes(scripts, SINCE, {SID}, ledger, root, diary=_timeline(tmp_path), **kwargs)
    assert len(mine) == 5


def test_the_breadcrumb_the_gate_reads_is_the_one_the_claim_wrapper_writes(monkeypatch, tmp_path):
    g = _gate(monkeypatch, tmp_path)
    writer = (CORE_SCRIPTS / "aspirations-claim.sh").read_text(encoding="utf-8")
    assert g.CLAIM_BREADCRUMB.decode("utf-8") in writer, "reword the claim wrapper and the gate's copy together"


# The three shapes measured on 2026-11-05 (): a unit that wrote NO domain script itself, closed by a session
# whose edit log holds rows for its other units inside the window. `timeline` is the session's claims as (goal, seconds
# before now); every row is unstamped, as nearly all of a worker's are. The current claim is always 0.5 h old.
SHAPES = {
    # A recurring goal released since its last achievement keeps a wide window ( narrows only the rest).
    "recurring-released-since-its-last-achievement": dict(
        record=lambda: {"recurring": True, "started": _ago(40 * DAY).strftime("%Y-%m-%dT%H:%M:%S"),
                        "lastAchievedAt": _ago(5 * H).strftime("%Y-%m-%dT%H:%M:%S"),
                        "release_negatives": [{"at": _ago(2 * H).strftime("%Y-%m-%dT%H:%M:%S"), "kind": "progress"}]},
        timeline=[(OTHER_GOAL, 4.2 * H), (GOAL, 0.5 * H)],
        rows=[("pkg/config.py", 3 * H), ("tests/test_peer.py", 3.5 * H)],
        earlier_claim=("pkg/config.py", 4.8 * H)),    # older than the session's first breadcrumb: no evidence either way
    # : a NON-recurring goal with nine earlier releases, the window opened at its first start.
    "non-recurring-nine-earlier-releases": dict(
        record=lambda: {"started": _ago(30 * DAY).strftime("%Y-%m-%dT%H:%M:%S"),
                        "release_negatives": [{"at": _ago((29 - i) * DAY).strftime("%Y-%m-%dT%H:%M:%S"), "kind": "progress"}
                                              for i in range(9)]},
        timeline=[(GOAL, 30 * DAY), ("g-306-619", 25 * DAY), ("g-115-13503", 18 * DAY), ("g-001-10", 12 * DAY), (GOAL, 0.5 * H)],
        rows=[("pkg/config.py", 20 * DAY), ("tests/test_peer.py", 15 * DAY), ("pkg/config.py", 10 * DAY)],
        earlier_claim=("pkg/config.py", 28 * DAY)),   # inside the goal's own first claim
    # : another unit of the same session, run between the goal's first start and its re-claim.
    "an-earlier-unit-of-the-same-session": dict(
        record=lambda: {"started": _ago(2 * H).strftime("%Y-%m-%dT%H:%M:%S"),
                        "release_negatives": [{"at": _ago(1.8 * H).strftime("%Y-%m-%dT%H:%M:%S"), "kind": "progress"}]},
        timeline=[(GOAL, 2 * H), (OTHER_GOAL, 1.7 * H), (GOAL, 0.5 * H)],
        rows=[("pkg/config.py", 1.5 * H), ("tests/test_peer.py", 1.3 * H)],
        earlier_claim=("tests/test_peer.py", 1.9 * H)),
}


def _shape_world(monkeypatch, tmp_path, shape: str, extra: tuple[str, float] | None = None):
    """(gate, world dir, project root, edit log, runner marker) for one measured shape, claim record and diary in place."""
    monkeypatch.setenv("MIND_SID", SID)
    marker = tmp_path / "ran.marker"
    g = _gate(monkeypatch, tmp_path)
    root, world, _scripts = _tree(tmp_path, marker)
    spec = SHAPES[shape]
    rec = {"id": GOAL, "claimed_by_sid": SID, "executed_by_sid": SID,
           "claimed_at": _ago(0.5 * H).strftime("%Y-%m-%dT%H:%M:%S"), **spec["record"]()}
    g.claim_record = lambda goal, source: rec
    _ledger(tmp_path / DIARY, [_crumb(goal, SID, _ago(ago)) for goal, ago in spec["timeline"]])
    now = time.time()
    rows = [_row(rel, SID, now - ago) for rel, ago in [*spec["rows"], *([extra] if extra else [])]]
    return g, world, root, _ledger(tmp_path / "ledger.jsonl", rows), marker


def _close_shape(monkeypatch, tmp_path, capsys, shape: str, extra: tuple[str, float] | None = None):
    g, world, root, ledger, marker = _shape_world(monkeypatch, tmp_path, shape, extra)
    rc, doc, err = _evaluate(g, world, root, ledger, capsys, since=None)
    return rc, doc, err, marker


def _gate_cli(monkeypatch, tmp_path, capsys, shape: str, extra: tuple[str, float] | None = None):
    """The gate's own entry point, `--goal G --pre-suite-exit`, with the world, the root and the log pointed at tmp."""
    g, world, root, ledger, marker = _shape_world(monkeypatch, tmp_path, shape, extra)
    monkeypatch.setattr(g, "WORLD_DIR", world)
    monkeypatch.setattr(g, "PROJECT_ROOT", root)
    monkeypatch.setattr(g, "edits_ledger", lambda agent: ledger)
    rc = g.main(["--goal", GOAL, "--source", "world", "--pre-suite-exit"])
    out = capsys.readouterr()
    return g, rc, out.out, out.err, marker


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_a_unit_that_wrote_no_domain_script_skips_the_suite_in_each_measured_shape(monkeypatch, tmp_path, capsys, shape):
    rc, doc, err, marker = _close_shape(monkeypatch, tmp_path, capsys, shape)
    assert rc == 0 and doc["decision"] == "noop", doc
    assert not marker.exists(), "the runner hook ran: another unit's writes were charged to this one"
    assert "none written by this unit's sessions" in doc["reason"]
    assert "claim record had it on another goal" in doc["reason"]
    assert {"pkg/config.py", "tests/test_peer.py"} <= set(doc["peer_touched"])
    assert "[domain-suite-gate] not running the domain suite for g-999-01" in err


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_the_same_shape_plus_a_row_from_an_earlier_claim_of_the_goal_runs_the_suite(monkeypatch, tmp_path, capsys, shape):
    # The control, and the  guarantee: an unstamped edit the session made under an earlier claim of THIS goal.
    rel, ago = SHAPES[shape]["earlier_claim"]
    rc, doc, _err, marker = _close_shape(monkeypatch, tmp_path, capsys, shape, extra=(rel, ago))
    assert rc == 0 and doc["decision"] == "pass", doc
    assert marker.exists(), "the runner hook did not run: a row from an earlier claim of this goal must run the suite"
    assert [t[0] for t in doc["touched"]] == [rel]


def test_a_row_made_since_the_claim_runs_the_suite_even_when_it_is_unstamped(monkeypatch, tmp_path, capsys):
    rc, doc, _err, marker = _close_shape(monkeypatch, tmp_path, capsys, "an-earlier-unit-of-the-same-session",
                                         extra=("tests/test_peer.py", 0.17 * H))
    assert rc == 0 and doc["decision"] == "pass" and marker.exists()
    assert [t[0] for t in doc["touched"]] == ["tests/test_peer.py"]


def test_an_explicit_since_has_no_claim_to_bound_it_and_keeps_every_row(monkeypatch, tmp_path, capsys):
    # --since bypasses the claim record, so there is no current claim to hold a row against: the earlier behaviour stands.
    monkeypatch.setenv("MIND_SID", SID)
    marker = tmp_path / "ran.marker"
    g = _gate(monkeypatch, tmp_path)
    root, world, _scripts = _tree(tmp_path, marker)
    _ledger(tmp_path / DIARY, [_crumb(OTHER_GOAL, SID, _ago(4 * H)), _crumb(GOAL, SID, _ago(0.5 * H))])
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("pkg/config.py", SID, time.time() - 2 * H)])
    rc, doc, _err = _evaluate(g, world, root, ledger, capsys, since=datetime.now() - timedelta(hours=3))
    assert rc == 0 and doc["decision"] == "pass" and marker.exists()


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_pre_suite_exit_reads_noop_for_a_unit_that_wrote_no_domain_script_in_each_shape(monkeypatch, tmp_path, capsys, shape):
    # The goal's own probe: `domain-suite-gate.py --goal <id> --pre-suite-exit` answers rc 0 and a noop verdict.
    _g, rc, out, err, marker = _gate_cli(monkeypatch, tmp_path, capsys, shape)
    assert rc == 0, err
    (line,) = [ln for ln in out.splitlines() if ln.strip()]
    assert json.loads(line)["decision"] == "noop"
    assert not marker.exists()


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_pre_suite_exit_still_says_the_suite_would_run_when_the_unit_did_write(monkeypatch, tmp_path, capsys, shape):
    # The control for the probe above: the same shape plus one row from an earlier claim of the goal answers rc 4.
    g, rc, out, err, marker = _gate_cli(monkeypatch, tmp_path, capsys, shape, extra=SHAPES[shape]["earlier_claim"])
    assert rc == g.PRE_SUITE_EXIT == 4, err
    assert "the domain suite would run for g-999-01" in err
    assert out.strip() == "" and not marker.exists()


# ─── 5. a DIFFERENT session re-claims and closes () ─────────────
# The claim record's two ids name only the LAST claimant: the claim endpoint overwrites
# executed_by_sid at every claim. So when Body A edits under the goal, releases, and Body
# B re-claims and closes, Body A's sid is in neither set and its edit-log rows read as a
# peer's — the gate skips with "this unit's sessions wrote none of them" for a unit that
# did write. The fix widens unit_sessions() with the body_sid of every claim breadcrumb
# for the goal (the execution diary is the record that carries every claimant), and the
# per-session timeline still drops a claimant's rows made under ANOTHER goal.

SID_A = "dddddddd-4444-4444-8444-dddddddddddd"   # the earlier claimant: edited the goal, released
SID_B = "eeeeeeee-5555-5555-8555-eeeeeeeeeeee"   # the re-claimer and closer


def test_unit_sessions_takes_the_body_sid_of_every_breadcrumb_for_the_goal(monkeypatch, tmp_path):
    # The fix's unit: unit_sessions now reads the goal's claim breadcrumbs, not just the record's two ids.
    g = _gate(monkeypatch, tmp_path)
    monkeypatch.setenv("MIND_SID", SID_B)
    diary = _ledger(tmp_path / DIARY, [_crumb(GOAL, SID_A, SINCE + timedelta(hours=1)),
                                       _crumb(GOAL, SID_B, CLAIM),
                                       _crumb(OTHER_GOAL, SID_A, SINCE + timedelta(hours=3))])
    rec = {"claimed_by_sid": SID_B, "executed_by_sid": SID_B}
    sids = g.unit_sessions(rec, goal_id=GOAL, diary=diary)
    assert sids == {SID_B, SID_A}                      # the earlier claimant is in, the OTHER_GOAL crumb's sid is not
    assert g.unit_sessions(rec, goal_id=None, diary=diary) == {SID_B}   # no goal id: the record's ids alone
    assert g.unit_sessions(rec, goal_id=GOAL, diary=tmp_path / "missing.jsonl") == {SID_B}   # unreadable diary: nothing added


def test_unit_sessions_drained_close_still_counts_the_diary_claimants(monkeypatch, tmp_path):
    # : a drained close excludes the CLOSER, but the unit's claimants are still its sessions ().
    g = _gate(monkeypatch, tmp_path)
    monkeypatch.setenv("MIND_SID", SID_B)
    diary = _ledger(tmp_path / DIARY, [_crumb(GOAL, SID_A, SINCE + timedelta(hours=1)),
                                       _crumb(GOAL, SID_B, CLAIM)])
    rec = {"claimed_by_sid": SID_A, "executed_by_sid": SID_B}
    assert g.unit_sessions(rec, drained=True, goal_id=GOAL, diary=diary) == {SID_A, SID_B}
    assert g.unit_sessions(rec, drained=True, goal_id=None, diary=diary) == {SID_A, SID_B}


def test_a_different_session_re_claims_and_closes_and_the_gate_runs_the_suite(monkeypatch, tmp_path, capsys):
    # Outcome 1, the specimen: Body A (SID_A) edits under the goal and releases; Body B (SID_B) re-claims and
    # closes. MIND_SID is the closer's. Before the fix Body A's row was invisible and the gate skipped; now the
    # breadcrumb widens the sid set and the suite runs.
    monkeypatch.setenv("MIND_SID", SID_B)
    marker = tmp_path / "ran.marker"
    g = _gate(monkeypatch, tmp_path)
    root, world, _scripts = _tree(tmp_path, marker)
    claimed = (datetime.now() - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%S")
    # `started` is the FIRST claim (Body A's), kept across the release — the window opens there ().
    started = (datetime.now() - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S")
    g.claim_record = lambda goal, source: {"id": goal, "started": started, "claimed_at": claimed,
                                           "claimed_by_sid": SID_B, "executed_by_sid": SID_B}
    diary = _ledger(tmp_path / DIARY, [_crumb(GOAL, SID_A, datetime.now() - timedelta(hours=2)),
                                       _crumb(GOAL, SID_B, datetime.now() - timedelta(minutes=30))])
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("pkg/config.py", SID_A, time.time() - 3600)])
    rc, doc, err = _evaluate(g, world, root, ledger, capsys, since=None)
    assert rc == 0 and doc["decision"] == "pass", doc
    assert marker.exists(), "the runner hook did not run: an earlier claimant's edit must run the suite"
    assert [t[0] for t in doc["touched"]] == ["pkg/config.py"]
    assert not [ln for ln in err.splitlines() if ln.startswith("[domain-suite-gate] not running")]


def test_a_peer_unrelated_edit_still_skips_when_no_claimant_wrote(monkeypatch, tmp_path, capsys):
    # The positive control: a session that never claimed the goal and wrote nothing under it still skips.
    monkeypatch.setenv("MIND_SID", SID_B)
    marker = tmp_path / "ran.marker"
    g = _gate(monkeypatch, tmp_path)
    root, world, _scripts = _tree(tmp_path, marker)
    claimed = (datetime.now() - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%S")
    g.claim_record = lambda goal, source: {"id": goal, "claimed_at": claimed,
                                           "claimed_by_sid": SID_B, "executed_by_sid": SID_B}
    diary = _ledger(tmp_path / DIARY, [_crumb(GOAL, SID_B, datetime.now() - timedelta(minutes=30))])
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("pkg/config.py", SID_PEER, time.time() - 3600)])
    rc, doc, err = _evaluate(g, world, root, ledger, capsys, since=None)
    assert rc == 0 and doc["decision"] == "noop", doc
    assert not marker.exists(), "the runner hook ran: a peer's unrelated edit must not run the suite"
    assert "none written by this unit's sessions" in doc["reason"]
    assert "pkg/config.py" in doc["peer_touched"]


def test_an_earlier_claimants_rows_made_under_another_goal_still_drop(monkeypatch, tmp_path, capsys):
    # The over-attribution guard ( / ): widening the sid set must NOT credit a claimant's
    # rows made while it was on ANOTHER goal. Body A claimed the goal, then ran OTHER_GOAL and edited there;
    # its other-goal row is dropped by the per-session timeline even though SID_A is now in the sid set.
    monkeypatch.setenv("MIND_SID", SID_B)
    marker = tmp_path / "ran.marker"
    g = _gate(monkeypatch, tmp_path)
    root, world, _scripts = _tree(tmp_path, marker)
    claimed = (datetime.now() - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%S")
    g.claim_record = lambda goal, source: {"id": goal, "claimed_at": claimed,
                                           "claimed_by_sid": SID_B, "executed_by_sid": SID_B}
    diary = _ledger(tmp_path / DIARY, [_crumb(GOAL, SID_A, datetime.now() - timedelta(hours=3)),
                                       _crumb(OTHER_GOAL, SID_A, datetime.now() - timedelta(hours=2)),
                                       _crumb(GOAL, SID_B, datetime.now() - timedelta(minutes=30))])
    # SID_A's edit lands inside its OTHER_GOAL claim window (between the two crumbs), before SID_B's claim.
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("pkg/config.py", SID_A, time.time() - 2.5 * 3600)])
    rc, doc, err = _evaluate(g, world, root, ledger, capsys, since=None)
    assert rc == 0 and doc["decision"] == "noop", doc
    assert not marker.exists(), "the runner hook ran: another goal's edit was charged to this unit"
    assert "none written by this unit's sessions" in doc["reason"]

