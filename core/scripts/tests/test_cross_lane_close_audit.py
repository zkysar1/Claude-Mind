""": iteration-close verify audits a close that landed on a goal routed AWAY from the closing agent.

THE GAP (g-115-8442, from the g-115-8439 incident). A claim of a goal routed to another agent is refused (cross_lane_refused), and an override is
audited at the claim as a capability-route-gate row in override-bypass-ledger.jsonl. The verify close
writes status completed through update-goal, which the takeover guard leaves alone on purpose and
_nonholder_claim_warning (complete_by and release only) never sees. So a session whose claim was refused
for lane could work the goal and close it, and no row recorded it.

THE FIX IS AUDIT-ONLY, and these tests pin that as hard as they pin the row. The close stays permitted:
box-bound work, a partner's abandoned unit and the sweeps all finish goals they never claimed. After the
status write, do_verify asks goal-store-resolve.py --cross-lane-close; a positive answer (routed away AND
neither claim stamp nor executor stamp names the closing session) appends ONE capability-route-gate row
with context.via "iteration-close verify". Everything else is silent, and every failure is fail-open.

HOW THESE RUN THE REAL CODE (g-115-8442). The pure verdict is called directly. The bash function is extracted from
iteration-close.sh at test time and sourced; the helper it calls is the REAL goal-store-resolve.py, copied
beside a stand-in aspirations-query.sh (the only fake: the store read) and symlinks to every other
module, so the real routes_away_from and the real ledger writer run. The ledger is a tmp world
(MIND_WORLD), read back after each call: a clean-looking silence is only evidence if the positive
control beside it wrote a row.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_script import run_bash_text  # noqa: E402
from _frontier_world import requires_frontier_world  # noqa: E402
from test_iteration_close_forward_precondition import _extract  # noqa: E402

_spec = importlib.util.spec_from_file_location("goal_store_resolve", CORE_SCRIPTS / "goal-store-resolve.py")
_gsr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_gsr)  # type: ignore[union-attr]
cross_lane_close = _gsr.cross_lane_close

CHECK = "_audit_cross_lane_close"
G = "g-115-16787"
ME_ENV = "09c59388-cdfe-4043-a187-c98d9f3e8e22"  # as $MIND_SID spells it (dashed)
ME = ME_ENV.replace("-", "")                       # as the daemon stamps it (bare)
OTHER = "46cfb3662583401b9555e323e14ee7ae"
AGENT = "foxtrot"
ROW_GATE = "capability-route-gate"


def _rec(**over):
    """The goal as aspirations-query.sh --goal-field id <G> --full returns it right after a verify close
    landed: completed, the claim pair popped, and (unless a test adds one) no executor stamp."""
    row = {"id": G, "goal_id": G, "source": "world", "status": "completed", "category": "infrastructure",
           "title": "Quiet-window member: compact the second box's disk", "intended_agent": "alpha",
           "completed_by": AGENT, "completed_by_sid": ME}
    row.update(over)
    return row


def _away(intended, agent):
    """Stands in for aspirations.routes_away_from on a roster of {alpha, foxtrot}."""
    return intended not in ("", "either", agent)


def _never(intended, agent):
    raise AssertionError("routes_away must not be asked for this record")


# ------------------------------------------------------------------ cross_lane_close(): the pure verdict

def test_a_close_by_a_session_that_never_touched_a_routed_away_goal_is_cross_lane_close():
    verdict, ev = cross_lane_close(_rec(), ME_ENV, AGENT, _away)
    assert verdict == "cross-lane-close"
    assert ev["intended_agent"] == "alpha" and ev["status"] == "completed"
    assert ev["claimed_by_sid"] is None and ev["executed_by_sid"] is None


@pytest.mark.parametrize("over", [
    {"executed_by": AGENT, "executed_by_sid": ME},
    {"executed_by": AGENT, "executed_by_sid": ME_ENV},
    {"status": "in-progress", "claimed_by": AGENT, "claimed_by_sid": ME},
    {"status": "in-progress", "claimed_by": AGENT, "claimed_by_sid": ME_ENV.upper()},
], ids=["executor-bare", "executor-dashed", "claim-holder-bare", "claim-holder-upper-dashed"])
def test_the_session_that_claimed_or_executed_the_goal_is_ok_and_the_predicate_is_never_asked(over):
    """A cross-lane CLAIM is audited at the claim; the close of a goal this session held is that claim's end."""
    verdict, ev = cross_lane_close(_rec(**over), ME_ENV, AGENT, _never)
    assert verdict == "ok", ev


@pytest.mark.parametrize("intended", [None, "", "either", AGENT], ids=["unset", "empty", "either", "own-lane"])
def test_a_goal_that_is_not_routed_away_is_ok_and_the_predicate_is_never_asked(intended):
    verdict, _ = cross_lane_close(_rec(intended_agent=intended), ME_ENV, AGENT, _never)
    assert verdict == "ok"


def test_a_value_the_claim_gate_does_not_treat_as_routing_is_ok():
    """The claim gate's own predicate decides: an off-roster sentinel routes nowhere, so it audits nowhere."""
    verdict, _ = cross_lane_close(_rec(intended_agent="any"), ME_ENV, AGENT, lambda i, a: False)
    assert verdict == "ok"


def test_another_sessions_stamps_do_not_count_as_touched_and_are_cut_to_eight_characters():
    verdict, ev = cross_lane_close(_rec(executed_by="alpha", executed_by_sid=OTHER), ME_ENV, AGENT, _away)
    assert verdict == "cross-lane-close"
    assert ev["executed_by"] == "alpha" and ev["executed_by_sid"] == OTHER[:8]


@pytest.mark.parametrize("over", [{"executed_by": AGENT, "executed_by_sid": OTHER},
                                  {"executed_by": AGENT, "executed_by_sid": OTHER, "intended_agent": "either"}],
                         ids=["own-lane", "either"])
def test_the_mind_body_split_is_not_a_signal(over):
    """A worker executes and the reducer closes, both under one agent name: the correct steady state."""
    over = {"intended_agent": AGENT, **over}
    verdict, _ = cross_lane_close(_rec(**over), ME_ENV, AGENT, _never)
    assert verdict == "ok"


@pytest.mark.parametrize("record,sid,agent", [(None, ME_ENV, AGENT), ("not a record", ME_ENV, AGENT),
                                              (_rec(), "", AGENT), (_rec(), ME_ENV, ""), (_rec(), "  ", AGENT)])
def test_no_record_no_session_or_no_agent_is_unknown_and_never_a_verdict(record, sid, agent):
    assert cross_lane_close(record, sid, agent, _never) == ("unknown", {})


# ------------------------------------------------------------------ main(): the mode, in process

def _main(monkeypatch, capsys, record, *, audit=True, away=_away, extra=("--agent", AGENT)):
    calls = []
    monkeypatch.setattr(_gsr, "_clean_record", lambda goal_id, given: record)
    monkeypatch.setattr(_gsr, "_routes_away_from", away)

    def _audit(rec, goal_id, agent, ev):
        calls.append((goal_id, agent, dict(ev)))
        return audit

    monkeypatch.setattr(_gsr, "_audit_cross_lane_close", _audit)
    rc = _gsr.main(["goal-store-resolve.py", "--goal", G, "--source", "world", "--sid", ME_ENV, *extra,
                    "--cross-lane-close"])
    cap = capsys.readouterr()
    return rc, cap.out, cap.err, calls


def test_main_a_positive_audits_once_says_so_and_exits_0(monkeypatch, capsys):
    rc, out, err, calls = _main(monkeypatch, capsys, _rec())
    assert rc == 0 and len(calls) == 1 and calls[0][:2] == (G, AGENT)
    line = json.loads(out)
    assert line["verdict"] == "cross-lane-close" and line["audited"] is True and line["intended_agent"] == "alpha"
    assert "never claimed it" in err and "The close stands" in err and "NOT written" not in err
    assert len(out) < 600, "no outcome_note rides the verdict into the caller's context"


def test_main_a_ledger_that_did_not_grow_is_said_not_assumed(monkeypatch, capsys):
    rc, out, err, calls = _main(monkeypatch, capsys, _rec(), audit=False)
    assert rc == 0, "the close stands whatever the ledger did"
    assert json.loads(out)["audited"] is False
    assert "the close stands, but its override-bypass-ledger.jsonl row was NOT written" in err


def test_main_an_in_lane_or_held_goal_writes_nothing_and_exits_1(monkeypatch, capsys):
    for rec in (_rec(intended_agent=AGENT), _rec(executed_by=AGENT, executed_by_sid=ME)):
        rc, out, err, calls = _main(monkeypatch, capsys, rec)
        assert rc == 1 and json.loads(out)["verdict"] == "ok" and calls == [] and err == ""


def test_main_without_an_agent_or_a_record_is_unknown_and_exits_2(monkeypatch, capsys):
    rc, out, _, calls = _main(monkeypatch, capsys, _rec(), extra=())
    assert rc == 2 and json.loads(out)["verdict"] == "unknown" and calls == []
    rc, out, _, calls = _main(monkeypatch, capsys, None)
    assert rc == 2 and json.loads(out)["verdict"] == "unknown" and calls == []


def test_main_a_predicate_that_cannot_load_fails_open_out_loud(monkeypatch, capsys):
    def _gone(intended, agent):
        raise ImportError("no module named aspirations")

    rc, out, err, calls = _main(monkeypatch, capsys, _rec(), away=_gone)
    assert rc == 2 and out == "" and calls == []
    assert "--cross-lane-close skipped" in err and "no module named aspirations" in err


# ------------------------------------------------------------------ the bash function, end to end

def _tree(tmp_path: Path, reply, rc: int = 0, helper: "str | None" = "real") -> Path:
    """A SCRIPT_DIR whose goal-store-resolve.py is a COPY (it resolves its own dir, so the stand-in query
    beside it is the one it calls) and whose every other entry is a symlink to core/scripts, so the real
    routes_away_from and the real ledger writer import. The stand-in aspirations-query.sh serves a fixed
    reply and records how it was called. Nothing reaches a live store."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    text = reply if isinstance(reply, str) else json.dumps(reply)
    (tmp_path / "reply.json").write_text(text, encoding="utf-8")
    for entry in CORE_SCRIPTS.iterdir():
        if entry.name in {"goal-store-resolve.py", "aspirations-query.sh", "tests", "__pycache__"}:
            continue
        try:
            os.symlink(entry, scripts / entry.name)
        except OSError as exc:
            # A copy is no stand-in for the link: a copied _paths.py takes the temp dir for the project
            # root, the audit then fails open, and every "leaves no row" case passes for the wrong
            # reason (measured 2026-12-16: 17 of the 19 cases pass that way and the 2 positives fail).
            if getattr(exc, "winerror", None) != 1314:  # ERROR_PRIVILEGE_NOT_HELD
                raise
            pytest.skip(f"no symlink privilege on this box (no Developer Mode): {exc}")
    (scripts / "aspirations-query.sh").write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{(tmp_path / "argv").as_posix()}"\n'
        f'cat "{(tmp_path / "reply.json").as_posix()}"\n'
        f"exit {rc}\n", encoding="utf-8")
    if helper == "real":
        shutil.copy(CORE_SCRIPTS / "goal-store-resolve.py", scripts / "goal-store-resolve.py")
    elif helper == "old":
        (scripts / "goal-store-resolve.py").write_text("print('world')\n", encoding="utf-8")
    return scripts


def _run(tmp_path: Path, reply, *, sid: "str | None" = ME_ENV, agent: str = AGENT, drain: str = "",
         status: str = "completed", rc: int = 0, helper: "str | None" = "real", ledger_is_dir: bool = False):
    scripts = _tree(tmp_path, reply, rc, helper)
    world = tmp_path / "world"
    world.mkdir()
    if ledger_is_dir:
        (world / "override-bypass-ledger.jsonl").mkdir()
    harness = f"""
set -uo pipefail
SCRIPT_DIR="{scripts.as_posix()}"
GOAL_ID="{G}"; GOAL_STATUS="{status}"; SOURCE="world"; OUTCOME="deep"
DRAIN="{drain}"; AGENT="{agent}"
export MIND_AGENT="{agent}" MIND_WORLD="{world.as_posix()}" STORAGE_BACKEND=local
{'export MIND_SID="' + sid + '"' if sid else 'unset MIND_SID'}
{_extract("_winpath")}
{_extract(CHECK)}
rc=0; {CHECK} || rc=$?
echo "AUDIT_RC=$rc"
exit 0
"""
    return run_bash_text(harness, capture_output=True, text=True, timeout=120)


def _rows(tmp_path: Path):
    ledger = tmp_path / "world" / "override-bypass-ledger.jsonl"
    if not ledger.is_file():
        return []
    return [json.loads(ln) for ln in ledger.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _argv(tmp_path: Path):
    f = tmp_path / "argv"
    return f.read_text(encoding="utf-8").strip().splitlines() if f.exists() else None


@requires_frontier_world("its positive control routes a goal away from an agent, and routes_away_from reads the active agent roster that only the frontier origin's fleet holds")
def test_a_cross_lane_close_the_session_never_claimed_leaves_exactly_one_row(tmp_path):
    """The POSITIVE CONTROL (): every silence below is only evidence because this case writes a row."""
    p = _run(tmp_path, [_rec()])
    assert "AUDIT_RC=0" in p.stdout, p.stdout + p.stderr
    assert f"{G} is routed to alpha, and this session never claimed it" in p.stderr
    rows = _rows(tmp_path)
    assert len(rows) == 1, rows
    row, ctx = rows[0], rows[0]["context"]
    assert row["gate"] == ROW_GATE and row["agent"] == AGENT and row["session_id"] == ME_ENV
    assert "slots_filled" not in row, "the claim-override record shape: one gate, no slot fan-out"
    assert ctx["goal_id"] == G and ctx["agent_claiming"] == AGENT and ctx["intended_agent"] == "alpha"
    assert ctx["via"] == "iteration-close verify" and ctx["category"] == "infrastructure"
    assert "g-115-8442" in row["justification"] and row["override_token"]
    assert _argv(tmp_path) == [f"--goal-field id {G} --full"], "the single-goal query, once"


@pytest.mark.parametrize("over", [
    {"executed_by": AGENT, "executed_by_sid": ME},
    {"intended_agent": AGENT},
    {"intended_agent": "either"},
    {"intended_agent": None},
    {"executed_by": AGENT, "executed_by_sid": OTHER, "intended_agent": AGENT},
], ids=["session-executed-it", "in-lane", "either", "unrouted", "mind-body-split"])
def test_a_close_that_is_in_lane_or_that_the_session_held_leaves_no_row(tmp_path, over):
    p = _run(tmp_path, [_rec(**over)])
    assert "AUDIT_RC=0" in p.stdout, p.stdout + p.stderr
    assert _rows(tmp_path) == [] and "never claimed it" not in p.stderr
    assert _argv(tmp_path) == [f"--goal-field id {G} --full"], "the harness did reach the helper"


@pytest.mark.parametrize("kw", [{"drain": "1"}, {"status": "blocked"}, {"status": "skipped"}, {"sid": None},
                                {"agent": ""}, {"helper": None}], ids=["drain", "blocked", "skipped", "no-sid", "no-agent", "no-helper"])
def test_the_exempt_calls_never_read_the_store_and_leave_no_row(tmp_path, kw):
    p = _run(tmp_path, [_rec()], **kw)
    assert "AUDIT_RC=0" in p.stdout, p.stdout + p.stderr
    assert _rows(tmp_path) == []
    assert _argv(tmp_path) is None, "an exempt close must not even ask the store"


@pytest.mark.parametrize("kw", [{"rc": 1}, {"reply": "not json"}, {"reply": []}, {"reply": {"error": "x"}},
                                {"reply": [_rec(read_from="peer-mirror")]}, {"helper": "old"}],
                         ids=["query-fails", "garbage", "no-rows", "non-list", "peer-mirror-row", "old-helper"])
def test_anything_short_of_a_clean_positive_fails_open_and_writes_nothing(tmp_path, kw):
    kw = dict(kw)
    reply = kw.pop("reply", [_rec()])
    p = _run(tmp_path, reply, **kw)
    assert "AUDIT_RC=0" in p.stdout, p.stdout + p.stderr
    assert _rows(tmp_path) == []


@requires_frontier_world("its positive control routes a goal away from an agent, and routes_away_from reads the active agent roster that only the frontier origin's fleet holds")
def test_a_ledger_that_cannot_be_written_is_said_and_never_holds_the_close(tmp_path):
    """The writer swallows its own failure, so the helper measures the ledger: a silent audit is the trap."""
    p = _run(tmp_path, [_rec()], ledger_is_dir=True)
    assert "AUDIT_RC=0" in p.stdout, p.stdout + p.stderr
    assert "the close stands, but its override-bypass-ledger.jsonl row was NOT written" in p.stderr


# ------------------------------------------------------------------ the wiring the extraction cannot see

SRC = (CORE_SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8")


def test_do_verify_calls_the_audit_once_after_the_status_write_and_never_as_a_gate():
    call = "\n    _audit_cross_lane_close\n"
    assert SRC.count(call) == 1 and SRC.count(f"{CHECK}() {{") == 1
    assert SRC.index('update_cmd=("bash" "$SCRIPT_DIR/aspirations-update-goal.sh"') < SRC.index(call)
    # The anchor leaves out the goal id: a planted tree's comment scrub drops goal ids from comments.
    assert SRC.index(call) < SRC.index("persist outcome_class to the goal record at completion time.")
    assert f"{CHECK} ||" not in SRC and f"{CHECK}; " not in SRC, "audit only: its rc must never decide the close"


def test_the_audit_asks_the_helper_with_the_production_call_shape():
    body = _extract(CHECK)
    for needle in ('--goal "$GOAL_ID"', '--source "$SOURCE"', '--sid "$MIND_SID"', '--agent "$AGENT"',
                   "--cross-lane-close", ">/dev/null || true"):
        assert needle in body, needle
    assert "2>/dev/null" not in body and "2>&1" not in body, "stderr must reach the loop (verify-before-assuming rule 4)"


def test_the_helper_docstring_and_the_rationale_file_exist():
    assert re.search(r"--agent <agent> --cross-lane-close", (CORE_SCRIPTS / "goal-store-resolve.py").read_text(encoding="utf-8"))
    assert (CORE_SCRIPTS.parent / "config" / "rationale" / "close-without-claim-audit.md").is_file()
